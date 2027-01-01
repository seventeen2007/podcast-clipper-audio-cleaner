"""SRT parsing, clipping, retiming, and mobile-friendly ASS conversion."""

from __future__ import annotations

import html
import re
import textwrap
from dataclasses import dataclass
from pathlib import Path

from .media import ToolkitError

TIME = r"(?:\d{1,3}:)?\d{2}:\d{2}[,.]\d{3}"
TIMING = re.compile(rf"^\s*({TIME})\s*-->\s*({TIME})(?:\s+.*)?$")


@dataclass(frozen=True)
class Subtitle:
    start: float
    end: float
    text: str


def srt_time(value: str) -> float:
    parts = value.replace(",", ".").split(":")
    result = 0.0
    for part in parts:
        result = result * 60 + float(part)
    return result


def read_srt(path: Path) -> list[Subtitle]:
    if not path.is_file():
        raise ToolkitError(f"Subtitle file not found: {path}")
    try:
        content = path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ToolkitError(f"Subtitle file must use UTF-8 encoding: {path}") from exc
    content = content.replace("\r\n", "\n").replace("\r", "\n").strip()
    subtitles: list[Subtitle] = []
    for number, block in enumerate(re.split(r"\n\s*\n", content), 1):
        lines = block.splitlines()
        timing_index = next((i for i, line in enumerate(lines[:2]) if "-->" in line), None)
        if timing_index is None:
            raise ToolkitError(f"Invalid SRT block {number} in {path}")
        match = TIMING.match(lines[timing_index])
        if not match:
            raise ToolkitError(f"Invalid SRT timing in block {number} of {path}")
        start, end = (srt_time(match.group(1)), srt_time(match.group(2)))
        text = " ".join(line.strip() for line in lines[timing_index + 1:]).strip()
        text = html.unescape(re.sub(r"</?[A-Za-z][^>]*>", "", text))
        # Prevent subtitle text from being interpreted as ASS override commands.
        text = text.replace("{", "(").replace("}", ")").replace("\\", "/")
        if end <= start:
            raise ToolkitError(f"Subtitle end must follow its start in block {number} of {path}")
        if text:
            subtitles.append(Subtitle(start, end, text))
    if not subtitles:
        raise ToolkitError(f"No subtitles found in {path}")
    return sorted(subtitles, key=lambda item: item.start)


def clip_subtitles(
    subtitles: list[Subtitle], start: float, duration: float, relative: bool = False
) -> list[Subtitle]:
    offset = 0.0 if relative else start
    result = []
    for sub in subtitles:
        left = max(0.0, sub.start - offset)
        right = min(duration, sub.end - offset)
        if right - left >= 0.01:
            result.append(Subtitle(left, right, sub.text))
    if not result:
        raise ToolkitError(
            "No subtitles overlap the selected clip. By default, SRT timestamps "
            "refer to the original video; use --srt-relative for clip-relative subtitles."
        )
    return result


def ass_time(value: float) -> str:
    centiseconds = max(0, round(value * 100))
    hours, rest = divmod(centiseconds, 360000)
    minutes, rest = divmod(rest, 6000)
    seconds, cs = divmod(rest, 100)
    return f"{hours}:{minutes:02d}:{seconds:02d}.{cs:02d}"


ASS_BREAK = chr(92) + "N"


def write_ass(path: Path, subtitles: list[Subtitle], font: str = "DejaVu Sans", font_size: int = 64) -> None:
    if not font.strip() or any(char in font for char in ",\r\n"):
        raise ToolkitError("Font name must not be empty or contain commas or newlines.")
    if not 24 <= font_size <= 140:
        raise ToolkitError("Subtitle font size must be between 24 and 140.")
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 2
ScaledBorderAndShadow: yes
YCbCr Matrix: TV.709

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{font},{font_size},&H00FFFFFF,&H0000D7FF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,4,2,2,100,100,340,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    width = max(10, round(24 * 64 / font_size))
    events = []
    for sub in subtitles:
        lines = textwrap.wrap(
            sub.text, width=width, break_long_words=True, break_on_hyphens=False
        )
        chunks = [ASS_BREAK.join(lines[i:i + 2]) for i in range(0, len(lines), 2)]
        total = sum(len(chunk) for chunk in chunks)
        consumed = 0
        for index, chunk in enumerate(chunks):
            left = sub.start + (sub.end - sub.start) * consumed / total
            consumed += len(chunk)
            right = sub.end if index == len(chunks) - 1 else (
                sub.start + (sub.end - sub.start) * consumed / total
            )
            if ass_time(right) != ass_time(left):
                events.append(
                    f"Dialogue: 0,{ass_time(left)},{ass_time(right)},Default,,0,0,0,,{chunk}"
                )
    path.write_text(header + "\n".join(events) + "\n", encoding="utf-8")
