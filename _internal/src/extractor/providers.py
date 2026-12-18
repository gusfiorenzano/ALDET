"""
Requests to the AI providers (Gemini, Claude, OpenAI-compatible), context caches and the daily
quota wait. process_batch() picks the provider.
"""

import base64
import datetime
import hashlib
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests

import api_usage
from aldet_shared import redact_secrets

from extractor import state
from extractor.util import _upload_key, sanitize_filename_for_upload
from extractor.console import _accent, _dim, _log_err, _log_ok, _log_step, _log_warn, _TS, print
from extractor.config import (
    CUSTOM_VALIDATION_RULES, FALLBACK_OUTPUT_TOKENS, GEMINI_THINKING_LEVEL, JSON_SCHEMA_INSTRUCTION, MAX_OUTPUT_TOKENS,
    PROVIDER_DEFAULT_URLS, SERVER_BUSY_BACKOFF_BASE_SEC, SUPPORTED_EXTENSIONS,
)
from extractor.control import (
    _daily_quota_note, _stop_new_work, describe_api_error, drop_article_for_pause, EXHAUSTED_MODELS, is_daily_quota_error,
    is_model_access_error, is_no_free_quota_error, is_weaker_model, sleep_unless_paused, UNAVAILABLE_MODELS,
)
from extractor.ratelimit import _ALL_LIMITERS, compute_backoff_seconds, estimate_batch_tokens, RateLimiter
from extractor.ai_json import parse_model_output
from extractor.documents import (
    _TRIM_LOCK, _TRIMMED_PDFS, document_as_text_part, document_parts_with_figures, figure_label,
    MAX_IMAGES_PER_REQUEST, NATIVE_UPLOAD_EXTENSIONS, pdf_for_upload, tables_text_part,
)
from extractor.uploads import _UPLOAD_CACHE, _UPLOAD_LOCK, is_uploaded, upload_cached, upload_file_safely


def release_uploads(client: Any, paths: List[Path]) -> None:
    """Forgets the article's uploads for this run only. The files stay on the server, recorded in
    UPLOAD_REGISTRY_FILE, for the project's other runs and prompts; Gemini deletes them after 48 h."""
    for fp in paths:
        with _TRIM_LOCK:
            sent = _TRIMMED_PDFS.get(_upload_key(fp), fp)
        with _UPLOAD_LOCK:
            _UPLOAD_CACHE.pop(_upload_key(fp), None)
            _UPLOAD_CACHE.pop(_upload_key(sent), None)
    release_article_caches(client, paths)

def build_batch_instruction(batch: List[Tuple[Path, List[Path]]], system_prompt: str, include_system_prompt: bool = True) -> str:
    packages_lines: List[str] = []
    total_files = 0
    for pkg_idx, (main_path, supplement_paths) in enumerate(batch, 1):
        total_files += 1 + len(supplement_paths)
        clean_main = sanitize_filename_for_upload(main_path.name)
        supp_str = "; ".join([s.name for s in supplement_paths]) if supplement_paths else "None provided"
        packages_lines.append(
            f"PACKAGE {pkg_idx}:\n"
            f"  - Main Article (exact filename to record in JSON): '{main_path.name}' (attached as: '{clean_main}')\n"
            f"  - Linked Supplementary Files: '{supp_str}'"
        )
    custom_rules_block = ""
    if CUSTOM_VALIDATION_RULES:
        custom_rules_block = "\n5. PROTOCOL-SPECIFIC VALIDATION RULES:\n" + "\n".join(f"   - {r}" for r in CUSTOM_VALIDATION_RULES) + "\n"

    screening_rule = (
        "3. SCREENING SKIPPED BY THE USER: every main article is 'Included'; extract its records, whatever its type or scope."
        if state.SKIP_SCREENING else
        "3. SCREENING & SCOPE: Papers that are Reviews, Duplicates, or Out of scope must be tagged accordingly in 'Screening' and must NOT generate rows in 'Database'."
    )
    prefix = f"{system_prompt}\n\n--------------------------------------------------------------------------------\n" if include_system_prompt else ""
    return f"""{prefix}MULTI-DOCUMENT BATCH STRUCTURE & CRITICAL EXTRACTION CHECKLIST:
You have been provided {total_files} attached file(s) corresponding to {len(batch)} article package(s):

{chr(10).join(packages_lines)}

MANDATORY RULES FOR COMPLETE READING WITHOUT SKIPPING ANY DOCUMENT OR RECORD:
1. COMPLETE READING: Read ALL {total_files} attached document(s) in full (main articles + all supplements) and extract ALL {len(batch)} package(s) completely without omitting any article, supplement, or record.
2. EXACT SOURCE FILE ATTRIBUTION:
   - In 'Screening': create rows for the Main Article and every Supplementary File of EACH package.
   - In 'Database': do not write 'Source_File' or 'Supplements_Consulted'; the application fills them on every record.
   - In 'Evidence': set 'Filename' to the exact filename where each value was found.
{screening_rule}
4. MISSING VALUES & PURE NUMBERS: Strictly use "NaN" for all unavailable values (never leave blank, null, or 0 for unreported data).{custom_rules_block}
{JSON_SCHEMA_INSTRUCTION}
"""

