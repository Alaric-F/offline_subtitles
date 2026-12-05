from pathlib import Path
import subprocess
import sys
import time

import pytest


ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize('chunks,close_input,expected_cancelled', [
    ([b'ca', b'ncel\r', b'\n'], False, True),
    ([b'ignored\n', b'cancel\n'], False, True),
    ([b'cancel'], True, True),
    ([], True, False),
])
def test_cancel_reader_handles_fragmented_commands_and_eof(chunks, close_input, expected_cancelled):
    script = f'''
import threading
from subtitle_app import worker
reader = threading.Thread(target=worker.watch_cancel, daemon=True)
reader.start()
print("ready", flush=True)
if {expected_cancelled!r}:
    assert worker.CANCELLED.wait(5), "Cancel command was not received"
else:
    reader.join(5)
    assert not reader.is_alive(), "Cancel reader did not stop at EOF"
    assert not worker.CANCELLED.is_set()
'''
    process = subprocess.Popen([sys.executable, '-c', script], cwd=ROOT,
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        assert process.stdout.readline().strip() == b'ready'
        for chunk in chunks:
            process.stdin.write(chunk)
            process.stdin.flush()
            if b'\n' not in chunk:
                time.sleep(.05)
                assert process.poll() is None
        if close_input:
            process.stdin.close()
        process.wait(timeout=10)
        assert process.returncode == 0, process.stderr.read().decode(errors='replace')
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        for stream in (process.stdin, process.stdout, process.stderr):
            stream.close()


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows native DLL and pipe regression')
def test_numpy_import_completes_while_cancel_pipe_stays_open():
    # Keep stdin open throughout import. communicate() would close it and mask
    # the Windows DLL initialization deadlock reported in numpy/numpy#24290.
    script = '''
import threading
import time
from subtitle_app.worker import watch_cancel
threading.Thread(target=watch_cancel, daemon=True).start()
time.sleep(.2)
import numpy
print("numpy imported", flush=True)
'''
    process = subprocess.Popen([sys.executable, '-c', script], cwd=ROOT,
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        process.wait(timeout=45)
        assert process.returncode == 0, process.stderr.read().decode(errors='replace')
        assert process.stdout.read().strip() == b'numpy imported'
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        for stream in (process.stdin, process.stdout, process.stderr):
            stream.close()
