"""
Run control: API error description, retry decisions, model fallback bookkeeping, Ctrl+C / pause
file handling and the scheduled start time.
"""

import datetime
import os
import re
import sys
import time
from typing import Any, List, Optional, Tuple

from aldet_shared import redact_secrets
from extractor import state
from extractor.console import _log_err, _log_warn, _TS, print
from extractor.config import MODEL_STRENGTH_ORDER


def model_id(label: Any) -> str:
    """Bare model id from a model name or an Extraction_Model label
    ('gemini / gemini-4-neon (cache)' or 'google/gemini-4-neon' -> 'gemini-4-neon')."""
    s = str(label or "").split(" (", 1)[0].strip()
    s = s.split(" / ", 1)[-1].strip()
    return s.rsplit("/", 1)[-1].strip().lower()


def is_weaker_model(model: Any, than: Any, unknown_is_weaker: bool = False) -> bool:
    """True when `model` is weaker than `than` in MODEL_STRENGTH_ORDER. Two different models that are not
    both in the list give `unknown_is_weaker`; the same model, or an empty name, gives False."""
    a, b = model_id(model), model_id(than)
    if not a or not b or a == b:
        return False
    if a in MODEL_STRENGTH_ORDER and b in MODEL_STRENGTH_ORDER:
        return MODEL_STRENGTH_ORDER.index(a) > MODEL_STRENGTH_ORDER.index(b)
    return unknown_is_weaker


EXHAUSTED_MODELS: set = set()

# Models this API key cannot use (not in the provider's model list, or refused with "not found" /
# "denied access"): skipped for the rest of the run, so their requests go to the next backup model.
UNAVAILABLE_MODELS: set = set()

def is_model_access_error(err_text: str, model: str) -> bool:
    """True when the provider says this key cannot use this model (restricted or unknown model).
    Not for a bad API key (every model fails the same way) or a missing upload or cache."""
    low = (err_text or "").lower()
    if any(k in low for k in ("api_key_invalid", "api key not valid", "api key expired", "cachedcontent", "cached_content", "files/")):
        return False
    if any(k in low for k in ("denied access", "does not have access", "not allowlisted", "not allowed to use")):
        return True
    mid = (model or "").lower()
    return bool(mid) and mid in low and any(k in low for k in ("404", "not_found", "not found", "permission_denied", "is not supported"))

ACTIVE_FALLBACK_MODELS: List[str] = []

_QUOTA_ID_RE = re.compile(r"quota_?id['\"]?\s*[:=]\s*['\"]?([A-Za-z0-9_\-]+)", re.I)
_QUOTA_VALUE_RE = re.compile(r"quota_?value['\"]?\s*[:=]\s*['\"]?(\d+)", re.I)
_DAILY_WORDS_RE = re.compile(r"per_?day|per[ -]day|daily|\brpd\b", re.I)

def is_daily_quota_error(err_text: str) -> bool:
    """True only when the provider says a per-day quota is used up.

    A 429 can list several quota violations (Gemini names each by quotaId). When it names any,
    only a per-day one counts: a per-minute one (e.g. ...PerMinute-FreeTier) clears within a
    minute, so the model is retried after a wait instead of being dropped for the day."""
    ids = _QUOTA_ID_RE.findall(err_text or "")
    if ids:
        return any(_DAILY_WORDS_RE.search(i) for i in ids)
    return bool(_DAILY_WORDS_RE.search(err_text or ""))

def is_no_free_quota_error(err_text: str) -> bool:
    """True when a quota error says this plan's quota for the model is 0 (Gemini: the free plan does
    not include the model). Waiting for the daily reset cannot help."""
    low = (err_text or "").lower()
    if not any(k in low for k in ("429", "resource_exhausted", "quota")):
        return False
    return "limit: 0" in low or "limit:0" in low or "0" in _QUOTA_VALUE_RE.findall(err_text or "")

