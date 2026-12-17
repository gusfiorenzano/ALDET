"""
Failed-article log, ETA and the progress bar.
"""

import datetime
import json
import os
from pathlib import Path
from typing import Any, Dict

from aldet_shared import redact_secrets
from extractor.console import _bold, _brand, _dim


def load_failed_log(failed_path: str) -> Dict[str, Any]:
    if os.path.exists(failed_path):
        try:
            with open(failed_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}

def save_failed_log(failed_path: str, data: Dict[str, Any]) -> None:
    Path(failed_path).parent.mkdir(parents=True, exist_ok=True)
    with open(failed_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)

def record_failed_file(failed_path: str, filename: str, reason: str) -> None:
    clean_reason = redact_secrets(str(reason))[:300]
    data = load_failed_log(failed_path)
    prev = data.get(filename, {})
    attempts = int(prev.get("attempts", 0)) + 1
    ts = datetime.datetime.now().isoformat()
    data[filename] = {"timestamp": ts, "reason": clean_reason, "attempts": attempts}
    save_failed_log(failed_path, data)
    try:
        dev_log = Path(os.environ.get("ALDET_ERROR_LOG") or "_internal/logs/aldet_error.log")
        dev_log.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(dev_log), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as lf:
            lf.write(
                f"{'=' * 78}\n"
                f"[{datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [EXTRACTION_ERROR] File: {filename} (Attempt #{attempts})\n"
                f"Reason: {clean_reason}\n\n"
            )
    except OSError:
        pass

def clear_failed_file(failed_path: str, filename: str) -> None:
    data = load_failed_log(failed_path)
    if filename in data:
        del data[filename]
        save_failed_log(failed_path, data)

def format_duration(seconds: float) -> str:
    """'1h 02m 03s', '4m 05s' or '12s'."""
    secs = max(0, int(round(seconds)))
    hrs, rem = divmod(secs, 3600)
    mins, s = divmod(rem, 60)
    if hrs:
        return f"{hrs}h {mins:02d}m {s:02d}s"
    return f"{mins}m {s:02d}s" if mins else f"{s}s"

def clock(ts: float = 0.0) -> str:
    """Time of day (HH:MM:SS) of a time.time() value, or of now."""
    return datetime.datetime.fromtimestamp(ts).strftime("%H:%M:%S") if ts else datetime.datetime.now().strftime("%H:%M:%S")

def format_eta(seconds: float) -> str:
    secs = max(0, int(seconds))
    hrs, rem = divmod(secs, 3600)
    mins, s = divmod(rem, 60)
    if hrs > 0:
        return f"~{hrs}h {mins:02d}m remaining"
    if mins > 0:
        return f"~{mins}m {s:02d}s remaining"
    return f"~{s}s remaining"

def render_progress_bar(done: int, total: int, width: int = 24) -> str:
    ratio = min(1.0, max(0.0, float(done) / float(max(total, 1))))
    filled = int(round(ratio * width))
    bar = _brand("━" * filled) + _dim("─" * (width - filled))
    return f"{bar} {_bold(f'{ratio * 100.0:5.1f}%')} {_dim(f'({done}/{total})')}"