_GEMINI_PROMPT_CACHE: Dict[Tuple[str, str], Optional[str]] = {}

# Gemini models that rejected GEMINI_THINKING_LEVEL in this run: asked with their default thinking
# from then on, so the rejection costs one request per model, not one per article.
_THINKING_REJECTED: set = set()

_GEMINI_PROMPT_CACHE_LOCK = threading.Lock()

def _get_gemini_prompt_cache_name(client: Any, model: str, system_prompt: str) -> Optional[str]:
    """Creates/reuses a Gemini explicit context cache for the fixed protocol when supported."""
    if not system_prompt or len(system_prompt) < 4200 or model in _NO_EXPLICIT_CACHE:
        return None
    cache_key = (model, hashlib.sha256(system_prompt.encode("utf-8", errors="ignore")).hexdigest()[:16])
    with _GEMINI_PROMPT_CACHE_LOCK:
        return _create_gemini_prompt_cache(client, model, system_prompt, cache_key)

def _create_gemini_prompt_cache(client: Any, model: str, system_prompt: str, cache_key: Tuple[str, str]) -> Optional[str]:
    if cache_key in _GEMINI_PROMPT_CACHE:
        return _GEMINI_PROMPT_CACHE[cache_key]
    try:
        cached = client.caches.create(
            model=model,
            config=state.types.CreateCachedContentConfig(
                system_instruction=system_prompt,
                ttl="3600s",
            ),
        )
        cname = getattr(cached, "name", None)
        _GEMINI_PROMPT_CACHE[cache_key] = cname
        if cname:
            _log_ok(f"Gemini Context Cache active for protocol ({model})")
        return cname
    except Exception as e:
        _GEMINI_PROMPT_CACHE[cache_key] = None
        if _cache_error_kind(str(e)) == "unavailable":
            # No explicit caching on this plan: the article cache does not try either.
            with _ARTICLE_CTX_LOCK:
                _NO_EXPLICIT_CACHE.add(model)
        return None

# Explicit context cache of one article (prompt + PDF + supplements), reused by every request about
# that article: record list, completeness check, record groups and Evidence groups. Only where the
# plan allows explicit caching for the model; otherwise the requests go as before and Gemini's
# implicit caching (automatic, same prefix: protocol first, then the documents) still applies.
ARTICLE_CONTEXT_CACHE = True

ARTICLE_CACHE_TTL = "1800s"

_ARTICLE_CTX: Dict[Tuple[str, str], Optional[str]] = {}

_NO_EXPLICIT_CACHE: set = set()

# Temporary cache failures (rate limit, busy server, network) in a row per model: after this many the
# model stops trying for the run, so a long outage does not add a failed request to every article.
_CACHE_TRANSIENT_FAILS: Dict[str, int] = {}

CACHE_TRANSIENT_FAIL_LIMIT = 3

_ARTICLE_CTX_LOCK = threading.Lock()

def _cache_error_kind(err_text: str) -> str:
    """'small' (article under the cache minimum), 'unavailable' (the plan or model has no explicit
    caching: retrying cannot help) or 'transient' (anything else: the next article tries again)."""
    low = err_text.lower()
    if any(k in low for k in ("minimum", "too small", "min_total_token", "token count")):
        return "small"
    # Free plans answer caches.create with a 429 whose cache-storage quota is 0, not with a 403.
    if "limit: 0" in low or "limit:0" in low or ("cachedcontent" in low and "freetier" in low):
        return "unavailable"
    if any(k in low for k in ("401", "403", "permission_denied", "unauthorized", "not supported",
                               "unsupported", "not available", "invalid_argument", "404", "not_found",
                               "not found")):
        return "unavailable"
    return "transient"

def _short_cache_error(err_text: str) -> str:
    text = redact_secrets(err_text).replace("\n", " ").strip()
    return text if len(text) <= 220 else text[:217] + "..."

