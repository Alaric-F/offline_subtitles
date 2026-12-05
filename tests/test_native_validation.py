import sys

import pytest

from scripts import verify_native_windows as validation


def test_validation_keeps_stdin_open_and_drains_both_output_pipes(tmp_path):
    script = tmp_path / "pipe_worker.py"
    script.write_text(
        "import json,sys,threading,time\n"
        "closed=threading.Event()\n"
        "def reader():\n"
        "    sys.stdin.read(1)\n"
        "    closed.set()\n"
        "threading.Thread(target=reader,daemon=True).start()\n"
        "time.sleep(.15)\n"
        "assert not closed.is_set(), 'stdin reached EOF before initialization'\n"
        "sys.stdout.write('x'*200000+'\\n')\n"
        "sys.stdout.flush()\n"
        "sys.stderr.write('y'*200000+'\\n')\n"
        "sys.stderr.flush()\n"
        "print(json.dumps({'type':'ready'}),flush=True)\n",
        encoding="utf-8",
    )
    checks = {}
    events = validation.run_command("pipes", [sys.executable, script], tmp_path, checks, timeout=10)
    assert events == [{"type": "ready"}]
    assert checks["pipes"]["passed"]
    assert (tmp_path / "pipes.stdout.log").stat().st_size > 200000
    assert (tmp_path / "pipes.stderr.log").stat().st_size > 200000


def test_validation_timeout_preserves_partial_logs(tmp_path, monkeypatch):
    def stop(process):
        process.kill()
        process.wait(timeout=5)

    monkeypatch.setattr(validation, "stop_process_tree", stop)
    checks = {}
    with pytest.raises(TimeoutError):
        validation.run_command(
            "timeout", [sys.executable, "-c", "import time; print('before timeout',flush=True); time.sleep(10)"],
            tmp_path, checks, timeout=.5,
        )
    assert checks["timeout"]["timed_out"]
    assert not checks["timeout"]["passed"]
    assert "before timeout" in (tmp_path / "timeout.stdout.log").read_text()
