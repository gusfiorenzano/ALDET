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

# Extraction requests and articles saved per local day, all models together: their ratio turns the
# requests left into an estimate of articles left. Recent days only, so a new prompt soon counts.
_HISTORY_KEY = "_extraction_history"
HISTORY_DAYS = 14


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


def _add_history(data: Dict[str, Any], requests: int = 0, articles: int = 0) -> None:
    hist = data.get(_HISTORY_KEY)
    if not isinstance(hist, dict):
        hist = data[_HISTORY_KEY] = {}
    day = datetime.date.today().isoformat()
    h = hist.setdefault(day, {"requests": 0, "articles": 0})
    h["requests"] = max(0, int(h.get("requests", 0)) + int(requests))
    h["articles"] = max(0, int(h.get("articles", 0)) + int(articles))
    oldest = (datetime.date.today() - datetime.timedelta(days=HISTORY_DAYS - 1)).isoformat()
    for d in [d for d in hist if d < oldest]:
        del hist[d]


def record(provider: str, model: str, api_key: str, requests: int = 1, tokens: int = 0,
           extraction: bool = False) -> None:
    """Adds requests and tokens sent today with this model. extraction: sent while extracting
    articles (they count in the requests-per-article estimate; Designer or coach requests do not)."""
    if not provider or not model:
        return
    with _LOCK:
        try:
            data = _load()
            e = _today_entry(data, provider, model, api_key)
            e["requests"] = max(0, int(e.get("requests", 0)) + int(requests))
            e["tokens"] = max(0, int(e.get("tokens", 0)) + int(tokens))
            if extraction and requests:
                _add_history(data, requests=requests)
            _save(data)
        except Exception:
            pass  # the count is informative only: never break an extraction over it


def record_article_saved(count: int = 1) -> None:
    """An article extracted by the AI was saved (articles taken from the cache cost no request)."""
    with _LOCK:
        try:
            data = _load()
            _add_history(data, articles=count)
            _save(data)
        except Exception:
            pass


def requests_per_article() -> float:
    """Average extraction requests per saved article over the last days (follow-ups, retries and
    failed attempts included), or 0 until an article was extracted."""
    hist = _load().get(_HISTORY_KEY)
    if not isinstance(hist, dict):
        return 0.0
    req = sum(int(h.get("requests", 0)) for h in hist.values() if isinstance(h, dict))
    art = sum(int(h.get("articles", 0)) for h in hist.values() if isinstance(h, dict))
    return max(1.0, req / art) if art > 0 and req > 0 else 0.0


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


def summary(provider: str, model: str, api_key: str, configured_rpd: int, default_limit: int = 0) -> Dict[str, Any]:
    """Today's use of this model and what is left before the provider's next reset.
    default_limit: the daily limit to show while none was learned (a backup model's plan preset);
    configured_rpd: the RPD in AI & API Key, which a learned limit is tied to."""
    e = _load().get(_entry_key(provider, model, api_key), {})
    today = e.get("day") == quota_day(provider)
    used = int(e.get("requests", 0)) if today else 0
    tokens = int(e.get("tokens", 0)) if today else 0
    exhausted = bool(e.get("exhausted")) if today else False
    limit, learned = max(1, int(default_limit or configured_rpd or 1)), False
    # A learned limit holds while the RPD in AI & API Key is still the one it was learned with:
    # a new plan or a new RPD there means the provider's limit may have changed too.
    if int(e.get("learned_rpd", 0) or 0) > 0 and int(e.get("learned_for_rpd", -1)) == int(configured_rpd or 0):
        limit, learned = int(e["learned_rpd"]), True
    left = 0 if exhausted else max(0, limit - used)
    per_article = requests_per_article()
    return {
        "requests_today": used,
        "tokens_today": tokens,
        "rpd_limit": limit,
        "limit_from_provider": learned,
        "left": left,
        "exhausted": exhausted,
        "pct": min(100.0, 100.0 if exhausted else used * 100.0 / limit),
        "reset_at": next_reset(provider),
        "requests_per_article": per_article,
        "articles_left": int(left // per_article) if per_article else None,
    }