def _article_context_cache(client: Any, model: str, system_prompt: str, main_path: Path, content_parts: List[Any]) -> Optional[str]:
    if not ARTICLE_CONTEXT_CACHE or model in _NO_EXPLICIT_CACHE:
        return None
    key = (model, _upload_key(main_path))
    with _ARTICLE_CTX_LOCK:
        if key in _ARTICLE_CTX:
            return _ARTICLE_CTX[key]
    name = None
    try:
        cached = client.caches.create(
            model=model,
            config=state.types.CreateCachedContentConfig(
                system_instruction=system_prompt, contents=content_parts, ttl=ARTICLE_CACHE_TTL,
            ),
        )
        name = getattr(cached, "name", None)
        if name:
            with _ARTICLE_CTX_LOCK:
                _CACHE_TRANSIENT_FAILS.pop(model, None)
            _log_ok(f"Article cached on the server for its follow-up requests ({model})")
    except Exception as e:
        err_text = str(e)
        kind = _cache_error_kind(err_text)
        reason = _short_cache_error(err_text)
        if kind == "unavailable":
            with _ARTICLE_CTX_LOCK:
                first = model not in _NO_EXPLICIT_CACHE
                _NO_EXPLICIT_CACHE.add(model)
            if first:
                _log_step("Context cache", f"not available for {model} on this plan · requests go as usual "
                          "(Gemini's automatic caching still applies)")
                print(f"      {_dim('Provider said: ' + reason)}", flush=True)
        elif kind == "transient":
            with _ARTICLE_CTX_LOCK:
                fails = _CACHE_TRANSIENT_FAILS.get(model, 0) + 1
                _CACHE_TRANSIENT_FAILS[model] = fails
                give_up = fails >= CACHE_TRANSIENT_FAIL_LIMIT and model not in _NO_EXPLICIT_CACHE
                if give_up:
                    _NO_EXPLICIT_CACHE.add(model)
            if give_up:
                _log_step("Context cache", f"failed {fails} times in a row for {model} · not tried again this run, "
                          "requests go as usual")
            else:
                _log_step("Context cache", f"not created for this article ({model}) · requests go as usual, "
                          "the next article tries again")
            print(f"      {_dim('Provider said: ' + reason)}", flush=True)
    with _ARTICLE_CTX_LOCK:
        _ARTICLE_CTX[key] = name
    return name

def _drop_article_context_cache(model: str, main_path: Path) -> None:
    with _ARTICLE_CTX_LOCK:
        _ARTICLE_CTX[(model, _upload_key(main_path))] = None

def release_article_caches(client: Any, paths: List[Path]) -> None:
    """Deletes the article's explicit caches once the article is done (they also expire by themselves)."""
    if client is None:
        return
    keys = {_upload_key(p) for p in paths}
    with _ARTICLE_CTX_LOCK:
        gone = [(k, n) for k, n in _ARTICLE_CTX.items() if k[1] in keys]
        for k, _n in gone:
            _ARTICLE_CTX.pop(k, None)
    for _k, name in gone:
        if name:
            try:
                client.caches.delete(name=name)
            except Exception:
                pass

def _gemini_add_document(client: Any, fpath: Path, content_parts: List[Any], uploaded_files: List[Any]) -> None:
    """Adds a Word/Excel/text document as text, followed by its embedded figures as uploaded images."""
    doc_text, figures = document_parts_with_figures(fpath)
    content_parts.append(doc_text)
    if not figures:
        return
    _log_step("Step 1/3 · Figures", f"{len(figures)} figure(s) from {sanitize_filename_for_upload(fpath.name)}")
    with tempfile.TemporaryDirectory() as tmp:
        for img in figures:
            img_path = Path(tmp) / f"{sanitize_filename_for_upload(fpath.stem)[:60]}_image{img['number']}.{'png' if img['mime'] == 'image/png' else 'jpg'}"
            img_path.write_bytes(img["data"])
            try:
                up = upload_file_safely(client, img_path)
            except Exception as e:
                cat, detail = describe_api_error(e)
                _log_warn(f"Skipped figure {img['number']} of '{fpath.name}' ({cat})", detail)
                continue
            uploaded_files.append(up)
            content_parts.append(figure_label(fpath, img))
            content_parts.append(up)

def retry_after_api_error(err: Any, attempt: int, max_retries: int, err_text: str = "", retry_after: Optional[str] = None) -> bool:
    """Records an API error; waits with exponential backoff and returns True if another attempt is left."""
    cat, detail = describe_api_error(err)
    _TS.last_api_error = f"{cat}: {detail}"
    if drop_article_for_pause():
        return False
    if attempt < max_retries - 1:
        # An overloaded server needs longer to recover than a brief hiccup: waits of ~15/30/60s.
        # A 504 (server deadline hit) also gets the longer waits: an immediate resend usually times out again.
        raw_low = f"{err_text} {err}".lower()
        server_side = "(5xx)" in cat or any(k in raw_low for k in ("504", "deadline_exceeded", "gateway timeout", "gatewaytimeout"))
        base = SERVER_BUSY_BACKOFF_BASE_SEC if server_side else 4.0
        wait_s = compute_backoff_seconds(err_text or str(err), attempt, retry_after_header=retry_after, base_delay=base)
        _log_warn(f"{cat} (Attempt {attempt + 1}/{max_retries})", f"{detail} Exponential backoff: {wait_s:.1f}s...")
        if not sleep_unless_paused(wait_s):
            return not drop_article_for_pause()
        return True
    _log_err(f"{cat} — failed after {max_retries} attempts", detail)
    return False

