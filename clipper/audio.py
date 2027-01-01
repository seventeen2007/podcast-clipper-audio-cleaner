"""Loudness measurement, voice cleanup, and synchronized silence removal."""

from __future__ import annotations

import json
import math
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .media import (
    Media, ToolkitError, atomic_output, audio_base, audio_options,
    container_options, ffmpeg, fmt, preserved_video_options, probe,
    validate_output, video_options,
)


@dataclass(frozen=True)
class AudioSettings:
    target: float = -16.0
    true_peak: float = -1.5
    passes: int = 2
    highpass: bool = False
    denoise: bool = False
    level: bool = False

    def validate(self) -> None:
        for name, value, low, high in (
            ("target loudness", self.target, -70, -5),
            ("true peak", self.true_peak, -9, 0),
        ):
            if not math.isfinite(value) or not low <= value <= high:
                raise ToolkitError(f"{name} must be between {low} and {high}.")
        if self.passes not in (1, 2):
            raise ToolkitError("passes must be 1 or 2.")

    def cleanup(self) -> str:
        filters = []
        if self.highpass:
            filters.append("highpass=f=80")
        if self.denoise:
            filters.append("afftdn=nr=10:nf=-45:tn=1")
        if self.level:
            filters.append("dynaudnorm=f=250:g=15:p=0.9:m=10")
        return ",".join(filters)


def join(*filters: str) -> str:
    return ",".join(f for f in filters if f)


def segment_args(start: float | None, duration: float | None) -> tuple[list[str], list[str]]:
    before = ["-ss", fmt(start)] if start is not None else []
    after = ["-t", fmt(duration)] if duration is not None else []
    return before, after


def finite_or_none(value: float) -> float | None:
    return value if math.isfinite(value) else None


def measure(
    media: Media,
    settings: AudioSettings = AudioSettings(),
    *,
    start: float | None = None,
    duration: float | None = None,
    preprocess: bool = False,
    layout: str | None = None,
) -> dict:
    before, after = segment_args(start, duration)
    channel_layout = layout or media.layout
    filters = [
        audio_base(channel_layout),
        settings.cleanup() if preprocess else "",
        f"atrim=duration={fmt(duration)}" if duration is not None else "",
        f"loudnorm=I={fmt(settings.target)}:TP={fmt(settings.true_peak)}:LRA=11:print_format=json",
    ]
    result = ffmpeg([
        *before, "-i", str(media.path), "-map", media.audio,
        "-vn", *after, "-af", join(*filters), "-f", "null", "-",
    ])
    matches = re.findall(r'\{\s*"input_i".*?\}', result.stderr, flags=re.S)
    if not matches:
        raise ToolkitError(f"Could not read loudness measurements for {media.path}")
    return json.loads(matches[-1])


def summary(measurement: dict) -> dict:
    return {
        "lufs": finite_or_none(float(measurement["input_i"])),
        "true_peak_dbtp": finite_or_none(float(measurement["input_tp"])),
        "lra": finite_or_none(float(measurement["input_lra"])),
    }


def require_signal(measurement: dict) -> None:
    value = float(measurement["input_i"])
    if not math.isfinite(value) or value <= -70:
        raise ToolkitError(
            "Audio is silent or too short to measure. Use a clip with at least "
            "about 0.4 seconds of audible audio above -70 LUFS."
        )


def clamped(value: str, low: float, high: float) -> str:
    number = float(value)
    if not math.isfinite(number):
        raise ToolkitError("Cannot normalize this audio because its measurements are not finite.")
    return fmt(min(high, max(low, number)))


def normalization_filter(settings: AudioSettings, measurement: dict | None = None) -> str:
    base = (
        f"loudnorm=I={fmt(settings.target)}:TP={fmt(settings.true_peak)}"
        ":LRA=11"
    )
    if settings.passes == 2 and measurement is not None:
        base += (
            f":measured_I={clamped(measurement['input_i'], -99, 0)}"
            f":measured_LRA={clamped(measurement['input_lra'], 0, 99)}"
            f":measured_TP={clamped(measurement['input_tp'], -99, 99)}"
            f":measured_thresh={clamped(measurement['input_thresh'], -99, 0)}"
            f":offset={clamped(measurement['target_offset'], -99, 99)}"
            ":linear=true"
        )
    return base + ",aresample=48000"


@dataclass
class Normalizer:
    before: dict
    filter: str


