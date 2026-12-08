"""Unit tests for src/previewer.py.

compute_crop_rect is tested as pure geometry across aspect ratios, edge
clamping, zoom, and odd dimensions. VideoPreviewer is tested against a
tiny solid-red clip generated with ffmpeg (offline, session-scoped),
which also proves the BGR -> RGB conversion: a swapped conversion would
render red as blue and fail the pixel assertion.
"""

from __future__ import annotations

import shutil
import subprocess
import threading
from pathlib import Path

import pytest

from src.models import ClipConfig
from src.previewer import VideoPreviewer, compute_crop_rect

def make_config(
    crop_x_norm: float = 0.5,
    crop_y_norm: float = 0.5,
    crop_scale: float = 1.0,
) -> ClipConfig:
    return ClipConfig(
        start_sec=0.0,
        end_sec=1.0,
        crop_x_norm=crop_x_norm,
        crop_y_norm=crop_y_norm,
        crop_scale=crop_scale,
    )


class TestComputeCropRect16x9:
    def test_centered_full_square_on_1280x720(self) -> None:
        x, y, side, side2 = compute_crop_rect(1280, 720, make_config())
        assert (x, y, side, side2) == (280, 0, 720, 720)

    @pytest.mark.parametrize(
        ("crop_x_norm", "expected_x"),
        [(0.0, 0), (0.25, 140), (0.5, 280), (0.75, 420), (1.0, 560)],
    )
    def test_horizontal_positions_on_1280x720(
        self, crop_x_norm: float, expected_x: int
    ) -> None:
        x, y, side, _ = compute_crop_rect(
            1280, 720, make_config(crop_x_norm=crop_x_norm)
        )
        assert (x, y, side) == (expected_x, 0, 720)

    def test_square_side_never_exceeds_shortest_edge(self) -> None:
        _, _, side, _ = compute_crop_rect(1280, 720, make_config())
        assert side == min(1280, 720)


class TestComputeCropRect9x16:
    def test_centered_full_square_on_720x1280(self) -> None:
        x, y, side, side2 = compute_crop_rect(720, 1280, make_config())
        assert (x, y, side, side2) == (0, 280, 720, 720)

    @pytest.mark.parametrize(
        ("crop_y_norm", "expected_y"),
        [(0.0, 0), (0.5, 280), (1.0, 560)],
    )
    def test_vertical_positions_on_720x1280(
        self, crop_y_norm: float, expected_y: int
    ) -> None:
        x, y, side, _ = compute_crop_rect(
            720, 1280, make_config(crop_y_norm=crop_y_norm)
        )
        assert (x, y, side) == (0, expected_y, 720)


class TestComputeCropRectSquare:
    def test_full_frame_on_720x720(self) -> None:
        assert compute_crop_rect(720, 720, make_config()) == (0, 0, 720, 720)

    def test_position_is_irrelevant_when_side_equals_frame(self) -> None:
        # video_w - side == 0, so any crop_x_norm/crop_y_norm clamps to 0.
        result = compute_crop_rect(
            720, 720, make_config(crop_x_norm=0.25, crop_y_norm=1.0)
        )
        assert result == (0, 0, 720, 720)


class TestComputeCropRectEdgeClamping:
    @pytest.mark.parametrize(
        ("crop_x_norm", "expected_x"),
        [(0.0, 0), (1.0, 560)],
    )
    def test_crop_x_extremes_stay_inside_frame(
        self, crop_x_norm: float, expected_x: int
    ) -> None:
        x, _, side, _ = compute_crop_rect(1280, 720, make_config(crop_x_norm=crop_x_norm))
        assert x == expected_x
        assert 0 <= x <= 1280 - side

    @pytest.mark.parametrize(
        ("crop_y_norm", "expected_y"),
        [(0.0, 0), (1.0, 560)],
    )
    def test_crop_y_extremes_stay_inside_frame(
        self, crop_y_norm: float, expected_y: int
    ) -> None:
        _, y, _, side = compute_crop_rect(720, 1280, make_config(crop_y_norm=crop_y_norm))
        assert y == expected_y
        assert 0 <= y <= 1280 - side

    def test_extremes_combine_on_zoomed_crop(self) -> None:
        # 1280x720 at 50% zoom, bottom-right corner.
        result = compute_crop_rect(
            1280, 720, make_config(crop_x_norm=1.0, crop_y_norm=1.0, crop_scale=0.5)
        )
        assert result == (920, 360, 360, 360)


