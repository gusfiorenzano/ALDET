#!/usr/bin/env python3
"""
ALDET — Academic Literature Data Extractor
==========================================
Shared back end of the graphical interface (gui_app.py): workspace and project
paths, settings and API keys, prompt discovery, usage counters and extraction
script generation. Start ALDET with the executable from the Releases page
(ALDET.exe on Windows, ALDET on Linux) or, from source, with ALDET.bat (Windows)
or _internal/bin/START_ALDET.sh (Linux).
"""

import datetime
import json
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import app_paths
import projects
from aldet_shared import ALL_AUDIT_COLUMNS, add_audit_sheet, read_docx_xml_safely, redact_secrets


def _is_within_dir(target: Path, root: Path) -> bool:
    """Returns True only if target resolves inside root (prevents path traversal)."""
    try:
        target.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


INTERNAL_DIR = app_paths.INTERNAL_DIR  # writable: state & logs
BASE_DIR = app_paths.BASE_DIR          # ALDET data folder: Projects/, .env

# App-wide files (shared by every project)
GLOBAL_STATE_DIR = INTERNAL_DIR / "state"
GLOBAL_SETTINGS_FILE = GLOBAL_STATE_DIR / "extractor_settings.json"  # defaults for new projects
DEFAULT_STATE_FILE = GLOBAL_STATE_DIR / "extraction_state.json"      # auxiliary API usage counter
ENV_FILE = BASE_DIR / ".env"

# Active-project folders. They are only placeholders until set_active_project() /
# init_projects() points them at Projects/<name>/; always read them as launcher.X at
# call time. Nothing is created at these placeholder paths (see ensure_workspace_dirs).
PROJECT_DIR = BASE_DIR
ARTICLES_DIR = BASE_DIR / "Articles"
PROMPTS_DIR = BASE_DIR / "Prompts"
RESULTS_DIR = BASE_DIR / "Results"
STATE_DIR = GLOBAL_STATE_DIR
GENERATED_SCRIPTS_DIR = GLOBAL_STATE_DIR
PROJECT_LOGS_DIR = INTERNAL_DIR / "logs"
SETTINGS_FILE = GLOBAL_SETTINGS_FILE

SUPPORTED_ARTICLE_EXTENSIONS = projects.ARTICLE_EXTENSIONS


def ensure_workspace_dirs() -> None:
    """Ensures the active project's folders (and the app-wide state folder) exist."""
    GLOBAL_STATE_DIR.mkdir(parents=True, exist_ok=True)
    if PROJECT_DIR == BASE_DIR:
        return  # no project open yet: never recreate the old root Articles/Prompts/Results
    for _d in (ARTICLES_DIR, PROMPTS_DIR, RESULTS_DIR, STATE_DIR, GENERATED_SCRIPTS_DIR, PROJECT_LOGS_DIR):
        _d.mkdir(parents=True, exist_ok=True)


def set_active_project(project_dir: Path) -> None:
    """Points every workspace path (Articles, Prompts, Results, state, scripts, logs) at a project."""
    global PROJECT_DIR, ARTICLES_DIR, PROMPTS_DIR, RESULTS_DIR, STATE_DIR
    global GENERATED_SCRIPTS_DIR, PROJECT_LOGS_DIR, SETTINGS_FILE
    paths = projects.project_paths(Path(project_dir))
    PROJECT_DIR = paths["root"]
    ARTICLES_DIR = paths["articles"]
    PROMPTS_DIR = paths["prompts"]
    RESULTS_DIR = paths["results"]
    STATE_DIR = paths["state"]
    GENERATED_SCRIPTS_DIR = paths["scripts"]
    PROJECT_LOGS_DIR = paths["logs"]
    SETTINGS_FILE = STATE_DIR / "extractor_settings.json"
    ensure_workspace_dirs()
    projects.set_last_project(PROJECT_DIR)
    projects.touch_project(PROJECT_DIR)


def init_projects() -> Path:
    """Startup: migrates a pre-projects workspace if needed and opens the last-used project."""
    project_dir = projects.ensure_active_project()
    set_active_project(project_dir)
    return project_dir


def active_project_name() -> str:
    if PROJECT_DIR == BASE_DIR:
        return ""
    return str(projects.load_meta(PROJECT_DIR).get("name", PROJECT_DIR.name))


def _list_input_article_files(input_path: Path) -> List[Path]:
    """Lists supported article/supplement files, ignoring hidden files (e.g., .gitkeep) and temp locks."""
    return [f for f in projects._visible_files(input_path) if f.suffix.lower() in SUPPORTED_ARTICLE_EXTENSIONS]


GLOBAL_STATE_DIR.mkdir(parents=True, exist_ok=True)


# ==============================================================================
# VERSION & SOFTWARE RELEASE LIFE CYCLE METADATA
# Update APP_VERSION_NUMBER and APP_RELEASE_STAGE as ALDET evolves.
# Standard stages: "Alpha" | "Beta" | "RC" | "Stable"
# ==============================================================================
APP_VERSION_NUMBER = "2.12.0"
APP_RELEASE_STAGE = "Beta"
APP_VERSION = f"v{APP_VERSION_NUMBER}"
APP_RELEASE_LABEL = f"v{APP_VERSION_NUMBER} · {APP_RELEASE_STAGE}"
APP_VERSION_FULL = f"v{APP_VERSION_NUMBER} ({APP_RELEASE_STAGE})"


# ==============================================================================
# MULTI-PROVIDER AI CATALOG
# ==============================================================================

