"""Exercise merge authorization and stale-run handling without contacting GitHub."""
from copy import deepcopy

import pytest

from scripts import manage_pull_requests as automation


SHA = "a" * 40
NEW_SHA = "b" * 40
REPO = "Alaric-F/offline_subtitles"
BRANCH = "feature/example"


class FakeGitHub:
    repository = REPO

    def __init__(self):
        self.head = SHA
        self.auto_allowed = True
        self.protected = True
        self.strict = True
        self.check_app = automation.ACTIONS_APP_ID
        self.bypass = "never"
        self.behind = 0
        self.writes = []
        self.calls = []
        self.pull_reads = 0
        self.change_on_last_read = False
        self.no_pull = False
        self.create_forbidden = False
        self.latest_run = None
        self.no_run = False
        self.pull = {
            "number": 4, "node_id": "PR_example", "state": "open", "draft": False,
            "head": {"ref": BRANCH, "sha": SHA, "repo": {"full_name": REPO}},
            "base": {"ref": "main"}, "mergeable": True, "mergeable_state": "clean", "auto_merge": None,
        }

    def repo(self, method, path="", data=None):
        self.calls.append((method, path))
        if method != "GET":
            self.writes.append((method, path, data))
        if path == "":
            return {"private": False, "default_branch": "main", "allow_auto_merge": self.auto_allowed}
        if path == "actions/workflows/ci.yml":
            return {"id": 42}
        if path.startswith("actions/workflows/ci.yml/runs?"):
            run = self.latest_run if self.latest_run is not None else event()["workflow_run"]
            return {"workflow_runs": [] if self.no_run else [deepcopy(run)]}
        if path.startswith("branches?"):
            return [{"name": BRANCH, "commit": {"sha": self.head}}]
        if path == "branches/main":
            return {"protected": self.protected}
        if path == "branches/feature%2Fexample":
            return {"commit": {"sha": self.head}}
        if path == "rules/branches/main":
            return [{"type": "required_status_checks", "ruleset_id": 9, "parameters": {
                "strict_required_status_checks_policy": self.strict,
                "required_status_checks": [{"context": "Required validation", "integration_id": self.check_app}],
            }}]
        if path == "rulesets/9":
            return {"enforcement": "active", "current_user_can_bypass": self.bypass}
        if path == "branches/main/protection":
            raise automation.ApiError(403, "Resource not accessible by integration")
        if path.startswith("pulls?"):
            return [] if self.no_pull else [deepcopy(self.pull)]
        if path == "pulls/4":
            self.pull_reads += 1
            result = deepcopy(self.pull)
            if self.change_on_last_read and self.pull_reads >= 2:
                result["head"]["sha"] = NEW_SHA
            return result
        if path.startswith("compare/main..."):
            return {"ahead_by": 1, "behind_by": self.behind}
        if path.startswith("commits/"):
            return {"commit": {"message": "Make subtitles easier to save\n\nDetails"}}
        if path == "pulls" and method == "POST":
            if self.create_forbidden:
                raise automation.ApiError(403, "Not permitted to create pull requests")
            self.no_pull = False
            return deepcopy(self.pull)
        if path == "pulls/4/update-branch" and method == "PUT":
            assert data == {"expected_head_sha": SHA}
            self.head = NEW_SHA
            return {"message": "Updating pull request branch"}
        if path == "actions/workflows/ci.yml/dispatches" and method == "POST":
            return None
        raise AssertionError((method, path, data))

    def request(self, method, path, data=None):
        assert method == "POST" and path == "graphql"
        self.writes.append((method, path, data))
        if "mergePullRequest(" in data["query"]:
            assert data["variables"]["sha"] == SHA
            return {"data": {"mergePullRequest": {"pullRequest": {"number": 4, "merged": True}}}}
        return {"data": {"enablePullRequestAutoMerge": {"pullRequest": {"number": 4}}}}


def event(action="completed", conclusion="success"):
    return {"action": action, "workflow_run": {
        "head_branch": BRANCH, "head_sha": SHA, "head_repository": {"full_name": REPO},
        "event": "push", "workflow_id": 42, "conclusion": conclusion,
        "status": "completed" if action == "completed" else "in_progress",
    }}


@pytest.mark.parametrize("branch,expected", [
    ("develop", True), ("feature/subtitles", True), ("feature/ui/save", True),
    ("main", False), ("integrate/native-main", False), ("ci/automation", False),
    ("feature/$(anything)", False), ("feature/", False),
])
def test_only_explicit_managed_branches(branch, expected):
    assert automation.managed_branch(branch) is expected


def test_fork_run_cannot_use_write_token():
    client = FakeGitHub()
    payload = event()
    payload["workflow_run"]["head_repository"] = {"full_name": "someone/fork"}
    automation.handle_run(client, payload)
    assert not client.calls and not client.writes


def test_old_success_cannot_merge_newer_head():
    client = FakeGitHub()
    client.head = NEW_SHA
    automation.handle_run(client, event())
    assert not client.writes


