"""Build-time fixture with non-speech first audio and real speech second audio."""
import argparse
import hashlib
from pathlib import Path
import subprocess
import urllib.request

parser = argparse.ArgumentParser()
parser.add_argument('--ffmpeg', type=Path, required=True)
parser.add_argument('--output', type=Path, required=True)
args = parser.parse_args()
args.output.parent.mkdir(parents=True, exist_ok=True)
sample = args.output.parent / 'jfk.flac'
url = 'https://raw.githubusercontent.com/openai/whisper/6e3be77e1a105e59086e3e21ff5f609fd6fa89a5/tests/jfk.flac'
with urllib.request.urlopen(url, timeout=60) as response:
    data = response.read()
if hashlib.sha256(data).hexdigest() != '63a4b1e4c1dc655ac70961ffbf518acd249df237e5a0152faae9a4a836949715':
    raise RuntimeError('Sample SHA-256 mismatch')
sample.write_bytes(data)
subprocess.run([str(args.ffmpeg.resolve()), '-v', 'error', '-n',
                '-f', 'lavfi', '-i', 'color=c=black:s=320x180:r=12:d=11',
                '-f', 'lavfi', '-i', 'sine=frequency=440:duration=11', '-i', str(sample.resolve()),
                '-map', '0:v', '-map', '1:a', '-map', '2:a', '-c:v', 'mpeg4', '-c:a', 'pcm_s16le',
                '-metadata:s:a:0', 'title=Tone - do not select',
                '-metadata:s:a:1', 'language=eng', '-metadata:s:a:1', 'title=English speech',
                '-t', '11', str(args.output.resolve())], check=True)
print(args.output)