PROVIDERS: Dict[str, Dict[str, Any]] = {
    "gemini": {
        "name": "Google Gemini",
        "env_key": "GEMINI_API_KEY",
        "key_url": "https://aistudio.google.com/apikey",
        "models": [
            ("gemini-4-neon",         "Gemini 4 Neon - fast frontier intelligence for science & extraction (Recommended)"),
            ("gemini-3.5-flash-lite", "Gemini 3.5 Flash-Lite - ultra-fast & highest Free Tier quota (Best for Free Tier)"),
            ("gemini-3.1-flash-lite", "Gemini 3.1 Flash-Lite - separate Free Tier quota (great fallback)"),
            ("gemini-3.8-flash",      "Gemini 3.8 Flash - strongest Flash reasoning, separate daily quota"),
            ("gemini-3.6-flash",      "Gemini 3.6 Flash - previous-gen Flash, separate daily quota (great fallback)"),
            ("gemini-4-hydrogen",     "Gemini 4 Hydrogen - fast multimodal workhorse, separate daily quota"),
            ("gemini-4-carbon",       "Gemini 4 Carbon - deepest scientific reasoning for complex studies (1M context)"),
        ],
        # Strongest first (as extractor.config.MODEL_STRENGTH_ORDER): when the main model's daily quota
        # runs out, the next articles go to the best model that still has quota, not the weakest.
        "free_fallback_chain": [
            "gemini-4-neon",
            "gemini-4-hydrogen",
            "gemini-3.8-flash",
            "gemini-3.6-flash",
            "gemini-3.5-flash-lite",
            "gemini-3.1-flash-lite",
        ],
        "plans": {
            "free": {
                "label": "Free Tier (conservative safe caps)",
                "rates": {
                    "gemini-4-neon":         {"rpm": 6, "tpm": 180000, "rpd": 450},
                    "gemini-3.5-flash-lite": {"rpm": 6, "tpm": 180000, "rpd": 450},
                    "gemini-3.1-flash-lite": {"rpm": 6, "tpm": 180000, "rpd": 450},
                    "gemini-3.8-flash":      {"rpm": 6, "tpm": 180000, "rpd": 350},
                    "gemini-3.6-flash":      {"rpm": 6, "tpm": 180000, "rpd": 350},
                    "gemini-4-hydrogen":     {"rpm": 6, "tpm": 180000, "rpd": 450},
                    "gemini-4-carbon":       {"rpm": 2, "tpm": 120000, "rpd": 50},
                    "_default":              {"rpm": 5, "tpm": 180000, "rpd": 250},
                },
            },
            "tier1": {
                "label": "Pay-as-you-go / Tier 1 (Paid)",
                "rates": {
                    "gemini-4-carbon": {"rpm": 30, "tpm": 600000, "rpd": 2000},
                    "_default":        {"rpm": 60, "tpm": 800000, "rpd": 5000},
                },
            },
            "tier2": {
                "label": "Tier 2+ (High-Volume Paid)",
                "rates": {
                    "gemini-4-carbon": {"rpm": 80,  "tpm": 1200000, "rpd": 5000},
                    "_default":        {"rpm": 150, "tpm": 1500000, "rpd": 10000},
                },
            },
        },
    },
    "claude": {
        "name": "Anthropic Claude",
        "env_key": "ANTHROPIC_API_KEY",
        "key_url": "https://console.anthropic.com/settings/keys",
        "models": [
            ("claude-sonnet-5-5", "Claude Sonnet 5.5 - best balance of speed, accuracy & PDF reading (Recommended)"),
            ("claude-opus-5-5",   "Claude Opus 5.5 - flagship for heavy knowledge work & complex studies (1M)"),
            ("claude-fable-5-2",  "Claude Fable 5.2 - deepest scientific & multi-step reasoning (1M)"),
            ("claude-haiku-5-5",  "Claude Haiku 5.5 - fastest & most economical for high-volume extraction (1M)"),
        ],
        "plans": {
            "tier1": {"label": "Build Tier 1 (Standard Paid)", "rates": {"claude-fable-5-2": {"rpm": 15, "tpm": 30000, "rpd": 1000}, "claude-opus-5-5": {"rpm": 15, "tpm": 30000, "rpd": 1000}, "_default": {"rpm": 30, "tpm": 40000, "rpd": 2000}}},
            "tier2": {"label": "Build Tier 2 (Medium Volume)", "rates": {"claude-fable-5-2": {"rpm": 40, "tpm": 80000, "rpd": 3000}, "claude-opus-5-5": {"rpm": 40, "tpm": 80000, "rpd": 3000}, "_default": {"rpm": 60, "tpm": 100000, "rpd": 5000}}},
            "tier3": {"label": "Build Tier 3+ (High Volume)",  "rates": {"_default": {"rpm": 120, "tpm": 300000, "rpd": 10000}}},
        },
    },
    "openai": {
        "name": "OpenAI ChatGPT",
        "env_key": "OPENAI_API_KEY",
        "key_url": "https://platform.openai.com/api-keys",
        "models": [
            ("gpt-6.2-sol",   "GPT-6.2 Sol - balanced flagship for structured data extraction (Recommended)"),
            ("gpt-6.2-astra", "GPT-6.2 Astra - top flagship for complex multi-step scientific reasoning"),
            ("gpt-6.1-terra", "GPT-6.1 Terra - fast multimodal & visual reasoning (figures, charts & tables)"),
            ("gpt-6-luna",    "GPT-6 Luna - ultra-low-cost, high-volume extraction"),
            ("gpt-5.4-mini",  "GPT-5.4 Mini - fast & economical mini tier"),
        ],
        "plans": {
            "tier1": {"label": "Usage Tier 1 (Standard Paid)", "rates": {"gpt-6-luna": {"rpm": 60, "tpm": 200000, "rpd": 5000}, "gpt-5.4-mini": {"rpm": 60, "tpm": 200000, "rpd": 5000}, "_default": {"rpm": 30, "tpm": 100000, "rpd": 2000}}},
            "tier2": {"label": "Usage Tier 2 (Medium Volume)", "rates": {"_default": {"rpm": 80, "tpm": 450000, "rpd": 6000}}},
            "tier3": {"label": "Usage Tier 3+ (High Volume)",  "rates": {"_default": {"rpm": 150, "tpm": 1000000, "rpd": 15000}}},
        },
    },
    "deepseek": {
        "name": "DeepSeek",
        "env_key": "DEEPSEEK_API_KEY",
        "key_url": "https://platform.deepseek.com/api_keys",
        "base_url": "https://api.deepseek.com/v1",
        "models": [
            ("deepseek-flash",  "DeepSeek-V4.1 Flash - 1M context, native vision & thinking (Recommended)"),
            ("deepseek-v4-pro", "DeepSeek-V4 Pro - 1M context, heavy-duty deep reasoning"),
        ],
        "plans": {
            "standard": {"label": "Standard API Limits (30 RPM / 200k TPM / 3,000 RPD)", "rates": {"_default": {"rpm": 30, "tpm": 200000, "rpd": 3000}}},
            "high":     {"label": "High Volume (80 RPM / 600k TPM / 10,000 RPD)",        "rates": {"_default": {"rpm": 80, "tpm": 600000, "rpd": 10000}}},
        },
    },
    "openrouter": {
        "name": "OpenRouter (Multi-Model Gateway: Free & Paid Models)",
        "env_key": "OPENROUTER_API_KEY",
        "key_url": "https://openrouter.ai/keys",
        "base_url": "https://openrouter.ai/api/v1",
        "models": [
            ("openrouter/free",                     "OpenRouter Free Auto-Router - $0 automatic free model pool (Best for Free Tier)"),
            ("google/gemma-4-31b-it:free",          "Google Gemma 4 31B (:free) - $0 multimodal open model"),
            ("nvidia/nemotron-3.5-super-vl:free",   "NVIDIA Nemotron 3.5 Super VL (:free) - $0 1M-context vision model"),
            ("nvidia/nemotron-3-ultra-550b-a55b:free", "NVIDIA Nemotron 3 Ultra 550B (:free) - $0 deep-reasoning MoE model"),
            ("openrouter/auto",                     "OpenRouter Auto (Paid) - dynamically picks best paid model"),
            ("anthropic/claude-sonnet-5.5",         "Claude Sonnet 5.5 via OpenRouter (Paid)"),
            ("openai/gpt-6.2-astra",                "OpenAI GPT-6.2 Astra via OpenRouter (Paid)"),
            ("google/gemini-4-neon",                "Google Gemini 4 Neon via OpenRouter (Paid)"),
            ("deepseek/deepseek-v4.1-flash",        "DeepSeek V4.1 Flash via OpenRouter (Paid)"),
        ],
        "free_fallback_chain": [
            "openrouter/free",
            "google/gemma-4-31b-it:free",
            "nvidia/nemotron-3.5-super-vl:free",
            "nvidia/nemotron-3-ultra-550b-a55b:free",
        ],
        "plans": {
            "free": {"label": "Free / Starter Tier (10 RPM / 100k TPM / 200 RPD)", "rates": {"_default": {"rpm": 10, "tpm": 100000, "rpd": 200}}},
            "paid": {"label": "Paid Credits (60 RPM / 500k TPM / 5,000 RPD)",      "rates": {"_default": {"rpm": 60, "tpm": 500000, "rpd": 5000}}},
        },
    },
    "custom": {
        "name": "Local / Custom OpenAI-Compatible (Ollama, LM Studio, vLLM, Mistral)",
        "env_key": "CUSTOM_API_KEY",
        "key_url": "your provider's dashboard (not needed for local Ollama / LM Studio)",
        "base_url": "http://localhost:11434/v1",
        "models": [
            ("qwen3:32b",            "Local Qwen 3 32B via Ollama"),
            ("llama3.3:70b",         "Local Llama 3.3 70B via Ollama"),
            ("mistral-large-latest", "Mistral Large (via https://api.mistral.ai/v1)"),
        ],
        "plans": {
            "local":    {"label": "Local Server / Unlimited (60 RPM / 500k TPM / 10,000 RPD)", "rates": {"_default": {"rpm": 60, "tpm": 500000, "rpd": 10000}}},
            "standard": {"label": "Remote Standard (20 RPM / 150k TPM / 2,000 RPD)",           "rates": {"_default": {"rpm": 20, "tpm": 150000, "rpd": 2000}}},
        },
    },
}


