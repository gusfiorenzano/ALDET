#!/bin/bash
# ALDET from source on Linux (end users: download the ALDET program from the Releases page).
# The first run creates a private Python environment (.venv) with _internal/requirements.txt.
# Set ALDET_PYTHON=/path/to/python3 to choose the Python that creates it (3.10 or newer).
set -e
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

if [ ! -f .venv/.aldet_ready ]; then
    PY="${ALDET_PYTHON:-python3}"
    if ! "$PY" -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then
        echo "[ALDET] Python 3.10 or newer is required (e.g. sudo apt install python3 python3-venv)." >&2
        exit 1
    fi
    echo "[ALDET] First-time setup: creating .venv and installing components..."
    "$PY" -m venv .venv
    .venv/bin/python -m pip install --upgrade pip
    .venv/bin/python -m pip install -r _internal/requirements.txt
    touch .venv/.aldet_ready
fi

exec .venv/bin/python _internal/src/gui_app.py "$@"
