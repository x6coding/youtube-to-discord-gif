"""YouTube video downloading via yt-dlp.

Fetches metadata and downloads the best H.264 MP4 stream capped at 720p.
All failures surface as this module's own exceptions (``InvalidURLError``
or ``DownloadError``) so callers never need to touch yt-dlp internals.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yt_dlp
import yt_dlp.utils as yt_utils

from src.models import VideoInfo

ProgressCallback = Callable[[float], None]

# Best H.264 MP4 <=720p per AGENTS.md. Within a selector string, yt-dlp
# already treats "/" as a fallback chain; FALLBACK_FORMAT is the second-
# chance selector tried when the primary one matches nothing at all.
PRIMARY_FORMAT = (
    "bestvideo[ext=mp4][height<=720]+bestaudio[ext=m4a]"
    "/best[ext=mp4][height<=720]"
)
FALLBACK_FORMAT = "best[ext=mp4]/best"

# Substrings that identify "the format selector matched nothing" errors,
# which are worth one retry with FALLBACK_FORMAT. Everything else fails fast.
_FORMAT_UNAVAILABLE_MARKERS = (
    "requested format",
    "not available",
    "incompatible",
)


class InvalidURLError(Exception):
    """The URL is empty, malformed, or not supported by yt-dlp."""


class DownloadError(Exception):
    """yt-dlp failed to fetch metadata or download the video."""


def _validate_url(url: str) -> None:
    """Reject empty or non-http(s) URLs before yt-dlp is ever invoked."""
    if not url or not url.strip():
        raise InvalidURLError("URL must not be empty")
    parsed = urlparse(url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise InvalidURLError(f"Not a valid http(s) URL: {url!r}")


def _to_video_info(info: dict[str, Any], url: str) -> VideoInfo:
    """Map a yt-dlp info dict onto a VideoInfo, failing loudly on gaps."""
    fields = {
        "title": info.get("title"),
        "duration": info.get("duration"),
        "width": info.get("width"),
        "height": info.get("height"),
        "fps": info.get("fps"),
    }
    missing = [name for name, value in fields.items() if value is None]
    if missing:
        raise DownloadError(
            f"Video metadata for {url} is missing required fields: "
            f"{', '.join(missing)}"
        )
    return VideoInfo(
        title=str(fields["title"]),
        duration_sec=float(fields["duration"]),  # type: ignore[arg-type]
        width=int(fields["width"]),  # type: ignore[arg-type]
        height=int(fields["height"]),  # type: ignore[arg-type]
        fps=float(fields["fps"]),  # type: ignore[arg-type]
        webpage_url=str(info.get("webpage_url") or url),
        local_path=None,
    )


def fetch_video_info(url: str) -> VideoInfo:
    """Fetch metadata for ``url`` without downloading anything."""
    _validate_url(url)
    opts: dict[str, Any] = {
        "skip_download": True,
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
    }
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except yt_utils.UnsupportedError as exc:
        raise InvalidURLError(f"yt-dlp does not support this URL: {url!r}") from exc
    except yt_utils.YoutubeDLError as exc:
        raise DownloadError(f"Failed to fetch metadata for {url}: {exc}") from exc
    if not isinstance(info, dict):
        raise DownloadError(f"yt-dlp returned no metadata for {url}")
    return _to_video_info(info, url)


def _resolve_output_path(info: Any, recorded_files: list[str]) -> Path | None:
    """Locate the finished file: prefer yt-dlp's own report, then hook names."""
    downloads = (info or {}).get("requested_downloads") or []
    for entry in downloads:
        filepath = entry.get("filepath") if isinstance(entry, dict) else None
        if filepath:
            return Path(filepath)
    if recorded_files:
        return Path(recorded_files[-1])
    return None


def download_mp4(
    url: str,
    output_dir: Path,
    progress_cb: ProgressCallback | None = None,
) -> Path:
    """Download ``url`` as an MP4 (capped at 720p) into ``output_dir``.

    ``progress_cb`` receives completion as a float in [0.0, 100.0].
    ``output_dir`` is caller-managed but created here if absent.
    Returns the path of the finished file.
    """
    _validate_url(url)
    dest = Path(output_dir)
    dest.mkdir(parents=True, exist_ok=True)

    recorded_files: list[str] = []

    def progress_hook(event: dict[str, Any]) -> None:
        filename = event.get("filename")
        if filename:
            recorded_files.append(str(filename))
        if progress_cb is None:
            return
        status = event.get("status")
        if status == "downloading":
            downloaded = event.get("downloaded_bytes") or 0
            total = event.get("total_bytes") or event.get("total_bytes_estimate")
            if total:
                percent = downloaded / total * 100.0
                progress_cb(min(100.0, max(0.0, percent)))
        elif status == "finished":
            progress_cb(100.0)

    last_error: yt_utils.YoutubeDLError | None = None
    for fmt in (PRIMARY_FORMAT, FALLBACK_FORMAT):
        opts: dict[str, Any] = {
            "format": fmt,
            "merge_output_format": "mp4",
            "outtmpl": str(dest / "%(id)s.%(ext)s"),
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
            "progress_hooks": [progress_hook],
        }
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=True)
        except yt_utils.UnsupportedError as exc:
            raise InvalidURLError(f"yt-dlp does not support this URL: {url!r}") from exc
        except yt_utils.YoutubeDLError as exc:
            last_error = exc
            message = str(exc).lower()
            format_unavailable = any(
                marker in message for marker in _FORMAT_UNAVAILABLE_MARKERS
            )
            if fmt == PRIMARY_FORMAT and format_unavailable:
                continue  # retry once with FALLBACK_FORMAT
            if fmt == FALLBACK_FORMAT and format_unavailable:
                raise DownloadError(
                    f"No usable MP4 format (<=720p) available for {url}: {exc}"
                ) from exc
            raise DownloadError(f"Download failed for {url}: {exc}") from exc

        path = _resolve_output_path(info, recorded_files)
        if path is None or not path.is_file():
            raise DownloadError(
                f"Download reported success for {url} but no output file "
                f"was produced in {dest}"
            )
        return path

    raise DownloadError(
        f"No usable MP4 format (<=720p) available for {url}: {last_error}"
    )
