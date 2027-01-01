# Podcast Clipper & Audio Cleaner

**[Bahasa Indonesia](#bahasa-indonesia) · [English](#english)**

Toolkit Python + FFmpeg untuk mengubah podcast dan video panjang menjadi klip vertikal, serta merapikan audio voice-over. Berjalan secara lokal, tanpa dependensi Python tambahan.
A Python + FFmpeg toolkit for turning podcasts and long videos into vertical clips and cleaning up voice-over audio. Runs locally with no additional Python dependencies.

---

## Bahasa Indonesia

### Masalah yang diselesaikan

Editor dan clipper sering mengulang pekerjaan yang sama: memotong beberapa highlight dari satu podcast, menyesuaikan video 16:9 ke layar ponsel, menyamakan waktu subtitle, dan memperbaiki suara yang terlalu pelan atau naik-turun. Proyek ini menggabungkan tahapan tersebut dalam satu CLI.

- **Alur kerja clipper:** pilih potongan berdasarkan timestamp, lalu ekspor menjadi MP4 H.264/AAC 1080×1920 dengan pengaturan 30 fps.
- **Ekspor massal untuk Reels, TikTok, dan YouTube Shorts:** buat banyak klip sekaligus dari satu file CSV.
- **Subtitle bahasa Indonesia:** bakar subtitle SRT UTF-8 ke video dengan teks putih tebal, garis tepi hitam, maksimal dua baris, dan posisi di atas area tombol bawah layar. Teks panjang dibagi otomatis menjadi beberapa tampilan.
- **Stabilisasi voice-over:** normalisasi EBU R128 ke **-16 LUFS** dengan batas true peak **-1,5 dBTP**, serta opsi pengurangan dengung, noise, dan perbedaan volume.
- **Penghapusan jeda:** hilangkan bagian audio atau video yang terlalu lama diam sambil menjaga sinkronisasi gambar dan suara.

Semua pemrosesan dilakukan di komputer sendiri. Alat ini tidak memilih highlight atau membuat transkripsi secara otomatis; pengguna menentukan timestamp dan menyediakan file SRT.

## English

### What it solves

Clippers and short-form editors repeatedly cut highlights from the same podcast, adapt 16:9 footage to mobile screens, align subtitles, and fix speech that is too quiet or inconsistent. This CLI brings those steps together.

- **Clipper workflow:** cut timestamped highlights into 1080×1920, 30 fps H.264/AAC MP4 files.
- **Batch export for Reels, TikTok, and YouTube Shorts:** render multiple clips from one CSV cue sheet.
- **Indonesian subtitle burn-in:** render UTF-8 SRT subtitles as bold white text with a black outline, at most two lines, and extra bottom spacing to help avoid mobile UI controls. Long subtitles are split automatically.
- **Voice-over stabilization:** EBU R128 normalization to **-16 LUFS** and **-1.5 dBTP**, with optional rumble removal, noise reduction, and dynamic leveling.
- **Dead-air removal:** remove long pauses from audio or video while keeping picture and sound synchronized.

Processing stays on your computer. Highlight selection and transcription are manual: provide timestamps and an SRT file.

---

## Instalasi / Installation

Requires Python 3.10+ and FFmpeg/ffprobe with libx264, AAC, and libass. Subtitles use **DejaVu Sans** by default; install that font or pass `--font` with another installed font.

Debian / Ubuntu:
```bash
sudo apt update
sudo apt install ffmpeg fonts-dejavu-core
```

macOS (Homebrew):
```bash
brew install ffmpeg
```

Windows users can install FFmpeg, add it to PATH, and use `python` instead of `python3`.

```bash
git clone https://github.com/seventeen2007/podcast-clipper-audio-cleaner.git
cd podcast-clipper-audio-cleaner
python3 clipper_toolkit.py --help
```

## Coba demo / Try the demo

The included examples match a generated 12-second synthetic recording. Its audio contains test tones, while the Indonesian subtitles illustrate a creator podcast.

```bash
python3 examples/generate_demo.py output/demo.mkv
python3 clipper_toolkit.py batch-clip output/demo.mkv examples/cues.csv --dry-run
python3 clipper_toolkit.py batch-clip output/demo.mkv examples/cues.csv --output-dir output/demo
```

## Penggunaan / Usage

### 1. Normalize and clean voice audio

```bash
# Two-pass normalization (default)
python3 clipper_toolkit.py normalize-audio voice.wav output/voice.wav

# 80 Hz highpass + afftdn denoising + dynaudnorm leveling
python3 clipper_toolkit.py normalize-audio voice.wav output/voice-clean.wav --cleanup

# Single-pass normalization
python3 clipper_toolkit.py normalize-audio podcast.mp4 output/podcast-clean.mp4 --passes 1

# Select individual cleanup filters
python3 clipper_toolkit.py normalize-audio voice.wav output/voice.mp3 --highpass --denoise
```

The CLI prints measured loudness and true peak before and after processing. These measurements include the final encoded output. Supported exports: WAV, FLAC, MP3, M4A, MP4, MOV, and MKV. Video exports retain the video.

### 2. Remove long silences

```bash
python3 clipper_toolkit.py trim-silence podcast.mp4 output/podcast-tight.mp4

python3 clipper_toolkit.py trim-silence voice.wav output/voice-tight.wav \
  --threshold -40 --min-duration 0.8 --padding 0.25
```

By default, pauses of at least 0.8 seconds below -40 dB are shortened, leaving 0.25 seconds in the middle of an internal pause and half of that amount at the beginning or end of the recording. Short pauses remain. For quiet recordings, normalize first or lower the detection threshold. Video is exported at 30 fps, with cuts aligned to video frames.

If trimming silence before cutting highlights, update subtitle timestamps to the trimmed timeline.

### 3. Cut a vertical highlight

```bash
# Keep the full frame over a blurred background
python3 clipper_toolkit.py cut-vertical podcast.mp4 output/highlight.mp4 \
  --start 00:01:10 --end 00:01:40 --mode blur --srt podcast-id.srt

# Fill the vertical screen with a center crop
python3 clipper_toolkit.py cut-vertical podcast.mp4 output/highlight-crop.mp4 \
  --start 70 --end 100 --mode crop --cleanup
```

Timestamps accept seconds, `MM:SS`, or `HH:MM:SS`. By default, SRT timestamps refer to the **original video**. The tool automatically keeps the overlapping subtitles and shifts them to the start of the clip. If the SRT is already relative to the clip, add `--srt-relative`.

Use `--font "DejaVu Sans"`, `--font-size 64`, `--crf 20`, or `--preset medium` to adjust the appearance and encoding.

### 4. Export a batch

Create `cues.csv`:

```csv
start,end,title,srt_path
00:00:01.000,00:00:03.500,Kebiasaan kecil untuk usaha yang tumbuh,sample_id.srt
00:00:05.500,00:00:07.500,Kenali pelanggan sebelum membuat konten,sample_id.srt
00:00:07.900,00:00:11.000,Mulai merekam dengan peralatan yang ada,
```

```bash
python3 clipper_toolkit.py batch-clip podcast.mp4 cues.csv --output-dir output/shorts --dry-run
python3 clipper_toolkit.py batch-clip podcast.mp4 cues.csv --output-dir output/shorts --mode blur
```

- Relative subtitle paths are resolved from the CSV file's directory. Leave `srt_path` empty for a clip without subtitles.
- The entire cue sheet is validated before rendering starts.
- Exports use numbered filenames, and `report.json` records durations, loudness measurements, and any errors.
- `--continue-on-error` continues with the remaining clips if rendering fails.

All commands support `--json` for automation and `--overwrite` to replace existing exports. Input files cannot be overwritten. Audio targets can be changed with `--target` and `--true-peak`; lossy encoding may cause a small deviation from the exact target.

## Hasil pengujian / Test results

Tested on **1 January 2027** with Python 3.13.5 and FFmpeg 7.1.6:

```bash
python3 tests/test_toolkit.py
```

**12 tests passed, 0 failures.** The tests generate a 12-second, 1280×720 recording with quiet audio, changing volume, and silence gaps, then run the actual CLI.

| Test / Pengujian | Measured result / Hasil pengukuran |
| --- | --- |
| Two-pass normalization with cleanup | -34.60 LUFS → **-16.00 LUFS**; true peak **-2.61 dBTP** |
| Single-pass normalization to M4A | -34.60 LUFS → **-15.74 LUFS**; true peak **-2.83 dBTP** |
| Video silence trimming | 12.00 s → **8.533 s**, audio and video synchronized |
| Audio silence trimming | 12.00 s → **8.499 s** |
| Blur mode, 0.8–3.5 s, Indonesian SRT | **1080×1920**, 2.700 s, **-16.00 LUFS**; frame comparison confirms burned subtitles and timing |
| Center-crop mode, 5.5–7.5 s | **1080×1920**, 2.000 s, **-16.01 LUFS** |
| Batch export, 3 cues | **3/3** files at **1080×1920**; durations 2.500 s, 2.000 s, 3.100 s; loudness **-16.02, -16.01, -16.05 LUFS** |

The suite also checks overwrite protection, invalid cue sheets, timestamp parsing, and subtitle retiming. To save the measurements:

```bash
mkdir -p output
CLIPPER_TEST_REPORT=output/test-results.json python3 tests/test_toolkit.py
```

The environment-variable syntax above is for macOS/Linux. Pytest can also run the same test file if installed: `python3 -m pytest tests/test_toolkit.py`.

These are synthetic functional tests, not a subjective evaluation on recorded human speech.

## Struktur / Project structure

```text
clipper_toolkit.py       CLI entry point
clipper/
  media.py               FFmpeg/ffprobe, timestamps, safe output
  audio.py               Loudness normalization and silence removal
  subtitles.py           SRT parsing, retiming, ASS styling
  video.py               Vertical rendering and CSV batches
examples/
  cues.csv               Sample cue sheet
  sample_id.srt          Indonesian subtitles
  generate_demo.py       Synthetic demo generator
tests/test_toolkit.py    End-to-end and validation tests
.github/workflows/test.yml
```

## License

[MIT](LICENSE) © 2027 Alfin Nafiis Nasrullah — [@seventeen2007](https://github.com/seventeen2007).
