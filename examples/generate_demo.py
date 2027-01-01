#!/usr/bin/env python3
"""Generate a synthetic 16:9 test recording; no external media is required."""

from __future__ import annotations

import argparse
import array
import math
import random
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

DURATION = 12.0
SEGMENTS = [
    (0.0, 1.0, 0.0),
    (1.0, 3.5, 0.025),
    (3.5, 5.5, 0.0),
    (5.5, 7.5, 0.09),
    (7.5, 7.9, 0.0),
    (7.9, 11.0, 0.04),
    (11.0, 12.0, 0.0),
]


def generate(output: Path) -> Path:
    output = output.resolve()
    if output.exists():
        raise FileExistsError(f"Refusing to overwrite {output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    rate = 48000
    rng = random.Random(7)
    samples = array.array("h")
    for start, end, amplitude in SEGMENTS:
        for i in range(round((end - start) * rate)):
            t = i / rate
            if amplitude:
                envelope = 0.75 + 0.25 * math.sin(2 * math.pi * 3 * t)
                value = amplitude * envelope * (
                    0.7 * math.sin(2 * math.pi * 220 * t)
                    + 0.3 * math.sin(2 * math.pi * 440 * t)
                )
                value += rng.uniform(-0.0005, 0.0005)
            else:
                value = 0.0
            samples.append(round(value * 32767))
    if sys.byteorder != "little":
        samples.byteswap()

    with tempfile.TemporaryDirectory(prefix="clipper-demo-") as work:
        wav = Path(work) / "audio.wav"
        with wave.open(str(wav), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(rate)
            handle.writeframes(samples.tobytes())
        subprocess.run([
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-n",
            "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30:duration=12",
            "-i", str(wav), "-map", "0:v:0", "-map", "1:a:0",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "23",
            "-pix_fmt", "yuv420p", "-c:a", "pcm_s16le",
            "-t", "12", str(output),
        ], check=True)
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", nargs="?", type=Path, default=Path("output/demo.mkv"))
    args = parser.parse_args()
    print(generate(args.output))
