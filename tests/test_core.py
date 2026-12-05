from pathlib import Path
import pytest
from subtitle_app.core import (Segment, clean_text, extract_command, parse_probe, publish_new_file,
                               render_srt, timestamp, validate_output_name, write_srt)


def test_literal_markers_case_and_whitespace():
    assert clean_text(' >> Hello [laugh] world [MUSIC]\n中文 ', ['>>', '[LAUGH]', '[MUSIC]']) == 'Hello world 中文'
    assert clean_text('a.b [NEWS]', ['.']) == 'ab [NEWS]'
    assert clean_text('[NEWS] hi', []) == '[NEWS] hi'


def test_timestamps_round_carry_and_long_duration():
    assert timestamp(59.9996) == '00:01:00,000'
    assert timestamp(360001.001) == '100:00:01,001'
    for bad in [-1, float('nan'), float('inf')]:
        with pytest.raises(ValueError):
            timestamp(bad)


def test_srt_same_timing_and_no_empty_cues():
    segments = [Segment(0, 1.234, ''), Segment(2, 4, 'hello\nworld')]
    text = render_srt(segments)
    assert text == '1\n00:00:02,000 --> 00:00:04,000\nhello world\n'
    with pytest.raises(ValueError):
        render_srt([Segment(2, 1, 'bad')])


def test_srt_exclusive_utf8_bom(tmp_path):
    path = tmp_path / '中文.srt'
    write_srt(path, '中文')
    assert path.read_bytes().startswith(b'\xef\xbb\xbf')
    with pytest.raises(FileExistsError):
        write_srt(path, 'overwrite')
    assert path.read_text(encoding='utf-8-sig') == '中文'


def test_probe_preserves_absolute_index_and_missing_metadata():
    tracks, duration = parse_probe({'streams': [
        {'index': 0, 'codec_type': 'video'},
        {'index': 2, 'codec_type': 'audio', 'codec_name': 'aac', 'channels': 2, 'tags': {'LANGUAGE': 'eng'}},
        {'index': 5, 'codec_type': 'audio'}], 'format': {'duration': 'N/A'}})
    assert [t.index for t in tracks] == [2, 5]
    assert tracks[0].language == 'eng'
    assert duration is None
    command = extract_command(Path('ffmpeg.exe'), Path('name with 中文.mp4'), 5, Path('audio.wav'))
    assert command[command.index('-map') + 1] == '0:5'
    assert '-n' in command and '-y' not in command


@pytest.mark.parametrize('name', ['', '.', '..', '../escape.srt', r'..\escape.srt',
                                  r'C:\escape.srt', 'bad:stream.srt', 'bad?.srt', 'bad\x00.srt',
                                  'bad\n.srt', 'CON.srt', 'con.extra.srt', 'LPT1.srt',
                                  'COM¹.srt', 'NUL .srt', 'trailing.srt ', 'trailing.srt.',
                                  'video.mp4', 'a' * 252 + '.srt'])
def test_output_name_rejects_windows_unsafe_names(name):
    with pytest.raises(ValueError, match='output_name'):
        validate_output_name(name)


def test_output_name_accepts_unicode_spaces_and_srt_case():
    assert validate_output_name('视频 final.SRT') == '视频 final.SRT'


def test_complete_file_publication_never_replaces_existing_bytes(tmp_path):
    pending, output = tmp_path / 'pending', tmp_path / 'subtitle.srt'
    pending.write_bytes(b'complete new subtitle')
    output.write_bytes(b'old subtitle')
    with pytest.raises(FileExistsError):
        publish_new_file(pending, output)
    assert output.read_bytes() == b'old subtitle'
    assert pending.read_bytes() == b'complete new subtitle'
    output.unlink()
    publish_new_file(pending, output)
    assert output.read_bytes() == b'complete new subtitle'
    assert not pending.exists()
