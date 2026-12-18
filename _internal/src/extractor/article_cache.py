"""
Cache of complete AI extractions per article + prompt (_internal/state/.article_cache).
"""

import datetime
import hashlib
import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from extractor import state
from extractor.util import _file_hash, _to_int


# ------------------------------------------------------------------------------
# Article read cache (per project, shared by every spreadsheet)
# ------------------------------------------------------------------------------
# What the AI extracted from an article is kept in the project's state folder, keyed by the
# exact bytes of the article and its supplements plus the extraction prompt. Any later
# extraction in the project (a new spreadsheet, a reset, another run of the same prompt) reuses
# it instead of asking the AI again. Only complete extractions are kept: a PARTIAL article is
# always extracted again.
ARTICLE_CACHE_DIR = Path("_internal/state/.article_cache")

ARTICLE_CACHE_VERSION = "v2"  # v2: record list first, completeness check, separate Evidence

def _article_cache_key(main_path: Path, supps: List[Path], system_prompt: str) -> Optional[str]:
    try:
        h = hashlib.sha256(ARTICLE_CACHE_VERSION.encode())
        h.update(hashlib.sha256(system_prompt.encode("utf-8", errors="ignore")).digest())
        if state.TABLES_AS_TEXT:
            h.update(b"|tables-as-text")  # turning the option on reads the articles again
        h.update(_file_hash(main_path).encode())
        for s in sorted(supps, key=lambda p: p.name):
            h.update(b"|" + _file_hash(s).encode())
        return h.hexdigest()
    except OSError:
        return None

def load_cached_article(main_path: Path, supps: List[Path], system_prompt: str) -> Optional[Tuple[Dict[str, Any], str]]:
    """(extraction, model used) saved for this article and prompt, or None."""
    if not state.USE_ARTICLE_CACHE:
        return None
    key = _article_cache_key(main_path, supps, system_prompt)
    if not key:
        return None
    try:
        data = json.loads((ARTICLE_CACHE_DIR / f"{key}.json").read_text(encoding="utf-8"))
        pdata = data.get("extraction")
        if isinstance(pdata, dict) and (pdata.get("Screening") or pdata.get("Database")):
            return pdata, str(data.get("model") or "")
    except (OSError, ValueError):
        pass
    return None

def save_cached_article(main_path: Path, supps: List[Path], system_prompt: str, pdata: Dict[str, Any], model_used: str) -> None:
    """Keeps a complete extraction for later runs; never stops the extraction if it cannot."""
    try:
        db = pdata.get("Database") or []
        identified = _to_int(pdata.get("_identified"))
        if (identified and len(db) < identified) or (pdata.get("_truncated") and not identified):
            return  # PARTIAL: not worth reusing
        key = _article_cache_key(main_path, supps, system_prompt)
        if not key:
            return
        ARTICLE_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        payload = {
            "file": main_path.name,
            "supplements": [s.name for s in supps],
            "model": model_used,
            "saved": datetime.datetime.now().isoformat(timespec="seconds"),
            "extraction": pdata,
        }
        target = ARTICLE_CACHE_DIR / f"{key}.json"
        tmp = target.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, default=str), encoding="utf-8")
        os.replace(tmp, target)
    except Exception:
        pass