def process_batch_with_gemini(client: Any, model: str, batch: List[Tuple[Path, List[Path]]], system_prompt: str, rate_limiter: RateLimiter, max_retries: int = 4, extra_instruction: str = "") -> Optional[Dict[str, Any]]:
    uploaded_files = []
    content_parts: List[Any] = []
    try:
        for pkg_idx, (main_path, supplement_paths) in enumerate(batch, 1):
            clean_main = sanitize_filename_for_upload(main_path.name)
            if main_path.suffix.lower() in NATIVE_UPLOAD_EXTENSIONS:
                verb = "Reusing upload" if is_uploaded(main_path) else "Uploading"
                _log_step(f"Step 1/3 · {verb} ({pkg_idx}/{len(batch)})", f"{clean_main}")
                try:
                    up = upload_cached(client, main_path)
                    content_parts.append(up)
                    tables_txt = tables_text_part(main_path)
                    if tables_txt:
                        content_parts.append(tables_txt)
                except Exception as e:
                    cat, detail = describe_api_error(e)
                    _TS.last_api_error = f"Upload failed ({cat}): {detail}"
                    _log_err(f"Could not upload '{clean_main}' — {cat}", detail)
                    return None
            else:
                _log_step(f"Step 1/3 · Reading ({pkg_idx}/{len(batch)})", f"{clean_main} (converted to text)")
                _gemini_add_document(client, main_path, content_parts, uploaded_files)
            for s_path in supplement_paths:
                clean_supp = sanitize_filename_for_upload(s_path.name)
                if s_path.suffix.lower() not in NATIVE_UPLOAD_EXTENSIONS:
                    _log_step("Step 1/3 · Supplement", f"{clean_supp} (converted to text)")
                    _gemini_add_document(client, s_path, content_parts, uploaded_files)
                    continue
                _log_step("Step 1/3 · Supplement", f"{clean_supp}" + (" (reusing upload)" if is_uploaded(s_path) else ""))
                try:
                    up = upload_cached(client, s_path)
                    content_parts.append(up)
                    tables_txt = tables_text_part(s_path)
                    if tables_txt:
                        content_parts.append(tables_txt)
                except Exception as e:
                    cat, detail = describe_api_error(e)
                    _log_warn(f"Skipped supplement '{clean_supp}' ({cat})", f"{detail} Continuing with main article...")

        batch_instruction = build_batch_instruction(batch, system_prompt, include_system_prompt=False) + extra_instruction
        call_contents = content_parts + [batch_instruction]
        out_tokens = MAX_OUTPUT_TOKENS
        thinking_level = "" if model in _THINKING_REJECTED else (GEMINI_THINKING_LEVEL or "").strip()
        est_tokens = estimate_batch_tokens(batch, system_prompt + "\n" + batch_instruction)
        article_cache = None
        if len(batch) == 1 and not uploaded_files:
            article_cache = _article_context_cache(client, model, system_prompt, batch[0][0], content_parts)
        if article_cache:
            cache_name = article_cache
            call_contents = [batch_instruction]
        else:
            cache_name = _get_gemini_prompt_cache_name(client, model, system_prompt)

        for attempt in range(max_retries):
            if _stop_new_work() or not rate_limiter.can_make_request(model):
                return None
            rate_limiter.wait_for_slot(estimated_tokens=est_tokens)
            _log_step(
                "Step 2/3 · AI Reading",
                f"{_accent(model)} analyzing {sum(1 + len(sp) for _m, sp in batch)} file(s) {_dim(f'(Attempt {attempt + 1}/{max_retries})')}"
            )
            try:
                rate_limiter.record_request(estimated_tokens=est_tokens, model=model)
                start_gen_t = time.monotonic()
                chunks_text: List[str] = []
                chars_received = 0
                last_print = start_gen_t
                last_usage = None
                finish_reason = ""

                # No temperature: Gemini 3+ models are tuned for their default (1.0); lower values can make
                # them repeat themselves or reason worse.
                gen_cfg_kwargs: Dict[str, Any] = {
                    "response_mime_type": "application/json",
                    "max_output_tokens": out_tokens,
                }
                if thinking_level:
                    try:
                        gen_cfg_kwargs["thinking_config"] = state.types.ThinkingConfig(thinking_level=thinking_level.upper())
                    except Exception:  # SDK without thinking levels: the model's default
                        thinking_level = ""
                if cache_name:
                    gen_cfg_kwargs["cached_content"] = cache_name
                else:
                    gen_cfg_kwargs["system_instruction"] = system_prompt

                response_stream = client.models.generate_content_stream(
                    model=model,
                    contents=call_contents,
                    config=state.types.GenerateContentConfig(**gen_cfg_kwargs),
                )
                for chunk in response_stream:
                    ct = getattr(chunk, "text", None)
                    if ct:
                        chunks_text.append(ct)
                        chars_received += len(ct)
                    u = getattr(chunk, "usage_metadata", None)
                    if u:
                        last_usage = u
                    for cand in (getattr(chunk, "candidates", None) or []):
                        fr = getattr(cand, "finish_reason", None)
                        if fr:
                            finish_reason = str(getattr(fr, "name", fr))
                    now_t = time.monotonic()
                    if now_t - last_print >= 4.0:
                        print(f"      {_dim(f'↳ Streaming extracted data: {chars_received / 1024.0:.1f} KB ({now_t - start_gen_t:.0f}s elapsed)...')}", flush=True)
                        last_print = now_t

                elapsed_gen = time.monotonic() - start_gen_t
                rate_limiter.record_request_duration(elapsed_gen)
                if last_usage:
                    actual_total = getattr(last_usage, "total_token_count", 0) or 0
                    if actual_total > 0:
                        rate_limiter.update_actual_tokens(actual_total, est_tokens, model)
                truncated = "MAX_TOKENS" in finish_reason.upper()
                parsed = parse_model_output("".join(chunks_text), truncated)
                if parsed is None:
                    raise ValueError(f"Unterminated/invalid JSON response (finish_reason={finish_reason or 'unknown'})")
                thoughts = getattr(last_usage, "thoughts_token_count", 0) if last_usage else 0
                think_note = f" · thinking: {thoughts:,} tok" if thoughts else ""
                cached_tok = getattr(last_usage, "cached_content_token_count", 0) if last_usage else 0
                if cached_tok:
                    think_note += f" · from cache: {cached_tok:,} tok"
                _log_ok(f"AI response received ({chars_received / 1024.0:.1f} KB in {elapsed_gen:.1f}s{think_note})")
                return parsed
            except state.APIError as e:
                rate_limiter.record_request_duration(time.monotonic() - start_gen_t)
                err_msg = str(e)
                cat, detail = describe_api_error(err_msg)
                _TS.last_api_error = f"{cat}: {detail}"
                if cache_name and ("cachedcontent" in err_msg.lower() or "cached_content" in err_msg.lower() or "not found" in err_msg.lower()):
                    if article_cache and cache_name == article_cache:
                        _drop_article_context_cache(model, batch[0][0])
                        article_cache = None
                        call_contents = content_parts + [batch_instruction]
                    cache_name = None
                    _GEMINI_PROMPT_CACHE.pop(
                        (model, hashlib.sha256(system_prompt.encode("utf-8", errors="ignore")).hexdigest()[:16]),
                        None,
                    )
                    continue
                if thinking_level and "thinking" in err_msg.lower():
                    _THINKING_REJECTED.add(model)
                    _log_warn(f"'{model}' rejected thinking level '{thinking_level}'", "Retrying with the model's default thinking.")
                    thinking_level = ""
                    continue
                if out_tokens > FALLBACK_OUTPUT_TOKENS and any(k in err_msg.lower() for k in ("max_output_tokens", "maxoutputtokens", "max output tokens")):
                    out_tokens = FALLBACK_OUTPUT_TOKENS
                    _log_warn(f"'{model}' rejected {MAX_OUTPUT_TOKENS:,} output tokens", f"Retrying with {out_tokens:,}.")
                    continue
                if is_model_access_error(err_msg, model):
                    # Restricted or unknown for this key: retrying cannot help, the next backup model takes over.
                    UNAVAILABLE_MODELS.add(model)
                    rate_limiter.release_refused_request(model, est_tokens)
                    _log_warn(f"'{model}' is not available to this API key",
                              "Skipped for the rest of the run; the next backup model takes over (if one is set).")
                    return None
                if is_no_free_quota_error(err_msg):
                    # The plan has no quota for this model (e.g. a free key and a paid-only model): skipped
                    # for the run, and shown as used up in the badge until the reset.
                    UNAVAILABLE_MODELS.add(model)
                    EXHAUSTED_MODELS.add(model)
                    _TS.last_api_error = f"Model Not Available: '{model}' has no quota on this API plan."
                    rate_limiter.note_quota_exhausted(model, err_msg, est_tokens)
                    _log_warn(f"'{model}' has no quota on this API plan",
                              "Your plan does not include this model (its quota is 0), so it is skipped; the next "
                              "backup model takes over. On the free plan, use 'Best Setup for the Free API' in AI & API Key.")
                    return None
                if is_daily_quota_error(err_msg):
                    EXHAUSTED_MODELS.add(model)
                    rate_limiter.note_quota_exhausted(model, err_msg, est_tokens)
                    _log_warn(f"Daily Quota Reached for '{model}'", _daily_quota_note(model, err_msg))
                    return None
                if not retry_after_api_error(err_msg, attempt, max_retries):
                    return None
            except Exception as e:
                rate_limiter.record_request_duration(time.monotonic() - start_gen_t)
                if len(batch) > 1 and any(k in str(e).lower() for k in ["timeout", "timed out", "unterminated", "eof"]):
                    cat, detail = describe_api_error(e)
                    _TS.last_api_error = f"{cat}: {detail}"
                    _log_warn(f"{cat} on multi-article batch", "Will split and retry each article individually for reliability.")
                    return None
                if not retry_after_api_error(e, attempt, max_retries):
                    return None
        return None
    finally:
        for up in uploaded_files:
            try:
                client.files.delete(name=up.name)
            except Exception:
                pass

