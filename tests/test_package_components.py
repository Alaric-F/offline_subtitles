import importlib.util
import json
from pathlib import Path
import zipfile

import pytest

spec = importlib.util.spec_from_file_location('components', Path(__file__).parents[1] / 'scripts/package_native_components.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


@pytest.fixture
def layout(tmp_path):
    root = tmp_path / 'app'
    files = ['offline-subtitles-native.exe', 'LICENSE', 'licenses/nlohmann.txt',
             'backends/qwen3/subtitle-worker.exe', 'backends/qwen3/assets/manifest.json',
             'backends/qwen3/build-environment.txt', 'backends/qwen3/runtime-compatibility.json',
             'backends/qwen3/_internal/subtitle_app/worker.py', 'backends/qwen3/_internal/runtime.dll',
             'backends/qwen3/assets/bin/ffmpeg.exe', 'backends/qwen3/licenses/torch.txt',
             'models/qwen3/Qwen3-ASR-0.6B/model.safetensors',
             'models/qwen3/Qwen3-ForcedAligner-0.6B/model.safetensors']
    for name in files:
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text('{}' if name.endswith('compatibility.json') else name)
    return root


def test_program_update_excludes_runtime_models_and_preserves_runtime_identity(layout, tmp_path):
    manifest = module.package_components(layout, 'cpu', tmp_path / 'first')
    result = json.loads(manifest.read_text())
    with zipfile.ZipFile(manifest.parent / 'qwen3-cpu-program-update.zip') as package:
        names = package.namelist()
        assert 'payload/backends/qwen3/_internal/subtitle_app/worker.py' in names
        assert 'payload/backends/qwen3/subtitle-worker.exe' not in names
        assert 'apply_program_update.ps1' in names
        assert not any('/models/' in name or '/runtime.dll' in name or '/assets/bin/' in name for name in names)
    with zipfile.ZipFile(manifest.parent / 'qwen3-cpu-runtime.zip') as package:
        assert 'backends/qwen3/_internal/runtime.dll' in package.namelist()
        assert 'backends/qwen3/subtitle-worker.exe' in package.namelist()
        assert 'backends/qwen3/_internal/subtitle_app/worker.py' not in package.namelist()
    (layout / 'backends/qwen3/_internal/subtitle_app/worker.py').write_text('new program code')
    next_result = json.loads(module.package_components(layout, 'cpu', tmp_path / 'next').read_text())
    assert next_result['runtime_id'] == result['runtime_id']
    (layout / 'backends/qwen3/build-environment.txt').write_text('changed dependency')
    changed = json.loads(module.package_components(layout, 'cpu', tmp_path / 'changed').read_text())
    assert changed['runtime_id'] != result['runtime_id']


def test_packaging_does_not_overwrite_an_existing_update(layout, tmp_path):
    output = tmp_path / 'existing'
    output.mkdir()
    target = output / 'qwen3-cpu-program-update.zip'
    target.write_bytes(b'keep existing')
    with pytest.raises(FileExistsError):
        module.package_components(layout, 'cpu', output)
    assert target.read_bytes() == b'keep existing'
    assert list(output.iterdir()) == [target]


def test_large_runtime_extracts_from_independent_archives_without_joining_or_duplicates(layout, tmp_path, monkeypatch):
    monkeypatch.setattr(module, 'RUNTIME_ARCHIVE_BUDGET', 2500)
    root = layout / 'backends/qwen3/_internal'
    for i in range(4):
        (root / f'cuda{i}.dll').write_bytes(bytes([i]) * 1000)
    manifest = module.package_components(layout, 'cuda', tmp_path / 'archives')
    data = json.loads(manifest.read_text())
    parts = [c for c in data['components'] if c['name'].startswith('runtime')]
    assert len(parts) > 1 and all('-part' in c['archive'] for c in parts)
    restored = tmp_path / 'restored'
    names = set()
    for part in parts:
        with zipfile.ZipFile(manifest.parent / part['archive']) as package:
            assert not names.intersection(package.namelist())
            names.update(package.namelist())
            package.extractall(restored)
    for path in (layout / 'backends/qwen3').rglob('*'):
        if path.is_file() and '_internal/subtitle_app/' not in path.as_posix():
            assert (restored / path.relative_to(layout)).read_bytes() == path.read_bytes()
    assert json.loads((restored / '.components/qwen3-runtime.json').read_text())['runtime_id'] == data['runtime_id']


def test_single_oversize_runtime_file_is_rejected_before_publishing(layout, tmp_path, monkeypatch):
    monkeypatch.setattr(module, 'RUNTIME_ARCHIVE_BUDGET', 2500)
    (layout / 'backends/qwen3/_internal/oversize.dll').write_bytes(b'x' * 3000)
    with pytest.raises(ValueError, match='per-archive budget'):
        module.package_components(layout, 'cuda', tmp_path / 'archives')
    assert not (tmp_path / 'archives').exists()
