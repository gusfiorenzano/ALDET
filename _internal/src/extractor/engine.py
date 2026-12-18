#!/usr/bin/env python3
"""
ALDET extraction engine.

Runs one extraction job: reads the articles, asks the AI provider, checks the answers and writes
the 6-sheet Excel workbook + UTF-8 CSV. Multi-provider AI engine with RPM/TPM/RPD rate control,
model fallback, Ctrl+C pause/resume, scheduled start/stop windows, Pilot Mode and failed-article
retry.

The job's settings (prompt, columns, schema, AI model, limits) come from extractor.job.CONFIG,
which the generated script in <project>/_internal/generated_scripts/ fills in before importing
this module. Map of the engine modules: ARCHITECTURE.md.
"""

import argparse
import datetime
import json
import os
import signal
import sys
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import openpyxl

import api_usage
from aldet_shared import gemini_model_ids, validate_http_url, weak_articles_in_report
from extractor import state
from extractor.util import sanitize_filename_for_upload
from extractor.console import (
    _banner, _bold, _brand, _dim, _divider, _err, _log_err, _log_ok, _log_step, _log_warn, _ok, _TS, print,
)
from extractor.config import (
    AUDIT_SAMPLE_PERCENT, AUTO_PARALLEL_CAP, AUTO_PARALLEL_MIN_RPM, AUTO_RETRY_WAITS_SEC, DEFAULT_BASE_URL, DEFAULT_BATCH_SIZE,
    DEFAULT_FALLBACK_MODELS, DEFAULT_INPUT_DIR, DEFAULT_MODEL, DEFAULT_PROVIDER, EMBEDDED_OPERATIONAL_PROMPT,
    ENUMERATE_FIRST, EXCEL_OUTPUT, FAILED_FILE, FREE_TIER_DAILY_LIMIT, FREE_TIER_RPM, FREE_TIER_TPM,
    HTTP_TIMEOUT_MS, MAX_BATCH_EST_TOKENS, MAX_BATCH_SIZE_MB, MAX_PARALLEL_ARTICLES, PROVIDER_ENV_KEYS,
    STATE_FILE, SUPPORTED_PROVIDERS,
)
from extractor.control import (
    _handle_pause_signal, _stop_new_work, _watch_pause_file, ACTIVE_FALLBACK_MODELS, describe_api_error, EXHAUSTED_MODELS, UNAVAILABLE_MODELS, is_weaker_model,
    is_retryable_failure, parse_schedule_time, wait_until_start_time,
)
from extractor.ratelimit import RateLimiter
from extractor.inputs import build_smart_batches, catalog_input_files
from extractor.ai_json import split_batch_extraction_by_paper
from extractor.article_cache import load_cached_article, save_cached_article
from extractor.providers import process_batch, release_uploads, wait_for_quota_reset
from extractor.workbook import ExcelManager, existing_article_files, sample_human_verification
from extractor.progress import (
    clear_failed_file, clock, format_duration, format_eta, load_failed_log, record_failed_file, render_progress_bar,
)
from extractor.completion import complete_missing_records, NO_SCREENING_INSTRUCTION, PLAN_INSTRUCTION