class TestComputeCropRectZoom:
    @pytest.mark.parametrize(
        ("crop_scale", "expected"),
        [
            (1.0, (280, 0, 720, 720)),
            (0.75, (370, 90, 540, 540)),
            (0.5, (460, 180, 360, 360)),
            (0.25, (550, 270, 180, 180)),
        ],
    )
    def test_centered_zoom_on_1280x720(
        self, crop_scale: float, expected: tuple[int, int, int, int]
    ) -> None:
        assert compute_crop_rect(1280, 720, make_config(crop_scale=crop_scale)) == expected

    def test_minimum_scale_floors_side_at_128(self) -> None:
        # 400x400 at 0.25 would be 100px, but the >=128 floor wins.
        assert compute_crop_rect(400, 400, make_config(crop_scale=0.25)) == (136, 136, 128, 128)

    def test_zoomed_crop_x_y_use_zoomed_side(self) -> None:
        # x must be computed from (video_w - side), not the full frame.
        x, y, side, _ = compute_crop_rect(
            1280, 720, make_config(crop_x_norm=0.0, crop_y_norm=1.0, crop_scale=0.5)
        )
        assert (x, y, side) == (0, 360, 360)


class TestComputeCropRectOddDimensions:
    def test_odd_short_edge_forces_side_down_to_even(self) -> None:
        # min edge 719 -> side 719 is odd, must become 718 (never 720).
        x, y, side, _ = compute_crop_rect(1279, 719, make_config())
        assert (x, y, side) == (280, 0, 718)
        assert side % 2 == 0

    def test_odd_long_edge_with_even_short_edge(self) -> None:
        # 641x481: min edge 481 -> 480.
        assert compute_crop_rect(641, 481, make_config()) == (80, 0, 480, 480)

    def test_odd_dimensions_with_zoom(self) -> None:
        # min edge 719 * 0.5 = 359.5 -> int 359 (odd) -> 358.
        assert compute_crop_rect(1279, 719, make_config(crop_scale=0.5)) == (
            460,
            180,
            358,
            358,
        )

    def test_just_above_floor_rounds_down_to_128(self) -> None:
        # 129x129 at full zoom: side 129 is odd, becomes 128.
        assert compute_crop_rect(129, 129, make_config()) == (0, 0, 128, 128)

    def test_exactly_128_is_allowed(self) -> None:
        assert compute_crop_rect(128, 128, make_config()) == (0, 0, 128, 128)


class TestComputeCropRectTinySources:
    @pytest.mark.parametrize(
        ("video_w", "video_h", "expected"),
        [
            (100, 80, (10, 0, 80, 80)),
            (99, 99, (0, 0, 99, 99)),
            (127, 128, (0, 0, 127, 127)),
            (64, 640, (0, 288, 64, 64)),
        ],
    )
    def test_side_clamps_to_shortest_edge_below_128(
        self, video_w: int, video_h: int, expected: tuple[int, int, int, int]
    ) -> None:
        assert compute_crop_rect(video_w, video_h, make_config()) == expected

    def test_tiny_source_ignores_zoom(self) -> None:
        # Source below 128 clamps to the source edge regardless of scale.
        assert compute_crop_rect(100, 80, make_config(crop_scale=0.25)) == (10, 0, 80, 80)


class TestComputeCropRectInvariants:
    @pytest.mark.parametrize("video_w", [160, 640, 720, 1279, 1280, 1281])
    @pytest.mark.parametrize("video_h", [160, 480, 719, 720, 1280])
    @pytest.mark.parametrize("crop_scale", [0.25, 0.5, 0.75, 1.0])
    @pytest.mark.parametrize("crop_x_norm", [0.0, 0.5, 1.0])
    @pytest.mark.parametrize("crop_y_norm", [0.0, 0.5, 1.0])
    def test_square_always_fits_and_respects_rules(
        self,
        video_w: int,
        video_h: int,
        crop_scale: float,
        crop_x_norm: float,
        crop_y_norm: float,
    ) -> None:
        x, y, side, side2 = compute_crop_rect(
            video_w, video_h, make_config(crop_x_norm, crop_y_norm, crop_scale)
        )
        assert side == side2  # always square
        assert 0 <= x <= video_w - side  # strictly inside the frame
        assert 0 <= y <= video_h - side
        min_edge = min(video_w, video_h)
        if min_edge >= 128:
            assert side % 2 == 0  # even when the source allows it
            assert 128 <= side <= min_edge
        else:
            assert side == min_edge  # clamped to the source edge