def prepare_normalizer(
    media: Media,
    settings: AudioSettings,
    *,
    start: float | None = None,
    duration: float | None = None,
    layout: str | None = None,
) -> Normalizer:
    settings.validate()
    before = measure(media, settings, start=start, duration=duration, layout=layout)
    require_signal(before)
    analysis = before
    has_cleanup = bool(settings.cleanup())
    if settings.passes == 2 and has_cleanup:
        analysis = measure(
            media, settings, start=start, duration=duration,
            preprocess=True, layout=layout,
        )
        require_signal(analysis)
    channel_layout = layout or media.layout
    chain = join(
        audio_base(channel_layout),
        f"atrim=duration={fmt(duration)},asetpts=PTS-STARTPTS" if duration is not None else "",
        settings.cleanup(),
        normalization_filter(settings, analysis),
        f"aformat=channel_layouts={channel_layout}",
    )
    return Normalizer(summary(before), chain)


def normalize_audio(
    source: Path, output: Path, settings: AudioSettings = AudioSettings(),
    overwrite: bool = False,
) -> dict:
    media = probe(source)
    out = validate_output(output, [media.path], overwrite)
    encoding = audio_options(out)
    video_map, video_encoding = preserved_video_options(media, out)
    prepared = prepare_normalizer(media, settings)
    with atomic_output(out, overwrite) as temp:
        ffmpeg([
            "-i", str(media.path), *video_map, "-map", media.audio,
            "-map_metadata", "-1", *video_encoding,
            "-af", prepared.filter, *encoding, *container_options(out), str(temp),
        ])
        result_media = probe(temp)
        after = summary(measure(result_media, settings))
    return {
        "command": "normalize-audio",
        "output": str(out),
        "passes": settings.passes,
        "target_lufs": settings.target,
        "target_true_peak_dbtp": settings.true_peak,
        "before": prepared.before,
        "after": after,
    }


@dataclass(frozen=True)
class SilencePlan:
    keep: list[tuple[float, float]]
    segments: list[tuple[float, float, bool]]


def detect_silence(media: Media, threshold: float, min_duration: float) -> list[tuple[float, float]]:
    result = ffmpeg([
        "-i", str(media.path), "-map", media.audio, "-vn",
        "-af", join(
            audio_base(media.layout),
            f"silencedetect=noise={fmt(threshold)}dB:d={fmt(min_duration)}",
        ),
        "-f", "null", "-",
    ])
    intervals: list[tuple[float, float]] = []
    current: float | None = None
    for match in re.finditer(r"silence_(start|end):\s*(-?[0-9.]+(?:e[-+]?[0-9]+)?)", result.stderr):
        kind, raw = match.groups()
        value = min(media.duration, max(0.0, float(raw)))
        if kind == "start":
            current = value
        elif current is not None:
            if value > current:
                intervals.append((current, value))
            current = None
    if current is not None and current < media.duration:
        intervals.append((current, media.duration))
    return intervals


def plan_silence(
    duration: float,
    silences: list[tuple[float, float]],
    padding: float,
    fps: int | None = None,
) -> SilencePlan:
    removals: list[tuple[float, float]] = []
    for start, end in silences:
        leading = start <= 0.001
        trailing = end >= duration - 0.03
        if leading and trailing:
            raise ToolkitError("The entire input is silent at the selected threshold.")
        remove_start = 0.0 if leading else start + padding / 2
        remove_end = duration if trailing else end - padding / 2
        if fps:
            if remove_start > 0:
                remove_start = math.ceil(remove_start * fps - 1e-6) / fps
            if not trailing:
                remove_end = math.floor(remove_end * fps + 1e-6) / fps
        if remove_end - remove_start > 0.001:
            removals.append((remove_start, remove_end))

    segments: list[tuple[float, float, bool]] = []
    cursor = 0.0
    for start, end in removals:
        if start > cursor:
            segments.append((cursor, start, True))
        segments.append((start, end, False))
        cursor = end
    if cursor < duration:
        segments.append((cursor, duration, True))
    keep = [(start, end) for start, end, retain in segments if retain]
    if not keep:
        raise ToolkitError("No audible segments remain after silence removal.")
    return SilencePlan(keep, segments)


