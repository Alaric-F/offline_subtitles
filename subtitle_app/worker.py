from __future__ import annotations

import faulthandler
import gc
import hashlib
import importlib
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import traceback
import wave

from .core import (Segment, asset_root, clean_text, executable, extract_command,
                   parse_probe, read_json, render_srt, subprocess_flags, write_srt)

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


def extract(video: Path, track: int, wav: Path, duration: float | None, log_dir: Path) -> None:
    global CHILD
    with (log_dir / "ffmpeg.log").open("w", encoding="utf-8") as error_log:
        with CHILD_LOCK:
            check_cancel()
            CHILD = subprocess.Popen(extract_command(executable("ffmpeg"), video, track, wav),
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
                raise RuntimeError(f"FFmpeg 提取失败（{code}），详情见 ffmpeg.log")
        finally:
            if process.poll() is None:
                process.kill()
            process.wait()
            process.stdout.close()
            with CHILD_LOCK:
                CHILD = None


def recognize(wav: Path, model_name: str, language: str, requested_device: str) -> list[Segment]:
    emit("progress", stage="初始化 PyTorch 推理引擎", percent=14)
    # Capture a Python stack if native DLL loading or device discovery stalls.
    # This records diagnostics without terminating a slow initialization.
    faulthandler.dump_traceback_later(60, repeat=False)
    try:
        import torch
        emit("progress", stage="初始化 Whisper 语音组件", percent=14)
        import whisper
        import numpy as np
        torch.set_num_threads(max(1, min(4, os.cpu_count() or 1)))
        emit("progress", stage="检测计算设备", percent=14)
        device = "cuda" if requested_device == "auto" and torch.cuda.is_available() else requested_device
        if device == "auto":
            device = "cpu"
        if device == "cuda" and not torch.cuda.is_available():
            raise RuntimeError("CUDA 不可用。请检查 NVIDIA 驱动和 CUDA 版运行库，或选择 CPU。")
    finally:
        faulthandler.cancel_dump_traceback_later()
    model_path = asset_root() / "models" / "whisper" / f"{model_name}.pt"
    if not model_path.is_file():
        raise FileNotFoundError(f"缺少 Whisper 模型：{model_path}。运行时不会自动下载。")
    emit("progress", stage=f"加载 Whisper {model_name} · {device}", percent=15)
    try:
        model = whisper.load_model(str(model_path), device=device)
    except torch.cuda.OutOfMemoryError as exc:
        raise RuntimeError("加载模型时显存不足。请改用 base 或 CPU。") from exc
    check_cancel()
    # Official Whisper uses tqdm for its audio-frame progress. Hook its module only
    # inside this disposable worker, retaining Whisper's long-audio scheduling.
    module = importlib.import_module("whisper.transcribe")
    original = module.tqdm.tqdm

    class Progress(original):
        def __init__(self, *args, **kwargs):
            kwargs["disable"] = False
            super().__init__(*args, **kwargs)
        def display(self, *args, **kwargs):
            return None
        def update(self, n=1):
            check_cancel()
            result = super().update(n)
            if self.total:
                emit("progress", stage=f"语音转录 · {device}", percent=15 + min(80, int(self.n / self.total * 80)))
            return result

    module.tqdm.tqdm = Progress
    try:
        emit("progress", stage=f"准备音频 · {device}", percent=15)
        # Extraction already produced PCM16/16 kHz/mono. Pass samples directly
        # so official Whisper need not spawn a second ffmpeg console on Windows.
        with wave.open(str(wav), "rb") as file:
            if (file.getnchannels(), file.getsampwidth(), file.getframerate()) != (1, 2, 16000):
                raise ValueError("提取的 WAV 格式不正确")
            audio = np.frombuffer(file.readframes(file.getnframes()), dtype="<i2").astype(np.float32) / 32768.0
        emit("progress", stage=f"语音转录 · {device}", percent=15)
        with torch.inference_mode():
            # Avoid feeding a mistaken phrase back into every later audio window.
            result = model.transcribe(audio, language=language, task="transcribe",
                                      fp16=device == "cuda", verbose=False, temperature=0,
                                      condition_on_previous_text=False)
    except torch.cuda.OutOfMemoryError as exc:
        raise RuntimeError("显存不足。4 GB 显卡请改用 base，或选择 CPU；关闭其他占用显存的程序后重试。") from exc
    finally:
        module.tqdm.tqdm = original
        del model
        gc.collect()
        if device == "cuda":
            torch.cuda.empty_cache()
    check_cancel()
    return [Segment(float(s["start"]), float(s["end"]), s["text"]) for s in result["segments"]]


def run_job(config: dict) -> None:
    video = Path(config["video"]).resolve(strict=True)
    out = Path(config["output_dir"]).resolve(strict=True)
    language = config["language"]
    if language not in {"en", "zh"}:
        raise ValueError("不支持的语言或任务")
    if config["model"] not in {"tiny", "base", "small", "medium", "large-v3"}:
        raise ValueError("不支持的 Whisper 模型")
    if config["device"] not in {"auto", "cuda", "cpu"}:
        raise ValueError("不支持的设备")
    executable("ffmpeg")
    model_path = asset_root() / "models" / "whisper" / f'{config["model"]}.pt'
    if not model_path.is_file():
        raise FileNotFoundError(f"缺少离线 Whisper 模型：{model_path}")
    emit("progress", stage="检查音轨", percent=0)
    tracks, duration = parse_probe(probe(video))
    track = int(config["track"])
    if track not in {t.index for t in tracks}:
        raise ValueError("所选音轨已不存在，请重新读取视频")
    wav = out / "audio.wav"
    extract(video, track, wav, duration, out)
    emit("progress", stage="音轨提取完成", percent=14)
    segments = recognize(wav, config["model"], language, config["device"])
    cleaned = [Segment(s.start, s.end, clean_text(s.text, config["markers"])) for s in segments]
    cleaned = [s for s in cleaned if s.text and s.end > s.start]
    if not cleaned:
        raise RuntimeError("未识别到可用语音（或内容全部被清理）。没有生成空字幕。")
    check_cancel()
    emit("progress", stage="整理并保存字幕", percent=98)
    output = out / f"subtitles.{language}.srt"
    pending = out / "subtitles.pending"
    write_srt(pending, render_srt(cleaned))
    check_cancel()
    if output.exists():
        raise FileExistsError(output)
    pending.rename(output)
    warnings = []
    if not config["keep_wav"]:
        try:
            wav.unlink()
        except OSError as exc:
            warnings.append(f"字幕已生成，但 WAV 清理失败：{exc}")
    emit("done", output=str(output), segments=len(cleaned), warnings=warnings)


def self_check(deep: bool = False) -> None:
    import torch
    import whisper
    from PySide6 import QtCore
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
    if not list((root / "models" / "whisper").glob("*.pt")):
        raise FileNotFoundError("没有 Whisper 模型")
    report = {"python": sys.version, "torch": torch.__version__, "cuda_available": torch.cuda.is_available(),
              "cuda_runtime": torch.version.cuda, "whisper": whisper.__version__,
              "qt": QtCore.qVersion(), "assets": str(root), "hashes_verified": deep,
              "gpu": torch.cuda.get_device_name(0) if torch.cuda.is_available() else None}
    emit("self_check", **report)


def cli(args: list[str]) -> int:
    # The separate console worker has pipe streams when started by QProcess.
    for stream in (sys.stdout, sys.stderr):
        if stream and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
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
            import numpy as np
            import torch
            import whisper
            torch.set_num_threads(max(1, min(4, os.cpu_count() or 1)))
            paths = sorted((asset_root() / "models" / "whisper").glob("*.pt"), key=lambda p: p.stat().st_size)
            model = whisper.load_model(str(paths[0]), device="cpu")
            # Real inference validates packaged assets/imports, not recognition quality.
            model.transcribe(np.zeros(16000, dtype=np.float32), language="en", fp16=False)
            del model
            emit("model_check", model=paths[0].name, whisper_inference_completed=True)
        else:
            run_job(read_json(Path(args[1])))
        return 0
    except Cancelled:
        emit("cancelled")
        return 2
    except Exception as exc:
        traceback.print_exc(file=sys.stderr)
        emit("error", message=str(exc))
        return 1
