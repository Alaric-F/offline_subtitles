"""Pure subtitle operations; no GUI, model or network dependencies."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import json
import math
import os
import re
import subprocess
import sys

DEFAULT_MARKERS = (">>", "[LAUGH]", "[LAUGHTER]", "[MUSIC]", "[APPLAUSE]")


@dataclass(frozen=True)
class Segment:
    start: float
    end: float
    text: str


@dataclass(frozen=True)
class AudioTrack:
    index: int
    codec: str
    channels: int
    language: str
    title: str

    @property
    def label(self) -> str:
        return f"#{self.index} · {self.language or '语言未标注'} · {self.codec} · {self.channels} 声道 · {self.title}"


def asset_root() -> Path:
    override = os.environ.get("SUBTITLE_APP_ASSETS")
    if override:
        root = Path(override).expanduser()
        if not root.is_absolute():
            raise ValueError("SUBTITLE_APP_ASSETS 必须是 assets 目录的绝对路径")
        return root
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "assets"
    return Path(__file__).resolve().parent.parent / "assets"


def executable(name: str, root: Path | None = None) -> Path:
    path = (root or asset_root()) / "bin" / (name + (".exe" if sys.platform == "win32" else ""))
    if not path.is_file():
        raise FileNotFoundError(f"缺少便携组件：{path}。请先准备 assets，运行时不会自动下载。")
    return path


def subprocess_flags() -> dict:
    return {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}


def clean_text(text: str, markers: list[str] | tuple[str, ...]) -> str:
    # Treat user input literally, never as an arbitrary regular expression.
    markers = sorted({m.strip() for m in markers if m.strip()}, key=len, reverse=True)
    if markers:
        text = re.sub("|".join(re.escape(m) for m in markers), "", text, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", text).strip()


def timestamp(seconds: float) -> str:
    if not math.isfinite(seconds) or seconds < 0:
        raise ValueError("无效的字幕时间戳")
    millis = round(seconds * 1000)
    hours, millis = divmod(millis, 3_600_000)
    minutes, millis = divmod(millis, 60_000)
    secs, millis = divmod(millis, 1000)
    return f"{hours:02}:{minutes:02}:{secs:02},{millis:03}"


def render_srt(segments: list[Segment]) -> str:
    cues = []
    for seg in segments:
        if not math.isfinite(seg.end) or seg.end <= seg.start:
            raise ValueError("字幕结束时间必须晚于开始时间")
        content = re.sub(r"\s+", " ", seg.text).strip()
        if content:
            cues.append(f"{len(cues) + 1}\n{timestamp(seg.start)} --> {timestamp(seg.end)}\n{content}\n")
    return "\n".join(cues)


def parse_probe(data: dict) -> tuple[list[AudioTrack], float | None]:
    tracks = []
    for stream in data.get("streams", []):
        if stream.get("codec_type") != "audio":
            continue
        tags = {k.lower(): str(v) for k, v in stream.get("tags", {}).items()}
        tracks.append(AudioTrack(int(stream["index"]), stream.get("codec_name", "?"),
                                 int(stream.get("channels", 0)), tags.get("language", ""), tags.get("title", "")))
    try:
        duration = float(data.get("format", {}).get("duration", "nan"))
        if not math.isfinite(duration) or duration <= 0:
            duration = None
    except (TypeError, ValueError):
        duration = None
    return tracks, duration


def timeline_origin(data: dict) -> float:
    """The common playback zero, rather than the selected audio stream's zero."""
    def finite(value) -> float | None:
        try:
            number = float(value)
            return number if math.isfinite(number) else None
        except (TypeError, ValueError):
            return None

    origin = finite(data.get("format", {}).get("start_time"))
    if origin is not None:
        return origin
    starts = [number for stream in data.get("streams", [])
              if (number := finite(stream.get("start_time"))) is not None]
    return min(starts, default=0.0)


def extract_command(ffmpeg: Path, video: Path, track: int, wav: Path,
                    timeline_start: float = 0.0) -> list[str]:
    if not math.isfinite(timeline_start):
        raise ValueError("无效的媒体时间轴起点")
    # WAV has no presentation timestamps. Materialize the source playback timeline
    # as samples, including leading silence and timestamp gaps. An explicit origin
    # avoids FFmpeg rebasing MPEG-TS to the selected stream's start time.
    return [str(ffmpeg), "-nostdin", "-hide_banner", "-loglevel", "error", "-n",
            "-copyts", "-itsoffset", f"{-timeline_start:.9f}", "-i", str(video),
            "-map", f"0:{track}", "-vn", "-sn", "-dn", "-ac", "1", "-ar", "16000",
            "-af", "aresample=async=1:first_pts=0", "-c:a", "pcm_s16le",
            "-progress", "pipe:1", "-nostats", str(wav)]


def write_srt(path: Path, content: str) -> None:
    # The caller owns a new job directory. Exclusive creation also guards collisions.
    with path.open("x", encoding="utf-8-sig", newline="\n") as file:
        file.write(content)


def validate_output_name(name: str) -> str:
    """Apply Windows filename rules on every host, including Linux tests."""
    if (not isinstance(name, str) or not name or name in {".", ".."}
            or re.search(r'[<>:"/\\|?*\x00-\x1f]', name)
            or name.endswith((".", " "))):
        raise ValueError("output_name 必须是 Windows 可用的单个字幕文件名，不能包含路径或非法字符。")
    stem = name.split(".", 1)[0].rstrip(" .").upper()
    if (stem in {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
            or re.fullmatch(r"(?:COM|LPT)[1-9¹²³]", stem)):
        raise ValueError("output_name 不能使用 Windows 保留文件名。")
    if len(name.encode("utf-16-le")) // 2 > 255:
        raise ValueError("output_name 超过 Windows 单个文件名长度限制。")
    if Path(name).suffix.lower() != ".srt":
        raise ValueError("output_name 必须以 .srt 结尾。")
    return name


def numbered_path(path: Path, number: int) -> Path:
    return path if number == 1 else path.with_name(f"{path.stem} ({number}){path.suffix}")


def publish_new_file(source: Path, destination: Path) -> None:
    """Publish a complete, same-filesystem file without replacing anything."""
    if os.name == "nt":
        # Windows rename is atomic and rejects an existing destination, including FAT.
        os.rename(source, destination)
    else:
        # POSIX rename would replace an existing destination. A hard link is exclusive.
        os.link(source, destination)
        source.unlink()


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))
