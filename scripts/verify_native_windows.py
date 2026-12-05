"""Validate the development C++ host and its separately frozen CPU backend."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import threading

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.verify_windows import file_sha256, protocol_events, stop_process_tree
from scripts.verify_native_ui import verify as verify_native_ui


def run_command(name, command, output, checks, cwd=None, timeout=300):
    record = {"passed": False, "returncode": None, "stdin": "pipe_kept_open_until_exit"}
    checks[name] = record
    stdout_lines, stderr_lines, reader_errors = [], [], []

    def drain(stream, log, lines):
        try:
            for line in stream:
                log.write(line)
                log.flush()
                lines.append(line)
        except Exception as error:
            reader_errors.append(str(error))

    timed_out = False
    with (output / f"{name}.stdout.log").open("w", encoding="utf-8") as stdout_log, \
         (output / f"{name}.stderr.log").open("w", encoding="utf-8") as stderr_log:
        process = subprocess.Popen(
            [str(value) for value in command], cwd=cwd,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
        )
        readers = [
            threading.Thread(target=drain, args=(process.stdout, stdout_log, stdout_lines), daemon=True),
            threading.Thread(target=drain, args=(process.stderr, stderr_log, stderr_lines), daemon=True),
        ]
        for reader in readers:
            reader.start()
        try:
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            record["timed_out"] = True
            stop_process_tree(process)
        finally:
            if process.poll() is None:
                stop_process_tree(process)
            process.stdin.close()
            for reader in readers:
                reader.join(timeout=10)
            record["returncode"] = process.returncode
            if any(reader.is_alive() for reader in readers):
                raise RuntimeError("Output capture did not finish after process exit")
            process.stdout.close()
            process.stderr.close()
    if timed_out:
        raise TimeoutError(f"{name} exceeded {timeout} seconds")
    if reader_errors:
        raise RuntimeError("Output capture failed: " + "; ".join(reader_errors))
    if process.returncode:
        raise RuntimeError(f"{name} failed: {''.join(stderr_lines)[-2000:]} {''.join(stdout_lines)[-1000:]}")
    record["passed"] = True
    return protocol_events("".join(stdout_lines))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--layout", type=Path, required=True)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--sample-video", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if sys.platform != "win32":
        raise SystemExit("Native Windows validation requires Windows.")
    layout = args.layout.resolve(strict=True)
    model = args.model.resolve(strict=True)
    video = args.sample_video.resolve(strict=True)
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    worker = layout / "backends/whisper/subtitle-worker.exe"
    host = layout / "offline-subtitles-native.exe"
    report = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "execution": "NATIVE_DEVELOPMENT_BUILD", "platform": platform.platform(),
        "checks": {}, "manual_gpu_and_clean_machine_acceptance": "NOT_RUN",
    }

    def run(name, command, cwd=None, timeout=300):
        return run_command(name, command, output, report["checks"], cwd=cwd, timeout=timeout)

    try:
        assert worker.is_file() and host.is_file(), "Missing host or backend"
        runtime = worker.parent / "_internal"
        assert not (runtime / "PySide6").exists() and not (runtime / "shiboken6").exists()
        assert not list(runtime.rglob("Qt6*.dll")), "Qt runtime found in the worker component"
        report["checks"]["worker_without_qt"] = {"passed": True}
        capabilities = run("capabilities", [worker, "--capabilities"], cwd=layout)
        capability = next(event for event in capabilities if event["type"] == "capabilities")
        assert capability["protocol_version"] == 1 and capability["supports_model_path"]
        assert "whisper" in capability["recognizers"] and "pt" in capability["model_formats"]
        run("assets_and_imports", [worker, "--self-check", "--deep"], cwd=layout, timeout=600)
        model_before = file_sha256(model)
        video_before = file_sha256(video)
        with tempfile.TemporaryDirectory(prefix="native-custom-model-") as directory:
            scratch = Path(directory)
            custom = scratch / "自定义 模型.pt"
            shutil.copyfile(model, custom)
            events = run("custom_model_inference", [worker, "--model-check", "--model-path", custom],
                         cwd=scratch, timeout=900)
            checked = next(event for event in events if event["type"] == "model_check")
            assert checked["model"] == custom.name and checked["whisper_inference_completed"]
            job = output / "job"
            job.mkdir()
            config = {
                "video": str(video), "output_dir": str(job), "track": 2,
                "language": "en", "model": "base", "model_path": str(custom),
                "recognizer": "whisper", "device": "cpu", "keep_wav": False,
                "markers": [">>", "[LAUGH]", "[MUSIC]"],
            }
            config_path = job / "job.json"
            config_path.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
            events = run("custom_model_sample_video", [worker, "--worker", config_path], cwd=scratch, timeout=900)
            done = next(event for event in events if event["type"] == "done")
            subtitle = Path(done["output"])
            assert subtitle.parent == job and subtitle.read_text(encoding="utf-8-sig").strip()
            assert done["segments"] > 0 and not (job / "audio.wav").exists()
            assert file_sha256(custom) == model_before
        assert file_sha256(model) == model_before
        assert file_sha256(video) == video_before
        report["checks"]["model_and_input_preserved"] = {"passed": True}
        screenshot = output / "native-gui-smoke.bmp"
        run("native_gui_launch", [host, "--gui-smoke", screenshot], cwd=layout, timeout=60)
        assert screenshot.is_file() and screenshot.stat().st_size > 54
        with screenshot.open("rb") as image:
            assert image.read(2) == b"BM"
        report["checks"]["native_gui_capture"] = {"passed": True}
        gui_report = verify_native_ui(layout, model, video, output / "native-ui", track=2, repeat=2, cancel=True)
        report["checks"]["native_gui_real_tasks"] = {
            "passed": gui_report["passed"], "runs": gui_report["runs"],
            "window_visible_seconds": gui_report["window_visible_seconds"],
            "component_ready_seconds": gui_report["component_ready_seconds"],
            "ux_checks": gui_report["checks"],
        }
        report["automated_checks_passed"] = True
    except Exception as error:
        report["automated_checks_passed"] = False
        report["error"] = str(error)
        raise
    finally:
        (output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(output / "report.json")


if __name__ == "__main__":
    main()
