from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import traceback
import wave

from .backends import Recognizer, get_recognizer
from .core import (DEFAULT_MARKERS, Segment, asset_root, clean_text, executable, extract_command,
                   numbered_path, parse_probe, publish_new_file, read_json, render_srt,
                   subprocess_flags, timeline_origin, validate_output_name, write_srt)

CANCELLED = threading.Event()
CHILD_LOCK = threading.Lock()
CHILD: subprocess.Popen | None = None


class Cancelled(Exception):
    pass


def emit(kind: str, **values) -> None:
    print(json.dumps({"type": kind, **values}, ensure_ascii=False), flush=True)


def check_cancel() -> None:
    if CANCELLED.is_set():
        raise Cancelled("任务已取消")


def _cancel_input_lines():
    if sys.platform != "win32":
        yield from sys.stdin
        return
    import ctypes
    from ctypes import wintypes
    import msvcrt

    try:
        descriptor = sys.stdin.fileno()
        handle = wintypes.HANDLE(msvcrt.get_osfhandle(descriptor))
    except (OSError, ValueError):
        yield from sys.stdin
        return

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    get_file_type = kernel32.GetFileType
    get_file_type.argtypes = [wintypes.HANDLE]
    get_file_type.restype = wintypes.DWORD
    if get_file_type(handle) != 3:  # FILE_TYPE_PIPE
        yield from sys.stdin
        return

    peek = kernel32.PeekNamedPipe
    peek.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
                     wintypes.LPDWORD, wintypes.LPDWORD, wintypes.LPDWORD]
    peek.restype = wintypes.BOOL
    # A blocking CRT read can prevent NumPy's DLL initialization on Windows.
    # Binary mode also prevents a trailing CR from causing a blocking lookahead.
    msvcrt.setmode(descriptor, os.O_BINARY)
    pending = b""
    while not CANCELLED.is_set():
        available = wintypes.DWORD()
        if not peek(handle, None, 0, None, ctypes.byref(available), None):
            error = ctypes.get_last_error()
            if error not in (109, 232, 233):  # Broken, closing, or disconnected pipe.
                raise ctypes.WinError(error)
            if pending:
                yield pending.decode("utf-8", errors="replace")
            return
        if not available.value:
            CANCELLED.wait(0.05)
            continue
        chunk = os.read(descriptor, min(available.value, 4096))
        if not chunk:
            if pending:
                yield pending.decode("utf-8", errors="replace")
            return
        pending += chunk
        while b"\n" in pending:
            line, pending = pending.split(b"\n", 1)
            yield line.decode("utf-8", errors="replace")


def watch_cancel() -> None:
    if sys.stdin is None:
        return
    for line in _cancel_input_lines():
        if line.strip() == "cancel":
            CANCELLED.set()
            with CHILD_LOCK:
                if CHILD is not None and CHILD.poll() is None:
                    CHILD.kill()
            return


def probe(video: Path) -> dict:
    result = subprocess.run([str(executable("ffprobe")), "-v", "error", "-show_streams", "-show_format",
                             "-of", "json", str(video)], capture_output=True, text=True,
                            encoding="utf-8", errors="replace", timeout=60, **subprocess_flags())
    if result.returncode:
        raise RuntimeError(f"FFprobe 读取失败：{result.stderr[-4000:]}")
    return json.loads(result.stdout)


