"""Single and batch vertical video rendering."""

from __future__ import annotations

import csv
import json
import re
import sys
import tempfile
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from .audio import AudioSettings, measure, prepare_normalizer, require_signal, summary
from .media import (
    Media, ToolkitError, atomic_output, audio_options, container_options,
    ffmpeg, fmt, parse_time, probe, same_file, validate_output, video_options,
)
from .subtitles import Subtitle, clip_subtitles, read_srt, write_ass


@dataclass(frozen=True)
class VideoSettings:
    mode: str = "blur"
    preset: str = "veryfast"
    crf: int = 20
    srt_relative: bool = False
    font: str = "DejaVu Sans"
    font_size: int = 64
    audio: AudioSettings = AudioSettings()

    def validate(self) -> None:
        if self.mode not in {"crop", "blur"}:
            raise ToolkitError("Video mode must be 'crop' or 'blur'.")
        if not 0 <= self.crf <= 51:
            raise ToolkitError("CRF must be between 0 and 51.")
        if not self.font.strip() or any(c in self.font for c in ",\r\n"):
            raise ToolkitError("Font name must not be empty or contain commas or newlines.")
        if not 24 <= self.font_size <= 140:
            raise ToolkitError("Subtitle font size must be between 24 and 140.")
        self.audio.validate()


@dataclass
class Clip:
    start: float
    end: float
    title: str
    output: Path
    subtitles: list[Subtitle]
    srt: Path | None = None


def prepare_clip(
    media: Media,
    start: str,
    end: str,
    title: str,
    output: Path,
    settings: VideoSettings,
    srt: Path | None,
    protected: list[Path],
    overwrite: bool,
) -> Clip:
    left, right = parse_time(start), parse_time(end)
    if right <= left:
        raise ToolkitError(f"End time must be after start time ({start} -> {end}).")
    if right > media.duration + 0.02:
        raise ToolkitError(
            f"End time {fmt(right)}s exceeds video duration {media.duration:.3f}s."
        )
    right = min(right, media.duration)
    if right - left < 0.4:
        raise ToolkitError("A vertical clip must be at least 0.4 seconds long.")
    if output.suffix.lower() != ".mp4":
        raise ToolkitError("Vertical clips must be exported as .mp4 files.")
    inputs = [media.path, *protected]
    subtitles: list[Subtitle] = []
    if srt is not None:
        srt = srt.expanduser().resolve()
        inputs.append(srt)
        subtitles = clip_subtitles(
            read_srt(srt), left, right - left, relative=settings.srt_relative
        )
    out = validate_output(output, inputs, overwrite)
    return Clip(left, right, title, out, subtitles, srt)


def video_graph(media: Media, duration: float, settings: VideoSettings, subtitled: bool) -> str:
    # Normalize non-square pixels before choosing the framing.
    base = (
        f"[{media.video}]setpts=PTS-STARTPTS,trim=duration={fmt(duration)},"
        "scale=w='max(2,trunc(iw*if(gt(sar,0),sar,1)/2)*2)':h=ih,"
        "setsar=1,fps=30"
    )
    if settings.mode == "crop":
        graph = (
            base + ",scale=1080:1920:force_original_aspect_ratio=increase:force_divisible_by=2,"
            "crop=1080:1920,setsar=1[framed]"
        )
    else:
        graph = (
            base + ",split=2[background][foreground];"
            "[background]scale=270:480:force_original_aspect_ratio=increase:force_divisible_by=2,"
            "crop=270:480,boxblur=12:2,eq=brightness=-0.06,scale=1080:1920,setsar=1[blurred];"
            "[foreground]scale=1080:1920:force_original_aspect_ratio=decrease:force_divisible_by=2,"
            "setsar=1[front];"
            "[blurred][front]overlay=(W-w)/2:(H-h)/2:shortest=1,setsar=1[framed]"
        )
    subtitles = "ass=filename=subtitles.ass," if subtitled else ""
    return graph + f";[framed]{subtitles}format=yuv420p[vout]"


def render_clip(media: Media, clip: Clip, settings: VideoSettings, overwrite: bool) -> dict:
    duration = clip.end - clip.start
    prepared = prepare_normalizer(
        media, settings.audio, start=clip.start, duration=duration, layout="stereo"
    )
    with tempfile.TemporaryDirectory(prefix="clipper-render-") as work:
        workdir = Path(work)
        if clip.subtitles:
            write_ass(
                workdir / "subtitles.ass", clip.subtitles,
                font=settings.font, font_size=settings.font_size,
            )
        graph = video_graph(media, duration, settings, bool(clip.subtitles))
        # Pad encoding-related filter delay slightly, then trim to the exact duration.
        graph += (
            f";[{media.audio}]{prepared.filter},"
            f"apad,atrim=duration={fmt(duration)},asetpts=PTS-STARTPTS[aout]"
        )
        with atomic_output(clip.output, overwrite) as temp:
            ffmpeg([
                "-ss", fmt(clip.start), "-i", str(media.path),
                "-filter_complex", graph,
                "-map", "[vout]", "-map", "[aout]",
                "-map_metadata", "-1", "-metadata", f"title={clip.title}",
                "-metadata:s:a:0", "language=ind",
                *video_options(settings.preset, settings.crf),
                "-r", "30", *audio_options(clip.output), "-ac", "2",
                "-t", fmt(duration), *container_options(clip.output), str(temp),
            ], cwd=workdir)
            result = probe(temp)
            if (result.width, result.height) != (1080, 1920):
                raise ToolkitError("Rendered video has an unexpected resolution.")
            loudness = measure(result, settings.audio)
            require_signal(loudness)
    return {
        "command": "cut-vertical",
        "title": clip.title,
        "output": str(clip.output),
        "start": clip.start,
        "end": clip.end,
        "mode": settings.mode,
        "width": result.width,
        "height": result.height,
        "duration_seconds": round(result.duration, 3),
        "subtitles": bool(clip.subtitles),
        "passes": settings.audio.passes,
        "before": prepared.before,
        "after": summary(loudness),
    }


