"""Separate frequently changed program files from runtimes and original models."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import tempfile
import zipfile

RUNTIME_ARCHIVE_BUDGET = 1_800_000_000
RELEASE_ASSET_LIMIT = 2_000_000_000


def runtime_archive_groups(files: list[Path], budget: int) -> list[list[Path]]:
    """Independent ZIPs: extract each into one folder, without joining volumes.

    Budget uncompressed bytes plus generous ZIP overhead. This bounds release
    assets without compressing/copying large CUDA libraries twice.
    """
    groups, group, used = [], [], 0
    for path in files:
        size = path.stat().st_size + 512 + 4 * len(str(path).encode('utf-8'))
        if size > budget:
            raise ValueError(f'Runtime file exceeds the per-archive budget: {path}')
        if group and used + size > budget:
            groups.append(group)
            group, used = [], 0
        group.append(path)
        used += size
    if group:
        groups.append(group)
    return groups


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


def package_components(layout: Path, backend: str, output_dir: Path, recognizer: str = 'qwen3') -> Path:
    if backend not in {'cpu', 'cuda'}:
        raise ValueError(f'Unsupported backend: {backend}')
    if recognizer not in {'qwen3'}:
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
        f'{component}/runtime-compatibility.json',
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
    program_sources = worker / '_internal/subtitle_app'
    if not program_sources.is_dir():
        raise ValueError('Application sources must be separate from the frozen runtime')
    source_files = regular_files(program_sources)
    if not source_files or any(path.suffix != '.py' for path in source_files):
        raise ValueError('Only application Python sources belong in the program component')
    runtime_files = [worker / 'subtitle-worker.exe', worker / 'assets/manifest.json',
                     worker / 'build-environment.txt', worker / 'runtime-compatibility.json']
    for relative in ('_internal', 'assets/bin', 'licenses'):
        runtime_files.extend(path for path in regular_files(worker / relative)
                             if not path.is_relative_to(program_sources))
    asset_licenses = worker / 'assets/licenses'
    if os.path.lexists(asset_licenses):
        if not asset_licenses.is_dir():
            raise ValueError(f'Expected an asset license directory: {asset_licenses}')
        runtime_files.extend(regular_files(asset_licenses))
    # Compatibility is based on the pinned dependency set and frozen layout,
    # not ZIP timestamps or a full rehash of the user's installed libraries.
    environment = sorted(worker.joinpath('build-environment.txt').read_text(encoding='utf-8-sig').splitlines())
    compatibility = json.loads((worker / 'runtime-compatibility.json').read_text())
    runtime_id = hashlib.sha256(json.dumps([2, backend, environment, compatibility], sort_keys=True).encode()).hexdigest()
    receipts = layout / '.components'
    check_ancestors(receipts)
    receipts.mkdir(exist_ok=True)
    runtime_receipt = receipts / 'qwen3-runtime.json'
    check_ancestors(runtime_receipt)
    runtime_receipt.write_text(json.dumps({'schema': 1, 'backend': backend, 'runtime_id': runtime_id}) + '\n')
    program_files = app_files + source_files
    program_receipt = receipts / 'qwen3-program.json'
    check_ancestors(program_receipt)
    entries = []
    for path in program_files:
        with path.open('rb') as stream:
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        entries.append({'path': path.relative_to(layout).as_posix(), 'sha256': digest,
                        'size': path.stat().st_size})
    program_receipt.write_text(json.dumps({'schema': 1, 'backend': backend,
        'runtime_id': runtime_id, 'files': entries}, indent=2) + '\n')
    program_files.append(program_receipt)
    runtime_files.append(runtime_receipt)
    components = [('program', f'qwen3-{backend}-program.zip', program_files)]
    groups = runtime_archive_groups(runtime_files, RUNTIME_ARCHIVE_BUDGET)
    for index, files in enumerate(groups, 1):
        suffix = '' if len(groups) == 1 else f'-part{index:02d}'
        components.append(('runtime' + suffix, f'qwen3-{backend}-runtime{suffix}.zip', files))
    models = layout / 'models'
    if os.path.lexists(models):
        if not models.is_dir():
            raise ValueError(f'Expected a model directory: {models}')
        model_files = regular_files(models)
        if model_files:
            for directory in sorted((models / 'qwen3').iterdir()):
                if directory.is_dir():
                    components.append((directory.name, directory.name + '.zip', regular_files(directory)))


    output_dir.mkdir(parents=True, exist_ok=True)
    check_ancestors(output_dir)
    lock = output_dir / '.native-dev-components.lock'
    with lock.open('x'):
        pass
    try:
        manifest_name = 'native-dev-components.json'
        names = [name for _, archive, _ in components for name in (archive, archive + '.sha256')]
        update_name = f'qwen3-{backend}-program-update.zip'
        names.extend([update_name, update_name + '.sha256'])
        names.append(manifest_name)
        for name in names:
            if os.path.lexists(output_dir / name):
                raise FileExistsError(f'Refusing to overwrite {output_dir / name}')
        with tempfile.TemporaryDirectory(prefix='.native-components-', dir=output_dir) as directory:
            staged = Path(directory)
            manifest = {'schema': 2, 'development': True, 'runtime_id': runtime_id, 'components': []}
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
                if archive.stat().st_size >= RELEASE_ASSET_LIMIT:
                    raise ValueError(f'Archive exceeds the release asset limit: {archive_name}')
                with archive.open('rb') as file:
                    digest = hashlib.file_digest(file, 'sha256').hexdigest()
                (staged / (archive_name + '.sha256')).write_text(
                    f'{digest}  {archive_name}\n', encoding='ascii')
                manifest['components'].append({
                    'name': name, 'archive': archive_name, 'sha256': digest,
                    'size_bytes': archive.stat().st_size, 'install_root': '.',
                })
            # An update carries only the small program payload. Its installer
            # backs up changed files in place, leaving runtime/model trees alone.
            update = staged / update_name
            with zipfile.ZipFile(update, 'x', compression=zipfile.ZIP_DEFLATED, compresslevel=3) as package:
                for path in program_files:
                    package.write(path, 'payload/' + path.relative_to(layout).as_posix())
                for name in ('apply_program_update.ps1', 'update_program.cmd'):
                    package.write(Path(__file__).parent / name, name)
            with update.open('rb') as stream:
                digest = hashlib.file_digest(stream, 'sha256').hexdigest()
            (staged / (update_name + '.sha256')).write_text(f'{digest}  {update_name}\n', encoding='ascii')
            manifest['components'].append({'name': 'program-update', 'archive': update_name,
                'sha256': digest, 'size_bytes': update.stat().st_size, 'install_root': '.',
                'requires_runtime_id': runtime_id})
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
    parser.add_argument('--recognizer', choices=['qwen3'], default='qwen3')
    args = parser.parse_args()
    print(package_components(args.layout, args.backend, args.output_dir, args.recognizer))


if __name__ == '__main__':
    main()
