"""
Safe file names for a project's Articles folder (standard library only).

Names copied from publishers often carry line breaks, colons, quotes, accents or
very long titles. They work on one system and break on another (Windows, zip,
cloud sync, the AI upload). normalize_filename() keeps only ASCII letters,
digits, ".", "-" and "_"; names that are already like that are left untouched.

The extraction progress (state_*.json -> processed_files, failed_*.json) is keyed
by file name, so apply_renames() rewrites those keys too: renamed articles are
not processed again. Spreadsheets in Results/ are left exactly as they are.
"""

import datetime
import json
import os
import re
import unicodedata
from pathlib import Path
from typing import Dict, List, Tuple

from projects import _WINDOWS_RESERVED, _write_json

MAX_STEM_CHARS = 150
_NOT_ALLOWED = re.compile(r"[^A-Za-z0-9._-]+")


def normalize_filename(name: str) -> str:
    """'Lignin: β-O-4\\nlinkages (2021).PDF' -> 'Lignin_-O-4_linkages_2021.pdf'."""
    stem, ext = os.path.splitext(name)
    if not re.fullmatch(r"\.[A-Za-z0-9]{1,6}", ext or ""):
        stem, ext = name, ""
    decomposed = unicodedata.normalize("NFKD", stem)
    stem = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    stem = _NOT_ALLOWED.sub("_", stem)
    stem = re.sub(r"_{2,}", "_", stem)
    stem = re.sub(r"\.{2,}", ".", stem).strip("._-")
    stem = stem[:MAX_STEM_CHARS].rstrip("._-")
    if not stem:
        stem = "file"
    if stem.upper() in _WINDOWS_RESERVED:
        stem += "_file"
    return stem + ext.lower()


def _is_candidate(path: Path) -> bool:
    return path.is_file() and not path.name.startswith(".") and not path.name.startswith("~$")


def plan_renames(folder: Path) -> List[Tuple[str, str]]:
    """(old, new) pairs for the files whose names would change. New names never collide."""
    if not folder.is_dir():
        return []
    files = sorted((p for p in folder.iterdir() if _is_candidate(p)), key=lambda p: p.name)
    unchanged = {p.name.lower() for p in files if normalize_filename(p.name) == p.name}
    taken = set(unchanged)
    # Names of other entries (folders, hidden files) must not be overwritten either.
    taken |= {p.name.lower() for p in folder.iterdir() if not _is_candidate(p)}
    pairs: List[Tuple[str, str]] = []
    for p in files:
        new = normalize_filename(p.name)
        if new == p.name:
            continue
        stem, ext = os.path.splitext(new)
        candidate, n = new, 2
        while candidate.lower() in taken:
            candidate = f"{stem}_{n}{ext}"
            n += 1
        taken.add(candidate.lower())
        pairs.append((p.name, candidate))
    return pairs


def _remap_keys(mapping: Dict[str, str], data: Dict) -> Tuple[Dict, int]:
    out, changed = {}, 0
    for key, value in data.items():
        if key in mapping:
            changed += 1
        out[mapping.get(key, key)] = value
    return out, changed


def apply_renames(project_dir: Path, pairs: List[Tuple[str, str]]) -> Dict[str, object]:
    """Renames the files in <project>/Articles and updates the saved progress.

    Returns {"renamed": [(old, new)], "errors": [(old, message)], "progress_entries": n, "log": path}.
    """
    project_dir = Path(project_dir)
    articles = project_dir / "Articles"
    state_dir = project_dir / "_internal" / "state"
    renamed: List[Tuple[str, str]] = []
    errors: List[Tuple[str, str]] = []
    for old, new in pairs:
        src, dst = articles / old, articles / new
        try:
            if dst.exists():
                raise FileExistsError(f"'{new}' already exists")
            os.replace(src, dst)
            renamed.append((old, new))
        except OSError as e:
            errors.append((old, str(e)))

    mapping = dict(renamed)
    entries = 0
    if mapping and state_dir.is_dir():
        for state_file in sorted(state_dir.glob("state_*.json")):
            try:
                data = json.loads(state_file.read_text(encoding="utf-8"))
            except Exception:
                continue
            if isinstance(data.get("processed_files"), dict):
                data["processed_files"], n = _remap_keys(mapping, data["processed_files"])
                if n:
                    _write_json(state_file, data)
                    entries += n
        for failed_file in sorted(state_dir.glob("failed_*.json")):
            try:
                data = json.loads(failed_file.read_text(encoding="utf-8"))
            except Exception:
                continue
            if isinstance(data, dict):
                data, n = _remap_keys(mapping, data)
                if n:
                    _write_json(failed_file, data)
                    entries += n

    log_path = None
    if renamed:
        stamp = datetime.datetime.now().strftime("%Y-%m-%d_%H%M%S")
        log_path = project_dir / "_internal" / "logs" / f"renamed_files_{stamp}.json"
        _write_json(log_path, {"renamed_at": datetime.datetime.now().replace(microsecond=0).isoformat(),
                               "folder": "Articles", "files": [{"old": o, "new": n} for o, n in renamed]})
    return {"renamed": renamed, "errors": errors, "progress_entries": entries, "log": log_path}
