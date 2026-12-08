# YouTube to Discord GIF

A Linux desktop app that turns any YouTube video into an animated GIF that fits Discord's avatar file-size limit. Paste a URL, scrub to the moment you want, drag a 1:1 crop box, and export — the encoder automatically steps quality down until the GIF fits under the cap.

[![CI](https://github.com/x6coding/youtube-to-discord-gif/actions/workflows/ci.yml/badge.svg)](https://github.com/x6coding/youtube-to-discord-gif/actions/workflows/ci.yml)
![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)
![Python: 3.12+](https://img.shields.io/badge/python-3.12%2B-blue.svg)

![YouTube to Discord GIF](assets/screenshot.png)

## Features

- **YouTube download** — best H.264 MP4 capped at 720p via `yt-dlp`
- **Smooth scrubbing** — a latest-value decode worker drops stale slider ticks, so the preview never janks
- **1:1 crop** — draggable square crop box with a rule-of-thirds grid and 25%–100% zoom, always clamped inside the frame
- **Clip markers** — set start/end at the current frame, with ±0.1 s nudging
- **Size-cap solver** — two-pass ffmpeg GIF encoding (`palettegen`/`paletteuse`) tries up to four quality presets and picks the best one that fits
- **Configurable cap** — default 7.8 MB, configurable up to 10 MB to match Discord's avatar limit

## Requirements

- Linux
- Python 3.12+ with Tkinter (`python3-tk`)
- `ffmpeg` and `ffprobe` on `PATH`

On Debian/Ubuntu:

```bash
sudo apt install ffmpeg python3-tk python3-venv
```

## Installation

```bash
curl -fsSL https://raw.githubusercontent.com/x6coding/youtube-to-discord-gif/master/install.sh | bash
```

This installs the app into an isolated environment under `~/.local/share/discord-gif-maker`, adds the `discord-gif-maker` command to `~/.local/bin`, and creates a desktop launcher in your applications menu. Re-run the same command anytime to update.

To uninstall:

```bash
curl -fsSL https://raw.githubusercontent.com/x6coding/youtube-to-discord-gif/master/install.sh | bash -s -- --uninstall
```

<details>
<summary>Manual / developer install</summary>

```bash
git clone https://github.com/x6coding/youtube-to-discord-gif.git
cd youtube-to-discord-gif
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

</details>

## Usage

Launch **YouTube to Discord GIF** from your applications menu, or run:

```bash
discord-gif-maker
```

1. Paste a YouTube URL and click **Load Video**.
2. Scrub (or use **−0.1s** / **+0.1s**) to the moment you want, then click **Set Start** / **Set End** to mark the clip.
3. Drag the crop box on the preview and adjust **Crop zoom** to frame the shot.
4. Enter a **Max Size (MB)** (default 7.8), pick an output file with **Choose...**, and click **Generate Discord GIF**.

The status bar reports progress while ffmpeg works in the background; when done it shows the final size, resolution, and frame rate.

### Quality presets

The solver tries these in order and stops at the first GIF that fits under your size cap:

| Preset | Width | FPS | Colors |
| ------ | ----- | --- | ------ |
| 1      | 320px | 20  | 256    |
| 2      | 256px | 15  | 192    |
| 3      | 192px | 15  | 128    |
| 4      | 128px | 12  | 96     |

If even the last preset is too large, the app tells you how far off the target was instead of writing an oversized file.

## How it works

```text
main.py              entry point + ffmpeg/ffprobe pre-flight check
src/downloader.py    yt-dlp metadata fetch + <=720p MP4 download
src/previewer.py     pure crop math + thread-safe OpenCV frame seeker
src/crop_canvas.py   draggable 1:1 crop widget (tk.Canvas overlay)
src/gif_encoder.py   ffmpeg two-pass palettegen/paletteuse + size solver
src/gui.py           CustomTkinter window + worker-thread orchestration
src/models.py        typed data contracts (zero external deps)
```

All heavy work (yt-dlp, OpenCV decoding, ffmpeg) runs on daemon threads; UI updates are marshalled back through Tk's event loop. The downloaded MP4 and the GIF palette live in temporary directories that are cleaned up on exit.

## Development

```bash
pip install -e .
pytest
```

The test suite runs fully offline in about a second — `yt-dlp`, OpenCV, and `subprocess`/ffmpeg are all mocked, and the GIF tests pin the exact ffmpeg filtergraph strings.

## License

[MIT](LICENSE) © 2026 x6coding
