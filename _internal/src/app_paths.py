"""
ALDET folder layout, for both ways of running it.

From source (git clone, ALDET.bat / _internal/bin/START_ALDET.sh):
    everything lives in the repository folder, as before.

Packaged single-file executable (ALDET.exe on Windows, ALDET on Linux, built by
PyInstaller from _internal/bin/aldet.spec):
    read-only files (assets, templates, code) are unpacked by the executable;
    the user's data (Projects/, .env, _internal/state, _internal/logs) lives in a
    data folder that survives updates: Documents/ALDET by default, or the folder
    next to the executable when it already holds ALDET data ("portable" use).
    Set ALDET_HOME to choose another data folder.

The executable also runs ALDET's helper scripts (the script generator and the
generated extraction scripts): see python_command() and aldet_app.py.
"""

import os
import sys
from pathlib import Path
from typing import List

FROZEN = bool(getattr(sys, "frozen", False))

# Flags understood by the packaged executable (handled in aldet_app.py)
RUN_SCRIPT_FLAG = "--aldet-run-script"
RUN_MODULE_FLAG = "--aldet-run-module"

SRC_DIR = Path(__file__).resolve().parent


def _windows_documents_dir() -> Path:
    try:
        import ctypes
        from ctypes import wintypes

        buf = ctypes.create_unicode_buffer(wintypes.MAX_PATH)
        # CSIDL_PERSONAL = 5 (Documents, follows OneDrive / folder redirection)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf) == 0 and buf.value:
            return Path(buf.value)
    except Exception:
        pass
    return Path.home() / "Documents"


def _documents_dir() -> Path:
    if sys.platform == "win32":
        return _windows_documents_dir()
    try:
        import subprocess

        out = subprocess.run(
            ["xdg-user-dir", "DOCUMENTS"], capture_output=True, text=True, timeout=3, check=False
        ).stdout.strip()
        if out and Path(out).is_dir() and Path(out) != Path.home():
            return Path(out)
    except Exception:
        pass
    docs = Path.home() / "Documents"
    return docs if docs.is_dir() else Path.home()


def _frozen_data_dir() -> Path:
    override = os.environ.get("ALDET_HOME", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    exe_dir = Path(sys.executable).resolve().parent
    if (exe_dir / "Projects").is_dir() or (exe_dir / ".env").is_file():
        return exe_dir  # portable: data already sits next to the executable
    return _documents_dir() / "ALDET"


if FROZEN:
    RESOURCE_DIR = Path(getattr(sys, "_MEIPASS", SRC_DIR.parent.parent)) / "_internal"
    BASE_DIR = _frozen_data_dir()
    try:
        BASE_DIR.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
else:
    RESOURCE_DIR = SRC_DIR.parent
    BASE_DIR = RESOURCE_DIR.parent

# Writable ALDET folder (state, logs). From source it is the same _internal folder.
INTERNAL_DIR = BASE_DIR / "_internal"
ASSETS_DIR = RESOURCE_DIR / "assets"
TEMPLATES_DIR = RESOURCE_DIR / "templates"


def python_command(script: Path, *args: str) -> List[str]:
    """Command line that runs a Python script (unbuffered output) with ALDET's interpreter."""
    if FROZEN:
        return [sys.executable, RUN_SCRIPT_FLAG, str(script), *args]
    return [sys.executable, "-u", str(script), *args]


def module_command(module: str, *args: str) -> List[str]:
    """Command line that runs one of ALDET's own modules (e.g. generate_extractor) as a script."""
    if FROZEN:
        return [sys.executable, RUN_MODULE_FLAG, module, *args]
    return [sys.executable, "-u", str(SRC_DIR / f"{module}.py"), *args]
