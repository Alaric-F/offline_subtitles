import builtins
from pathlib import Path

import pytest

from subtitle_app import worker
from subtitle_app.backends import qwen3 as backend


def test_initialization_is_reported_before_import_and_diagnostics_are_cleaned_up(monkeypatch, tmp_path):
    events = []
    diagnostics = []
    original_import = builtins.__import__
    monkeypatch.setattr(worker, 'emit', lambda kind, **data: events.append((kind, data)))
    model = tmp_path / 'model'
    monkeypatch.setattr(backend, 'validate_model', lambda path, **kwargs: path)
    monkeypatch.setattr(backend.faulthandler, 'dump_traceback_later',
                        lambda seconds, **kwargs: diagnostics.append(('start', seconds)))
    monkeypatch.setattr(backend.faulthandler, 'cancel_dump_traceback_later',
                        lambda: diagnostics.append(('cancel',)))

    def failed_torch_import(name, *args, **kwargs):
        if name == 'torch':
            assert events[0] == ('progress', {'stage': '初始化 Qwen3 推理引擎', 'percent': 14})
            assert diagnostics == [('start', 60)]
            raise ImportError('simulated native initialization failure')
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, '__import__', failed_torch_import)
    with pytest.raises(ImportError, match='simulated native initialization failure'):
        worker.recognize(Path('audio.wav'), model, 'en', 'cpu')
    assert diagnostics == [('start', 60), ('cancel',)]
