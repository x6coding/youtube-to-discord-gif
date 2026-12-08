"""Unit tests for src/downloader.py.

yt_dlp.YoutubeDL is mocked in every test: no network, no media files,
no subprocesses. Format selectors are hardcoded from AGENTS.md so the
tests pin the spec rather than mirroring the implementation constants.
"""

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import yt_dlp

from src.downloader import DownloadError, InvalidURLError, download_mp4, fetch_video_info

URL = "https://www.youtube.com/watch?v=abc123"

# Verbatim from AGENTS.md section 5 (Downloader).
PRIMARY = "bestvideo[ext=mp4][height<=720]+bestaudio[ext=m4a]/best[ext=mp4][height<=720]"
FALLBACK = "best[ext=mp4]/best"

FORMAT_UNAVAILABLE = "Requested format is not available. Use --list-formats for hints"

FULL_INFO: dict[str, Any] = {
    "title": "Test Video",
    "duration": 42.5,
    "width": 1280,
    "height": 720,
    "fps": 30.0,
    "webpage_url": "https://www.youtube.com/watch?v=abc123",
}

BAD_URLS = ["", "   ", "not-a-url", "ftp://example.com/video", "https://", "http://"]


@pytest.fixture
def ydl_mock() -> tuple[MagicMock, MagicMock]:
    """Patch yt_dlp.YoutubeDL; returns (class_mock, yielded_instance)."""
    instance = MagicMock()
    with patch("src.downloader.yt_dlp.YoutubeDL") as class_mock:
        class_mock.return_value.__enter__.return_value = instance
        yield class_mock, instance


def _finished(tmp_path: Path, name: str = "video.mp4") -> dict[str, Any]:
    """A real file on disk plus the requested_downloads entry pointing at it."""
    out = tmp_path / name
    out.write_bytes(b"\x00fake mp4")
    return {"requested_downloads": [{"filepath": str(out)}]}


class TestFetchVideoInfo:
    def test_returns_populated_video_info(self, ydl_mock: tuple[MagicMock, MagicMock]) -> None:
        _, ydl = ydl_mock
        ydl.extract_info.return_value = dict(FULL_INFO)

        info = fetch_video_info(URL)

        assert info.title == "Test Video"
        assert info.duration_sec == 42.5
        assert info.width == 1280
        assert info.height == 720
        assert info.fps == 30.0
        assert info.webpage_url == URL
        assert info.local_path is None

    def test_metadata_only_never_downloads(self, ydl_mock: tuple[MagicMock, MagicMock]) -> None:
        class_mock, ydl = ydl_mock
        ydl.extract_info.return_value = dict(FULL_INFO)

        fetch_video_info(URL)

        ydl.extract_info.assert_called_once_with(URL, download=False)
        opts = class_mock.call_args.args[0]
        assert opts["skip_download"] is True

    def test_webpage_url_falls_back_to_input_url(self, ydl_mock: tuple[MagicMock, MagicMock]) -> None:
        _, ydl = ydl_mock
        info_dict = dict(FULL_INFO)
        del info_dict["webpage_url"]
        ydl.extract_info.return_value = info_dict

        info = fetch_video_info(URL)

        assert info.webpage_url == URL

    @pytest.mark.parametrize("bad_url", BAD_URLS)
    def test_invalid_urls_rejected_before_yt_dlp(
        self, bad_url: str, ydl_mock: tuple[MagicMock, MagicMock]
    ) -> None:
        class_mock, _ = ydl_mock

        with pytest.raises(InvalidURLError):
            fetch_video_info(bad_url)

        class_mock.assert_not_called()

    def test_missing_metadata_fields_raise_download_error(
        self, ydl_mock: tuple[MagicMock, MagicMock]
    ) -> None:
        _, ydl = ydl_mock
        ydl.extract_info.return_value = {"title": "Only a title"}

        with pytest.raises(DownloadError, match="missing required fields"):
            fetch_video_info(URL)

    def test_no_metadata_returned_raises_download_error(
        self, ydl_mock: tuple[MagicMock, MagicMock]
    ) -> None:
        _, ydl = ydl_mock
        ydl.extract_info.return_value = None

        with pytest.raises(DownloadError, match="no metadata"):
            fetch_video_info(URL)

    def test_yt_dlp_error_is_wrapped(self, ydl_mock: tuple[MagicMock, MagicMock]) -> None:
        _, ydl = ydl_mock
        ydl.extract_info.side_effect = yt_dlp.utils.DownloadError("socket timed out")

        with pytest.raises(DownloadError, match="socket timed out"):
            fetch_video_info(URL)

    def test_unsupported_url_maps_to_invalid_url_error(
        self, ydl_mock: tuple[MagicMock, MagicMock]
    ) -> None:
        _, ydl = ydl_mock
        ydl.extract_info.side_effect = yt_dlp.utils.UnsupportedError("Unsupported URL")

        with pytest.raises(InvalidURLError):
            fetch_video_info(URL)


