"""UX acceptance for the real packaged Win32 app and frozen CPU worker.

Uses public window messages and actual controls, with the real frozen worker.
repeat=2 covers default output, No, custom output/filename, Yes and repetition.
repeat=1 runs long private audio once, then tests No and real cancellation.
SUBTITLE_APP_DATA isolates settings/logs/cache; no normal user settings change.
Private-media callers must keep reports, logs and subtitles private. The script
removes only its own media copy after verification, never the original input.
"""
from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

OUTPUT_EDIT = 110
OUTPUT_FILENAME = 117
IDYES, IDNO = 6, 7
WM_SETTEXT, WM_GETTEXT, WM_GETTEXTLENGTH = 0x0C, 0x0D, 0x0E


class GUIThreadInfo(ctypes.Structure):
    _fields_ = [('cbSize', wintypes.DWORD), ('flags', wintypes.DWORD),
                ('hwndActive', wintypes.HWND), ('hwndFocus', wintypes.HWND),
                ('hwndCapture', wintypes.HWND), ('hwndMenuOwner', wintypes.HWND),
                ('hwndMoveSize', wintypes.HWND), ('hwndCaret', wintypes.HWND),
                ('rcCaret', wintypes.RECT)]


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def fingerprint(path):
    if Path(path).is_dir():
        return {str(p.relative_to(path)): fingerprint(p) for p in sorted(Path(path).rglob('*')) if p.is_file()}
    content = digest(path)
    info = Path(path).stat()
    return {'sha256': content, 'size': info.st_size, 'modified_ns': info.st_mtime_ns, 'file_id': info.st_ino}


def safe_fingerprint(path):
    try:
        return fingerprint(path)
    except OSError:
        return None