def cut_vertical(
    source: Path,
    output: Path,
    start: str,
    end: str,
    settings: VideoSettings = VideoSettings(),
    *,
    srt: Path | None = None,
    title: str = "",
    overwrite: bool = False,
) -> dict:
    settings.validate()
    media = probe(source)
    _ = media.video
    clip = prepare_clip(
        media, start, end, title or source.stem, output, settings,
        srt, [], overwrite,
    )
    return render_clip(media, clip, settings, overwrite)


def slugify(title: str) -> str:
    ascii_title = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", ascii_title).strip("-").lower()
    return slug[:64].rstrip("-") or "clip"


def batch_clip(
    source: Path,
    cues: Path,
    output_dir: Path,
    settings: VideoSettings = VideoSettings(),
    *,
    overwrite: bool = False,
    dry_run: bool = False,
    continue_on_error: bool = False,
) -> dict:
    settings.validate()
    media = probe(source)
    _ = media.video
    cue_path = cues.expanduser().resolve()
    if not cue_path.is_file():
        raise ToolkitError(f"Cue sheet not found: {cue_path}")
    try:
        with cue_path.open(encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            required = {"start", "end", "title", "srt_path"}
            fields = reader.fieldnames or []
            if not required.issubset(fields):
                raise ToolkitError("CSV must contain the columns: start,end,title,srt_path")
            if len(fields) != len(set(fields)):
                raise ToolkitError("CSV contains duplicate column names.")
            rows = list(reader)
    except UnicodeDecodeError as exc:
        raise ToolkitError("CSV must use UTF-8 encoding.") from exc

    parsed = []
    protected = [media.path, cue_path]
    for line, row in enumerate(rows, 2):
        if None in row or any(value is None for value in row.values()):
            raise ToolkitError(f"CSV line {line}: incorrect number of columns.")
        title = row["title"].strip()
        if not title:
            raise ToolkitError(f"CSV line {line}: title is empty.")
        subtitle_text = row["srt_path"].strip()
        srt = None
        if subtitle_text:
            srt = Path(subtitle_text).expanduser()
            if not srt.is_absolute():
                srt = cue_path.parent / srt
            srt = srt.resolve()
            protected.append(srt)
        parsed.append((line, row, title, srt))
    if not parsed:
        raise ToolkitError("Cue sheet contains no clips.")

    directory = output_dir.expanduser().resolve()
    report_path = validate_output(directory / "report.json", protected, overwrite)
    clips: list[Clip] = []
    for index, (line, row, title, srt) in enumerate(parsed, 1):
        try:
            clip = prepare_clip(
                media, row["start"], row["end"], title,
                directory / f"{index:02d}-{slugify(title)}.mp4",
                settings, srt, protected, overwrite,
            )
        except ToolkitError as exc:
            raise ToolkitError(f"CSV line {line}: {exc}") from exc
        for previous in clips:
            if same_file(previous.output, clip.output):
                raise ToolkitError(f"CSV line {line}: duplicate output path.")
        clips.append(clip)

    if dry_run:
        return {
            "command": "batch-clip",
            "dry_run": True,
            "clips": [
                {
                    "title": c.title, "start": c.start, "end": c.end,
                    "output": str(c.output), "subtitles": bool(c.subtitles),
                }
                for c in clips
            ],
        }

    results: list[dict] = []
    errors: list[dict] = []
    stopped = False
    for index, clip in enumerate(clips, 1):
        print(f"[{index}/{len(clips)}] {clip.title}", file=sys.stderr)
        try:
            results.append(render_clip(media, clip, settings, overwrite))
        except (ToolkitError, OSError) as exc:
            errors.append({"index": index, "title": clip.title, "error": str(exc)})
            print(f"Error: {exc}", file=sys.stderr)
            if not continue_on_error:
                stopped = True
                break

    report = {
        "command": "batch-clip",
        "requested": len(clips),
        "completed": len(results),
        "clips": results,
        "errors": errors,
        "not_processed": len(clips) - len(results) - len(errors) if stopped else 0,
        "report": str(report_path),
    }
    # This run may create its own report, but must respect the original overwrite choice.
    validate_output(report_path, protected, overwrite)
    with atomic_output(report_path, overwrite) as temp:
        temp.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report