def _daily_quota_note(model: str, err_text: str = "") -> str:
    """What happens after a daily quota error, plus the (per-day) quota the provider names."""
    ids = _QUOTA_ID_RE.findall(err_text or "")
    values = _QUOTA_VALUE_RE.findall(err_text or "")
    idx = next((i for i, q in enumerate(ids) if _DAILY_WORDS_RE.search(q)), 0)
    value = values[idx] if ids and len(values) == len(ids) else ""
    quota = f"Provider quota: {ids[idx]}" + (f" (limit {value})" if value else "") + ". " if ids else ""
    nxt = [f for f in ACTIVE_FALLBACK_MODELS if f != model and f not in EXHAUSTED_MODELS and f not in UNAVAILABLE_MODELS]
    if nxt:
        return quota + f"Trying the backup model '{nxt[0]}'."
    return quota + ("No backup model is set, so the run stops here. Resume after the daily reset, "
                    "or pick 'When: Start NOW and continue day after day' to wait for it automatically.")

def describe_api_error(raw_err: Any) -> Tuple[str, str]:
    """Classifies raw API/network/parse errors into a clear title and plain-English explanation."""
    clean = redact_secrets(str(raw_err or "")).replace("\n", " ").strip()
    low = clean.lower()
    if any(k in low for k in ("429", "resource_exhausted", "quota", "rate_limit", "too many requests")) and is_daily_quota_error(clean):
        return (
            "Daily API Quota Reached",
            "Your provider's daily request cap was reached. Progress is saved — resume tomorrow or switch model/plan in AI & API Key.",
        )
    if any(k in low for k in ("401", "403", "api_key_invalid", "invalid_api_key", "unauthorized", "permission_denied", "authentication")):
        return (
            "API Authentication Error (401/403)",
            "Your API key was rejected or does not have access to this model. Verify your key in AI & API Key.",
        )
    if any(k in low for k in ("429", "resource_exhausted", "rate_limit", "too many requests")):
        return (
            "Rate Limit Reached (429)",
            "Too many requests or tokens sent in a short window. ALDET will pause automatically and retry.",
        )
    if any(k in low for k in ("500", "502", "503", "529", "overloaded", "unavailable", "service unavailable", "internal error")):
        return (
            "AI Server Temporarily Busy (5xx)",
            "The AI provider's server is overloaded or restarting. ALDET will wait and retry automatically.",
        )
    if any(k in low for k in ("404", "not found", "model_not_found")):
        return (
            "Model Not Found (404)",
            "This model ID is unavailable for your account/provider. Choose another model in AI & API Key.",
        )
    if any(k in low for k in ("timeout", "timed out", "readtimeout", "deadline_exceeded")):
        return (
            "Request Timed Out",
            "The AI took too long to finish this batch. ALDET will retry (or split multi-article batches into single papers).",
        )
    if any(k in low for k in ("json", "unterminated", "expecting", "extra data", "eof")):
        return (
            "Incomplete / Invalid JSON Response",
            "The AI returned a truncated or malformed JSON response. ALDET will retry automatically.",
        )
    if any(k in low for k in ("connection", "nameresolution", "ssl", "socket", "network", "dns")):
        return (
            "Network / Connection Error",
            "Could not reach the AI server. Check your internet connection or custom Base URL.",
        )
    return ("API / Extraction Error", clean[:240] if clean else "Unknown error occurred.")

# Control characters Excel cannot store (openpyxl raises IllegalCharacterError on them). PDF text
# extraction often yields them in place of glyphs such as the minus sign in "(-60)".
_ILLEGAL_XLSX_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")

def sanitize_spreadsheet_cell(val: Any) -> Any:
    """Makes an untrusted string safe for a worksheet: replaces characters Excel cannot store
    with U+FFFD (so the lost glyph stays visible to reviewers) and prevents formula injection."""
    if not isinstance(val, str) or not val:
        return val
    val = _ILLEGAL_XLSX_CHARS.sub("\ufffd", val)
    if val[0] in ("=", "@", "\t", "\r"):
        return "'" + val
    if val[0] in ("+", "-"):
        try:
            float(val)
        except ValueError:
            return "'" + val
    return val

def is_retryable_failure(reason: str) -> bool:
    """False for failures that waiting cannot fix (bad key, unknown model, daily quota)."""
    low = (reason or "").lower()
    return not any(k in low for k in ("authentication", "model not found", "model not available", "daily api quota"))

