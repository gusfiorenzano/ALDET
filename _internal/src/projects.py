"""
ALDET Projects — keeps each research study in its own folder.

Layout (everything a study needs lives together, so it can be reopened,
copied or backed up as one folder):

    Projects/<Project Name>/
        project.json                  name, description, dates, archived flag
        Articles/                     input PDFs & supplements
        Prompts/                      extraction protocols (.docx/.txt/.config.json)
        Results/                      6-sheet Excel workbooks + CSV
        _internal/state/              resume checkpoints, failed files, AI settings, PDF cache
        _internal/generated_scripts/  auto-built extractors
        _internal/logs/               extraction run logs (history)

Shared by all projects (in the ALDET root): .env (API keys), _internal/state/app_state.json
(last opened project) and _internal/state/extractor_settings.json (default AI settings for new
projects).

Standard library only; launcher.py applies the active project's paths.
"""

import datetime
import json
import os
import re
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional

import app_paths

SRC_DIR = app_paths.SRC_DIR
INTERNAL_DIR = app_paths.INTERNAL_DIR  # writable: state & logs
ROOT_DIR = app_paths.BASE_DIR          # ALDET data folder
PROJECTS_DIR = ROOT_DIR / "Projects"
GLOBAL_STATE_DIR = INTERNAL_DIR / "state"
APP_STATE_FILE = GLOBAL_STATE_DIR / "app_state.json"
TEMPLATES_DIR = app_paths.TEMPLATES_DIR
PROJECT_FILE = "project.json"

DEFAULT_NEW_PROJECT_NAME = "My First Project"
MIGRATED_PROJECT_NAME = "My Research Project"

ARTICLE_EXTENSIONS = {
    ".pdf", ".docx", ".doc", ".xlsx", ".xls", ".csv", ".txt",
    ".png", ".jpg", ".jpeg", ".tif", ".tiff",
}
_INVALID_NAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)} | {f"LPT{i}" for i in range(1, 10)}


# ------------------------------------------------------------------ helpers

def _now_iso() -> str:
    return datetime.datetime.now().replace(microsecond=0).isoformat()


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _visible_files(folder: Path, patterns=("*",)) -> List[Path]:
    if not folder.exists():
        return []
    out: List[Path] = []
    for pat in patterns:
        for p in folder.glob(pat):
            if p.is_file() and not p.name.startswith(".") and not p.name.startswith("~$"):
                out.append(p)
    return out


def clean_project_name(name: str) -> str:
    """Display name: trimmed, single spaces, max 80 chars."""
    return re.sub(r"\s+", " ", (name or "").strip())[:80]


def folder_name_for(name: str) -> str:
    """Safe folder name on Windows, Linux and macOS (accents and spaces are kept)."""
    base = _INVALID_NAME_CHARS.sub("_", clean_project_name(name)).strip(" .")
    if not base:
        base = "Project"
    if base.upper() in _WINDOWS_RESERVED:
        base = f"{base}_project"
    return base[:64]


def _unique_folder(name: str, exclude: Optional[Path] = None) -> Path:
    base = folder_name_for(name)
    candidate = PROJECTS_DIR / base
    n = 2
    while candidate.exists() and (exclude is None or candidate.resolve() != exclude.resolve()):
        candidate = PROJECTS_DIR / f"{base} ({n})"
        n += 1
    return candidate


def name_in_use(name: str, exclude: Optional[Path] = None) -> bool:
    wanted = clean_project_name(name).casefold()
    for p in list_projects(include_archived=True):
        if exclude is not None and p["path"].resolve() == exclude.resolve():
            continue
        if p["name"].casefold() == wanted:
            return True
    return False


# ----------------------------------------------------------- project paths

def project_paths(project_dir: Path) -> Dict[str, Path]:
    internal = project_dir / "_internal"
    return {
        "root": project_dir,
        "articles": project_dir / "Articles",
        "prompts": project_dir / "Prompts",
        "results": project_dir / "Results",
        "state": internal / "state",
        "scripts": internal / "generated_scripts",
        "logs": internal / "logs",
    }


def ensure_project_dirs(project_dir: Path) -> None:
    for p in project_paths(project_dir).values():
        p.mkdir(parents=True, exist_ok=True)


def is_project_dir(path: Path) -> bool:
    return path.is_dir() and (path / PROJECT_FILE).is_file()


# -------------------------------------------------------------- metadata

def load_meta(project_dir: Path) -> Dict[str, Any]:
    meta = _read_json(project_dir / PROJECT_FILE, {})
    if not isinstance(meta, dict):
        meta = {}
    meta.setdefault("name", project_dir.name)
    meta.setdefault("description", "")
    meta.setdefault("created", "")
    meta.setdefault("updated", meta.get("created", ""))
    meta.setdefault("archived", False)
    meta.setdefault("needs_naming", False)
    return meta


def save_meta(project_dir: Path, meta: Dict[str, Any]) -> None:
    meta = dict(meta)
    meta["updated"] = _now_iso()
    meta["aldet_project_version"] = 1
    _write_json(project_dir / PROJECT_FILE, meta)


