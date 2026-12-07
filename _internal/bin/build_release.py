#!/usr/bin/env python3
"""
Builds clean, OS-specific ALDET release folders and archives:
  - release/ALDET_v<ver>_<stage>_Linux/   (+ .tar.gz with executable +x permissions)
  - release/ALDET_v<ver>_<stage>_Windows/ (+ .zip with ALDET.exe and CRLF .bat launchers)
ALDET.exe is cross-compiled with MinGW-w64 (x86_64-w64-mingw32-gcc / -windres).
Without MinGW the .exe is skipped with a warning, unless ALDET_REQUIRE_EXE=1 (set in CI).
Excludes all personal API keys (.env), user articles, personal prompts, results, logs, and caches.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import tarfile
import zipfile
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
SRC_DIR = ROOT_DIR / "_internal" / "src"
sys.path.insert(0, str(SRC_DIR))

import launcher  # noqa: E402


def _write_clean_env_text(src: Path, dst: Path, newline: str) -> None:
    text = src.read_text(encoding="utf-8").replace("\r\n", "\n")
    if newline == "\r\n":
        text = text.replace("\n", "\r\n")
    dst.write_bytes(text.encode("utf-8"))


def _populate_common_tree(dest: Path) -> None:
    if dest.exists():
        shutil.rmtree(dest)
    for rel in (
        "Projects",
        "_internal/templates",
        "_internal/assets",
        "_internal/bin",
        "_internal/src",
        "_internal/state",
        "_internal/generated_scripts",
        "_internal/logs",
    ):
        (dest / rel).mkdir(parents=True, exist_ok=True)

    for keep_dir in (
        "Projects",
        "_internal/state",
        "_internal/generated_scripts",
        "_internal/logs",
    ):
        (dest / keep_dir / ".gitkeep").write_text("", encoding="utf-8")

    for fname in ("README.md", ".env.example", ".gitignore", "LICENSE"):
        src_f = ROOT_DIR / fname
        if src_f.exists():
            shutil.copy2(src_f, dest / fname)

    for guide_name in (
        "prompt_data_extraction_guide.docx",
        "prompt_data_extraction_guide.txt",
        "prompt_data_extraction_guide.config.json",
    ):
        gp = ROOT_DIR / "_internal" / "templates" / guide_name
        if gp.exists():
            shutil.copy2(gp, dest / "_internal" / "templates" / guide_name)

    for internal_f in ("DO_NOT_EDIT.txt", "requirements.txt"):
        shutil.copy2(ROOT_DIR / "_internal" / internal_f, dest / "_internal" / internal_f)

    for asset in (ROOT_DIR / "_internal" / "assets").iterdir():
        if asset.is_file():
            shutil.copy2(asset, dest / "_internal" / "assets" / asset.name)

    for pyf in SRC_DIR.glob("*.py"):
        shutil.copy2(pyf, dest / "_internal" / "src" / pyf.name)


def build_linux_release(release_root: Path, tag: str) -> Path:
    dest = release_root / f"ALDET_{tag}_Linux"
    _populate_common_tree(dest)

    desktop_dst = dest / "ALDET.desktop"
    _write_clean_env_text(ROOT_DIR / "ALDET.desktop", desktop_dst, "\n")
    desktop_dst.chmod(0o755)

    sh_dst = dest / "_internal" / "bin" / "START_ALDET.sh"
    _write_clean_env_text(ROOT_DIR / "_internal" / "bin" / "START_ALDET.sh", sh_dst, "\n")
    sh_dst.chmod(0o755)

    tar_path = release_root / f"ALDET_{tag}_Linux.tar.gz"
    with tarfile.open(tar_path, "w:gz") as tf:
        tf.add(dest, arcname=dest.name)
    return tar_path


WIN_LAUNCHER_DIR = ROOT_DIR / "_internal" / "bin" / "windows_launcher"
MINGW_PREFIX = os.environ.get("MINGW_PREFIX", "x86_64-w64-mingw32-")


def build_windows_exe(out_exe: Path, version: str, stage: str = "") -> bool:
    """Cross-compiles the ALDET.exe launcher (icon + version info). Returns False if MinGW is missing."""
    gcc = shutil.which(f"{MINGW_PREFIX}gcc")
    windres = shutil.which(f"{MINGW_PREFIX}windres")
    if not gcc or not windres:
        msg = f"MinGW-w64 ({MINGW_PREFIX}gcc / {MINGW_PREFIX}windres) not found: ALDET.exe not built."
        if os.environ.get("ALDET_REQUIRE_EXE") == "1":
            raise SystemExit(f"[Error] {msg}")
        print(f"[Warning] {msg} Install it with: sudo apt install mingw-w64")
        return False

    parts = (version.split(".") + ["0", "0", "0", "0"])[:4]
    comma = ",".join(str(int(p)) if p.isdigit() else "0" for p in parts)
    label = f"v{version} \\u00b7 {stage}" if stage else f"v{version}"
    with tempfile.TemporaryDirectory() as tmp:
        res_obj = Path(tmp) / "aldet_res.o"
        subprocess.run(
            [
                windres,
                f"-DALDET_VERSION_COMMA={comma}",
                f'-DALDET_VERSION_STR=\\"{version}\\"',
                "aldet_launcher.rc",
                "-O", "coff",
                "-o", str(res_obj),
            ],
            cwd=WIN_LAUNCHER_DIR,
            check=True,
        )
        subprocess.run(
            [
                gcc, "-O2", "-s", "-Wall", "-municode", "-mwindows",
                f'-DALDET_VERSION_LABEL=L"{label}"',
                "-o", str(out_exe),
                str(WIN_LAUNCHER_DIR / "aldet_launcher.c"),
                str(res_obj),
                "-lgdi32", "-luser32", "-lshell32",
            ],
            check=True,
        )
    return True


def build_windows_release(release_root: Path, tag: str) -> Path:
    dest = release_root / f"ALDET_{tag}_Windows"
    _populate_common_tree(dest)

    _write_clean_env_text(ROOT_DIR / "ALDET.bat", dest / "ALDET.bat", "\r\n")
    _write_clean_env_text(
        ROOT_DIR / "_internal" / "bin" / "START_ALDET.bat",
        dest / "_internal" / "bin" / "START_ALDET.bat",
        "\r\n",
    )
    build_windows_exe(dest / "ALDET.exe", launcher.APP_VERSION_NUMBER, launcher.APP_RELEASE_STAGE)

    zip_path = release_root / f"ALDET_{tag}_Windows.zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for fpath in sorted(dest.rglob("*")):
            if fpath.is_file():
                zf.write(fpath, arcname=str(Path(dest.name) / fpath.relative_to(dest)))
    return zip_path


def main() -> None:
    tag = f"v{launcher.APP_VERSION_NUMBER}_{launcher.APP_RELEASE_STAGE}"
    release_root = ROOT_DIR / "release"
    release_root.mkdir(parents=True, exist_ok=True)

    linux_tar = build_linux_release(release_root, tag)
    win_zip = build_windows_release(release_root, tag)
    print(f"Linux release ready  : {linux_tar}")
    print(f"Windows release ready: {win_zip}")


if __name__ == "__main__":
    main()
