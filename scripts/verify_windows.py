"""Run against the frozen Windows artifact. Emit an honest machine-readable report."""
from __future__ import annotations
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import platform
import subprocess
import sys
import tempfile


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--sample-video", type=Path)
    parser.add_argument("--language", choices=["en", "zh"], default="en")
    parser.add_argument("--track", type=int, default=0, help="Absolute FFprobe stream index")
    parser.add_argument("--device", choices=["cpu", "cuda", "auto"], default="cpu")
    args = parser.parse_args()
    if sys.platform != "win32":
        raise SystemExit("Windows verification requires Windows; Linux results are not substituted.")
    bundle = args.bundle.resolve(strict=True)
    report = {"timestamp_utc": datetime.now(timezone.utc).isoformat(), "platform": platform.platform(),
              "bundle": str(bundle), "checks": {}, "manual_acceptance": "NOT_RUN"}
    artifacts = bundle / "verification"
    artifacts.mkdir(exist_ok=True)
    worker = bundle / "subtitle-worker.exe"

    def run(name, command, timeout=300):
        result = subprocess.run([str(x) for x in command], capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=timeout)
        (artifacts / f"{name}.stdout.log").write_text(result.stdout, encoding="utf-8")
        (artifacts / f"{name}.stderr.log").write_text(result.stderr, encoding="utf-8")
        report["checks"][name] = {"passed": result.returncode == 0, "returncode": result.returncode}
        if result.returncode:
            raise RuntimeError(f"{name} failed: {result.stderr[-2000:]} {result.stdout[-1000:]}")
        return result

    try:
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
            before = hashlib.file_digest(video.open("rb"), "sha256").hexdigest()
            job_dir = Path(tempfile.mkdtemp(prefix="sample-", dir=artifacts))
            config = {"video": str(video), "output_dir": str(job_dir), "track": args.track,
                      "language": args.language, "model": "base", "device": args.device,
                      "keep_wav": False, "markers": [">>", "[LAUGH]", "[MUSIC]"]}
            path = job_dir / "job.json"
            path.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
            result = run("sample_video", [worker, "--worker", path], timeout=1800)
            done = [json.loads(line) for line in result.stdout.splitlines() if line.startswith('{')]
            done = [event for event in done if event.get("type") == "done"]
            if not done or not Path(done[-1]["output"]).is_file() or (job_dir / "audio.wav").exists():
                raise RuntimeError("Sample job did not produce the expected artifacts")
            after = hashlib.file_digest(video.open("rb"), "sha256").hexdigest()
            if before != after:
                raise RuntimeError("Input video changed")
            report["checks"]["input_preserved_and_wav_removed"] = {"passed": True}
        report["automated_checks_passed"] = True
    except Exception as exc:
        report["automated_checks_passed"] = False
        report["error"] = str(exc)
        raise
    finally:
        (artifacts / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(artifacts / "report.json")


if __name__ == "__main__":
    main()