def touch_project(project_dir: Path) -> None:
    """Records that the project was opened now."""
    meta = load_meta(project_dir)
    meta["last_opened"] = _now_iso()
    _write_json(project_dir / PROJECT_FILE, meta)


def project_stats(project_dir: Path) -> Dict[str, Any]:
    paths = project_paths(project_dir)
    articles = [p for p in _visible_files(paths["articles"]) if p.suffix.lower() in ARTICLE_EXTENSIONS]
    prompts = _visible_files(paths["prompts"], ("*.docx",)) or _visible_files(paths["prompts"], ("*.txt",))
    prompts = [p for p in prompts if p.stem.lower() != "prompt_data_extraction_guide"]
    results = [p for p in _visible_files(paths["results"], ("*.xlsx",)) if not p.name.endswith(".tmp.xlsx")]

    last_run: Optional[float] = None
    for f in list(paths["state"].glob("state_*.json")) + results:
        try:
            m = f.stat().st_mtime
            last_run = m if last_run is None else max(last_run, m)
        except OSError:
            pass
    processed = 0
    for f in paths["state"].glob("state_*.json"):
        data = _read_json(f, {})
        if isinstance(data, dict):
            processed += len(data.get("processed_files", {}) or {})
    return {
        "articles": len(articles),
        "prompts": len(prompts),
        "results": len(results),
        "processed": processed,
        "last_activity": datetime.datetime.fromtimestamp(last_run) if last_run else None,
    }


def list_projects(include_archived: bool = False) -> List[Dict[str, Any]]:
    """Projects sorted by most recently opened first."""
    if not PROJECTS_DIR.exists():
        return []
    items: List[Dict[str, Any]] = []
    for d in PROJECTS_DIR.iterdir():
        if not is_project_dir(d):
            continue
        meta = load_meta(d)
        if meta.get("archived") and not include_archived:
            continue
        meta["path"] = d
        items.append(meta)
    items.sort(key=lambda m: (m.get("last_opened") or m.get("updated") or m.get("created") or ""), reverse=True)
    return items


def all_state_dirs() -> List[Path]:
    """State folders of every project (archived included) — for account-wide API usage totals."""
    out = []
    if PROJECTS_DIR.exists():
        for d in PROJECTS_DIR.iterdir():
            if is_project_dir(d):
                out.append(project_paths(d)["state"])
    return out


# -------------------------------------------------------- app-level state

def get_last_project() -> Optional[Path]:
    data = _read_json(APP_STATE_FILE, {})
    raw = data.get("last_project") if isinstance(data, dict) else None
    if raw:
        p = PROJECTS_DIR / raw
        if is_project_dir(p):
            return p
    return None


def set_last_project(project_dir: Path) -> None:
    data = _read_json(APP_STATE_FILE, {})
    if not isinstance(data, dict):
        data = {}
    data["last_project"] = project_dir.name
    _write_json(APP_STATE_FILE, data)


# ------------------------------------------------------------- operations

def _copy_starter_prompts(project_dir: Path) -> None:
    dst = project_paths(project_dir)["prompts"]
    if TEMPLATES_DIR.exists():
        for f in TEMPLATES_DIR.glob("prompt_data_extraction_guide.*"):
            if f.is_file() and not (dst / f.name).exists():
                shutil.copy2(f, dst / f.name)


def _copy_default_settings(project_dir: Path, source_settings: Optional[Path] = None) -> None:
    src = source_settings if source_settings and source_settings.exists() else GLOBAL_STATE_DIR / "extractor_settings.json"
    dst = project_paths(project_dir)["state"] / "extractor_settings.json"
    if src.exists() and not dst.exists():
        shutil.copy2(src, dst)


def create_project(name: str, description: str = "", copy_settings_from: Optional[Path] = None,
                   needs_naming: bool = False) -> Path:
    name = clean_project_name(name) or DEFAULT_NEW_PROJECT_NAME
    PROJECTS_DIR.mkdir(parents=True, exist_ok=True)
    project_dir = _unique_folder(name)
    ensure_project_dirs(project_dir)
    _copy_starter_prompts(project_dir)
    _copy_default_settings(project_dir, copy_settings_from)
    now = _now_iso()
    save_meta(project_dir, {
        "name": name,
        "description": (description or "").strip(),
        "created": now,
        "archived": False,
        "needs_naming": needs_naming,
    })
    return project_dir


def duplicate_project(src_dir: Path, new_name: str, include_articles: bool = False) -> Path:
    """New project with the same prompts and AI settings (and optionally articles) — no results or history."""
    src_meta = load_meta(src_dir)
    src = project_paths(src_dir)
    new_dir = create_project(
        new_name,
        description=src_meta.get("description", ""),
        copy_settings_from=src["state"] / "extractor_settings.json",
    )
    dst = project_paths(new_dir)
    for f in _visible_files(src["prompts"]):
        shutil.copy2(f, dst["prompts"] / f.name)
    if include_articles:
        for f in _visible_files(src["articles"]):
            shutil.copy2(f, dst["articles"] / f.name)
    meta = load_meta(new_dir)
    meta["duplicated_from"] = src_meta.get("name", src_dir.name)
    save_meta(new_dir, meta)
    return new_dir