# ==============================================================================
# API KEY (.env) & SETTINGS MANAGEMENT
# ==============================================================================

def load_env_file() -> None:
    if not ENV_FILE.exists():
        return
    try:
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if not s or s.startswith("#") or "=" not in s:
                continue
            k, v = s.split("=", 1)
            k, v = k.strip(), v.strip().strip('"').strip("'")
            if k and v:
                os.environ[k] = v
    except Exception:
        pass


def get_saved_api_key(provider: str) -> str:
    load_env_file()
    env_key = PROVIDERS.get(provider, PROVIDERS["gemini"])["env_key"]
    key = os.environ.get(env_key, "").strip()
    if not key or "paste_your_api_key" in key.lower() or "your_api_key" in key.lower():
        return ""
    return key


def _write_private_file(target: Path, payload: str) -> None:
    """Atomically writes a file readable only by its owner (0600 on Linux; per-user profile on Windows)."""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(payload)
        os.replace(tmp, target)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass


def save_api_key_to_env(provider: str, api_key: str) -> None:
    """Atomically saves a sanitized API key to .env with strict 0600 permissions."""
    clean_key = api_key.replace("\r", "").replace("\n", "").replace('"', "").strip()
    env_key = PROVIDERS.get(provider, PROVIDERS["gemini"])["env_key"]
    lines: List[str] = []
    replaced = False
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith(f"{env_key}="):
                lines.append(f'{env_key}="{clean_key}"')
                replaced = True
            else:
                lines.append(line)
    if not replaced:
        lines.append(f'{env_key}="{clean_key}"')

    _write_private_file(ENV_FILE, "\n".join(lines) + "\n")
    os.environ[env_key] = clean_key


