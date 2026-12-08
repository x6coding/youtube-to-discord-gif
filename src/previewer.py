"""Crop math and thread-safe OpenCV frame seeking for the scrub preview.

``compute_crop_rect`` is pure geometry (no I/O, no cv2) so the GUI can
convert drag/zoom state into source pixels without touching a decoder.
``VideoPreviewer`` serializes all cv2 access behind a lock so slider
worker threads and the GUI thread can share one capture safely.
"""

from __future__ import annotations

import threading
from pathlib import Path

import cv2
from PIL import Image

from src.models import ClipConfig

# Largest preview frame handed to the GUI; fits the 640x360 video pane.
DEFAULT_MAX_SIZE: tuple[int, int] = (640, 360)

# AGENTS.md: crop side is forced to an even integer >= 128 unless the
# source's shortest edge is smaller than that, in which case the source
# edge is the clamp.
MIN_CROP_SIDE = 128


def compute_crop_rect(
    video_w: int, video_h: int, config: ClipConfig
) -> tuple[int, int, int, int]:
    """Return the source-pixel crop ``(x, y, side, side)`` for ``config``.

    Rules (AGENTS.md section 5):
    - ``side = int(min(video_w, video_h) * crop_scale)``, forced to an
      even integer >= 128; if the source's shortest edge is below 128,
      ``side`` is clamped to that edge instead.
    - ``x``/``y`` place the square via the normalized crop position and
      are strictly clamped so the square stays inside the frame.
    """
    min_edge = min(video_w, video_h)

    if min_edge < MIN_CROP_SIDE:
        side = min_edge
    else:
        side = max(int(min_edge * config.crop_scale), MIN_CROP_SIDE)
        if side % 2 != 0:
            side -= 1  # round down: rounding up could exceed the frame

    x = int((video_w - side) * config.crop_x_norm)
    y = int((video_h - side) * config.crop_y_norm)
    x = max(0, min(x, video_w - side))
    y = max(0, min(y, video_h - side))
    return (x, y, side, side)


class VideoPreviewer:
    """Thread-safe wrapper around ``cv2.VideoCapture`` for frame scrubbing."""

    def __init__(self) -> None:
        self._cap: cv2.VideoCapture | None = None
        self._lock = threading.Lock()

    def open(self, path: Path) -> tuple[int, int, float, float]:
        """Open ``path`` and return ``(width, height, fps, duration_sec)``.

        Closes any previously open capture first. Raises FileNotFoundError
        if the file cannot be opened by OpenCV.
        """
        with self._lock:
            self._release_locked()
            cap = cv2.VideoCapture(str(path))
            if not cap.isOpened():
                cap.release()
                raise FileNotFoundError(f"Could not open video file: {path}")
            self._cap = cap
            width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
            height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
            fps = float(cap.get(cv2.CAP_PROP_FPS))
            frame_count = float(cap.get(cv2.CAP_PROP_FRAME_COUNT))
            duration_sec = frame_count / fps if fps > 0 else 0.0
            return (width, height, fps, duration_sec)

    def get_frame_at(
        self,
        timestamp_sec: float,
        max_size: tuple[int, int] = DEFAULT_MAX_SIZE,
    ) -> Image.Image:
        """Seek to ``timestamp_sec`` and return the frame as an RGB image.

        The frame is converted BGR -> RGB and shrunk (aspect preserved)
        to fit inside ``max_size``. Negative timestamps are clamped to 0.
        Raises RuntimeError if no video is open or the frame cannot read.
        """
        with self._lock:
            if self._cap is None or not self._cap.isOpened():
                raise RuntimeError(
                    "VideoPreviewer is not open; call open(path) first"
                )
            self._cap.set(
                cv2.CAP_PROP_POS_MSEC, max(0.0, timestamp_sec) * 1000.0
            )
            ok, frame = self._cap.read()
            if (not ok or frame is None) and timestamp_sec > 0.0:
                self._cap.set(
                    cv2.CAP_PROP_POS_MSEC, max(0.0, timestamp_sec - 0.1) * 1000.0
                )
                ok, frame = self._cap.read()
            if not ok or frame is None:
                raise RuntimeError(
                    f"Failed to read frame at {timestamp_sec:.3f}s"
                )
            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            image = Image.fromarray(rgb)
            image.thumbnail(max_size, Image.Resampling.BICUBIC)
            return image

    def close(self) -> None:
        """Release the underlying capture; safe to call more than once."""
        with self._lock:
            self._release_locked()

    def _release_locked(self) -> None:
        """Release the capture. Caller must hold ``self._lock``."""
        if self._cap is not None:
            self._cap.release()
            self._cap = None
