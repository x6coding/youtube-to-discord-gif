"""Unit tests for src/gif_encoder.py.

``subprocess.run`` and ``shutil.which`` are mocked in every test: no
ffmpeg binary, no real encoding. The fake ffmpeg fabricates the output
GIF with a caller-chosen byte size on each encode pass, so the size-cap
solver sees real ``Path.stat()`` results. Filtergraph strings and the
preset table are hardcoded verbatim from AGENTS.md section 5 so the
tests pin the spec rather than mirroring implementation constants.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from src.gif_encoder import (
    FFmpegNotFoundError,
    SizeLimitExceededError,
    encode_to_target_size,
)
from src.models import ClipConfig, EncodeResult

MB = 1024 * 1024
LIMIT_1MB = int(1.0 * MB)  # 1048576
LIMIT_7P8 = int(7.8 * MB)  # 8178892 (AGENTS.md default Discord cap)

# Presets verbatim from AGENTS.md section 5: (width, fps, max_colors).
PRESETS = [(320, 20, 256), (256, 15, 192), (192, 15, 128), (128, 12, 96)]

INPUT_MP4 = Path("/fake/input.mp4")  # never touched; subprocess is mocked

# Filtergraph fragments verbatim from AGENTS.md section 5.
PALETTEGEN_SUFFIX = "palettegen=max_colors={colors}:stats_mode=diff"
PALETTEUSE_SUFFIX = (
    "paletteuse=dither=bayer:bayer_scale=5:diff_mode=rectangle"
)


@pytest.fixture(autouse=True)
def ffmpeg_on_path() -> None:
    """Pretend ffmpeg is installed for every test in this module."""
    with patch("src.gif_encoder.shutil.which", return_value="/usr/bin/ffmpeg"):
        yield


class FakeFFmpeg:
    """Stand-in for ``subprocess.run``.

    Records every command line. On each paletteuse pass (recognized by
    ``-filter_complex``) it writes the output GIF with the next size from
    ``encode_sizes`` (last value reused once exhausted), so the encoder's
    ``stat()``-based size check sees a real file.
    """

    def __init__(self, encode_sizes: list[int]) -> None:
        if not encode_sizes:
            raise ValueError("encode_sizes must not be empty")
        self.calls: list[list[str]] = []
        self.written_sizes: list[int] = []
        self._sizes = list(encode_sizes)
        self._last_size = 0

    def __call__(
        self, cmd: list[str], **kwargs: Any
    ) -> subprocess.CompletedProcess[bytes]:
        self.calls.append(list(cmd))
        if "-filter_complex" in cmd:
            size = self._sizes.pop(0) if self._sizes else self._last_size
            self._last_size = size
            Path(cmd[-1]).write_bytes(b"\x00" * size)
            self.written_sizes.append(size)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    @property
    def palette_passes(self) -> list[list[str]]:
        return [c for c in self.calls if "-vf" in c]

    @property
    def encode_passes(self) -> list[list[str]]:
        return [c for c in self.calls if "-filter_complex" in c]

    def palette_path_of(self, cmd: list[str]) -> Path:
        return Path(cmd[-1])

    def filtergraph_of(self, cmd: list[str]) -> str:
        key = "-vf" if "-vf" in cmd else "-filter_complex"
        return cmd[cmd.index(key) + 1]


def _config(**overrides: Any) -> ClipConfig:
    """A ClipConfig with sane defaults, overridable per test."""
    defaults: dict[str, Any] = {
        "start_sec": 1.5,
        "end_sec": 4.5,
        "max_size_mb": 1.0,
        "crop_x_norm": 0.5,
        "crop_y_norm": 0.5,
        "crop_scale": 1.0,
    }
    defaults.update(overrides)
    return ClipConfig(**defaults)


def _encode(
    fake: FakeFFmpeg,
    out: Path,
    config: ClipConfig,
    video: tuple[int, int] = (1280, 720),
    progress_cb: Any = None,
) -> EncodeResult:
    """Run encode_to_target_size with the fake ffmpeg installed."""
    with patch("src.gif_encoder.subprocess.run", fake):
        return encode_to_target_size(
            INPUT_MP4, out, video[0], video[1], config, progress_cb
        )


class TestFirstPresetSuccess:
    def test_first_preset_fits_returns_result(
        self, tmp_path: Path
    ) -> None:
        out = tmp_path / "out.gif"
        fake = FakeFFmpeg([512 * 1024])  # 0.5 MB <= 1 MB limit

        result = _encode(fake, out, _config(), video=(640, 640))

        assert result.output_path == out
        assert result.final_size_bytes == 512 * 1024
        assert result.width == 320
        assert result.fps == 20
        assert result.max_colors == 256
        assert result.preset_index == 0
        assert len(fake.calls) == 2  # palette pass + encode pass only

    def test_size_exactly_at_limit_counts_as_fit(self, tmp_path: Path) -> None:
        out = tmp_path / "out.gif"
        fake = FakeFFmpeg([LIMIT_7P8])  # == int(7.8 * 1024 * 1024)

        result = _encode(
            fake, out, _config(max_size_mb=7.8), video=(640, 640)
        )

        assert result.preset_index == 0
        assert result.final_size_bytes == LIMIT_7P8

    def test_ffmpeg_missing_raises_before_any_subprocess(
        self, tmp_path: Path
    ) -> None:
        run_mock = MagicMock()
        with patch("src.gif_encoder.shutil.which", return_value=None), \
                patch("src.gif_encoder.subprocess.run", run_mock):
            with pytest.raises(FFmpegNotFoundError):
                encode_to_target_size(
                    INPUT_MP4, tmp_path / "out.gif", 1280, 720, _config()
                )

        run_mock.assert_not_called()


class TestFiltergraphs:
    """1280x720 source, scale 1.0, centered: side=720, x=280, y=0."""

    def test_palette_pass_command_is_exact(self, tmp_path: Path) -> None:
        fake = FakeFFmpeg([100 * 1024])
        _encode(fake, tmp_path / "out.gif", _config())

        cmd = fake.palette_passes[0]
        assert cmd[:8] == [
            "ffmpeg", "-y", "-ss", "1.5", "-t", "3.0", "-i", str(INPUT_MP4),
        ]
        assert cmd[8] == "-vf"
        assert cmd[9] == (
            "fps=20,crop=720:720:280:0,scale=320:320:flags=lanczos,"
            "palettegen=max_colors=256:stats_mode=diff"
        )
        assert cmd[10].endswith("palette.png")

    def test_encode_pass_command_is_exact(self, tmp_path: Path) -> None:
        out = tmp_path / "out.gif"
        fake = FakeFFmpeg([100 * 1024])
        _encode(fake, out, _config())

        cmd = fake.encode_passes[0]
        assert cmd[:10] == [
            "ffmpeg", "-y", "-ss", "1.5", "-t", "3.0", "-i", str(INPUT_MP4),
            "-i", fake.calls[0][-1],  # palette path from pass 1
        ]
        assert cmd[10] == "-filter_complex"
        assert cmd[11] == (
            "fps=20,crop=720:720:280:0,scale=320:320:flags=lanczos[x];"
            "[x][1:v]paletteuse=dither=bayer:bayer_scale=5:diff_mode=rectangle"
        )
        assert cmd[12] == str(out)

    def test_crop_offsets_follow_compute_crop_rect(self, tmp_path: Path) -> None:
        # Portrait 720x1280 -> side=720; x_norm=0.0, y_norm=0.25 -> y=140.
        fake = FakeFFmpeg([100 * 1024])
        _encode(
            fake,
            tmp_path / "out.gif",
            _config(crop_x_norm=0.0, crop_y_norm=0.25),
            video=(720, 1280),
        )

        assert "crop=720:720:0:140" in fake.filtergraph_of(fake.palette_passes[0])
        assert "crop=720:720:0:140" in fake.filtergraph_of(fake.encode_passes[0])

    def test_both_passes_share_the_same_filter_chain(self, tmp_path: Path) -> None:
        fake = FakeFFmpeg([100 * 1024])
        _encode(fake, tmp_path / "out.gif", _config())

        chain = "fps=20,crop=720:720:280:0,scale=320:320:flags=lanczos"
        assert fake.filtergraph_of(fake.palette_passes[0]).startswith(chain)
        assert fake.filtergraph_of(fake.encode_passes[0]).startswith(chain)

    def test_palette_temp_file_removed_after_success(self, tmp_path: Path) -> None:
        fake = FakeFFmpeg([100 * 1024])
        _encode(fake, tmp_path / "out.gif", _config())

        palette = fake.palette_path_of(fake.palette_passes[0])
        assert not palette.exists()
        assert not palette.parent.exists()


class TestPresetStepDown:
    def test_steps_down_until_a_preset_fits(self, tmp_path: Path) -> None:
        out = tmp_path / "out.gif"
        # Preset 0 (3 MB) and 1 (2 MB) blow the 1 MB cap; preset 2 fits.
        fake = FakeFFmpeg([3 * MB, 2 * MB, 500 * 1024])

        result = _encode(fake, out, _config())

        assert result.preset_index == 2
        assert result.width == 192
        assert result.fps == 15
        assert result.max_colors == 128
        assert result.final_size_bytes == 500 * 1024
        assert fake.written_sizes == [3 * MB, 2 * MB, 500 * 1024]
        assert len(fake.calls) == 6  # three presets x two passes

    def test_each_attempt_uses_its_preset_settings(self, tmp_path: Path) -> None:
        fake = FakeFFmpeg([3 * MB, 2 * MB, 500 * 1024])
        _encode(fake, tmp_path / "out.gif", _config())

        widths = [
            int(re.search(r"scale=(\d+):\1", fake.filtergraph_of(c)).group(1))
            for c in fake.encode_passes
        ]
        fps_values = [
            int(re.search(r"fps=(\d+)", fake.filtergraph_of(c)).group(1))
            for c in fake.encode_passes
        ]
        colors = [
            int(re.search(r"max_colors=(\d+)", fake.filtergraph_of(c)).group(1))
            for c in fake.palette_passes
        ]

        assert widths == [320, 256, 192]
        assert fps_values == [20, 15, 15]
        assert colors == [256, 192, 128]

    def test_passes_alternate_palette_then_encode(self, tmp_path: Path) -> None:
        fake = FakeFFmpeg([3 * MB, 500 * 1024])
        _encode(fake, tmp_path / "out.gif", _config())

        kinds = ["-vf" in c or "-filter_complex" in c for c in fake.calls]
        flags = [
            "palette" if "-vf" in c else "encode" for c in fake.calls
        ]
        assert kinds == [True] * len(fake.calls)
        assert flags == ["palette", "encode", "palette", "encode"]

    def test_last_preset_still_too_big_raises_size_limit(
        self, tmp_path: Path
    ) -> None:
        fake = FakeFFmpeg([5 * MB] * 4)

        with pytest.raises(SizeLimitExceededError) as exc_info:
            _encode(fake, tmp_path / "out.gif", _config())

        assert fake.written_sizes == [5 * MB] * 4
        assert len(fake.calls) == 8  # all four presets tried
        assert exc_info.value.achieved_bytes == 5 * MB
        assert exc_info.value.limit_bytes == LIMIT_1MB
        assert "5242880" in str(exc_info.value)
        assert "1048576" in str(exc_info.value)

    def test_all_presets_use_spec_settings_in_order(self, tmp_path: Path) -> None:
        fake = FakeFFmpeg([9 * MB] * 4)

        with pytest.raises(SizeLimitExceededError):
            _encode(fake, tmp_path / "out.gif", _config())

        widths = [
            int(re.search(r"scale=(\d+):\1", fake.filtergraph_of(c)).group(1))
            for c in fake.encode_passes
        ]
        colors = [
            int(re.search(r"max_colors=(\d+)", fake.filtergraph_of(c)).group(1))
            for c in fake.palette_passes
        ]
        assert widths == [w for w, _, _ in PRESETS]
        assert colors == [c for _, _, c in PRESETS]

    def test_palette_cleaned_up_even_on_failure(self, tmp_path: Path) -> None:
        fake = FakeFFmpeg([5 * MB] * 4)

        out_gif = tmp_path / "out.gif"
        with pytest.raises(SizeLimitExceededError):
            _encode(fake, out_gif, _config())

        palette = fake.palette_path_of(fake.palette_passes[0])
        assert not palette.exists()
        assert not palette.parent.exists()
        assert not out_gif.exists()


class TestProgressCallback:
    def test_reports_step_downs_then_success(self, tmp_path: Path) -> None:
        seen: list[float] = []
        fake = FakeFFmpeg([3 * MB, 500 * 1024])

        _encode(fake, tmp_path / "out.gif", _config(), progress_cb=seen.append)

        assert seen == [25.0, 100.0]

    def test_no_hundred_percent_reported_on_failure(self, tmp_path: Path) -> None:
        seen: list[float] = []
        fake = FakeFFmpeg([5 * MB] * 4)

        with pytest.raises(SizeLimitExceededError):
            _encode(
                fake, tmp_path / "out.gif", _config(), progress_cb=seen.append
            )

        assert seen == [25.0, 50.0, 75.0]

    def test_progress_callback_is_optional(self, tmp_path: Path) -> None:
        # Covered implicitly by every other test; assert it stays silent.
        fake = FakeFFmpeg([100 * 1024])
        result = _encode(fake, tmp_path / "out.gif", _config())
        assert result.preset_index == 0

    def test_ffmpeg_error_surfaces_last_stderr_line(self, tmp_path: Path) -> None:
        def boom(*_args: object, **_kwargs: object) -> object:
            raise subprocess.CalledProcessError(
                1, ["ffmpeg"], stderr="banner line\nInvalid data found\n"
            )

        with (
            patch("src.gif_encoder.shutil.which", return_value="/usr/bin/ffmpeg"),
            patch("src.gif_encoder.subprocess.run", side_effect=boom),
            pytest.raises(RuntimeError, match="Invalid data found"),
        ):
            encode_to_target_size(
                Path("in.mp4"), tmp_path / "out.gif", 1280, 720, _config()
            )
