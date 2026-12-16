"""
Uploading files to the Gemini Files API and reusing uploads across runs (48 h).
"""

import datetime
import json
import os
import random
import shutil
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional

from extractor.util import _file_hash, _upload_key, sanitize_filename_for_upload
from extractor.config import SUPPORTED_EXTENSIONS
from extractor.documents import pdf_for_upload


def wait_for_file_active(client: Any, uploaded_file: Any, timeout_sec: float = 60.0) -> Any:
    start_t = time.time()
    current = uploaded_file
    while True:
        state_obj = getattr(current, "state", None)
        state_str = str(getattr(state_obj, "name", state_obj) or "").upper()
        if not state_str or "ACTIVE" in state_str:
            return current
        if "FAILED" in state_str:
            raise RuntimeError(f"File API processing failed for '{current.name}' (state={state_str}).")
        if time.time() - start_t > timeout_sec:
            return current
        time.sleep(2.0)
        current = client.files.get(name=current.name)

def upload_file_safely(client: Any, file_path: Path, max_retries: int = 4) -> Any:
    clean_upload_name = sanitize_filename_for_upload(file_path.name)
    mime_type = SUPPORTED_EXTENSIONS.get(file_path.suffix.lower(), 'application/octet-stream')
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_upload_file = Path(tmpdir) / clean_upload_name
        shutil.copy2(file_path, tmp_upload_file)
        for attempt in range(max_retries):
            try:
                uploaded = client.files.upload(file=str(tmp_upload_file), config={'mime_type': mime_type} if mime_type else None)
                return wait_for_file_active(client, uploaded)
            except Exception:
                if attempt < max_retries - 1:
                    time.sleep((6.0 * (1.5 ** attempt)) + random.uniform(1.0, 3.0))
                else:
                    raise

# Gemini uploads are kept for the whole article (the follow-up calls that complete its records
# reuse them) and recorded per project in UPLOAD_REGISTRY_FILE, so later runs and other prompts of
# the same project reuse an article already read instead of sending it again. Gemini deletes
# uploaded files by itself after 48 hours; an entry close to that is uploaded again.
_UPLOAD_CACHE: Dict[str, Any] = {}

_UPLOAD_LOCK = threading.Lock()

UPLOAD_REGISTRY_FILE = Path("_internal/state/article_uploads.json")

UPLOAD_LIFETIME_S = 47 * 3600       # Gemini keeps a file 48 h

UPLOAD_MIN_LEFT_S = 2 * 3600        # reuse only while this much time is left

def _load_upload_registry() -> Dict[str, Any]:
    try:
        data = json.loads(UPLOAD_REGISTRY_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}

def _save_upload_registry(reg: Dict[str, Any]) -> None:
    try:
        UPLOAD_REGISTRY_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = UPLOAD_REGISTRY_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(reg, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, UPLOAD_REGISTRY_FILE)
    except Exception:
        pass

def _registry_entry(file_path: Path) -> Optional[Dict[str, Any]]:
    """The project's record of this file's upload, if it can still be reused."""
    try:
        entry = _load_upload_registry().get(_file_hash(file_path))
    except Exception:
        return None
    if not isinstance(entry, dict) or float(entry.get("expires", 0)) - time.time() < UPLOAD_MIN_LEFT_S:
        return None
    return entry

def is_uploaded(file_path: Path) -> bool:
    file_path = pdf_for_upload(file_path)
    with _UPLOAD_LOCK:
        if _upload_key(file_path) in _UPLOAD_CACHE:
            return True
    return _registry_entry(file_path) is not None

def _reuse_registered_upload(client: Any, file_path: Path) -> Any:
    entry = _registry_entry(file_path)
    if entry is None:
        return None
    try:
        up = client.files.get(name=entry["name"])
        state_obj = getattr(up, "state", None)
        state = str(getattr(state_obj, "name", state_obj) or "").upper()
        return None if state and "ACTIVE" not in state else up
    except Exception:
        return None  # deleted or expired on the server: upload again

def _register_upload(file_path: Path, up: Any) -> None:
    try:
        key, size = _file_hash(file_path), file_path.stat().st_size
    except Exception:
        return
    exp = getattr(up, "expiration_time", None)
    expires = exp.timestamp() if hasattr(exp, "timestamp") else time.time() + UPLOAD_LIFETIME_S
    with _UPLOAD_LOCK:
        now = time.time()
        reg = {k: v for k, v in _load_upload_registry().items()
               if isinstance(v, dict) and float(v.get("expires", 0)) > now}
        reg[key] = {
            "name": getattr(up, "name", ""), "file": file_path.name, "size": size,
            "uploaded": datetime.datetime.now().isoformat(timespec="seconds"), "expires": expires,
        }
        _save_upload_registry(reg)

def upload_cached(client: Any, file_path: Path) -> Any:
    file_path = pdf_for_upload(file_path)
    key = _upload_key(file_path)
    with _UPLOAD_LOCK:
        up = _UPLOAD_CACHE.get(key)
    if up is None:
        up = _reuse_registered_upload(client, file_path)
        if up is None:
            up = upload_file_safely(client, file_path)
            _register_upload(file_path, up)
        with _UPLOAD_LOCK:
            _UPLOAD_CACHE[key] = up
    return up
