"""Real FFmpeg, deterministic fake ASR; not a model accuracy test."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import pytest
from subtitle_app import worker
from subtitle_app.core import Segment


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
    (root / 'models/whisper').mkdir(parents=True)
    (root / 'models/whisper/base.pt').write_bytes(b'fake-model-for-unit-test')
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
                  model='base', device='cpu', keep_wav=False, markers=['>>', '[MUSIC]'])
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
    text = (out / 'subtitles.zh.srt').read_text(encoding='utf-8-sig')
    assert text == '1\n00:00:00,400 --> 00:00:01,000\n你好\n'
    assert events[-1]['type'] == 'done'
    assert hashlib.sha256(video.read_bytes()).digest() == original


def test_keep_wav(media, monkeypatch):
    tmp, video = media
    monkeypatch.setattr(worker, 'recognize', lambda *a: [Segment(0, 1, '你好')])
    config, out = config_for(tmp, video, keep_wav=True)
    worker.run_job(config)
    assert (out / 'audio.wav').exists()
    assert '你好' in (out / 'subtitles.zh.srt').read_text(encoding='utf-8-sig')


def test_custom_model_path_uses_selected_backend_and_original_output_pipeline(media, monkeypatch):
    tmp, video = media
    model = tmp / 'custom name.pt'
    model.write_bytes(b'custom model')
    config, out = config_for(tmp, video, recognizer='whisper', model_path=str(model))
    config.pop('model')
    calls = []

    def backend(audio, model_path, language, requested_device, progress, check_cancel):
        calls.append((model_path, language, requested_device))
        assert audio.is_file()
        check_cancel()
        progress('recognition complete', 100)
        return [Segment(0, 1, 'custom model speech')]

    monkeypatch.setattr(worker, 'get_recognizer', lambda name: backend if name == 'whisper' else None)
    worker.run_job(config)
    assert calls == [(model, 'zh', 'cpu')]
    assert 'custom model speech' in (out / 'subtitles.zh.srt').read_text(encoding='utf-8-sig')
    assert not (out / 'audio.wav').exists()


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
