"""Isolated draggable 1:1 crop widget for the frame preview.

The widget owns a fixed 640x360 dark ``tk.Canvas`` that letterboxes
preview frames (aspect preserved, centered) and draws a draggable
square crop overlay: a 2px outline plus a 3x3 rule-of-thirds grid,
strictly clamped inside the rendered image bounds.

Crop state lives here as the overlay's canvas position plus a zoom
scale; :meth:`CropCanvas.get_normalized_crop` converts that into the
normalized ``(x, y, scale)`` triple ``ClipConfig`` expects, so raw
canvas pixels never leak into the data model (AGENTS.md section 5).

Tkinter GC rule: the displayed ``ImageTk.PhotoImage`` is stored on
``self._photo_ref`` for the lifetime of the widget, or the garbage
collector will blank the canvas.
"""

from __future__ import annotations

import tkinter as tk
from collections.abc import Callable
from typing import Any

import customtkinter as ctk
from PIL import Image, ImageTk

# Crop-widget geometry and palette (warm obsidian + emerald/ember theme).
CANVAS_W = 640
CANVAS_H = 360
MIN_CROP_SCALE = 0.25
MAX_CROP_SCALE = 1.0
OUTLINE_WIDTH = 2
CORNER_LEN = 12
CORNER_WIDTH = 3
BG_COLOR = "#0E0A08"
OUTLINE_COLOR = "#34D399"
CORNER_COLOR = "#F97316"
GRID_COLOR = "#78685E"
PLACEHOLDER_COLOR = "#78685E"

# Receives the current (crop_x_norm, crop_y_norm, crop_scale) triple.
CropChangeCallback = Callable[[float, float, float], None]


def _clamp(value: float, low: float, high: float) -> float:
    """Clamp ``value`` into ``[low, high]``."""
    return max(low, min(value, high))


