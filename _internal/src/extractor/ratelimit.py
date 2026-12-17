"""
Token estimates, back-off and the RPM / TPM / RPD rate limiter.
"""

import datetime
import json
import os
import random
import re
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import api_usage
from extractor.console import _dim, _TS, print
from extractor.config import FREE_TIER_DAILY_LIMIT, FREE_TIER_RPM, FREE_TIER_TPM, STATE_FILE


def estimate_file_tokens(file_path: Path) -> int:
    try:
        size_mb = file_path.stat().st_size / (1024.0 * 1024.0)
    except Exception:
        size_mb = 1.0
    if file_path.suffix.lower() == '.pdf':
        return max(3500, int(size_mb * 4500))
    return max(1500, int(size_mb * 3500))

def estimate_batch_tokens(batch: List[Tuple[Path, List[Path]]], prompt_text: str) -> int:
    prompt_tokens = len(prompt_text) // 4 + 2500
    doc_tokens = sum(estimate_file_tokens(m) + sum(estimate_file_tokens(s) for s in supps) for m, supps in batch)
    return prompt_tokens + doc_tokens

def compute_backoff_seconds(
    err_msg: str,
    attempt: int,
    retry_after_header: Optional[str] = None,
    base_delay: float = 4.0,
    max_delay: float = 90.0,
) -> float:
    """Computes exponential backoff with jitter, honoring Retry-After / retryDelay when smaller/sensible."""
    if retry_after_header:
        try:
            hdr_val = float(retry_after_header)
            if 0.5 <= hdr_val <= max_delay:
                return hdr_val + random.uniform(0.5, 2.0)
        except ValueError:
            pass
    m = re.search(r"retryDelay['\"]?\s*:\s*['\"](\d+(?:\.\d+)?)s['\"]", err_msg or "")
    if m:
        try:
            return min(max_delay, max(2.0, float(m.group(1)) + random.uniform(0.5, 2.0)))
        except ValueError:
            pass
    return min(max_delay, base_delay * (2 ** attempt) + random.uniform(0.5, 2.5))

_ALL_LIMITERS: List[Any] = []