def rename_project(project_dir: Path, new_name: str, description: Optional[str] = None) -> Path:
    """Renames the project (and its folder, when possible). Returns the project's (new) folder."""
    new_name = clean_project_name(new_name)
    if not new_name:
        raise ValueError("The project name cannot be empty.")
    meta = load_meta(project_dir)
    meta["name"] = new_name
    meta["needs_naming"] = False
    if description is not None:
        meta["description"] = description.strip()
    save_meta(project_dir, meta)

    target = _unique_folder(new_name, exclude=project_dir)
    if target.resolve() == project_dir.resolve():
        return project_dir
    was_last = get_last_project()
    try:
        os.replace(project_dir, target)
    except OSError:
        return project_dir  # a file inside is open elsewhere: keep the old folder name
    if was_last is not None and was_last.resolve() == project_dir.resolve():
        set_last_project(target)
    return target


def set_archived(project_dir: Path, archived: bool) -> None:
    meta = load_meta(project_dir)
    meta["archived"] = bool(archived)
    save_meta(project_dir, meta)


# -------------------------------------------------------------- migration

def _legacy_has_content() -> bool:
    if [p for p in _visible_files(ROOT_DIR / "Articles") if p.suffix.lower() in ARTICLE_EXTENSIONS]:
        return True
    if [p for p in _visible_files(ROOT_DIR / "Prompts") if not p.stem.startswith("prompt_data_extraction_guide")]:
        return True
    if _visible_files(ROOT_DIR / "Results"):
        return True
    return any(GLOBAL_STATE_DIR.glob("state_*.json"))


def _move_contents(src: Path, dst: Path) -> None:
    """Moves every entry of src into dst (never overwrites; clashes get a numbered name)."""
    if not src.exists():
        return
    dst.mkdir(parents=True, exist_ok=True)
    for entry in list(src.iterdir()):
        if entry.name == ".gitkeep":
            continue
        target = dst / entry.name
        n = 2
        while target.exists():
            target = dst / f"{entry.stem} ({n}){entry.suffix}"
            n += 1
        shutil.move(str(entry), str(target))


def _remove_if_empty(folder: Path) -> None:
    try:
        leftovers = [p for p in folder.iterdir() if p.name != ".gitkeep"]
        if not leftovers:
            for p in folder.iterdir():
                p.unlink()
            folder.rmdir()
    except OSError:
        pass


def migrate_legacy_workspace() -> Optional[Path]:
    """
    Moves a pre-projects workspace (root Articles/, Prompts/, Results/ and the per-prompt
    state in _internal/state/) into Projects/<name>/. Returns the new project, or None.
    Nothing is deleted: files are moved, and name clashes get a numbered name.
    """
    if not _legacy_has_content():
        return None
    project_dir = create_project(MIGRATED_PROJECT_NAME, needs_naming=True)
    paths = project_paths(project_dir)

    # The starter guide copies were just added; the user's own copies take precedence.
    for f in paths["prompts"].glob("prompt_data_extraction_guide.*"):
        if (ROOT_DIR / "Prompts" / f.name).exists():
            f.unlink()

    _move_contents(ROOT_DIR / "Articles", paths["articles"])
    _move_contents(ROOT_DIR / "Prompts", paths["prompts"])
    _move_contents(ROOT_DIR / "Results", paths["results"])
    _move_contents(INTERNAL_DIR / "generated_scripts", paths["scripts"])

    for pattern in ("state_*.json", "failed_*.json", "operational_prompt_en.txt", "failed_files.json"):
        for f in GLOBAL_STATE_DIR.glob(pattern):
            shutil.move(str(f), str(paths["state"] / f.name))
    cache = GLOBAL_STATE_DIR / ".pdf_cache"
    if cache.is_dir():
        _move_contents(cache, paths["state"] / ".pdf_cache")
        _remove_if_empty(cache)
    for f in (INTERNAL_DIR / "logs").glob("extraction_*.log"):
        shutil.move(str(f), str(paths["logs"] / f.name))

    settings = GLOBAL_STATE_DIR / "extractor_settings.json"
    if settings.exists():
        shutil.copy2(settings, paths["state"] / "extractor_settings.json")

    meta = load_meta(project_dir)
    meta["migrated_from_legacy"] = True
    save_meta(project_dir, meta)

    for folder in ("Articles", "Prompts", "Results"):
        _remove_if_empty(ROOT_DIR / folder)
    return project_dir


def ensure_active_project() -> Path:
    """Startup: migrates an old workspace if needed and returns the project to open."""
    PROJECTS_DIR.mkdir(parents=True, exist_ok=True)
    if not list_projects(include_archived=True):
        migrated = migrate_legacy_workspace()
        project = migrated or create_project(DEFAULT_NEW_PROJECT_NAME, needs_naming=True)
        set_last_project(project)
        return project
    last = get_last_project()
    if last is not None:
        return last
    active = list_projects(include_archived=False) or list_projects(include_archived=True)
    set_last_project(active[0]["path"])
    return active[0]["path"]
