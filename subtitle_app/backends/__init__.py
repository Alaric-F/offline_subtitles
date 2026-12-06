"""Recognition contracts and explicitly supported local backends."""
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Protocol

from ..core import Segment


ProgressCallback = Callable[[str, int], None]
CancelCallback = Callable[[], None]
WarningCallback = Callable[[str], None]


class Recognizer(Protocol):
    """Read mono PCM16 WAV at 16 kHz and report recognition progress from 0 to 100."""

    def __call__(self, audio: Path, model_path: Path, language: str, requested_device: str,
                 progress: ProgressCallback, check_cancel: CancelCallback) -> list[Segment]: ...


class Translator(Protocol):
    """Optional future text translation contract."""

    def __call__(self, segments: Sequence[Segment], source_language: str, target_language: str,
                 model_path: Path, requested_device: str, progress: ProgressCallback,
                 check_cancel: CancelCallback) -> list[Segment]: ...


def get_recognizer(name: str, *, aligner_path: Path | None = None,
                   on_warning: WarningCallback | None = None) -> Recognizer:
    if name == "qwen3":
        from functools import partial
        from .qwen3 import recognize
        return partial(recognize, aligner_path=aligner_path, on_warning=on_warning)
    raise ValueError(f"不支持的识别后端：{name}。可用后端：qwen3。")
