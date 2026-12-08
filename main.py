"""Entry point: pre-flight ffmpeg/ffprobe check, then launch the GUI.

AGENTS.md section 3: main.py owns the startup pre-flight. The check
runs before any GUI import so a missing system binary produces a
plain-English console error instead of a Tk error dialog, and the GUI
module itself stays import-safe on machines without ffmpeg.
"""

from __future__ import annotations

import shutil
import sys

REQUIRED_BINARIES = ("ffmpeg", "ffprobe")

MISSING_MESSAGE = (
    "Error: missing required binary/binaries: {names}.\n"
    "Install ffmpeg (e.g. 'sudo apt install ffmpeg' or "
    "'brew install ffmpeg') and retry."
)


def find_missing_binaries() -> list[str]:
    """Return the required system binaries not found on PATH."""
    return [name for name in REQUIRED_BINARIES if shutil.which(name) is None]


def main() -> int:
    """Pre-flight check, then run the CustomTkinter main loop."""
    missing = find_missing_binaries()
    if missing:
        print(
            MISSING_MESSAGE.format(names=", ".join(missing)),
            file=sys.stderr,
        )
        return 1

    import customtkinter as ctk

    from src.gui import DiscordGifApp

    ctk.set_appearance_mode("dark")
    ctk.set_default_color_theme("dark-blue")
    app = DiscordGifApp()
    app.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
