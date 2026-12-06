"""Real FFmpeg sample/timestamp checks, independent of ASR model timing."""
from array import array
from fractions import Fraction
import json
from pathlib import Path
import shutil
import subprocess
import wave

import pytest

from subtitle_app import worker
from subtitle_app.core import Segment, extract_command, timeline_origin


@pytest.fixture(scope="module")
def tools():
    project = Path(__file__).resolve().parents[1]
    paths = []
    for name in ("ffmpeg", "ffprobe"):
        candidate = shutil.which(name)
        if not candidate:
            bundled = project / "assets" / "bin" / (name + ".exe")
            candidate = str(bundled) if bundled.is_file() else None
        if not candidate:
            pytest.skip("Real FFmpeg and FFprobe required")
        paths.append(Path(candidate))
    return paths


def run(*args):
    return subprocess.run([str(arg) for arg in args], check=True, capture_output=True, timeout=30)


def inspect(ffprobe, source):
    return json.loads(run(ffprobe, "-v", "error", "-show_streams", "-show_format",
                          "-of", "json", source).stdout)


def pcm(path):
    with wave.open(str(path), "rb") as audio:
        assert audio.getframerate() == 16000
        assert audio.getnchannels() == 1 and audio.getsampwidth() == 2
        return array("h", audio.readframes(audio.getnframes()))


def first_sound(samples):
    return next(index for index, value in enumerate(samples) if abs(value) > 100) / 16000


@pytest.mark.parametrize("origin", [0, 5])
def test_selected_track_offset_survives_nonzero_container_origin(tools, tmp_path, monkeypatch, origin):
    ffmpeg, ffprobe = tools
    source = tmp_path / "多音轨 offset.mkv"
    run(ffmpeg, "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=32x32:r=10:d=3",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=1",
        "-f", "lavfi", "-i", "sine=frequency=880:sample_rate=48000:duration=1",
        "-filter_complex", f"[0:v]setpts=PTS+{origin}/TB[v];[1:a]asetpts=PTS+{origin}/TB[a1];"
        f"[2:a]asetpts=PTS+{origin + 1.25}/TB[a2]", "-map", "[v]", "-map", "[a1]",
        "-map", "[a2]", "-c:v", "ffv1", "-fps_mode", "passthrough", "-c:a", "pcm_s16le",
        "-avoid_negative_ts", "disabled", source)
    info = inspect(ffprobe, source)
    assert timeline_origin(info) == origin
    assert float(info["streams"][2]["start_time"]) == origin + 1.25
    # Exercise the actual worker probe -> extract -> recognize -> SRT path. The fake
    # recognizer reports the observed first sample, so no ASR estimate can mask drift.
    model = tmp_path / "unused-model"
    model.mkdir()
    from subtitle_app.backends import qwen3
    monkeypatch.setattr(qwen3, "validate_model", lambda path, **kwargs: path)
    output = tmp_path / "job"
    output.mkdir()
    monkeypatch.setattr(worker, "executable", lambda name: ffmpeg if name == "ffmpeg" else ffprobe)

    def recognize(wav, *args):
        samples = pcm(wav)
        assert len(samples) == 36000  # 1.25 s leading silence + 1 s selected audio.
        start = first_sound(samples)
        assert start == pytest.approx(1.25, abs=1 / 16000)
        return [Segment(start, start + .5, "selected track")]

    monkeypatch.setattr(worker, "recognize", recognize)
    worker.CANCELLED.clear()
    worker.run_job(dict(video=str(source), output_dir=str(output), model_path=str(model),
                        track=2, language="en", device="cpu", keep_wav=False, markers=[]))
    text = (output / source.with_suffix(".srt").name).read_text(encoding="utf-8-sig")
    assert "00:00:01,250 --> 00:00:01,750" in text


@pytest.mark.parametrize("video_start,audio_start,expected_sound", [(-5, -3, 2), (0, -1, .0301)])
def test_negative_mpegts_origin_keeps_common_zero_and_codec_delay(
        tools, tmp_path, video_start, audio_start, expected_sound):
    ffmpeg, ffprobe = tools
    source = tmp_path / "negative.ts"
    run(ffmpeg, "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=32x32:r=25:d=4",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=16000:duration=1",
        "-filter_complex", f"[0:v]setpts=PTS+({video_start})/TB[v];"
        f"[1:a]asetpts=PTS+({audio_start})/TB[a]", "-map", "[v]", "-map", "[a]",
        "-c:v", "mpeg2video", "-fps_mode", "passthrough", "-c:a", "mp2", "-b:a", "64k",
        "-avoid_negative_ts", "disabled", "-muxdelay", "0", source)
    info = inspect(ffprobe, source)
    assert timeline_origin(info) < 0
    output = tmp_path / "audio.wav"
    run(*extract_command(ffmpeg, source, 1, output, timeline_origin(info)))
    samples = pcm(output)
    assert first_sound(samples) == pytest.approx(expected_sound, abs=.002)
    if video_start == -5:
        assert len(samples) / 16000 == pytest.approx(2.9779375, abs=.002)
    else:
        assert len(samples) == 16128  # MP2 priming and tail are preserved, not trimmed twice.


