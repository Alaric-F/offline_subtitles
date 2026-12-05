"""Online build-time tool. Never imported by the application."""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import sys

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description="联网准备离线模型和本地 FFmpeg")
    parser.add_argument("--whisper", nargs="+", default=["base"], choices=["tiny", "base", "small", "medium", "large-v3"])
    parser.add_argument("--ffmpeg-dir", type=Path, help="包含 ffmpeg/ffprobe 的目录；Windows 构建需 exe")
    parser.add_argument("--ffmpeg-license", type=Path, help="此 FFmpeg 发行版的许可证文件或目录")
    parser.add_argument("--skip-download", action="store_true")
    args = parser.parse_args()
    root = ROOT / "assets"
    (root / "bin").mkdir(parents=True, exist_ok=True)
    metadata = {}
    manifest_path = root / "manifest.json"
    if manifest_path.exists():
        metadata = json.loads(manifest_path.read_text(encoding="utf-8")).get("sources", {})
    if args.ffmpeg_dir:
        for name in ("ffmpeg", "ffprobe"):
            filename = name + (".exe" if sys.platform == "win32" else "")
            shutil.copy2(args.ffmpeg_dir / filename, root / "bin" / filename)
        if not args.ffmpeg_license or not args.ffmpeg_license.exists():
            raise SystemExit("提供 --ffmpeg-license，保留所使用 FFmpeg 发行版的许可证。")
        dest = root / "licenses" / "ffmpeg"
        dest.mkdir(parents=True, exist_ok=True)
        if args.ffmpeg_license.is_dir():
            shutil.copytree(args.ffmpeg_license, dest, dirs_exist_ok=True)
        else:
            shutil.copy2(args.ffmpeg_license, dest / args.ffmpeg_license.name)
    if not args.skip_download:
        import whisper
        whisper_dir = root / "models" / "whisper"
        whisper_dir.mkdir(parents=True, exist_ok=True)
        for name in args.whisper:
            url = whisper._MODELS[name]
            whisper._download(url, str(whisper_dir), False)  # Official downloader verifies upstream SHA-256.
            metadata[f"whisper/{name}"] = {"url": url, "sha256": url.split("/")[-2]}
    for name in args.whisper:
        if not (root / "models" / "whisper" / f"{name}.pt").is_file():
            raise SystemExit(f"缺少 {name}.pt")
    metadata = {key: value for key, value in metadata.items() if key.startswith("whisper/")}
    files = {}
    for path in sorted(root.rglob("*")):
        if path.is_file() and path != manifest_path and path.name != ".gitkeep":
            with path.open("rb") as file:
                files[path.relative_to(root).as_posix()] = hashlib.file_digest(file, "sha256").hexdigest()
    manifest_path.write_text(json.dumps({"sources": metadata, "files": files}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Assets ready: {len(files)} files; {manifest_path}")


if __name__ == "__main__":
    main()
