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
from src.gif_encoder import (
    QUALITY_PRESETS,
    SizeLimitExceededError,
    encode_to_target_size,
)
from src.models import ClipConfig, VideoInfo
from src.previewer import VideoPreviewer

# Clip nudge step for the [-0.1s] / [+0.1s] buttons.
NUDGE_SEC = 0.1
# AGENTS.md: Discord's cap is configurable, but never above 10 MB.
DEFAULT_MAX_SIZE_MB = 7.8
MAX_SIZE_MB_LIMIT = 10.0
MB = 1024 * 1024

# Warm Obsidian + Ember Orange + Mint Emerald palette.
THEME_BG = "#0E0A08"
THEME_CARD = "#18120E"
THEME_CARD_WARM = "#1D140F"
THEME_SURFACE = "#231A14"
THEME_INPUT = "#120D0A"
THEME_BORDER = "#2E221B"
THEME_BORDER_WARM = "#4A2C1A"

THEME_ORANGE = "#F97316"
THEME_ORANGE_HOVER = "#EA580C"
THEME_ORANGE_SOFT = "#3A2114"
THEME_ORANGE_SOFT_HOVER = "#4E2B19"

THEME_EMERALD = "#34D399"
THEME_EMERALD_SOFT = "#132B21"
THEME_EMERALD_SOFT_HOVER = "#1A3B2D"

THEME_TAUPE = "#4A3A30"
THEME_TAUPE_HOVER = "#5C493D"
THEME_PILL = "#2A2019"
THEME_PILL_HOVER = "#3B2D23"

