import hashlib
import json
import zipfile

from scripts import package_update


def test_update_reconstructs_legacy_bundle_and_always_ships_executables(tmp_path):
    bundle = tmp_path / 'OfflineSubtitles'
    files = {
        'OfflineSubtitles.exe': b'gui' + bytes(package_update.REUSE_THRESHOLD),
        'subtitle-worker.exe': b'worker' + bytes(package_update.REUSE_THRESHOLD),
        '_internal/cuda.dll': bytes(package_update.REUSE_THRESHOLD),
        'assets/models/whisper/base.pt': bytes(package_update.REUSE_THRESHOLD),
        '_internal/module.pyd': b'small dependency',
        'assets/manifest.json': b'{}',
        '说明.txt': '中文'.encode('utf-8'),
    }
    for relative, content in files.items():
        path = bundle / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)

    archive = package_update.package_update(bundle)

    legacy = tmp_path / 'legacy'
    (legacy / '_internal').mkdir(parents=True)
    (legacy / 'assets/models/whisper').mkdir(parents=True)
    (legacy / '_internal/cuda.dll').write_bytes(files['_internal/cuda.dll'])
    (legacy / 'assets/models/whisper/base.pt').write_bytes(files['assets/models/whisper/base.pt'])
    (legacy / 'OfflineSubtitles.exe').write_bytes(b'old application')
    (legacy / 'subtitle-worker.exe').write_bytes(b'old worker')
    assert not (legacy / 'update-manifest.json').exists()

    with zipfile.ZipFile(archive) as package:
        manifest = json.loads(package.read('update-manifest.json'))
        assert manifest['format_version'] == 1
        assert manifest['bundle_name'] == 'OfflineSubtitles'
        assert set(manifest['files']) == set(files)
        assert {'apply_update.ps1', 'apply_update.cmd'} <= set(package.namelist())
        for relative, metadata in manifest['files'].items():
            payload_path = f'payload/OfflineSubtitles/{relative}'
            if relative in {'_internal/cuda.dll', 'assets/models/whisper/base.pt'}:
                assert metadata['source'] == 'installed'
                assert payload_path not in package.namelist()
                restored = (legacy / relative).read_bytes()
            else:
                assert metadata['source'] == 'payload'
                restored = package.read(payload_path)
            assert metadata['size'] == len(restored)
            assert metadata['sha256'] == hashlib.sha256(restored).hexdigest()
            assert restored == files[relative]

    expected = hashlib.sha256(archive.read_bytes()).hexdigest()
    assert archive.with_suffix('.zip.sha256').read_text() == f'{expected}  {archive.name}\n'
    assert not list(tmp_path.glob('*.lock'))
