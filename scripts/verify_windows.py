"""Run against the frozen Windows artifact. Emit an honest machine-readable report."""
from __future__ import annotations
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
import threading
import time
import uuid


def file_sha256(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def protocol_events(output: str) -> list[dict]:
    events = []
    for line in output.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict):
            events.append(event)
    return events


def stop_process_tree(process: subprocess.Popen) -> None:
    import psutil
    try:
        children = psutil.Process(process.pid).children(recursive=True)
    except psutil.NoSuchProcess:
        children = []
    try:
        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                       capture_output=True, timeout=10)
    finally:
        errors = []
        for child in reversed(children):
            try:
                child.kill()
            except psutil.NoSuchProcess:
                pass
            except psutil.Error as exc:
                errors.append(str(exc))
        if process.poll() is None:
            process.kill()
        process.wait(timeout=10)
        if errors:
            raise RuntimeError("Could not terminate command descendants: " + "; ".join(errors))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--sample-video", type=Path)
    parser.add_argument("--language", choices=["en", "zh"], default="en")
    parser.add_argument("--track", type=int, default=0, help="Absolute FFprobe stream index")
    parser.add_argument("--device", choices=["cpu", "cuda", "auto"], default="cpu")
    parser.add_argument("--artifacts", type=Path, help="Local directory for reports, logs and sample outputs")
    parser.add_argument("--repeat-sample", type=int, default=1)
    parser.add_argument("--cancel-check", action="store_true")
    parser.add_argument("--block-network", action="store_true",
                        help="Block outbound traffic from the frozen worker with a temporary Windows Firewall rule")
    args = parser.parse_args()
    if args.repeat_sample < 1:
        parser.error("--repeat-sample must be at least 1")
    if args.cancel_check and not args.sample_video:
        parser.error("--cancel-check requires --sample-video")
    if sys.platform != "win32":
        raise SystemExit("Windows verification requires Windows; Linux results are not substituted.")
    bundle = args.bundle.resolve(strict=True)
    report = {"timestamp_utc": datetime.now(timezone.utc).isoformat(), "platform": platform.platform(),
              "bundle": str(bundle), "checks": {}, "manual_acceptance": "NOT_RUN"}
    artifacts = (args.artifacts or bundle / "verification").resolve()
    artifacts.mkdir(parents=True, exist_ok=True)
    worker = bundle / "subtitle-worker.exe"
    report["network_isolation"] = {"requested": args.block_network, "status": "not_requested",
                                   "scope": "outbound traffic from subtitle-worker.exe"}

    def run(name, command, timeout=300, cancel_on_transcription=False, environment=None):
        record = {"passed": False, "returncode": None, "stages": [], "peak_rss_bytes": None}
        report["checks"][name] = record
        import psutil  # Validation-host dependency, separate from the portable application.
        report["metrics"] = {"psutil": psutil.__version__, "sampling_interval_seconds": .05,
                             "rss_scope": "command process resident memory, including Windows peak working set"}
        stdout_lines, stderr_lines = [], []
        transcription_started = threading.Event()
        reader_errors = []
        process = None
        readers = []
        started = time.monotonic()
        record["started_at_utc"] = datetime.now(timezone.utc).isoformat()
        cancel_sent = None
        forced_cancel = False
        timed_out = False

        def drain(stream, log_file, lines, observe_progress=False):
            previous_stage = None
            try:
                for line in stream:
                    log_file.write(line)
                    log_file.flush()
                    lines.append(line)
                    if not observe_progress:
                        continue
                    try:
                        event = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(event, dict) or event.get("type") != "progress":
                        continue
                    stage = event.get("stage")
                    if not isinstance(stage, str):
                        continue
                    if stage != previous_stage:
                        record["stages"].append({"stage": stage, "percent": event.get("percent"),
                                                 "elapsed_seconds": round(time.monotonic() - started, 3),
                                                 "timestamp_utc": datetime.now(timezone.utc).isoformat()})
                        previous_stage = stage
                    if stage.startswith("语音转录"):
                        transcription_started.set()
            except Exception as exc:
                reader_errors.append(str(exc))

        try:
            with (artifacts / f"{name}.stdout.log").open("w", encoding="utf-8") as stdout_log, \
                 (artifacts / f"{name}.stderr.log").open("w", encoding="utf-8") as stderr_log:
                process = subprocess.Popen([str(x) for x in command], stdin=subprocess.PIPE,
                                           stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                           text=True, encoding="utf-8", errors="replace", bufsize=1,
                                           env=environment)
                monitored = psutil.Process(process.pid)
                readers = [threading.Thread(target=drain, args=(process.stdout, stdout_log, stdout_lines, True), daemon=True),
                           threading.Thread(target=drain, args=(process.stderr, stderr_log, stderr_lines), daemon=True)]
                for reader in readers:
                    reader.start()
                try:
                    while process.poll() is None:
                        try:
                            memory = monitored.memory_info()
                            peak = max(memory.rss, getattr(memory, "peak_wset", 0))
                            record["peak_rss_bytes"] = max(record["peak_rss_bytes"] or 0, peak)
                        except psutil.NoSuchProcess:
                            pass
                        if reader_errors:
                            raise RuntimeError("Output capture failed: " + "; ".join(reader_errors))
                        elapsed = time.monotonic() - started
                        if cancel_on_transcription and transcription_started.is_set() and cancel_sent is None:
                            process.stdin.write("cancel\n")
                            process.stdin.flush()
                            cancel_sent = time.monotonic() - started
                            record["cancel_requested_at_seconds"] = round(cancel_sent, 3)
                        if cancel_sent is not None and elapsed - cancel_sent >= 5:
                            forced_cancel = True
                            stop_process_tree(process)
                        elif elapsed >= timeout:
                            timed_out = True
                            stop_process_tree(process)
                        else:
                            time.sleep(.05)
                finally:
                    if process.poll() is None:
                        stop_process_tree(process)
                    # Keep stdin open until the process exits. Closing it earlier
                    # hides the Windows NumPy initialization regression.
                    process.stdin.close()
                    for reader in readers:
                        reader.join(timeout=10)
                    if any(reader.is_alive() for reader in readers):
                        raise RuntimeError("Output capture did not finish after process exit")
                    process.stdout.close()
                    process.stderr.close()
            record["returncode"] = process.returncode
            if timed_out:
                record["timed_out"] = True
                raise TimeoutError(f"{name} exceeded {timeout} seconds")
            if reader_errors:
                raise RuntimeError("Output capture failed: " + "; ".join(reader_errors))
            result = subprocess.CompletedProcess(command, process.returncode, "".join(stdout_lines), "".join(stderr_lines))
            if cancel_on_transcription:
                events = protocol_events(result.stdout)
                cancelled = any(event.get("type") == "cancelled" for event in events)
                record["cancellation"] = "forced" if forced_cancel else "cooperative" if cancelled else "not_confirmed"
                record["passed"] = cancel_sent is not None and (forced_cancel or (cancelled and result.returncode == 2))
            else:
                record["passed"] = result.returncode == 0
        except Exception as exc:
            record["error"] = str(exc)
            if process is not None:
                if process.poll() is None:
                    stop_process_tree(process)
                record["returncode"] = process.returncode
            raise
        finally:
            record["elapsed_seconds"] = round(time.monotonic() - started, 3)
        if not record["passed"]:
            raise RuntimeError(f"{name} failed: {result.stderr[-2000:]} {result.stdout[-1000:]}")
        return result

    firewall_rule = None
    firewall_environment = None
    failure = None
    try:
        if args.block_network:
            firewall_rule = "OfflineSubtitlesValidation-" + uuid.uuid4().hex
            firewall_environment = dict(os.environ, SUBTITLE_VALIDATION_FIREWALL_RULE=firewall_rule,
                                        SUBTITLE_VALIDATION_WORKER=str(worker))
            script = """
$ErrorActionPreference = 'Stop'
if ((Get-Service MpsSvc).Status -ne 'Running') { throw 'Windows Firewall service is not running' }
$Connections = @(Get-NetConnectionProfile)
if (-not $Connections.Count) { throw 'No active network profile is available to verify isolation' }
$ActiveNames = @($Connections | ForEach-Object {
    if ([string]$_.NetworkCategory -eq 'DomainAuthenticated') { 'Domain' } else { [string]$_.NetworkCategory }
} | Sort-Object -Unique)
$Profiles = @(Get-NetFirewallProfile -PolicyStore ActiveStore -Name $ActiveNames)
if ($Profiles.Count -ne $ActiveNames.Count -or @($Profiles | Where-Object {
    [string]$_.Enabled -ne 'True' -or [string]$_.AllowLocalFirewallRules -eq 'False'
}).Count) {
    throw 'Active firewall profiles must be enabled and permit local rules'
}
New-NetFirewallRule -Name $env:SUBTITLE_VALIDATION_FIREWALL_RULE -DisplayName $env:SUBTITLE_VALIDATION_FIREWALL_RULE -Program $env:SUBTITLE_VALIDATION_WORKER -Direction Outbound -Action Block -Profile Any -Enabled True | Out-Null
$Rule = Get-NetFirewallRule -PolicyStore ActiveStore -Name $env:SUBTITLE_VALIDATION_FIREWALL_RULE
if ([string]$Rule.Enabled -ne 'True' -or [string]$Rule.Action -ne 'Block' -or [string]$Rule.Direction -ne 'Outbound') {
    throw 'Worker network block is not active'
}
$Application = $Rule | Get-NetFirewallApplicationFilter
if ($Application.Program -ne $env:SUBTITLE_VALIDATION_WORKER) { throw 'Network block targets a different program' }
[pscustomobject]@{
    type = 'network_isolation'
    active_profiles = @($Profiles | ForEach-Object {
        [pscustomobject]@{name=[string]$_.Name; enabled=[string]$_.Enabled; allow_local_rules=[string]$_.AllowLocalFirewallRules}
    })
    rule_enabled = [string]$Rule.Enabled
    action = [string]$Rule.Action
    direction = [string]$Rule.Direction
    application_matches = $true
} | ConvertTo-Json -Compress -Depth 4
"""
            report["network_isolation"]["status"] = "unavailable"
            result = run("worker_network_block", ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                         timeout=60, environment=firewall_environment)
            isolation = [event for event in protocol_events(result.stdout) if event.get("type") == "network_isolation"]
            if not isolation:
                raise RuntimeError("Windows Firewall did not report active-profile isolation evidence")
            report["network_isolation"]["verification"] = isolation[-1]
            report["network_isolation"]["status"] = "worker_outbound_block_applied"
        run("assets_and_imports", [worker, "--self-check", "--deep"], timeout=600)
        run("model_inference_cpu", [worker, "--model-check"], timeout=900)
        screenshot = artifacts / "gui-smoke.png"
        if screenshot.exists():
            screenshot.unlink()
        run("gui_launch", [bundle / "OfflineSubtitles.exe", "--gui-smoke", screenshot], timeout=60)
        if not screenshot.is_file():
            raise RuntimeError("GUI screenshot missing")
        report["checks"]["gui_capture"] = {"passed": True}
        if args.sample_video:
            video = args.sample_video.resolve(strict=True)
            before = file_sha256(video)
            report["sample"] = {"input_sha256": before, "repeat_count": args.repeat_sample,
                                "device": args.device, "language": args.language, "track": args.track}
            for index in range(args.repeat_sample + int(args.cancel_check)):
                cancel_check = index == args.repeat_sample
                name = "cancel_sample" if cancel_check else "sample_video" if args.repeat_sample == 1 else f"sample_video_{index + 1}"
                job_dir = Path(tempfile.mkdtemp(prefix=f"{name}-", dir=artifacts))
                config = {"video": str(video), "output_dir": str(job_dir), "track": args.track,
                          "language": args.language, "model": "base", "device": args.device,
                          "keep_wav": False, "markers": [">>", "[LAUGH]", "[MUSIC]"]}
                path = job_dir / "job.json"
                path.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
                result = run(name, [worker, "--worker", path], timeout=1800, cancel_on_transcription=cancel_check)
                done = [event for event in protocol_events(result.stdout) if event.get("type") == "done"]
                preserved = file_sha256(video) == before
                if cancel_check:
                    valid = not done and not list(job_dir.glob("*.srt")) and preserved
                    report["checks"]["cancel_preserved_input_and_no_srt"] = {"passed": valid}
                    if not valid:
                        raise RuntimeError("Cancellation produced subtitles or changed the input")
                else:
                    valid = bool(done) and Path(done[-1]["output"]).is_file() and not (job_dir / "audio.wav").exists() and preserved
                    check_name = "input_preserved_and_wav_removed" if args.repeat_sample == 1 else f"input_preserved_and_wav_removed_{index + 1}"
                    report["checks"][check_name] = {"passed": valid}
                    if not valid:
                        raise RuntimeError("Sample job did not preserve its input and produce the expected artifacts")
        report["automated_checks_passed"] = True
    except Exception as exc:
        report["automated_checks_passed"] = False
        report["error"] = str(exc)
        failure = exc
    finally:
        if firewall_rule:
            script = """
$ErrorActionPreference = 'Stop'
Get-NetFirewallRule -Name $env:SUBTITLE_VALIDATION_FIREWALL_RULE -ErrorAction SilentlyContinue | Remove-NetFirewallRule
if (Get-NetFirewallRule -Name $env:SUBTITLE_VALIDATION_FIREWALL_RULE -ErrorAction SilentlyContinue) { throw 'Validation firewall rule was not removed' }
"""
            try:
                run("worker_network_block_cleanup", ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                    timeout=60, environment=firewall_environment)
                report["network_isolation"]["rule_removed"] = True
            except Exception as exc:
                report["network_isolation"]["rule_removed"] = False
                report["automated_checks_passed"] = False
                report["cleanup_error"] = str(exc)
                failure = failure or exc
        (artifacts / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(artifacts / "report.json")
    if failure is not None:
        raise failure


if __name__ == "__main__":
    main()
