"""Package application updates that reuse checksum-matched installed assets."""
import argparse
import hashlib
import json
from pathlib import Path
import tempfile
import zipfile


BUNDLE_NAME = 'OfflineSubtitles'
REUSE_THRESHOLD = 8 * 1024 * 1024


def package_update(folder: Path, output: Path | None = None) -> Path:
    folder = folder.resolve(strict=True)
    if not folder.is_dir():
        raise ValueError(f'Expected a directory: {folder}')
    for filename in ('OfflineSubtitles.exe', 'subtitle-worker.exe'):
        if not (folder / filename).is_file():
            raise FileNotFoundError(folder / filename)

    archive = (output or folder.parent / f'{BUNDLE_NAME}-windows-x64-update.zip').resolve()
    if archive.is_relative_to(folder):
        raise ValueError('Write the update archive outside the portable directory')
    archive.parent.mkdir(parents=True, exist_ok=True)
    checksum = archive.with_suffix(archive.suffix + '.sha256')
    lock = archive.with_suffix(archive.suffix + '.lock')
    lock.touch(exist_ok=False)
    try:
        if archive.exists() or checksum.exists():
            raise FileExistsError(f'Refusing to overwrite {archive} or its checksum')
        manifest = {'format_version': 1, 'bundle_name': BUNDLE_NAME, 'files': {}}
        with tempfile.TemporaryDirectory(prefix='.update-', dir=archive.parent) as directory:
            staged_archive = Path(directory) / archive.name
            with zipfile.ZipFile(staged_archive, 'x', compression=zipfile.ZIP_DEFLATED,
                                 compresslevel=3, allowZip64=True) as package:
                for path in sorted(folder.rglob('*')):
                    if not path.is_file():
                        continue
                    relative = path.relative_to(folder).as_posix()
                    with path.open('rb') as file:
                        digest = hashlib.file_digest(file, 'sha256').hexdigest()
                    size = path.stat().st_size
                    reuse = size >= REUSE_THRESHOLD and relative.startswith(('_internal/', 'assets/'))
                    manifest['files'][relative] = {
                        'sha256': digest, 'size': size,
                        'source': 'installed' if reuse else 'payload',
                    }
                    if not reuse:
                        package.write(path, f'payload/{BUNDLE_NAME}/{relative}')
                package.writestr('update-manifest.json', json.dumps(manifest, ensure_ascii=False, indent=2))
                for filename in ('apply_update.ps1', 'apply_update.cmd'):
                    package.write(Path(__file__).resolve().parent / filename, filename)

            with staged_archive.open('rb') as file:
                digest = hashlib.file_digest(file, 'sha256').hexdigest()
            staged_checksum = Path(directory) / checksum.name
            staged_checksum.write_text(f'{digest}  {archive.name}\n', encoding='ascii')
            staged_archive.rename(archive)
            staged_checksum.rename(checksum)
    finally:
        lock.unlink()
    print(f'{archive} ({archive.stat().st_size:,} bytes)')
    return archive


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('directory', type=Path)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    package_update(args.directory, args.output)


if __name__ == '__main__':
    main()
