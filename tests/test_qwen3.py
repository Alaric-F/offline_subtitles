import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from subtitle_app.backends.qwen3 import aligned_subtitles, validate_model


def word(text, start, end):
    return SimpleNamespace(text=text, start_time=start, end_time=end)


def test_qwen_capabilities_do_not_initialize_inference():
    code = '''
import builtins, runpy, sys
original = builtins.__import__
def guard(name, *args, **kwargs):
    if name.split('.')[0] in {'torch', 'qwen_asr', 'transformers', 'numpy', 'PySide6'}:
        raise AssertionError('Inference imported during capability check')
    return original(name, *args, **kwargs)
builtins.__import__ = guard
sys.argv = ['main_qwen_worker.py', '--capabilities']
runpy.run_path('main_qwen_worker.py', run_name='__main__')
'''
    result = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, check=True, timeout=10)
    data = json.loads(result.stdout)
    assert data['recognizers'] == ['qwen3']
    assert data['model_formats'] == ['qwen3-directory']
    assert data['supports_overwrite_confirmation']


def test_alignment_preserves_punctuation_repeated_words_and_absolute_offset():
    result = aligned_subtitles('“Hello, hello!” It\'s me.', [word('Hello', .32, .64),
        word('hello', .72, 1.12), word("It's", 2, 2.32), word('me', 2.40, 2.8)], 780, 4)
    assert [(s.start, s.end, s.text) for s in result] == [
        (780.32, 781.12, '“Hello, hello!”'), (782, 782.8, "It's me.")]


def test_chinese_alignment_and_zero_length_final_word_preserve_every_character():
    text = '你好！再见。'
    items = [word('你', .1, .2), word('好', .2, .5), word('再', .5, .5), word('见', .5, .5)]
    result = aligned_subtitles(text, items, 180, 1)
    assert ''.join(s.text for s in result) == text
    assert all(s.end > s.start for s in result)


@pytest.mark.parametrize('items', [
    [word('wrong', 0, 1)], [word('hello', float('nan'), 1)],
    [word('hello', 0, 4)], [word('hello', 1, .5)], [word('hello', 0, 0)]])
def test_invalid_alignment_cannot_publish_misleading_subtitles(items):
    with pytest.raises(ValueError):
        aligned_subtitles('hello', items, 0, 2)


def test_out_of_order_words_are_not_silently_retimed():
    with pytest.raises(ValueError, match='乱序'):
        aligned_subtitles('one two', [word('one', 1, 2), word('two', .5, 1)], 0, 3)


def test_only_one_alignment_grid_cell_may_be_clamped_at_audio_end():
    result = aligned_subtitles('hello', [word('hello', .8, 1.04)], 180, 1)
    assert result[0].end == 181
    with pytest.raises(ValueError):
        aligned_subtitles('hello', [word('hello', .8, 1.16)], 180, 1)


def model_directory(path, aligner=False):
    path.mkdir()
    config = {'model_type': 'qwen3_asr'}
    if aligner:
        config['timestamp_token_id'] = 151705
    (path / 'config.json').write_text(json.dumps(config))
    for name in ('preprocessor_config.json', 'tokenizer_config.json', 'chat_template.json', 'vocab.json', 'merges.txt'):
        (path / name).write_text('{}')
    (path / 'model.safetensors').write_bytes(b'weights')
    return path


def test_model_preflight_catches_missing_weights_and_wrong_model_type_without_network(tmp_path):
    asr = model_directory(tmp_path / 'asr')
    aligner = model_directory(tmp_path / 'aligner', True)
    assert validate_model(asr) == asr
    assert validate_model(aligner, aligner=True) == aligner
    with pytest.raises(ValueError):
        validate_model(aligner)
    with pytest.raises(ValueError):
        validate_model(Path('relative'))
    (asr / 'model.safetensors').unlink()
    with pytest.raises(FileNotFoundError):
        validate_model(asr)
    (asr / 'model.safetensors.index.json').write_text(json.dumps({'weight_map': {'key': '../elsewhere.safetensors'}}))
    with pytest.raises(ValueError, match='文件名'):
        validate_model(asr)