def iter_document_parts(batch: List[Tuple[Path, List[Path]]], text_only: bool = False):
    """Provider-neutral content of a batch, file by file:
    ("text", text) | ("pdf", label, filename, base64) | ("image", label, mime, base64).
    text_only sends every file as extracted text (for endpoints without file support)."""
    image_count = 0
    for main_path, supps in batch:
        for fpath in [main_path] + supps:
            ext = fpath.suffix.lower()
            if text_only:
                yield ("text", document_as_text_part(fpath))
            elif ext == ".pdf":
                yield ("pdf", f"[Attached PDF: {fpath.name}]", fpath.name, base64.b64encode(pdf_for_upload(fpath).read_bytes()).decode("ascii"))
            if ext == ".pdf":
                tables_txt = tables_text_part(fpath)
                if tables_txt:
                    yield ("text", tables_txt)
            elif ext in (".png", ".jpg", ".jpeg"):
                yield ("image", f"[Attached Image: {fpath.name}]", SUPPORTED_EXTENSIONS[ext], base64.b64encode(fpath.read_bytes()).decode("ascii"))
            else:
                doc_text, figures = document_parts_with_figures(fpath)
                yield ("text", doc_text)
                for img in figures:
                    if image_count >= MAX_IMAGES_PER_REQUEST:
                        yield ("text", f"[Further figures of '{fpath.name}' omitted: per-request image limit reached]")
                        break
                    image_count += 1
                    yield ("image", figure_label(fpath, img), img["mime"], base64.b64encode(img["data"]).decode("ascii"))

