"""
ALDET folder layout, for both ways of running it.

From source (git clone, ALDET.bat / _internal/bin/START_ALDET.sh):
    everything lives in the repository folder.

Packaged single-file executable (ALDET.exe on Windows, ALDET on Linux, built by
PyInstaller from _internal/bin/aldet.spec):
    read-only files (assets, templates, code) are unpacked by the executable;
    the user's data (Projects/, .env, _internal/state, _internal/logs) lives in an
    ALDET data folder the user chooses on first start (location_dialog.py). The
    choice is remembered per user (location_file()); the suggested folder is an
    "ALDET" folder next to the executable. If the remembered folder no longer
    exists, ALDET asks again. ALDET_HOME overrides the choice.

The executable also runs the generated extraction scripts: see python_command() and aldet_app.py.
"""

import os
import sys
from pathlib import Path
from typing import List, Optional

FROZEN = bool(getattr(sys, "frozen", False))

# Flags understood by the packaged executable (handled in aldet_app.py)
RUN_SCRIPT_FLAG = "--aldet-run-script"

SRC_DIR = Path(__file__).resolve().parent


def location_file() -> Path:
    """Per-user file remembering the chosen ALDET data folder."""
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
        return base / "ALDET" / "data_folder.txt"
    base = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))
    return base / "aldet" / "data_folder.txt"


def default_data_dir() -> Path:
    """Suggested data folder: an 'ALDET' folder next to the executable (or that folder itself)."""
    exe = Path(sys.executable).resolve()
    if exe.parent.name.lower() == "aldet":
        return exe.parent
    # A Linux program file may itself be called "ALDET": the folder then gets another name.
    return exe.parent / ("ALDET" if exe.name != "ALDET" else "ALDET Data")


def saved_data_dir() -> Optional[Path]:
    try:
        text = location_file().read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return Path(text) if text else None


def save_data_dir(path: Path) -> None:
    """Creates the data folder and remembers it for the next starts (raises OSError if not writable)."""
    path = Path(path).expanduser().resolve()
    path.mkdir(parents=True, exist_ok=True)
    probe = path / ".aldet_write_test"
    probe.write_text("ok", encoding="utf-8")
    probe.unlink()
    loc = location_file()
    loc.parent.mkdir(parents=True, exist_ok=True)
    loc.write_text(str(path), encoding="utf-8")


def set_data_dir(path: Path) -> None:
    """Points BASE_DIR / INTERNAL_DIR at a data folder (before launcher & co. are imported)."""
    global BASE_DIR, INTERNAL_DIR
    BASE_DIR = Path(path).expanduser().resolve()
    INTERNAL_DIR = BASE_DIR / "_internal"


if FROZEN:
    RESOURCE_DIR = Path(sys._MEIPASS) / "_internal"
    _override = os.environ.get("ALDET_HOME", "").strip()
    _saved = saved_data_dir()
    # A remembered folder that was deleted or moved (or is on a drive that is not connected) is not
    # recreated silently: ALDET asks again, and says which folder it could not find.
    MISSING_SAVED_DIR = _saved if (_saved is not None and not _override and not _saved.expanduser().is_dir()) else None
    _chosen = Path(_override) if _override else (_saved if MISSING_SAVED_DIR is None else None)
    # No folder chosen yet: aldet_app.py asks before the interface starts.
    DATA_DIR_CHOSEN = _chosen is not None
    BASE_DIR = (_chosen or default_data_dir()).expanduser().resolve()
else:
    RESOURCE_DIR = SRC_DIR.parent
    MISSING_SAVED_DIR = None
    DATA_DIR_CHOSEN = True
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


def close_boot_splash() -> None:
    """Closes the bootloader's loading screen (see aldet.spec), if this run has one."""
    try:
        import pyi_splash  # only present in a frozen build with a splash screen

        if pyi_splash.is_alive():
            pyi_splash.close()
    except Exception:
        pass


def boot_splash_text(text: str) -> None:
    try:
        import pyi_splash

        if pyi_splash.is_alive():
            pyi_splash.update_text(text)
    except Exception:
        pass
