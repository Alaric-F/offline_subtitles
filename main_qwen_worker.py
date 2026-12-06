"""Independent Qwen3 worker; capability discovery imports no ML libraries."""
import sys
from subtitle_app.worker import cli

if __name__ == "__main__":
    raise SystemExit(cli(sys.argv[1:], default_recognizer="qwen3"))
