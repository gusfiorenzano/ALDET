#!/bin/bash

# ============================================================================
#  ALDET — Academic Literature Data Extractor (Linux Launcher)
#  Started by ALDET.desktop. The real work (splash window, first-time setup,
#  repair, single instance) lives in _internal/src/linux_launcher.py.
# ============================================================================

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DIR="$(cd "$SCRIPT_DIR/../.." && pwd)"
cd "$DIR" || exit 1

# Pick the Python that creates and runs ALDET's environment. The system Python
# comes first: conda/pyenv builds can be incompatible with Qt (PySide6 crashes).
# Set ALDET_PYTHON=/path/to/python3 to choose another one.
python_ok() {
    [ -n "$1" ] && [ -x "$1" ] && "$1" -c 'import sys; sys.exit(0 if sys.version_info[:2] >= (3, 10) else 1)' >/dev/null 2>&1
}

PY=""
for candidate in "$ALDET_PYTHON" /usr/bin/python3 /usr/local/bin/python3 "$(command -v python3 2>/dev/null)"; do
    if python_ok "$candidate"; then
        PY="$candidate"
        break
    fi
done
# None is new enough: still start with any python3, so the launcher can explain.
[ -z "$PY" ] && PY="$(command -v python3 2>/dev/null)"

if [ -z "$PY" ]; then
    MSG="ALDET needs Python 3.10 or newer. Install it (e.g. 'sudo apt install python3 python3-venv') and open ALDET again."
    echo "[ALDET] $MSG" >&2
    if command -v zenity >/dev/null 2>&1; then
        zenity --error --title="ALDET" --width=420 --text="$MSG" 2>/dev/null
    elif command -v kdialog >/dev/null 2>&1; then
        kdialog --title "ALDET" --error "$MSG" 2>/dev/null
    elif command -v notify-send >/dev/null 2>&1; then
        notify-send "ALDET" "$MSG" 2>/dev/null
    fi
    exit 1
fi

exec "$PY" _internal/src/linux_launcher.py "$@"
