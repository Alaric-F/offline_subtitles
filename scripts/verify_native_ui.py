"""Drive the packaged Win32 app through media selection, Run and Cancel.

Uses public window messages and actual controls, with the real frozen worker.
Private-media callers must keep this script's output directory private.
"""
from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


class WindowsUI:
    def __init__(self):
        self.user = ctypes.WinDLL('user32', use_last_error=True)
        self.kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        self.callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        self.user.EnumWindows.argtypes = [self.callback, wintypes.LPARAM]
        self.user.EnumChildWindows.argtypes = [wintypes.HWND, self.callback, wintypes.LPARAM]
        self.user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        self.user.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        self.user.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        self.user.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        self.user.IsWindowEnabled.argtypes = [wintypes.HWND]
        self.user.IsWindowVisible.argtypes = [wintypes.HWND]
        self.user.IsWindowVisible.restype = wintypes.BOOL
        self.user.GetDlgCtrlID.argtypes = [wintypes.HWND]
        self.user.GetParent.argtypes = [wintypes.HWND]
        self.user.GetParent.restype = wintypes.HWND
        self.user.SendMessageTimeoutW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM,
            wintypes.LPARAM, wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)]
        self.user.SendMessageTimeoutW.restype = wintypes.LPARAM
        self.user.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        self.user.PostMessageW.restype = wintypes.BOOL
        self.kernel.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
        self.kernel.GlobalAlloc.restype = wintypes.HANDLE
        self.kernel.GlobalLock.argtypes = [wintypes.HANDLE]
        self.kernel.GlobalLock.restype = ctypes.c_void_p
        self.kernel.GlobalUnlock.argtypes = [wintypes.HANDLE]
        self.kernel.GlobalUnlock.restype = wintypes.BOOL
        self.kernel.GlobalFlags.argtypes = [wintypes.HANDLE]
        self.kernel.GlobalFlags.restype = wintypes.UINT
        self.kernel.GlobalFree.argtypes = [wintypes.HANDLE]
        self.kernel.GlobalFree.restype = wintypes.HANDLE

    def text(self, window):
        size = self.user.GetWindowTextLengthW(window) + 1
        result = ctypes.create_unicode_buffer(size)
        self.user.GetWindowTextW(window, result, size)
        return result.value

    def windows(self, parent=None):
        result = []
        @self.callback
        def collect(window, _):
            result.append(window)
            return True
        if parent is None:
            self.user.EnumWindows(collect, 0)
        else:
            self.user.EnumChildWindows(parent, collect, 0)
        return result

    def main_window(self, pid):
        for window in self.windows():
            owner = wintypes.DWORD()
            self.user.GetWindowThreadProcessId(window, ctypes.byref(owner))
            name = ctypes.create_unicode_buffer(128)
            self.user.GetClassNameW(window, name, 128)
            if owner.value == pid and name.value == 'OfflineSubtitlesNativeHost' and self.user.IsWindowVisible(window):
                return window
        return None

    def control(self, parent, *, caption=None, control_id=None):
        for child in self.windows(parent):
            if control_id is not None and self.user.GetDlgCtrlID(child) == control_id:
                return child
            if caption is not None and self.text(child) == caption:
                return child
        return None

    def send(self, window, message, wparam=0, lparam=0):
        result = ctypes.c_size_t()
        if not self.user.SendMessageTimeoutW(window, message, wparam, lparam, 2, 5000, ctypes.byref(result)):
            raise RuntimeError('Native window stopped responding to control input')
        return result.value

    def click(self, control):
        if not control or not self.user.IsWindowEnabled(control):
            raise RuntimeError('Required native button is disabled')
        self.send(control, 0xF5)  # BM_CLICK, routes through the real command handler.

    def static_texts(self, window):
        result = []
        for child in self.windows(window):
            name = ctypes.create_unicode_buffer(32)
            self.user.GetClassNameW(child, name, 32)
            if name.value.lower() == 'static':
                value = self.text(child)
                if value:
                    result.append(value)
        return result

    def drop_media(self, window, path):
        # DROPFILES (20 bytes), followed by a double-NUL Unicode filename list.
        import struct
        payload = struct.pack('<IiiII', 20, 0, 0, 0, 1) + (str(path) + '\0\0').encode('utf-16-le')
        handle = self.kernel.GlobalAlloc(0x42, len(payload))
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        address = self.kernel.GlobalLock(handle)
        if not address:
            error = ctypes.get_last_error()
            self.kernel.GlobalFree(handle)
            raise ctypes.WinError(error)
        try:
            ctypes.memmove(address, payload, len(payload))
        except BaseException:
            self.kernel.GlobalUnlock(handle)
            self.kernel.GlobalFree(handle)
            raise
        self.kernel.GlobalUnlock(handle)
        # PostMessage's cross-process WM_DROPFILES path copies the HGLOBAL into
        # the target process. SendMessageTimeout does not perform that transfer.
        # Success consumes the local block; the app frees its copy with DragFinish.
        if not self.user.PostMessageW(window, 0x233, handle, 0):
            error = ctypes.get_last_error()
            # Failure may occur before or after the internal global-data copy.
            # Free only a block that still exists in this process.
            if self.kernel.GlobalFlags(handle) != 0x8000:  # GMEM_INVALID_HANDLE
                self.kernel.GlobalFree(handle)
            raise ctypes.WinError(error)

    def select_track(self, window, track):
        combo = self.control(window, control_id=105)
        for index in range(self.send(combo, 0x146)):  # CB_GETCOUNT
            value = ctypes.create_unicode_buffer(4096)
            self.send(combo, 0x148, index, ctypes.addressof(value))  # CB_GETLBTEXT
            if value.value.startswith(f'#{track} ·'):
                self.send(combo, 0x14E, index)  # CB_SETCURSEL
                self.send(self.user.GetParent(combo), 0x111, 105 | (1 << 16), combo)
                return
        raise RuntimeError(f'Native UI did not expose stream {track}')


