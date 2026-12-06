import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from subtitle_app.backends.qwen3 import (IncompleteRecognition, aligned_subtitles, audio_chunks,
    repeated_token_tail, transcribe_with_retry, validate_model, recoverable_alignment)


def word(text, start, end):
    return SimpleNamespace(text=text, start_time=start, end_time=end)


def test_repetition_guard_keeps_short_repeated_speech_but_stops_a_long_loop():
    assert not repeated_token_tail([10, 11, 12] * 6)
    assert not repeated_token_tail(list(range(192)))
    assert repeated_token_tail([7] * 96)
    assert repeated_token_tail([10, 11, 12] * 32)
    assert repeated_token_tail(list(range(32)) * 6)
    assert not repeated_token_tail([10, 11, 12] * 32 + [99])


def test_retry_preserves_all_audio_offsets_and_successful_text_without_a_failed_prefix():
    import numpy as np
    audio = np.arange(60 * 16000, dtype=np.float32)
    attempts, notices = [], []

    def recognize(samples, offset):
        attempts.append((samples[0], len(samples), offset))
        if len(samples) > 20 * 16000:
            raise IncompleteRecognition('loop')
        return f'complete {offset}'

    def split(samples, sr, target):
        assert target == 15
        # Simulate the SDK's padded final chunk: it must not extend our audio.
        boundaries = [0, 15 * sr, 30 * sr, 45 * sr, len(samples) - 2]
        parts = [(samples[start:end], start / sr) for start, end in
                 zip(boundaries, boundaries[1:] + [len(samples)])]
        parts[-1] = (np.pad(parts[-1][0], (0, 8000)), parts[-1][1])
        return parts

    result = transcribe_with_retry([(audio, 780)], recognize, split,
                                  lambda *args: notices.append(args))
    np.testing.assert_array_equal(np.concatenate([a for a, _, _ in result]), audio)
    assert [offset for _, offset, _ in result] == [780, 795, 810, 825]
    assert [text for _, offset, text in result] == [f'complete {offset}' for _, offset, _ in result]
    assert len(notices) == 1 and len(attempts) == 5


def test_original_audio_chunk_boundaries_do_not_omit_overlap_or_pad_samples():
    import numpy as np
    samples = np.arange(37 * 16000, dtype=np.float32)
    def split(audio, sr, target):
        return [(audio[:29*sr], 0), (audio[29*sr:36*sr + 100], 29),
                (np.zeros(sr), 36 + 100/sr)]
    result = audio_chunks(samples, split, 30)
    assert [offset for _, offset in result] == [0, 29]
    np.testing.assert_array_equal(np.concatenate([chunk for chunk, _ in result]), samples)


def test_unresolved_short_interval_fails_with_exact_location_and_never_returns_partial_text():
    def fail(*args):
        raise IncompleteRecognition('loop')
    with pytest.raises(RuntimeError, match='780.00–790.00'):
        transcribe_with_retry([(range(160000), 780)], fail, None, None)


def test_cancel_is_not_swallowed_or_retried():
    class Cancelled(Exception):
        pass
    def cancel(*args):
        raise Cancelled()
    with pytest.raises(Cancelled):
        transcribe_with_retry([(range(1600000), 0)], cancel, None, None)


def test_qwen_capabilities_do_not_initialize_inference():
    code = '''
import builtins, runpy, sys
original = builtins.__import__
def guard(name, *args, **kwargs):
    if name.split('.')[0] in {'torch', 'qwen_asr', 'transformers', 'numpy', 'PySide6'}:
        raise AssertionError('Inference imported during capability check')
    return original(name, *args, **kwargs)
builtins.__import__ = guard
sys.argv = ['main_worker.py', '--capabilities']
runpy.run_path('main_worker.py', run_name='__main__')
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


def test_unlocatable_interval_does_not_abort_other_subtitles_or_invent_a_duration():
    warnings = []
    subtitles = recoverable_alignment('before', [word('before', .2, 1)], 0, 2, warnings.append)
    subtitles += recoverable_alignment('unlocatable', [word('unlocatable', 0, 0)], 2, 30, warnings.append)
    subtitles += recoverable_alignment('after', [word('after', .5, 1.5)], 32, 2, warnings.append)
    assert [(s.start, s.end, s.text) for s in subtitles] == [(0.2, 1, 'before'), (32.5, 33.5, 'after')]
    assert len(warnings) == 1 and '2.00–32.00' in warnings[0] and 'unlocatable' in warnings[0]


def test_mismatched_alignment_is_reported_without_publishing_wrong_word_times():
    warnings = []
    assert recoverable_alignment('expected', [word('wrong', 0, 1)], 10, 2, warnings.append) == []
    assert len(warnings) == 1 and 'expected' in warnings[0] and '不一致' in warnings[0]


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
