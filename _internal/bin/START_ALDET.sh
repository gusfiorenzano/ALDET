#!/bin/bash

# ============================================================================
#  ALDET — Academic Literature Data Extractor (Linux Launcher)
#  Launches the Native Graphical Interface (PySide6-Essentials, no terminal)
# ============================================================================

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DIR="$(cd "$SCRIPT_DIR/../.." && pwd)"
cd "$DIR" || exit 1

# 1. Safely parse KEY=VALUE pairs from .env without executing shell code
if [ -f ".env" ]; then
    while IFS= read -r line || [ -n "$line" ]; do
        case "$line" in
            ""|\#*) continue ;;
        esac
        key="${line%%=*}"
        val="${line#*=}"
        key="$(printf '%s' "$key" | tr -d '[:space:]')"
        if [[ "$key" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]]; then
            val="${val%\"}"
            val="${val#\"}"
            val="${val%\'}"
            val="${val#\'}"
            export "$key=$val"
        fi
    done < ".env"
fi

# 2. Check if first-time environment setup is needed
NEED_SETUP=0
if [ ! -x ".venv/bin/python3" ]; then
    NEED_SETUP=1
elif ! .venv/bin/python3 -c "import PySide6.QtWidgets" >/dev/null 2>&1; then
    NEED_SETUP=1
fi

if [ "$NEED_SETUP" -eq 1 ]; then
    if [ ! -t 0 ]; then
        if command -v x-terminal-emulator >/dev/null 2>&1; then
            x-terminal-emulator -e "$0" "$@"
            exit 0
        elif command -v gnome-terminal >/dev/null 2>&1; then
            gnome-terminal -- "$0" "$@"
            exit 0
        elif command -v konsole >/dev/null 2>&1; then
            konsole -e "$0" "$@"
            exit 0
        fi
    fi
    echo ""
    echo "  ALDET — First-Time Setup"
    echo "  Creating local Python environment (.venv) and installing GUI & AI libraries..."
    echo ""
    if [ ! -d ".venv" ]; then
        python3 -m venv .venv || {
            echo "  [Error] Install venv support with: sudo apt install python3-venv"
            read -r -p "  Press Enter to close..."
            exit 1
        }
    fi
    .venv/bin/python3 -m pip install --upgrade pip || {
        echo "  [Error] Failed to upgrade pip."
        read -r -p "  Press Enter to close..."
        exit 1
    }
    .venv/bin/python3 -m pip install -r _internal/requirements.txt || {
        echo "  [Error] Failed to install required packages from _internal/requirements.txt."
        read -r -p "  Press Enter to close..."
        exit 1
    }
fi

# 3. Verify graphical interface can load (no terminal fallback)
if ! .venv/bin/python3 -c "import PySide6.QtWidgets" >/dev/null 2>&1; then
    ERR_MSG="ALDET Graphical Interface (PySide6-Essentials) could not be loaded. Run '.venv/bin/python3 -m pip install -r _internal/requirements.txt' and check system Qt/X11/Wayland libraries."
    echo "  [Error] $ERR_MSG" >&2
    if command -v zenity >/dev/null 2>&1; then
        zenity --error --title="ALDET Startup Error" --text="$ERR_MSG" 2>/dev/null || true
    elif command -v notify-send >/dev/null 2>&1; then
        notify-send "ALDET Startup Error" "$ERR_MSG" 2>/dev/null || true
    fi
    exit 1
fi

# 4. Register ALDET icon in user hicolor theme so XFCE/GNOME/KDE panels & .desktop show logo
ICON_BASE="${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor"
if [ -f "_internal/assets/aldet_icon.png" ] && [ -n "$HOME" ]; then
    mkdir -p "$ICON_BASE/256x256/apps" "$ICON_BASE/64x64/apps" "$ICON_BASE/32x32/apps" 2>/dev/null || true
    cp -f "_internal/assets/aldet_icon.png" "$ICON_BASE/256x256/apps/aldet.png" 2>/dev/null || true
    cp -f "_internal/assets/aldet_icon_64.png" "$ICON_BASE/64x64/apps/aldet.png" 2>/dev/null || true
    cp -f "_internal/assets/aldet_icon_32.png" "$ICON_BASE/32x32/apps/aldet.png" 2>/dev/null || true
fi

# 5. Launch Graphical App
exec .venv/bin/python3 _internal/src/gui_app.py "$@"
