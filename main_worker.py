"""Console-only entry point for the separately distributed Whisper backend."""
from __future__ import annotations

import sys


def main() -> int:
    if len(sys.argv) < 2:
        print("Use --capabilities, --probe FILE, --worker JOB, --self-check, or --model-check.", file=sys.stderr)
        return 2
    from subtitle_app.worker import cli
    return cli(sys.argv[1:])


if __name__ == "__main__":
    raise SystemExit(main())