def process_batch_with_claude(api_key: str, model: str, batch: List[Tuple[Path, List[Path]]], system_prompt: str, rate_limiter: RateLimiter, timeout_sec: int = 300, max_retries: int = 4, extra_instruction: str = "") -> Optional[Dict[str, Any]]:
    _log_step("Step 1/3 · Preparing", f"Encoding {len(batch)} article package(s) for Claude...")
    batch_instruction = build_batch_instruction(batch, system_prompt, include_system_prompt=False) + extra_instruction
    content_blocks: List[Dict[str, Any]] = []
    for part in iter_document_parts(batch):
        if part[0] == "text":
            content_blocks.append({"type": "text", "text": part[1]})
            continue
        kind, label, detail, b64 = part
        content_blocks.append({"type": "text", "text": label})
        if kind == "pdf":
            content_blocks.append({"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": b64}})
        else:
            content_blocks.append({"type": "image", "source": {"type": "base64", "media_type": detail, "data": b64}})
    content_blocks.append({"type": "text", "text": batch_instruction})
    est_tokens = estimate_batch_tokens(batch, system_prompt + "\n" + batch_instruction)

    headers = {"x-api-key": api_key, "anthropic-version": "2023-06-01", "content-type": "application/json"}
    use_prompt_cache = bool(system_prompt.strip())

    for attempt in range(max_retries):
        if _stop_new_work() or not rate_limiter.can_make_request(model):
            return None
        rate_limiter.wait_for_slot(estimated_tokens=est_tokens)
        _log_step(
            "Step 2/3 · AI Reading",
            f"Claude {_accent(model)} analyzing {len(batch)} article(s) {_dim(f'(Attempt {attempt + 1}/{max_retries})')}"
        )
        payload: Dict[str, Any] = {
            "model": model,
            "max_tokens": min(MAX_OUTPUT_TOKENS, 16384),
            "temperature": 0.0,
            "messages": [{"role": "user", "content": content_blocks}],
        }
        if use_prompt_cache:
            payload["system"] = [{"type": "text", "text": system_prompt, "cache_control": {"type": "ephemeral"}}]
        elif system_prompt.strip():
            payload["system"] = system_prompt
        try:
            start_gen_t = time.monotonic()
            rate_limiter.record_request(estimated_tokens=est_tokens, model=model)
            resp = requests.post("https://api.anthropic.com/v1/messages", headers=headers, json=payload, timeout=timeout_sec)
            rate_limiter.record_request_duration(time.monotonic() - start_gen_t)
            if resp.status_code == 400 and use_prompt_cache and "cache_control" in resp.text.lower():
                use_prompt_cache = False
                continue
            if resp.status_code in (429, 500, 502, 503, 529):
                if retry_after_api_error(f"HTTP {resp.status_code}", attempt, max_retries, resp.text, resp.headers.get("retry-after")):
                    continue
                return None
            resp.raise_for_status()
            body = resp.json()
            usage = body.get("usage", {})
            cache_read = usage.get("cache_read_input_tokens", 0) or 0
            actual_tok = (
                (usage.get("input_tokens", 0) or 0)
                + (usage.get("output_tokens", 0) or 0)
                + (usage.get("cache_creation_input_tokens", 0) or 0)
                + cache_read
            )
            if actual_tok > 0:
                rate_limiter.update_actual_tokens(actual_tok, est_tokens, model)
            text_out = "".join(b.get("text", "") for b in body.get("content", []) if b.get("type") == "text")
            parsed = parse_model_output(text_out, body.get("stop_reason") == "max_tokens")
            if parsed is None:
                raise ValueError(f"Unterminated/invalid JSON response (stop_reason={body.get('stop_reason')})")
            cache_note = f" · cache hit: {cache_read:,} tok" if cache_read > 0 else ""
            _log_ok(f"AI response received ({len(text_out) / 1024.0:.1f} KB in {time.monotonic() - start_gen_t:.1f}s{cache_note})")
            return parsed
        except Exception as e:
            rate_limiter.record_request_duration(time.monotonic() - start_gen_t)
            if not retry_after_api_error(e, attempt, max_retries):
                return None
    return None