def wait_for(predicate, process, timeout, description):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        if process.poll() is not None:
            raise RuntimeError(f'Native app exited while {description}: {process.returncode}')
        time.sleep(.1)
    raise TimeoutError(f'Timed out while {description}')


def verify(layout, model, sample, output, *, track=2, repeat=2, cancel=True, timeout=1800):
    import psutil
    layout, model, sample, output = [Path(p).resolve() for p in (layout, model, sample, output)]
    output.mkdir(parents=True, exist_ok=False)
    result_dir = output / 'subtitles'
    result_dir.mkdir()
    settings = Path(os.environ['LOCALAPPDATA']) / 'OfflineSubtitles/settings.json'
    previous = settings.read_bytes() if settings.exists() else None
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(json.dumps({'schema': 1, 'backend': str(layout / 'backends/whisper/subtitle-worker.exe'),
        'model': str(model), 'output': str(result_dir), 'device': 'cpu', 'language': 'en', 'keep_wav': False}), encoding='utf-8')
    original = digest(sample)
    report = {'mode': 'real_native_gui_and_frozen_cpu_worker', 'runs': [], 'passed': False,
              'gpu': 'NOT_RUN', 'interaction': 'Win32 media drop, track selection, Run/Cancel buttons'}
    process = None
    try:
        ui = WindowsUI()
        process = subprocess.Popen([str(layout / 'offline-subtitles-native.exe')], cwd=layout,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        app = psutil.Process(process.pid)
        window = wait_for(lambda: ui.main_window(process.pid), process, 30, 'starting the native window')
        generate = wait_for(lambda: ui.control(window, caption='生成字幕'), process, 30, 'creating the Run button')
        stop = wait_for(lambda: ui.control(window, caption='取消任务'), process, 30, 'creating the Cancel button')
        ui.drop_media(window, sample)
        wait_for(lambda: ui.user.IsWindowEnabled(generate), process, 30, 'probing media')
        ui.select_track(window, track)
        for index in range(repeat + int(cancel)):
            is_cancel = index == repeat
            before = set(result_dir.iterdir())
            started = time.monotonic()
            ui.click(generate)
            job = wait_for(lambda: next((p for p in result_dir.iterdir() if p.is_dir() and p not in before), None),
                process, 15, 'creating the GUI task')
            log = job / 'run.log'
            peak = 0
            request_time = None
            deadline = started + timeout
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    raise RuntimeError('Native GUI crashed during recognition')
                children = app.children(recursive=True)
                for child in children:
                    try:
                        memory = child.memory_info()
                        peak = max(peak, memory.rss, getattr(memory, 'peak_wset', 0))
                    except psutil.NoSuchProcess:
                        pass
                text = log.read_text(encoding='utf-8', errors='replace') if log.exists() else ''
                if is_cancel and request_time is None and '语音转录' in text:
                    ui.click(stop)
                    request_time = time.monotonic()
                if ui.user.IsWindowEnabled(generate) and not children:
                    break
                time.sleep(.1)
            else:
                raise TimeoutError('Native GUI task exceeded validation deadline')
            subtitles = list(job.glob('*.srt'))
            elapsed = time.monotonic() - started
            entry = {'cancel': is_cancel, 'elapsed_seconds': round(elapsed, 3), 'peak_worker_rss_bytes': peak,
                     'ui_ready_for_repeat': bool(ui.user.IsWindowEnabled(generate)), 'remaining_children': len(app.children(recursive=True))}
            labels = ui.static_texts(window)
            if is_cancel:
                state = next((value for value in labels if value.startswith(('任务已取消', '任务已强制结束'))), None)
                assert state, f'Native GUI did not confirm cancellation: {labels}'
                assert request_time is not None and not subtitles, 'GUI cancellation produced subtitles or was not exercised'
                entry['cancel_exit_seconds'] = round(time.monotonic() - request_time, 3)
                assert entry['cancel_exit_seconds'] < 12, 'Cancellation failed to stop the process tree'
            else:
                state = next((value for value in labels if value == '字幕生成完成'), None)
                assert state, f'Native GUI did not confirm success: {labels}'
                assert len(subtitles) == 1 and subtitles[0].read_text(encoding='utf-8-sig').strip(), 'GUI did not produce subtitles'
                assert not (job / 'audio.wav').exists(), 'Success left an unrequested WAV'
                entry['subtitle_bytes'] = subtitles[0].stat().st_size
            entry['ui_terminal_state'] = state
            assert digest(sample) == original, 'Input changed during native GUI processing'
            report['runs'].append(entry)
        # The report records terminal states above; this step only verifies clean shutdown.
        ui.user.PostMessageW(window, 0x10, 0, 0)  # WM_CLOSE
        process.wait(timeout=15)
        assert process.returncode == 0
        report['passed'] = True
    except Exception as error:
        report['error'] = str(error)
        raise
    finally:
        if process is not None and process.poll() is None:
            subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'], capture_output=True)
            process.wait(timeout=15)
        if previous is None:
            settings.unlink(missing_ok=True)
        else:
            settings.write_bytes(previous)
        (output / 'native-ui-report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--layout', type=Path, required=True)
    parser.add_argument('--model', type=Path, required=True)
    parser.add_argument('--sample', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--track', type=int, default=2)
    parser.add_argument('--repeat', type=int, default=2)
    parser.add_argument('--skip-cancel', action='store_true')
    args = parser.parse_args()
    if sys.platform != 'win32':
        parser.error('This verification requires Windows')
    print(json.dumps(verify(args.layout, args.model, args.sample, args.output, track=args.track,
        repeat=args.repeat, cancel=not args.skip_cancel), ensure_ascii=False))