def load_settings() -> Dict[str, Any]:
    default_settings = {
        "provider": "gemini",
        "model": "gemini-4-neon",
        "fallback_models": [],
        "base_url": "",
        "plan": "free",
        "plan_label": "Free Tier (conservative safe caps)",
        "rpm": 6,
        "tpm": 180000,
        "rpd": 450,
    }
    for candidate in (SETTINGS_FILE, GLOBAL_SETTINGS_FILE):
        if candidate.exists():
            try:
                default_settings.update(json.loads(candidate.read_text(encoding="utf-8")))
                break
            except Exception:
                continue
    if default_settings.get("provider") not in PROVIDERS:
        default_settings["provider"] = "gemini"
        default_settings["model"] = PROVIDERS["gemini"]["models"][0][0]
    return default_settings


def save_settings(settings: Dict[str, Any]) -> None:
    """Saves the active project's AI settings; they also become the defaults for new projects."""
    payload = json.dumps(settings, indent=2, ensure_ascii=False)
    targets = [SETTINGS_FILE] + ([GLOBAL_SETTINGS_FILE] if GLOBAL_SETTINGS_FILE != SETTINGS_FILE else [])
    for target in targets:
        _write_private_file(target, payload)


# ==============================================================================
# STATE, CONNECTION TEST, PROMPT DISCOVERY & SCHEDULING
# ==============================================================================

def _prompt_state_stem(prompt_path: Path) -> str:
    return "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in prompt_path.stem)


def get_prompt_state_file(prompt_path: Path) -> Path:
    return STATE_DIR / f"state_{_prompt_state_stem(prompt_path)}.json"


def get_prompt_failed_file(prompt_path: Path) -> Path:
    return STATE_DIR / f"failed_{_prompt_state_stem(prompt_path)}.json"


def _get_prompt_output_record(prompt_path: Path) -> Path:
    """Remembers which spreadsheet in Results/ the prompt's current extraction writes to."""
    return STATE_DIR / f"output_{_prompt_state_stem(prompt_path)}.json"


def get_current_output_filenames(prompt_path: Path) -> Tuple[str, str]:
    """(xlsx_name, csv_name) of the spreadsheet the prompt's current extraction writes to: the one
    chosen when it started (it may carry a _2, _3... suffix), or the prompt's own name."""
    try:
        name = Path(str(json.loads(_get_prompt_output_record(prompt_path).read_text(encoding="utf-8")).get("xlsx", ""))).name
    except Exception:
        name = ""
    if name.lower().endswith(".xlsx"):
        return name, Path(name).with_suffix(".csv").name
    return get_expected_output_filenames(prompt_path)


def choose_output_for_run(prompt_path: Path, new_extraction: bool) -> str:
    """Spreadsheet name (in Results/) for a run. Resuming keeps writing to the current one; a new
    extraction never overwrites an existing spreadsheet: it gets the next free name (Name_2.xlsx...)."""
    if not new_extraction:
        cur = get_current_output_filenames(prompt_path)[0]
        _write_private_file(_get_prompt_output_record(prompt_path), json.dumps({"xlsx": cur}))
        return cur
    base_xlsx, _csv = get_expected_output_filenames(prompt_path)
    stem = Path(base_xlsx).stem

    def _taken(xlsx: str) -> bool:
        return any((RESULTS_DIR / n).exists() for n in (xlsx, Path(xlsx).with_suffix(".csv").name))

    name, n = base_xlsx, 2
    while _taken(name):
        name, n = f"{stem}_{n}.xlsx", n + 1
    _write_private_file(_get_prompt_output_record(prompt_path), json.dumps({"xlsx": name}))
    return name


def count_cached_article_extractions() -> int:
    """Articles whose AI extraction this project keeps (any prompt, any spreadsheet)."""
    d = STATE_DIR / ".article_cache"
    return sum(1 for f in d.glob("*.json") if f.is_file()) if d.is_dir() else 0


# Requests the extractor makes per article (see extractor/engine.py): record list, completeness
# check, records RECORDS_PER_CALL at a time, Evidence EVIDENCE_PER_CALL records at a time, and
# about one schema correction every few articles.
EST_RECORDS_PER_CALL = 8
EST_EVIDENCE_PER_CALL = 5
EST_DEFAULT_RECORDS = 10
EST_TOKENS_PER_ARTICLE = 25000  # article + supplements + prompt sent with each request (typical)


def plan_rates(provider: str, plan: str, model: str) -> Dict[str, int]:
    """RPM/TPM/RPD of a model on a plan (the plan's default when the model has no own entry)."""
    plans = PROVIDERS.get(provider, {}).get("plans", {})
    rates = plans.get(plan, {}).get("rates") or {}
    r = rates.get(model) or rates.get("_default") or {"rpm": 6, "tpm": 180000, "rpd": 450}
    return {"rpm": int(r["rpm"]), "tpm": int(r["tpm"]), "rpd": int(r["rpd"])}


def average_records_per_article() -> Tuple[float, int]:
    """(average records per included article, articles counted) from this project's spreadsheets in
    Results/, or (EST_DEFAULT_RECORDS, 0) when nothing was extracted yet."""
    total, n = 0, 0
    try:
        import openpyxl
        for x in sorted(RESULTS_DIR.glob("*.xlsx"))[-5:]:
            try:
                wb = openpyxl.load_workbook(x, read_only=True)
            except Exception:
                continue
            try:
                if "Screening" not in wb.sheetnames:
                    continue
                rows = wb["Screening"].iter_rows(values_only=True)
                hdr = list(next(rows, []) or [])
                if "Records_Extracted" not in hdr:
                    continue
                ri = hdr.index("Records_Extracted")
                ti = hdr.index("Document_Type") if "Document_Type" in hdr else None
                ci = hdr.index("Screening_Category") if "Screening_Category" in hdr else None
                for r in rows:
                    if ti is not None and "supplementary" in str(r[ti] or "").lower():
                        continue
                    if ci is not None and str(r[ci] or "").strip().lower() != "included":
                        continue
                    try:
                        total += int(float(r[ri]))
                        n += 1
                    except (TypeError, ValueError):
                        continue
            finally:
                wb.close()
    except ImportError:
        pass
    return ((total / n) if n else float(EST_DEFAULT_RECORDS)), n


