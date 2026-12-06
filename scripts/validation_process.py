"""Capture worker protocol output with stdin open and bounded process cleanup."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import threading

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
        if sys.platform == "win32":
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

