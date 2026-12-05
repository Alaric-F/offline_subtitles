"""Qt offscreen state tests; these do not certify Windows drag-and-drop/DPI."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import json
from pathlib import Path
import sys
import time
from types import SimpleNamespace
import pytest
from PySide6.QtCore import QProcess
from PySide6.QtWidgets import QApplication
from subtitle_app.gui import Window


@pytest.fixture(scope='module')
def app():
    return QApplication.instance() or QApplication([])


def pump(app, predicate, timeout=12):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        app.processEvents()
        if predicate():
            return
        time.sleep(.01)
    raise AssertionError('Qt process did not reach expected state')


def test_probe_error_restores_controls(app, tmp_path):
    window = Window()
    bad = tmp_path / 'broken.mp4'
    bad.write_text('not a video')
    window.load_video(bad)
    assert not window.choose.isEnabled()
    pump(app, lambda: window.process is None)
    assert window.choose.isEnabled()
    assert not window.start.isEnabled()
    assert '失败' in window.status.text()
    assert window.log.toPlainText()
    window.close()


def test_force_cancel_stops_busy_worker_and_restores_controls(app, tmp_path):
    # Use a real worker running a CPU loop, ignoring cooperative cancellation.
    # Windows taskkill and Linux process-group behavior are exercised on the host OS only.
    window = Window()
    script = tmp_path / 'busy.py'
    script.write_text('import os,sys,time\n'
                      'if sys.platform != "win32": os.setsid()\n'
                      'print("ready", flush=True)\n'
                      'while True: time.sleep(.1)\n')
    process = QProcess(window)
    window.process = process
    window.kind = 'worker'
    process.setProgram(sys.executable)
    process.setArguments([str(script)])
    process.readyReadStandardOutput.connect(window.read_stdout)
    process.readyReadStandardError.connect(window.read_stderr)
    process.finished.connect(window.finished)
    process.start()
    pump(app, lambda: 'ready' in window.log.toPlainText())
    window.cancel_job()
    window.force_stop()
    pump(app, lambda: window.process is None)
    assert window.status.text() == '任务已取消'
    assert window.choose.isEnabled()
    assert not window.cancel.isEnabled()
    window.close()


def test_incomplete_success_protocol_is_an_error(app):
    window = Window()
    window.kind = 'worker'
    window.finished(0, QProcess.NormalExit)
    assert '失败' in window.status.text()
    assert window.progress.value() == 0
    window.close()


def test_progress_stages_are_logged_once_with_actual_device(app):
    window = Window()
    events = [
        dict(type='progress', stage='初始化 PyTorch 推理引擎', percent=14),
        dict(type='progress', stage='语音转录 · cpu', percent=15),
        dict(type='progress', stage='语音转录 · cpu', percent=16),
    ]
    output = b''.join((json.dumps(event) + '\n').encode() for event in events)
    window.process = SimpleNamespace(readAllStandardOutput=lambda: output)
    window.read_stdout()
    assert window.log.toPlainText().count('初始化 PyTorch 推理引擎') == 1
    assert window.log.toPlainText().count('语音转录 · cpu') == 1
    assert window.status.text() == '语音转录 · cpu'
    assert window.progress.value() == 16
    window.process = None
    window.close()
