# -*- mode: python ; coding: utf-8 -*-
"""
PyInstaller recipe for the single-file ALDET executable.

    Windows: dist/ALDET.exe        Linux: dist/ALDET

Build it with _internal/bin/build_release.py (or: pyinstaller _internal/bin/aldet.spec).
Entry point: _internal/src/aldet_app.py. Read-only files go to <bundle>/_internal/
(see app_paths.RESOURCE_DIR); user data never goes into the bundle.
"""

import re
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules, copy_metadata

ROOT = Path(SPECPATH).resolve().parent.parent  # noqa: F821 - SPECPATH is set by PyInstaller
SRC = ROOT / "_internal" / "src"
ASSETS = ROOT / "_internal" / "assets"
TEMPLATES = ROOT / "_internal" / "templates"
IS_WINDOWS = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"

_launcher_text = (SRC / "launcher.py").read_text(encoding="utf-8")
VERSION = re.search(r'^APP_VERSION_NUMBER = "([^"]+)"', _launcher_text, re.M).group(1)
STAGE = re.search(r'^APP_RELEASE_STAGE = "([^"]+)"', _launcher_text, re.M).group(1)

# ALDET's own modules, packages included (gui_app imports most; the generated extraction
# scripts import extractor.engine at run time, which PyInstaller cannot see).
own_modules = sorted(
    ".".join(p.relative_to(SRC).with_suffix("").parts).removesuffix(".__init__")
    for p in SRC.rglob("*.py")
    if p.stem != "aldet_app" and "__pycache__" not in p.parts
)

# Generated extraction scripts are written at run time, so PyInstaller cannot see what
# they import: bundle those packages (and the standard-library modules they use) here.
script_packages = ["openpyxl", "requests", "pypdf", "google.genai"]
script_stdlib = [
    "argparse", "ast", "base64", "csv", "ctypes", "datetime", "hashlib", "json", "math",
    "posixpath", "random", "shutil", "signal", "struct", "tempfile", "unicodedata",
    "urllib.parse", "xml.etree.ElementTree", "zipfile",
]
hiddenimports = own_modules + script_stdlib
for pkg in script_packages:
    hiddenimports += collect_submodules(pkg)

datas = [
    (str(ASSETS), "_internal/assets"),
    (str(TEMPLATES), "_internal/templates"),
]
# Package versions shown on ALDET's Requirements page (importlib.metadata).
for dist in ("PySide6-Essentials", "openpyxl", "requests", "pypdf", "pypdfium2", "google-genai"):
    datas += copy_metadata(dist)
# PDF viewer of the Review Audit screen: PDFium's shared library and its version files.
binaries = collect_dynamic_libs("pypdfium2_raw")
datas += collect_data_files("pypdfium2") + collect_data_files("pypdfium2_raw")
hiddenimports += collect_submodules("pypdfium2") + collect_submodules("pypdfium2_raw")

# Packages ALDET never uses. A build from a big environment (e.g. conda base) would
# otherwise pull them in through optional imports, making the executable much larger
# and slower to unpack at every start.
EXCLUDES = [
    "tkinter", "_tkinter", "pytest", "IPython", "ipykernel", "jupyter_client", "traitlets",
    "matplotlib", "numpy", "pandas", "scipy", "PIL", "qtpy", "jinja2", "pygments", "rich",
    "psutil", "chardet", "dateutil", "pytz", "sympy", "PyQt5", "PyQt6", "PySide2",
]

a = Analysis(  # noqa: F821
    [str(SRC / "aldet_app.py")],
    pathex=[str(SRC)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=EXCLUDES,
    noarchive=False,
)
pyz = PYZ(a.pure)  # noqa: F821

# Loading screen shown by the PyInstaller bootloader itself: a one-file executable
# first unpacks itself (several seconds on a cold start) before Python, and thus the
# Qt splash in gui_app, can run. aldet_app closes it once the Qt splash is up.
# Helper runs set PYINSTALLER_SUPPRESS_SPLASH_SCREEN so only the interface shows it.
splash = None
if not IS_MAC:
    splash = Splash(  # noqa: F821
        str(ASSETS / "aldet_splash.png"),
        binaries=a.binaries,
        datas=a.datas,
        text_pos=(36, 222),
        text_size=-12,
        text_color="#94A3B8",
        text_default="Unpacking ALDET...",
        minify_script=True,
        always_on_top=False,
    )
splash_parts = [splash, splash.binaries] if splash is not None else []

version_file = None
if IS_WINDOWS:
    nums = [int(n) if n.isdigit() else 0 for n in (VERSION.split(".") + ["0"] * 4)[:4]]
    version_file = Path(workpath) / "aldet_version_info.txt"  # noqa: F821 - set by PyInstaller
    version_file.parent.mkdir(parents=True, exist_ok=True)
    version_file.write_text(
        f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers={tuple(nums)}, prodvers={tuple(nums)}, mask=0x3f, flags=0x0,
                    OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('CompanyName', 'ALDET'),
      StringStruct('FileDescription', 'ALDET - Academic Literature Data Extractor'),
      StringStruct('FileVersion', '{VERSION}'),
      StringStruct('InternalName', 'ALDET'),
      StringStruct('LegalCopyright', 'MIT License'),
      StringStruct('OriginalFilename', 'ALDET.exe'),
      StringStruct('ProductName', 'ALDET'),
      StringStruct('ProductVersion', '{VERSION} {STAGE}')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
""",
        encoding="utf-8",
    )

exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    *splash_parts,
    a.binaries,
    a.datas,
    [],
    name="ALDET",
    debug=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    icon=str(ASSETS / "aldet_icon.ico") if IS_WINDOWS else None,
    version=str(version_file) if version_file else None,
)