class WindowsUI:
    def __init__(self):
        self.user = ctypes.WinDLL('user32', use_last_error=True)
        self.kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        self.callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        self.user.EnumWindows.argtypes = [self.callback, wintypes.LPARAM]
        self.user.EnumChildWindows.argtypes = [wintypes.HWND, self.callback, wintypes.LPARAM]
        self.user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        self.user.GetWindowThreadProcessId.restype = wintypes.DWORD
        self.user.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        self.user.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        self.user.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        self.user.IsWindowEnabled.argtypes = [wintypes.HWND]
        self.user.IsWindowVisible.argtypes = [wintypes.HWND]
        self.user.IsWindowVisible.restype = wintypes.BOOL
        self.user.GetDlgCtrlID.argtypes = [wintypes.HWND]
        self.user.GetDlgItem.argtypes = [wintypes.HWND, ctypes.c_int]
        self.user.GetDlgItem.restype = wintypes.HWND
        self.user.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
        self.user.GetWindowLongPtrW.restype = wintypes.LPARAM
        self.user.GetGUIThreadInfo.argtypes = [wintypes.DWORD, ctypes.POINTER(GUIThreadInfo)]
        self.user.GetGUIThreadInfo.restype = wintypes.BOOL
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
        self.kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
            ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        self.kernel.CreateFileW.restype = wintypes.HANDLE
        self.kernel.ReadFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
        self.kernel.ReadFile.restype = wintypes.BOOL
        self.kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        self.kernel.CloseHandle.restype = wintypes.BOOL

    def task_status(self, marker):
        # Permit atomic marker replacement while observing the current job.
        # A normal CRT file open can deny deletion and interfere with MoveFileEx.
        handle = self.kernel.CreateFileW(str(marker), 0x80000000, 7, None, 3, 0, None)
        if handle == ctypes.c_void_p(-1).value:
            error = ctypes.get_last_error()
            if error in (2, 3, 32):
                return None
            raise ctypes.WinError(error)
        try:
            content = ctypes.create_string_buffer(4096)
            size = wintypes.DWORD()
            if not self.kernel.ReadFile(handle, content, len(content), ctypes.byref(size), None):
                raise ctypes.WinError(ctypes.get_last_error())
            return json.loads(content.raw[:size.value]).get('status')
        finally:
            self.kernel.CloseHandle(handle)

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

    def dialog(self, pid, title=None):
        for window in self.windows():
            owner = wintypes.DWORD()
            self.user.GetWindowThreadProcessId(window, ctypes.byref(owner))
            name = ctypes.create_unicode_buffer(128)
            self.user.GetClassNameW(window, name, 128)
            if owner.value == pid and name.value == '#32770' and self.user.IsWindowVisible(window):
                if title is None or self.text(window) == title:
                    return window
        return None

    def set_edit(self, control, value):
        if not control or not self.user.IsWindowEnabled(control):
            raise RuntimeError('Required native edit control is disabled')
        buffer = ctypes.create_unicode_buffer(str(value))
        if not self.send(control, WM_SETTEXT, 0, ctypes.addressof(buffer)):
            raise RuntimeError('Native edit rejected text')
        if self.edit_text(control) != str(value):
            raise RuntimeError('Native edit text did not match the requested value')

    def edit_text(self, control):
        # GetWindowTextW cannot retrieve another process's Edit buffer.
        size = self.send(control, WM_GETTEXTLENGTH) + 1
        if size > 32768:
            raise RuntimeError('Unexpectedly large native edit value')
        buffer = ctypes.create_unicode_buffer(size)
        self.send(control, WM_GETTEXT, size, ctypes.addressof(buffer))
        return buffer.value

    def focus(self, window):
        thread = self.user.GetWindowThreadProcessId(window, None)
        info = GUIThreadInfo()
        info.cbSize = ctypes.sizeof(info)
        if not self.user.GetGUIThreadInfo(thread, ctypes.byref(info)):
            raise ctypes.WinError(ctypes.get_last_error())
        return info.hwndFocus

    def send(self, window, message, wparam=0, lparam=0):
        result = ctypes.c_size_t()
        if not self.user.SendMessageTimeoutW(window, message, wparam, lparam, 2, 5000, ctypes.byref(result)):
            raise RuntimeError('Native window stopped responding to control input')
        return result.value

    def click(self, control):
        if not control or not self.user.IsWindowEnabled(control):
            raise RuntimeError('Required native button is disabled')
        self.send(control, 0xF5)  # BM_CLICK, routes through the real command handler.

    def post_click(self, control):
        if not control or not self.user.IsWindowEnabled(control):
            raise RuntimeError('Required native button is disabled')
        # Generate can open a modal confirmation. A synchronous BM_CLICK would
        # block the driver until that confirmation closes, preventing interaction.
        if not self.user.PostMessageW(control, 0xF5, 0, 0):
            raise ctypes.WinError(ctypes.get_last_error())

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
            size = self.send(combo, 0x149, index) + 1  # CB_GETLBTEXTLEN
            if size > 32768:
                raise RuntimeError('Invalid native track label length')
            value = ctypes.create_unicode_buffer(size)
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