@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "skipped", "timed_out"])
def test_nonpassing_run_never_requests_merge(conclusion):
    client = FakeGitHub()
    automation.handle_run(client, event(conclusion=conclusion))
    assert not client.writes


@pytest.mark.parametrize("setting,value", [
    ("auto_allowed", False), ("protected", False), ("strict", False),
    ("check_app", 1), ("bypass", "always"), ("bypass", "pull_requests_only"), ("bypass", None),
])
def test_unverified_or_bypassable_policy_fails_closed(setting, value):
    client = FakeGitHub()
    setattr(client, setting, value)
    with pytest.raises(automation.ConfigurationError):
        automation.handle_run(client, event())
    assert not client.writes


def test_requested_event_arms_native_auto_merge_behind_required_checks():
    client = FakeGitHub()
    client.pull["mergeable_state"] = "blocked"
    automation.handle_run(client, event("requested", None))
    assert len(client.writes) == 1
    assert "enablePullRequestAutoMerge" in client.writes[0][2]["query"]


def test_clean_success_uses_server_guard_for_the_tested_head():
    client = FakeGitHub()
    automation.handle_run(client, event())
    assert len(client.writes) == 1
    assert client.writes[0][2]["variables"] == {"id": "PR_example", "sha": SHA}
    assert "expectedHeadOid" in client.writes[0][2]["query"]


def test_changed_pr_after_policy_check_is_not_merged():
    client = FakeGitHub()
    client.change_on_last_read = True
    automation.handle_run(client, event())
    assert not client.writes


@pytest.mark.parametrize("field,value", [("draft", True), ("mergeable", False), ("state", "closed")])
def test_draft_conflict_or_closed_pr_is_not_merged(field, value):
    client = FakeGitHub()
    client.pull[field] = value
    automation.handle_run(client, event())
    assert not client.writes


def test_main_update_uses_expected_head_and_explicitly_dispatches_fresh_ci():
    client = FakeGitHub()
    client.behind = 1
    automation.handle_run(client, event())
    assert [(method, path) for method, path, _ in client.writes] == [
        ("PUT", "pulls/4/update-branch"), ("POST", "actions/workflows/ci.yml/dispatches"),
    ]
    assert client.writes[1][2] == {"ref": BRANCH}


def test_actions_pr_creation_disabled_is_reported_not_bypassed():
    client = FakeGitHub()
    client.no_pull = True
    client.create_forbidden = True
    with pytest.raises(automation.ConfigurationError, match="Allow GitHub Actions"):
        automation.handle_run(client, event("requested", None))
    assert len(client.writes) == 1 and client.writes[0][1] == "pulls"


def test_unexpected_workflow_identity_is_rejected():
    client = FakeGitHub()
    payload = event()
    payload["workflow_run"]["workflow_id"] = 123
    with pytest.raises(RuntimeError, match="workflow identity"):
        automation.handle_run(client, payload)
    assert not client.writes


def test_reconciliation_recovers_a_lost_completion_and_opens_missing_pr():
    client = FakeGitHub()
    client.no_pull = True
    automation.reconcile(client)
    assert [path for _, path, _ in client.writes] == ["pulls", "graphql"]
    assert "expectedHeadOid" in client.writes[-1][2]["query"]


def test_reconciliation_after_late_native_merge_refreshes_remaining_pr():
    client = FakeGitHub()
    client.behind = 1
    client.pull["auto_merge"] = {"enabled_by": {"login": "github-actions[bot]"}}
    automation.reconcile(client)
    assert [path for _, path, _ in client.writes] == [
        "pulls/4/update-branch", "actions/workflows/ci.yml/dispatches",
    ]


def test_reconciliation_does_not_use_an_older_success_after_latest_failure():
    client = FakeGitHub()
    client.latest_run = event(conclusion="failure")["workflow_run"]
    automation.reconcile(client)
    assert not client.writes


def test_reconciliation_dispatches_ci_for_a_missed_push():
    client = FakeGitHub()
    client.no_run = True
    automation.reconcile(client)
    assert [(method, path) for method, path, _ in client.writes] == [
        ("POST", "actions/workflows/ci.yml/dispatches"),
    ]


def test_bot_pr_approval_state_uses_read_only_ci_dispatch_not_workflow_approval():
    client = FakeGitHub()
    client.latest_run = event(conclusion="action_required")["workflow_run"]
    client.latest_run["event"] = "pull_request"
    automation.reconcile(client)
    assert [(method, path) for method, path, _ in client.writes] == [
        ("POST", "actions/workflows/ci.yml/dispatches"),
    ]


def test_deleted_source_branch_is_a_noop(monkeypatch):
    client = FakeGitHub()
    original = client.repo

    def deleted(method, path="", data=None):
        if path == "branches/feature%2Fexample":
            raise automation.ApiError(404, "Branch not found")
        return original(method, path, data)

    monkeypatch.setattr(client, "repo", deleted)
    automation.handle_run(client, event())
    assert not client.writes
