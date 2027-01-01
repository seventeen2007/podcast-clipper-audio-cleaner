"""FFmpeg process handling, probing, timestamps, and safe output writes."""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator


class ToolkitError(Exception):
    """An expected error that can be shown to the user."""


AUDIO_CODECS = {
    ".wav": ["-c:a", "pcm_s16le"],
    ".flac": ["-c:a", "flac"],
    ".mp3": ["-c:a", "libmp3lame", "-b:a", "192k"],
    ".m4a": ["-c:a", "aac", "-b:a", "192k"],
}
VIDEO_SUFFIXES = {".mp4", ".mov", ".mkv"}


def run(command: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    try:
        result = subprocess.run(
            command, cwd=cwd, capture_output=True, text=True,
            encoding="utf-8", errors="replace", check=False,
        )
    except FileNotFoundError as exc:
        raise ToolkitError(f"Required program not found: {command[0]}") from exc
    if result.returncode:
        lines = result.stderr.strip().splitlines()
        detail = "\n".join(lines[-15:]) or f"exit code {result.returncode}"
        raise ToolkitError(f"{command[0]} failed:\n{detail}")
    return result


def ffmpeg(args: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return run(
        ["ffmpeg", "-hide_banner", "-nostdin", "-nostats", "-loglevel", "info", "-y", *args],
        cwd=cwd,
    )


def check_dependencies() -> None:
    missing = [name for name in ("ffmpeg", "ffprobe") if not shutil.which(name)]
    if missing:
        raise ToolkitError(
            "Missing " + " and ".join(missing)
            + ". Install FFmpeg with libx264 and libass support."
        )


@dataclass(frozen=True)
class Media:
    path: Path
    duration: float
    audio_index: int
    channels: int
    video_index: int | None
    video_codec: str | None
    width: int | None
    height: int | None

    @property
    def audio(self) -> str:
        return f"0:{self.audio_index}"

    @property
    def video(self) -> str:
        if self.video_index is None:
            raise ToolkitError(f"No video stream found in {self.path}")
        return f"0:{self.video_index}"

    @property
    def layout(self) -> str:
        return "mono" if self.channels == 1 else "stereo"


def probe(path: str | Path, require_audio: bool = True) -> Media:
    p = Path(path).expanduser().resolve()
    if not p.is_file():
        raise ToolkitError(f"Input file not found: {p}")
    result = run([
        "ffprobe", "-v", "error", "-show_streams", "-show_format",
        "-of", "json", str(p),
    ])
    data = json.loads(result.stdout)
    streams = data.get("streams", [])
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    video = next(
        (s for s in streams if s.get("codec_type") == "video"
         and not s.get("disposition", {}).get("attached_pic")),
        None,
    )
    if require_audio and audio is None:
        raise ToolkitError(f"No audio stream found in {p}")
    raw_duration = data.get("format", {}).get("duration")
    if raw_duration in (None, "N/A"):
        raw_duration = next(
            (s.get("duration") for s in streams if s.get("duration") not in (None, "N/A")),
            None,
        )
    try:
        duration = float(raw_duration)
    except (TypeError, ValueError) as exc:
        raise ToolkitError(f"Cannot determine duration of {p}") from exc
    if not math.isfinite(duration) or duration <= 0:
        raise ToolkitError(f"Invalid duration for {p}")
    return Media(
        path=p,
        duration=duration,
        audio_index=audio["index"] if audio else -1,
        channels=int(audio.get("channels", 0)) if audio else 0,
        video_index=video["index"] if video else None,
        video_codec=video.get("codec_name") if video else None,
        width=video.get("width") if video else None,
        height=video.get("height") if video else None,
    )


def parse_time(value: str | float | int) -> float:
    """Parse seconds, MM:SS(.sss), or HH:MM:SS(.sss)."""
    text = str(value).strip()
    parts = text.split(":")
    try:
        if not text or len(parts) > 3:
            raise ValueError
        if len(parts) == 1:
            result = float(text)
        else:
            if any(not part.isdigit() for part in parts[:-1]):
                raise ValueError
            last = float(parts[-1])
            if not 0 <= last < 60:
                raise ValueError
            if len(parts) == 3 and not 0 <= int(parts[1]) < 60:
                raise ValueError
            result = 0.0
            for part in parts[:-1]:
                result = result * 60 + int(part)
            result = result * 60 + last
        if not math.isfinite(result) or result < 0:
            raise ValueError
        return result
    except ValueError as exc:
        raise ToolkitError(
            f"Invalid timestamp {value!r}; use seconds, MM:SS, or HH:MM:SS."
        ) from exc


def fmt(value: float) -> str:
    return f"{value:.6f}".rstrip("0").rstrip(".") or "0"


def same_file(a: Path, b: Path) -> bool:
    if a.resolve() == b.resolve():
        return True
    return a.exists() and b.exists() and os.path.samefile(a, b)


def validate_output(output: Path, protected: list[Path], overwrite: bool) -> Path:
    out = output.expanduser().resolve()
    for source in protected:
        if same_file(out, source.expanduser()):
            raise ToolkitError(f"Output must not overwrite an input file: {out}")
    if out.exists():
        if not out.is_file():
            raise ToolkitError(f"Output path is not a file: {out}")
        if not overwrite:
            raise ToolkitError(f"Output already exists: {out}. Use --overwrite to replace it.")
    return out


@contextmanager
def atomic_output(output: Path, overwrite: bool) -> Iterator[Path]:
    output.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(
        prefix=".clipper-", suffix=output.suffix, dir=output.parent
    )
    os.close(fd)
    temp = Path(name)
    try:
        yield temp
        if not temp.exists() or temp.stat().st_size == 0:
            raise ToolkitError(f"FFmpeg did not produce an output file for {output}")
        os.chmod(temp, 0o644)
        if overwrite:
            os.replace(temp, output)
        else:
            try:
                os.link(temp, output)
            except FileExistsError as exc:
                raise ToolkitError(f"Output already exists: {output}") from exc
    finally:
        temp.unlink(missing_ok=True)


def audio_options(output: Path) -> list[str]:
    suffix = output.suffix.lower()
    if suffix in AUDIO_CODECS:
        return [*AUDIO_CODECS[suffix], "-ar", "48000"]
    if suffix in VIDEO_SUFFIXES:
        return ["-c:a", "aac", "-b:a", "192k", "-ar", "48000"]
    supported = ", ".join(sorted([*AUDIO_CODECS, *VIDEO_SUFFIXES]))
    raise ToolkitError(f"Unsupported output format {suffix!r}. Supported: {supported}")


def video_options(preset: str = "veryfast", crf: int = 20) -> list[str]:
    return [
        "-c:v", "libx264", "-preset", preset, "-crf", str(crf),
        "-pix_fmt", "yuv420p", "-profile:v", "high",
    ]


def container_options(output: Path) -> list[str]:
    if output.suffix.lower() in {".mp4", ".mov", ".m4a"}:
        return ["-movflags", "+faststart"]
    return []


def preserved_video_options(media: Media, output: Path) -> tuple[list[str], list[str]]:
    """Copy compatible video streams; re-encode only when necessary."""
    if output.suffix.lower() in AUDIO_CODECS:
        return [], ["-vn"]
    audio_options(output)
    if media.video_index is None:
        raise ToolkitError(
            "Cannot export audio-only input as video. Use .wav, .flac, .mp3, or .m4a."
        )
    codec = media.video_codec
    compatible = (
        output.suffix.lower() == ".mkv"
        or codec in {"h264", "hevc", "mpeg4"}
    )
    encoding = ["-c:v", "copy"] if compatible else video_options()
    return ["-map", media.video], encoding


def audio_base(layout: str) -> str:
    return (
        f"aresample=48000:first_pts=0,"
        f"aformat=sample_fmts=fltp:channel_layouts={layout}"
    )