def extract(video: Path, track: int, wav: Path, duration: float | None, log_dir: Path,
            timeline_start: float = 0.0) -> None:
    global CHILD
    number = 1
    while True:
        log_path = numbered_path(log_dir / "ffmpeg.log", number)
        try:
            error_log = log_path.open("x", encoding="utf-8")
            break
        except FileExistsError:
            number += 1
    with error_log:
        with CHILD_LOCK:
            check_cancel()
            CHILD = subprocess.Popen(extract_command(executable("ffmpeg"), video, track, wav, timeline_start),
                                     stdout=subprocess.PIPE, stderr=error_log, text=True,
                                     encoding="utf-8", **subprocess_flags())
            process = CHILD
        try:
            for line in process.stdout:
                check_cancel()
                key, _, value = line.strip().partition("=")
                if key == "out_time_us" and duration:
                    try:
                        emit("progress", stage="提取音轨", percent=min(14, int(int(value) / 1e6 / duration * 14)))
                    except ValueError:
                        pass
            code = process.wait()
            check_cancel()
            if code:
                raise RuntimeError(f"FFmpeg 提取失败（{code}），详情见 {log_path}")
        finally:
            if process.poll() is None:
                process.kill()
            process.wait()
            process.stdout.close()
            with CHILD_LOCK:
                CHILD = None


def resolve_model_path(config: dict) -> Path:
    if config.get("recognizer") == "qwen3":
        from .backends.qwen3 import validate_model
        if not config.get("model_path"):
            raise ValueError("请选择已下载的官方 Qwen3-ASR 模型目录。")
        return validate_model(Path(config["model_path"]))
    if config.get("model_path") is not None:
        model_path = Path(config["model_path"])
        if not model_path.is_absolute():
            raise ValueError("model_path 必须是 .pt 模型文件的绝对路径。")
    else:
        model_name = config.get("model", "base")
        if model_name not in {"tiny", "base", "small", "medium", "large-v3"}:
            raise ValueError("不支持的 Whisper 模型名称，请使用 model_path 指定本地 .pt 文件。")
        model_path = asset_root() / "models" / "whisper" / f"{model_name}.pt"
    if model_path.suffix.lower() != ".pt":
        raise ValueError("whisper 后端仅支持 .pt 模型文件。")
    if not model_path.is_file():
        raise FileNotFoundError(f"缺少离线 Whisper 模型：{model_path}")
    return model_path.resolve()


def recognize(wav: Path, model_name: str | Path, language: str, requested_device: str,
              backend: Recognizer | None = None) -> list[Segment]:
    model_path = model_name if isinstance(model_name, Path) else resolve_model_path({"model": model_name})
    recognizer = backend or get_recognizer("whisper")

    def progress(stage: str, percent: int) -> None:
        emit("progress", stage=stage, percent=14 + round(percent * .81))

    return recognizer(wav, model_path, language, requested_device, progress, check_cancel)


def output_snapshot(path: Path) -> tuple | None:
    try:
        before = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(before.st_mode):
        raise ValueError(f"字幕输出目标必须是普通文件，不能是目录或链接：{path}")
    with path.open("rb") as handle:
        digest = hashlib.file_digest(handle, "sha256").hexdigest()
    after = path.lstat()
    identity = lambda value: (value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns)
    if identity(before) != identity(after):
        raise FileExistsError(f"字幕输出目标正在被修改，请重试：{path}")
    return (*identity(after), digest)


def retain_wav(wav: Path, output: Path, staging: Path) -> Path:
    desired = output.with_suffix(".wav")
    if wav == desired:
        return wav
    pending = staging / "audio.wav"
    shutil.copyfile(wav, pending)
    number = 1
    while True:
        check_cancel()
        candidate = numbered_path(desired, number)
        try:
            publish_new_file(pending, candidate)
            return candidate
        except FileExistsError:
            number += 1