class CropCanvas(ctk.CTkFrame):
    """A dark letterboxed preview canvas with a draggable 1:1 crop box."""

    def __init__(
        self,
        master: Any = None,
        on_crop_change: CropChangeCallback | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(master, fg_color=BG_COLOR, **kwargs)
        self._on_crop_change = on_crop_change

        # Frame/letterbox state (canvas coordinates, floats).
        self._photo_ref: ImageTk.PhotoImage | None = None
        self._has_frame = False
        self._img_x0 = 0.0
        self._img_y0 = 0.0
        self._disp_w = 0.0
        self._disp_h = 0.0

        # Crop state: overlay top-left in canvas coords + zoom scale.
        self._scale = 1.0
        self._box_x = 0.0
        self._box_y = 0.0
        self._drag_offset: tuple[float, float] | None = None

        self._canvas = tk.Canvas(
            self,
            width=CANVAS_W,
            height=CANVAS_H,
            highlightthickness=0,
            bd=0,
            bg=BG_COLOR,
        )
        self._canvas.pack(padx=0, pady=0)
        self._canvas.bind("<Button-1>", self._on_press)
        self._canvas.bind("<B1-Motion>", self._on_drag)
        self._canvas.bind("<ButtonRelease-1>", self._on_release)
        self._draw_placeholder()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def set_frame(self, image: Image.Image) -> None:
        """Display ``image`` letterboxed and re-place the crop overlay.

        The user's normalized crop position is preserved across frames
        (source dimensions do not change between frames of one video).
        """
        img_w, img_h = image.size
        if img_w <= 0 or img_h <= 0:
            return

        norm = self.get_normalized_crop()
        fit = min(CANVAS_W / img_w, CANVAS_H / img_h)
        self._disp_w = img_w * fit
        self._disp_h = img_h * fit
        self._img_x0 = (CANVAS_W - self._disp_w) / 2.0
        self._img_y0 = (CANVAS_H - self._disp_h) / 2.0

        self._canvas.delete("all")
        # GC protection: keep the only reference to the PhotoImage alive.
        self._photo_ref = ImageTk.PhotoImage(image)
        self._canvas.create_image(
            self._img_x0,
            self._img_y0,
            anchor="nw",
            image=self._photo_ref,
            tags=("frame",),
        )
        self._has_frame = True
        self._apply_normalized(*norm)
        self._redraw_crop_box()

    def set_crop_scale(self, scale: float) -> None:
        """Set the crop zoom (``[0.25, 1.0]``), keeping the box centered."""
        scale = _clamp(float(scale), MIN_CROP_SCALE, MAX_CROP_SCALE)
        if not self._has_frame:
            self._scale = scale
            return
        center_x = self._box_x + self._box_side() / 2.0
        center_y = self._box_y + self._box_side() / 2.0
        self._scale = scale
        side = self._box_side()
        self._box_x, self._box_y = self._clamp_box(
            center_x - side / 2.0, center_y - side / 2.0, side
        )
        self._redraw_crop_box()
        self._fire_change()

    def get_normalized_crop(self) -> tuple[float, float, float]:
        """Return ``(crop_x_norm, crop_y_norm, crop_scale)`` for ClipConfig.

        With no frame loaded yet, returns the neutral centered crop.
        """
        if not self._has_frame:
            return (0.5, 0.5, self._scale)
        side = self._box_side()
        denom_x = self._disp_w - side
        denom_y = self._disp_h - side
        x_norm = (
            (self._box_x - self._img_x0) / denom_x if denom_x > 1e-9 else 0.5
        )
        y_norm = (
            (self._box_y - self._img_y0) / denom_y if denom_y > 1e-9 else 0.5
        )
        scale = side / min(self._disp_w, self._disp_h)
        return (
            _clamp(x_norm, 0.0, 1.0),
            _clamp(y_norm, 0.0, 1.0),
            _clamp(scale, MIN_CROP_SCALE, MAX_CROP_SCALE),
        )

    # ------------------------------------------------------------------
    # Crop-box geometry
    # ------------------------------------------------------------------

    def _box_side(self) -> float:
        """Displayed crop side in canvas pixels for the current scale.

        Uniform letterbox scaling maps the source's shortest edge onto
        the displayed shortest edge, so ``scale * min(disp)`` matches
        ``compute_crop_rect``'s source-pixel side exactly.
        """
        return self._scale * min(self._disp_w, self._disp_h)

    def _clamp_box(
        self, x: float, y: float, side: float
    ) -> tuple[float, float]:
        """Clamp the overlay's top-left so it stays inside image bounds."""
        max_x = self._img_x0 + max(0.0, self._disp_w - side)
        max_y = self._img_y0 + max(0.0, self._disp_h - side)
        return (
            max(self._img_x0, min(x, max_x)),
            max(self._img_y0, min(y, max_y)),
        )

    def _apply_normalized(
        self, x_norm: float, y_norm: float, scale: float
    ) -> None:
        """Position the overlay from a normalized crop triple."""
        self._scale = _clamp(float(scale), MIN_CROP_SCALE, MAX_CROP_SCALE)
        side = self._box_side()
        x = self._img_x0 + _clamp(x_norm, 0.0, 1.0) * max(
            0.0, self._disp_w - side
        )
        y = self._img_y0 + _clamp(y_norm, 0.0, 1.0) * max(
            0.0, self._disp_h - side
        )
        self._box_x, self._box_y = self._clamp_box(x, y, side)

    # ------------------------------------------------------------------
    # Drawing
    # ------------------------------------------------------------------

    def _draw_placeholder(self) -> None:
        """Show a hint on the empty canvas before any frame is loaded."""
        self._canvas.delete("all")
        cx, cy = CANVAS_W / 2.0, CANVAS_H / 2.0
        self._canvas.create_rectangle(
            cx - 110,
            cy - 44,
            cx + 110,
            cy + 44,
            outline="#2E221B",
            width=1,
            dash=(4, 4),
            tags=("placeholder",),
        )
        self._canvas.create_text(
            cx,
            cy - 10,
            text="No Video Loaded",
            fill="#FAF5F0",
            font=("Sans", 13, "bold"),
            tags=("placeholder",),
        )
        self._canvas.create_text(
            cx,
            cy + 14,
            text="Paste a YouTube URL above to preview & crop",
            fill=PLACEHOLDER_COLOR,
            font=("Sans", 10),
            tags=("placeholder",),
        )

    def _redraw_crop_box(self) -> None:
        """Redraw the 2px outline, 3x3 grid, and corner accents."""
        self._canvas.delete("crop")
        if not self._has_frame:
            return
        side = self._box_side()
        x0, y0 = self._box_x, self._box_y
        x1, y1 = x0 + side, y0 + side
        for frac in (1.0 / 3.0, 2.0 / 3.0):
            gx = x0 + side * frac
            gy = y0 + side * frac
            self._canvas.create_line(
                gx, y0, gx, y1, fill=GRID_COLOR, dash=(3, 3), tags=("crop",)
            )
            self._canvas.create_line(
                x0, gy, x1, gy, fill=GRID_COLOR, dash=(3, 3), tags=("crop",)
            )
        self._canvas.create_rectangle(
            x0, y0, x1, y1,
            outline=OUTLINE_COLOR,
            width=OUTLINE_WIDTH,
            tags=("crop",),
        )
        arm = min(CORNER_LEN, side / 4.0)
        corners = (
            (x0, y0 + arm, x0, y0, x0 + arm, y0),
            (x1 - arm, y0, x1, y0, x1, y0 + arm),
            (x0, y1 - arm, x0, y1, x0 + arm, y1),
            (x1 - arm, y1, x1, y1, x1, y1 - arm),
        )
        for pts in corners:
            self._canvas.create_line(
                *pts,
                fill=CORNER_COLOR,
                width=CORNER_WIDTH,
                tags=("crop",),
            )

    def _fire_change(self) -> None:
        """Notify the GUI that the crop changed (if a callback was given)."""
        if self._on_crop_change is not None:
            self._on_crop_change(*self.get_normalized_crop())

    # ------------------------------------------------------------------
    # Mouse handling
    # ------------------------------------------------------------------

    def _on_press(self, event: tk.Event[tk.Canvas]) -> None:
        """Begin a drag only when the press lands inside the crop box."""
        self._drag_offset = None
        if not self._has_frame:
            return
        side = self._box_side()
        if (
            self._box_x <= event.x <= self._box_x + side
            and self._box_y <= event.y <= self._box_y + side
        ):
            self._drag_offset = (event.x - self._box_x, event.y - self._box_y)

    def _on_drag(self, event: tk.Event[tk.Canvas]) -> None:
        """Move the crop box with the pointer, clamped to image bounds."""
        if self._drag_offset is None:
            return
        side = self._box_side()
        x = event.x - self._drag_offset[0]
        y = event.y - self._drag_offset[1]
        new_x, new_y = self._clamp_box(x, y, side)
        if (new_x, new_y) != (self._box_x, self._box_y):
            self._box_x, self._box_y = new_x, new_y
            self._redraw_crop_box()
            self._fire_change()

    def _on_release(self, event: tk.Event[tk.Canvas]) -> None:
        """End the drag."""
        self._drag_offset = None
