"""
Small helpers used everywhere: file hashes, upload-safe file names, integers, lists of dicts.
"""

import hashlib
import re
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Tuple


def sanitize_filename_for_upload(name: str) -> str:
    s = name.replace('\r', ' ').replace('\n', ' ')
    s = unicodedata.normalize('NFKD', s).encode('ascii', 'ignore').decode('ascii')
    s = s.replace(':', '_').replace('–', '-').replace('—', '-')
    return re.sub(r'\s+', '_', s)

_HASHES: Dict[Tuple[str, float, int], str] = {}

def _upload_key(file_path: Path) -> str:
    return str(Path(file_path).resolve())

def _file_hash(file_path: Path) -> str:
    st = file_path.stat()
    k = (_upload_key(file_path), st.st_mtime, st.st_size)
    if k not in _HASHES:
        _HASHES[k] = _compute_file_sha256(file_path)
    return _HASHES[k]

def _compute_file_sha256(file_path: Path) -> str:
    h = hashlib.sha256()
    with open(file_path, "rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()

def _as_dict_list(val: Any) -> List[Dict[str, Any]]:
    if isinstance(val, dict):
        return [val]
    if isinstance(val, list):
        return [v for v in val if isinstance(v, dict)]
    return []

def _to_int(val: Any) -> int:
    try:
        return int(float(str(val).strip()))
    except (TypeError, ValueError):
        return 0