EST_PLAN_REQUESTS = 2  # record list + completeness check (the requests a --plan-model answers)


def _days_for(requests: int, rpd: int, left_today: int) -> int:
    import math
    if requests <= 0:
        return 0
    return 1 if requests <= left_today else 1 + math.ceil((requests - left_today) / max(1, rpd))


def estimate_extraction_cost(provider: str, plan: str, models: List[str], articles: int,
                             avg_records: float, used_today: int = 0, plan_model: str = "") -> List[Dict[str, Any]]:
    """Requests, tokens and time an extraction needs with each model (estimates, shown before a run).
    With plan_model, that model answers the record list and completeness check of every article
    (its own daily quota) and each listed model the rest; days are those of the slower of the two."""
    import math
    r = max(1.0, float(avg_records))
    per_article = 2 + math.ceil(r / EST_RECORDS_PER_CALL) + math.ceil(r / EST_EVIDENCE_PER_CALL) + 0.3
    n = max(0, articles)
    requests = int(math.ceil(per_article * n))
    tokens = requests * EST_TOKENS_PER_ARTICLE
    out = []
    for m in models:
        rt = plan_rates(provider, plan, m)
        left_today = max(0, rt["rpd"] - int(used_today))
        split = bool(plan_model) and plan_model != m
        plan_req = EST_PLAN_REQUESTS * n if split else 0
        main_req = requests - plan_req
        days = _days_for(main_req, rt["rpd"], left_today)
        minutes = max(main_req / max(1, rt["rpm"]), main_req * EST_TOKENS_PER_ARTICLE / max(1, rt["tpm"]))
        if split:
            pr = plan_rates(provider, plan, plan_model)
            days = max(days, _days_for(plan_req, pr["rpd"], pr["rpd"]))
            minutes = max(minutes, plan_req / max(1, pr["rpm"]))
        out.append({"model": m, "requests": requests, "tokens": tokens, "per_article": round(per_article, 1),
                    "rpd": rt["rpd"], "rpm": rt["rpm"], "days": max(1, days), "minutes": int(math.ceil(minutes)),
                    "rates": rt, "plan_requests": plan_req, "main_requests": main_req})
    return out


def articles_in_output(xlsx_path: Path) -> Dict[str, str]:
    """{main article filename: Article_ID} already written to a spreadsheet (duplicates excluded)."""
    out: Dict[str, str] = {}
    if not xlsx_path.is_file():
        return out
    try:
        import openpyxl
        wb = openpyxl.load_workbook(xlsx_path, read_only=True)
    except Exception:
        return out
    try:
        if "Screening" not in wb.sheetnames:
            return out
        rows = wb["Screening"].iter_rows(values_only=True)
        hdr = list(next(rows, []) or [])
        if "Filename" not in hdr or "Article_ID" not in hdr:
            return out
        fi, ai = hdr.index("Filename"), hdr.index("Article_ID")
        ti = hdr.index("Document_Type") if "Document_Type" in hdr else None
        ci = hdr.index("Screening_Category") if "Screening_Category" in hdr else None
        for r in rows:
            if ti is not None and "supplementary" in str(r[ti] or "").lower():
                continue
            if ci is not None and str(r[ci] or "").strip().lower() == "duplicate":
                continue
            if r[fi] and r[ai]:
                out.setdefault(str(r[fi]).strip(), str(r[ai]).strip())
    finally:
        wb.close()
    return out


def get_expected_output_filenames(prompt_path: Path) -> Tuple[str, str]:
    """Returns the exact (xlsx_name, csv_name) that will be generated in Results/ for a prompt."""
    xlsx_name = ""
    cfg_p = prompt_path.with_suffix(".config.json")
    if cfg_p.exists():
        try:
            xlsx_name = str(json.loads(cfg_p.read_text(encoding="utf-8")).get("excel_filename", "")).strip()
        except Exception:
            xlsx_name = ""
    if not xlsx_name:
        txt_p = prompt_path.with_suffix(".txt")
        if txt_p.exists():
            try:
                m = re.search(r"([A-Za-z0-9_\-]+\.xlsx)", txt_p.read_text(encoding="utf-8", errors="replace"))
                if m:
                    xlsx_name = m.group(1)
            except Exception:
                pass
    if not xlsx_name and prompt_path.suffix.lower() == ".docx" and prompt_path.exists():
        try:
            xml_txt = read_docx_xml_safely(prompt_path).decode("utf-8", errors="ignore")
            m = re.search(r"([A-Za-z0-9_\-]+\.xlsx)", xml_txt)
            if m:
                xlsx_name = m.group(1)
        except Exception:
            pass
    if not xlsx_name and prompt_path.suffix.lower() == ".md" and prompt_path.exists():
        try:
            m = re.search(r"([A-Za-z0-9_\-]+\.xlsx)", prompt_path.read_text(encoding="utf-8", errors="replace"))
            if m:
                xlsx_name = m.group(1)
        except Exception:
            pass
        if not xlsx_name:  # same rule as generate_extractor.parse_prompt_metadata
            xlsx_name = f"{re.sub(r'[^A-Za-z0-9_-]+', '_', prompt_path.stem).strip('_') or 'Extraction'}_Extraction.xlsx"
    if not xlsx_name:
        xlsx_name = "Extracted_Research_Database.xlsx"
    clean_xlsx = Path(xlsx_name).name
    if not clean_xlsx.lower().endswith(".xlsx"):
        clean_xlsx += ".xlsx"
    return clean_xlsx, Path(clean_xlsx).with_suffix(".csv").name


def get_next_best_api_window_local(now_local: Optional[datetime.datetime] = None) -> datetime.datetime:
    """Finds the next local date/time classified as an off-peak ('best') API window."""
    cur = (now_local or datetime.datetime.now().astimezone())
    local_tz = cur.tzinfo or datetime.timezone.utc
    if _local_hour_load(cur.hour, local_tz) == "best":
        return cur.replace(second=0, microsecond=0) + datetime.timedelta(minutes=1)
    base_hour = cur.replace(minute=0, second=0, microsecond=0)
    for offset_h in range(1, 25):
        cand = base_hour + datetime.timedelta(hours=offset_h)
        if _local_hour_load(cand.hour, local_tz) == "best":
            return cand
    return cur + datetime.timedelta(minutes=5)


