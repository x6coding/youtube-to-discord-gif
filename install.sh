#!/usr/bin/env bash
set -euo pipefail

APP_NAME="discord-gif-maker"
DISPLAY_NAME="YouTube to Discord GIF"
REPO_TARBALL="https://github.com/x6coding/youtube-to-discord-gif/archive/refs/heads/master.tar.gz"

DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
INSTALL_DIR="$DATA_HOME/$APP_NAME"
VENV_DIR="$INSTALL_DIR/venv"
BIN_DIR="$HOME/.local/bin"
BIN_PATH="$BIN_DIR/$APP_NAME"
APP_DIR="$DATA_HOME/applications"
DESKTOP_FILE="$APP_DIR/$APP_NAME.desktop"

MODE="install"
SOURCE_SPEC="$REPO_TARBALL"

for arg in "$@"; do
    case "$arg" in
        --uninstall)
            MODE="uninstall"
            ;;
        --local)
            SOURCE_SPEC="."
            ;;
        -h|--help)
            cat <<EOF
Usage: install.sh [OPTIONS]

Options:
  --local       Install from the current directory instead of GitHub
  --uninstall   Remove $DISPLAY_NAME and its desktop entry
  -h, --help    Show this help message
EOF
            exit 0
            ;;
        *)
            echo "Error: unknown option '$arg'" >&2
            exit 1
            ;;
    esac
done

refresh_desktop_db() {
    if command -v update-desktop-database >/dev/null 2>&1; then
        update-desktop-database "$APP_DIR" >/dev/null 2>&1 || true
    fi
}

if [[ "$MODE" == "uninstall" ]]; then
    echo "Removing $DISPLAY_NAME..."
    rm -rf "$INSTALL_DIR"
    rm -f "$BIN_PATH" "$DESKTOP_FILE"
    refresh_desktop_db
    echo "Uninstalled $DISPLAY_NAME."
    exit 0
fi

find_python() {
    local candidate
    for candidate in python3 python3.14 python3.13 python3.12; do
        if command -v "$candidate" >/dev/null 2>&1; then
            if "$candidate" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)' 2>/dev/null; then
                echo "$candidate"
                return 0
            fi
        fi
    done
    return 1
}

echo "Checking requirements..."

if ! PYTHON="$(find_python)"; then
    echo "Error: Python 3.12 or newer is required." >&2
    exit 1
fi

MISSING_APT=()
MISSING_DNF=()
MISSING_PACMAN=()

if ! command -v ffmpeg >/dev/null 2>&1 || ! command -v ffprobe >/dev/null 2>&1; then
    MISSING_APT+=(ffmpeg)
    MISSING_DNF+=(ffmpeg)
    MISSING_PACMAN+=(ffmpeg)
fi

if ! "$PYTHON" -c 'import tkinter' >/dev/null 2>&1; then
    MISSING_APT+=(python3-tk)
    MISSING_DNF+=(python3-tkinter)
    MISSING_PACMAN+=(tk)
fi

if ! "$PYTHON" -c 'import venv, ensurepip' >/dev/null 2>&1; then
    MISSING_APT+=(python3-venv)
fi

if (( ${#MISSING_APT[@]} > 0 )); then
    echo "Error: missing system dependencies." >&2
    echo "Install them first, then re-run this installer:" >&2
    echo "  Debian/Ubuntu: sudo apt install ${MISSING_APT[*]}" >&2
    if (( ${#MISSING_DNF[@]} > 0 )); then
        echo "  Fedora:        sudo dnf install ${MISSING_DNF[*]}" >&2
    fi
    if (( ${#MISSING_PACMAN[@]} > 0 )); then
        echo "  Arch:          sudo pacman -S ${MISSING_PACMAN[*]}" >&2
    fi
    exit 1
fi

echo "Installing $DISPLAY_NAME into $INSTALL_DIR..."
mkdir -p "$INSTALL_DIR" "$BIN_DIR" "$APP_DIR"

if [[ ! -d "$VENV_DIR" ]]; then
    "$PYTHON" -m venv "$VENV_DIR"
fi

"$VENV_DIR/bin/pip" install --quiet --upgrade pip
"$VENV_DIR/bin/pip" install --quiet --upgrade "$SOURCE_SPEC"

ln -sf "$VENV_DIR/bin/$APP_NAME" "$BIN_PATH"

cat > "$DESKTOP_FILE" <<EOF
[Desktop Entry]
Type=Application
Name=$DISPLAY_NAME
Comment=Download YouTube clips and encode animated GIFs for Discord
Exec=$BIN_PATH
Icon=video-x-generic
Terminal=false
Categories=AudioVideo;Video;Utility;
EOF

refresh_desktop_db

echo ""
echo "Installed $DISPLAY_NAME!"
echo "  App launcher: $DISPLAY_NAME (in your applications menu)"
echo "  Command:      $APP_NAME"

if [[ ":$PATH:" != *":$BIN_DIR:"* ]]; then
    echo ""
    echo "Note: $BIN_DIR is not on your PATH yet."
    echo "Run it directly with: $BIN_PATH"
    echo "Or add this to your ~/.bashrc or ~/.zshrc:"
    echo "  export PATH=\"\$HOME/.local/bin:\$PATH\""
fi
