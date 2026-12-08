"""Typed data contracts for the Discord avatar GIF maker.

Stdlib only by design: these dataclasses are the shared vocabulary between
the downloader, previewer, encoder, and GUI, so they must never drag in
external dependencies.
"""

from dataclasses import dataclass
from pathlib import Path


@dataclass
class VideoInfo:
    """Metadata for a source video, as reported by yt-dlp/ffprobe."""

    title: str
    duration_sec: float
    width: int
    height: int
    fps: float
    webpage_url: str
    local_path: Path | None = None


@dataclass
class ClipConfig:
    """User-selected clip range plus crop and size-limit settings.

    Crop position is stored only as normalized coordinates; raw canvas
    pixels never live here (see ``src.previeweer.compute_crop_rect``).
    """

    start_sec: float
    end_sec: float
    max_size_mb: float = 7.8
    crop_x_norm: float = 0.5
    crop_y_norm: float = 0.5
    crop_scale: float = 1.0

    def __post_init__(self) -> None:
        if self.start_sec < 0:
            raise ValueError(
                f"start_sec must be >= 0, got {self.start_sec!r}"
            )
        if self.end_sec <= self.start_sec:
            raise ValueError(
                f"end_sec must be greater than start_sec "
                f"({self.start_sec!r}), got {self.end_sec!r}"
            )
        if self.max_size_mb <= 0:
            raise ValueError(
                f"max_size_mb must be > 0, got {self.max_size_mb!r}"
            )
        if not 0.0 <= self.crop_x_norm <= 1.0:
            raise ValueError(
                f"crop_x_norm must be within [0.0, 1.0], got {self.crop_x_norm!r}"
            )
        if not 0.0 <= self.crop_y_norm <= 1.0:
            raise ValueError(
                f"crop_y_norm must be within [0.0, 1.0], got {self.crop_y_norm!r}"
            )
        if not 0.25 <= self.crop_scale <= 1.0:
            raise ValueError(
                f"crop_scale must be within [0.25, 1.0], got {self.crop_scale!r}"
            )


@dataclass
class EncodeResult:
    """Outcome of a successful GIF encode, for status reporting."""

    output_path: Path
    final_size_bytes: int
    width: int
    fps: int
    max_colors: int
    preset_index: int
