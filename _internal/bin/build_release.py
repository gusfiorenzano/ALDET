#!/usr/bin/env python3
"""
Builds the single-file ALDET executable for the operating system it runs on:

    Windows -> release/ALDET_v<version>_<stage>_Windows.exe
    Linux   -> release/ALDET_v<version>_<stage>_Linux_x86_64.tar.gz  (holds ALDET/ALDET)

On Linux the program ships inside a .tar.gz because browsers drop the "executable"
permission of a downloaded file; a tar archive keeps it, so the extracted program
opens with a double-click. Its folder is named ALDET, which the app then also uses as
its data folder (see app_paths.default_data_dir).

PyInstaller cannot cross-compile, so GitHub Actions (.github/workflows/release.yml)
runs this once on Windows and once on Linux. To build locally:

    python -m pip install -r _internal/requirements-build.txt
    python _internal/bin/build_release.py

After building, the executable runs its own self-test (every bundled component must
import), and a .sha256 checksum is written next to it.
"""

import hashlib
import platform
import re
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
SPEC_FILE = ROOT_DIR / "_internal" / "bin" / "aldet.spec"
BUILD_DIR = ROOT_DIR / "build"
DIST_DIR = BUILD_DIR / "dist"
RELEASE_DIR = ROOT_DIR / "release"


def read_version() -> str:
    text = (ROOT_DIR / "_internal" / "src" / "launcher.py").read_text(encoding="utf-8")
    version = re.search(r'^APP_VERSION_NUMBER = "([^"]+)"', text, re.M).group(1)
    stage = re.search(r'^APP_RELEASE_STAGE = "([^"]+)"', text, re.M).group(1)
    return f"v{version}_{stage}"


def platform_suffix() -> str:
    if sys.platform == "win32":
        return "Windows.exe"
    if sys.platform.startswith("linux"):
        machine = platform.machine().lower()
        arch = {"amd64": "x86_64", "x86_64": "x86_64", "aarch64": "arm64", "arm64": "arm64"}.get(machine, machine)
        return f"Linux_{arch}"
    raise SystemExit(f"[Error] Unsupported build platform: {sys.platform}")


def write_linux_archive(built: Path, archive: Path) -> None:
    """Packs the executable as ALDET/ALDET, executable for everyone, with neutral ownership."""

    def normalize(info: tarfile.TarInfo) -> tarfile.TarInfo:
        info.uid = info.gid = 0
        info.uname = info.gname = ""
        info.mode = 0o755
        return info

    with tarfile.open(archive, "w:gz") as tar:
        folder = tarfile.TarInfo("ALDET")
        folder.type = tarfile.DIRTYPE
        folder.mtime = int(built.stat().st_mtime)
        tar.addfile(normalize(folder))
        tar.add(str(built), arcname="ALDET/ALDET", filter=normalize)


def main() -> None:
    subprocess.run(
        [
            sys.executable, "-m", "PyInstaller",
            "--noconfirm", "--clean",
            "--distpath", str(DIST_DIR),
            "--workpath", str(BUILD_DIR / "work"),
            str(SPEC_FILE),
        ],
        cwd=ROOT_DIR,
        check=True,
    )
    built = DIST_DIR / ("ALDET.exe" if sys.platform == "win32" else "ALDET")
    if not built.exists():
        raise SystemExit(f"[Error] PyInstaller did not produce {built}")

    print(f"[Self-test] {built} --aldet-self-test")
    test = subprocess.run([str(built), "--aldet-self-test"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600)
    print(test.stdout + test.stderr)
    if test.returncode != 0:
        raise SystemExit(f"[Error] Self-test failed (exit code {test.returncode}).")

    RELEASE_DIR.mkdir(parents=True, exist_ok=True)
    target = RELEASE_DIR / f"ALDET_{read_version()}_{platform_suffix()}"
    if sys.platform == "win32":
        shutil.copy2(built, target)
    else:
        target = target.with_name(target.name + ".tar.gz")
        write_linux_archive(built, target)
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    Path(f"{target}.sha256").write_text(f"{digest}  {target.name}\n", encoding="utf-8")
    size_mb = target.stat().st_size / (1024 * 1024)
    print(f"Release ready: {target} ({size_mb:.1f} MB)\nSHA-256: {digest}")


if __name__ == "__main__":
    main()
