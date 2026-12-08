"""Unit tests for src/models.py data contracts.

Runs fully offline; no media, network, or subprocess access.
"""

from pathlib import Path

import pytest

from src.models import ClipConfig, EncodeResult, VideoInfo


class TestVideoInfo:
    def test_valid_construction_with_local_path(self) -> None:
        info = VideoInfo(
            title="Never Gonna Give You Up",
            duration_sec=212.0,
            width=1280,
            height=720,
            fps=25.0,
            webpage_url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            local_path=Path("/tmp/video.mp4"),
        )
        assert info.title == "Never Gonna Give You Up"
        assert info.local_path == Path("/tmp/video.mp4")

    def test_local_path_defaults_to_none(self) -> None:
        info = VideoInfo(
            title="t",
            duration_sec=1.0,
            width=640,
            height=480,
            fps=30.0,
            webpage_url="https://example.com",
        )
        assert info.local_path is None


class TestEncodeResult:
    def test_valid_construction(self) -> None:
        result = EncodeResult(
            output_path=Path("/tmp/avatar.gif"),
            final_size_bytes=7_340_032,
            width=320,
            fps=20,
            max_colors=256,
            preset_index=0,
        )
        assert result.output_path == Path("/tmp/avatar.gif")
        assert result.final_size_bytes == 7_340_032
        assert result.preset_index == 0


class TestClipConfigValid:
    def test_defaults(self) -> None:
        config = ClipConfig(start_sec=0.0, end_sec=5.0)
        assert config.max_size_mb == 7.8
        assert config.crop_x_norm == 0.5
        assert config.crop_y_norm == 0.5
        assert config.crop_scale == 1.0

    def test_start_zero_is_allowed(self) -> None:
        config = ClipConfig(start_sec=0.0, end_sec=0.1)
        assert config.start_sec == 0.0

    def test_upper_boundary_values_are_allowed(self) -> None:
        config = ClipConfig(
            start_sec=0.0,
            end_sec=10.0,
            max_size_mb=10.0,
            crop_x_norm=1.0,
            crop_y_norm=1.0,
            crop_scale=1.0,
        )
        assert config.crop_x_norm == 1.0
        assert config.crop_scale == 1.0

    def test_lower_boundary_values_are_allowed(self) -> None:
        config = ClipConfig(
            start_sec=1.5,
            end_sec=2.0,
            max_size_mb=0.5,
            crop_x_norm=0.0,
            crop_y_norm=0.0,
            crop_scale=0.25,
        )
        assert config.crop_scale == 0.25


class TestClipConfigInvalid:
    @pytest.mark.parametrize("start_sec", [-0.1, -1.0])
    def test_negative_start_sec_rejected(self, start_sec: float) -> None:
        with pytest.raises(ValueError, match="start_sec"):
            ClipConfig(start_sec=start_sec, end_sec=start_sec + 1.0)

    @pytest.mark.parametrize(
        ("start_sec", "end_sec"),
        [(1.0, 1.0), (5.0, 4.9), (0.0, 0.0)],
    )
    def test_end_not_after_start_rejected(
        self, start_sec: float, end_sec: float
    ) -> None:
        with pytest.raises(ValueError, match="end_sec"):
            ClipConfig(start_sec=start_sec, end_sec=end_sec)

    @pytest.mark.parametrize("max_size_mb", [0.0, -1.0, -0.001])
    def test_non_positive_max_size_rejected(self, max_size_mb: float) -> None:
        with pytest.raises(ValueError, match="max_size_mb"):
            ClipConfig(start_sec=0.0, end_sec=5.0, max_size_mb=max_size_mb)

    @pytest.mark.parametrize("crop_norm", [-0.01, 1.01, 2.0, -1.0])
    def test_crop_x_out_of_range_rejected(self, crop_norm: float) -> None:
        with pytest.raises(ValueError, match="crop_x_norm"):
            ClipConfig(
                start_sec=0.0, end_sec=5.0, crop_x_norm=crop_norm
            )

    @pytest.mark.parametrize("crop_norm", [-0.01, 1.01, 2.0, -1.0])
    def test_crop_y_out_of_range_rejected(self, crop_norm: float) -> None:
        with pytest.raises(ValueError, match="crop_y_norm"):
            ClipConfig(
                start_sec=0.0, end_sec=5.0, crop_y_norm=crop_norm
            )

    @pytest.mark.parametrize("crop_scale", [0.0, 0.24, 0.1, 1.5, 2.0])
    def test_crop_scale_out_of_range_rejected(self, crop_scale: float) -> None:
        with pytest.raises(ValueError, match="crop_scale"):
            ClipConfig(start_sec=0.0, end_sec=5.0, crop_scale=crop_scale)
