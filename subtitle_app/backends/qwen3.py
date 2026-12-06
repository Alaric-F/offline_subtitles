"""Offline Qwen3-ASR and the official Qwen3 forced aligner.

The two models are loaded sequentially. The original safetensors are read only;
the C++ host owns process lifetime and can terminate an unresponsive inference.
"""
from __future__ import annotations

import faulthandler
import gc
import json
import math
import os
from pathlib import Path
import sys
import time
import unicodedata
import wave

from . import CancelCallback, ProgressCallback, WarningCallback
from ..core import Segment
from .qwen_attention import configure_audio_attention

ALIGNER_DIRECTORY = "Qwen3-ForcedAligner-0.6B"
ASR_CHUNK_SECONDS = 30


class IncompleteRecognition(RuntimeError):
    """A generation must be retried, never treated as a full transcript."""


class AlignmentError(ValueError):
    """This interval has no trustworthy word timing; other intervals can proceed."""


def repeated_token_tail(tokens) -> bool:
    """Detect a sustained decoding loop; legitimate short repetitions survive.

    This only requests another recognition attempt. It never deletes words or
    accepts the prefix of a stopped generation as a transcript.
    """
    for width in range(1, 33):
        repeats = max(6, (96 + width - 1) // width)
        count = width * repeats
        if len(tokens) >= count:
            tail = tokens[-count:]
            if tail == tail[-width:] * repeats:
                return True
    return False


def audio_chunks(samples, split, target):
    """Use SDK boundaries with exact source views and no tiny padded tail."""
    boundaries = [round(offset * 16000) for _, offset in split(samples, 16000, target)]
    if (not boundaries or boundaries[0] != 0 or
            any(a >= b for a, b in zip(boundaries, boundaries[1:] + [len(samples)]))):
        raise RuntimeError("音频分段未覆盖完整输入，已停止任务。")
    if len(boundaries) > 1 and len(samples) - boundaries[-1] < 16000:
        boundaries.pop()
    return [(samples[start:end], start / 16000)
            for start, end in zip(boundaries, boundaries[1:] + [len(samples)])]


def transcribe_with_retry(chunks, transcribe, split, retry_notice):
    """Retry failed intervals without dropping samples or changing offsets."""
    pending = list(chunks)
    accepted = []
    while pending:
        audio, offset = pending.pop(0)
        try:
            text = transcribe(audio, offset)
        except IncompleteRecognition as error:
            duration = len(audio) / 16000
            if duration <= 20:
                raise RuntimeError(
                    f"音频 {offset:.2f}–{offset + duration:.2f} 秒仍无法完成识别：{error}。"
                    "已停止任务，未覆盖已有字幕。详情见任务日志。"
                ) from error
            target = min(45, max(10, duration / 4))
            children = [(part, offset + relative) for part, relative in audio_chunks(audio, split, target)]
            if any(len(part) >= len(audio) for part, _ in children):
                raise RuntimeError("识别重试无法缩短音频区间，已停止任务。") from error
            retry_notice(offset, duration, str(error))
            pending[0:0] = children
        else:
            accepted.append((audio, offset, text))
    return accepted


def validate_model(directory: Path, *, aligner: bool = False) -> Path:
    label = "Qwen3 时间戳对齐器" if aligner else "Qwen3-ASR"
    if not directory.is_absolute():
        raise ValueError(f"{label} 模型目录必须是绝对路径。")
    for name in ("config.json", "preprocessor_config.json", "tokenizer_config.json",
                 "vocab.json", "merges.txt", "chat_template.json"):
        if not (directory / name).is_file():
            raise FileNotFoundError(f"缺少离线 {label} 文件：{directory / name}。请下载完整官方模型目录，运行时不会下载。")
    config = json.loads((directory / "config.json").read_text(encoding="utf-8"))
    if config.get("model_type") != "qwen3_asr" or ("timestamp_token_id" in config) != aligner:
        raise ValueError(f"所选目录不是兼容的官方 {label} 模型：{directory}")
    index = directory / "model.safetensors.index.json"
    if index.is_file():
        weights = set(json.loads(index.read_text(encoding="utf-8"))["weight_map"].values())
    else:
        weights = {"model.safetensors"}
    if not weights:
        raise ValueError(f"{label} 权重索引为空。")
    for name in weights:
        path = directory / name
        if Path(name).name != name or not name.endswith(".safetensors"):
            raise ValueError(f"{label} 权重索引包含无效文件名。")
        if not path.is_file() or path.stat().st_size == 0:
            raise FileNotFoundError(f"缺少 {label} 权重：{path}")
    return directory.resolve()


def _kept(char: str) -> bool:
    return char == "'" or unicodedata.category(char)[0] in "LN"


def aligned_subtitles(text: str, items, offset: float, duration: float) -> list[Segment]:
    """Group aligned words while preserving the ASR text, punctuation and offsets.

    Do not invent timing from text length or discard repeated words. Reject a
    mismatching alignment rather than quietly publishing misplaced subtitles.
    """
    if not text.strip():
        return []
    positions = [i for i, char in enumerate(text) if _kept(char)]
    compact = "".join(text[i] for i in positions)
    units = list(items)
    words = ["".join(char for char in item.text if _kept(char)) for item in units]
    if not units or any(not word for word in words) or "".join(words) != compact:
        raise AlignmentError("时间戳对齐结果与识别文字不一致")
    pieces: list[Segment] = []
    cursor = left = 0
    previous = 0.0
    for item, word in zip(units, words):
        start, end = float(item.start_time), float(item.end_time)
        if not all(math.isfinite(value) for value in (start, end)) or start < 0 or end < start:
            raise AlignmentError("对齐器返回无效时间戳")
        # The official aligner's time grid is 80 ms. Permit only one grid cell
        # at the audio endpoint, never a multi-second overrun or reordered word.
        if start < previous - 0.001 or end > duration + 0.081:
            raise AlignmentError("对齐器返回乱序或超出音频范围的时间戳")
        previous = end
        cursor += len(word)
        right = positions[cursor] if cursor < len(positions) else len(text)
        pieces.append(Segment(offset + min(start, duration), offset + min(end, duration), text[left:right]))
        left = right
    groups: list[list[Segment]] = []
    group: list[Segment] = []

    def flush() -> None:
        if group:
            groups.append(list(group))
            group.clear()

    for piece in pieces:
        if group and group[-1].end > group[0].start:
            sentence = group[-1].text.rstrip().rstrip('"\'”’）)').endswith((".", "!", "?", "。", "！", "？"))
            if (sentence or piece.start - group[-1].end >= .8 or
                    piece.end - group[0].start > 6 or
                    len("".join(s.text for s in group)) + len(piece.text) > 84):
                flush()
        group.append(piece)
    if group and group[-1].end <= group[0].start and groups:
        group[:] = groups.pop() + group
    flush()
    result = [Segment(g[0].start, g[-1].end, "".join(s.text for s in g).strip()) for g in groups]
    if any(s.end <= s.start for s in result):
        raise AlignmentError("对齐器没有给出可用的发音时长")
    return result


def recoverable_alignment(text: str, items, offset: float, duration: float,
                          on_warning: WarningCallback) -> list[Segment]:
    """Keep usable intervals, and explicitly report text with no valid timing."""
    try:
        return aligned_subtitles(text, items, offset, duration)
    except AlignmentError as error:
        on_warning(f"音频 {offset:.2f}–{offset + duration:.2f} 秒无法定位字幕：{error}。"
                   f"已跳过该区间的字幕，继续处理其余内容。识别原文：{text}")
        return []


def recognize(audio: Path, model_path: Path, language: str, requested_device: str,
              progress: ProgressCallback, check_cancel: CancelCallback, *,
              aligner_path: Path | None = None,
              on_warning: WarningCallback | None = None) -> list[Segment]:
    model_path = validate_model(model_path)
    aligner_path = validate_model(aligner_path or model_path.parent / ALIGNER_DIRECTORY, aligner=True)
    language_name = {"en": "English", "zh": "Chinese"}[language]
    # Set before importing HF; local_files_only also guards model loading. The
    # SDK's processor loader has no kwargs passthrough, so offline env is needed.
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    os.environ["TOKENIZERS_PARALLELISM"] = "false"
    progress("初始化 Qwen3 推理引擎", 0)
    faulthandler.dump_traceback_later(60, repeat=True)
    try:
        import numpy as np
        import torch
        from transformers import StoppingCriteria, StoppingCriteriaList
        from qwen_asr import Qwen3ASRModel, Qwen3ForcedAligner
        from qwen_asr.inference.utils import split_audio_into_chunks
    finally:
        faulthandler.cancel_dump_traceback_later()
    torch.set_num_threads(max(1, min(4, os.cpu_count() or 1)))
    device = "cuda" if requested_device == "auto" and torch.cuda.is_available() else requested_device
    if device == "auto":
        device = "cpu"
    if device == "cuda" and not torch.cuda.is_available():
        raise RuntimeError("CUDA 不可用。请检查 NVIDIA 驱动和 CUDA 版运行库，或选择 CPU。")
    if device not in {"cpu", "cuda"}:
        raise ValueError("不支持的计算设备。")
    with wave.open(str(audio), "rb") as file:
        if (file.getnchannels(), file.getsampwidth(), file.getframerate()) != (1, 2, 16000):
            raise ValueError("识别音频必须是 16 kHz 单声道 PCM16 WAV。")
        samples = np.frombuffer(file.readframes(file.getnframes()), dtype="<i2").astype(np.float32) / 32768.0
    if not len(samples):
        raise ValueError("音频为空。")
    # The real soundtrack loops on a three-minute input but completes with the
    # SDK's shorter, low-energy boundaries. Every source sample is retained.
    chunks = audio_chunks(samples, split_audio_into_chunks, ASR_CHUNK_SECONDS)
    total = len(samples) / 16000
    dtype = (torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16) if device == "cuda" else torch.float32
    kwargs = dict(device_map=device, dtype=dtype,
                  attn_implementation="sdpa", local_files_only=True)
    model = None

    def release() -> None:
        nonlocal model
        model = None
        gc.collect()
        if device == "cuda":
            torch.cuda.empty_cache()

    class Cancellation(StoppingCriteria):
        last_report = time.monotonic()
        stage = "Qwen3 识别"
        percent = 2
        prompt_tokens = 0
        started = 0.0
        loop_detected = False
        decoded = ""

        def __call__(self, input_ids, scores, **kw):
            check_cancel()
            now = time.monotonic()
            generated = input_ids.shape[1] - self.prompt_tokens
            if generated >= 96 and generated % 4 == 0:
                start = max(self.prompt_tokens, input_ids.shape[1] - 192)
                self.loop_detected = repeated_token_tail(input_ids[0, start:].tolist())
                if self.loop_detected:
                    return True
            if now - self.last_report >= 10:
                # A real decoding step has completed. Keep the current audio
                # percentage; do not turn token counts into a fake countdown.
                progress(self.stage, self.percent)
                print(f"Qwen3 decode: tokens={input_ids.shape[1] - self.prompt_tokens}, "
                      f"seconds={now - self.started:.1f}", file=sys.stderr, flush=True)
                self.last_report = now
            return False

    try:
        check_cancel()
        progress(f"加载 Qwen3-ASR · {device}", 1)
        faulthandler.dump_traceback_later(120, repeat=True)
        model = Qwen3ASRModel.from_pretrained(str(model_path), max_inference_batch_size=1,
                                             max_new_tokens=4096, **kwargs)
        configure_audio_attention(model.model)
        faulthandler.cancel_dump_traceback_later()
        original_generate = model.model.generate
        cancellation = Cancellation()

        def generate(*args, **kw):
            cancellation.prompt_tokens = kw["input_ids"].shape[1]
            cancellation.started = time.monotonic()
            cancellation.loop_detected = False
            kw["stopping_criteria"] = StoppingCriteriaList([cancellation])
            result = original_generate(*args, **kw)
            check_cancel()
            if cancellation.loop_detected:
                raise IncompleteRecognition("模型持续重复输出")
            # Official Qwen3 generate uses these two EOS IDs. A limit-exhausted
            # transcription must not be passed off as a complete subtitle file.
            if any(int(row[-1]) not in (151645, 151643) for row in result.sequences):
                raise IncompleteRecognition("识别达到输出长度上限")
            # The selected language makes the official model emit plain text.
            # Preserve that text before the SDK silently collapses repetitions.
            cancellation.decoded = model.processor.batch_decode(
                result.sequences[:, cancellation.prompt_tokens:], skip_special_tokens=True,
                clean_up_tokenization_spaces=False)[0].strip()
            return result

        model.model.generate = generate
        def transcribe(chunk, offset):
            check_cancel()
            cancellation.stage = f"Qwen3 识别 · {offset:.0f}/{total:.0f} 秒 · {device}"
            cancellation.percent = 2 + int(offset / total * 68)
            cancellation.last_report = time.monotonic()
            progress(cancellation.stage, cancellation.percent)
            with torch.inference_mode():
                model.transcribe(audio=(chunk, 16000), language=language_name)
            return cancellation.decoded

        def retry_notice(offset, duration, reason):
            check_cancel()
            stage = f"Qwen3 识别 · 重试 {offset:.1f}–{offset + duration:.1f} 秒"
            progress(stage, cancellation.percent)
            print(f"{stage}：{reason}；保留全部音频，以更短区间重试。", file=sys.stderr, flush=True)

        transcripts = transcribe_with_retry(chunks, transcribe, split_audio_into_chunks, retry_notice)
        # Remove the bound method reference as well as the SDK wrapper before
        # loading the aligner, otherwise Python keeps the ASR weights resident.
        model.model.generate = original_generate
        del original_generate, generate
        release()
        check_cancel()
        progress(f"加载 Qwen3 时间戳对齐器 · {device}", 70)
        faulthandler.dump_traceback_later(120, repeat=True)
        model = Qwen3ForcedAligner.from_pretrained(str(aligner_path), **kwargs)
        configure_audio_attention(model.model)
        faulthandler.cancel_dump_traceback_later()
        segments = []
        unaligned = 0

        def warn(message):
            nonlocal unaligned
            unaligned += 1
            print(message, file=sys.stderr, flush=True)
            if on_warning is not None:
                on_warning(message)

        for index, (chunk, offset, text) in enumerate(transcripts):
            check_cancel()
            progress(f"逐词对齐 · {index + 1}/{len(transcripts)} · {device}", 71 + int(offset / total * 28))
            if text.strip():
                with torch.inference_mode():
                    alignment = model.align(audio=(chunk, 16000), text=text, language=language_name)[0]
                duration = min(len(chunk) / 16000, total - offset)
                segments.extend(recoverable_alignment(text, alignment.items, offset, duration, warn))
        check_cancel()
        progress(f"识别和时间对齐完成（{unaligned} 段未能定位，详见日志）" if unaligned else "识别和时间对齐完成", 100)
        return segments
    except torch.cuda.OutOfMemoryError as exc:
        raise RuntimeError("Qwen3 显存不足，请选择 CPU，或关闭其他占用显存的软件后重试。") from exc
    finally:
        faulthandler.cancel_dump_traceback_later()
        release()