def run_job(config: dict) -> None:
    video = Path(config["video"]).resolve(strict=True)
    out = Path(config.get("output_dir", video.parent)).resolve(strict=True)
    work = Path(config.get("work_dir", out)).resolve(strict=True)
    logs = Path(config.get("log_dir", out)).resolve(strict=True)
    for directory in (out, work, logs):
        if not directory.is_dir():
            raise NotADirectoryError(f"输出、工作和日志路径必须是目录：{directory}")
    output = out / validate_output_name(config.get("output_name", video.stem + ".srt"))
    overwrite = config.get("overwrite", False)
    if not isinstance(overwrite, bool):
        raise ValueError("overwrite 必须是布尔值。")
    if output.exists() and output.samefile(video):
        raise ValueError("字幕输出不能替换原始输入文件。")
    if not overwrite and (output.exists() or output.is_symlink()):
        raise FileExistsError(f"字幕已存在，请确认覆盖或更改文件名：{output}")
    original_output = output_snapshot(output)
    if "overwrite_expected_sha256" in config:
        # Native UI captures this before the confirmation dialog. Preserve that
        # authorization across a delayed launch/UAC prompt instead of adopting
        # whichever contents happen to exist when this worker finally starts.
        expected = config["overwrite_expected_sha256"]
        if not overwrite:
            if expected is not None:
                raise ValueError("未确认覆盖时 overwrite_expected_sha256 必须为 null。")
        elif (not isinstance(expected, str) or len(expected) != 64
              or any(c not in "0123456789abcdefABCDEF" for c in expected)):
            raise ValueError("overwrite_expected_sha256 必须是确认覆盖时记录的 SHA-256。")
        elif original_output is None or original_output[-1] != expected.lower():
            raise FileExistsError(f"确认覆盖后的字幕已删除或内容发生变化，请重新确认：{output}")
    language = config["language"]
    if language not in {"en", "zh"}:
        raise ValueError("不支持的语言或任务")
    backend_options = {"aligner_path": Path(config["aligner_path"])} if config.get("aligner_path") else {}
    backend = get_recognizer(config.get("recognizer", "whisper"), **backend_options)
    model_path = resolve_model_path(config)
    if config.get("recognizer") == "qwen3":
        from .backends.qwen3 import ALIGNER_DIRECTORY, validate_model
        validate_model(backend_options.get("aligner_path", model_path.parent / ALIGNER_DIRECTORY), aligner=True)
    if config["device"] not in {"auto", "cuda", "cpu"}:
        raise ValueError("不支持的设备")
    executable("ffmpeg")
    emit("progress", stage="检查音轨", percent=0)
    media_info = probe(video)
    tracks, duration = parse_probe(media_info)
    track = int(config["track"])
    if track not in {t.index for t in tracks}:
        raise ValueError("所选音轨已不存在，请重新读取视频")
    number = 1
    wav = work / "audio.wav"
    while wav.exists() or wav.is_symlink():
        number += 1
        wav = numbered_path(work / "audio.wav", number)
    extract(video, track, wav, duration, logs, timeline_origin(media_info))
    emit("progress", stage="音轨提取完成", percent=14)
    segments = recognize(wav, model_path, language, config["device"], backend)
    markers = config.get("markers", DEFAULT_MARKERS)
    cleaned = [Segment(s.start, s.end, clean_text(s.text, markers)) for s in segments]
    cleaned = [s for s in cleaned if s.text and s.end > s.start]
    if not cleaned:
        raise RuntimeError("未识别到可用语音（或内容全部被清理）。没有生成空字幕。")
    check_cancel()
    emit("progress", stage="整理并保存字幕", percent=98)
    kept_wav = None
    with tempfile.TemporaryDirectory(prefix=".subtitle-", dir=out) as temporary:
        staging = Path(temporary)
        pending = staging / "subtitle.srt"
        write_srt(pending, render_srt(cleaned))
        check_cancel()
        if config.get("keep_wav", False):
            kept_wav = retain_wav(wav, output, staging)
        check_cancel()
        if output_snapshot(output) != original_output:
            raise FileExistsError(f"字幕输出目标在任务期间发生变化，未覆盖：{output}")
        check_cancel()
        if overwrite and original_output is not None:
            # This is atomic publication, not a filesystem compare-and-swap:
            # a concurrent writer in the final check/replace gap is not locked.
            os.replace(pending, output)
        else:
            publish_new_file(pending, output)
    warnings = []
    if wav != kept_wav:
        try:
            wav.unlink()
        except OSError as exc:
            warnings.append(f"字幕已生成，但 WAV 清理失败：{exc}")
    emit("done", output=str(output), kept_wav=str(kept_wav) if kept_wav else None,
         segments=len(cleaned), warnings=warnings)


