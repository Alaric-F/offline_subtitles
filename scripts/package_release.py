"""ZIP64-capable portable directory packager (handles multi-GB CUDA builds)."""
import argparse
import hashlib
from pathlib import Path
import zipfile

parser = argparse.ArgumentParser()
parser.add_argument('directory', type=Path)
args = parser.parse_args()
folder = args.directory.resolve(strict=True)
archive = folder.parent / f'{folder.name}-windows-x64.zip'
if archive.exists():
    raise SystemExit(f'Refusing to overwrite {archive}')
with zipfile.ZipFile(archive, 'x', compression=zipfile.ZIP_DEFLATED, compresslevel=3, allowZip64=True) as output:
    for path in sorted(folder.rglob('*')):
        if path.is_file():
            output.write(path, path.relative_to(folder.parent))
with archive.open('rb') as file:
    digest = hashlib.file_digest(file, 'sha256').hexdigest()
archive.with_suffix('.zip.sha256').write_text(f'{digest}  {archive.name}\n', encoding='ascii')
print(archive)
