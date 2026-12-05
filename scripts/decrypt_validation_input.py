"""Prepare a private validation archive from an authenticated encrypted input."""
import argparse
import base64
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import subprocess

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--envelope', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    envelope = json.loads(args.envelope.read_text(encoding='utf-8-sig'))['encrypted_input']
    ref, path = envelope['ref'], envelope['path']
    if not re.fullmatch('[0-9a-f]{40}', ref) or PurePosixPath(path).is_absolute() or '..' in PurePosixPath(path).parts:
        raise ValueError('Invalid encrypted input reference')
    args.output.parent.mkdir(parents=True, exist_ok=True)
    cipher_path = args.output.with_suffix(args.output.suffix + '.encrypted')
    with (args.output.parent / 'encrypted-input-fetch.log').open('wb') as log:
        subprocess.run(['git', 'fetch', '--no-tags', 'origin', ref], stdout=log, stderr=log, check=True)
        with cipher_path.open('wb') as cipher_file:
            subprocess.run(['git', 'show', f'{ref}:{path}'], stdout=cipher_file, stderr=log, check=True)
    try:
        ciphertext = cipher_path.read_bytes()
        if hashlib.sha256(ciphertext).hexdigest() != envelope['cipher_sha256']:
            raise ValueError('Encrypted input checksum mismatch')
        key = base64.b64decode(envelope['key_b64'], validate=True)
        nonce = base64.b64decode(envelope['nonce_b64'], validate=True)
        if len(key) != 32 or len(nonce) != 12:
            raise ValueError('Invalid AES-GCM input parameters')
        plaintext = AESGCM(key).decrypt(nonce, ciphertext, None)
        if hashlib.sha256(plaintext).hexdigest() != envelope['plaintext_sha256']:
            raise ValueError('Private validation archive checksum mismatch')
        with args.output.open('xb') as output:
            output.write(plaintext)
        print(f'Private validation archive prepared ({len(plaintext)} bytes)')
    finally:
        cipher_path.unlink(missing_ok=True)
        args.envelope.unlink(missing_ok=True)


if __name__ == '__main__':
    main()
