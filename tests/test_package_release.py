import hashlib
from pathlib import Path
import subprocess
import zipfile

import pytest

from scripts import package_release


def test_default_zip_preserves_complete_portable_tree(tmp_path):
    folder = tmp_path / 'OfflineSubtitles'
    (folder / 'assets/models/whisper').mkdir(parents=True)
    (folder / '_internal').mkdir()
    files = {
        'OfflineSubtitles.exe': b'gui',
        'subtitle-worker.exe': b'worker',
        '_internal/cuda.dll': bytes(range(256)),
        'assets/models/whisper/base.pt': b'model',
        '说明.txt': '中文'.encode('utf-8'),
    }
    for relative, content in files.items():
        (folder / relative).write_bytes(content)

    archive = package_release.package_release(folder)

    with zipfile.ZipFile(archive) as output:
        assert set(output.namelist()) == {f'OfflineSubtitles/{name}' for name in files}
        for relative, content in files.items():
            assert output.read(f'OfflineSubtitles/{relative}') == content
    expected = hashlib.sha256(archive.read_bytes()).hexdigest()
    assert archive.with_suffix('.zip.sha256').read_text() == f'{expected}  {archive.name}\n'
    assert not list(tmp_path.glob('*.lock'))


def test_existing_release_is_preserved(tmp_path):
    folder = tmp_path / 'OfflineSubtitles'
    folder.mkdir()
    archive = tmp_path / 'OfflineSubtitles-windows-x64.zip'
    archive.write_bytes(b'existing release')

    with pytest.raises(FileExistsError):
        package_release.package_release(folder)

    assert archive.read_bytes() == b'existing release'
    assert not list(tmp_path.glob('*.lock'))


def test_failed_7z_does_not_publish_partial_release(tmp_path, monkeypatch):
    folder = tmp_path / 'OfflineSubtitles'
    folder.mkdir()
    monkeypatch.setattr(package_release.shutil, 'which', lambda name: '7z')

    def fail_after_partial_output(command, **kwargs):
        Path(command[-2]).write_bytes(b'partial archive')
        raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(package_release.subprocess, 'run', fail_after_partial_output)

    with pytest.raises(subprocess.CalledProcessError):
        package_release.package_release(folder, '7z')

    assert list(tmp_path.iterdir()) == [folder]