def get_resume_count(state_path: Optional[Path] = None) -> int:
    state_path = state_path or DEFAULT_STATE_FILE
    if not state_path.exists():
        return 0
    try:
        return len(json.loads(state_path.read_text(encoding="utf-8")).get("processed_files", {}))
    except Exception:
        return 0


def get_article_upload_registry() -> Path:
    """Per-project record of articles already uploaded to the AI (written by the extraction script)."""
    return STATE_DIR / "article_uploads.json"


def count_reusable_article_reads() -> int:
    """Files in Articles/ whose upload the project can still reuse with any prompt (matched by name
    and size, so nothing is hashed here; the extraction script checks the exact file hash)."""
    try:
        reg = json.loads(get_article_upload_registry().read_text(encoding="utf-8"))
    except Exception:
        return 0
    now = time.time() + 2 * 3600  # same margin as the extraction script
    live = {(v.get("file"), v.get("size")) for v in reg.values()
            if isinstance(v, dict) and float(v.get("expires", 0)) > now}
    n = 0
    for f in _list_input_article_files(ARTICLES_DIR):
        try:
            if (f.name, f.stat().st_size) in live:
                n += 1
        except OSError:
            pass
    return n


def get_failed_count(failed_path: Path) -> int:
    if not failed_path.exists():
        return 0
    try:
        return len(json.loads(failed_path.read_text(encoding="utf-8")))
    except Exception:
        return 0


def record_auxiliary_api_usage(tokens_est: int = 4) -> None:
    """Tracks lightweight auxiliary API calls (such as connection pings) in today's usage counter."""
    today_str = datetime.date.today().isoformat()
    GLOBAL_STATE_DIR.mkdir(parents=True, exist_ok=True)
    data: Dict[str, Any] = {"date": today_str, "requests_today": 0, "tokens_today": 0, "processed_files": {}}
    if DEFAULT_STATE_FILE.exists():
        try:
            loaded = json.loads(DEFAULT_STATE_FILE.read_text(encoding="utf-8"))
            if loaded.get("date") == today_str:
                data.update(loaded)
        except Exception:
            pass
    data["requests_today"] = int(data.get("requests_today", 0)) + 1
    data["tokens_today"] = int(data.get("tokens_today", 0)) + max(0, int(tokens_est))
    projects._write_json(DEFAULT_STATE_FILE, data)