@pytest.fixture(scope="session")
def sample_video(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A 2s, 320x240, 25fps solid-red clip (red detects BGR/RGB swaps)."""
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg binary not available")
    out = tmp_path_factory.mktemp("media") / "red.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y",
            "-f", "lavfi", "-i", "color=c=red:s=320x240:r=25",
            "-t", "2",
            "-c:v", "libx264", "-pix_fmt", "yuv420p",
            str(out),
        ],
        check=True,
        capture_output=True,
        timeout=30,
    )
    return out


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not available")
class TestVideoPreviewer:
    def test_open_returns_dimensions_fps_and_duration(
        self, sample_video: Path
    ) -> None:
        previewer = VideoPreviewer()
        width, height, fps, duration_sec = previewer.open(sample_video)
        previewer.close()
        assert (width, height) == (320, 240)
        assert fps == pytest.approx(25.0)
        assert duration_sec == pytest.approx(2.0, abs=0.15)

    def test_get_frame_at_returns_rgb_image(self, sample_video: Path) -> None:
        previewer = VideoPreviewer()
        previewer.open(sample_video)
        try:
            image = previewer.get_frame_at(1.0)
        finally:
            previewer.close()
        assert image.mode == "RGB"
        # 320x240 already fits inside the default 640x360 max.
        assert image.size == (320, 240)
        # Solid red source: a BGR/RGB mix-up would render it blue here.
        r, g, b = image.getpixel((160, 120))
        assert r > 200 and g < 80 and b < 80

    def test_get_frame_at_respects_max_size(self, sample_video: Path) -> None:
        previewer = VideoPreviewer()
        previewer.open(sample_video)
        try:
            image = previewer.get_frame_at(0.5, max_size=(160, 90))
        finally:
            previewer.close()
        # Aspect preserved: 320x240 scaled by 0.375 to fit (160, 90).
        assert image.size == (120, 90)

    def test_negative_timestamp_clamps_to_start(self, sample_video: Path) -> None:
        previewer = VideoPreviewer()
        previewer.open(sample_video)
        try:
            assert previewer.get_frame_at(-5.0).size == (320, 240)
        finally:
            previewer.close()

    def test_open_missing_file_raises(self, tmp_path: Path) -> None:
        previewer = VideoPreviewer()
        with pytest.raises(FileNotFoundError):
            previewer.open(tmp_path / "does_not_exist.mp4")
        previewer.close()  # safe on a never-opened previewer

    def test_get_frame_at_after_close_raises(self, sample_video: Path) -> None:
        previewer = VideoPreviewer()
        previewer.open(sample_video)
        previewer.close()
        with pytest.raises(RuntimeError, match="not open"):
            previewer.get_frame_at(0.0)

    def test_close_is_idempotent(self, sample_video: Path) -> None:
        previewer = VideoPreviewer()
        previewer.open(sample_video)
        previewer.close()
        previewer.close()

    def test_reopen_after_close_works(self, sample_video: Path) -> None:
        previewer = VideoPreviewer()
        previewer.open(sample_video)
        previewer.close()
        width, height, _, _ = previewer.open(sample_video)
        previewer.close()
        assert (width, height) == (320, 240)

    def test_concurrent_scrubbing_is_lock_serialized(
        self, sample_video: Path
    ) -> None:
        previewer = VideoPreviewer()
        previewer.open(sample_video)
        results: list[tuple[int, int]] = []
        errors: list[BaseException] = []

        def worker() -> None:
            try:
                for timestamp in (0.0, 0.5, 1.0):
                    results.append(previewer.get_frame_at(timestamp).size)
            except BaseException as exc:  # surfaced after join
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        previewer.close()

        assert errors == []
        assert len(results) == 12
        assert all(size == (320, 240) for size in results)

    def test_eof_seek_steps_back_once(self, sample_video: Path) -> None:
        previewer = VideoPreviewer()
        _, _, _, duration = previewer.open(sample_video)
        frame = previewer.get_frame_at(duration)
        previewer.close()
        assert frame.size == (320, 240)