def test_timestamp_gap_is_silence_instead_of_compressed_playback(tools, tmp_path):
    ffmpeg, ffprobe = tools
    source = tmp_path / "gap.mkv"
    run(ffmpeg, "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=32x32:r=10:d=3",
        "-f", "lavfi", "-i", "sine=frequency=880:sample_rate=48000:duration=2",
        "-filter_complex", r"[1:a]asetpts=PTS+gte(T\,1)*0.5/TB[a]", "-map", "0:v",
        "-map", "[a]", "-c:v", "ffv1", "-c:a", "pcm_s16le", source)
    output = tmp_path / "audio.wav"
    run(*extract_command(ffmpeg, source, 1, output, timeline_origin(inspect(ffprobe, source))))
    samples = pcm(output)
    assert len(samples) / 16000 == pytest.approx(2.5, abs=.001)
    assert max(abs(value) for value in samples[17600:23200]) == 0
    assert max(abs(value) for value in samples[25600:27200]) > 100


def test_aac_encoder_priming_is_not_added_twice(tools, tmp_path):
    ffmpeg, ffprobe = tools
    source = tmp_path / "priming.mp4"
    run(ffmpeg, "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=32x32:r=10:d=2",
        "-f", "lavfi", "-i", "sine=frequency=880:sample_rate=48000:duration=1",
        "-filter_complex", "[1:a]asetpts=PTS+0.25/TB[a]", "-map", "0:v", "-map", "[a]",
        "-c:v", "mpeg4", "-c:a", "aac", "-movie_timescale", "1000",
        "-avoid_negative_ts", "disabled", source)
    info = inspect(ffprobe, source)
    frames = json.loads(run(ffprobe, "-v", "error", "-select_streams", "a:0", "-show_frames",
                            "-show_entries", "frame=pts", "-of", "json", source).stdout)["frames"]
    # AAC pre-echo and priming vary by encoder version. Its first audible sample
    # need not be the original sine's .25 s start. Use decoded frame timestamps
    # after edit-list/skip-sample handling and independent unaligned PCM instead.
    first_pts = Fraction(frames[0]["pts"]) * Fraction(info["streams"][1]["time_base"])
    padding = (first_pts - Fraction(str(timeline_origin(info)))) * 16000
    assert padding > 0 and padding.denominator == 1
    reference = array("h", run(ffmpeg, "-v", "error", "-i", source, "-map", "0:a:0",
                               "-vn", "-sn", "-dn", "-ac", "1", "-ar", "16000",
                               "-c:a", "pcm_s16le", "-f", "s16le", "pipe:1").stdout)
    output = tmp_path / "audio.wav"
    run(*extract_command(ffmpeg, source, 1, output, timeline_origin(info)))
    actual = pcm(output)
    padding = int(padding)
    assert len(actual) == padding + len(reference)
    assert all(sample == 0 for sample in actual[:padding])
    assert actual[padding:] == reference


def test_long_resampling_does_not_accumulate_duration_drift(tools, tmp_path):
    ffmpeg, _ = tools
    source = tmp_path / "long.wav"
    run(ffmpeg, "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono",
        "-t", "600.125", "-c:a", "pcm_s16le", source)
    output = tmp_path / "audio.wav"
    run(*extract_command(ffmpeg, source, 0, output))
    with wave.open(str(source), "rb") as original, wave.open(str(output), "rb") as result:
        assert abs(original.getnframes() / original.getframerate()
                   - result.getnframes() / result.getframerate()) <= 1 / 16000
        assert result.getnframes() == 9602000


def test_timeline_origin_handles_missing_or_nonfinite_metadata():
    assert timeline_origin({}) == 0
    assert timeline_origin({"format": {"start_time": "N/A"}, "streams": [
        {"start_time": "nan"}, {"start_time": "-2.5"}, {"start_time": "3"}]}) == -2.5
    assert timeline_origin({"format": {"start_time": "5"}, "streams": [{"start_time": "6"}]}) == 5
