"""Package a complete portable directory as ZIP64 or a compact 7z archive."""
import argparse
import hashlib
from pathlib import Path
import shutil
import subprocess
import tempfile
import zipfile


def package_release(folder: Path, archive_format: str = 'zip') -> Path:
    folder = folder.resolve(strict=True)
    if not folder.is_dir():
        raise ValueError(f'Expected a directory: {folder}')
    if archive_format not in {'zip', '7z'}:
        raise ValueError(f'Unsupported archive format: {archive_format}')
    archive = folder.parent / f'{folder.name}-windows-x64.{archive_format}'
    checksum = archive.with_suffix(archive.suffix + '.sha256')
    lock = archive.with_suffix(archive.suffix + '.lock')
    # Serialize concurrent packaging attempts and retain existing releases.
    lock.touch(exist_ok=False)
    try:
        if archive.exists() or checksum.exists():
            raise FileExistsError(f'Refusing to overwrite {archive} or its checksum')
        with tempfile.TemporaryDirectory(prefix='.package-', dir=folder.parent) as directory:
            staged_archive = Path(directory) / archive.name
            if archive_format == 'zip':
                with zipfile.ZipFile(staged_archive, 'x', compression=zipfile.ZIP_DEFLATED,
                                     compresslevel=3, allowZip64=True) as output:
                    for path in sorted(folder.rglob('*')):
                        if path.is_file():
                            output.write(path, path.relative_to(folder.parent))
            else:
                seven_zip = shutil.which('7z') or shutil.which('7zz')
                if not seven_zip:
                    raise RuntimeError('7z packaging requires 7-Zip (7z or 7zz on PATH)')
                subprocess.run([seven_zip, 'a', '-t7z', '-m0=LZMA2', '-mx=7', '-md=64m',
                                '-mmt=on', '-ms=256m', str(staged_archive), folder.name],
                               cwd=folder.parent, check=True)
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
    parser.add_argument('--format', choices=['zip', '7z'], default='zip', dest='archive_format')
    args = parser.parse_args()
    package_release(args.directory, args.archive_format)


if __name__ == '__main__':
    main()
