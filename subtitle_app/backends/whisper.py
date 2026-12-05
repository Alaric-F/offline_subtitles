"""Official OpenAI Whisper adapter using local PyTorch checkpoints."""
from __future__ import annotations

import faulthandler
import gc
import importlib
import os
from pathlib import Path
import wave

from . import CancelCallback, ProgressCallback
from ..core import Segment


def recognize(audio: Path, model_path: Path, language: str, requested_device: str,
              progress: ProgressCallback, check_cancel: CancelCallback) -> list[Segment]:
    if not model_path.is_absolute():
        raise ValueError("Whisper 模型路径必须是绝对路径。")
    if model_path.suffix.lower() != ".pt":
        raise ValueError("whisper 后端仅支持 .pt 模型文件。")
    if not model_path.is_file():
        raise FileNotFoundError(f"缺少 Whisper 模型：{model_path}。运行时不会自动下载。")
    progress("初始化 PyTorch 推理引擎", 0)
    faulthandler.dump_traceback_later(60, repeat=False)
    try:
        import torch
        progress("初始化 Whisper 语音组件", 0)
        import whisper
        import numpy as np
        torch.set_num_threads(max(1, min(4, os.cpu_count() or 1)))
        progress("检测计算设备", 0)
        device = "cuda" if requested_device == "auto" and torch.cuda.is_available() else requested_device
        if device == "auto":
            device = "cpu"
        if device == "cuda" and not torch.cuda.is_available():
            raise RuntimeError("CUDA 不可用。请检查 NVIDIA 驱动和 CUDA 版运行库，或选择 CPU。")
    finally:
        faulthandler.cancel_dump_traceback_later()
    check_cancel()
    progress(f"加载 Whisper {model_path.stem} · {device}", 1)
    try:
        model = whisper.load_model(str(model_path), device=device)
    except torch.cuda.OutOfMemoryError as exc:
        raise RuntimeError("加载模型时显存不足。请改用较小模型或 CPU。") from exc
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
                progress(f"语音转录 · {device}", 1 + min(99, int(self.n / self.total * 99)))
            return result

    module.tqdm.tqdm = Progress
    try:
        check_cancel()
        progress(f"准备音频 · {device}", 1)
        with wave.open(str(audio), "rb") as file:
            if (file.getnchannels(), file.getsampwidth(), file.getframerate()) != (1, 2, 16000):
                raise ValueError("识别音频必须是 16 kHz 单声道 PCM16 WAV。")
            samples = np.frombuffer(file.readframes(file.getnframes()), dtype="<i2").astype(np.float32) / 32768.0
        check_cancel()
        progress(f"语音转录 · {device}", 1)
        with torch.inference_mode():
            # Preserve the official decoder defaults, including its retry policy.
            result = model.transcribe(samples, language=language, task="transcribe",
                                      fp16=device == "cuda", verbose=False)
    except torch.cuda.OutOfMemoryError as exc:
        raise RuntimeError("显存不足。请改用较小模型或 CPU，并关闭占用显存的其他程序后重试。") from exc
    finally:
        module.tqdm.tqdm = original
        del model
        gc.collect()
        if device == "cuda":
            torch.cuda.empty_cache()
    check_cancel()
    return [Segment(float(segment["start"]), float(segment["end"]), segment["text"])
            for segment in result["segments"]]