def trim_silence(
    source: Path,
    output: Path,
    *,
    threshold: float = -40.0,
    min_duration: float = 0.8,
    padding: float = 0.25,
    preset: str = "veryfast",
    overwrite: bool = False,
) -> dict:
    if not math.isfinite(threshold) or not -90 <= threshold <= 0:
        raise ToolkitError("Silence threshold must be between -90 and 0 dB.")
    if not math.isfinite(min_duration) or min_duration <= 0:
        raise ToolkitError("Minimum silence duration must be greater than zero.")
    if not math.isfinite(padding) or padding < 0 or padding >= min_duration:
        raise ToolkitError("Padding must be at least zero and smaller than the minimum silence duration.")

    media = probe(source)
    out = validate_output(output, [media.path], overwrite)
    audio_encoding = audio_options(out)
    preserved_video_options(media, out)
    has_video = media.video_index is not None and out.suffix.lower() in {".mp4", ".mov", ".mkv"}
    fps = 30 if has_video else None
    silences = detect_silence(media, threshold, min_duration)
    plan = plan_silence(media.duration, silences, padding, fps)

    graph: list[str] = []
    count = len(plan.segments)
    graph.append(
        f"[{media.audio}]{audio_base(media.layout)},"
        f"asplit={count}" + "".join(f"[as{i}]" for i in range(count))
        if count > 1 else f"[{media.audio}]{audio_base(media.layout)}[as0]"
    )
    if has_video:
        base = f"[{media.video}]setpts=PTS-STARTPTS,fps={fps}"
        if count > 1:
            graph.append(base + f",split={count}" + "".join(f"[vs{i}]" for i in range(count)))
        else:
            graph.append(base + "[vs0]")

    video_labels: list[str] = []
    for i, (start, end, retain) in enumerate(plan.segments):
        graph.append(
            f"[as{i}]atrim=start={fmt(start)}:end={fmt(end)},"
            f"asetpts=PTS-STARTPTS[ac{i}]"
        )
        if not retain:
            # Each discarded interval contains only silence. FFmpeg's
            # silenceremove consumes it before the retained audio is joined.
            graph.append(
                f"[ac{i}]silenceremove=start_periods=1:"
                f"start_threshold={fmt(threshold)}dB:start_mode=all:"
                f"detection=peak[ar{i}]"
            )

        if has_video and retain:
            start_frame = round(start * 30)
            end_frame = math.ceil(end * 30 - 1e-6) if end >= media.duration else round(end * 30)
            graph.append(
                f"[vs{i}]trim=start_frame={start_frame}:end_frame={end_frame},"
                f"setpts=PTS-STARTPTS[vc{i}]"
            )
            video_labels.append(f"[vc{i}]")
        elif has_video:
            graph.append(f"[vs{i}]nullsink")

    # Join all filtered silent remainders to the kept audio in their original
    # order. Normally these remainders are empty.
    ordered: list[str] = []
    for i, (_, _, retain) in enumerate(plan.segments):
        ordered.append(f"[ac{i}]" if retain else f"[ar{i}]")

    graph.append("".join(ordered) + f"concat=n={len(ordered)}:v=0:a=1[aout]")
    maps: list[str] = []
    encoding: list[str] = []
    if has_video:
        graph.append("".join(video_labels) + f"concat=n={len(video_labels)}:v=1:a=0[vout]")
        maps.extend(["-map", "[vout]"])
        encoding.extend(video_options(preset=preset))
        encoding.extend(["-r", "30"])
    else:
        encoding.append("-vn")
    maps.extend(["-map", "[aout]"])

    with tempfile.TemporaryDirectory(prefix="clipper-silence-") as work:
        script = Path(work) / "filter.txt"
        script.write_text(";\n".join(graph), encoding="utf-8")
        # FFmpeg 7 removed -filter_complex_script in favor of -/filter_complex;
        # use the appropriate option for the installed major version.
        option = filter_script_option()
        with atomic_output(out, overwrite) as temp:
            ffmpeg([
                "-i", str(media.path), option, str(script), *maps,
                "-map_metadata", "-1", *encoding, *audio_encoding,
                *container_options(out), str(temp),
            ])
            result = probe(temp)
    return {
        "command": "trim-silence",
        "output": str(out),
        "before_seconds": round(media.duration, 3),
        "after_seconds": round(result.duration, 3),
        "removed_seconds": round(media.duration - result.duration, 3),
        "kept_segments": [
            {"start": round(start, 3), "end": round(end, 3)}
            for start, end in plan.keep
        ],
    }


def filter_script_option() -> str:
    from .media import run
    version = run(["ffmpeg", "-version"]).stdout.splitlines()[0]
    match = re.search(r"ffmpeg version\s+n?(\d+)", version)
    if match and int(match.group(1)) < 7:
        return "-filter_complex_script"
    return "-/filter_complex"
