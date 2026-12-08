"""FFmpeg two-pass GIF encoder with Discord's avatar size cap.

GIF encoding always goes through ffmpeg's ``palettegen``/``paletteuse``
pipeline -- never PIL's ``save_all`` (AGENTS.md section 2). Because a
GIF's final byte count cannot be predicted before encoding, the solver
tries four quality presets from best to worst and returns the first
result that fits under ``config.max_size_mb``.

The palette intermediate lives inside a ``tempfile.TemporaryDirectory``
so nothing leaks between attempts or runs.
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path

from src.models import ClipConfig, EncodeResult
from src.previewer import compute_crop_rect

ProgressCallback = Callable[[float], None]

# (width, fps, max_colors), best quality first (AGENTS.md section 5).
QUALITY_PRESETS: tuple[tuple[int, int, int], ...] = (
    (320, 20, 256),
    (256, 15, 192),
    (192, 15, 128),
    (128, 12, 96),
)


class FFmpegNotFoundError(Exception):
    """The ffmpeg binary is not available on PATH."""


class SizeLimitExceededError(Exception):
    """Even the lowest quality preset produced a GIF over the size cap.

    Carries the achieved and limit byte counts so callers can report
    exactly how far off the target was.
    """

    def __init__(self, achieved_bytes: int, limit_bytes: int) -> None:
        self.achieved_bytes = achieved_bytes
        self.limit_bytes = limit_bytes
        super().__init__(
            "GIF still exceeds the size limit after all quality presets: "
            f"achieved {achieved_bytes} bytes, limit {limit_bytes} bytes"
        )


def _encode_pass(
    input_mp4: Path,
    output_gif: Path,
    palette_path: Path,
    config: ClipConfig,
    x: int,
    y: int,
    side: int,
    width: int,
    fps: int,
    colors: int,
) -> None:
    """Run one preset's palettegen pass followed by its paletteuse pass.

    Both passes trim the source with ``-ss``/``-t`` (input seeking) and
    share the same ``fps,crop,scale`` filtergraph prefix so the palette
    matches the encoded frames exactly.
    """
    chain = (
        f"fps={fps},crop={side}:{side}:{x}:{y},"
        f"scale={width}:{width}:flags=lanczos"
    )
    trim = [
        "-ss", f"{config.start_sec}",
        "-t", f"{config.end_sec - config.start_sec}",
        "-i", str(input_mp4),
    ]
    run_kwargs = {"check": True, "capture_output": True, "text": True}

    try:
        # Pass 1: build an optimized palette for this preset's settings.
        subprocess.run(
            [
                "ffmpeg", "-y",
                *trim,
                "-vf",
                f"{chain},palettegen=max_colors={colors}:stats_mode=diff",
                str(palette_path),
            ],
            **run_kwargs,
        )

        # Pass 2: map the palette in as the second input ([1:v]) and encode.
        subprocess.run(
            [
                "ffmpeg", "-y",
                *trim,
                "-i", str(palette_path),
                "-filter_complex",
                f"{chain}[x];[x][1:v]paletteuse=dither=bayer:bayer_scale=5:diff_mode=rectangle",
                str(output_gif),
            ],
            **run_kwargs,
        )
    except subprocess.CalledProcessError as exc:
        lines = [ln.strip() for ln in (exc.stderr or "").splitlines() if ln.strip()]
        detail = lines[-1] if lines else str(exc)
        raise RuntimeError(f"ffmpeg failed: {detail}") from exc


def encode_to_target_size(
    input_mp4: Path,
    output_gif: Path,
    video_w: int,
    video_h: int,
    config: ClipConfig,
    progress_cb: ProgressCallback | None = None,
) -> EncodeResult:
    """Encode ``input_mp4`` into a GIF that fits under ``config.max_size_mb``.

    The square crop is computed from ``config`` via
    :func:`src.previewer.compute_crop_rect`. The four quality presets in
    :data:`QUALITY_PRESETS` are tried best-first; each attempt runs the
    two-pass ffmpeg pipeline and the result is accepted as soon as
    ``output_gif`` is at or under ``int(max_size_mb * 1024 * 1024)`` bytes.

    ``progress_cb`` receives an overall percentage in [0.0, 100.0]: once
    per rejected preset (25/50/75) and a final 100.0 on success.

    Raises:
        FFmpegNotFoundError: ffmpeg is not on PATH.
        SizeLimitExceededError: every preset still exceeded the cap.
    """
    if shutil.which("ffmpeg") is None:
        raise FFmpegNotFoundError(
            "ffmpeg was not found on PATH; install ffmpeg to encode GIFs"
        )

    x, y, side, _ = compute_crop_rect(video_w, video_h, config)
    limit_bytes = int(config.max_size_mb * 1024 * 1024)
    total_presets = len(QUALITY_PRESETS)
    last_size = 0

    with tempfile.TemporaryDirectory(prefix="discord_gif_palette_") as tmpdir:
        palette_path = Path(tmpdir) / "palette.png"

        for preset_index, (width, fps, colors) in enumerate(QUALITY_PRESETS):
            _encode_pass(
                input_mp4, output_gif, palette_path, config,
                x, y, side, width, fps, colors,
            )
            last_size = output_gif.stat().st_size
            if last_size <= limit_bytes:
                if progress_cb is not None:
                    progress_cb(100.0)
                return EncodeResult(
                    output_path=output_gif,
                    final_size_bytes=last_size,
                    width=width,
                    fps=fps,
                    max_colors=colors,
                    preset_index=preset_index,
                )
            if progress_cb is not None and preset_index + 1 < total_presets:
                # Only report step-downs; 100.0 is reserved for success.
                progress_cb((preset_index + 1) / total_presets * 100.0)

    output_gif.unlink(missing_ok=True)
    raise SizeLimitExceededError(last_size, limit_bytes)