def _stop_new_work() -> bool:
    """True once a pause is requested, except for articles already in progress: those are
    finished (retries and record completion included) and saved before the run stops."""
    return state.PAUSE_REQUESTED and not _TS.finishing

def drop_article_for_pause() -> bool:
    """True once a pause is requested: an article in progress that hits an error is then dropped
    (redone next run) instead of waiting out backoffs and retries."""
    if not state.PAUSE_REQUESTED:
        return False
    if not _TS.dropped:
        _TS.dropped = True
        _TS.finishing = False
        _log_warn("Pause requested · this article is not retried",
                  "It hit an error after the pause, so the extraction stops now; it is extracted again when you resume.")
    return True

def sleep_unless_paused(seconds: float) -> bool:
    """Sleeps up to `seconds`; False as soon as a pause is requested."""
    end_t = time.monotonic() + seconds
    while True:
        if state.PAUSE_REQUESTED:
            return False
        left = end_t - time.monotonic()
        if left <= 0:
            return True
        time.sleep(min(0.5, left))

def _handle_pause_signal(_signum=None, _frame=None):

    if not state.PAUSE_REQUESTED:
        state.PAUSE_REQUESTED = True
        print()
        _log_warn(
            "PAUSE REQUESTED — no new article will start",
            "Articles already in progress are finished and saved to Excel, then the extraction stops; one that hits an "
            "error is not retried but redone next time. Everything saved so far is safe. Pause again to stop at once (articles in progress are then redone next time).",
        )
    else:
        print()
        _log_err("STOPPED IMMEDIATELY", "Articles that were in progress were not saved; they will be extracted again when you resume.")
        sys.stdout.flush()
        os._exit(130)  # worker threads would keep sys.exit() waiting

def _count_pause_requests(path: str) -> int:
    try:
        with open(path, "r", encoding="utf-8") as f:
            return len(f.read().split())
    except OSError:
        return 0

def _watch_pause_file(path: str) -> None:
    """ALDET's window asks for a pause by adding a line to this file (on Windows a signal
    cannot reach a windowless process): each new line counts as one press of Pause."""
    seen = _count_pause_requests(path)
    while True:
        time.sleep(0.5)
        n = _count_pause_requests(path)
        while seen < n:
            seen += 1
            _handle_pause_signal()

def parse_schedule_time(time_str: str, reference: Optional[datetime.datetime] = None) -> datetime.datetime:
    ref = reference or datetime.datetime.now()
    s = time_str.strip()
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.datetime.strptime(s, fmt)
        except ValueError:
            pass
    for fmt in ("%H:%M", "%H:%M:%S"):
        try:
            parsed_t = datetime.datetime.strptime(s, fmt).time()
            candidate = datetime.datetime.combine(ref.date(), parsed_t)
            if candidate <= ref:
                candidate += datetime.timedelta(days=1)
            return candidate
        except ValueError:
            pass
    raise ValueError(f"Invalid schedule time format '{time_str}'. Use 'HH:MM' or 'YYYY-MM-DD HH:MM'.")

def wait_until_start_time(start_dt: datetime.datetime) -> bool:
    last_print = 0.0
    print(f"[Schedule] Extraction scheduled to start at: {start_dt.strftime('%Y-%m-%d %H:%M:%S')}")
    print("[Schedule] Waiting... (Press Ctrl+C anytime to cancel)")
    while datetime.datetime.now() < start_dt:
        if state.PAUSE_REQUESTED:
            print("[Schedule] Cancelled before start.")
            return False
        remaining = (start_dt - datetime.datetime.now()).total_seconds()
        now_t = time.time()
        if now_t - last_print >= 60.0 or remaining <= 10:
            mins, secs = divmod(max(0, int(remaining)), 60)
            hrs, mins = divmod(mins, 60)
            print(f"  -> [Schedule] Starts in {hrs:02d}h {mins:02d}m {secs:02d}s...", flush=True)
            last_print = now_t
        time.sleep(min(1.0, max(0.1, remaining)))
    print(f"[Schedule] Start time reached ({datetime.datetime.now().strftime('%H:%M:%S')}). Starting extraction!")
    return True