def process_batch_with_openai(api_key: str, model: str, batch: List[Tuple[Path, List[Path]]], system_prompt: str, rate_limiter: RateLimiter, base_url: str = "https://api.openai.com/v1", timeout_sec: int = 300, max_retries: int = 4, prefer_text_pdf: bool = False, extra_instruction: str = "") -> Optional[Dict[str, Any]]:
    _log_step("Step 1/3 · Preparing", f"Preparing {len(batch)} article package(s)...")
    full_instruction = build_batch_instruction(batch, system_prompt) + extra_instruction

    def _build_blocks(use_text_pdf: bool) -> List[Dict[str, Any]]:
        blocks: List[Dict[str, Any]] = []
        for part in iter_document_parts(batch, text_only=use_text_pdf):
            if part[0] == "text":
                blocks.append({"type": "text", "text": part[1]})
                continue
            kind, label, detail, b64 = part
            blocks.append({"type": "text", "text": label})
            if kind == "pdf":
                blocks.append({"type": "file", "file": {"filename": detail, "file_data": f"data:application/pdf;base64,{b64}"}})
            else:
                blocks.append({"type": "image_url", "image_url": {"url": f"data:{detail};base64,{b64}"}})
        blocks.append({"type": "text", "text": full_instruction})
        return blocks

    use_text_mode = prefer_text_pdf
    use_json_format = not any(k in model.lower() for k in ("o1", "o3", "o4", "reasoner", "reasoning", "r1", ":free"))
    est_tokens = estimate_batch_tokens(batch, full_instruction)
    endpoint = base_url.rstrip("/") + "/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}

    for attempt in range(max_retries):
        if _stop_new_work() or not rate_limiter.can_make_request(model):
            return None
        rate_limiter.wait_for_slot(estimated_tokens=est_tokens)
        _log_step(
            "Step 2/3 · AI Reading",
            f"{_accent(model)} analyzing {len(batch)} article(s) {_dim(f'(Attempt {attempt + 1}/{max_retries})')}"
        )
        payload: Dict[str, Any] = {"model": model, "messages": [{"role": "user", "content": _build_blocks(use_text_mode)}]}
        if not any(k in model.lower() for k in ("o1", "o3", "o4", "reasoner", "reasoning", "r1")):
            payload["temperature"] = 0.0
        if use_json_format:
            payload["response_format"] = {"type": "json_object"}
        try:
            start_gen_t = time.monotonic()
            rate_limiter.record_request(estimated_tokens=est_tokens, model=model)
            resp = requests.post(endpoint, headers=headers, json=payload, timeout=timeout_sec)
            rate_limiter.record_request_duration(time.monotonic() - start_gen_t)
            if resp.status_code in (400, 422):
                if not use_text_mode:
                    use_text_mode = True
                    _log_warn("PDF Attachment Not Supported by Endpoint", "Automatically switching to extracted-text mode and retrying...")
                    continue
                if use_json_format:
                    use_json_format = False
                    _log_warn("JSON Mode Flag Not Supported by Model", "Retrying with standard prompt-enforced JSON output...")
                    continue
            if resp.status_code in (429, 500, 502, 503):
                if resp.status_code == 429 and is_daily_quota_error(resp.text):
                    cat, detail = describe_api_error(f"HTTP {resp.status_code} {resp.text}")
                    _TS.last_api_error = f"{cat}: {detail}"
                    EXHAUSTED_MODELS.add(model)
                    rate_limiter.note_quota_exhausted(model, resp.text, est_tokens)
                    _log_warn(f"Daily Quota Reached for '{model}'", _daily_quota_note(model, resp.text))
                    return None
                if retry_after_api_error(f"HTTP {resp.status_code}", attempt, max_retries, resp.text, resp.headers.get("retry-after")):
                    continue
                return None
            resp.raise_for_status()
            body = resp.json()
            actual_tok = body.get("usage", {}).get("total_tokens", 0) or 0
            if actual_tok > 0:
                rate_limiter.update_actual_tokens(actual_tok, est_tokens, model)
            raw_txt = body["choices"][0]["message"]["content"]
            parsed = parse_model_output(raw_txt, body["choices"][0].get("finish_reason") == "length")
            if parsed is None:
                raise ValueError(f"Unterminated/invalid JSON response (finish_reason={body['choices'][0].get('finish_reason')})")
            _log_ok(f"AI response received ({len(raw_txt) / 1024.0:.1f} KB in {time.monotonic() - start_gen_t:.1f}s)")
            return parsed
        except Exception as e:
            rate_limiter.record_request_duration(time.monotonic() - start_gen_t)
            if not retry_after_api_error(e, attempt, max_retries):
                return None
    return None