class RateLimiter:
    """Integrated RPM, 60s sliding-window TPM, and RPD rate controller."""
    def __init__(self, rpm: int = FREE_TIER_RPM, tpm: int = FREE_TIER_TPM, daily_limit: int = FREE_TIER_DAILY_LIMIT, state_file: str = STATE_FILE,
                 provider: str = "", api_key: str = ""):
        # provider/api_key: today's use per model also goes to api_usage (the interface's quota badge).
        self.provider = provider
        self.api_key = api_key
        self.rpm = max(1, int(rpm))
        self.interval = 60.0 / float(self.rpm)
        self.tpm_limit = tpm
        self.daily_limit = daily_limit
        self.state_file = state_file
        # Set when the provider answers that the daily quota is used up. Kept in memory only:
        # the request count saved for the day stays the real one.
        self.quota_exhausted = False
        # Each model has its own daily quota: its own cap (model_limits) and its own count for the day
        # (state["requests_by_model"]). exhausted_models: models the provider refused today (the run's
        # shared set). With no model set, the cap is daily_limit over all requests.
        self.model_limits: Dict[str, int] = {}
        self.exhausted_models: set = set()
        self.last_call_start = 0.0
        self.last_request_duration = 0.0
        self.last_call_tokens = 0
        self.request_timestamps: List[float] = []
        self.token_history: List[Tuple[float, int]] = []
        # Parallel workers share this limiter: _lock guards the counters and the state file,
        # _slot_lock makes workers queue for request slots one at a time.
        self._lock = threading.RLock()
        self._slot_lock = threading.Lock()
        self.state = self.load_state()
        _ALL_LIMITERS.append(self)

    def load_state(self) -> Dict[str, Any]:
        today_str = datetime.date.today().isoformat()
        if os.path.exists(self.state_file):
            try:
                with open(self.state_file, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                    if data.get("date") == today_str:
                        data.setdefault("requests_today", 0)
                        data.setdefault("tokens_today", 0)
                        data.setdefault("processed_files", {})
                        return data
                    data["date"] = today_str
                    data["requests_today"] = 0
                    data["tokens_today"] = 0
                    data["requests_by_model"] = {}
                    return data
            except Exception:
                pass
        return {"date": today_str, "requests_today": 0, "tokens_today": 0, "processed_files": {}}

    def save_state(self):
        with self._lock:
            state_p = Path(self.state_file)
            state_p.parent.mkdir(parents=True, exist_ok=True)
            tmp_p = state_p.with_suffix(".json.tmp")
            with open(tmp_p, 'w', encoding='utf-8') as f:
                json.dump(self.state, f, indent=2, ensure_ascii=False)
            os.replace(tmp_p, state_p)

    def mark_processed(self, filename: str) -> None:
        with self._lock:
            self.state["processed_files"][filename] = datetime.datetime.now().isoformat()
            self.state["last_completed_article"] = filename
            self.save_state()

    def set_models(self, limits: Dict[str, int], exhausted_models: Optional[set] = None) -> None:
        """The models this limiter serves, in the order they are tried, with each one's daily cap."""
        with self._lock:
            self.model_limits = {m: max(1, int(n or self.daily_limit)) for m, n in limits.items() if m}
            if exhausted_models is not None:
                self.exhausted_models = exhausted_models
            if self.model_limits and "requests_by_model" not in self.state:
                # State saved earlier today by a version that counted all models together: the
                # requests so far are taken as the first model's.
                first = next(iter(self.model_limits))
                self.state["requests_by_model"] = {first: int(self.state.get("requests_today", 0))}

    def _model_open(self, model: str) -> bool:
        if model in self.exhausted_models:
            return False
        if not self.model_limits:
            return self.state["requests_today"] < self.daily_limit
        used = int(self.state.get("requests_by_model", {}).get(model, 0))
        return used < self.model_limits.get(model, self.daily_limit)

    def can_make_request(self, model: str = "") -> bool:
        """True if a request can be sent today: with this model, or with no model named, with any
        model of the run (a backup model has its own daily quota)."""
        with self._lock:
            today_str = datetime.date.today().isoformat()
            if self.state.get("date") != today_str:
                self.state["date"] = today_str
                self.state["requests_today"] = 0
                self.state["tokens_today"] = 0
                self.state["requests_by_model"] = {}
                self.save_state()
            if self.quota_exhausted:
                return False
            models = [model] if model else (list(self.model_limits) or [""])
            return any(self._model_open(m) for m in models)

    def _count_model(self, model: str, n: int) -> None:
        by_model = self.state.setdefault("requests_by_model", {})
        by_model[model] = max(0, int(by_model.get(model, 0)) + n)

    def record_request(self, estimated_tokens: int = 0, model: str = ""):
        api_usage.record(self.provider, model, self.api_key, 1, max(0, int(estimated_tokens or 0)), extraction=True)
        with self._lock:
            self.state["requests_today"] = int(self.state.get("requests_today", 0)) + 1
            self._count_model(model, 1)
            if estimated_tokens > 0:
                self.state["tokens_today"] = int(self.state.get("tokens_today", 0)) + int(estimated_tokens)
                self.token_history.append((time.monotonic(), estimated_tokens))
            self.last_call_tokens = estimated_tokens
            self.save_state()

    def update_actual_tokens(self, actual_tokens: int, estimated_tokens: int, model: str = ""):
        _TS.tok_count += max(0, int(actual_tokens or 0))
        if actual_tokens and actual_tokens > 0:
            api_usage.record(self.provider, model, self.api_key, 0, int(actual_tokens) - int(estimated_tokens))
        with self._lock:
            effective_tok = max(actual_tokens, estimated_tokens)
            self.last_call_tokens = effective_tok
            if actual_tokens > 0:
                delta = int(actual_tokens) - int(estimated_tokens)
                self.state["tokens_today"] = max(0, int(self.state.get("tokens_today", 0)) + delta)
                self.save_state()
            if not self.token_history:
                self.token_history.append((time.monotonic(), effective_tok))
                return
            last_ts, _ = self.token_history[-1]
            self.token_history[-1] = (last_ts, effective_tok)

    def note_quota_exhausted(self, model: str, err_text: str = "", estimated_tokens: int = 0) -> None:
        """The provider said this model's daily quota is used up (and maybe named its real limit).
        The refused request did no work: it gives back its RPM slot and its count for the day,
        so the backup model starts at once and the badge keeps the real number of requests."""
        api_usage.mark_exhausted(self.provider, model, self.api_key, err_text, self.daily_limit)
        self.release_refused_request(model, estimated_tokens)

    def release_refused_request(self, model: str, estimated_tokens: int = 0) -> None:
        """A request the provider refused without doing any work (quota used up, model not available
        to the key): it gives back its RPM slot and its count for the day."""
        api_usage.record(self.provider, model, self.api_key, -1, -max(0, int(estimated_tokens or 0)), extraction=True)
        with self._lock:
            self.state["requests_today"] = max(0, int(self.state.get("requests_today", 0)) - 1)
            self._count_model(model, -1)
            if estimated_tokens > 0:
                self.state["tokens_today"] = max(0, int(self.state.get("tokens_today", 0)) - int(estimated_tokens))
                if self.token_history:
                    self.token_history.pop()
            if self.request_timestamps:
                self.request_timestamps.pop()
            self.last_call_start = self.request_timestamps[-1] if self.request_timestamps else 0.0
            self.last_call_tokens = 0
            self.save_state()

    def _prune_token_window(self, now: float):
        self.token_history = [(ts, tok) for ts, tok in self.token_history if now - ts < 62.0]
        self.request_timestamps = [ts for ts in self.request_timestamps if now - ts < 60.5]

    def record_request_duration(self, duration_sec: float) -> None:
        """Records real request latency so RPM cooldowns subtract actual request time."""
        self.last_request_duration = max(0.0, float(duration_sec))

    def wait_for_slot(self, estimated_tokens: int = 0):
        """Dynamic RPM + TPM rate limiter: spaces request starts by 60/RPM seconds and keeps the
        60-second request and token windows under their limits. Parallel workers queue here."""
        with self._slot_lock:
            with self._lock:
                self._prune_token_window(time.monotonic())
                since_last = time.monotonic() - self.last_call_start if self.last_call_start > 0 else None
                proportional_delay = (float(self.last_call_tokens) / float(max(self.tpm_limit, 1))) * 60.0 if self.last_call_tokens > 0 else 0.0
                required_interval = max(self.interval, proportional_delay)
            if since_last is not None and since_last < required_interval:
                sleep_needed = required_interval - since_last
                print(f"    {_dim(f'[RPM Sync] waiting {sleep_needed:.1f}s for the {self.rpm} requests/min limit...')}", flush=True)
                time.sleep(sleep_needed)

            while True:
                with self._lock:
                    now = time.monotonic()
                    self._prune_token_window(now)
                    if len(self.request_timestamps) < self.rpm:
                        break
                    wait_rpm = max(0.5, 60.2 - (now - self.request_timestamps[0]))
                    n_req = len(self.request_timestamps)
                print(f"    {_dim(f'[RPM Sync] {n_req}/{self.rpm} requests in last 60s — waiting {wait_rpm:.1f}s...')}", flush=True)
                time.sleep(wait_rpm)

            if estimated_tokens > 0:
                while True:
                    with self._lock:
                        now = time.monotonic()
                        self._prune_token_window(now)
                        used_tpm = sum(tok for _, tok in self.token_history)
                        if used_tpm == 0 or (used_tpm + estimated_tokens <= self.tpm_limit):
                            break
                        wait_tpm = max(1.0, 62.5 - (now - self.token_history[0][0]))
                    print(
                        f"    {_dim(f'[TPM Sync] Token window near limit ({used_tpm:,}/{self.tpm_limit:,} TPM) — pausing {wait_tpm:.1f}s...')}",
                        flush=True
                    )
                    time.sleep(wait_tpm)

            with self._lock:
                now = time.monotonic()
                self.last_call_start = now
                self.request_timestamps.append(now)