def main():
    signal.signal(signal.SIGINT, _handle_pause_signal)
    signal.signal(signal.SIGTERM, _handle_pause_signal)
    if os.environ.get("ALDET_PAUSE_FILE"):
        threading.Thread(target=_watch_pause_file, args=(os.environ["ALDET_PAUSE_FILE"],), daemon=True).start()

    parser = argparse.ArgumentParser(description="Automated Academic Data Extractor (Multi-Provider AI + 6-Sheet Excel)")
    parser.add_argument("--provider", type=str, default=DEFAULT_PROVIDER, choices=SUPPORTED_PROVIDERS)
    parser.add_argument("--base-url", type=str, default=DEFAULT_BASE_URL)
    parser.add_argument("--input-dir", type=str, default=DEFAULT_INPUT_DIR)
    parser.add_argument("--output", type=str, default=EXCEL_OUTPUT)
    parser.add_argument("--state-file", type=str, default=STATE_FILE)
    parser.add_argument("--failed-file", type=str, default=FAILED_FILE)
    parser.add_argument("--reset-state", action="store_true")
    parser.add_argument("--max-articles", type=int, default=0)
    parser.add_argument("--retry-failed-only", action="store_true")
    parser.add_argument("--start-at", type=str, default=None)
    parser.add_argument("--stop-at", type=str, default=None)
    parser.add_argument("--model", type=str, default=DEFAULT_MODEL)
    parser.add_argument("--fallback-models", type=str, default=",".join(DEFAULT_FALLBACK_MODELS))
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE)
    parser.add_argument("--max-batch-mb", type=float, default=MAX_BATCH_SIZE_MB)
    parser.add_argument("--max-batch-tokens", type=int, default=MAX_BATCH_EST_TOKENS)
    parser.add_argument("--timeout-sec", type=int, default=HTTP_TIMEOUT_MS // 1000)
    parser.add_argument("--daily-limit", type=int, default=FREE_TIER_DAILY_LIMIT)
    parser.add_argument("--rpm", type=int, default=FREE_TIER_RPM)
    parser.add_argument("--tpm", type=int, default=FREE_TIER_TPM)
    parser.add_argument("--workers", type=int, default=0, help="Articles extracted at the same time (0 = automatic)")
    parser.add_argument("--audit-sample", action="store_true")
    parser.add_argument("--audit-percent", type=int, default=AUDIT_SAMPLE_PERCENT)
    parser.add_argument("--audit-seed", type=int, default=42)
    parser.add_argument("--single-file", type=str, default=None)
    parser.add_argument("--trim-references", dest="trim_references", action="store_true", default=True)
    parser.add_argument("--no-trim-references", dest="trim_references", action="store_false")
    parser.add_argument("--on-duplicate", choices=["skip", "replace", "version"], default="skip",
                        help="Article already in the spreadsheet: skip it, replace its rows, or keep both")
    parser.add_argument("--no-article-cache", dest="article_cache", action="store_false", default=True,
                        help="Ask the AI again even for articles this project has already read with this prompt")
    parser.add_argument("--no-ai-evidence", dest="ai_evidence", action="store_false", default=True,
                        help="No extra AI request for Evidence ALDET cannot locate in the article text")
    parser.add_argument("--tables-as-text", dest="tables_as_text", action="store_true",
                        help="Also send the table pages of each PDF as aligned text (more tokens, same number of requests)")
    parser.add_argument("--no-screening", dest="skip_screening", action="store_true",
                        help="Extract every article without judging its eligibility (all written as Included)")
    parser.add_argument("--plan-model", type=str, default="",
                        help="Model for the record list and the completeness check (default: --model)")
    parser.add_argument("--plan-rpm", type=int, default=0)
    parser.add_argument("--plan-tpm", type=int, default=0)
    parser.add_argument("--plan-daily-limit", type=int, default=0)
    parser.add_argument("--fallback-daily-limits", type=str, default="",
                        help="Daily request cap of each backup model, 'model=N,...' (default: --daily-limit each)")
    parser.add_argument("--wait-for-quota", action="store_true",
                        help="When the daily quota runs out, wait for the reset and go on with the same model")
    parser.add_argument("--redo-weak", action="store_true",
                        help="Extract again only the articles the Quality_Report marks as incomplete or poorly verified")
    args = parser.parse_args()


    state.ON_DUPLICATE = "replace" if args.redo_weak else args.on_duplicate
    state.WAIT_FOR_QUOTA = bool(args.wait_for_quota)
    state.TRIM_PDF_REFERENCES = bool(args.trim_references)
    state.USE_ARTICLE_CACHE = bool(args.article_cache)
    state.AI_EVIDENCE = bool(args.ai_evidence)
    state.SKIP_SCREENING = bool(args.skip_screening)
    state.MAIN_MODEL = args.model
    state.TABLES_AS_TEXT = bool(args.tables_as_text)

    if args.audit_sample:
        sample_human_verification(excel_path=args.output, seed=args.audit_seed, percent=args.audit_percent)
        return

    if args.reset_state and os.path.exists(args.state_file):
        # A new spreadsheet starts with no article done, but the requests already sent today
        # still count against the provider's daily quota: keep that count.
        kept: Dict[str, Any] = {}
        try:
            with open(args.state_file, "r", encoding="utf-8") as f:
                old = json.load(f)
            if old.get("date") == datetime.date.today().isoformat():
                kept = {k: old[k] for k in ("date", "requests_today", "tokens_today", "requests_by_model") if k in old}
        except Exception:
            pass
        os.remove(args.state_file)
        if kept:
            with open(args.state_file, "w", encoding="utf-8") as f:
                json.dump({**kept, "processed_files": {}}, f, indent=2)
        print(f"[Reset] Started a new state file for '{args.state_file}' (today's request count kept).")

    if args.base_url and not validate_http_url(args.base_url):
        print("ERROR: --base-url must be a valid http:// or https:// URL.")
        sys.exit(1)

    env_key_name = PROVIDER_ENV_KEYS.get(args.provider, "GEMINI_API_KEY")
    api_key = os.environ.get(env_key_name)
    if not api_key and args.provider == "custom" and any(h in (args.base_url or "").lower() for h in ("localhost", "127.0.0.1")):
        api_key = "local-no-key"
    if not api_key:
        print(f"ERROR: {env_key_name} not found. Add it in ALDET's AI & API Key step.")
        sys.exit(1)

    start_dt = parse_schedule_time(args.start_at) if args.start_at else None
    stop_dt = parse_schedule_time(args.stop_at, reference=start_dt or datetime.datetime.now()) if args.stop_at else None
    state.RUN_STOP_AT = stop_dt
    if start_dt and not wait_until_start_time(start_dt):
        return

    gemini_client = None
    if args.provider == "gemini":
        try:
            from google import genai as _genai
            from google.genai import types as _types
            from google.genai.errors import APIError as _APIError
            state.genai = _genai
            state.types = _types
            state.APIError = _APIError
        except ImportError:
            print("ERROR: Package 'google-genai' not found. Install it with: pip install google-genai")
            sys.exit(1)
        gemini_client = state.genai.Client(api_key=api_key, http_options=state.types.HttpOptions(timeout=max(60, args.timeout_sec) * 1000))

    rate_limiter = RateLimiter(rpm=args.rpm, tpm=args.tpm, daily_limit=args.daily_limit, state_file=args.state_file,
                               provider=args.provider, api_key=api_key)
    excel_manager = ExcelManager(args.output)
    system_prompt = EMBEDDED_OPERATIONAL_PROMPT + (NO_SCREENING_INSTRUCTION if state.SKIP_SCREENING else "")
    fallback_list = [m.strip() for m in (args.fallback_models or "").split(",") if m.strip()]
    if state.WAIT_FOR_QUOTA:
        fallback_list = []  # same model every day: no backup model
    ACTIVE_FALLBACK_MODELS[:] = fallback_list
    # Models whose daily quota the provider already refused today: skip them instead of
    # spending a request (and an RPM slot) to hear it again.
    used_up_today = [m for m in [args.model] + fallback_list
                     if api_usage.exhausted_today(args.provider, m, api_key)]
    EXHAUSTED_MODELS.update(used_up_today)
    # Each model has its own daily quota: the main model's cap is --daily-limit, a backup's its own.
    backup_caps: Dict[str, int] = {}
    for part in (args.fallback_daily_limits or "").split(","):
        name, _, num = part.rpartition("=")
        if name.strip() and num.strip().isdigit():
            backup_caps[name.strip()] = int(num)
    rate_limiter.set_models({args.model: args.daily_limit,
                             **{m: backup_caps.get(m, args.daily_limit) for m in fallback_list if m != args.model}},
                            EXHAUSTED_MODELS)
    plan_model = (args.plan_model or "").strip()
    # Models missing from the key's model list (retired, misspelled): skipped without spending a request.
    # Listed models the key may not use (released to some users only) are skipped at their first refusal.
    not_available: List[str] = []
    if args.provider == "gemini":
        key_models = gemini_model_ids(api_key)
        if key_models:
            not_available = [m for m in dict.fromkeys([args.model] + fallback_list + ([plan_model] if plan_model else []))
                             if m not in key_models]
            UNAVAILABLE_MODELS.update(not_available)
            if plan_model in not_available:
                plan_model = ""
            if all(m in not_available for m in [args.model] + fallback_list):
                print("ERROR: None of the selected models is available to this Gemini API key: "
                      + ", ".join(not_available) + ".")
                print("Choose another model in AI & API Key (the connection test lists the models this key can use).")
                sys.exit(1)
    plan_limiter: Optional[RateLimiter] = None
    if plan_model and plan_model != args.model:
        # Separate daily quota per model: the record-list model gets its own counters.
        plan_limiter = RateLimiter(rpm=args.plan_rpm or args.rpm, tpm=args.plan_tpm or args.tpm,
                                   daily_limit=args.plan_daily_limit or args.daily_limit,
                                   state_file=str(Path(args.state_file).with_suffix("")) + ".plan_model.json",
                                   provider=args.provider, api_key=api_key)
        plan_limiter.set_models({plan_model: args.plan_daily_limit or args.daily_limit}, EXHAUSTED_MODELS)
    else:
        plan_model = ""

    input_dir = Path(args.input_dir)
    if not args.single_file:
        if not input_dir.exists():
            input_dir.mkdir(parents=True, exist_ok=True)
            print(f"[Notice] Created missing input directory '{args.input_dir}/'.")
            print(f"Please place your articles and supplementary files in '{args.input_dir}/' and run again.")
            return
        main_papers, main_to_supps = catalog_input_files(input_dir)
        if not main_papers:
            print(f"[Notice] No supported article files found in '{args.input_dir}/'.")
            print(f"Please place your articles and supplementary files in '{args.input_dir}/' and run again.")
            return
    else:
        sp = Path(args.single_file)
        if not sp.exists():
            print(f"ERROR: Single file '{args.single_file}' not found.")
            sys.exit(1)
        main_papers = [sp]
        main_to_supps = {sp.name: []}

    failed_map = load_failed_log(args.failed_file)
    pending_papers, already_done = [], 0
    weak: Dict[str, str] = {}
    if args.redo_weak:
        weak = weak_articles_in_report(excel_manager.excel_path)
        if not weak:
            print("[Notice] The Quality_Report of this spreadsheet marks no article as incomplete or poorly verified: nothing to extract again.")
            return
        state.USE_ARTICLE_CACHE = False  # the saved extraction is the weak one
        print(f"[Notice] Extracting again {len(weak)} article(s) marked in the Quality_Report (their rows are replaced):")
        for fn_w, why in sorted(weak.items()):
            print(f"    - {fn_w}: {why}")
    for mp in main_papers:
        if args.redo_weak:
            if mp.name in weak:
                pending_papers.append(mp)
            else:
                already_done += 1
        elif mp.name in rate_limiter.state["processed_files"]:
            already_done += 1
        elif args.retry_failed_only and mp.name not in failed_map:
            continue
        else:
            pending_papers.append(mp)
    if state.ON_DUPLICATE == "skip" and pending_papers and excel_manager.excel_path.exists():
        # Same file already written to this spreadsheet: skip it before any AI request.
        try:
            _wb_chk = openpyxl.load_workbook(excel_manager.excel_path, read_only=True)
            try:
                in_sheet = existing_article_files(_wb_chk)
            finally:
                _wb_chk.close()
        except Exception:
            in_sheet = {}
        skipped_dup = [mp for mp in pending_papers if mp.name in in_sheet]
        if skipped_dup:
            pending_papers = [mp for mp in pending_papers if mp.name not in in_sheet]
            for mp in skipped_dup:
                rate_limiter.mark_processed(mp.name)
            already_done += len(skipped_dup)
            print(f"[Notice] {len(skipped_dup)} article(s) already in this spreadsheet were skipped "
                  f"(choose Replace or Keep both to extract them again).")
    if args.max_articles and args.max_articles > 0:
        pending_papers = pending_papers[:args.max_articles]

    # Articles this project already read with this same prompt (in any earlier run, for any
    # spreadsheet) come from the article cache: no AI request, no tokens.
    # A reading by a weaker model (or another model of unknown strength) is not reused: the article is
    # extracted again with this run's model.
    cached_hits: List[Tuple[Path, List[Path], Dict[str, Any], str]] = []
    cache_weaker: List[str] = []
    if state.USE_ARTICLE_CACHE:
        still_pending = []
        for mp in pending_papers:
            supps_mp = list(main_to_supps.get(mp.name, []))
            hit = load_cached_article(mp, supps_mp, system_prompt)
            if hit and is_weaker_model(hit[1], args.model, unknown_is_weaker=True):
                cache_weaker.append(hit[1])
                hit = None
            if hit:
                cached_hits.append((mp, supps_mp, hit[0], hit[1]))
            else:
                still_pending.append(mp)
        pending_papers = still_pending

    batches = build_smart_batches(pending_papers, main_to_supps, len(system_prompt), max(1, args.batch_size), args.max_batch_mb, args.max_batch_tokens)

    _banner(
        "ALDET  ·  DATA EXTRACTION RUNNING",
        "Press Ctrl+C anytime to pause safely · progress saved per article",
        badge=args.provider.upper(),
    )
    print()
    print(f"    {_dim('AI Engine   ')} {_bold(args.provider.upper())} {_dim('→')} {_brand(args.model)}   {_dim('(Fallback: ' + (', '.join(fallback_list) if fallback_list else 'Disabled') + ')')}")
    if not_available:
        print(f"    {_dim('Not usable  ')} {_bold(', '.join(not_available))}  "
              f"{_dim('(not available to this API key · skipped)')}")
    if used_up_today:
        print(f"    {_dim('Quota       ')} {_bold('used up today: ' + ', '.join(used_up_today))}  "
              f"{_dim('(skipped until the reset at ' + api_usage.next_reset(args.provider).strftime('%H:%M') + ')')}")
    if plan_model:
        print(f"    {_dim('Record list ')} {_brand(plan_model)}  {_dim('(record list and completeness check; ' + args.model + ' fills the values and Evidence)')}")
    if state.TABLES_AS_TEXT:
        print(f"    {_dim('Tables      ')} {_bold('table pages also sent as text')}  {_dim('(more tokens per article, same requests)')}")
    if state.SKIP_SCREENING:
        print(f"    {_dim('Screening   ')} {_bold('skipped')}  {_dim('(every article is extracted and written as Included)')}")
    if state.WAIT_FOR_QUOTA:
        print(f"    {_dim('Quota       ')} {_bold('waits for the daily reset and continues')}  {_dim('(same model, no backup model)')}")
    print(f"    {_dim('Queue       ')} {_ok(f'{already_done} done')}  {_dim('·')}  {_bold(f'{len(pending_papers)} queued')}  {_dim(f'({len(batches)} batch(es))')}"
          + (f"  {_dim('·')}  {_ok(f'{len(cached_hits)} already read (cache)')}" if cached_hits else ""))
    print(f"    {_dim('Output      ')} {args.output}  {_dim('(+ .csv copy)')}")
    print(f"    {_dim('Started     ')} {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"
          + (f"  {_dim('·')}  {_dim('scheduled stop ' + stop_dt.strftime('%Y-%m-%d %H:%M'))}" if stop_dt else ""))
    workers = int(args.workers or 0)
    if workers <= 0:
        workers = 1 if int(args.rpm) < AUTO_PARALLEL_MIN_RPM else min(AUTO_PARALLEL_CAP, max(1, int(args.rpm) // 3))
    workers = max(1, min(MAX_PARALLEL_ARTICLES, workers, len(batches) or 1))
    if workers > 1:
        print(f"    {_dim('Parallel    ')} {_bold(f'{workers} articles at a time')}  {_dim(f'(within {args.rpm} requests/min · lines tagged [#batch])')}")
    print()
    print(_divider())

    processed_count = 0
    failed_session: List[Tuple[str, str]] = []
    batches_completed = 0
    session_start_t = time.time()
    skipped_for_retry: List[Tuple[Path, List[Path]]] = []
    total_session_articles = len(pending_papers)
    total_batches = len(batches)
    target_total = (already_done + total_session_articles + len(cached_hits)) if (args.max_articles and args.max_articles > 0) else len(main_papers)
    stop_reason = "completed"

    if cached_hits:
        print()
        _log_step("Article cache", f"{len(cached_hits)} article(s) already read by this project with this prompt: reusing them (no AI request)")
        for mp, supps_mp, pdata, model_c in cached_hits:
            excel_manager.append_data(pdata, mp, supps_mp, model_used=(model_c or f"{args.provider} / {args.model}") + " (cache)")
            rate_limiter.mark_processed(mp.name)
            clear_failed_file(args.failed_file, mp.name)
            already_done += 1
        _log_ok(f"{len(cached_hits)} article(s) written from the cache · {already_done}/{target_total} articles saved")
    if cache_weaker:
        _log_step("Article cache", f"{len(cache_weaker)} article(s) in the cache were read by another model "
                                   f"({', '.join(sorted(set(cache_weaker)))}): extracting them again with {args.model}")
        print(_divider())

    def _overall_progress_line(done_batches: int) -> str:
        bar = render_progress_bar(already_done + processed_count, target_total)
        rem = max(0, total_session_articles - processed_count)
        if rem == 0:
            eta_label = _ok("Done!")
        elif processed_count > 0:
            avg_s = (time.time() - session_start_t) / float(processed_count)
            eta_label = _dim(f"ETA: {format_eta(avg_s * rem)}")
        else:
            eta_label = _dim("ETA: calculating...")
        return f"{bar}  {_dim(f'· Batches {done_batches}/{total_batches} ·')}  {eta_label}"

    def _ai_for(main_path: Path, supps: List[Path]) -> Any:
        return lambda extra: process_batch(
            args.provider, api_key, gemini_client, args.model, [(main_path, supps)], system_prompt, rate_limiter,
            args.base_url, args.timeout_sec, fallback_list, extra_instruction=extra)

    def _plan_ai_for(main_path: Path, supps: List[Path]) -> Any:
        """Record list and completeness check: the --plan-model when set, else the extraction model.
        If the plan model fails or its quota is used up (and the run does not wait), the extraction model answers."""
        main_ai = _ai_for(main_path, supps)
        if not plan_model or plan_limiter is None:
            return main_ai

        def _call(extra: str) -> Any:
            if not _stop_new_work() and (plan_limiter.can_make_request() or state.WAIT_FOR_QUOTA):
                res = process_batch(args.provider, api_key, gemini_client, plan_model, [(main_path, supps)], system_prompt,
                                    plan_limiter, args.base_url, args.timeout_sec, [], extra_instruction=extra)
                if res is not None:
                    _TS.plan_model_used = plan_model
                    return res
                if _stop_new_work():
                    return None
                _log_warn(f"Record-list model '{plan_model}' did not answer", f"Using {args.model} for this step.")
            return main_ai(extra)
        return _call

    def _model_label() -> str:
        used = _TS.last_used_model or f"{args.provider} / {args.model}"
        if getattr(_TS, "plan_model_used", ""):
            used += f" (record list: {_TS.plan_model_used})"
        return used

    def _run_batch(b_idx: int, batch: List[Tuple[Path, List[Path]]]) -> Tuple[Optional[List[Tuple[Path, List[Path], Optional[Dict[str, Any]]]]], str, str]:
        """Worker thread: asks the AI for one batch and completes its records. Returns
        (papers, failure reason, model used); the main thread writes Excel and the state."""
        _TS.tag = _dim(f"[#{b_idx}]") if workers > 1 else ""
        _TS.last_api_error = ""
        _TS.last_used_model = ""
        _TS.finishing = not state.PAUSE_REQUESTED
        _TS.dropped = False
        _TS.req_count, _TS.tok_count = 0, 0
        _TS.plan_model_used = ""
        try:
            if ENUMERATE_FIRST and len(batch) == 1:
                batch_ext = _plan_ai_for(*batch[0])(PLAN_INSTRUCTION)
            else:
                batch_ext = process_batch(args.provider, api_key, gemini_client, args.model, batch, system_prompt, rate_limiter, args.base_url, args.timeout_sec, fallback_list)
            if not batch_ext:
                return None, _TS.last_api_error or "AI provider returned an empty or failed response", ""
            per_paper = split_batch_extraction_by_paper(batch_ext, batch)
            papers: List[Tuple[Path, List[Path], Optional[Dict[str, Any]]]] = []
            for main_path, supps in batch:
                pdata = per_paper.get(main_path.name, {})
                if not pdata.get("Screening") and not pdata.get("Database") and len(batch) > 1:
                    papers.append((main_path, supps, None))  # retried on its own later
                    continue
                done_pdata = complete_missing_records(pdata, main_path, _ai_for(main_path, supps), _plan_ai_for(main_path, supps),
                                                      supplement_paths=supps)
                if _TS.dropped:
                    break  # dropped by a pause: this and the next articles are redone next run
                done_pdata["_cost"] = {"requests": _TS.req_count, "tokens": _TS.tok_count}
                papers.append((main_path, supps, done_pdata))
            if not papers and _TS.dropped:
                return None, "Paused", ""
            return papers, "", _model_label()
        finally:
            release_uploads(gemini_client, [fp for m, sp in batch for fp in [m] + list(sp)])
            _TS.tag = ""
            _TS.finishing = False

    batch_queue = list(enumerate(batches, 1))
    batch_queue.reverse()  # pop() takes the next batch
    stop_announced = False
    in_flight: Dict[Any, Tuple[int, List[Tuple[Path, List[Path]]]]] = {}
    batch_started: Dict[int, float] = {}  # batch number -> time.time() when it was sent
    pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="aldet-article")
    try:
        while True:
            if state.PAUSE_REQUESTED and stop_reason == "completed":
                stop_reason = "paused"
            while len(in_flight) < workers and stop_reason == "completed":
                if state.PAUSE_REQUESTED:
                    stop_reason = "paused"
                    break
                if stop_dt and datetime.datetime.now() >= stop_dt:
                    stop_reason = "scheduled_stop"
                    break
                if not batch_queue:
                    break
                if not rate_limiter.can_make_request():
                    if state.WAIT_FOR_QUOTA:
                        if in_flight:
                            break  # the articles in progress wait for the reset themselves
                        if wait_for_quota_reset(rate_limiter, args.provider):
                            continue
                        stop_reason = "paused" if state.PAUSE_REQUESTED else "daily_limit"
                        break
                    stop_reason = "daily_limit"
                    break
                b_idx, batch = batch_queue.pop()
                print()
                batch_started[b_idx] = time.time()
                print(f"  {_bold(f'BATCH {b_idx}/{total_batches}')}   {_dim(f'started {clock()} ·')}  {_overall_progress_line(batches_completed)}")
                for p_idx, (m_path, s_paths) in enumerate(batch, 1):
                    s_list = ", ".join(sanitize_filename_for_upload(s.name) for s in s_paths) if s_paths else "None"
                    print(f"    {_dim(f'Article {p_idx}:')} {_bold(sanitize_filename_for_upload(m_path.name))}   {_dim(f'(Supplements: {s_list})')}")
                print()
                in_flight[pool.submit(_run_batch, b_idx, batch)] = (b_idx, batch)
            if stop_reason != "completed" and in_flight and not stop_announced:
                stop_announced = True
                _log_warn(
                    f"PAUSING — finishing {len(in_flight)} article(s) in progress",
                    "Each one is saved to Excel as soon as it finishes; then the extraction stops.",
                )
            if not in_flight:
                break
            # Short timeout: keeps Ctrl+C / the Pause button responsive while workers run.
            finished, _ = wait(list(in_flight), timeout=0.5, return_when=FIRST_COMPLETED)
            for fut in finished:
                b_idx, batch = in_flight.pop(fut)
                took = _dim(f"· took {format_duration(time.time() - batch_started.get(b_idx, time.time()))}")
                try:
                    papers, reason, model_used = fut.result()
                except Exception as e:
                    cat, detail = describe_api_error(e)
                    _log_err(f"Unexpected Batch Error ({cat})", detail)
                    if len(batch) > 1:
                        _log_warn("Recovering batch", "Queued these articles for individual retry.")
                        skipped_for_retry.extend(batch)
                    else:
                        fn0 = batch[0][0].name
                        record_failed_file(args.failed_file, fn0, f"{cat}: {detail}")
                        failed_session.append((fn0, f"{cat}: {detail}"))
                    continue
                if papers is None:
                    if _stop_new_work() or not rate_limiter.can_make_request():
                        continue  # stopped, not failed: the articles stay queued for the next run
                    if len(batch) > 1:
                        _log_warn(f"Batch {b_idx} did not complete ({reason[:120]})", "Queued these articles to be retried individually at the end of the run.")
                        skipped_for_retry.extend(batch)
                    else:
                        fn0 = batch[0][0].name
                        record_failed_file(args.failed_file, fn0, reason)
                        failed_session.append((fn0, reason))
                        _log_err(f"Failed: '{sanitize_filename_for_upload(fn0)}'  {took}", reason + (" (ALDET tries it again at the end of the run)" if is_retryable_failure(reason) else ""))
                    continue
                for main_path, supps, pdata in papers:
                    fn = main_path.name
                    if pdata is None:
                        _log_warn(f"No data returned for '{sanitize_filename_for_upload(fn)}' in batch", "Queued for an individual retry.")
                        skipped_for_retry.append((main_path, supps))
                        continue
                    _log_step("Step 3/3 · Saving", f"Writing '{sanitize_filename_for_upload(fn)}' to Excel & CSV...")
                    save_cached_article(main_path, supps, system_prompt, json.loads(json.dumps(pdata, default=str)), model_used or f"{args.provider} / {args.model}")
                    excel_manager.append_data(pdata, main_path, supps, model_used=model_used or f"{args.provider} / {args.model}")
                    rate_limiter.mark_processed(fn)
                    clear_failed_file(args.failed_file, fn)
                    processed_count += 1
                    api_usage.record_article_saved()
                    n_rec = len(pdata.get("Database", []))
                    _log_ok(f"Saved '{sanitize_filename_for_upload(fn)}' — {_bold(f'{n_rec} record(s)')} written · {already_done + processed_count}/{target_total} articles saved  {took}")
                batches_completed += 1
                print(f"  {_dim(f'Batch {b_idx}/{total_batches} finished at {clock()}')} {took}  {_overall_progress_line(batches_completed)}")
                print(_divider())
    finally:
        pool.shutdown(wait=True)

    def _extract_one_again(main_path: Path, supps: List[Path]) -> bool:
        """Main thread: one more full attempt at one article. Saves it and returns True on success."""
        fn = main_path.name
        t0 = time.time()
        _TS.last_api_error = ""
        _TS.finishing = True
        _TS.dropped = False
        try:
            try:
                _TS.req_count, _TS.tok_count = 0, 0
                _TS.plan_model_used = ""
                single_ext = _plan_ai_for(main_path, supps)(PLAN_INSTRUCTION if ENUMERATE_FIRST else "")
                if single_ext:
                    single_ext = complete_missing_records(single_ext, main_path, _ai_for(main_path, supps), _plan_ai_for(main_path, supps),
                                                          supplement_paths=supps)
                    single_ext["_cost"] = {"requests": _TS.req_count, "tokens": _TS.tok_count}
            finally:
                _TS.finishing = False
                release_uploads(gemini_client, [main_path] + list(supps))
        except Exception as e:
            cat, detail = describe_api_error(e)
            _TS.last_api_error = f"{cat}: {detail}"
            single_ext = None
        if not single_ext or _TS.dropped:
            return False
        _log_step("Step 3/3 · Saving", f"Writing '{sanitize_filename_for_upload(fn)}' to Excel & CSV...")
        save_cached_article(main_path, supps, system_prompt, json.loads(json.dumps(single_ext, default=str)), _model_label())
        excel_manager.append_data(single_ext, main_path, supps, model_used=_model_label())
        rate_limiter.mark_processed(fn)
        clear_failed_file(args.failed_file, fn)
        api_usage.record_article_saved()
        n_rec = len(single_ext.get("Database", []))
        _log_ok(f"Recovered '{sanitize_filename_for_upload(fn)}' — {_bold(f'{n_rec} record(s)')} saved · {already_done + processed_count + 1}/{target_total} articles saved  {_dim(f'· took {format_duration(time.time() - t0)}')}")
        return True

    def _retry_wait(seconds: int) -> bool:
        """Waits before a retry round; False if the run must stop instead (pause, stop time)."""
        end_t = time.time() + seconds
        while time.time() < end_t:
            if state.PAUSE_REQUESTED or (stop_dt and datetime.datetime.now() >= stop_dt):
                return False
            time.sleep(0.5)
        return True

    # Retry phase: articles split out of multi-article batches, then every article that failed for a
    # temporary reason, in up to len(AUTO_RETRY_WAITS_SEC) rounds with a growing pause before each.
    paths_by_name = {m.name: (m, list(sp)) for b in batches for m, sp in b}
    retry_queue: List[str] = []
    for m, _sp in skipped_for_retry:
        if m.name not in retry_queue:
            retry_queue.append(m.name)
    final_failures: Dict[str, str] = {}
    for fn, reason in failed_session:
        if is_retryable_failure(reason) and fn in paths_by_name:
            if fn not in retry_queue:
                retry_queue.append(fn)
        else:
            final_failures[fn] = reason
    no_wait_first = {m.name for m, _sp in skipped_for_retry}
    round_no = 0
    while retry_queue and stop_reason == "completed" and not state.PAUSE_REQUESTED and round_no < len(AUTO_RETRY_WAITS_SEC):
        wait_s = 0 if round_no == 0 and set(retry_queue) <= no_wait_first else AUTO_RETRY_WAITS_SEC[round_no]
        round_no += 1
        print()
        print(f"  {_bold(f'RETRYING {len(retry_queue)} FAILED ARTICLE(S)')}  {_dim(f'· automatic round {round_no}/{len(AUTO_RETRY_WAITS_SEC)}')}")
        print(_divider())
        if wait_s:
            resume_at = clock(time.time() + wait_s)
            _log_warn(f"Waiting {format_duration(wait_s)} before trying again (until {resume_at})", "Gives the AI server time to recover. Pausing now keeps everything already saved.")
            if not _retry_wait(wait_s):
                stop_reason = "paused" if state.PAUSE_REQUESTED else "scheduled_stop"
                break
        still_failing: List[str] = []
        for idx, fn in enumerate(retry_queue):
            if state.PAUSE_REQUESTED:
                stop_reason = "paused"
            elif stop_dt and datetime.datetime.now() >= stop_dt:
                stop_reason = "scheduled_stop"
            elif not rate_limiter.can_make_request():
                stop_reason = "daily_limit"
            if stop_reason != "completed":
                still_failing.extend(retry_queue[idx:])
                break
            if fn in rate_limiter.state["processed_files"]:
                continue
            main_path, supps = paths_by_name[fn]
            print(f"\n    {_dim(f'Trying again ({idx + 1}/{len(retry_queue)}) at {clock()}:')} {_bold(sanitize_filename_for_upload(fn))}")
            if _extract_one_again(main_path, supps):
                processed_count += 1
                continue
            if _TS.dropped or state.PAUSE_REQUESTED:
                stop_reason = "paused"
                still_failing.extend(retry_queue[idx:])
                break
            reason = _TS.last_api_error or "The AI returned no data"
            record_failed_file(args.failed_file, fn, reason)
            if is_retryable_failure(reason):
                _log_err(f"Still failing: '{sanitize_filename_for_upload(fn)}'", reason)
                still_failing.append(fn)
                final_failures[fn] = reason
            else:
                _log_err(f"Failed: '{sanitize_filename_for_upload(fn)}' — not retried again", reason)
                final_failures[fn] = reason
        for fn in retry_queue:
            if fn in rate_limiter.state["processed_files"]:
                final_failures.pop(fn, None)
        retry_queue = still_failing
    for fn in retry_queue:
        if fn not in rate_limiter.state["processed_files"] and fn not in final_failures:
            final_failures[fn] = next((r for f, r in failed_session if f == fn), "Not retried (run stopped)")
    failed_session = [(fn, r) for fn, r in final_failures.items() if fn not in rate_limiter.state["processed_files"]]

    remaining_total = sum(1 for m in main_papers if m.name not in rate_limiter.state["processed_files"])
    stopped_early = state.PAUSE_REQUESTED or (stop_dt and datetime.datetime.now() >= stop_dt) or stop_reason in ("paused", "scheduled_stop", "daily_limit")
    if stop_reason == "completed" and failed_session:
        stop_reason = "errors"
    all_completed = (len(main_papers) > 0 and remaining_total == 0 and not stopped_early)
    pilot_completed = (bool(args.max_articles and args.max_articles > 0) and processed_count >= len(pending_papers) and (processed_count + len(cached_hits)) > 0 and not stopped_early)

    elapsed_total = time.time() - session_start_t
    elapsed_str = format_duration(elapsed_total)

    status_titles = {
        "completed": ("EXTRACTION SESSION COMPLETE", "Every queued article was extracted and saved", "DONE"),
        "errors": (
            "EXTRACTION FINISHED WITH ERRORS",
            f"{len(failed_session)} article(s) not extracted · Start Extraction tries them again",
            "ERRORS",
        ),
        "paused": ("EXTRACTION PAUSED SAFELY", "Every finished article is saved — click Start Extraction to resume", "PAUSED"),
        "scheduled_stop": ("SCHEDULED STOP TIME REACHED", "Every finished article is saved — click Start Extraction to resume", "SCHEDULED"),
        "daily_limit": ("DAILY API LIMIT REACHED", "Every finished article is saved — resume tomorrow, or change model/plan in AI & API Key", "QUOTA"),
    }
    st_title, st_sub, st_badge = status_titles.get(stop_reason, status_titles["completed"])
    _banner(st_title, st_sub, badge=st_badge)
    print()
    print(f"    {_dim('Progress    ')} {render_progress_bar(len(main_papers) - remaining_total, len(main_papers))}")
    print(f"    {_dim('This Run    ')} {_ok(f'{processed_count} extracted')}{_ok(f' + {len(cached_hits)} from cache') if cached_hits else ''}  {_dim('·')}  {_err(f'{len(failed_session)} failed') if failed_session else _dim('0 failed')}  {_dim('·')}  {_dim(f'{remaining_total} remaining')}  {_dim(f'· Elapsed {elapsed_str}')}")
    print(f"    {_dim('Time        ')} {_dim('started')} {clock(session_start_t)}  {_dim('· finished')} {clock()}  {_dim('· elapsed')} {elapsed_str}"
          + (f"  {_dim('· average')} {format_duration(elapsed_total / processed_count)} {_dim('per article')}" if processed_count else ""))
    print(f"    {_dim('Output      ')} {args.output}  {_dim('(+ .csv copy)')}")
    if stop_reason != "completed" and remaining_total:
        print(f"    {_dim('Resume      ')} {_bold(f'{len(main_papers) - remaining_total}/{len(main_papers)} articles saved')}  {_dim(f'· the next run continues with the {remaining_total} remaining')}")

    if failed_session:
        print()
        tried = f" after {round_no} automatic retry round(s)" if round_no else ""
        print(f"    {_err(f'NOT EXTRACTED — {len(failed_session)} article(s) failed{tried}:')}")
        for f_name, f_reason in failed_session[:10]:
            print(f"      {_err('✗')} {_bold(sanitize_filename_for_upload(f_name))}")
            print(f"        {_dim(f_reason[:140])}")
        if len(failed_session) > 10:
            print(f"      {_dim(f'... and {len(failed_session) - 10} more (see {args.failed_file})')}")
        print(f"    {_dim('They are not in the Excel file yet. Click Start Extraction (Resume) to try them again; articles already saved are not redone.')}")

    print()
    print(_divider())
    # The Audit sheet is never added here: the user creates it in the Audit & Results step,
    # choosing the sample size, once the extraction is where they want it.
    if all_completed or pilot_completed:
        print(f"  {_dim('Next: open the Audit & Results step to create the Audit sheet (a random sample to check by hand).')}")

if __name__ == "__main__":
    main()
