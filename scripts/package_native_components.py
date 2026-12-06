"""Create separate development app, Whisper backend, and model archives."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import tempfile
import zipfile


def regular_files(path: Path) -> list[Path]:
    metadata = path.lstat()
    if stat.S_ISLNK(metadata.st_mode) or getattr(metadata, 'st_file_attributes', 0) & 0x400:
        raise ValueError(f'Links and reparse points cannot be packaged: {path}')
    if stat.S_ISREG(metadata.st_mode):
        return [path]
    if not stat.S_ISDIR(metadata.st_mode):
        raise ValueError(f'Unsupported file type: {path}')
    files = []
    for child in sorted(path.iterdir()):
        files.extend(regular_files(child))
    return files


def check_ancestors(path: Path) -> None:
    for parent in [path, *path.parents]:
        if os.path.lexists(parent):
            metadata = parent.lstat()
            if stat.S_ISLNK(metadata.st_mode) or getattr(metadata, 'st_file_attributes', 0) & 0x400:
                raise ValueError(f'Links and reparse points cannot be used: {parent}')


def package_components(layout: Path, backend: str, output_dir: Path, recognizer: str = 'whisper') -> Path:
    if backend not in {'cpu', 'cuda'}:
        raise ValueError(f'Unsupported backend: {backend}')
    if recognizer not in {'whisper', 'qwen3'}:
        raise ValueError(f'Unsupported recognizer: {recognizer}')
    layout = Path(os.path.abspath(layout))
    output_dir = Path(os.path.abspath(output_dir))
    check_ancestors(layout)
    check_ancestors(output_dir)
    if not layout.is_dir():
        raise ValueError(f'Expected an assembled layout directory: {layout}')
    if output_dir.is_relative_to(layout):
        raise ValueError('Write component archives outside the assembled layout')
    component = f'backends/{recognizer}'
    worker = layout / component
    check_ancestors(worker / 'assets')
    for relative in (
        'offline-subtitles-native.exe', 'LICENSE',
        f'{component}/subtitle-worker.exe',
        f'{component}/assets/manifest.json',
        f'{component}/build-environment.txt',
    ):
        path = layout / relative
        if regular_files(path) != [path]:
            raise ValueError(f'Expected a regular file: {path}')
    for relative in (
        'licenses', f'{component}/_internal',
        f'{component}/assets/bin', f'{component}/licenses',
    ):
        path = layout / relative
        if not path.is_dir():
            raise ValueError(f'Expected a component directory: {path}')

    app_files = [layout / 'offline-subtitles-native.exe', layout / 'LICENSE']
    app_files.extend(regular_files(layout / 'licenses'))
    document = layout / 'NATIVE_DEVELOP.md'
    if os.path.lexists(document):
        if regular_files(document) != [document]:
            raise ValueError(f'Expected a regular document: {document}')
        app_files.append(document)
    backend_files = [worker / 'subtitle-worker.exe', worker / 'assets/manifest.json',
                     worker / 'build-environment.txt']
    for relative in ('_internal', 'assets/bin', 'licenses'):
        backend_files.extend(regular_files(worker / relative))
    asset_licenses = worker / 'assets/licenses'
    if os.path.lexists(asset_licenses):
        if not asset_licenses.is_dir():
            raise ValueError(f'Expected an asset license directory: {asset_licenses}')
        backend_files.extend(regular_files(asset_licenses))
    components = [
        ('app', 'offline-subtitles-native-app.zip', app_files),
        (f'{recognizer}-{backend}-backend', f'{recognizer}-{backend}-backend.zip', backend_files),
    ]
    models = layout / 'models'
    if os.path.lexists(models):
        if not models.is_dir():
            raise ValueError(f'Expected a model directory: {models}')
        model_files = regular_files(models)
        if model_files:
            if recognizer == 'qwen3':
                for directory in sorted((models / 'qwen3').iterdir()):
                    if directory.is_dir():
                        components.append((directory.name, directory.name + '.zip', regular_files(directory)))
            else:
                components.append(('models', 'whisper-models.zip', model_files))

    output_dir.mkdir(parents=True, exist_ok=True)
    check_ancestors(output_dir)
    lock = output_dir / '.native-dev-components.lock'
    with lock.open('x'):
        pass
    try:
        manifest_name = 'native-dev-components.json'
        names = [name for _, archive, _ in components for name in (archive, archive + '.sha256')]
        names.append(manifest_name)
        for name in names:
            if os.path.lexists(output_dir / name):
                raise FileExistsError(f'Refusing to overwrite {output_dir / name}')
        with tempfile.TemporaryDirectory(prefix='.native-components-', dir=output_dir) as directory:
            staged = Path(directory)
            manifest = {'schema': 1, 'development': True, 'components': []}
            for name, archive_name, files in components:
                archive = staged / archive_name
                with zipfile.ZipFile(archive, 'x', compression=zipfile.ZIP_DEFLATED,
                                     compresslevel=3, allowZip64=True) as package:
                    seen = set()
                    for path in sorted(files):
                        relative = path.relative_to(layout).as_posix()
                        if relative.casefold() in seen:
                            raise ValueError(f'Duplicate Windows archive path: {relative}')
                        seen.add(relative.casefold())
                        if regular_files(path) != [path]:
                            raise ValueError(f'Component file changed while packaging: {path}')
                        package.write(path, relative)
                with archive.open('rb') as file:
                    digest = hashlib.file_digest(file, 'sha256').hexdigest()
                (staged / (archive_name + '.sha256')).write_text(
                    f'{digest}  {archive_name}\n', encoding='ascii')
                manifest['components'].append({
                    'name': name, 'archive': archive_name, 'sha256': digest,
                    'size_bytes': archive.stat().st_size, 'install_root': '.',
                })
            (staged / manifest_name).write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
            for name in names:
                source, target = staged / name, output_dir / name
                if os.name == 'nt':
                    source.rename(target)
                else:
                    # POSIX rename replaces existing files. A same-volume hard
                    # link gives atomic publication with exclusive destination.
                    os.link(source, target)
                    source.unlink()
    finally:
        lock.unlink()
    return output_dir / 'native-dev-components.json'


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('layout', type=Path)
    parser.add_argument('--backend', choices=['cpu', 'cuda'], required=True)
    parser.add_argument('--output-dir', type=Path, required=True)
    parser.add_argument('--recognizer', choices=['whisper', 'qwen3'], default='whisper')
    args = parser.parse_args()
    print(package_components(args.layout, args.backend, args.output_dir, args.recognizer))


if __name__ == '__main__':
    main()