class TestDownloadMp4:
    def test_uses_primary_format_and_returns_output_path(
        self, ydl_mock: tuple[MagicMock, MagicMock], tmp_path: Path
    ) -> None:
        class_mock, ydl = ydl_mock
        ydl.extract_info.return_value = _finished(tmp_path)

        result = download_mp4(URL, tmp_path)

        assert result == tmp_path / "video.mp4"
        ydl.extract_info.assert_called_once_with(URL, download=True)
        opts = class_mock.call_args.args[0]
        assert opts["format"] == PRIMARY
        assert opts["merge_output_format"] == "mp4"
        assert opts["outtmpl"].startswith(str(tmp_path))

    def test_progress_hook_reports_clamped_percentages(
        self, ydl_mock: tuple[MagicMock, MagicMock], tmp_path: Path
    ) -> None:
        class_mock, ydl = ydl_mock
        ydl.extract_info.return_value = _finished(tmp_path)
        seen: list[float] = []

        download_mp4(URL, tmp_path, progress_cb=seen.append)

        hook = class_mock.call_args.args[0]["progress_hooks"][0]
        hook({"status": "downloading", "downloaded_bytes": 50, "total_bytes": 200})
        hook({"status": "downloading", "downloaded_bytes": 300, "total_bytes": 200})
        hook({"status": "downloading", "downloaded_bytes": 5})  # no total yet
        hook({"status": "downloading", "downloaded_bytes": 1, "total_bytes_estimate": 4})
        hook({"status": "finished"})

        assert seen == [25.0, 100.0, 25.0, 100.0]

    def test_download_works_without_progress_callback(
        self, ydl_mock: tuple[MagicMock, MagicMock], tmp_path: Path
    ) -> None:
        _, ydl = ydl_mock
        ydl.extract_info.return_value = _finished(tmp_path)

        assert download_mp4(URL, tmp_path) == tmp_path / "video.mp4"

    def test_fallback_format_used_when_primary_unavailable(
        self, ydl_mock: tuple[MagicMock, MagicMock], tmp_path: Path
    ) -> None:
        class_mock, ydl = ydl_mock
        ydl.extract_info.side_effect = [
            yt_dlp.utils.DownloadError(FORMAT_UNAVAILABLE),
            _finished(tmp_path),
        ]

        result = download_mp4(URL, tmp_path)

        assert result == tmp_path / "video.mp4"
        assert class_mock.call_count == 2
        assert class_mock.call_args_list[0].args[0]["format"] == PRIMARY
        assert class_mock.call_args_list[1].args[0]["format"] == FALLBACK

    def test_no_retry_on_unrelated_error(
        self, ydl_mock: tuple[MagicMock, MagicMock], tmp_path: Path
    ) -> None:
        class_mock, ydl = ydl_mock
        ydl.extract_info.side_effect = yt_dlp.utils.DownloadError("socket timed out")

        with pytest.raises(DownloadError, match="socket timed out"):
            download_mp4(URL, tmp_path)

        assert class_mock.call_count == 1

    def test_fallback_also_unavailable_raises(
        self, ydl_mock: tuple[MagicMock, MagicMock], tmp_path: Path
    ) -> None:
        class_mock, ydl = ydl_mock
        ydl.extract_info.side_effect = [
            yt_dlp.utils.DownloadError(FORMAT_UNAVAILABLE),
            yt_dlp.utils.DownloadError(FORMAT_UNAVAILABLE),
        ]

        with pytest.raises(DownloadError, match="No usable MP4 format"):
            download_mp4(URL, tmp_path)

        assert class_mock.call_count == 2

    def test_output_dir_created_before_yt_dlp_runs(
        self, ydl_mock: tuple[MagicMock, MagicMock], tmp_path: Path
    ) -> None:
        class_mock, ydl = ydl_mock
        nested = tmp_path / "downloads" / "nested"
        dir_existed_when_ydl_ran: list[bool] = []

        def fake_extract(url: str, download: bool = True) -> dict[str, Any]:
            dir_existed_when_ydl_ran.append(nested.is_dir())
            out = nested / "video.mp4"
            out.write_bytes(b"\x00fake mp4")
            return {"requested_downloads": [{"filepath": str(out)}]}

        ydl.extract_info.side_effect = fake_extract

        result = download_mp4(URL, nested)

        assert result == nested / "video.mp4"
        assert dir_existed_when_ydl_ran == [True]

    def test_hook_filename_used_when_requested_downloads_missing(
        self, ydl_mock: tuple[MagicMock, MagicMock], tmp_path: Path
    ) -> None:
        class_mock, ydl = ydl_mock

        def fake_extract(url: str, download: bool = True) -> dict[str, Any]:
            opts = class_mock.call_args.args[0]
            opts["progress_hooks"][0](
                {"status": "finished", "filename": str(tmp_path / "video.mp4")}
            )
            return {}

        ydl.extract_info.side_effect = fake_extract
        (tmp_path / "video.mp4").write_bytes(b"\x00fake mp4")

        assert download_mp4(URL, tmp_path) == tmp_path / "video.mp4"

    def test_missing_output_file_raises_download_error(
        self, ydl_mock: tuple[MagicMock, MagicMock], tmp_path: Path
    ) -> None:
        _, ydl = ydl_mock
        ydl.extract_info.return_value = {
            "requested_downloads": [{"filepath": str(tmp_path / "gone.mp4")}]
        }

        with pytest.raises(DownloadError, match="no output file"):
            download_mp4(URL, tmp_path)

    @pytest.mark.parametrize("bad_url", BAD_URLS)
    def test_invalid_urls_rejected_before_yt_dlp(
        self, bad_url: str, ydl_mock: tuple[MagicMock, MagicMock], tmp_path: Path
    ) -> None:
        class_mock, _ = ydl_mock

        with pytest.raises(InvalidURLError):
            download_mp4(bad_url, tmp_path)

        class_mock.assert_not_called()
