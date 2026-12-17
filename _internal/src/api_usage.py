"""
Daily API usage per provider, model and API key, shared by the interface and the extractor.

Providers do not say how much of the daily quota is left, so ALDET counts the requests it sends
itself (_internal/state/api_usage.json) and learns the real daily limit when the provider answers
that the quota is used up (Gemini names it in the error). Counts restart at the provider's daily
reset: midnight Pacific Time for Gemini, midnight UTC for OpenRouter, local midnight otherwise.
"""

import datetime
import hashlib
import json
import os
import re
import threading
from pathlib import Path
from typing import Any, Dict, Optional

import app_paths

USAGE_FILE = app_paths.INTERNAL_DIR / "state" / "api_usage.json"
_LOCK = threading.Lock()


def _reset_tz(provider: str) -> Any:
    if provider == "gemini":
        try:
            from zoneinfo import ZoneInfo
            return ZoneInfo("America/Los_Angeles")
        except Exception:
            return datetime.timezone(datetime.timedelta(hours=-8))
    if provider == "openrouter":
        return datetime.timezone.utc
    return None  # local time


def quota_day(provider: str) -> str:
    """The provider's current quota day (changes at its daily reset)."""
    tz = _reset_tz(provider)
    now = datetime.datetime.now().astimezone()
    return (now.astimezone(tz) if tz is not None else now).date().isoformat()


def next_reset(provider: str) -> datetime.datetime:
    """Local time (naive) of the provider's next daily quota reset."""
    tz = _reset_tz(provider)
    now = datetime.datetime.now().astimezone()
    base = now.astimezone(tz) if tz is not None else now
    nxt = (base + datetime.timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return nxt.astimezone(now.tzinfo).replace(tzinfo=None)


def _entry_key(provider: str, model: str, api_key: str) -> str:
    # Quotas belong to the key (its project), so another key starts its own count. Only a short
    # hash of the key is stored.
    kh = hashlib.sha256((api_key or "").encode("utf-8")).hexdigest()[:10] if api_key else "nokey"
    return f"{provider}|{model}|{kh}"


def _load() -> Dict[str, Any]:
    try:
        data = json.loads(USAGE_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save(data: Dict[str, Any]) -> None:
    USAGE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = USAGE_FILE.with_name(USAGE_FILE.name + f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    os.replace(tmp, USAGE_FILE)


def _today_entry(data: Dict[str, Any], provider: str, model: str, api_key: str) -> Dict[str, Any]:
    e = data.setdefault(_entry_key(provider, model, api_key), {})
    day = quota_day(provider)
    if e.get("day") != day:
        e.update({"day": day, "requests": 0, "tokens": 0, "exhausted": False})
    return e


def record(provider: str, model: str, api_key: str, requests: int = 1, tokens: int = 0) -> None:
    """Adds requests and tokens sent today with this model."""
    if not provider or not model:
        return
    with _LOCK:
        try:
            data = _load()
            e = _today_entry(data, provider, model, api_key)
            e["requests"] = max(0, int(e.get("requests", 0)) + int(requests))
            e["tokens"] = max(0, int(e.get("tokens", 0)) + int(tokens))
            _save(data)
        except Exception:
            pass  # the count is informative only: never break an extraction over it


def daily_limit_in_error(err_text: str) -> int:
    """The daily request limit a quota error names (Gemini: quotaValue of a per-day quota), or 0."""
    t = err_text or ""
    # A 429 can name several quotas (per minute, per day...): take the value paired with a per-day one.
    ids = re.findall(r"quota_?id['\"]?\s*[:=]\s*['\"]?([A-Za-z0-9_\-]+)", t, re.I)
    values = re.findall(r"quota_?value['\"]?\s*[:=]\s*['\"]?(\d+)", t, re.I)
    if not ids or len(ids) != len(values):
        return 0
    return next((int(v) for i, v in zip(ids, values) if re.search(r"per_?day", i, re.I)), 0)


def mark_exhausted(provider: str, model: str, api_key: str, err_text: str = "", configured_rpd: int = 0) -> None:
    """The provider said the daily quota of this model is used up: nothing is left until the reset.
    A limit named in the error is kept as the model's real daily limit (for the RPD it was learned with)."""
    if not provider or not model:
        return
    with _LOCK:
        try:
            data = _load()
            e = _today_entry(data, provider, model, api_key)
            e["exhausted"] = True
            learned = daily_limit_in_error(err_text)
            if learned > 0:
                e["learned_rpd"] = learned
                e["learned_for_rpd"] = int(configured_rpd or 0)
            _save(data)
        except Exception:
            pass


def exhausted_today(provider: str, model: str, api_key: str) -> bool:
    """True if the provider already said today that this model's daily quota is used up."""
    e = _load().get(_entry_key(provider, model, api_key), {})
    return e.get("day") == quota_day(provider) and bool(e.get("exhausted"))


def summary(provider: str, model: str, api_key: str, configured_rpd: int) -> Dict[str, Any]:
    """Today's use of this model and what is left before the provider's next reset."""
    e = _load().get(_entry_key(provider, model, api_key), {})
    today = e.get("day") == quota_day(provider)
    used = int(e.get("requests", 0)) if today else 0
    tokens = int(e.get("tokens", 0)) if today else 0
    exhausted = bool(e.get("exhausted")) if today else False
    limit, learned = max(1, int(configured_rpd or 1)), False
    # A learned limit holds while the RPD in AI & API Key is still the one it was learned with:
    # a new plan or a new RPD there means the provider's limit may have changed too.
    if int(e.get("learned_rpd", 0) or 0) > 0 and int(e.get("learned_for_rpd", -1)) == int(configured_rpd or 0):
        limit, learned = int(e["learned_rpd"]), True
    left = 0 if exhausted else max(0, limit - used)
    return {
        "requests_today": used,
        "tokens_today": tokens,
        "rpd_limit": limit,
        "limit_from_provider": learned,
        "left": left,
        "exhausted": exhausted,
        "pct": min(100.0, 100.0 if exhausted else used * 100.0 / limit),
        "reset_at": next_reset(provider),
    }
