"""Explicit source-mode verification; never labels results as Windows validation."""
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import socket
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--video', type=Path, required=True)
    parser.add_argument('--track', type=int, required=True)
    parser.add_argument('--language', choices=['en', 'zh'], required=True)
    parser.add_argument('--keep-wav', action='store_true')
    args = parser.parse_args()
    video = args.video.resolve(strict=True)
    artifacts = ROOT / 'artifacts'
    job = Path(tempfile.mkdtemp(prefix=f'source-{args.language}-', dir=artifacts))
    config = dict(video=str(video), output_dir=str(job), track=args.track, language=args.language,
                  model='base', device='cpu', keep_wav=args.keep_wav, markers=['>>', '[LAUGH]', '[MUSIC]'])
    (job / 'job.json').write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding='utf-8')
    with video.open('rb') as file:
        before = hashlib.file_digest(file, 'sha256').hexdigest()
    # A process-level networking guard checks model code does not attempt a connection.
    # This is not a substitute for a Windows machine disconnected at OS level.
    original_connect = socket.socket.connect
    def blocked(*args, **kwargs):
        raise AssertionError('Network connection attempted during local inference')
    socket.socket.connect = blocked
    started = time.monotonic()
    try:
        import main as entry
        from subtitle_app import worker
        events = []
        def capture(kind, **data):
            event = dict(type=kind, **data)
            events.append(event)
            print(json.dumps(event, ensure_ascii=False), flush=True)
        worker.emit = capture
        worker.run_job(config)
        assert events[-1]['type'] == 'done'
        output = Path(events[-1]['output'])
        assert output.is_file() and output.read_text(encoding='utf-8-sig').strip()
        assert (job / 'audio.wav').exists() == args.keep_wav
        with video.open('rb') as file:
            assert hashlib.file_digest(file, 'sha256').hexdigest() == before
        report = dict(platform=platform.platform(), execution='SOURCE_ONLY', model='official Whisper base',
                      device='cpu', elapsed_seconds=round(time.monotonic() - started, 2),
                      network_guard='socket.connect blocked in Python inference process',
                      input_sha256=before, input_preserved=True, keep_wav=args.keep_wav,
                      output=str(output), events=events, windows_packaging='NOT_RUN')
        (job / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        print(job)
    finally:
        socket.socket.connect = original_connect


if __name__ == '__main__':
    main()
