# AGENTS.md — Discord Avatar GIF Maker

## 1. Project Goal
Build a Linux desktop application in Python 3.12+ that downloads a YouTube video (MP4), lets the user scrub frames and drag a 1:1 square crop box in a dark-mode GUI, and encodes a high-quality animated GIF that strictly fits Discord's avatar file-size limit (default 7.8 MB, configurable up to 10 MB).

## 2. Tech Stack & Forbidden Libraries
- **Language:** Python 3.12+ (full type hints on all functions and dataclasses).
- **Dependencies:** `yt-dlp`, `customtkinter`, `opencv-python-headless`, `pillow`, `pytest`.
- **System Binaries:** `ffmpeg` and `ffprobe` via `subprocess.run` (verified at startup with `shutil.which`).
- **DO NOT USE:** `moviepy`, `imageio`, `PyQt`, `PySide`, or `PIL.Image.save(..., save_all=True)` for GIF encoding. All GIF encoding MUST go through `ffmpeg` two-pass palette generation.

## 3. Repository Layout & Module Boundaries
Keep GUI, media processing, and downloading strictly decoupled:

```text
discord-gif-maker/
├── AGENTS.md
├── pyproject.toml
├── main.py                  # Entry point + ffmpeg/ffprobe pre-flight check
├── src/
│   ├── __init__.py
│   ├── models.py            # Typed dataclasses & validation only (zero external deps)
│   ├── downloader.py        # yt-dlp metadata fetch & <=720p MP4 download
│   ├── previewer.py         # Pure crop math + thread-safe OpenCV frame seeker
│   ├── gif_encoder.py       # ffmpeg 2-pass palettegen/paletteuse + size-cap solver
│   ├── crop_canvas.py       # Isolated CTkFrame + tk.Canvas draggable 1:1 crop widget
│   └── gui.py               # Main CustomTkinter window + worker thread orchestration
└── tests/
    ├── test_models.py
    ├── test_downloader.py
    ├── test_previewer.py
    └── test_gif_encoder.py
```

## 4. Data Contracts (`src/models.py`)
- `VideoInfo`: `title: str`, `duration_sec: float`, `width: int`, `height: int`, `fps: float`, `webpage_url: str`, `local_path: Path | None = None`.
- `ClipConfig`: `start_sec: float`, `end_sec: float`, `max_size_mb: float = 7.8`, `crop_x_norm: float = 0.5`, `crop_y_norm: float = 0.5`, `crop_scale: float = 1.0`.
  - `__post_init__` MUST raise `ValueError` if: `start_sec < 0`, `end_sec <= start_sec`, `max_size_mb <= 0`, `crop_x_norm` or `crop_y_norm` not in `[0.0, 1.0]`, or `crop_scale` not in `[0.25, 1.0]`.
- `EncodeResult`: `output_path: Path`, `final_size_bytes: int`, `width: int`, `fps: int`, `max_colors: int`, `preset_index: int`.

## 5. Core Engineering Rules

### Downloader (`src/downloader.py`)
- Download best H.264 MP4 capped at 720p (`bestvideo[ext=mp4][height<=720]+bestaudio[ext=m4a]/best[ext=mp4][height<=720]`, fallback `best[ext=mp4]/best`) into a caller-managed `Path` directory.
- Raise explicit custom exceptions (`InvalidURLError`, `DownloadError`) on failure.

### Crop Math & Frame Seeker (`src/previewer.py`)
- Never store raw canvas pixels in `ClipConfig`. Compute exact source pixel crop via `compute_crop_rect(video_w: int, video_h: int, config: ClipConfig) -> tuple[int, int, int, int]` returning `(x, y, side, side)`:
  - `side = int(min(video_w, video_h) * config.crop_scale)`
  - Force `side` to an even integer `>= 128` (clamped to `min(video_w, video_h)` if source is smaller than 128px).
  - `x = int((video_w - side) * config.crop_x_norm)` and `y = int((video_h - side) * config.crop_y_norm)`, strictly clamped so `0 <= x <= video_w - side` and `0 <= y <= video_h - side`.
- `VideoPreviewer` wraps `cv2.VideoCapture` behind a `threading.Lock`, converts BGR -> RGB before returning `PIL.Image.Image` resized to fit `max_size=(640, 360)`, and implements `close()`.

### FFmpeg Two-Pass Encoder (`src/gif_encoder.py`)
- Always trim with `-ss` and `-t` (`end_sec - start_sec`) and build the filtergraph:
  1. Pass 1 (palette): `fps={fps},crop={side}:{side}:{x}:{y},scale={w}:{w}:flags=lanczos,palettegen=max_colors={colors}:stats_mode=diff`
  2. Pass 2 (encode): `fps={fps},crop={side}:{side}:{x}:{y},scale={w}:{w}:flags=lanczos[x];[x][1:v]paletteuse=dither=bayer:bayer_scale=5:diff_mode=rectangle`
- Write temporary `palette.png` inside a `tempfile.TemporaryDirectory` so nothing leaks.
- Iterate through 4 quality presets until `output_gif.stat().st_size <= int(config.max_size_mb * 1024 * 1024)`:
  1. `(width=320, fps=20, max_colors=256)`
  2. `(width=256, fps=15, max_colors=192)`
  3. `(width=192, fps=15, max_colors=128)`
  4. `(width=128, fps=12, max_colors=96)`
- If Pass 4 still exceeds `max_size_mb`, raise `SizeLimitExceededError` with the achieved size and target size.

### GUI & Threading (`src/crop_canvas.py`, `src/gui.py`)
- **Zero main-thread blocking:** Run `yt-dlp`, OpenCV decoding, and `ffmpeg` on `threading.Thread(..., daemon=True)`. Push all UI updates back via `self.after(0, callback)`.
- **Latest-value scrubber:** Slider movement updates a shared `target_sec` slot and sets a `threading.Event`. A single background worker decodes only the latest timestamp, dropping stale slider ticks.
- **Tkinter GC rule:** `CropCanvas` MUST store the displayed `ImageTk.PhotoImage` on `self._photo_ref` so garbage collection never clears the canvas.
- **Letterbox clamping:** Track rendered image bounds `(img_x0, img_y0, disp_w, disp_h)` inside the `tk.Canvas` and clamp the draggable 1:1 square strictly inside those bounds.
- **Cleanup:** Bind `WM_DELETE_WINDOW` to stop the scrubber worker, call `previewer.close()`, and clean up the active `TemporaryDirectory`.

## 6. Verification & Testing Rules
- Every non-GUI module MUST have unit tests in `tests/`.
- Mock `yt_dlp.YoutubeDL` and `subprocess.run` — tests must run offline in under 2 seconds with `pytest`.
- Do not modify files outside the current phase's scope. Run `pytest` before finishing every task.
