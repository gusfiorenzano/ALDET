"""
Entry point of the packaged ALDET executable (see _internal/bin/aldet.spec).

    ALDET                                       opens the graphical interface
    ALDET --aldet-run-script <file.py> [args]   runs a generated extraction script
    ALDET --aldet-self-test                     imports every bundled component; exit code 0 = OK

The packaged executable has no separate Python interpreter, so the interface starts
the extraction scripts by running the executable again with one of these flags.
"""

import os
import runpy
import sys
from pathlib import Path

import app_paths

SELF_TEST_FLAG = "--aldet-self-test"
SELF_TEST_MODULES = (
    "PySide6.QtCore",
    "PySide6.QtGui",
    "PySide6.QtWidgets",
    "PySide6.QtNetwork",
    "openpyxl",
    "requests",
    "pypdf",
    "google.genai",
    "launcher",
    "gui_app",
    "generate_extractor",
    "extractor.engine",
    "location_dialog",
)


def _attach_std_streams() -> None:
    """A windowed Windows executable starts with no sys.stdout/stderr; attach the pipes
    the interface handed over so a helper script's output reaches the progress console."""
    if sys.platform == "win32":
        try:
            import ctypes
            import msvcrt

            kernel32 = ctypes.windll.kernel32
            kernel32.GetStdHandle.restype = ctypes.c_void_p
            for std_id, name, flags, mode in (
                (-11, "stdout", os.O_WRONLY, "w"),
                (-12, "stderr", os.O_WRONLY, "w"),
                (-10, "stdin", os.O_RDONLY, "r"),
            ):
                if getattr(sys, name) is not None:
                    continue
                handle = kernel32.GetStdHandle(std_id)
                if not handle or handle == ctypes.c_void_p(-1).value:
                    continue
                try:
                    fd = msvcrt.open_osfhandle(handle, flags)
                    stream = open(fd, mode, encoding="utf-8", errors="replace", buffering=1)
                    setattr(sys, name, stream)
                    setattr(sys, f"__{name}__", stream)
                except OSError:
                    pass
        except Exception:
            pass
    for name, mode in (("stdout", "w"), ("stderr", "w"), ("stdin", "r")):
        stream = getattr(sys, name)
        if stream is None:
            setattr(sys, name, open(os.devnull, mode))
        elif name != "stdin":
            try:
                stream.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
            except Exception:
                pass


def _self_test() -> int:
    import importlib
    import tempfile

    app_paths.set_data_dir(Path(tempfile.mkdtemp(prefix="aldet-self-test-")))  # never touch real data

    failed = []
    for name in SELF_TEST_MODULES:
        try:
            importlib.import_module(name)
        except Exception as exc:  # noqa: BLE001 - report every broken component
            failed.append(f"{name}: {exc!r}")
    for path in (app_paths.ASSETS_DIR / "aldet_icon.png", app_paths.TEMPLATES_DIR):
        if not path.exists():
            failed.append(f"missing bundled file: {path}")
    for line in failed:
        print(f"[self-test] FAILED {line}")
    print("[self-test] OK" if not failed else f"[self-test] {len(failed)} problem(s)")
    return 1 if failed else 0


def _register_linux_desktop_entry() -> None:
    """Linux: adds ALDET (with its icon) to the applications menu, pointing at this executable.

    A Linux executable carries no icon of its own: the file manager draws it. The
    executable also gets a custom icon, which Nautilus, Nemo and Caja show (Thunar and
    Dolphin have no per-file icons: there ALDET has its icon in the applications menu)."""
    if not (app_paths.FROZEN and sys.platform.startswith("linux")):
        return
    import shutil

    try:
        data_home = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))
        for src, size in (("aldet_icon.png", "256x256"), ("aldet_icon_64.png", "64x64"), ("aldet_icon_32.png", "32x32")):
            source = app_paths.ASSETS_DIR / src
            target = data_home / "icons" / "hicolor" / size / "apps" / "aldet.png"
            if source.exists() and (not target.exists() or target.stat().st_size != source.stat().st_size):
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)
        exe_path = Path(sys.executable).resolve()
        exe = str(exe_path).replace('"', '\\"')
        icon_file = data_home / "icons" / "hicolor" / "256x256" / "apps" / "aldet.png"

        entry = (
            "[Desktop Entry]\n"
            "Version=1.0\n"
            "Type=Application\n"
            "Name=ALDET\n"
            "GenericName=Academic Literature Data Extractor\n"
            "Comment=AI-powered Excel & CSV synthesis from research articles\n"
            f'Exec="{exe}"\n'
            "Icon=aldet\n"
            "StartupWMClass=aldet\n"
            "Terminal=false\n"
            "Categories=Science;Education;Office;\n"
            "StartupNotify=true\n"
        )
        desktop_file = data_home / "applications" / "aldet.desktop"
        if not desktop_file.exists() or desktop_file.read_text(encoding="utf-8") != entry:
            desktop_file.parent.mkdir(parents=True, exist_ok=True)
            desktop_file.write_text(entry, encoding="utf-8")
        _set_linux_file_icon(exe_path, icon_file)
    except Exception:
        pass  # a menu entry is a convenience: never block the app


def _set_linux_file_icon(exe_path: Path, icon_file: Path) -> None:
    """Custom icon on the executable file (GIO metadata, read by Nautilus, Nemo and Caja)."""
    import shutil
    import subprocess

    gio = shutil.which("gio", path="/usr/bin:/bin") or shutil.which("gio")
    if gio and icon_file.exists():
        subprocess.run(
            [gio, "set", str(exe_path), "metadata::custom-icon", icon_file.as_uri()],
            capture_output=True, timeout=10, check=False,
        )


def main() -> None:
    # Helper scripts re-run this executable: none of them should show the loading screen.
    os.environ["PYINSTALLER_SUPPRESS_SPLASH_SCREEN"] = "1"
    args = sys.argv[1:]
    if args and args[0] in (app_paths.RUN_SCRIPT_FLAG, SELF_TEST_FLAG):
        app_paths.close_boot_splash()
        _attach_std_streams()
        os.environ.setdefault("PYTHONUNBUFFERED", "1")
        if args[0] == SELF_TEST_FLAG:
            sys.exit(_self_test())
        if len(args) < 2:
            print(f"usage: {sys.argv[0]} {args[0]} <target> [args]", file=sys.stderr)
            sys.exit(2)
        target = args[1]
        sys.argv = [target] + args[2:]
        script_dir = os.path.dirname(os.path.abspath(target))
        if script_dir not in sys.path:
            sys.path.insert(0, script_dir)
        runpy.run_path(target, run_name="__main__")
        return

    if not app_paths.DATA_DIR_CHOSEN:
        from PySide6.QtWidgets import QApplication

        import location_dialog

        app = QApplication(sys.argv)
        app.setStyle("Fusion")
        app_paths.close_boot_splash()
        chosen = location_dialog.ask_data_dir(
            None, app_paths.BASE_DIR, first_start=True, missing=app_paths.MISSING_SAVED_DIR
        )
        if chosen is None:
            sys.exit(0)
        app_paths.set_data_dir(chosen)

    app_paths.boot_splash_text("Loading interface...")
    _register_linux_desktop_entry()
    import gui_app  # reads the data folder: only after it is chosen

    gui_app.main()


if __name__ == "__main__":
    main()
