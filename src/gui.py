"""Main CustomTkinter window: URL -> download -> preview/crop -> encode.

Threading rules (AGENTS.md section 5): yt-dlp, OpenCV decoding, and
ffmpeg all run on ``threading.Thread(..., daemon=True)`` workers; every
UI update is marshalled back through ``self.after(0, callback)``. The
scrubber is a latest-value design: slider ticks only write the shared
``self._target_sec`` slot and set a ``threading.Event`` that a single
background worker waits on, so stale slider ticks are dropped
naturally while the worker decodes.

Closing the window stops the scrubber worker, closes the
``VideoPreviewer``, and removes the managed ``TemporaryDirectory``
holding the downloaded MP4.
"""

from __future__ import annotations

import re
import tempfile
import threading
from pathlib import Path
from tkinter import filedialog

import customtkinter as ctk
from PIL import Image

from src.crop_canvas import CropCanvas
from src.downloader import (
    DownloadError,
    InvalidURLError,
    download_mp4,
    fetch_video_info,
)
from src.gif_encoder import SizeLimitExceededError, encode_to_target_size
from src.models import ClipConfig, VideoInfo
from src.previewer import VideoPreviewer

# Clip nudge step for the [-0.1s] / [+0.1s] buttons.
NUDGE_SEC = 0.1
# AGENTS.md: Discord's cap is configurable, but never above 10 MB.
DEFAULT_MAX_SIZE_MB = 7.8
MAX_SIZE_MB_LIMIT = 10.0
MB = 1024 * 1024


def suggest_output_name(title: str) -> str:
    """Filesystem-safe ``<title>.gif`` suggestion for the output picker."""
    cleaned = re.sub(r"[^A-Za-z0-9 _.-]", "_", title).strip()
    cleaned = re.sub(r"\s+", "_", cleaned)
    cleaned = re.sub(r"_+", "_", cleaned).strip("_")[:60] or "avatar"
    return f"{cleaned}.gif"


