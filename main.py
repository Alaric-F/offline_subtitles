from __future__ import annotations
import sys


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] in {"--worker", "--probe", "--self-check", "--model-check", "--capabilities"}:
        from subtitle_app.worker import cli
        return cli(sys.argv[1:])
    from subtitle_app.gui import run
    return run()


if __name__ == "__main__":
    raise SystemExit(main())
