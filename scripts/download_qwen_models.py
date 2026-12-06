"""Explicit model preparation, never invoked by the offline desktop program."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
from urllib.request import urlopen


def download(output: Path) -> None:
    manifest = json.loads((Path(__file__).resolve().parents[1] / 'assets/qwen3-models.json').read_text())
    for model in manifest['models']:
        directory = output / model['repository'].split('/')[-1]
        directory.mkdir(parents=True, exist_ok=True)
        for name, expected in model['files'].items():
            target = directory / name
            if target.is_file() and target.stat().st_size == expected['bytes']:
                with target.open('rb') as stream:
                    if hashlib.file_digest(stream, 'sha256').hexdigest() == expected['sha256']:
                        continue
            url = f"https://huggingface.co/{model['repository']}/resolve/{model['revision']}/{name}"
            pending = target.with_name(target.name + '.partial')
            with urlopen(url, timeout=90) as response, pending.open('wb') as stream:
                shutil.copyfileobj(response, stream, 1024 * 1024)
            with pending.open('rb') as stream:
                actual = hashlib.file_digest(stream, 'sha256').hexdigest()
            if pending.stat().st_size != expected['bytes'] or actual != expected['sha256']:
                raise RuntimeError(f'Model download integrity failure: {name}')
            pending.replace(target)
        shutil.copyfile(Path(__file__).resolve().parents[1] / 'assets/licenses/qwen3-Apache-2.0.txt',
                        directory / 'LICENSE.txt')
        print(f"Verified official model: {model['repository']}", flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, required=True)
    download(parser.parse_args().output)