def get_today_api_usage_summary(settings: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Aggregates today's API requests and tokens across ALDET state files of ALL projects
    (provider quotas belong to the API key, not to a project)."""
    cfg = settings or load_settings()
    rpd_limit = max(1, int(cfg.get("rpd", 450) or 450))
    today_str = datetime.date.today().isoformat()
    req_today = 0
    tok_today = 0
    state_files: List[Path] = [DEFAULT_STATE_FILE] if DEFAULT_STATE_FILE.exists() else []
    for st_dir in [GLOBAL_STATE_DIR, *projects.all_state_dirs()]:
        if st_dir.exists():
            state_files.extend(st_dir.glob("state_*.json"))
    if state_files:
        for st_file in state_files:
            try:
                data = json.loads(st_file.read_text(encoding="utf-8"))
                if data.get("date") == today_str:
                    req_today += int(data.get("requests_today", 0) or 0)
                    tok_today += int(data.get("tokens_today", 0) or 0)
            except Exception:
                continue
    pct = min(100.0, (req_today / float(rpd_limit)) * 100.0)
    return {
        "requests_today": req_today,
        "rpd_limit": rpd_limit,
        "tokens_today": tok_today,
        "pct": pct,
    }


def _api_key_for(settings: Dict[str, Any]) -> str:
    provider, base_url = settings["provider"], settings.get("base_url", "")
    api_key = get_saved_api_key(provider)
    if not api_key and provider == "custom" and any(h in base_url.lower() for h in ("localhost", "127.0.0.1")):
        api_key = "local-no-key"
    return api_key


def ask_ai(settings: Dict[str, Any], prompt: str, max_tokens: Optional[int] = None, timeout: int = 180,
           model: Optional[str] = None) -> str:
    """Sends one text prompt to the configured provider and returns the answer's text.
    Raises on any failure (no key, network, HTTP error, empty answer)."""
    provider, base_url = settings["provider"], settings.get("base_url", "")
    model = model or settings["model"]
    api_key = _api_key_for(settings)
    if not api_key:
        raise RuntimeError(f"No API key saved for {PROVIDERS[provider]['name']}. Add it in the AI & API Key step.")
    text = ""
    if provider == "gemini":
        from google import genai
        from google.genai import types
        client = genai.Client(api_key=api_key, http_options=types.HttpOptions(timeout=timeout * 1000))
        # Newer Gemini models reject some request options (e.g. thinking_budget=0 or a
        # tiny output cap) with a bare "400 INVALID_ARGUMENT": try the request with options
        # first, then fall back to a plain one with no generation options at all.
        attempts = ((types.GenerateContentConfig(max_output_tokens=max_tokens),) if max_tokens else ()) + (None,)
        for i, cfg in enumerate(attempts):
            try:
                resp = client.models.generate_content(model=model, contents=prompt, config=cfg)
                text = getattr(resp, "text", "") or ""
                break
            except Exception as inner_e:
                msg = str(inner_e)
                if i == len(attempts) - 1 or not ("400" in msg or "INVALID_ARGUMENT" in msg):
                    raise
    elif provider == "claude":
        import requests
        r = requests.post(
            "https://api.anthropic.com/v1/messages",
            headers={"x-api-key": api_key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
            json={"model": model, "max_tokens": max_tokens or 8000, "messages": [{"role": "user", "content": prompt}]},
            timeout=timeout,
        )
        r.raise_for_status()
        text = "".join(b.get("text", "") for b in r.json().get("content", []) if b.get("type") == "text")
    else:
        import requests
        url = (base_url or PROVIDERS[provider].get("base_url") or "https://api.openai.com/v1").rstrip("/")
        body: Dict[str, Any] = {"model": model, "messages": [{"role": "user", "content": prompt}]}
        if max_tokens:
            body["max_tokens"] = max_tokens
        r = requests.post(
            f"{url}/chat/completions",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json=body,
            timeout=timeout,
        )
        r.raise_for_status()
        choices = r.json().get("choices") or [{}]
        text = (choices[0].get("message") or {}).get("content") or ""
    record_auxiliary_api_usage(tokens_est=max(4, len(prompt) // 4 + len(text) // 4))
    if not text.strip():
        raise RuntimeError(f"{PROVIDERS[provider]['name']} ({model}) returned an empty answer.")
    return text


def test_api_connection(settings: Dict[str, Any]) -> bool:
    provider, model = settings["provider"], settings["model"]
    if not _api_key_for(settings):
        print("  [Test Failed] No API key saved for this provider.")
        return False

    print(f"\n  [Testing Connection] Pinging {PROVIDERS[provider]['name']} ({model})...", flush=True)
    try:
        ask_ai(settings, "OK", max_tokens=16, timeout=20)
        print(f"  [Connection OK] Successfully connected to {PROVIDERS[provider]['name']} -> {model}!")
        return True
    except Exception as e:
        print(f"  [Connection Failed] Could not reach {model}: {redact_secrets(str(e))[:220]}")
        return False


def find_existing_prompts() -> List[Tuple[Path, str, str]]:
    raw_found: List[Path] = []
    for search_dir in (PROMPTS_DIR, PROJECT_DIR):
        if not search_dir.exists():
            continue
        for ext in ("*.docx", "*.txt", "*.md"):
            for p in search_dir.glob(ext):
                if p.name.startswith(".") or p.name.startswith("~$"):
                    continue
                if p.name.lower() == "readme.md":
                    continue
                if search_dir == PROMPTS_DIR or "prompt" in p.name.lower() or p.suffix.lower() == ".docx":
                    raw_found.append(p)

    docx_stems = {(p.parent.resolve(), p.stem) for p in raw_found if p.suffix.lower() == ".docx"}
    seen = set()
    entries: List[Tuple[int, float, Path, str, str]] = []
    for p in raw_found:
        if p.suffix.lower() == ".txt" and (p.parent.resolve(), p.stem) in docx_stems:
            continue
        key = str(p.resolve())
        if key in seen:
            continue
        seen.add(key)
        is_guide = p.stem.lower() == "prompt_data_extraction_guide"
        has_cfg = p.with_suffix(".config.json").exists()
        origin, priority = ("Generic Starter Guide", 2) if is_guide else (("Created by Program", 0) if has_cfg else ("Custom Prompt", 1))
        try:
            mtime = p.stat().st_mtime
            edited_str = datetime.datetime.fromtimestamp(mtime).strftime("%d/%m/%Y %H:%M")
        except OSError:
            mtime, edited_str = 0.0, "Unknown"
        entries.append((priority, -mtime, p, origin, edited_str))

    entries.sort(key=lambda item: (item[0], item[1]))
    return [(p, origin, edited_str) for _, _, p, origin, edited_str in entries]


def _get_pacific_tz() -> datetime.tzinfo:
    """Returns America/Los_Angeles tzinfo (with safe DST fallback if tzdata is unavailable)."""
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo("America/Los_Angeles")
    except Exception:
        # Approximate US Pacific Time (PDT UTC-7 mid-Mar..early-Nov, PST UTC-8 otherwise)
        m = datetime.datetime.now(datetime.timezone.utc).month
        return datetime.timezone(datetime.timedelta(hours=-7 if 3 < m < 11 else -8))


def _next_quota_reset_local(provider: str) -> Tuple[datetime.datetime, str]:
    """Returns (next_reset_local_aware_dt, official_reset_rule_label) for Free-Tier providers."""
    now_local = datetime.datetime.now().astimezone()
    local_tz = now_local.tzinfo or datetime.timezone.utc
    if provider == "openrouter":
        now_utc = now_local.astimezone(datetime.timezone.utc)
        next_mid = (now_utc + datetime.timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        return next_mid.astimezone(local_tz), "00:00 UTC"
    # Default: Google Gemini Free Tier resets at Midnight Pacific Time
    pt_tz = _get_pacific_tz()
    now_pt = now_local.astimezone(pt_tz)
    next_mid_pt = (now_pt + datetime.timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return next_mid_pt.astimezone(local_tz), "00:00 Pacific Time"


def _format_countdown(delta: datetime.timedelta) -> str:
    total_s = max(0, int(delta.total_seconds()))
    hrs, rem = divmod(total_s, 3600)
    mins, _ = divmod(rem, 60)
    return f"{hrs}h {mins:02d}m"


def _local_hour_load(local_hour: int, local_tz: datetime.tzinfo) -> str:
    """Maps a local hour (0-23) to global Free-API traffic tier ('best', 'moderate', 'peak') via UTC."""
    today = datetime.date.today()
    dt_local = datetime.datetime(today.year, today.month, today.day, local_hour, 0, tzinfo=local_tz)
    utc_h = dt_local.astimezone(datetime.timezone.utc).hour
    # 13:00-21:00 UTC = US + Europe peak workday congestion
    if 13 <= utc_h <= 21:
        return "peak"
    # 01:00-11:00 UTC = lowest global traffic (Americas overnight + Europe early morning)
    if 1 <= utc_h <= 11:
        return "best"
    return "moderate"


def _summarize_hour_ranges(hours: List[int]) -> str:
    if not hours:
        return "None"
    ranges: List[str] = []
    start = prev = hours[0]
    for h in hours[1:]:
        if h == prev + 1:
            prev = h
        else:
            ranges.append(f"{start:02d}:00–{(prev + 1) % 24:02d}:00")
            start = prev = h
    ranges.append(f"{start:02d}:00–{(prev + 1) % 24:02d}:00")
    return ", ".join(ranges)


# ==============================================================================
# STANDALONE AUDIT GENERATOR FOR ANY EXISTING EXCEL WORKBOOK
# ==============================================================================

def run_standalone_excel_audit(excel_path: Path, percent: int = 20, seed: int = 42) -> bool:
    """
    Opens an existing generated Excel workbook, randomly samples ceil((percent/100)*N)
    rows from 'Database', and writes the full-row 'Audit' sheet (all Database columns
    + brown-headed Audit review columns with clickable PENDING/VERIFIED/DIVERGENT dropdown).
    """
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.utils import get_column_letter

    if not excel_path.exists():
        print(f"  [Error] File '{excel_path}' not found.")
        return False

    wb = openpyxl.load_workbook(excel_path)
    if "Database" not in wb.sheetnames:
        print(f"  [Error] Workbook '{excel_path.name}' does not contain a 'Database' sheet.")
        return False

    for ws_any in wb.worksheets:
        ws_any.freeze_panes = None  # older workbooks may still have frozen panes
    n_total, sampled = add_audit_sheet(wb, percent, seed)
    if not n_total:
        print("  [Notice] 'Database' sheet has no extracted rows yet.")
        return False
    ws_audit = wb["Audit"]
    suffix_set = set(ALL_AUDIT_COLUMNS)

    # Style the new Audit sheet cleanly (Navy for copied Database columns, Brown for Audit columns)
    ws_audit.sheet_properties.tabColor = "833C0C"
    ws_audit.freeze_panes = None
    ws_audit.auto_filter.ref = ws_audit.dimensions
    ws_audit.row_dimensions[1].height = 28

    thin_side = Side(style="thin", color="D9E1F2")
    hdr_bottom = Side(style="medium", color="112B44")
    cell_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)
    hdr_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=hdr_bottom)
    hdr_font = Font(name="Calibri", size=10.5, bold=True, color="FFFFFF")
    body_font = Font(name="Calibri", size=10, color="1F2937")
    nan_font = Font(name="Calibri", size=10, italic=True, color="9CA3AF")
    amber_font = Font(name="Calibri", size=10, bold=True, color="7F6000")
    navy_fill = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
    brown_fill = PatternFill(start_color="833C0C", end_color="833C0C", fill_type="solid")
    amber_fill = PatternFill(start_color="FFF2CC", end_color="FFF2CC", fill_type="solid")
    zebra_fill = PatternFill(start_color="F5F8FC", end_color="F5F8FC", fill_type="solid")
    white_fill = PatternFill(start_color="FFFFFF", end_color="FFFFFF", fill_type="solid")

    for cell in ws_audit[1]:
        cell.font = hdr_font
        cell.fill = brown_fill if str(cell.value or "") in suffix_set else navy_fill
        cell.border = hdr_border
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    for r_idx in range(2, ws_audit.max_row + 1):
        ws_audit.row_dimensions[r_idx].height = 22
        rfill = zebra_fill if r_idx % 2 == 0 else white_fill
        for c_idx in range(1, ws_audit.max_column + 1):
            cell = ws_audit.cell(r_idx, c_idx)
            val_s = str(cell.value).strip() if cell.value is not None else ""
            cell.border = cell_border
            cell.fill = rfill
            if val_s == "NaN" or cell.value is None:
                cell.font = nan_font
                cell.alignment = Alignment(horizontal="center", vertical="center")
            elif val_s == "PENDING":
                cell.fill, cell.font = amber_fill, amber_font
                cell.alignment = Alignment(horizontal="center", vertical="center")
            else:
                cell.font = body_font
                cell.alignment = Alignment(horizontal="left", vertical="center")

    for col in ws_audit.columns:
        max_len = max((len(str(c.value or "")) for c in col[:60]), default=10)
        ws_audit.column_dimensions[get_column_letter(col[0].column)].width = min(max(max_len + 4, 14), 38)

    # Atomic safe save
    tmp_path = excel_path.with_suffix(".tmp.xlsx")
    try:
        for attempt in range(1, 6):
            try:
                wb.save(tmp_path)
                os.replace(tmp_path, excel_path)
                break
            except PermissionError:
                print(f"  [Excel Locked] Close '{excel_path.name}' in Excel/LibreOffice to save (Retry {attempt}/5 in 5s)...")
                time.sleep(5.0)
        else:
            print("  [Error] Could not save because the workbook remained locked.")
            return False
    finally:
        wb.close()
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)

    print("\n" + "=" * 74)
    print(f"  [Audit Complete] Saved 'Audit' sheet to '{excel_path.name}'")
    print(f"  Total Database rows: {n_total} | Sampled ({percent}%, Seed {seed}): {len(sampled)} row(s)")
    print("=" * 74)
    for idx, rec in enumerate(sampled, 1):
        print(f"  [{idx:02d}] Database Row {rec['row']} | Article: {rec['Article_ID']} | Record: {rec['Record_ID']}")
    print("=" * 74)
    return True


# ==============================================================================
# EXTRACTION SCRIPT GENERATION
# ==============================================================================

def generate_script_from_prompt(prompt_path: Path, script_path: Path, settings: Dict[str, Any]) -> bool:
    """Builds the project's extraction script from a prompt, in this process (a new process
    would unpack the whole single-file executable again). Errors propagate to the caller."""
    import generate_extractor

    print(f"\n[Generator] Building extraction script from '{prompt_path.name}' ({settings['provider']} / {settings['model']})...")
    generate_extractor.write_extractor_script(
        prompt_path,
        script_path,
        provider=str(settings["provider"]),
        model=str(settings["model"]),
        fallback_models=list(settings.get("fallback_models", []) or []),
        base_url=str(settings.get("base_url") or ""),
        rpm=int(settings["rpm"]),
        tpm=int(settings["tpm"]),
        daily_limit=int(settings["rpd"]),
    )
    return True