def self_check(deep: bool = False) -> None:
    import torch
    import whisper
    root = asset_root()
    for name in ("ffmpeg", "ffprobe"):
        result = subprocess.run([str(executable(name)), "-version"], capture_output=True, timeout=20, **subprocess_flags())
        if result.returncode:
            raise RuntimeError(f"{name} 无法启动")
    manifest_path = root / "manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError("缺少资产校验清单，请先运行 prepare_assets.py")
    manifest = read_json(manifest_path)
    for relative, expected in manifest["files"].items():
        file = (root / relative).resolve()
        if not file.is_relative_to(root.resolve()):
            raise ValueError("资产清单包含越界路径")
        if not file.is_file():
            raise FileNotFoundError(file)
        if deep:
            with file.open("rb") as handle:
                actual = hashlib.file_digest(handle, "sha256").hexdigest()
            if actual != expected:
                raise RuntimeError(f"资产校验失败：{relative}")
    report = {"python": sys.version, "torch": torch.__version__, "cuda_available": torch.cuda.is_available(),
              "cuda_runtime": torch.version.cuda, "whisper": whisper.__version__,
              "assets": str(root), "hashes_verified": deep,
              "models": sorted(path.name for path in (root / "models" / "whisper").glob("*.pt")),
              "gpu": torch.cuda.get_device_name(0) if torch.cuda.is_available() else None}
    emit("self_check", **report)


def cli(args: list[str], *, default_recognizer: str = "whisper") -> int:
    # The separate console worker has pipe streams when started by QProcess.
    for stream in (sys.stdout, sys.stderr):
        if stream and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    if args and args[0] == "--capabilities":
        emit("capabilities", protocol_version=1, recognizers=[default_recognizer],
             model_formats=["qwen3-directory"] if default_recognizer == "qwen3" else ["pt"],
             supports_model_path=True, supports_output_options=True, supports_overwrite_confirmation=True,
             device_requests=["auto", "cpu", "cuda"])
        return 0
    if sys.platform != "win32":
        try:
            os.setsid()
        except OSError:
            pass
    threading.Thread(target=watch_cancel, daemon=True).start()
    try:
        if args[0] == "--probe":
            emit("probe", data=probe(Path(args[1]).resolve(strict=True)))
        elif args[0] == "--self-check":
            self_check("--deep" in args)
        elif args[0] == "--model-check":
            parser = argparse.ArgumentParser(prog="--model-check")
            parser.add_argument("--model-path", type=Path)
            model_args = parser.parse_args(args[1:])
            if model_args.model_path is not None:
                model_path = resolve_model_path({"model_path": model_args.model_path})
            else:
                paths = sorted((asset_root() / "models" / "whisper").glob("*.pt"), key=lambda path: path.stat().st_size)
                if not paths:
                    raise FileNotFoundError("没有 Whisper 模型，请用 --model-path 指定本地 .pt 文件。")
                model_path = paths[0]
            with tempfile.TemporaryDirectory(prefix="whisper-model-check-") as directory:
                audio = Path(directory) / "silence.wav"
                with wave.open(str(audio), "wb") as file:
                    file.setnchannels(1)
                    file.setsampwidth(2)
                    file.setframerate(16000)
                    file.writeframes(bytes(32000))
                recognize(audio, model_path, "en", "cpu")
            emit("model_check", model=model_path.name, whisper_inference_completed=True)
        else:
            config = read_json(Path(args[1]))
            config.setdefault("recognizer", default_recognizer)
            if config["recognizer"] != default_recognizer:
                raise ValueError("语音组件与所选识别后端不一致，请选择匹配的组件。")
            run_job(config)
        return 0
    except Cancelled:
        emit("cancelled")
        return 2
    except Exception as exc:
        traceback.print_exc(file=sys.stderr)
        emit("error", message=str(exc))
        return 1
