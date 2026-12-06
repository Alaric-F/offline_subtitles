"""Real FFmpeg, deterministic fake ASR; not a model accuracy test."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import pytest
from subtitle_app import worker
from subtitle_app.core import Segment


def create_model(path, aligner=False):
    path.mkdir(parents=True)
    config = {'model_type': 'qwen3_asr'}
    if aligner:
        config['timestamp_token_id'] = 151705
    (path / 'config.json').write_text(json.dumps(config))
    for name in ('preprocessor_config.json', 'tokenizer_config.json', 'chat_template.json', 'vocab.json', 'merges.txt'):
        (path / name).write_text('{}')
    (path / 'model.safetensors').write_bytes(b'fake model for output-pipeline tests')


@pytest.fixture
def media(tmp_path, monkeypatch):
    ffmpeg = shutil.which('ffmpeg')
    ffprobe = shutil.which('ffprobe')
    # Also support the Windows build with locally staged executables.
    project = Path(__file__).resolve().parents[1]
    if not ffmpeg:
        candidate = project / 'assets/bin/ffmpeg.exe'
        ffmpeg = str(candidate) if candidate.is_file() else None
    if not ffprobe:
        candidate = project / 'assets/bin/ffprobe.exe'
        ffprobe = str(candidate) if candidate.is_file() else None
    if not ffmpeg or not ffprobe:
        pytest.skip('Real FFmpeg required')
    root = tmp_path / 'assets'
    create_model(root / 'models/qwen3/Qwen3-ASR-0.6B')
    create_model(root / 'models/qwen3/Qwen3-ForcedAligner-0.6B', aligner=True)
    monkeypatch.setattr(worker, 'asset_root', lambda: root)
    monkeypatch.setattr(worker, 'executable', lambda name: Path(ffmpeg if name == 'ffmpeg' else ffprobe))
    video = tmp_path / '视频 with spaces.mkv'
    subprocess.run([ffmpeg, '-v', 'error', '-f', 'lavfi', '-i', 'color=c=black:s=32x32:d=1',
                    '-f', 'lavfi', '-i', 'sine=frequency=440:duration=1',
                    '-f', 'lavfi', '-i', 'sine=frequency=880:duration=1',
                    '-map', '0:v', '-map', '1:a', '-map', '2:a', '-c:v', 'ffv1', '-c:a', 'pcm_s16le',
                    '-metadata:s:a:0', 'language=eng', '-metadata:s:a:1', 'language=zho', str(video)], check=True)
    worker.CANCELLED.clear()
    yield tmp_path, video
    worker.CANCELLED.clear()


def config_for(tmp, video, **overrides):
    out = tmp / ('job-' + str(len(list(tmp.glob('job-*')))))
    out.mkdir()
    config = dict(video=str(video), output_dir=str(out), track=2, language='zh',
                  model_path=str(tmp / 'assets/models/qwen3/Qwen3-ASR-0.6B'), device='cpu', keep_wav=False, markers=['>>', '[MUSIC]'])
    config.update(overrides)
    return config, out


def test_pipeline_real_track_extraction_and_preserves_input(media, monkeypatch):
    import wave
    import numpy as np
    tmp, video = media
    original = hashlib.sha256(video.read_bytes()).digest()
    def recognize(wav, *_):
        with wave.open(str(wav), 'rb') as f:
            assert f.getframerate() == 16000 and f.getnchannels() == 1
            data = np.frombuffer(f.readframes(f.getnframes()), dtype=np.int16)
        peak = np.argmax(abs(np.fft.rfft(data))) * 16000 / len(data)
        assert abs(peak - 880) < 5  # Proves selected stream #2, not first audio track.
        return [Segment(0, .4, '[MUSIC]'), Segment(.4, 1, '>> 你好')]
    monkeypatch.setattr(worker, 'recognize', recognize)
    events = []
    monkeypatch.setattr(worker, 'emit', lambda kind, **data: events.append(dict(type=kind, **data)))
    config, out = config_for(tmp, video)
    worker.run_job(config)
    assert not (out / 'audio.wav').exists()
    text = (out / (video.stem + '.srt')).read_text(encoding='utf-8-sig')
    assert text == '1\n00:00:00,400 --> 00:00:01,000\n你好\n'
    assert events[-1]['type'] == 'done'
    assert events[-1]['output'] == str(out / (video.stem + '.srt'))
    assert hashlib.sha256(video.read_bytes()).digest() == original


def test_keep_wav(media, monkeypatch):
    tmp, video = media
    monkeypatch.setattr(worker, 'recognize', lambda *a: [Segment(0, 1, '你好')])
    config, out = config_for(tmp, video, keep_wav=True)
    worker.run_job(config)
    assert (out / (video.stem + '.wav')).exists()
    assert not (out / 'audio.wav').exists()
    assert '你好' in (out / (video.stem + '.srt')).read_text(encoding='utf-8-sig')


def test_custom_model_path_uses_selected_backend_and_original_output_pipeline(media, monkeypatch):
    tmp, video = media
    model = tmp / 'custom model'
    create_model(model)
    create_model(tmp / 'Qwen3-ForcedAligner-0.6B', aligner=True)
    config, out = config_for(tmp, video, recognizer='qwen3', model_path=str(model))
    calls = []

    def backend(audio, model_path, language, requested_device, progress, check_cancel):
        calls.append((model_path, language, requested_device))
        assert audio.is_file()
        check_cancel()
        progress('recognition complete', 100)
        return [Segment(0, 1, 'custom model speech')]

    monkeypatch.setattr(worker, 'get_recognizer', lambda name, **options: backend if name == 'qwen3' else None)
    worker.run_job(config)
    assert calls == [(model, 'zh', 'cpu')]
    assert 'custom model speech' in (out / (video.stem + '.srt')).read_text(encoding='utf-8-sig')
    assert not (out / 'audio.wav').exists()


def test_backend_alignment_warning_reaches_completed_job_without_losing_valid_subtitles(media, monkeypatch):
    tmp, video = media
    events = []
    def factory(name, *, on_warning, **options):
        def backend(*args):
            on_warning('音频 20–30 秒无法定位，识别原文已保留在日志')
            return [Segment(0, 1, '已定位的字幕')]
        return backend
    monkeypatch.setattr(worker, 'get_recognizer', factory)
    monkeypatch.setattr(worker, 'emit', lambda kind, **data: events.append(dict(type=kind, **data)))
    config, out = config_for(tmp, video)
    worker.run_job(config)
    assert '已定位的字幕' in (out / (video.stem + '.srt')).read_text(encoding='utf-8-sig')
    assert events[-1]['type'] == 'done'
    assert events[-1]['warnings'] == ['音频 20–30 秒无法定位，识别原文已保留在日志']


def test_cancel_and_failure_do_not_publish_srt(media, monkeypatch):
    tmp, video = media
    def cancel(*args):
        worker.CANCELLED.set()
        return [Segment(0, 1, '你好')]
    monkeypatch.setattr(worker, 'recognize', cancel)
    config, out = config_for(tmp, video)
    with pytest.raises(worker.Cancelled):
        worker.run_job(config)
    assert not list(out.glob('*.srt'))
    assert (out / 'audio.wav').exists()
    worker.CANCELLED.clear()
    config, out = config_for(tmp, video, track=99)
    with pytest.raises(ValueError, match='音轨'):
        worker.run_job(config)
    assert not (out / 'audio.wav').exists()


def test_empty_speech_does_not_report_success(media, monkeypatch):
    tmp, video = media
    monkeypatch.setattr(worker, 'recognize', lambda *a: [Segment(0, 1, '[MUSIC]')])
    config, out = config_for(tmp, video)
    with pytest.raises(RuntimeError, match='未识别到'):
        worker.run_job(config)
    assert not list(out.glob('*.srt'))
    assert (out / 'audio.wav').exists()


def test_separate_work_logs_default_markers_and_kept_wav_collision(media, monkeypatch):
    tmp, video = media
    work, logs = tmp / 'cache', tmp / 'logs'
    work.mkdir()
    logs.mkdir()
    monkeypatch.setattr(worker, 'recognize', lambda *a: [Segment(0, 1, '[MUSIC] >> 你好')])
    events = []
    monkeypatch.setattr(worker, 'emit', lambda kind, **data: events.append(dict(type=kind, **data)))
    config, out = config_for(tmp, video, output_name='自定名字.srt', work_dir=str(work),
                             log_dir=str(logs), keep_wav=True)
    config.pop('markers')
    existing = out / '自定名字.wav'
    existing.write_bytes(b'user audio')
    worker.run_job(config)
    assert (out / '自定名字.srt').read_text(encoding='utf-8-sig').endswith('你好\n')
    assert existing.read_bytes() == b'user audio'
    kept = out / '自定名字 (2).wav'
    assert kept.read_bytes().startswith(b'RIFF')
    assert events[-1]['kept_wav'] == str(kept)
    assert not list(work.iterdir())
    assert (logs / 'ffmpeg.log').is_file()
    assert not (out / 'ffmpeg.log').exists()


def test_output_directory_defaults_to_input_parent_and_explicit_markers_remain(media, monkeypatch):
    tmp, video = media
    monkeypatch.setattr(worker, 'recognize', lambda *a: [Segment(0, 1, '[MUSIC] speech')])
    config, work = config_for(tmp, video, markers=[])
    config.pop('output_dir')
    config['work_dir'] = config['log_dir'] = str(work)
    worker.run_job(config)
    assert '[MUSIC] speech' in video.with_suffix('.srt').read_text(encoding='utf-8-sig')
    assert not list(work.glob('*.wav'))


def test_existing_subtitle_requires_explicit_overwrite_before_extraction(media, monkeypatch):
    tmp, video = media
    config, out = config_for(tmp, video, output_name='chosen.srt')
    target = out / 'chosen.srt'
    target.write_bytes(b'existing subtitle')
    monkeypatch.setattr(worker, 'recognize', lambda *a: pytest.fail('ASR must not run'))
    with pytest.raises(FileExistsError, match='确认覆盖'):
        worker.run_job(config)
    assert target.read_bytes() == b'existing subtitle'
    assert not list(out.glob('*.wav'))
    assert not (out / 'ffmpeg.log').exists()
    config['overwrite'] = 'false'
    with pytest.raises(ValueError, match='布尔'):
        worker.run_job(config)


def test_explicit_overwrite_replaces_only_complete_subtitle(media, monkeypatch):
    tmp, video = media
    config, out = config_for(tmp, video, output_name='chosen.srt', overwrite=True)
    target = out / 'chosen.srt'
    target.write_bytes(b'old subtitle')
    monkeypatch.setattr(worker, 'recognize', lambda *a: [Segment(0, 1, 'new subtitle')])
    write_srt = worker.write_srt

    def staged_write(path, content):
        assert target.read_bytes() == b'old subtitle'
        write_srt(path, content)
        assert target.read_bytes() == b'old subtitle'

    monkeypatch.setattr(worker, 'write_srt', staged_write)
    worker.run_job(config)
    assert 'new subtitle' in target.read_text(encoding='utf-8-sig')
    assert not list(out.glob('.subtitle-*'))


@pytest.mark.parametrize('change', ['edit', 'replace', 'delete'])
def test_changed_subtitle_after_ui_confirmation_is_rejected_before_processing(media, monkeypatch, change):
    tmp, video = media
    config, out = config_for(tmp, video, output_name='chosen.srt', overwrite=True)
    target = out / 'chosen.srt'
    target.write_bytes(b'old contents')
    config['overwrite_expected_sha256'] = hashlib.sha256(target.read_bytes()).hexdigest()
    confirmed_stat = target.stat()
    # The UI has already confirmed; the backend has not started (e.g. UAC waits).
    if change == 'replace':
        replacement = out / 'editor.tmp'
        replacement.write_bytes(b'new contents')
        os.replace(replacement, target)
    elif change == 'delete':
        target.unlink()
    else:
        target.write_bytes(b'new contents')
        os.utime(target, ns=(confirmed_stat.st_atime_ns, confirmed_stat.st_mtime_ns))
    monkeypatch.setattr(worker, 'probe', lambda *a: pytest.fail('media processing must not start'))
    with pytest.raises(FileExistsError, match='确认覆盖后的字幕已删除或内容发生变化'):
        worker.run_job(config)
    if change == 'delete':
        assert not target.exists()
    else:
        assert target.read_bytes() == b'new contents'
    assert set(out.iterdir()) == ({target} if change != 'delete' else set())


def test_matching_ui_confirmation_hash_allows_atomic_overwrite(media, monkeypatch):
    tmp, video = media
    config, out = config_for(tmp, video, output_name='chosen.srt', overwrite=True)
    target = out / 'chosen.srt'
    target.write_bytes(b'confirmed subtitle')
    config['overwrite_expected_sha256'] = hashlib.sha256(target.read_bytes()).hexdigest()
    monkeypatch.setattr(worker, 'recognize', lambda *a: [Segment(0, 1, 'new subtitle')])
    worker.run_job(config)
    assert 'new subtitle' in target.read_text(encoding='utf-8-sig')
    assert not list(out.glob('.subtitle-*'))


@pytest.mark.parametrize('invalid', [None, '', 'a' * 63, 'z' * 64, 42])
def test_explicit_invalid_ui_confirmation_cannot_fall_back_to_legacy_overwrite(media, monkeypatch, invalid):
    tmp, video = media
    config, out = config_for(tmp, video, output_name='chosen.srt', overwrite=True,
                             overwrite_expected_sha256=invalid)
    target = out / 'chosen.srt'
    target.write_bytes(b'keep original')
    monkeypatch.setattr(worker, 'probe', lambda *a: pytest.fail('media processing must not start'))
    with pytest.raises(ValueError, match='overwrite_expected_sha256'):
        worker.run_job(config)
    assert target.read_bytes() == b'keep original'
    assert set(out.iterdir()) == {target}


def test_new_file_ui_request_uses_null_confirmation_hash(media, monkeypatch):
    tmp, video = media
    config, out = config_for(tmp, video, overwrite=False, overwrite_expected_sha256=None)
    monkeypatch.setattr(worker, 'recognize', lambda *a: [Segment(0, 1, 'new subtitle')])
    worker.run_job(config)
    assert 'new subtitle' in (out / (video.stem + '.srt')).read_text(encoding='utf-8-sig')


@pytest.mark.parametrize('overwrite', [False, True])
def test_external_subtitle_change_during_asr_is_rejected_at_publication(media, monkeypatch, overwrite):
    tmp, video = media
    config, out = config_for(tmp, video, output_name='chosen.srt', overwrite=overwrite)
    target = out / 'chosen.srt'
    if overwrite:
        target.write_bytes(b'old contents')
        original_stat = target.stat()

    def recognize(*args):
        target.write_bytes(b'new contents')  # Same length and mtime to exercise the hash guard.
        if overwrite:
            os.utime(target, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
        return [Segment(0, 1, 'ASR contents')]

    monkeypatch.setattr(worker, 'recognize', recognize)
    with pytest.raises(FileExistsError, match='发生变化'):
        worker.run_job(config)
    assert target.read_bytes() == b'new contents'
    assert (out / 'audio.wav').is_file()
    assert (out / 'ffmpeg.log').is_file()
    assert not list(out.glob('.subtitle-*'))


def test_cancel_after_staging_preserves_existing_subtitle_cache_and_log(media, monkeypatch):
    tmp, video = media
    config, out = config_for(tmp, video, output_name='chosen.srt', overwrite=True)
    target = out / 'chosen.srt'
    target.write_bytes(b'original subtitle')
    monkeypatch.setattr(worker, 'recognize', lambda *a: [Segment(0, 1, 'new subtitle')])
    write_srt = worker.write_srt

    def cancel_after_write(path, content):
        write_srt(path, content)
        worker.CANCELLED.set()

    monkeypatch.setattr(worker, 'write_srt', cancel_after_write)
    with pytest.raises(worker.Cancelled):
        worker.run_job(config)
    assert target.read_bytes() == b'original subtitle'
    assert (out / 'audio.wav').is_file()
    assert (out / 'ffmpeg.log').is_file()
    assert not list(out.glob('.subtitle-*'))


def test_output_cannot_replace_original_input_even_with_overwrite(media):
    tmp, video = media
    renamed = video.with_suffix('.srt')
    video.rename(renamed)
    original = renamed.read_bytes()
    config, _ = config_for(tmp, renamed, output_dir=str(tmp), overwrite=True)
    with pytest.raises(ValueError, match='原始输入'):
        worker.run_job(config)
    assert renamed.read_bytes() == original


def test_kept_wav_never_replaces_original_audio_input(media, monkeypatch):
    tmp, video = media
    audio = tmp / 'audio.wav'
    subprocess.run([str(worker.executable('ffmpeg')), '-v', 'error', '-i', str(video),
                    '-map', '0:2', '-c:a', 'pcm_s16le', str(audio)], check=True)
    original = audio.read_bytes()
    config, work = config_for(tmp, audio, output_dir=str(tmp), track=0, keep_wav=True)
    config['work_dir'] = config['log_dir'] = str(work)
    events = []
    monkeypatch.setattr(worker, 'emit', lambda kind, **data: events.append(dict(type=kind, **data)))
    monkeypatch.setattr(worker, 'recognize', lambda *a: [Segment(0, 1, 'speech')])
    worker.run_job(config)
    assert audio.read_bytes() == original
    assert events[-1]['kept_wav'] == str(tmp / 'audio (2).wav')
    assert (tmp / 'audio (2).wav').read_bytes().startswith(b'RIFF')
    assert not list(work.glob('*.wav'))


def test_separate_failure_retains_working_audio_and_logs(media, monkeypatch):
    tmp, video = media
    work, logs = tmp / 'cache', tmp / 'logs'
    work.mkdir()
    logs.mkdir()
    config, out = config_for(tmp, video, work_dir=str(work), log_dir=str(logs))

    def fail(*args):
        raise RuntimeError('ASR failed')

    monkeypatch.setattr(worker, 'recognize', fail)
    with pytest.raises(RuntimeError, match='ASR failed'):
        worker.run_job(config)
    assert (work / 'audio.wav').read_bytes().startswith(b'RIFF')
    assert (logs / 'ffmpeg.log').is_file()
    assert not list(out.iterdir())


def test_failed_atomic_replace_preserves_original_subtitle_and_cache(media, monkeypatch):
    tmp, video = media
    config, out = config_for(tmp, video, output_name='chosen.srt', overwrite=True)
    target = out / 'chosen.srt'
    target.write_bytes(b'original subtitle')
    monkeypatch.setattr(worker, 'recognize', lambda *a: [Segment(0, 1, 'new subtitle')])

    def locked(*args):
        raise PermissionError('target is open')

    monkeypatch.setattr(worker.os, 'replace', locked)
    with pytest.raises(PermissionError, match='target is open'):
        worker.run_job(config)
    assert target.read_bytes() == b'original subtitle'
    assert (out / 'audio.wav').is_file()
    assert (out / 'ffmpeg.log').is_file()
    assert not list(out.glob('.subtitle-*'))