class DiscordGifApp(ctk.CTk):
    """Dark-mode main window wiring download, preview, and encode."""

    def __init__(self) -> None:
        super().__init__()
        ctk.set_appearance_mode("dark")
        self.title("Discord Avatar GIF Maker")
        self.minsize(680, 660)

        # Managed resources: download destination + shared previewer.
        self._tempdir = tempfile.TemporaryDirectory(prefix="discord_gif_")
        self._previewer = VideoPreviewer()

        # Clip / video state (main-thread only).
        self._video_info: VideoInfo | None = None
        self._video_width = 0
        self._video_height = 0
        self._duration_sec = 0.0
        self._start_sec = 0.0
        self._end_sec = 0.0
        self._current_sec = 0.0
        self._output_path: Path | None = None

        # Latest-value scrubber state.
        self._target_sec = 0.0
        self._frame_event = threading.Event()
        self._running = True
        self._frame_worker: threading.Thread | None = None

        self._busy = False  # a download or encode is in flight

        self._build_ui()
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        """Lay out URL row, canvas, scrubber, controls, options, status."""
        self.grid_columnconfigure(0, weight=1)

        # Row 0: URL entry + Load Video button.
        url_frame = ctk.CTkFrame(self)
        url_frame.grid(row=0, column=0, sticky="ew", padx=12, pady=(12, 6))
        url_frame.grid_columnconfigure(0, weight=1)
        self._url_entry = ctk.CTkEntry(
            url_frame,
            placeholder_text="YouTube URL (e.g. https://www.youtube.com/watch?v=...)",
        )
        self._url_entry.grid(row=0, column=0, sticky="ew", padx=(10, 6), pady=10)
        self._url_entry.bind("<Return>", lambda _e: self._on_load_video())
        self._load_button = ctk.CTkButton(
            url_frame, text="Load Video", width=120, command=self._on_load_video
        )
        self._load_button.grid(row=0, column=1, padx=(0, 10), pady=10)

        # Row 1: draggable 1:1 crop canvas over the letterboxed preview.
        self._crop_canvas = CropCanvas(self)
        self._crop_canvas.grid(row=1, column=0, pady=6)

        # Row 2: full-width scrubber + current-time readout.
        scrub_frame = ctk.CTkFrame(self)
        scrub_frame.grid(row=2, column=0, sticky="ew", padx=12, pady=6)
        scrub_frame.grid_columnconfigure(0, weight=1)
        self._slider = ctk.CTkSlider(
            scrub_frame, from_=0.0, to=1.0, command=self._on_slider_move
        )
        self._slider.grid(row=0, column=0, sticky="ew", padx=10, pady=12)
        self._time_label = ctk.CTkLabel(scrub_frame, text="0.00 s / 0.00 s", width=130)
        self._time_label.grid(row=0, column=1, padx=(0, 12))

        # Row 3: nudge / clip-marker buttons + crop zoom slider.
        ctrl_frame = ctk.CTkFrame(self)
        ctrl_frame.grid(row=3, column=0, sticky="ew", padx=12, pady=6)
        ctrl_frame.grid_columnconfigure(4, weight=1)
        self._btn_minus = ctk.CTkButton(
            ctrl_frame, text="-0.1s", width=64,
            command=lambda: self._nudge(-NUDGE_SEC),
        )
        self._btn_minus.grid(row=0, column=0, padx=(10, 4), pady=10)
        self._btn_plus = ctk.CTkButton(
            ctrl_frame, text="+0.1s", width=64,
            command=lambda: self._nudge(NUDGE_SEC),
        )
        self._btn_plus.grid(row=0, column=1, padx=4, pady=10)
        self._btn_start = ctk.CTkButton(
            ctrl_frame, text="Set Start", width=90, command=self._on_set_start
        )
        self._btn_start.grid(row=0, column=2, padx=4, pady=10)
        self._btn_end = ctk.CTkButton(
            ctrl_frame, text="Set End", width=90, command=self._on_set_end
        )
        self._btn_end.grid(row=0, column=3, padx=4, pady=10)
        self._zoom_label_left = ctk.CTkLabel(ctrl_frame, text="Crop zoom:")
        self._zoom_label_left.grid(row=0, column=5, padx=(10, 4))
        self._zoom_slider = ctk.CTkSlider(
            ctrl_frame, from_=0.25, to=1.0, number_of_steps=30, width=160,
            command=self._on_zoom_move,
        )
        self._zoom_slider.grid(row=0, column=6, padx=4, pady=10)
        self._zoom_slider.set(1.0)
        self._zoom_value_label = ctk.CTkLabel(ctrl_frame, text="100%", width=44)
        self._zoom_value_label.grid(row=0, column=7, padx=(0, 10))

        # Row 4: Start / End / Duration readout.
        self._clip_label = ctk.CTkLabel(
            self, text="Start: 0.00 s   |   End: 0.00 s   |   Duration: 0.00 s"
        )
        self._clip_label.grid(row=4, column=0, pady=2)

        # Row 5: max-size input + output file picker.
        opt_frame = ctk.CTkFrame(self)
        opt_frame.grid(row=5, column=0, sticky="ew", padx=12, pady=6)
        opt_frame.grid_columnconfigure(2, weight=1)
        opt_frame.grid_columnconfigure(4, weight=2)
        ctk.CTkLabel(opt_frame, text="Max Size (MB):").grid(
            row=0, column=0, padx=(10, 4), pady=10
        )
        self._max_size_entry = ctk.CTkEntry(opt_frame, width=70)
        self._max_size_entry.insert(0, str(DEFAULT_MAX_SIZE_MB))
        self._max_size_entry.grid(row=0, column=1, pady=10)
        self._output_label = ctk.CTkLabel(
            opt_frame, text="No output file selected", anchor="w"
        )
        self._output_label.grid(row=0, column=3, sticky="ew", padx=6)
        self._output_button = ctk.CTkButton(
            opt_frame, text="Choose...", width=100, command=self._on_choose_output
        )
        self._output_button.grid(row=0, column=4, padx=(0, 10), pady=10)

        # Row 6: encode action (enabled once a video is loaded).
        self._generate_button = ctk.CTkButton(
            self, text="Generate Discord GIF", height=40,
            command=self._on_generate, state="disabled",
        )
        self._generate_button.grid(row=6, column=0, sticky="ew", padx=12, pady=6)

        # Row 7: status bar.
        self._status_label = ctk.CTkLabel(
            self, text="Ready. Paste a YouTube URL to begin.", anchor="w"
        )
        self._status_label.grid(row=7, column=0, sticky="ew", padx=16, pady=(2, 10))

    def _set_status(self, message: str) -> None:
        """Replace the status-bar text (main thread only)."""
        self._status_label.configure(text=message)

    # ------------------------------------------------------------------
    # Scrubber (latest-value worker)
    # ------------------------------------------------------------------

    def _on_slider_move(self, value: float) -> None:
        """Slider tick: record the target and wake the decode worker.

        Stale ticks are dropped by design: the worker reads this single
        shared slot once per wakeup, so only the newest value is decoded.
        """
        self._target_sec = float(value)
        self._frame_event.set()

    def _ensure_frame_worker(self) -> None:
        """Start the single background frame-decode worker if needed."""
        if self._frame_worker is not None and self._frame_worker.is_alive():
            return
        self._frame_worker = threading.Thread(
            target=self._frame_worker_loop, daemon=True, name="frame-scrubber"
        )
        self._frame_worker.start()

    def _frame_worker_loop(self) -> None:
        """Decode only the latest requested timestamp; never block the GUI."""
        while self._running:
            self._frame_event.wait()
            if not self._running:
                break
            self._frame_event.clear()
            target = self._target_sec
            try:
                frame = self._previewer.get_frame_at(target)
            except Exception as exc:  # decode failure must not kill the worker
                self.after(0, self._set_status, f"Preview error: {exc}")
                continue
            self.after(0, self._on_frame_ready, target, frame)

    def _on_frame_ready(self, target: float, frame: Image.Image) -> None:
        """Main-thread frame delivery: update canvas and time readout."""
        self._current_sec = target
        self._crop_canvas.set_frame(frame)
        self._time_label.configure(
            text=f"{target:.2f} s / {self._duration_sec:.2f} s"
        )

    def _nudge(self, delta: float) -> None:
        """Shift the playhead by ``delta`` seconds via the slider."""
        if self._video_info is None:
            return
        new_t = max(0.0, min(self._current_sec + delta, self._duration_sec))
        self._slider.set(new_t)
        # CTkSlider.set() does not guarantee a command callback; drive it.
        self._on_slider_move(new_t)

    # ------------------------------------------------------------------
    # Clip markers and crop zoom
    # ------------------------------------------------------------------

    def _on_set_start(self) -> None:
        """Mark the displayed frame as the clip start."""
        if self._video_info is None:
            return
        t = round(self._current_sec, 3)
        if t >= self._end_sec:
            self._set_status(
                f"Start ({t:.2f} s) must be before End ({self._end_sec:.2f} s)."
            )
            return
        self._start_sec = t
        self._refresh_clip_label()

    def _on_set_end(self) -> None:
        """Mark the displayed frame as the clip end."""
        if self._video_info is None:
            return
        t = round(self._current_sec, 3)
        if t <= self._start_sec:
            self._set_status(
                f"End ({t:.2f} s) must be after Start ({self._start_sec:.2f} s)."
            )
            return
        self._end_sec = t
        self._refresh_clip_label()

    def _refresh_clip_label(self) -> None:
        """Update the Start / End / Duration readout."""
        duration = max(0.0, self._end_sec - self._start_sec)
        self._clip_label.configure(
            text=(
                f"Start: {self._start_sec:.2f} s   |   "
                f"End: {self._end_sec:.2f} s   |   "
                f"Duration: {duration:.2f} s"
            )
        )

    def _on_zoom_move(self, value: float) -> None:
        """Crop zoom slider: resize the canvas crop box and show percent."""
        self._crop_canvas.set_crop_scale(float(value))
        self._zoom_value_label.configure(text=f"{int(round(float(value) * 100))}%")

    # ------------------------------------------------------------------
    # Video loading (download worker)
    # ------------------------------------------------------------------

    def _on_load_video(self) -> None:
        """Validate the URL and hand the download to a worker thread."""
        if self._busy:
            self._set_status("Busy; wait for the current operation to finish.")
            return
        url = self._url_entry.get().strip()
        if not url:
            self._set_status("Enter a YouTube URL first.")
            return
        self._busy = True
        self._load_button.configure(state="disabled")
        self._generate_button.configure(state="disabled")
        self._set_status(f"Downloading {url} ...")
        threading.Thread(
            target=self._download_worker, args=(url,), daemon=True, name="download"
        ).start()

    def _download_worker(self, url: str) -> None:
        """Fetch metadata + MP4 and open the previewer; off the GUI thread."""
        try:
            info = fetch_video_info(url)
            path = download_mp4(url, Path(self._tempdir.name))
            width, height, fps, duration = self._previewer.open(path)
            info.local_path = path
        except (InvalidURLError, DownloadError) as exc:
            self.after(0, self._finish_background, f"Download failed: {exc}")
            return
        except Exception as exc:  # e.g. previewer could not open the file
            self.after(0, self._finish_background, f"Could not open video: {exc}")
            return
        self.after(
            0, self._on_video_loaded, info, width, height, fps, duration
        )

    def _on_video_loaded(
        self, info: VideoInfo, width: int, height: int, fps: float, duration: float
    ) -> None:
        """Main-thread reaction to a finished download: reset clip state."""
        self._video_info = info
        self._video_width = width
        self._video_height = height
        self._duration_sec = duration
        self._start_sec = 0.0
        self._end_sec = round(duration, 3)
        self._current_sec = 0.0
        self._slider.configure(to=max(duration, 0.1))
        self._slider.set(0.0)
        self._refresh_clip_label()
        self._time_label.configure(text=f"0.00 s / {duration:.2f} s")

        self._ensure_frame_worker()
        self._target_sec = 0.0
        self._frame_event.set()  # request frame 0.0 from the worker

        self._finish_background(
            f"Loaded: {info.title} ({width}x{height}, {fps:.1f} fps, "
            f"{duration:.1f} s)"
        )

    # ------------------------------------------------------------------
    # Output picker
    # ------------------------------------------------------------------

    def _on_choose_output(self) -> None:
        """Open the save dialog and remember the chosen GIF path."""
        title = self._video_info.title if self._video_info else "avatar"
        path = filedialog.asksaveasfilename(
            parent=self,
            title="Choose output GIF",
            defaultextension=".gif",
            filetypes=[("GIF image", "*.gif")],
            initialfile=suggest_output_name(title),
        )
        if path:
            self._output_path = Path(path)
            self._output_label.configure(text=str(self._output_path))

    # ------------------------------------------------------------------
    # Encoding (ffmpeg worker)
    # ------------------------------------------------------------------

    def _on_generate(self) -> None:
        """Validate all inputs, then run the encoder on a worker thread."""
        if self._video_info is None or self._video_info.local_path is None:
            self._set_status("Load a video first.")
            return
        if self._busy:
            self._set_status("Busy; wait for the current operation to finish.")
            return
        try:
            max_mb = float(self._max_size_entry.get().strip())
        except ValueError:
            self._set_status("Max Size must be a number, e.g. 7.8")
            return
        if not 0.0 < max_mb <= MAX_SIZE_MB_LIMIT:
            self._set_status(
                f"Max Size must be between 0 and {MAX_SIZE_MB_LIMIT} MB"
            )
            return
        if self._end_sec <= self._start_sec:
            self._set_status("End must be after Start; set the clip markers.")
            return
        if self._output_path is None:
            self._set_status("Choose an output file first.")
            return

        crop_x, crop_y, crop_scale = self._crop_canvas.get_normalized_crop()
        try:
            config = ClipConfig(
                start_sec=self._start_sec,
                end_sec=self._end_sec,
                max_size_mb=max_mb,
                crop_x_norm=crop_x,
                crop_y_norm=crop_y,
                crop_scale=crop_scale,
            )
        except ValueError as exc:
            self._set_status(f"Invalid clip/crop settings: {exc}")
            return

        self._busy = True
        self._load_button.configure(state="disabled")
        self._generate_button.configure(state="disabled")
        self._set_status("Encoding...")
        threading.Thread(
            target=self._encode_worker, args=(config,), daemon=True, name="encode"
        ).start()

    def _encode_worker(self, config: ClipConfig) -> None:
        """Run the two-pass ffmpeg encode; all UI updates go via after()."""
        info = self._video_info
        assert info is not None and info.local_path is not None  # validated
        output = self._output_path
        assert output is not None  # validated

        def progress(pct: float) -> None:
            self.after(0, self._set_status, f"Encoding... {pct:.0f}%")

        try:
            result = encode_to_target_size(
                info.local_path,
                output,
                self._video_width,
                self._video_height,
                config,
                progress_cb=progress,
            )
        except SizeLimitExceededError as exc:
            self.after(0, self._finish_background, f"GIF too large: {exc}")
            return
        except Exception as exc:
            self.after(0, self._finish_background, f"Encoding failed: {exc}")
            return
        size_mb = result.final_size_bytes / MB
        self.after(
            0,
            self._finish_background,
            f"Done: {result.output_path} "
            f"({size_mb:.2f} MB, {result.width}px @ {result.fps} fps, "
            f"preset {result.preset_index + 1})",
        )

    def _finish_background(self, message: str) -> None:
        """Main-thread completion handler for download/encode workers."""
        self._busy = False
        self._load_button.configure(state="normal")
        self._generate_button.configure(
            state="normal" if self._video_info is not None else "disabled"
        )
        self._set_status(message)

    # ------------------------------------------------------------------
    # Shutdown
    # ------------------------------------------------------------------

    def _on_close(self) -> None:
        """WM_DELETE_WINDOW: stop workers, close resources, destroy UI."""
        self._running = False
        self._frame_event.set()  # wake the worker if it is blocked in wait()
        if self._frame_worker is not None:
            self._frame_worker.join(timeout=2.0)
        self._previewer.close()
        self._tempdir.cleanup()
        self.destroy()
