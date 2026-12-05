"""Manage same-repository development PRs from the trusted default branch.

This script never checks out a feature branch, downloads CI artifacts, approves a
review, or bypasses a branch rule. GitHub's protected merge paths are the only
merge mechanism. Missing or unreadable protection fails closed.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import time
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

BASE = "main"
REQUIRED_CHECK = "Required validation"
ACTIONS_APP_ID = 15368
CI_WORKFLOW = "ci.yml"


class ConfigurationError(RuntimeError):
    pass


class ApiError(RuntimeError):
    def __init__(self, status: int, message: str):
        self.status = status
        super().__init__(f"GitHub API HTTP {status}: {message}")


class GitHub:
    def __init__(self, repository: str, token: str):
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
            raise ValueError("Invalid repository name")
        self.repository = repository
        self.token = token

    def request(self, method: str, path: str, data=None):
        url = "https://api.github.com/" + path.lstrip("/")
        payload = json.dumps(data).encode() if data is not None else None
        request = Request(url, data=payload, method=method, headers={
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "Content-Type": "application/json",
        })
        try:
            with urlopen(request, timeout=30) as response:
                body = response.read()
                return json.loads(body) if body else None
        except HTTPError as error:
            try:
                message = json.loads(error.read()).get("message", error.reason)
            except (ValueError, AttributeError):
                message = error.reason
            raise ApiError(error.code, str(message)) from None

    def repo(self, method: str, path: str = "", data=None):
        return self.request(method, f"repos/{self.repository}" + ("/" + path if path else ""), data)


def managed_branch(branch: str) -> bool:
    return branch == "develop" or bool(re.fullmatch(r"feature/[A-Za-z0-9._/-]+", branch))


def same_repository(value: dict, repository: str) -> bool:
    return str(value.get("full_name", "")).casefold() == repository.casefold()


def require_merge_policy(client: GitHub) -> None:
    repo = client.repo("GET")
    if repo.get("private") or repo.get("default_branch") != BASE:
        raise ConfigurationError("Managed automation requires this public repository's main branch.")
    if not repo.get("allow_auto_merge"):
        raise ConfigurationError("Enable repository Settings > General > Allow auto-merge.")
    branch = client.repo("GET", f"branches/{BASE}")
    if not branch.get("protected"):
        raise ConfigurationError("main is unprotected. Configure the required validation rule before auto-merge.")
    # Active rulesets are readable without an administration token. Classic
    # branch protection remains supported when its required checks are readable.
    try:
        rules = client.repo("GET", f"rules/branches/{BASE}")
    except ApiError as error:
        if error.status not in (403, 404):
            raise
        rules = []
    for rule in rules:
        if rule.get("type") != "required_status_checks":
            continue
        parameters = rule.get("parameters", {})
        correct_check = any(
            check.get("context") == REQUIRED_CHECK and check.get("integration_id") == ACTIONS_APP_ID
            for check in parameters.get("required_status_checks", [])
        )
        if correct_check and parameters.get("strict_required_status_checks_policy"):
            ruleset = client.repo("GET", f"rulesets/{rule['ruleset_id']}")
            if ruleset.get("enforcement") == "active" and ruleset.get("current_user_can_bypass") == "never":
                return
    try:
        protection = client.repo("GET", f"branches/{BASE}/protection")
        required = protection.get("required_status_checks", {})
    except ApiError as error:
        if error.status in (403, 404):
            raise ConfigurationError(
                "Cannot verify strict required checks on main. Configure the documented main ruleset; "
                "automation will not substitute an unprotected direct merge."
            ) from None
        raise
    correct_check = any(
        check.get("context") == REQUIRED_CHECK and check.get("app_id") == ACTIONS_APP_ID
        for check in required.get("checks", [])
    )
    if not (required.get("strict") and correct_check and protection.get("enforce_admins", {}).get("enabled")):
        raise ConfigurationError(f"main must require current-base {REQUIRED_CHECK!r} from GitHub Actions.")


def current_head(client: GitHub, branch: str) -> str:
    return client.repo("GET", "branches/" + quote(branch, safe=""))["commit"]["sha"]


def ensure_pull_request(client: GitHub, branch: str, sha: str):
    owner = client.repository.split("/", 1)[0]
    query = urlencode({"state": "open", "base": BASE, "head": f"{owner}:{branch}"})
    pulls = client.repo("GET", "pulls?" + query)
    if pulls:
        return pulls[0]
    comparison = client.repo("GET", f"compare/{BASE}...{sha}")
    if comparison.get("ahead_by", 0) == 0:
        print("Branch is already included in main; no PR needed.")
        return None
    commit = client.repo("GET", f"commits/{sha}")
    title = commit["commit"]["message"].splitlines()[0].strip()[:150] or f"Update {branch}"
    body = (
        f"Automatically opened from `{branch}`.\n\n"
        "Required validation runs backend/file regressions, C++ process and layout checks, "
        "and the frozen Windows CPU application with a real sample. "
        "GitHub auto-merge is requested only after successful validation and verified main protection. "
        "A software release is a separate acceptance and publication step."
    )
    try:
        return client.repo("POST", "pulls", {"title": title, "head": branch, "base": BASE, "body": body})
    except ApiError as error:
        if error.status == 403:
            raise ConfigurationError(
                "GitHub refused PR creation. Enable Settings > Actions > General > "
                "Allow GitHub Actions to create and approve pull requests. This automation does not approve reviews."
            ) from None
        raise


def valid_pull_request(client: GitHub, pull: dict, branch: str, sha: str) -> bool:
    return (pull.get("state") == "open" and not pull.get("draft") and
            pull.get("base", {}).get("ref") == BASE and
            pull.get("head", {}).get("ref") == branch and pull["head"].get("sha") == sha and
            same_repository(pull["head"].get("repo", {}), client.repository))


def refresh_from_main(client: GitHub, pull: dict) -> bool:
    """Update only the expected head; explicitly dispatch CI after bot writes."""
    head = pull["head"]
    comparison = client.repo("GET", f"compare/{BASE}...{head['sha']}")
    if not comparison.get("behind_by", 0):
        return False
    try:
        client.repo("PUT", f"pulls/{pull['number']}/update-branch", {"expected_head_sha": head["sha"]})
    except ApiError as error:
        if error.status in (409, 422):
            print(f"PR #{pull['number']} changed or cannot be updated cleanly; no merge requested.")
            return True
        raise
    for _ in range(15):
        if current_head(client, head["ref"]) != head["sha"]:
            # GITHUB_TOKEN pushes do not reliably trigger validation. Dispatching
            # is deliberate and avoids a PR waiting forever for its new checks.
            client.repo("POST", f"actions/workflows/{CI_WORKFLOW}/dispatches", {"ref": head["ref"]})
            print(f"PR #{pull['number']} updated from main and validation dispatched.")
            return True
        time.sleep(1)
    raise RuntimeError("Branch update was accepted but did not finish; no merge requested.")


def enable_auto_merge(client: GitHub, pull: dict) -> None:
    data = client.request("POST", "graphql", {
        "query": "mutation($id:ID!){enablePullRequestAutoMerge(input:{pullRequestId:$id,mergeMethod:MERGE}){pullRequest{number}}}",
        "variables": {"id": pull["node_id"]},
    })
    if data.get("errors"):
        raise RuntimeError("GitHub refused protected auto-merge: " + "; ".join(
            str(error.get("message", "Unknown GraphQL error")) for error in data["errors"]))
    result = data.get("data", {}).get("enablePullRequestAutoMerge", {}).get("pullRequest", {})
    if result.get("number") != pull["number"]:
        raise RuntimeError("GitHub did not confirm that auto-merge was enabled.")
    print(f"Protected auto-merge requested for PR #{pull['number']}.")


def merge_checked_head(client: GitHub, pull: dict, sha: str) -> None:
    # Auto-merge cannot be armed when GitHub already considers a PR fully ready.
    # This compensation uses the same enforced server rules plus an atomic head
    # comparison. It is never reached without require_merge_policy succeeding.
    data = client.request("POST", "graphql", {
        "query": "mutation($id:ID!,$sha:GitObjectID!){mergePullRequest(input:{pullRequestId:$id,expectedHeadOid:$sha,mergeMethod:MERGE}){pullRequest{number merged}}}",
        "variables": {"id": pull["node_id"], "sha": sha},
    })
    if data.get("errors"):
        raise RuntimeError("GitHub refused the protected merge: " + "; ".join(
            str(error.get("message", "Unknown GraphQL error")) for error in data["errors"]))
    result = data.get("data", {}).get("mergePullRequest", {}).get("pullRequest", {})
    if not result.get("merged"):
        raise RuntimeError("GitHub did not confirm a merge.")
    print(f"PR #{pull['number']} merged by GitHub with required validation and an exact head guard.")


def handle_run(client: GitHub, event: dict) -> None:
    run = event["workflow_run"]
    branch, sha = run.get("head_branch", ""), run.get("head_sha", "")
    if (not managed_branch(branch) or not same_repository(run.get("head_repository", {}), client.repository) or
            not re.fullmatch(r"[0-9a-f]{40}", sha) or
            run.get("event") not in {"push", "pull_request", "workflow_dispatch"}):
        print("Run is outside the same-repository managed branch scope.")
        return
    workflow = client.repo("GET", f"actions/workflows/{CI_WORKFLOW}")
    if run.get("workflow_id") != workflow["id"]:
        raise RuntimeError("Unexpected workflow identity; no PR mutation permitted.")
    try:
        live_head = current_head(client, branch)
    except ApiError as error:
        if error.status == 404:
            print("Source branch was deleted; no PR mutation needed.")
            return
        raise
    if live_head != sha:
        print("Run belongs to an older branch head; no PR mutation needed.")
        return
    pull = ensure_pull_request(client, branch, sha)
    completed = event.get("action") == "completed"
    if not pull or (completed and run.get("conclusion") != "success"):
        print("PR creation complete; validation has not passed yet.")
        return
    if event.get("action") not in {"requested", "completed"}:
        return
    pull = client.repo("GET", f"pulls/{pull['number']}")
    if not valid_pull_request(client, pull, branch, sha) or pull.get("mergeable") is False:
        print("PR is draft, changed, closed or conflicting; no merge requested.")
        return
    require_merge_policy(client)
    if refresh_from_main(client, pull):
        return
    # Native auto-merge enforces the current head's checks and strict main rules
    # atomically, including pushes that race this workflow's final read.
    latest = client.repo("GET", f"pulls/{pull['number']}")
    if not valid_pull_request(client, latest, branch, sha) or latest.get("mergeable") is False:
        print("PR changed before auto-merge could be requested.")
        return
    if latest.get("auto_merge"):
        print("Protected auto-merge is already enabled.")
        return
    if completed and latest.get("mergeable_state") == "clean":
        merge_checked_head(client, latest, sha)
    else:
        enable_auto_merge(client, latest)


def handle_main_push(client: GitHub, event: dict) -> None:
    if event.get("ref") != f"refs/heads/{BASE}":
        return
    pulls = client.repo("GET", "pulls?" + urlencode({"state": "open", "base": BASE, "per_page": 100}))
    candidates = [pull for pull in pulls if not pull.get("draft") and
                  managed_branch(pull.get("head", {}).get("ref", "")) and
                  same_repository(pull.get("head", {}).get("repo", {}), client.repository)]
    if not candidates:
        return
    require_merge_policy(client)
    for pull in candidates:
        refresh_from_main(client, pull)



def reconcile(client: GitHub) -> None:
    """Recover dropped events and main updates completed by native auto-merge."""
    require_merge_policy(client)
    page = 1
    while True:
        branches = client.repo("GET", "branches?" + urlencode({"per_page": 100, "page": page}))
        for branch in branches:
            name, sha = branch["name"], branch["commit"]["sha"]
            if not managed_branch(name):
                continue
            pull = ensure_pull_request(client, name, sha)
            if not pull or not valid_pull_request(client, pull, name, sha):
                continue
            if pull.get("mergeable") is False:
                continue
            if refresh_from_main(client, pull):
                continue
            query = urlencode({"branch": name, "head_sha": sha, "per_page": 1})
            runs = client.repo("GET", f"actions/workflows/{CI_WORKFLOW}/runs?{query}")["workflow_runs"]
            if not runs:
                client.repo("POST", f"actions/workflows/{CI_WORKFLOW}/dispatches", {"ref": name})
                continue
            run = runs[0]
            if run.get("head_sha") != sha or not same_repository(run.get("head_repository", {}), client.repository):
                continue
            # Some GitHub.com rollouts create approval-required PR runs for bot
            # events. Dispatch the same trusted-branch CI explicitly; do not
            # approve an external workflow or execute a fork with a write token.
            approval_required = run.get("conclusion") == "action_required" or (
                run.get("event") == "pull_request" and run.get("status") == "waiting")
            if approval_required:
                client.repo("POST", f"actions/workflows/{CI_WORKFLOW}/dispatches", {"ref": name})
            else:
                action = "completed" if run.get("status") == "completed" else "requested"
                handle_run(client, {"action": action, "workflow_run": run})
        if len(branches) < 100:
            break
        page += 1


def main() -> None:
    client = GitHub(os.environ["GITHUB_REPOSITORY"], os.environ["GH_TOKEN"])
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
    if event.get("repository", {}).get("private"):
        raise ConfigurationError("Automatic runners are authorized only for the public repository.")
    if os.environ["GITHUB_EVENT_NAME"] == "workflow_run":
        handle_run(client, event)
        # A GITHUB_TOKEN merge may suppress a push-triggered workflow. The
        # successful source run also refreshes other managed PRs after merging.
        run = event["workflow_run"]
        if event.get("action") == "completed" and run.get("conclusion") == "success" and same_repository(run.get("head_repository", {}), client.repository):
            handle_main_push(client, {"ref": f"refs/heads/{BASE}"})
    elif os.environ["GITHUB_EVENT_NAME"] == "push":
        handle_main_push(client, event)
    elif os.environ["GITHUB_EVENT_NAME"] in {"schedule", "workflow_dispatch"}:
        try:
            reconcile(client)
        except ConfigurationError as error:
            if os.environ["GITHUB_EVENT_NAME"] != "schedule":
                raise
            print(f"Automatic reconciliation is not enabled: {error}")
    else:
        raise ValueError("Unsupported automation event")


if __name__ == "__main__":
    main()
