"""One-shot promotion of public components, never private diagnostics."""
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import time

REPO = 'Alaric-F/offline_subtitles'
SOURCE = 'private-validation-qwen3-20261206'
DESTINATION = 'v0.2.0-beta.1'
COMMIT = '8550bfc9793fbb2a661a923a3608f106c9576397'
BUILDS = {'cpu': 47606997545, 'cuda': 47607472562}
MODELS = {'Qwen3-ASR-0.6B', 'Qwen3-ForcedAligner-0.6B'}


def command(*args, data=None):
    return subprocess.run(args, input=data, text=True, capture_output=True, check=True).stdout


def api(path, data=None):
    args = ['gh', 'api', path]
    if data is not None:
        args += ['--method', 'PATCH', '--input', '-']
    return json.loads(command(*args, data=json.dumps(data) if data is not None else None))


def release(tag):
    return json.loads(command('gh', 'release', 'view', tag, '--repo', REPO,
                             '--json', 'apiUrl,tagName,isDraft,targetCommitish'))


def digest(path):
    with path.open('rb') as file:
        return hashlib.file_digest(file, 'sha256').hexdigest()


source, destination = release(SOURCE), release(DESTINATION)
assert source['isDraft'] and source['tagName'] == SOURCE
assert destination['tagName'] == DESTINATION and destination['targetCommitish'] == COMMIT
pull = api(f'repos/{REPO}/pulls/4')
assert pull['merged'] and pull['merge_commit_sha'] == COMMIT
assert not api(f'repos/{REPO}')['private']
destination_id = destination['apiUrl'].rsplit('/', 1)[-1]
expected = set()


def upload(path):
    expected.add(path.name)
    existing = {item['name']: item for item in api(f'repos/{REPO}/releases/{destination_id}/assets')}
    if path.name in existing:
        item = existing[path.name]
        if item.get('digest') != 'sha256:' + digest(path) or item['size'] != path.stat().st_size:
            raise RuntimeError('Existing public asset differs: ' + path.name)
    else:
        command('gh', 'release', 'upload', DESTINATION, str(path), '--repo', REPO)
    print('Verified public component:', path.name, path.stat().st_size, flush=True)


for backend, run_id in BUILDS.items():
    # CPU long-audio verification can continue after its component build passes.
    # CUDA is built on a CPU runner; this does not validate GPU inference.
    for attempt in range(91):
        jobs = api(f'repos/{REPO}/actions/runs/{run_id}/jobs')['jobs']
        steps = [step for job in jobs for step in job['steps']]
        build = next(step for step in steps if step['name'].startswith('Build '))
        preserve = next(step for step in steps if step['name'].startswith('Preserve only reusable public'))
        if build['conclusion'] == preserve['conclusion'] == 'success':
            break
        if any(step['conclusion'] in {'failure', 'cancelled', 'timed_out'} for step in (build, preserve)):
            raise RuntimeError('Component build/preservation failed')
        if attempt == 90:
            raise TimeoutError('Components are not ready')
        time.sleep(10)
    run = api(f'repos/{REPO}/actions/runs/{run_id}')
    assert run['head_branch'] == 'validation/qwen3-native'
    # All shipped code, runtime pins and model checksums must match merged main.
    # Only packaging and temporary validation helpers may differ.
    command('git', 'diff', '--exit-code', COMMIT, run['head_sha'], '--',
            'subtitle_app', 'native/windows', 'main_worker.py', 'qwen-worker.spec',
            'requirements-qwen.txt', 'assets', 'scripts/build_qwen_windows.ps1',
            'scripts/collect_licenses.py')
    with tempfile.TemporaryDirectory(prefix='qwen-public-components-') as temporary:
        directory = Path(temporary)

        def download(name):
            assert release(SOURCE)['isDraft']
            stored_name = f'{run_id}-{name}'
            command('gh', 'release', 'download', SOURCE, '--repo', REPO,
                    '--pattern', stored_name, '--dir', str(directory))
            return directory / stored_name

        manifest = json.loads(download('native-dev-components.json').read_text(encoding='utf-8-sig'))
        selected = []
        for item in manifest['components']:
            name, archive = item['name'], item['archive']
            if name in MODELS:
                assert archive == name + '.zip'
                if backend == 'cuda':
                    continue  # Both runtimes share the CPU build's model archives.
            elif name in {'program', 'program-update', 'runtime'} or (
                    name.startswith('runtime-part') and name[len('runtime-part'):].isdigit()):
                assert archive == f'qwen3-{backend}-{name}.zip'
            else:
                raise RuntimeError('Unexpected component, refusing publication')
            assert Path(archive).name == archive and item['install_root'] == '.'
            local = download(archive)
            assert local.stat().st_size == item['size_bytes'] and digest(local) == item['sha256']
            public_file = local.with_name(archive)
            local.rename(public_file)
            checksum = public_file.with_name(archive + '.sha256')
            checksum.write_text(f'{item["sha256"]}  {archive}\n', encoding='ascii')
            upload(public_file)
            upload(checksum)
            public_file.unlink()
            checksum.unlink()
            selected.append(item)
        names = {item['name'] for item in selected}
        assert {'program', 'program-update'} <= names and any(n.startswith('runtime') for n in names)
        if backend == 'cpu':
            assert MODELS <= names
        manifest.update(components=selected, release_tag=DESTINATION, release_commit=COMMIT,
                        build_run=run_id, gpu_hardware_tested=False)
        released_manifest = directory / f'components-{backend}.json'
        released_manifest.write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
        upload(released_manifest)

actual = {item['name'] for item in api(f'repos/{REPO}/releases/{destination_id}/assets')}
assert actual == expected, 'Unrecognized assets; refusing to publish'
assert release(SOURCE)['isDraft'], 'Private validation release must remain unpublished'
api(f'repos/{REPO}/releases/{destination_id}', {'draft': False, 'prerelease': True, 'make_latest': 'false'})
assert not release(DESTINATION)['isDraft']
print('Published Qwen beta from merged main:', DESTINATION, flush=True)