def verify(layout, model, sample, output, *, track=2, repeat=2, cancel=True, timeout=1800, recognizer='qwen3'):
    import psutil
    if repeat < 1:
        raise ValueError('At least one completed recognition run is required')
    layout, model, sample = [Path(p).resolve(strict=True) for p in (layout, model, sample)]
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=False)
    media_dir = output / 'video-directory'
    custom_dir = output / 'custom-output'
    data = output / 'isolated-app-data'
    for directory in (media_dir, custom_dir, data):
        directory.mkdir()
    media = media_dir / sample.name
    shutil.copy2(sample, media)
    settings = data / 'settings-qwen3.json'
    settings.write_text(json.dumps({'schema': 1, 'backend': str(layout / 'backends' / recognizer / 'subtitle-worker.exe'),
        'model': str(model), 'output': '', 'device': 'cpu', 'language': 'en', 'keep_wav': False}), encoding='utf-8')
    model_guard = model.parent
    original, original_model, original_copy = fingerprint(sample), fingerprint(model_guard), fingerprint(media)
    assert original_copy['sha256'] == original['sha256']
    env = os.environ.copy()
    env['SUBTITLE_APP_DATA'] = str(data)
    report = {'mode': 'real_native_ux_gui_and_frozen_cpu_worker', 'runs': [], 'checks': {}, 'passed': False,
              'gpu': 'NOT_RUN', 'interaction': 'Real media drop, Edit controls, Run/Cancel and overwrite dialog buttons',
              'requested_completed_runs': repeat, 'cancel_requested': cancel,
              'custom_output_cases': 'RUN' if repeat >= 2 else 'NOT_RUN_SINGLE_LONG_AUDIO',
              'settings_logs_cache_isolated_by': 'SUBTITLE_APP_DATA',
              'private_output_notice': 'Logs and subtitles may contain private media content; do not publish private runs.'}
    process = None

    def configs():
        return set((data / 'logs').glob('*/job.json'))

    def terminal(ui, window, cancelled):
        labels = ui.static_texts(window)
        state = next((value for value in labels if value.startswith(('任务已取消', '任务已强制结束'))), None) if cancelled else \
            next((value for value in labels if value.startswith('字幕生成完成')), None)
        if not state:
            raise AssertionError(f'Native UI did not confirm the expected terminal state: {labels}')
        elapsed = next((value for value in labels if value.startswith('已用 ')), None)
        if elapsed is None:
            raise AssertionError('Native UI did not expose its elapsed-time line')
        return state, elapsed

    try:
        ui = WindowsUI()
        startup_started = time.monotonic()
        process = subprocess.Popen([str(layout / 'offline-subtitles-native.exe')], cwd=layout,
            env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        app = psutil.Process(process.pid)
        window = wait_for(lambda: ui.main_window(process.pid), process, 30, 'starting the native window')
        report['window_visible_seconds'] = round(time.monotonic() - startup_started, 3)
        def ready_model_control():
            control = ui.control(window, control_id=103)
            return control if control and ui.user.IsWindowEnabled(control) else None
        wait_for(ready_model_control, process, 30, 'completing component capability discovery')
        report['component_ready_seconds'] = round(time.monotonic() - startup_started, 3)
        report['startup_poll_interval_seconds'] = .1
        report['component_ready_definition'] = 'Model edit enabled after capability discovery; excludes inference library/model weight loading'
        generate = wait_for(lambda: ui.control(window, caption='生成字幕'), process, 30, 'creating the Run button')
        stop = wait_for(lambda: ui.control(window, caption='取消任务'), process, 30, 'creating the Cancel button')
        output_edit = wait_for(lambda: ui.control(window, control_id=OUTPUT_EDIT), process, 30, 'creating the output directory edit')
        name_edit = wait_for(lambda: ui.control(window, control_id=OUTPUT_FILENAME), process, 30, 'creating the subtitle filename edit')
        assert ui.control(window, control_id=109) is None, 'Removed marker edit is still present'
        assert not any('清理标记' in value for value in ui.static_texts(window)), 'Marker label is still visible'
        ui.drop_media(window, media)
        wait_for(lambda: ui.user.IsWindowEnabled(generate), process, 30, 'probing media')
        wait_for(lambda: not app.children(recursive=True), process, 10, 'finishing media probing')
        ui.select_track(window, track)
        default_target = media.with_suffix('.srt')
        assert ui.edit_text(name_edit) == default_target.name, 'Default subtitle filename does not follow media stem'
        assert ui.edit_text(output_edit) == '', 'Default output was not the media directory'
        report['checks']['default_filename_and_hidden_cleanup'] = True

        def overwrite_dialog(target):
            dialog = wait_for(lambda: ui.dialog(process.pid, '确认覆盖字幕'), process, 10, 'opening overwrite confirmation')
            prompt = '\n'.join(ui.static_texts(dialog))
            assert str(target) in prompt, f'Overwrite confirmation omitted the complete target path: {prompt}'
            yes = ui.user.GetDlgItem(dialog, IDYES)
            no = ui.user.GetDlgItem(dialog, IDNO)
            assert yes and no, 'Overwrite confirmation did not expose Yes and No buttons'
            def defaults_to_no():
                default = ui.send(dialog, 0x400)  # DM_GETDEFID, scalar result only.
                default_id = default & 0xFFFF if default >> 16 == 0x534B else None  # DC_HASDEFID
                return default_id == IDNO or ui.user.GetWindowLongPtrW(no, -16) & 0xF == 1
            wait_for(defaults_to_no, process, 3, 'checking overwrite default No')
            return dialog, yes, no

        def decline_overwrite(target):
            before_state = fingerprint(target)
            before_jobs = configs()
            ui.post_click(generate)
            _, _, no = overwrite_dialog(target)
            assert not app.children(recursive=True), 'Recognition started before overwrite confirmation'
            assert configs() == before_jobs, 'A task was created before overwrite confirmation'
            ui.click(no)
            wait_for(lambda: not ui.dialog(process.pid), process, 10, 'closing declined overwrite confirmation')
            wait_for(lambda: ui.focus(window) == name_edit, process, 5, 'returning focus to the filename edit')
            # The modal dialog restores focus before start_job resumes and sets
            # its status. Observe that final UI state before checking the result.
            wait_for(lambda: '已保留现有字幕，请修改文件名后重试' in ui.static_texts(window),
                     process, 5, 'showing the declined-overwrite status')
            assert fingerprint(target) == before_state, 'Declining overwrite changed the existing subtitle'
            assert configs() == before_jobs and not app.children(recursive=True), 'Declining overwrite started a task'
            report['checks']['overwrite_no_default_and_preservation'] = True

        protected_subtitles = {}

        def assert_preserved():
            assert fingerprint(sample) == original and fingerprint(media) == original_copy, 'Input changed during native GUI processing'
            assert fingerprint(model_guard) == original_model, 'User model changed during native GUI processing'
            for subtitle, before_state in protected_subtitles.items():
                assert fingerprint(subtitle) == before_state, f'An unrelated or protected subtitle changed: {subtitle}'

        def new_config(before_jobs):
            dialog = ui.dialog(process.pid)
            if dialog:
                raise RuntimeError(f'Unexpected native dialog: {ui.text(dialog)} {ui.static_texts(dialog)}')
            candidates = configs() - before_jobs
            assert len(candidates) <= 1, 'One button click created multiple tasks'
            for path in candidates:
                try:
                    return path, json.loads(path.read_text(encoding='utf-8'))
                except (OSError, json.JSONDecodeError):
                    pass  # The file may be visible before its final write completes.
            return None

        def reject_changed_confirmation_target():
            target = custom_dir / '确认期间被修改.srt'
            target.write_text('1\n00:00:00,000 --> 00:00:01,000\nORIGINAL CONFIRMATION CONTENT\n', encoding='utf-8-sig')
            expected = fingerprint(target)
            ui.set_edit(output_edit, custom_dir)
            ui.set_edit(name_edit, target.name)
            before_jobs = configs()
            ui.post_click(generate)
            _, yes, _ = overwrite_dialog(target)
            # Simulate an external edit while the actual confirmation is visible.
            # No task config/debug hook is supplied by this driver.
            target.write_text('1\n00:00:00,000 --> 00:00:01,000\nEXTERNAL EDIT WHILE CONFIRMATION OPEN\n', encoding='utf-8-sig')
            changed = fingerprint(target)
            assert changed['sha256'] != expected['sha256']
            ui.click(yes)
            wait_for(lambda: not ui.dialog(process.pid), process, 10, 'confirming a changed target')
            config_path, config = wait_for(lambda: new_config(before_jobs), process, 15, 'recording changed-target rejection')
            assert config['overwrite'] is True and config['overwrite_expected_sha256'] == expected['sha256']
            assert config['output_name'] == target.name and Path(config['output_dir']).resolve() == custom_dir
            wait_for(lambda: ui.user.IsWindowEnabled(generate) and not app.children(recursive=True)
                     and ui.task_status(config_path.parent / '.task.json') == 'failed',
                     process, 30, 'rejecting a target changed during confirmation')
            assert '处理失败，详情见日志' in ui.static_texts(window), 'Changed target was not rejected by the UI'
            logs = Path(config['log_dir'])
            text = (logs / 'run.log').read_text(encoding='utf-8')
            assert '确认覆盖后的字幕已删除或内容发生变化' in text, 'Failure was unrelated to the confirmed target change'
            assert not (Path(config['work_dir']) / 'audio.wav').exists(), 'Changed target reached audio extraction'
            assert json.loads((logs / '.task.json').read_text(encoding='utf-8'))['status'] == 'failed'
            assert fingerprint(target) == changed, 'Rejected overwrite lost the externally changed subtitle'
            protected_subtitles[target] = changed
            report['checks']['changed_confirmation_target_rejected'] = True
            assert_preserved()

        def run(target, *, overwrite=False, cancelled=False):
            before_jobs = configs()
            before_target = fingerprint(target) if target.exists() else None
            started = time.monotonic()
            ui.post_click(generate)
            if overwrite:
                _, yes, _ = overwrite_dialog(target)
                ui.click(yes)
                wait_for(lambda: not ui.dialog(process.pid), process, 10, 'confirming overwrite')

            config_path, config = wait_for(lambda: new_config(before_jobs), process, 15, 'creating a task in isolated logs')
            work_dir = Path(config['work_dir']).resolve()
            log_dir = Path(config['log_dir']).resolve()
            assert log_dir.parent == data / 'logs' and config_path.parent == log_dir
            assert work_dir.parent == data / 'cache', 'Temporary audio escaped the isolated cache'
            assert Path(config['output_dir']).resolve() == target.parent and config['output_name'] == target.name
            assert config['overwrite'] is overwrite and config['device'] == 'cpu'
            assert config['overwrite_expected_sha256'] == (before_target['sha256'] if overwrite else None)
            assert Path(config['model_path']).resolve() == model and 'markers' not in config
            assert config['recognizer'] == recognizer
            log = log_dir / 'run.log'
            peak = 0
            request_time = None
            eta_observed = False
            deadline = started + timeout
            # Retain measurements even when the worker fails or times out.
            # A rejected run must not disappear from the acceptance report.
            entry = {'cancel': cancelled, 'elapsed_seconds': 0, 'peak_worker_rss_bytes': 0,
                     'ui_ready_for_repeat': False, 'remaining_children': 0,
                     'output': str(target), 'ui_terminal_state': '未完成', 'ui_elapsed_label': None,
                     'eta_observed': False, 'job_config': str(config_path), 'overwrite': overwrite,
                     'validation_passed': False}
            report['runs'].append(entry)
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
                if cancelled and request_time is None and any(stage in text for stage in ('语音转录', 'Qwen3 识别')):
                    ui.click(stop)
                    request_time = time.monotonic()
                if not eta_observed:
                    eta_observed = any('预计剩余约' in value for value in ui.static_texts(window))
                entry.update(elapsed_seconds=round(time.monotonic() - started, 3),
                             peak_worker_rss_bytes=peak, eta_observed=eta_observed,
                             remaining_children=len(children),
                             ui_ready_for_repeat=bool(ui.user.IsWindowEnabled(generate)))
                if (ui.user.IsWindowEnabled(generate) and not children
                        and ui.task_status(log_dir / '.task.json') in ('success', 'failed')):
                    break
                time.sleep(.05)
            else:
                raise TimeoutError('Native GUI task exceeded validation deadline')
            elapsed = time.monotonic() - started
            labels = ui.static_texts(window)
            entry['ui_terminal_state'] = next((value for value in labels if value.startswith(
                ('处理失败', '字幕生成完成', '任务已取消', '任务已强制结束'))), '未知终态')
            state, elapsed_label = terminal(ui, window, cancelled)
            entry.update(elapsed_seconds=round(elapsed, 3), ui_terminal_state=state,
                         ui_elapsed_label=elapsed_label)
            marker = json.loads((log_dir / '.task.json').read_text(encoding='utf-8'))
            if cancelled:
                assert request_time is not None, 'Transcription cancellation was not exercised'
                assert target.exists() == (before_target is not None), 'Cancellation published an unexpected subtitle'
                if before_target is not None:
                    assert fingerprint(target) == before_target, 'Cancellation overwrote an existing subtitle'
                assert marker['status'] == 'failed', 'Cancelled task storage was not marked finished'
                assert (work_dir / 'audio.wav').exists(), 'Cancellation did not preserve the extracted audio'
                entry['cancel_exit_seconds'] = round(time.monotonic() - request_time, 3)
                assert entry['cancel_exit_seconds'] < 12, 'Cancellation failed to stop the process tree'
            else:
                assert target.is_file() and target.read_text(encoding='utf-8-sig').strip(), 'GUI did not produce subtitles'
                assert marker['status'] == 'success', 'Successful task storage was not marked finished'
                assert not (work_dir / 'audio.wav').exists(), 'Success left an unrequested cached WAV'
                assert not (target.parent / 'audio.wav').exists(), 'Temporary audio leaked into the subtitle directory'
                if before_target is not None:
                    assert digest(target) != before_target['sha256'], 'Confirmed overwrite left the sentinel unchanged'
                entry['subtitle_bytes'] = target.stat().st_size
            assert_preserved()
            entry['validation_passed'] = True
            return target

        run(default_target)
        protected_subtitles[default_target] = fingerprint(default_target)
        report['checks']['default_video_directory'] = True
        decline_overwrite(default_target)
        if repeat >= 2:
            reject_changed_confirmation_target()
        for index in range(1, repeat):
            custom_target = custom_dir / ('自定义 字幕.srt' if index == 1 else f'重复运行 {index + 1}.srt')
            ui.set_edit(output_edit, custom_dir)
            ui.set_edit(name_edit, custom_target.name)
            if index == 1:
                custom_target.write_text('1\n00:00:00,000 --> 00:00:01,000\nKEEP EXISTING UNTIL YES\n', encoding='utf-8-sig')
            run(custom_target, overwrite=index == 1)
            protected_subtitles[custom_target] = fingerprint(custom_target)
            report['checks']['custom_output_filename_and_confirmed_overwrite'] = True
        if cancel:
            # Cancel after granting overwrite permission: the already generated
            # subtitle must survive even though the user permitted replacement.
            ui.set_edit(output_edit, '')
            ui.set_edit(name_edit, default_target.name)
            run(default_target, overwrite=True, cancelled=True)
            report['checks']['cancel_preserved_existing_subtitle'] = True
        assert not any(path.is_dir() for path in media_dir.iterdir()), 'Default output created task subdirectories'
        assert not any(path.is_dir() for path in custom_dir.iterdir()), 'Custom output created task subdirectories'
        assert_preserved()
        # The report records terminal states above; this step only verifies clean shutdown.
        if not ui.user.PostMessageW(window, 0x10, 0, 0):  # WM_CLOSE
            raise ctypes.WinError(ctypes.get_last_error())
        process.wait(timeout=15)
        assert process.returncode == 0
        report['passed'] = True
    except Exception as error:
        report['error'] = str(error)
        raise
    finally:
        try:
            if process is not None and process.poll() is None:
                subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'], capture_output=True)
                process.wait(timeout=15)
        finally:
            passed_before_cleanup = report['passed']
            report['checks']['original_input_preserved'] = safe_fingerprint(sample) == original
            report['checks']['user_model_preserved'] = safe_fingerprint(model_guard) == original_model
            report['checks']['media_copy_preserved'] = safe_fingerprint(media) == original_copy
            report['passed'] = report['passed'] and all(report['checks'][key] for key in
                ('original_input_preserved', 'user_model_preserved', 'media_copy_preserved'))
            try:
                media.unlink(missing_ok=True)  # Only the test-owned copy, never the original audio/video.
                report['fixture_media_copy_removed'] = True
            except OSError as error:
                report['fixture_media_copy_removed'] = False
                report['cleanup_error'] = str(error)
                report['passed'] = False
            (output / 'native-ui-report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
            if passed_before_cleanup and not report['passed']:
                raise RuntimeError('Input/model preservation or test media cleanup failed; see native-ui-report.json')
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
    parser.add_argument('--recognizer', choices=['qwen3'], default='qwen3')
    parser.add_argument('--timeout', type=int, default=1800)
    args = parser.parse_args()
    if sys.platform != 'win32':
        parser.error('This verification requires Windows')
    print(json.dumps(verify(args.layout, args.model, args.sample, args.output, track=args.track,
        repeat=args.repeat, cancel=not args.skip_cancel, recognizer=args.recognizer, timeout=args.timeout), ensure_ascii=False))