THEME_TEXT = "#FAF5F0"
THEME_TEXT_MUTED = "#A8998E"
THEME_TEXT_DIM = "#78685E"
THEME_ERROR = "#F87171"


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
        self.title("YouTube to Discord GIF")
        self.configure(fg_color=THEME_BG)
        self.geometry("1040x680")
        self.minsize(1000, 650)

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
        self._preset_rows: list[tuple[ctk.CTkFrame, ctk.CTkLabel, ctk.CTkLabel]] = []

        self._build_ui()
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        """Build the two-column obsidian dashboard layout."""
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        # ── Top Header Bar ────────────────────────────────────────────
        header = ctk.CTkFrame(
            self,
            fg_color=THEME_CARD,
            border_color=THEME_BORDER,
            border_width=1,
            corner_radius=18,
        )
        header.grid(row=0, column=0, sticky="ew", padx=16, pady=(14, 10))
        header.grid_columnconfigure(2, weight=1)

        brand_badge = ctk.CTkFrame(
            header,
            width=36,
            height=36,
            corner_radius=10,
            fg_color=THEME_EMERALD_SOFT,
            border_color=THEME_EMERALD,
            border_width=1,
        )
        brand_badge.grid(row=0, column=0, padx=(12, 8), pady=10)
        brand_badge.grid_propagate(False)
        ctk.CTkLabel(
            brand_badge,
            text="GIF",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=THEME_EMERALD,
        ).place(relx=0.5, rely=0.5, anchor="center")

        ctk.CTkLabel(
            header,
            text="Discord GIF",
            font=ctk.CTkFont(size=16, weight="bold"),
            text_color=THEME_TEXT,
        ).grid(row=0, column=1, padx=(0, 14), pady=10)

        self._url_entry = ctk.CTkEntry(
            header,
            height=38,
            corner_radius=14,
            fg_color=THEME_INPUT,
            border_color=THEME_BORDER,
            border_width=1,
            text_color=THEME_TEXT,
            placeholder_text_color=THEME_TEXT_DIM,
            placeholder_text="Paste YouTube URL (e.g. https://www.youtube.com/watch?v=...)",
            font=ctk.CTkFont(size=13),
        )
        self._url_entry.grid(row=0, column=2, sticky="ew", padx=(0, 10), pady=10)
        self._url_entry.bind("<Return>", lambda _e: self._on_load_video())

        self._load_button = ctk.CTkButton(
            header,
            text="Load Video",
            width=124,
            height=38,
            corner_radius=14,
            fg_color=THEME_ORANGE,
            hover_color=THEME_ORANGE_HOVER,
            text_color="#FFFFFF",
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._on_load_video,
        )
        self._load_button.grid(row=0, column=3, padx=(0, 12), pady=10)

        # ── Main Two-Column Workspace ─────────────────────────────────
        body = ctk.CTkFrame(self, fg_color="transparent")
        body.grid(row=1, column=0, sticky="nsew", padx=16, pady=0)
        body.grid_columnconfigure(0, weight=1)
        body.grid_columnconfigure(1, weight=0)
        body.grid_rowconfigure(0, weight=1)

        # Left Column: Preview Card + Timeline/Controls Card
        left_col = ctk.CTkFrame(body, fg_color="transparent")
        left_col.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        left_col.grid_columnconfigure(0, weight=1)

        # Preview Card
        preview_card = ctk.CTkFrame(
            left_col,
            fg_color=THEME_CARD,
            border_color=THEME_BORDER,
            border_width=1,
            corner_radius=18,
        )
        preview_card.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        preview_card.grid_columnconfigure(0, weight=1)

        preview_hdr = ctk.CTkFrame(preview_card, fg_color="transparent")
        preview_hdr.grid(row=0, column=0, sticky="ew", padx=14, pady=(12, 6))
        preview_hdr.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            preview_hdr,
            text="Frame Preview",
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color=THEME_TEXT,
            anchor="w",
        ).grid(row=0, column=0, sticky="w")

        self._meta_pill = ctk.CTkLabel(
            preview_hdr,
            text="1:1 Square Crop",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=THEME_TEXT_MUTED,
            fg_color=THEME_SURFACE,
            corner_radius=10,
            padx=10,
            pady=3,
        )
        self._meta_pill.grid(row=0, column=1, sticky="e")

        canvas_shell = ctk.CTkFrame(
            preview_card,
            fg_color=THEME_BG,
            border_color=THEME_BORDER,
            border_width=1,
            corner_radius=12,
        )
        canvas_shell.grid(row=1, column=0, padx=14, pady=(2, 14))
        self._crop_canvas = CropCanvas(canvas_shell)
        self._crop_canvas.pack(padx=3, pady=3)

        # Timeline & Crop Controls Card
        scrub_card = ctk.CTkFrame(
            left_col,
            fg_color=THEME_CARD,
            border_color=THEME_BORDER,
            border_width=1,
            corner_radius=18,
        )
        scrub_card.grid(row=1, column=0, sticky="ew")
        scrub_card.grid_columnconfigure(0, weight=1)

        # Scrubber row
        scrub_top = ctk.CTkFrame(scrub_card, fg_color="transparent")
        scrub_top.grid(row=0, column=0, sticky="ew", padx=14, pady=(12, 4))
        scrub_top.grid_columnconfigure(0, weight=1)

        self._slider = ctk.CTkSlider(
            scrub_top,
            from_=0.0,
            to=1.0,
            height=18,
            fg_color=THEME_SURFACE,
            progress_color=THEME_EMERALD,
            button_color=THEME_TEXT,
            button_hover_color=THEME_EMERALD,
            command=self._on_slider_move,
        )
        self._slider.grid(row=0, column=0, sticky="ew", padx=(0, 12))

        self._time_label = ctk.CTkLabel(
            scrub_top,
            text="0.00 s / 0.00 s",
            width=126,
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=THEME_TEXT,
            fg_color=THEME_SURFACE,
            corner_radius=10,
            padx=8,
            pady=4,
        )
        self._time_label.grid(row=0, column=1)

        # Controls row: nudges, markers, zoom
        ctrl_row = ctk.CTkFrame(scrub_card, fg_color="transparent")
        ctrl_row.grid(row=1, column=0, sticky="ew", padx=14, pady=(6, 12))
        ctrl_row.grid_columnconfigure(4, weight=1)

        self._btn_minus = ctk.CTkButton(
            ctrl_row,
            text="−0.1s",
            width=60,
            height=32,
            corner_radius=10,
            fg_color=THEME_PILL,
            hover_color=THEME_PILL_HOVER,
            text_color=THEME_TEXT,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=lambda: self._nudge(-NUDGE_SEC),
        )
        self._btn_minus.grid(row=0, column=0, padx=(0, 6))

        self._btn_plus = ctk.CTkButton(
            ctrl_row,
            text="+0.1s",
            width=60,
            height=32,
            corner_radius=10,
            fg_color=THEME_PILL,
            hover_color=THEME_PILL_HOVER,
            text_color=THEME_TEXT,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=lambda: self._nudge(NUDGE_SEC),
        )
        self._btn_plus.grid(row=0, column=1, padx=(0, 10))

        self._btn_start = ctk.CTkButton(
            ctrl_row,
            text="Set Start",
            width=86,
            height=32,
            corner_radius=10,
            fg_color=THEME_EMERALD_SOFT,
            hover_color=THEME_EMERALD_SOFT_HOVER,
            border_color=THEME_EMERALD,
            border_width=1,
            text_color=THEME_EMERALD,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._on_set_start,
        )
        self._btn_start.grid(row=0, column=2, padx=(0, 6))

        self._btn_end = ctk.CTkButton(
            ctrl_row,
            text="Set End",
            width=86,
            height=32,
            corner_radius=10,
            fg_color=THEME_ORANGE_SOFT,
            hover_color=THEME_ORANGE_SOFT_HOVER,
            border_color=THEME_ORANGE,
            border_width=1,
            text_color=THEME_ORANGE,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._on_set_end,
        )
        self._btn_end.grid(row=0, column=3, padx=(0, 6))

        self._zoom_label_left = ctk.CTkLabel(
            ctrl_row,
            text="Zoom",
            font=ctk.CTkFont(size=12),
            text_color=THEME_TEXT_MUTED,
        )
        self._zoom_label_left.grid(row=0, column=5, padx=(10, 6))

        self._zoom_slider = ctk.CTkSlider(
            ctrl_row,
            from_=0.25,
            to=1.0,
            number_of_steps=30,
            width=140,
            height=16,
            fg_color=THEME_SURFACE,
            progress_color=THEME_ORANGE,
            button_color=THEME_TEXT,
            button_hover_color=THEME_ORANGE,
            command=self._on_zoom_move,
        )
        self._zoom_slider.grid(row=0, column=6, padx=(0, 6))
        self._zoom_slider.set(1.0)

        self._zoom_value_label = ctk.CTkLabel(
            ctrl_row,
            text="100%",
            width=46,
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=THEME_ORANGE,
            fg_color=THEME_ORANGE_SOFT,
            corner_radius=8,
            pady=2,
        )
        self._zoom_value_label.grid(row=0, column=7)

        # ── Right Sidebar (Inspector & Export) ────────────────────────
        right_col = ctk.CTkFrame(body, fg_color="transparent", width=310)
        right_col.grid(row=0, column=1, sticky="nsew")
        right_col.grid_columnconfigure(0, weight=1)
        right_col.grid_propagate(False)

        # 1. Clip Range Card
        clip_card = ctk.CTkFrame(
            right_col,
            fg_color=THEME_CARD,
            border_color=THEME_BORDER,
            border_width=1,
            corner_radius=18,
        )
        clip_card.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        clip_card.grid_columnconfigure((0, 1), weight=1)

        clip_hdr = ctk.CTkFrame(clip_card, fg_color="transparent")
        clip_hdr.grid(row=0, column=0, columnspan=2, sticky="ew", padx=14, pady=(12, 8))
        clip_hdr.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            clip_hdr,
            text="Clip Range",
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color=THEME_TEXT,
        ).grid(row=0, column=0, sticky="w")

        self._duration_pill = ctk.CTkLabel(
            clip_hdr,
            text="0.00 s",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=THEME_EMERALD,
            fg_color=THEME_EMERALD_SOFT,
            corner_radius=10,
            padx=10,
            pady=3,
        )
        self._duration_pill.grid(row=0, column=1, sticky="e")

        start_tile = ctk.CTkFrame(clip_card, fg_color=THEME_SURFACE, corner_radius=12)
        start_tile.grid(row=1, column=0, sticky="ew", padx=(14, 5), pady=(0, 14))
        ctk.CTkLabel(
            start_tile,
            text="START",
            font=ctk.CTkFont(size=10, weight="bold"),
            text_color=THEME_TEXT_DIM,
        ).pack(anchor="w", padx=10, pady=(8, 0))
        self._start_val_label = ctk.CTkLabel(
            start_tile,
            text="0.00 s",
            font=ctk.CTkFont(size=17, weight="bold"),
            text_color=THEME_TEXT,
        )
        self._start_val_label.pack(anchor="w", padx=10, pady=(0, 8))

        end_tile = ctk.CTkFrame(clip_card, fg_color=THEME_SURFACE, corner_radius=12)
        end_tile.grid(row=1, column=1, sticky="ew", padx=(5, 14), pady=(0, 14))
        ctk.CTkLabel(
            end_tile,
            text="END",
            font=ctk.CTkFont(size=10, weight="bold"),
            text_color=THEME_TEXT_DIM,
        ).pack(anchor="w", padx=10, pady=(8, 0))
        self._end_val_label = ctk.CTkLabel(
            end_tile,
            text="0.00 s",
            font=ctk.CTkFont(size=17, weight="bold"),
            text_color=THEME_TEXT,
        )
        self._end_val_label.pack(anchor="w", padx=10, pady=(0, 8))

        # 2. Export Settings Card (warm ember accent border)
        export_card = ctk.CTkFrame(
            right_col,
            fg_color=THEME_CARD_WARM,
            border_color=THEME_BORDER_WARM,
            border_width=1,
            corner_radius=18,
        )
        export_card.grid(row=1, column=0, sticky="ew", pady=(0, 10))
        export_card.grid_columnconfigure(0, weight=1)

        exp_hdr = ctk.CTkFrame(export_card, fg_color="transparent")
        exp_hdr.grid(row=0, column=0, sticky="ew", padx=14, pady=(12, 8))
        exp_hdr.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            exp_hdr,
            text="Export Settings",
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color=THEME_TEXT,
        ).grid(row=0, column=0, sticky="w")

        ctk.CTkLabel(
            exp_hdr,
            text="≤ 10 MB",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=THEME_ORANGE,
            fg_color=THEME_ORANGE_SOFT,
            corner_radius=10,
            padx=8,
            pady=2,
        ).grid(row=0, column=1, sticky="e")

        # Max Size row
        size_row = ctk.CTkFrame(export_card, fg_color="transparent")
        size_row.grid(row=1, column=0, sticky="ew", padx=14, pady=(2, 8))
        size_row.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            size_row,
            text="Max Size (MB)",
            font=ctk.CTkFont(size=12),
            text_color=THEME_TEXT_MUTED,
        ).grid(row=0, column=0, sticky="w")

        self._max_size_entry = ctk.CTkEntry(
            size_row,
            width=84,
            height=32,
            corner_radius=10,
            fg_color=THEME_INPUT,
            border_color=THEME_BORDER,
            text_color=THEME_TEXT,
            justify="center",
            font=ctk.CTkFont(size=13, weight="bold"),
        )
        self._max_size_entry.insert(0, str(DEFAULT_MAX_SIZE_MB))
        self._max_size_entry.grid(row=0, column=1, sticky="e")

        # Output file box
        out_box = ctk.CTkFrame(
            export_card,
            fg_color=THEME_INPUT,
            border_color=THEME_BORDER,
            border_width=1,
            corner_radius=12,
        )
        out_box.grid(row=2, column=0, sticky="ew", padx=14, pady=(0, 10))
        out_box.grid_columnconfigure(0, weight=1)

        self._output_label = ctk.CTkLabel(
            out_box,
            text="No output file selected",
            anchor="w",
            font=ctk.CTkFont(size=12),
            text_color=THEME_TEXT_DIM,
        )
        self._output_label.grid(row=0, column=0, sticky="ew", padx=10, pady=8)

        # Action buttons (warm taupe Choose + vibrant orange Generate)
        self._output_button = ctk.CTkButton(
            export_card,
            text="Choose Output File...",
            height=34,
            corner_radius=12,
            fg_color=THEME_TAUPE,
            hover_color=THEME_TAUPE_HOVER,
            text_color=THEME_TEXT,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._on_choose_output,
        )
        self._output_button.grid(row=3, column=0, sticky="ew", padx=14, pady=(0, 8))

        self._generate_button = ctk.CTkButton(
            export_card,
            text="Generate Discord GIF",
            height=42,
            corner_radius=14,
            fg_color=THEME_ORANGE,
            hover_color=THEME_ORANGE_HOVER,
            text_color="#FFFFFF",
            text_color_disabled=THEME_TEXT_DIM,
            font=ctk.CTkFont(size=14, weight="bold"),
            command=self._on_generate,
            state="disabled",
        )
        self._generate_button.grid(row=4, column=0, sticky="ew", padx=14, pady=(0, 14))

        # 3. Auto Quality Presets Card (bottom-right list)
        presets_card = ctk.CTkFrame(
            right_col,
            fg_color=THEME_CARD,
            border_color=THEME_BORDER,
            border_width=1,
            corner_radius=18,
        )
        presets_card.grid(row=2, column=0, sticky="nsew")
        presets_card.grid_columnconfigure(0, weight=1)

        pr_hdr = ctk.CTkFrame(presets_card, fg_color="transparent")
        pr_hdr.grid(row=0, column=0, sticky="ew", padx=14, pady=(12, 6))
        pr_hdr.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            pr_hdr,
            text="Quality Solver",
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color=THEME_TEXT,
        ).grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(
            pr_hdr,
            text="Auto-fit",
            font=ctk.CTkFont(size=11),
            text_color=THEME_TEXT_DIM,
        ).grid(row=0, column=1, sticky="e")

        for idx, (width, fps, colors) in enumerate(QUALITY_PRESETS):
            row_frame = ctk.CTkFrame(
                presets_card,
                fg_color=THEME_SURFACE,
                corner_radius=10,
                border_width=1,
                border_color=THEME_SURFACE,
            )
            row_frame.grid(
                row=idx + 1,
                column=0,
                sticky="ew",
                padx=14,
                pady=(0, 12 if idx == len(QUALITY_PRESETS) - 1 else 6),
            )
            row_frame.grid_columnconfigure(0, weight=1)

            left_lbl = ctk.CTkLabel(
                row_frame,
                text=f"Preset {idx + 1}  ·  {width}px @ {fps} fps",
                font=ctk.CTkFont(size=11, weight="bold"),
                text_color=THEME_TEXT_MUTED,
                anchor="w",
            )
            left_lbl.grid(row=0, column=0, sticky="w", padx=10, pady=6)

            right_lbl = ctk.CTkLabel(
                row_frame,
                text=f"{colors}c",
                font=ctk.CTkFont(size=11, weight="bold"),
                text_color=THEME_TEXT_DIM,
            )
            right_lbl.grid(row=0, column=1, sticky="e", padx=10, pady=6)
            self._preset_rows.append((row_frame, left_lbl, right_lbl))

        # ── Bottom Status Bar ─────────────────────────────────────────
        status_bar = ctk.CTkFrame(
            self,
            fg_color=THEME_CARD,
            border_color=THEME_BORDER,
            border_width=1,
            corner_radius=12,
        )
        status_bar.grid(row=2, column=0, sticky="ew", padx=16, pady=(10, 14))
        status_bar.grid_columnconfigure(1, weight=1)

        self._status_dot = ctk.CTkLabel(
            status_bar,
            text="●",
            font=ctk.CTkFont(size=12),
            text_color=THEME_EMERALD,
            width=18,
        )
        self._status_dot.grid(row=0, column=0, padx=(12, 4), pady=7)

        self._status_label = ctk.CTkLabel(
            status_bar,
            text="Ready. Paste a YouTube URL to begin.",
            anchor="w",
            font=ctk.CTkFont(size=12),
            text_color=THEME_TEXT_MUTED,
        )
        self._status_label.grid(row=0, column=1, sticky="ew", padx=(0, 12), pady=7)

    def _set_status(self, message: str, *, tone: str = "neutral") -> None:
        """Replace the status-bar text and indicator tone (main thread only)."""
        dot_color = {
            "neutral": THEME_TEXT_DIM,
            "busy": THEME_ORANGE,
            "ok": THEME_EMERALD,
            "error": THEME_ERROR,
        }.get(tone, THEME_TEXT_DIM)
        text_color = THEME_ERROR if tone == "error" else THEME_TEXT_MUTED
        if tone == "ok":
            text_color = THEME_TEXT
        self._status_dot.configure(text_color=dot_color)
        self._status_label.configure(text=message, text_color=text_color)

    def _highlight_preset(self, active_index: int | None) -> None:
        """Highlight the winning quality preset row in emerald, or reset all."""
        for idx, (frame, left_lbl, right_lbl) in enumerate(self._preset_rows):
            if active_index is not None and idx == active_index:
                frame.configure(
                    fg_color=THEME_EMERALD_SOFT, border_color=THEME_EMERALD
                )
                left_lbl.configure(text_color=THEME_TEXT)
                right_lbl.configure(text_color=THEME_EMERALD)
            else:
                frame.configure(fg_color=THEME_SURFACE, border_color=THEME_SURFACE)
                left_lbl.configure(text_color=THEME_TEXT_MUTED)
                right_lbl.configure(text_color=THEME_TEXT_DIM)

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
                self.after(
                    0, lambda e=exc: self._set_status(f"Preview error: {e}", tone="error")
                )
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
                f"Start ({t:.2f} s) must be before End ({self._end_sec:.2f} s).",
                tone="error",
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
                f"End ({t:.2f} s) must be after Start ({self._start_sec:.2f} s).",
                tone="error",
            )
            return
        self._end_sec = t
        self._refresh_clip_label()

    def _refresh_clip_label(self) -> None:
        """Update the Start / End / Duration tiles."""
        duration = max(0.0, self._end_sec - self._start_sec)
        self._start_val_label.configure(text=f"{self._start_sec:.2f} s")
        self._end_val_label.configure(text=f"{self._end_sec:.2f} s")
        self._duration_pill.configure(text=f"{duration:.2f} s")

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
            self._set_status(
                "Busy; wait for the current operation to finish.", tone="busy"
            )
            return
        url = self._url_entry.get().strip()
        if not url:
            self._set_status("Enter a YouTube URL first.", tone="error")
            return
        self._busy = True
        self._highlight_preset(None)
        self._load_button.configure(state="disabled")
        self._generate_button.configure(state="disabled")
        self._set_status(f"Downloading {url} ...", tone="busy")
        threading.Thread(
            target=self._download_worker, args=(url,), daemon=True, name="download"
        ).start()

    def _download_worker(self, url: str) -> None:
        """Fetch metadata + MP4 and open the previewer; off the GUI thread."""
        def on_progress(pct: float) -> None:
            self.after(
                0,
                lambda p=pct: self._set_status(
                    f"Downloading... {p:.0f}%", tone="busy"
                ),
            )

        try:
            info = fetch_video_info(url)
            path = download_mp4(
                url, Path(self._tempdir.name), progress_cb=on_progress
            )
            width, height, fps, duration = self._previewer.open(path)
            info.local_path = path
        except (InvalidURLError, DownloadError) as exc:
            self.after(
                0,
                lambda e=exc: self._finish_background(
                    f"Download failed: {e}", tone="error"
                ),
            )
            return
        except Exception as exc:  # e.g. previewer could not open the file
            self.after(
                0,
                lambda e=exc: self._finish_background(
                    f"Could not open video: {e}", tone="error"
                ),
            )
            return
        self.after(
            0, self._on_video_loaded, info, width, height, fps, duration
        )

    def _on_video_loaded(
        self, info: VideoInfo, width: int, height: int, fps: float, duration: float
    ) -> None:
        """Main-thread reaction to a finished download: reset clip state."""
        old_path = self._video_info.local_path if self._video_info else None
        if old_path is not None and old_path != info.local_path:
            old_path.unlink(missing_ok=True)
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
        self._meta_pill.configure(
            text=f"{width}×{height} · {fps:.1f} fps",
            text_color=THEME_EMERALD,
            fg_color=THEME_EMERALD_SOFT,
        )

        self._ensure_frame_worker()
        self._target_sec = 0.0
        self._frame_event.set()  # request frame 0.0 from the worker

        self._finish_background(
            f"Loaded: {info.title} ({width}×{height}, {fps:.1f} fps, "
            f"{duration:.1f} s)",
            tone="ok",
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
            display = self._output_path.name
            if len(display) > 32:
                display = f"...{display[-29:]}"
            self._output_label.configure(text=display, text_color=THEME_TEXT)

    # ------------------------------------------------------------------
    # Encoding (ffmpeg worker)
    # ------------------------------------------------------------------

    def _on_generate(self) -> None:
        """Validate all inputs, then run the encoder on a worker thread."""
        if self._video_info is None or self._video_info.local_path is None:
            self._set_status("Load a video first.", tone="error")
            return
        if self._busy:
            self._set_status(
                "Busy; wait for the current operation to finish.", tone="busy"
            )
            return
        try:
            max_mb = float(self._max_size_entry.get().strip())
        except ValueError:
            self._set_status("Max Size must be a number, e.g. 7.8", tone="error")
            return
        if not 0.0 < max_mb <= MAX_SIZE_MB_LIMIT:
            self._set_status(
                f"Max Size must be between 0 and {MAX_SIZE_MB_LIMIT} MB",
                tone="error",
            )
            return
        if self._end_sec <= self._start_sec:
            self._set_status(
                "End must be after Start; set the clip markers.", tone="error"
            )
            return
        if self._output_path is None:
            self._set_status("Choose an output file first.", tone="error")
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
            self._set_status(f"Invalid clip/crop settings: {exc}", tone="error")
            return

        self._busy = True
        self._highlight_preset(None)
        self._load_button.configure(state="disabled")
        self._generate_button.configure(state="disabled")
        self._set_status("Encoding...", tone="busy")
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
            self.after(
                0,
                lambda p=pct: self._set_status(f"Encoding... {p:.0f}%", tone="busy"),
            )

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
            self.after(
                0,
                lambda e=exc: self._finish_background(
                    f"GIF too large: {e}", tone="error"
                ),
            )
            return
        except Exception as exc:
            self.after(
                0,
                lambda e=exc: self._finish_background(
                    f"Encoding failed: {e}", tone="error"
                ),
            )
            return
        size_mb = result.final_size_bytes / MB
        self.after(
            0,
            lambda r=result, s=size_mb: (
                self._highlight_preset(r.preset_index),
                self._finish_background(
                    f"Done: {r.output_path} "
                    f"({s:.2f} MB, {r.width}px @ {r.fps} fps, "
                    f"preset {r.preset_index + 1})",
                    tone="ok",
                ),
            ),
        )

    def _finish_background(self, message: str, *, tone: str = "neutral") -> None:
        """Main-thread completion handler for download/encode workers."""
        self._busy = False
        self._load_button.configure(state="normal")
        self._generate_button.configure(
            state="normal" if self._video_info is not None else "disabled"
        )
        self._set_status(message, tone=tone)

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
