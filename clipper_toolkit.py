#!/usr/bin/env python3
"""Podcast Clipper & Audio Cleaner command-line interface."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from clipper import __version__
from clipper.audio import AudioSettings, normalize_audio, trim_silence
from clipper.media import ToolkitError, check_dependencies
from clipper.video import VideoSettings, batch_clip, cut_vertical


PRESETS = [
    "ultrafast", "superfast", "veryfast", "faster", "fast",
    "medium", "slow", "slower", "veryslow",
]


def add_audio_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--target", type=float, default=-16.0, help="Integrated loudness in LUFS (default: -16).")
    parser.add_argument("--true-peak", type=float, default=-1.5, help="Maximum true peak in dBTP (default: -1.5).")
    parser.add_argument("--passes", type=int, choices=(1, 2), default=2, help="Loudness normalization passes (default: 2).")
    parser.add_argument("--cleanup", action="store_true", help="Enable highpass, denoising, and dynamic leveling.")
    parser.add_argument("--highpass", action="store_true", help="Remove low-frequency rumble below 80 Hz.")
    parser.add_argument("--denoise", action="store_true", help="Reduce background noise with afftdn.")
    parser.add_argument("--level", action="store_true", help="Even out volume changes with dynaudnorm.")


def add_video_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--mode", choices=("blur", "crop"), default="blur",
        help="blur keeps the whole frame; crop fills the screen from the center (default: blur).",
    )
    parser.add_argument("--srt-relative", action="store_true", help="SRT timestamps already start at the beginning of each clip.")
    parser.add_argument("--font", default="DejaVu Sans", help="Installed subtitle font (default: DejaVu Sans).")
    parser.add_argument("--font-size", type=int, default=64, help="Subtitle font size, 24-140 (default: 64).")
    parser.add_argument("--preset", choices=PRESETS, default="veryfast", help="H.264 encoding speed/quality preset.")
    parser.add_argument("--crf", type=int, default=20, help="H.264 quality, 0-51; lower is better (default: 20).")
    add_audio_options(parser)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Create vertical podcast clips and clean voice audio locally with Python and FFmpeg.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--overwrite", action="store_true", help="Replace existing output files; never overwrite inputs.")
        p.add_argument("--json", action="store_true", help="Print the result as JSON.")

    normalize = commands.add_parser("normalize-audio", help="Normalize voice-over or podcast loudness.")
    normalize.add_argument("input", type=Path)
    normalize.add_argument("output", type=Path, help="Output .wav, .flac, .mp3, .m4a, .mp4, .mov, or .mkv.")
    add_audio_options(normalize)
    common(normalize)

    silence = commands.add_parser("trim-silence", help="Remove long pauses while keeping audio and video synchronized.")
    silence.add_argument("input", type=Path)
    silence.add_argument("output", type=Path)
    silence.add_argument("--threshold", type=float, default=-40.0, help="Silence threshold in dB (default: -40).")
    silence.add_argument("--min-duration", type=float, default=0.8, help="Remove pauses at least this many seconds long (default: 0.8).")
    silence.add_argument("--padding", type=float, default=0.25, help="Seconds of padding to retain around removed pauses (default: 0.25).")
    silence.add_argument("--preset", choices=PRESETS, default="veryfast", help="H.264 preset for video output.")
    common(silence)

    cut = commands.add_parser("cut-vertical", help="Cut a highlight into a 1080x1920 vertical MP4.")
    cut.add_argument("input", type=Path)
    cut.add_argument("output", type=Path)
    cut.add_argument("--start", required=True, help="Start: seconds, MM:SS, or HH:MM:SS.")
    cut.add_argument("--end", required=True, help="End: seconds, MM:SS, or HH:MM:SS.")
    cut.add_argument("--srt", type=Path, help="UTF-8 SRT subtitles using the original video timeline.")
    cut.add_argument("--title", default="", help="Title stored in MP4 metadata.")
    add_video_options(cut)
    common(cut)

    batch = commands.add_parser("batch-clip", help="Export multiple vertical clips from a CSV cue sheet.")
    batch.add_argument("input", type=Path)
    batch.add_argument("cues", type=Path, help="CSV with start,end,title,srt_path columns.")
    batch.add_argument("--output-dir", type=Path, default=Path("output"), help="Destination directory (default: output).")
    batch.add_argument("--dry-run", action="store_true", help="Validate the cue sheet without rendering.")
    batch.add_argument("--continue-on-error", action="store_true", help="Continue rendering other clips if one fails.")
    add_video_options(batch)
    common(batch)
    return parser


def audio_settings(args: argparse.Namespace) -> AudioSettings:
    return AudioSettings(
        target=args.target,
        true_peak=args.true_peak,
        passes=args.passes,
        highpass=args.highpass or args.cleanup,
        denoise=args.denoise or args.cleanup,
        level=args.level or args.cleanup,
    )


def display_number(value: float | None) -> str:
    return "-inf" if value is None else f"{value:.2f}"


def print_result(result: dict) -> None:
    if result.get("dry_run"):
        for clip in result["clips"]:
            print(f"{clip['start']:.3f}s -> {clip['end']:.3f}s  {clip['output']}")
        return
    if result["command"] == "batch-clip":
        for clip in result["clips"]:
            print_result(clip)
        print(f"Completed {result['completed']}/{result['requested']} clips. Report: {result['report']}")
        return
    print(f"Saved: {result['output']}")
    if "before" in result:
        for label in ("before", "after"):
            item = result[label]
            print(
                f"  {label.capitalize():6} {display_number(item['lufs'])} LUFS | "
                f"true peak {display_number(item['true_peak_dbtp'])} dBTP"
            )
    if result["command"] == "cut-vertical":
        print(f"  Video  {result['width']}x{result['height']} | {result['duration_seconds']:.3f}s")
    if result["command"] == "trim-silence":
        print(
            f"  Duration {result['before_seconds']:.3f}s -> {result['after_seconds']:.3f}s "
            f"(removed {result['removed_seconds']:.3f}s)"
        )


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        check_dependencies()
        if args.command == "normalize-audio":
            result = normalize_audio(args.input, args.output, audio_settings(args), args.overwrite)
        elif args.command == "trim-silence":
            result = trim_silence(
                args.input, args.output, threshold=args.threshold,
                min_duration=args.min_duration, padding=args.padding,
                preset=args.preset, overwrite=args.overwrite,
            )
        else:
            settings = VideoSettings(
                mode=args.mode, preset=args.preset, crf=args.crf,
                srt_relative=args.srt_relative, font=args.font,
                font_size=args.font_size, audio=audio_settings(args),
            )
            if args.command == "cut-vertical":
                result = cut_vertical(
                    args.input, args.output, args.start, args.end, settings,
                    srt=args.srt, title=args.title, overwrite=args.overwrite,
                )
            else:
                result = batch_clip(
                    args.input, args.cues, args.output_dir, settings,
                    overwrite=args.overwrite, dry_run=args.dry_run,
                    continue_on_error=args.continue_on_error,
                )
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            print_result(result)
        return 1 if result.get("errors") else 0
    except (ToolkitError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Cancelled.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
