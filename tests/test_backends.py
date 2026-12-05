import builtins
import contextlib
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import wave

import pytest

from subtitle_app import worker
from subtitle_app.backends import get_recognizer
from subtitle_app.backends import whisper as whisper_backend


def test_capabilities_normal_entry_needs_no_torch_numpy_or_qt():
    script = '''
import builtins, runpy, sys
original = builtins.__import__
def guarded(name, *args, **kwargs):
    if name.split('.')[0] in {'torch', 'numpy', 'whisper', 'PySide6'}:
        raise AssertionError('Heavy dependency imported during capability discovery')
    return original(name, *args, **kwargs)
builtins.__import__ = guarded
sys.argv = ['main.py', '--capabilities']
runpy.run_path('main.py', run_name='__main__')
'''
    result = subprocess.run([sys.executable, '-c', script], cwd=Path(__file__).resolve().parents[1],
                            capture_output=True, text=True, timeout=10, check=True)
    assert json.loads(result.stdout) == {
        'type': 'capabilities', 'protocol_version': 1, 'recognizers': ['whisper'],
        'model_formats': ['pt'], 'supports_model_path': True, 'supports_output_options': True,
        'supports_overwrite_confirmation': True,
        'device_requests': ['auto', 'cpu', 'cuda'],
    }


def test_model_path_accepts_custom_name_and_preserves_legacy_fallback(tmp_path, monkeypatch):
    custom = tmp_path / 'my model.PT'
    custom.write_bytes(b'model')
    assert worker.resolve_model_path({'model': 'unused-name', 'model_path': str(custom)}) == custom
    bundled = tmp_path / 'models/whisper/base.pt'
    bundled.parent.mkdir(parents=True)
    bundled.write_bytes(b'bundled')
    monkeypatch.setattr(worker, 'asset_root', lambda: tmp_path)
    assert worker.resolve_model_path({'model': 'base'}) == bundled
    assert worker.resolve_model_path({}) == bundled
    with pytest.raises(ValueError, match='绝对路径'):
        worker.resolve_model_path({'model_path': 'relative.pt'})
    with pytest.raises(ValueError, match='.pt'):
        worker.resolve_model_path({'model_path': str(tmp_path / 'model.gguf')})
    with pytest.raises(ValueError, match='不支持'):
        get_recognizer('unknown')


def test_self_check_accepts_external_models_and_requires_no_qt(tmp_path, monkeypatch):
    (tmp_path / 'manifest.json').write_text(json.dumps({'files': {}}))
    monkeypatch.setattr(worker, 'asset_root', lambda: tmp_path)
    monkeypatch.setattr(worker, 'executable', lambda name: Path(name))
    monkeypatch.setattr(worker.subprocess, 'run', lambda *args, **kwargs: SimpleNamespace(returncode=0))
    torch = SimpleNamespace(__version__='test', version=SimpleNamespace(cuda=None),
                            cuda=SimpleNamespace(is_available=lambda: False))
    monkeypatch.setitem(sys.modules, 'torch', torch)
    monkeypatch.setitem(sys.modules, 'whisper', SimpleNamespace(__version__='test'))
    original_import = builtins.__import__

    def reject_qt(name, *args, **kwargs):
        if name.startswith('PySide6'):
            raise AssertionError('Qt imported by worker self-check')
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, '__import__', reject_qt)
    events = []
    monkeypatch.setattr(worker, 'emit', lambda kind, **data: events.append((kind, data)))
    worker.self_check(deep=True)
    assert events[-1][0] == 'self_check'
    assert events[-1][1]['models'] == []
    assert events[-1][1]['hashes_verified']


def test_whisper_adapter_preserves_decoder_defaults_and_cleans_progress_hook(tmp_path, monkeypatch):
    model_path = tmp_path / 'custom.pt'
    model_path.write_bytes(b'model')
    audio = tmp_path / 'audio.wav'
    with wave.open(str(audio), 'wb') as file:
        file.setnchannels(1)
        file.setsampwidth(2)
        file.setframerate(16000)
        file.writeframes(bytes(32000))
    calls = []
    progress = []

    class OriginalProgress:
        def __init__(self, total, **kwargs):
            self.total, self.n = total, 0

        def update(self, n):
            self.n += n

    module = SimpleNamespace(tqdm=SimpleNamespace(tqdm=OriginalProgress))

    class Model:
        def transcribe(self, samples, **kwargs):
            assert samples.shape == (16000,)
            calls.append(kwargs)
            module.tqdm.tqdm(total=16000).update(16000)
            return {'segments': [{'start': 0, 'end': 1, 'text': 'speech'}]}

    torch = SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: False, OutOfMemoryError=MemoryError),
                            set_num_threads=lambda value: None, inference_mode=contextlib.nullcontext)
    monkeypatch.setitem(sys.modules, 'torch', torch)
    model = Model()
    load_calls = []

    def load_model(path, device):
        load_calls.append((path, device))
        return model

    monkeypatch.setitem(sys.modules, 'whisper', SimpleNamespace(load_model=load_model))
    original_import_module = whisper_backend.importlib.import_module
    monkeypatch.setattr(whisper_backend.importlib, 'import_module',
                        lambda name: module if name == 'whisper.transcribe' else original_import_module(name))
    result = whisper_backend.recognize(audio, model_path, 'en', 'auto',
                                      lambda stage, percent: progress.append((stage, percent)), lambda: None)
    assert load_calls == [(str(model_path), 'cpu')]
    assert calls == [{'language': 'en', 'task': 'transcribe', 'fp16': False, 'verbose': False}]
    assert result[0].text == 'speech'
    assert progress[0][1] == 0 and progress[-1][1] == 100
    assert module.tqdm.tqdm is OriginalProgress

    cancel_checks = []

    def cancelled():
        cancel_checks.append(True)
        if len(cancel_checks) == 2:
            raise worker.Cancelled('cancelled')

    with pytest.raises(worker.Cancelled):
        whisper_backend.recognize(audio, model_path, 'en', 'cpu', lambda *args: None, cancelled)
    assert module.tqdm.tqdm is OriginalProgress
