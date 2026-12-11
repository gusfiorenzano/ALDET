#!/bin/bash
# ALDET from source on Linux (end users: download the ALDET program from the Releases page).
# The first run creates a private Python environment (.venv) with _internal/requirements.txt.
# Set ALDET_PYTHON=/path/to/python3 to choose the Python that creates it (3.10 or newer).
#
# The system Python is preferred over a conda/Anaconda one: a venv made from conda's Python
# loads conda's own graphics libraries (libGL, libxcb, libxkbcommon, libstdc++) into Qt 6,
# and the window crashes with "Segmentation fault" before it opens.
set -e
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

is_conda_python() {  # true when the interpreter lives in a conda environment (it has conda-meta/)
    local prefix
    prefix="$("$1" -c 'import sys; print(sys.base_prefix)' 2>/dev/null)" || return 1
    [ -d "$prefix/conda-meta" ]
}

usable_python() {
    "$1" -c 'import sys, ensurepip, venv; sys.exit(sys.version_info < (3, 10))' 2>/dev/null
}

pick_python() {
    if [ -n "$ALDET_PYTHON" ]; then
        echo "$ALDET_PYTHON"
        return
    fi
    local cand
    for cand in /usr/bin/python3 /usr/local/bin/python3 "$(command -v python3 || true)"; do
        if [ -n "$cand" ] && [ -x "$cand" ] && usable_python "$cand" && ! is_conda_python "$cand"; then
            echo "$cand"
            return
        fi
    done
    command -v python3 || echo python3
}

# A .venv built from conda's Python (an older ALDET did that) crashes Qt: rebuild it once
# when a non-conda Python is available.
if [ -f .venv/.aldet_ready ] && [ -z "$ALDET_PYTHON" ] && is_conda_python .venv/bin/python; then
    PY="$(pick_python)"
    if ! is_conda_python "$PY"; then
        echo "[ALDET] The Python environment was built from conda's Python, which crashes the window. Rebuilding it with $PY..."
        rm -f .venv/.aldet_ready
    fi
fi

if [ ! -f .venv/.aldet_ready ]; then
    PY="$(pick_python)"
    if ! "$PY" -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then
        echo "[ALDET] Python 3.10 or newer is required (e.g. sudo apt install python3 python3-venv)." >&2
        exit 1
    fi
    if ! "$PY" -c 'import ensurepip, venv' 2>/dev/null; then
        echo "[ALDET] Python's venv module is missing. Install it first:" >&2
        echo "        Debian/Ubuntu/Mint: sudo apt install python3-venv   Fedora: sudo dnf install python3" >&2
        echo "        openSUSE: sudo zypper install python3   Arch: sudo pacman -S python" >&2
        exit 1
    fi
    if is_conda_python "$PY"; then
        echo "[ALDET] Warning: only a conda Python was found ($PY). If the window does not open" >&2
        echo "        (Segmentation fault), install the system Python: sudo apt install python3 python3-venv" >&2
    fi
    echo "[ALDET] First-time setup: creating .venv with $PY and installing components..."
    rm -rf .venv
    "$PY" -m venv .venv
    .venv/bin/python -m pip install --upgrade pip
    .venv/bin/python -m pip install -r _internal/requirements.txt
    touch .venv/.aldet_ready
fi

exec .venv/bin/python _internal/src/gui_app.py "$@"