_QUOTA_WAIT_LOCK = threading.Lock()

_LAST_QUOTA_RESET = [0.0]

def next_quota_reset(provider: str) -> datetime.datetime:
    """Local time of the next daily quota reset (see api_usage), a few minutes later to be safe."""
    return api_usage.next_reset(provider) + datetime.timedelta(minutes=3)

def wait_for_quota_reset(rate_limiter: "RateLimiter", provider: str) -> bool:
    """Sleeps until the next daily reset, then clears the daily counters. False if the run was paused
    or reached its stop time meanwhile. Workers that hit the limit together wait once."""
    asked_at = time.time()
    with _QUOTA_WAIT_LOCK:
        if _LAST_QUOTA_RESET[0] > asked_at - 5:
            return True  # another worker has just waited for this reset
        reset_at = next_quota_reset(provider)
        if state.RUN_STOP_AT and reset_at >= state.RUN_STOP_AT:
            return False
        _log_warn(f"Daily quota used up · waiting until {reset_at.strftime('%d/%m %H:%M')} (quota reset)",
                  "The extraction goes on by itself with the same model. Keep the computer on; "
                  "Pause stops it, with everything done so far saved.")
        while datetime.datetime.now() < reset_at:
            if state.PAUSE_REQUESTED:
                return False
            time.sleep(1.0)
        for rl in list(_ALL_LIMITERS):
            with rl._lock:
                rl.state["date"] = datetime.date.today().isoformat()
                rl.state["requests_today"] = 0
                rl.state["requests_by_model"] = {}
                rl.state["tokens_today"] = 0
                rl.quota_exhausted = False
                rl.save_state()
        EXHAUSTED_MODELS.clear()
        _LAST_QUOTA_RESET[0] = time.time()
        _log_ok("New day of quota · continuing the extraction")
        return True

def process_batch(provider: str, api_key: str, gemini_client: Any, model: str, batch: List[Tuple[Path, List[Path]]], system_prompt: str, rate_limiter: RateLimiter, base_url: str = "", timeout_sec: int = 300, fallback_models: Optional[List[str]] = None, extra_instruction: str = "") -> Optional[Dict[str, Any]]:
    models_to_try = [model] + [m for m in (fallback_models or []) if m and m != model]
    while True:
        models_to_try = [m for m in models_to_try if m not in UNAVAILABLE_MODELS]
        if not models_to_try:
            _TS.last_api_error = ("Model Not Available: none of the selected models is available to this API key. "
                                  "Choose another model in AI & API Key.")
            return None
        # A model whose daily cap or provider quota is used up is skipped: the next one has its own.
        active_models = [m for m in models_to_try if m not in EXHAUSTED_MODELS and rate_limiter.can_make_request(m)]
        if active_models:
            for idx, current_model in enumerate(active_models):
                if _stop_new_work():
                    return None
                if idx > 0 or current_model != model:
                    _log_warn(f"Using Backup Model '{current_model}'", "Rolling over to a backup model with separate quota/capacity."
                              + (f" It is weaker than '{model}': its articles are flagged WEAKER_MODEL in Review_Flags."
                                 if is_weaker_model(current_model, model) else ""))
                if provider == "gemini":
                    result = process_batch_with_gemini(gemini_client, current_model, batch, system_prompt, rate_limiter, extra_instruction=extra_instruction)
                elif provider == "claude":
                    result = process_batch_with_claude(api_key, current_model, batch, system_prompt, rate_limiter, timeout_sec=timeout_sec, extra_instruction=extra_instruction)
                else:
                    url = base_url or PROVIDER_DEFAULT_URLS.get(provider, "https://api.openai.com/v1")
                    result = process_batch_with_openai(api_key, current_model, batch, system_prompt, rate_limiter, base_url=url, timeout_sec=timeout_sec, prefer_text_pdf=(provider in ("deepseek", "custom")), extra_instruction=extra_instruction)
                if result is not None:
                    _TS.last_used_model = f"{provider} / {current_model}"
                    _TS.req_count += 1
                    return result
                if not rate_limiter.can_make_request():
                    break
        quota_out = not any(m not in EXHAUSTED_MODELS and rate_limiter.can_make_request(m) for m in models_to_try)
        if not quota_out:
            return None
        if state.WAIT_FOR_QUOTA and not _stop_new_work() and wait_for_quota_reset(rate_limiter, provider):
            continue
        rate_limiter.quota_exhausted = True
        return None
