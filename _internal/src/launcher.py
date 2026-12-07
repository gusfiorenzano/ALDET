#!/usr/bin/env python3
"""
ALDET — Academic Literature Data Extractor
==========================================
Double-click ALDET.desktop (Linux) or ALDET.exe (Windows),
or run:
    python3 _internal/src/gui_app.py      # Graphical interface
    python3 _internal/src/launcher.py     # Terminal interface

Type '<' or 'back' at any prompt to return to the previous step or screen.
"""

import datetime
import getpass
import json
import math
import os
import random
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import projects
import prompt_builder
import ui
from ui import GoBack, BACK_TOKENS, MenuOption, select_menu

_SECRET_PATTERNS = [
    re.compile(r"AIza[0-9A-Za-z_\-]{20,}"),
    re.compile(r"sk-(?:ant-|proj-|or-v1-)?[A-Za-z0-9_\-]{16,}"),
    re.compile(r"(?:xai-|gsk_)[A-Za-z0-9_\-]{16,}"),
    re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9_\-\.=]+"),
    re.compile(r"(?i)(x-api-key['\"]?\s*[:=]\s*['\"]?)[A-Za-z0-9_\-\.=]+"),
    re.compile(r"(?i)([?&](?:api_)?key=)[A-Za-z0-9_\-\.]+"),
]


def redact_secrets(text: str) -> str:
    """Redacts API keys, bearer tokens, and URL key parameters before display or logging."""
    s = str(text or "")
    for pat in _SECRET_PATTERNS:
        if pat.groups >= 1:
            s = pat.sub(r"\1[REDACTED]", s)
        else:
            s = pat.sub("[REDACTED]", s)
    return s


def _is_within_dir(target: Path, root: Path) -> bool:
    """Returns True only if target resolves inside root (prevents path traversal)."""
    try:
        target.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def _validate_http_url(url: str) -> bool:
    """Allows only http:// or https:// endpoints (prevents file:// or non-HTTP schemes)."""
    low = (url or "").strip().lower()
    return low.startswith("http://") or low.startswith("https://")


SRC_DIR = Path(__file__).resolve().parent
INTERNAL_DIR = SRC_DIR.parent
BASE_DIR = INTERNAL_DIR.parent
PROJECTS_DIR = projects.PROJECTS_DIR

# App-wide files (shared by every project)
GLOBAL_STATE_DIR = INTERNAL_DIR / "state"
GLOBAL_SETTINGS_FILE = GLOBAL_STATE_DIR / "extractor_settings.json"  # defaults for new projects
DEFAULT_STATE_FILE = GLOBAL_STATE_DIR / "extraction_state.json"      # auxiliary API usage counter
GENERATOR_SCRIPT = SRC_DIR / "generate_extractor.py"
ENV_FILE = BASE_DIR / ".env"

# Active-project folders. They start at the legacy root layout and are re-pointed by
# set_active_project() / init_projects(); always read them as launcher.X at call time.
PROJECT_DIR = BASE_DIR
ARTICLES_DIR = BASE_DIR / "Articles"
PROMPTS_DIR = BASE_DIR / "Prompts"
RESULTS_DIR = BASE_DIR / "Results"
STATE_DIR = GLOBAL_STATE_DIR
GENERATED_SCRIPTS_DIR = INTERNAL_DIR / "generated_scripts"
PROJECT_LOGS_DIR = INTERNAL_DIR / "logs"
SETTINGS_FILE = GLOBAL_SETTINGS_FILE

SUPPORTED_ARTICLE_EXTENSIONS = {
    ".pdf", ".docx", ".doc", ".xlsx", ".xls", ".csv", ".txt",
    ".png", ".jpg", ".jpeg", ".tif", ".tiff",
}


def ensure_workspace_dirs() -> None:
    """Ensures the active project's folders (and the app-wide state folder) exist."""
    for _d in (ARTICLES_DIR, PROMPTS_DIR, RESULTS_DIR, STATE_DIR, GENERATED_SCRIPTS_DIR, PROJECT_LOGS_DIR, GLOBAL_STATE_DIR):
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
    if not input_path.exists():
        return []
    return [
        f for f in input_path.iterdir()
        if f.is_file()
        and not f.name.startswith(".")
        and not f.name.startswith("~$")
        and f.suffix.lower() in SUPPORTED_ARTICLE_EXTENSIONS
    ]


GLOBAL_STATE_DIR.mkdir(parents=True, exist_ok=True)

_brand = ui.brand
_bold = ui.bold
_ok = ui.ok
_warn = ui.warn
_dim = ui.dim
_clear_screen = ui.clear_screen

# ==============================================================================
# VERSION & SOFTWARE RELEASE LIFE CYCLE METADATA
# Update APP_VERSION_NUMBER and APP_RELEASE_STAGE as ALDET evolves.
# Standard stages: "Alpha" | "Beta" | "RC" | "Stable"
# ==============================================================================
APP_VERSION_NUMBER = "2.1.0"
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
        "free_fallback_chain": [
            "gemini-3.5-flash-lite",
            "gemini-3.1-flash-lite",
            "gemini-3.8-flash",
            "gemini-3.6-flash",
            "gemini-4-hydrogen",
            "gemini-4-neon",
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
            ("deepseek-flash",  "DeepSeek-V4 Flash - 1M context, native vision & thinking (Recommended)"),
            ("deepseek-v4-pro", "DeepSeek-V4 Pro - 1M context, heavy-duty deep reasoning"),
            ("deepseek-chat",   "Legacy DeepSeek compatibility alias"),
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
            ("nvidia/nemotron-3-ultra:free",        "NVIDIA Nemotron 3 Ultra (:free) - $0 deep-reasoning MoE model"),
            ("openrouter/auto",                     "OpenRouter Auto (Paid) - dynamically picks best paid model"),
            ("anthropic/claude-sonnet-5.5",         "Claude Sonnet 5.5 via OpenRouter (Paid)"),
            ("openai/gpt-6.2-astra",                "OpenAI GPT-6.2 Astra via OpenRouter (Paid)"),
            ("google/gemini-4-neon",                "Google Gemini 4 Neon via OpenRouter (Paid)"),
            ("deepseek/deepseek-v4-flash",          "DeepSeek V4 Flash via OpenRouter (Paid)"),
        ],
        "free_fallback_chain": [
            "openrouter/free",
            "google/gemma-4-31b-it:free",
            "nvidia/nemotron-3.5-super-vl:free",
            "nvidia/nemotron-3-ultra:free",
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

    payload = "\n".join(lines) + "\n"
    tmp_env = ENV_FILE.with_name(".env.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    fd = os.open(str(tmp_env), flags, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(payload)
    except Exception:
        if tmp_env.exists():
            tmp_env.unlink(missing_ok=True)
        raise
    os.replace(tmp_env, ENV_FILE)
    try:
        os.chmod(ENV_FILE, 0o600)
    except OSError:
        pass
    os.environ[env_key] = clean_key


def ensure_api_key(provider: str, force_prompt: bool = False, base_url: str = "") -> bool:
    """Checks for API key; prompts and saves to .env if missing (never reveals saved key). Supports '<' to go back."""
    if provider == "custom" and any(h in (base_url or "").lower() for h in ("localhost", "127.0.0.1")):
        if not force_prompt:
            return True
    pinfo = PROVIDERS.get(provider, PROVIDERS["gemini"])
    env_key = pinfo["env_key"]
    existing = get_saved_api_key(provider)
    if existing and not force_prompt:
        return True

    print("\n" + "=" * 74)
    print(f"  {pinfo['name'].upper()} API KEY SETUP ({env_key})")
    print("=" * 74)
    if existing:
        print("  An API key is already saved securely in .env (hidden for security).")
    else:
        print(f"  No {env_key} found in .env.")
        print(f"  Get your key at: {pinfo['key_url']}")

    prompt_msg = f"  Enter new {env_key} (blank = keep current, '<' = back): "
    try:
        new_key = getpass.getpass(prompt_msg).strip() if sys.stdin.isatty() else input(prompt_msg).strip()
    except EOFError:
        new_key = ""

    if new_key.lower() in BACK_TOKENS:
        raise GoBack()
    if new_key:
        save_api_key_to_env(provider, new_key)
        print(f"  [Saved] {env_key} saved securely to '{ENV_FILE.name}'.")
        return True
    if existing:
        print("  [Kept] Existing saved API key unchanged.")
        return True
    print(f"  [Warning] No {env_key} saved yet.")
    return False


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
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_s = target.with_suffix(".json.tmp")
        fd = os.open(str(tmp_s), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(payload)
        except Exception:
            tmp_s.unlink(missing_ok=True)
            raise
        os.replace(tmp_s, target)
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass


def configure_provider_model_and_plan(current: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """4-step commercial wizard (Provider -> Model -> Fallback -> Plan) with arrow-key navigation."""
    settings = dict(current) if current else load_settings()
    provider_keys = list(PROVIDERS.keys())

    step = 1
    while step <= 4:
        try:
            if step == 1:
                cur_idx = provider_keys.index(settings.get("provider")) if settings.get("provider") in provider_keys else 0
                opts = [
                    MenuOption(
                        pkey,
                        PROVIDERS[pkey]["name"],
                        badge=ui.ok("(current)") if pkey == settings.get("provider") else "",
                    )
                    for pkey in provider_keys
                ]
                settings["provider"] = select_menu(
                    opts,
                    title="STEP 1/4 · SELECT AI PROVIDER",
                    subtitle="Choose the AI service that will extract data from your articles",
                    default_index=cur_idx,
                    allow_back=True,
                    clear=True,
                )
                pinfo = PROVIDERS[settings["provider"]]
                if settings["provider"] == "custom":
                    print()
                    while True:
                        candidate_url = prompt_builder.ask_input(
                            "OpenAI-compatible API Base URL (http:// or https://)",
                            settings.get("base_url") or pinfo.get("base_url", "http://localhost:11434/v1")
                        )
                        if _validate_http_url(candidate_url):
                            settings["base_url"] = candidate_url.strip()
                            break
                        ui.print_notice("warn", "Base URL must start with http:// or https://.")
                else:
                    settings["base_url"] = pinfo.get("base_url", "")

            elif step == 2:
                pinfo = PROVIDERS[settings["provider"]]
                models = pinfo["models"]
                model_ids = [m[0] for m in models]
                cur_idx = model_ids.index(settings.get("model")) if settings.get("model") in model_ids else 0
                opts = [
                    MenuOption(
                        mid,
                        mid,
                        desc,
                        badge=ui.ok("(current)") if mid == settings.get("model") else "",
                    )
                    for mid, desc in models
                ]
                opts.append(MenuOption("__custom__", "Enter a custom model ID", "Type any compatible model name manually"))
                chosen_model = select_menu(
                    opts,
                    title=f"STEP 2/4 · SELECT {pinfo['name'].upper()} MODEL",
                    subtitle="Pick your primary extraction model",
                    default_index=cur_idx,
                    allow_back=True,
                    clear=True,
                )
                if chosen_model == "__custom__":
                    print()
                    settings["model"] = prompt_builder.ask_input("Custom model ID", models[0][0])
                else:
                    settings["model"] = chosen_model

            elif step == 3:
                pinfo = PROVIDERS[settings["provider"]]
                models = pinfo["models"]
                ui.clear_screen()
                ui.banner("STEP 3/4 · MODEL FALLBACK (OPTIONAL)", "Automatic backup if your primary model hits a rate limit (429) or overload (503)")
                print()
                print(f"  {ui.dim('Disabling fallback guarantees 100% of articles use only your primary model.')}")
                print()
                use_fb = prompt_builder.ask_yes_no("Enable automatic model fallback?", default_yes=bool(pinfo.get("free_fallback_chain")))
                fallback_models: List[str] = []
                if use_fb:
                    fb_cands = [(mid, desc) for mid, desc in models if mid != settings["model"]]
                    fb_opts: List[MenuOption] = []
                    auto_chain = [m for m in pinfo.get("free_fallback_chain", []) if m != settings["model"]]
                    if auto_chain:
                        fb_opts.append(
                            MenuOption(
                                "__auto_free_chain__",
                                "Auto Free-Tier Fallback Chain",
                                " -> ".join(auto_chain),
                                badge=ui.ok("Recommended"),
                            )
                        )
                    fb_opts.extend(MenuOption(mid, mid, desc) for mid, desc in fb_cands)
                    fb_opts.append(MenuOption("__custom__", "Enter custom backup model ID(s)", "Comma-separated list"))
                    fb_pick = select_menu(
                        fb_opts,
                        title=f"SELECT BACKUP {pinfo['name'].upper()} MODEL(S)",
                        subtitle="When a model hits its daily quota or rate limit, ALDET rolls over to the next one",
                        allow_back=True,
                    )
                    if fb_pick == "__auto_free_chain__":
                        fallback_models = list(auto_chain)
                    elif fb_pick == "__custom__":
                        print()
                        c_fb = prompt_builder.ask_input("Custom fallback model ID(s), comma-separated", "")
                        for cm in c_fb.split(","):
                            cm = cm.strip()
                            if cm and cm != settings["model"] and cm not in fallback_models:
                                fallback_models.append(cm)
                    elif fb_pick:
                        fallback_models.append(fb_pick)
                settings["fallback_models"] = fallback_models

            elif step == 4:
                pinfo = PROVIDERS[settings["provider"]]
                plan_keys = list(pinfo["plans"].keys())
                cur_idx = plan_keys.index(settings.get("plan")) if settings.get("plan") in plan_keys else 0
                opts = [
                    MenuOption(pl_k, pinfo["plans"][pl_k]["label"])
                    for pl_k in plan_keys
                ]
                opts.append(MenuOption("__custom__", "Custom rate limits", "Enter RPM, TPM, and RPD manually"))
                chosen_plan = select_menu(
                    opts,
                    title=f"STEP 4/4 · API PLAN & RATE LIMITS ({settings['model']})",
                    subtitle="Prevents rate-limit errors and keeps extraction smooth",
                    default_index=cur_idx,
                    allow_back=True,
                    clear=True,
                )
                if chosen_plan != "__custom__" and chosen_plan in pinfo["plans"]:
                    rates_map = pinfo["plans"][chosen_plan]["rates"]
                    preset = rates_map.get(settings["model"], rates_map["_default"])
                    settings["plan"] = chosen_plan
                    settings["plan_label"] = pinfo["plans"][chosen_plan]["label"]
                    settings["rpm"], settings["tpm"], settings["rpd"] = preset["rpm"], preset["tpm"], preset["rpd"]
                else:
                    settings["plan"] = "custom"
                    settings["plan_label"] = "Custom Rate Limits"
                    try:
                        settings["rpm"] = max(1, int(prompt_builder.ask_input("Requests Per Minute (RPM)", str(settings["rpm"]))))
                        settings["tpm"] = max(10000, int(prompt_builder.ask_input("Tokens Per Minute (TPM)", str(settings["tpm"]))))
                        settings["rpd"] = max(1, int(prompt_builder.ask_input("Requests Per Day (RPD)", str(settings["rpd"]))))
                    except ValueError:
                        print("[Notice] Invalid number entered; keeping previous numeric limits.")

            step += 1
        except GoBack:
            if step == 1:
                raise
            step -= 1
            print(f"  <- Returned to Step {step}/4.")

    save_settings(settings)
    pinfo = PROVIDERS[settings["provider"]]
    fb_str = ", ".join(settings["fallback_models"]) if settings["fallback_models"] else "Disabled"
    print(f"\n[Saved] {pinfo['name']} -> {settings['model']} | Fallback: {fb_str} | {settings['rpm']} RPM, {settings['tpm']:,} TPM, {settings['rpd']} RPD.")
    return settings


def ensure_ai_config() -> Dict[str, Any]:
    if not SETTINGS_FILE.exists():
        settings = configure_provider_model_and_plan()
    else:
        settings = load_settings()
    ensure_api_key(settings["provider"], force_prompt=False, base_url=settings.get("base_url", ""))
    return settings


# ==============================================================================
# STATE, CONNECTION TEST, PROMPT DISCOVERY & SCHEDULING
# ==============================================================================

def get_prompt_state_file(prompt_path: Path) -> Path:
    safe_stem = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in prompt_path.stem)
    return STATE_DIR / f"state_{safe_stem}.json"


def get_prompt_failed_file(prompt_path: Path) -> Path:
    safe_stem = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in prompt_path.stem)
    return STATE_DIR / f"failed_{safe_stem}.json"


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
            import zipfile
            with zipfile.ZipFile(prompt_path, "r") as zf:
                xml_txt = zf.read("word/document.xml").decode("utf-8", errors="ignore")
            m = re.search(r"([A-Za-z0-9_\-]+\.xlsx)", xml_txt)
            if m:
                xlsx_name = m.group(1)
        except Exception:
            pass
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
    tmp = DEFAULT_STATE_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, DEFAULT_STATE_FILE)


def get_today_api_usage_summary(settings: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Aggregates today's API requests and tokens across ALDET state files of ALL projects
    (provider quotas belong to the API key, not to a project)."""
    cfg = settings or load_settings()
    rpd_limit = max(1, int(cfg.get("rpd", 450) or 450))
    today_str = datetime.date.today().isoformat()
    req_today = 0
    tok_today = 0
    state_files: List[Path] = [DEFAULT_STATE_FILE] if DEFAULT_STATE_FILE.exists() else []
    for st_dir in [GLOBAL_STATE_DIR] + projects.all_state_dirs():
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


def test_api_connection(settings: Dict[str, Any]) -> bool:
    provider, model, base_url = settings["provider"], settings["model"], settings.get("base_url", "")
    api_key = get_saved_api_key(provider)
    if not api_key and provider == "custom" and any(h in base_url.lower() for h in ("localhost", "127.0.0.1")):
        api_key = "local-no-key"
    if not api_key:
        print("  [Test Failed] No API key saved for this provider.")
        return False

    print(f"\n  [Testing Connection] Pinging {PROVIDERS[provider]['name']} ({model})...", flush=True)
    try:
        if provider == "gemini":
            from google import genai
            from google.genai import types
            client = genai.Client(api_key=api_key, http_options=types.HttpOptions(timeout=20000))
            try:
                cfg = types.GenerateContentConfig(
                    max_output_tokens=2,
                    thinking_config=types.ThinkingConfig(thinking_budget=0),
                )
                client.models.generate_content(model=model, contents="OK", config=cfg)
            except Exception as inner_e:
                if "thinking" in str(inner_e).lower():
                    client.models.generate_content(
                        model=model,
                        contents="OK",
                        config=types.GenerateContentConfig(max_output_tokens=2),
                    )
                else:
                    raise
        elif provider == "claude":
            import requests
            r = requests.post(
                "https://api.anthropic.com/v1/messages",
                headers={"x-api-key": api_key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
                json={"model": model, "max_tokens": 2, "messages": [{"role": "user", "content": "OK"}]},
                timeout=20,
            )
            r.raise_for_status()
        else:
            import requests
            url = (base_url or PROVIDERS[provider].get("base_url") or "https://api.openai.com/v1").rstrip("/")
            r = requests.post(
                f"{url}/chat/completions",
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json={"model": model, "max_tokens": 2, "messages": [{"role": "user", "content": "OK"}]},
                timeout=20,
            )
            r.raise_for_status()
        record_auxiliary_api_usage(tokens_est=4)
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
        for ext in ("*.docx", "*.txt"):
            for p in search_dir.glob(ext):
                if p.name.startswith(".") or p.name.startswith("~$"):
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


def _parse_flexible_date(raw: str) -> datetime.date:
    s = raw.strip().lower()
    today = datetime.date.today()
    if s in ("", "today"):
        return today
    if s == "tomorrow":
        return today + datetime.timedelta(days=1)
    for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y"):
        try:
            return datetime.datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    raise ValueError(f"Unrecognized date: {raw}")


def _parse_flexible_time(raw: str) -> datetime.time:
    s = raw.strip().lower().replace("h", ":")
    if s.endswith(":"):
        s += "00"
    if s.isdigit() and 0 <= int(s) <= 23:
        return datetime.time(int(s), 0)
    return datetime.datetime.strptime(s, "%H:%M").time()


def _ask_time_only(label: str, default: str) -> datetime.time:
    while True:
        raw = prompt_builder.ask_input(f"    {label} (e.g., 23:00 or 08:30)", default)
        try:
            return _parse_flexible_time(raw)
        except ValueError:
            print("    Please enter a valid 24-hour time like 23:00, 08:30, or 14h.")


def _ask_custom_date_and_time(label: str, default_date: datetime.date, default_time: str) -> datetime.datetime:
    while True:
        raw_d = prompt_builder.ask_input(f"    {label} date (DD/MM/YYYY or YYYY-MM-DD)", default_date.strftime("%d/%m/%Y"))
        try:
            d = _parse_flexible_date(raw_d)
        except ValueError:
            print("    Please enter a valid date like 25/11/2026 or 2026-11-25.")
            continue
        t = _ask_time_only(f"{label} time", default_time)
        return datetime.datetime.combine(d, t)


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


def prompt_schedule_window(provider: str = "gemini") -> Tuple[str, str]:
    """Preset-first menu-driven scheduler with Free-Tier Quota Reset preset and full back-navigation."""
    while True:
        now = datetime.datetime.now()
        today = now.date()
        tomorrow = today + datetime.timedelta(days=1)

        reset_dt_aware, reset_rule = _next_quota_reset_local(provider)
        reset_start_dt = (reset_dt_aware + datetime.timedelta(minutes=5)).replace(tzinfo=None)
        reset_label = f"{reset_start_dt.strftime('%a %d/%m at %H:%M')} ({reset_rule} + 5m)"

        choice = select_menu(
            [
                MenuOption("1", "Start NOW and run until finished", "Press Ctrl+C anytime to pause safely"),
                MenuOption("2", "Start NOW, stop after X hours", "Auto-pause after a fixed duration (e.g., 2h)"),
                MenuOption("3", "Run OVERNIGHT", "Tonight 23:00 -> Tomorrow 06:00 (lowest traffic)"),
                MenuOption("5", "Start at next Free-Tier Quota Reset", f"{reset_label} — fresh daily quota", badge=ui.ok("Free Tier")),
                MenuOption("4", "Custom Start / Stop schedule", "Pick exact dates and times"),
            ],
            title="WHEN SHOULD EXTRACTION RUN?",
            subtitle=f"Current time: {now.strftime('%a, %d/%m/%Y at %H:%M')}",
            default_index=0,
            allow_back=True,
            clear=True,
        )
        if choice == "1":
            return "", ""

        start_dt: Optional[datetime.datetime] = None
        stop_dt: Optional[datetime.datetime] = None

        try:
            if choice == "2":
                while True:
                    hrs_raw = prompt_builder.ask_input("  Run for how many hours? (e.g., 1, 2, 4.5)", "2")
                    try:
                        hrs = float(hrs_raw.replace(",", "."))
                        if hrs <= 0:
                            raise ValueError()
                        stop_dt = datetime.datetime.now() + datetime.timedelta(hours=hrs)
                        break
                    except ValueError:
                        print("  Please enter a positive number of hours.")
            elif choice == "3":
                tonight_23 = datetime.datetime.combine(today, datetime.time(23, 0))
                start_dt = None if tonight_23 <= now else tonight_23
                stop_dt = datetime.datetime.combine(tomorrow, datetime.time(6, 0))
            elif choice == "5":
                start_dt = reset_start_dt
                stop_dt = None
            elif choice == "4":
                print("\n  START TIME:")
                print("    [1] Start right now")
                print(f"    [2] Today ({today.strftime('%d/%m/%Y')}) at a specific time")
                print(f"    [3] Tomorrow ({tomorrow.strftime('%d/%m/%Y')}) at a specific time")
                print("    [4] Choose another date")
                s_choice = prompt_builder.ask_input("  Select start option (1-4)", "1")
                if s_choice == "2":
                    while True:
                        cand = datetime.datetime.combine(today, _ask_time_only("Start time today", "23:00"))
                        if cand <= datetime.datetime.now():
                            print("    That time has already passed today.")
                            continue
                        start_dt = cand
                        break
                elif s_choice == "3":
                    start_dt = datetime.datetime.combine(tomorrow, _ask_time_only("Start time tomorrow", "08:00"))
                elif s_choice == "4":
                    while True:
                        cand = _ask_custom_date_and_time("Start", tomorrow, "08:00")
                        if cand <= datetime.datetime.now():
                            print("    Start date/time must be in the future.")
                            continue
                        start_dt = cand
                        break

                ref_dt = start_dt or datetime.datetime.now()
                print("\n  STOP / PAUSE TIME:")
                print("    [1] No limit (run until all articles finish)")
                print("    [2] Stop after X hours")
                print(f"    [3] Today ({today.strftime('%d/%m/%Y')}) at a specific time")
                print(f"    [4] Tomorrow ({tomorrow.strftime('%d/%m/%Y')}) at a specific time")
                print("    [5] Choose another date")
                e_choice = prompt_builder.ask_input("  Select stop option (1-5)", "1")
                if e_choice == "2":
                    while True:
                        hrs_raw = prompt_builder.ask_input("    Stop after how many hours?", "3")
                        try:
                            hrs = float(hrs_raw.replace(",", "."))
                            if hrs <= 0:
                                raise ValueError()
                            stop_dt = ref_dt + datetime.timedelta(hours=hrs)
                            break
                        except ValueError:
                            print("    Please enter a positive number of hours.")
                elif e_choice == "3":
                    while True:
                        cand = datetime.datetime.combine(today, _ask_time_only("Stop time today", "23:59"))
                        if cand <= ref_dt:
                            print("    Stop time must be AFTER start time.")
                            continue
                        stop_dt = cand
                        break
                elif e_choice == "4":
                    while True:
                        cand = datetime.datetime.combine(tomorrow, _ask_time_only("Stop time tomorrow", "06:00"))
                        if cand <= ref_dt:
                            print("    Stop time must be AFTER start time.")
                            continue
                        stop_dt = cand
                        break
                elif e_choice == "5":
                    while True:
                        cand = _ask_custom_date_and_time("Stop", ref_dt.date() + datetime.timedelta(days=1), "06:00")
                        if cand <= ref_dt:
                            print("    Stop date/time must be AFTER start time.")
                            continue
                        stop_dt = cand
                        break
            else:
                print("  Invalid choice.")
                continue

            start_label = start_dt.strftime("%a, %d/%m/%Y at %H:%M") if start_dt else "Right now"
            stop_label = stop_dt.strftime("%a, %d/%m/%Y at %H:%M") if stop_dt else "Run until finished"
            print("\n  +-----------------------------------------------------------+")
            print(f"  |  Start: {start_label:<49s} |")
            print(f"  |  Stop:  {stop_label:<49s} |")
            print("  +-----------------------------------------------------------+")
            if prompt_builder.ask_yes_no("  Confirm this schedule?", default_yes=True):
                return (
                    start_dt.strftime("%Y-%m-%d %H:%M") if start_dt else "",
                    stop_dt.strftime("%Y-%m-%d %H:%M") if stop_dt else "",
                )
        except GoBack:
            continue


# ==============================================================================
# STANDALONE AUDIT GENERATOR FOR ANY EXISTING EXCEL WORKBOOK
# ==============================================================================

def run_standalone_excel_audit(excel_path: Path, percent: int = 20, seed: int = 42) -> bool:
    """
    Opens an existing generated Excel workbook, randomly samples ceil((percent/100)*N)
    rows from 'Database', and writes the full-row 'Audit' sheet (all Database columns
    + brown-headed Audit review columns with clickable PENDING/VERIFIED/DIVERGENT dropdown).
    """
    try:
        import openpyxl
        from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
        from openpyxl.utils import get_column_letter
        from openpyxl.worksheet.datavalidation import DataValidation
    except ImportError:
        print("  [Error] Package 'openpyxl' is required. Install with: pip install openpyxl")
        return False

    if not excel_path.exists():
        print(f"  [Error] File '{excel_path}' not found.")
        return False

    wb = openpyxl.load_workbook(excel_path)
    if "Database" not in wb.sheetnames:
        print(f"  [Error] Workbook '{excel_path.name}' does not contain a 'Database' sheet.")
        return False

    ws_base = wb["Database"]
    if ws_base.max_row <= 1:
        print("  [Notice] 'Database' sheet has no extracted rows yet.")
        return False

    db_headers = [c.value for c in ws_base[1]]
    id_rec_idx = db_headers.index("Record_ID") if "Record_ID" in db_headers else 1
    id_art_idx = db_headers.index("Article_ID") if "Article_ID" in db_headers else 0

    records = []
    for r in range(2, ws_base.max_row + 1):
        row_vals = [ws_base.cell(r, c).value for c in range(1, len(db_headers) + 1)]
        r_id = str(row_vals[id_rec_idx] or "") if id_rec_idx < len(row_vals) else ""
        a_id = str(row_vals[id_art_idx] or "") if id_art_idx < len(row_vals) else ""
        if any(v is not None and str(v).strip() not in ("", "NaN") for v in row_vals):
            records.append({"row": r, "Article_ID": a_id, "Record_ID": r_id, "values": row_vals})

    n_total = len(records)
    if n_total == 0:
        print("  [Notice] No valid records found in 'Database'.")
        return False

    n_sample = math.ceil((percent / 100.0) * n_total)
    sampled = random.Random(seed).sample(records, min(n_sample, n_total))
    sampled.sort(key=lambda x: x["row"])

    audit_suffix = [
        "Audit_ID", "Database_Row", "Sampling_Rule",
        "Audit_Status", "Reviewer_Name", "Audit_Date",
        "Discrepancies_Found", "Corrected_Values_or_Notes",
    ]
    if "Audit" in wb.sheetnames:
        del wb["Audit"]
    ws_audit = wb.create_sheet("Audit")
    audit_headers = list(db_headers) + audit_suffix
    ws_audit.append(audit_headers)

    rule_label = f"Random {percent}% (Seed {seed}) - {len(sampled)} of {n_total} records"
    for idx, rec in enumerate(sampled, 1):
        ws_audit.append(list(rec["values"]) + [f"AUD-{idx:03d}", f"Row {rec['row']}", rule_label, "PENDING", "", "", "", ""])

    dv = DataValidation(type="list", formula1='"PENDING,VERIFIED,DIVERGENT"', allow_blank=False)
    ws_audit.add_data_validation(dv)
    status_col = get_column_letter(audit_headers.index("Audit_Status") + 1)
    if ws_audit.max_row >= 2:
        dv.add(f"{status_col}2:{status_col}{ws_audit.max_row}")

    # Style the new Audit sheet cleanly (Navy for copied Database columns, Brown for Audit columns)
    ws_audit.sheet_properties.tabColor = "833C0C"
    ws_audit.freeze_panes = "D2"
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
    suffix_set = set(audit_suffix)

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
# EXTRACTION RUNNER & MAIN FLOWS (ALL SUPPORT '<' BACK-NAVIGATION)
# ==============================================================================

def generate_script_from_prompt(prompt_path: Path, script_path: Path, settings: Dict[str, Any]) -> bool:
    fb_csv = ",".join(settings.get("fallback_models", []))
    cmd = [
        sys.executable, str(GENERATOR_SCRIPT),
        "--prompt", str(prompt_path),
        "--output", str(script_path),
        "--provider", str(settings["provider"]),
        "--model", str(settings["model"]),
        "--fallback-models", fb_csv,
        "--rpm", str(settings["rpm"]),
        "--tpm", str(settings["tpm"]),
        "--daily-limit", str(settings["rpd"]),
    ]
    if settings.get("base_url"):
        cmd.extend(["--base-url", str(settings["base_url"])])
    print(f"\n[Generator] Building extraction script from '{prompt_path.name}' ({settings['provider']} / {settings['model']})...")
    return subprocess.run(cmd).returncode == 0


def run_extraction_script(script_path: Path, prompt_path: Path, settings: Dict[str, Any]) -> None:
    if not ensure_api_key(settings["provider"], force_prompt=False, base_url=settings.get("base_url", "")):
        print("[Cancelled] A valid API key is required to run extraction.")
        return

    input_path = ARTICLES_DIR
    ensure_workspace_dirs()
    while not _list_input_article_files(input_path):
        print(f"\n[Notice] No supported article files found in '{input_path.name}/'.")
        print("  Place your PDFs and supplementary files inside 'Articles/' to begin.")
        resp = prompt_builder.ask_input("Press Enter once files are in place (or type '<' to go back)", "")
        if resp.strip().lower() in BACK_TOKENS:
            raise GoBack()

    state_file = get_prompt_state_file(prompt_path)
    failed_file = get_prompt_failed_file(prompt_path)
    done_count = get_resume_count(state_file)
    failed_count = get_failed_count(failed_file)

    reset_state = False
    max_articles = 0
    retry_failed_only = False
    start_at, stop_at = "", ""

    step = 1 if done_count > 0 else 2
    while step <= 3:
        try:
            if step == 1:
                r_choice = select_menu(
                    [
                        MenuOption("resume", "Resume from where you left off", "Skip already extracted articles", badge=ui.ok("Recommended")),
                        MenuOption("reset", "Reset progress & start from scratch", "Re-extract every article"),
                    ],
                    title="RESUME CHECKPOINT AVAILABLE",
                    subtitle=f"{done_count} article(s) already extracted for '{prompt_path.name}'",
                    default_index=0,
                    allow_back=True,
                    clear=True,
                )
                reset_state = (r_choice == "reset")
            elif step == 2:
                scope_opts = [
                    MenuOption("all", "Extract ALL remaining articles", "Full batch run"),
                    MenuOption("pilot", "Pilot Test (1-3 articles)", "Test on a small sample to verify Excel output first"),
                ]
                if failed_count > 0 and not reset_state:
                    scope_opts.append(
                        MenuOption("retry", f"Retry ONLY failed articles ({failed_count})", "Re-run previously failed items only")
                    )
                s_choice = select_menu(
                    scope_opts,
                    title="EXTRACTION SCOPE",
                    subtitle=f"Prompt: {prompt_path.name}",
                    default_index=0,
                    allow_back=True,
                    clear=True,
                )
                max_articles, retry_failed_only = 0, False
                if s_choice == "pilot":
                    print()
                    raw_n = prompt_builder.ask_input("How many articles for the Pilot Test? (e.g., 1, 2, or 3)", "2")
                    max_articles = max(1, int(raw_n)) if raw_n.isdigit() else 2
                elif s_choice == "retry" and failed_count > 0:
                    retry_failed_only = True
            elif step == 3:
                start_at, stop_at = prompt_schedule_window(settings.get("provider", "gemini"))
            step += 1
        except GoBack:
            if step == 1 or (step == 2 and done_count == 0):
                raise
            step -= 1

    fb_csv = ",".join(settings.get("fallback_models", []))
    cmd = [
        sys.executable, str(script_path),
        "--input-dir", str(input_path),
        "--state-file", str(state_file),
        "--failed-file", str(failed_file),
        "--provider", str(settings["provider"]),
        "--model", str(settings["model"]),
        "--fallback-models", fb_csv,
        "--rpm", str(settings["rpm"]),
        "--tpm", str(settings["tpm"]),
        "--daily-limit", str(settings["rpd"]),
    ]
    if settings.get("base_url"):
        cmd.extend(["--base-url", str(settings["base_url"])])
    if reset_state:
        cmd.append("--reset-state")
    if max_articles > 0:
        cmd.extend(["--max-articles", str(max_articles)])
    if retry_failed_only:
        cmd.append("--retry-failed-only")
    if start_at:
        cmd.extend(["--start-at", start_at])
    if stop_at:
        cmd.extend(["--stop-at", stop_at])

    ui.clear_screen()
    try:
        env = dict(os.environ, ALDET_ERROR_LOG=str(INTERNAL_DIR / "logs" / "aldet_error.log"))
        res = subprocess.run(cmd, cwd=str(PROJECT_DIR), env=env)
        if res.returncode not in (0, 130):
            ui.print_notice("err", f"Extraction stopped unexpectedly (exit code {res.returncode}). Review the error details above.")
    except KeyboardInterrupt:
        ui.print_notice("warn", "Extraction paused safely. Your progress is saved and will resume next time.")
    ui.pause_enter("Press Enter to return to the main menu...")


def flow_create_new_prompt() -> None:
    cfg, out_docx = prompt_builder.run_interactive_wizard("prompt_data_extraction_custom.docx")
    docx_path = Path(out_docx)
    if not docx_path.is_absolute() and docx_path.parent == Path("."):
        docx_path = PROMPTS_DIR / docx_path
    elif not docx_path.is_absolute():
        docx_path = PROJECT_DIR / docx_path

    saved_docx, saved_txt, saved_json = prompt_builder.save_prompt_artifacts(cfg, docx_path)
    ui.clear_screen()
    ui.banner("PROMPT SAVED SUCCESSFULLY", "All protocol files written to Prompts/", badge="READY")
    print()
    print(f"    {ui.dim('Word prompt (.docx)')}  {saved_docx.relative_to(BASE_DIR) if saved_docx.is_relative_to(BASE_DIR) else saved_docx}")
    print(f"    {ui.dim('Text prompt (.txt) ')}  {saved_txt.relative_to(BASE_DIR) if saved_txt.is_relative_to(BASE_DIR) else saved_txt}")
    print(f"    {ui.dim('Config (.json)     ')}  {saved_json.relative_to(BASE_DIR) if saved_json.is_relative_to(BASE_DIR) else saved_json}")
    print()
    print(ui.divider())

    settings = ensure_ai_config()
    script_path = GENERATED_SCRIPTS_DIR / f"extract_{saved_docx.stem}.py"
    if not generate_script_from_prompt(saved_docx, script_path, settings):
        ui.print_notice("err", "Failed to generate extraction script.")
        ui.pause_enter("Press Enter to return to the main menu...")
        return
    print()
    if prompt_builder.ask_yes_no("Your prompt and extraction script are ready! Start (or schedule) extraction now?", default_yes=True):
        run_extraction_script(script_path, saved_docx, settings)


def flow_edit_existing_prompt() -> None:
    editable = [(p, p.with_suffix(".config.json"), ed) for p, _, ed in find_existing_prompts() if p.with_suffix(".config.json").exists()]
    if not editable:
        ui.clear_screen()
        ui.banner("EDIT AN EXISTING PROMPT")
        ui.print_notice("warn", "No editable prompts (.config.json) found in 'Prompts/' yet.")
        ui.pause_enter()
        return

    opts = []
    for idx, (p, _, ed) in enumerate(editable):
        rel = p.relative_to(BASE_DIR) if p.is_relative_to(BASE_DIR) else p
        opts.append(MenuOption(idx, str(rel), f"Edited: {ed}"))

    picked = select_menu(
        opts,
        title="EDIT AN EXISTING PROMPT",
        subtitle="Select a saved protocol from Prompts/ to modify",
        default_index=0,
        allow_back=True,
        clear=True,
    )
    docx_path, cfg_path, _ = editable[picked]
    cfg = prompt_builder.get_default_config()
    cfg.update(json.loads(cfg_path.read_text(encoding="utf-8")))
    updated_cfg, updated_out = prompt_builder.run_edit_loop(cfg, docx_path.name)
    target_docx = Path(updated_out)
    if not target_docx.is_absolute() and target_docx.parent == Path("."):
        target_docx = PROMPTS_DIR / target_docx
    elif not target_docx.is_absolute():
        target_docx = PROJECT_DIR / target_docx

    saved_docx, _, _ = prompt_builder.save_prompt_artifacts(updated_cfg, target_docx)
    print(f"\n[Updated] Saved updated prompt to '{saved_docx.relative_to(BASE_DIR)}'.")
    if prompt_builder.ask_yes_no("Run data extraction with this updated prompt now?", default_yes=False):
        settings = ensure_ai_config()
        script_path = GENERATED_SCRIPTS_DIR / f"extract_{saved_docx.stem}.py"
        if generate_script_from_prompt(saved_docx, script_path, settings):
            run_extraction_script(script_path, saved_docx, settings)


def flow_extract_with_existing_prompt() -> None:
    while True:
        prompts = find_existing_prompts()
        chosen_prompt: Optional[Path] = None
        if prompts:
            opts = []
            for p, origin, edited_str in prompts:
                done_n = get_resume_count(get_prompt_state_file(p))
                prog_tag = f" · {done_n} done" if done_n > 0 else ""
                opts.append(MenuOption(p, p.name, f"{origin} · Edited {edited_str}{prog_tag}"))
            opts.append(MenuOption("__custom__", "Enter a custom file path", "Pick a .docx or .txt prompt outside Prompts/", hotkey="0"))
            picked = select_menu(
                opts,
                title="SELECT EXTRACTION PROMPT",
                subtitle="Choose which protocol to run against Articles/",
                default_index=0,
                allow_back=True,
                clear=True,
            )
            if picked == "__custom__":
                print()
                custom = prompt_builder.ask_input("Path to prompt (.docx or .txt)", "")
                if custom:
                    chosen_prompt = Path(custom)
            else:
                chosen_prompt = picked
        else:
            ui.clear_screen()
            ui.banner("SELECT EXTRACTION PROMPT", "No prompts found in Prompts/ yet")
            print()
            custom = prompt_builder.ask_input("Enter path to your prompt (.docx or .txt)", "")
            if custom:
                chosen_prompt = Path(custom)

        if not chosen_prompt or not chosen_prompt.exists():
            print("[Error] Selected prompt file was not found.")
            return

        settings = ensure_ai_config()
        script_path = GENERATED_SCRIPTS_DIR / f"extract_{chosen_prompt.stem}.py"
        if not generate_script_from_prompt(chosen_prompt, script_path, settings):
            print("[Error] Failed to generate extraction script.")
            return
        try:
            run_extraction_script(script_path, chosen_prompt, settings)
            return
        except GoBack:
            continue


def flow_audit_existing_excel() -> None:
    """Standalone flow: pick any existing .xlsx workbook, choose audit %, and generate/refresh its Audit sheet."""
    while True:
        xlsx_files = sorted(
            [p for p in RESULTS_DIR.glob("*.xlsx") if not p.name.startswith(".") and not p.name.startswith("~$") and not p.name.endswith(".tmp.xlsx")],
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        chosen_xlsx: Optional[Path] = None
        if xlsx_files:
            opts = []
            for p in xlsx_files:
                mtime = datetime.datetime.fromtimestamp(p.stat().st_mtime).strftime("%d/%m/%Y %H:%M")
                size_kb = p.stat().st_size / 1024.0
                opts.append(MenuOption(p, p.name, f"{size_kb:6.1f} KB · Edited {mtime}"))
            opts.append(MenuOption("__custom__", "Enter a custom .xlsx file path", "Pick an Excel file outside Results/", hotkey="0"))
            picked = select_menu(
                opts,
                title="HUMAN AUDIT SAMPLING",
                subtitle="Select an Excel workbook in Results/ to generate or refresh its Audit sheet",
                default_index=0,
                allow_back=True,
                clear=True,
            )
            if picked == "__custom__":
                print()
                custom = prompt_builder.ask_input("Path to Excel workbook (.xlsx)", "")
                if custom:
                    chosen_xlsx = Path(custom)
            else:
                chosen_xlsx = picked
        else:
            ui.clear_screen()
            ui.banner("HUMAN AUDIT SAMPLING", "No .xlsx workbooks found in Results/ yet")
            print()
            custom = prompt_builder.ask_input("Enter path to an existing .xlsx workbook", "")
            if custom:
                chosen_xlsx = Path(custom)

        if not chosen_xlsx or not chosen_xlsx.exists():
            print("  [Error] Excel file not found.")
            return

        try:
            while True:
                pct_raw = prompt_builder.ask_input("  Percentage of Database rows to audit (1-100, recommended 10-20)", "20")
                if pct_raw.isdigit() and 1 <= int(pct_raw) <= 100:
                    pct = int(pct_raw)
                    break
                print("  Please enter an integer between 1 and 100.")
            seed_raw = prompt_builder.ask_input("  Random seed for reproducibility", "42")
            seed = int(seed_raw) if seed_raw.isdigit() else 42
            run_standalone_excel_audit(chosen_xlsx, percent=pct, seed=seed)
            return
        except GoBack:
            continue


def flow_configure_ai() -> None:
    current = load_settings()
    updated = configure_provider_model_and_plan(current)
    ensure_api_key(updated["provider"], force_prompt=True, base_url=updated.get("base_url", ""))
    if prompt_builder.ask_yes_no("\nTest API connection & model access now? (1-token ping)", default_yes=True):
        test_api_connection(updated)


def _collect_analysis_files(prompt_path: Path) -> Dict[str, List[Path]]:
    stem = prompt_path.stem
    prompt_files = [p for p in (prompt_path, prompt_path.with_suffix(".txt"), prompt_path.with_suffix(".config.json")) if p.exists()]
    excel_files: List[Path] = []
    cfg_p = prompt_path.with_suffix(".config.json")
    if cfg_p.exists():
        try:
            xlsx_name = json.loads(cfg_p.read_text(encoding="utf-8")).get("excel_filename", "")
            if xlsx_name:
                xp = RESULTS_DIR / Path(xlsx_name).name
                if xp.exists():
                    excel_files.append(xp)
                if xp.with_suffix(".csv").exists():
                    excel_files.append(xp.with_suffix(".csv"))
        except Exception:
            pass
    script_p = GENERATED_SCRIPTS_DIR / f"extract_{stem}.py"
    script_files = [script_p] if script_p.exists() else []
    state_files = [p for p in (get_prompt_state_file(prompt_path), get_prompt_failed_file(prompt_path)) if p.exists()]
    return {"prompt": prompt_files, "excel": excel_files, "script": script_files, "state": state_files}


def _delete_files_with_confirm(files_to_delete: List[Path]) -> None:
    """Deletes selected files strictly within BASE_DIR after explicit user confirmation."""
    unique, seen = [], set()
    for p in files_to_delete:
        if p.exists() and _is_within_dir(p, BASE_DIR) and str(p.resolve()) not in seen:
            seen.add(str(p.resolve()))
            unique.append(p)
    if not unique:
        print("  [Notice] No matching files exist to delete.")
        return
    print("\n  The following file(s) will be permanently deleted:")
    for p in unique:
        print(f"    - {p.relative_to(BASE_DIR) if p.is_relative_to(BASE_DIR) else p}")
    if prompt_builder.ask_yes_no("\n  Confirm permanent deletion?", default_yes=False):
        deleted = 0
        for p in unique:
            try:
                p.unlink()
                deleted += 1
            except OSError as e:
                print(f"  [Error] Could not delete '{p.name}': {e}")
        print(f"  [Deleted] Removed {deleted} file(s) successfully.")
    else:
        print("  [Cancelled] No files were deleted.")


def _browse_and_delete_by_folder() -> None:
    folders = [
        ("Prompts/", PROMPTS_DIR, ("*.docx", "*.txt", "*.json")),
        ("Results/", RESULTS_DIR, ("*.xlsx", "*.csv")),
        ("_internal/generated_scripts/", GENERATED_SCRIPTS_DIR, ("*.py",)),
        ("_internal/state/", STATE_DIR, ("*.json", "*.txt")),
    ]
    while True:
        print("\n  Choose a folder to browse ('<' = back):")
        for idx, (label, _, _) in enumerate(folders, 1):
            print(f"    [{idx}] {label}")
        f_ch = prompt_builder.ask_input("  Folder (1-4)", "1")
        if not f_ch.isdigit() or not (1 <= int(f_ch) <= len(folders)):
            continue
        label, folder_path, patterns = folders[int(f_ch) - 1]
        found = [p for pat in patterns for p in sorted(folder_path.glob(pat)) if not p.name.startswith("~$") and p.stem.lower() != "prompt_data_extraction_guide"]
        if not found:
            print(f"  No deletable files found in '{label}'.")
            continue
        print(f"\n  Files in '{label}' (comma-separated numbers, e.g., 1,2, or '<' = back):")
        for idx, p in enumerate(found, 1):
            mtime = datetime.datetime.fromtimestamp(p.stat().st_mtime).strftime("%d/%m/%Y %H:%M")
            print(f"    [{idx}] {p.name:<44s} ({mtime})")
        try:
            raw_sel = prompt_builder.ask_input("  File number(s) to delete", "")
            selected = [found[int(t.strip()) - 1] for t in raw_sel.split(",") if t.strip().isdigit() and 1 <= int(t.strip()) <= len(found)]
            if selected:
                _delete_files_with_confirm(selected)
        except GoBack:
            continue


def flow_delete_analysis() -> None:
    while True:
        user_prompts = [(p, o, e) for p, o, e in find_existing_prompts() if p.stem.lower() != "prompt_data_extraction_guide"]
        print("\n" + "=" * 74)
        print("  DELETE AN ANALYSIS (PROMPT, EXCEL, SCRIPT, STATE)  ('<' = back)")
        print("=" * 74)
        if user_prompts:
            for idx, (p, _, edited_str) in enumerate(user_prompts, 1):
                b = _collect_analysis_files(p)
                print(f"  [{idx}] {p.name:<34s} (Edited: {edited_str})")
                print(f"       Prompt:{len(b['prompt'])} | Excel/CSV:{len(b['excel'])} | Script:{len(b['script'])} | State:{len(b['state'])}")
        else:
            print("  No user-created prompts found in 'Prompts/'.")
        print("  [B] Browse & delete individual files by folder")
        choice = prompt_builder.ask_input("Select an analysis number or 'B' to browse", "").strip().lower()
        if not choice:
            return
        try:
            if choice == "b":
                _browse_and_delete_by_folder()
                continue
            if not choice.isdigit() or not (1 <= int(choice) <= len(user_prompts)):
                print("  Invalid selection.")
                continue
            chosen_p = user_prompts[int(choice) - 1][0]
            bundle = _collect_analysis_files(chosen_p)
            print(f"\n  What to delete for '{chosen_p.name}'? (comma-separated, e.g., 2,4 or 5, '<' = back)")
            print(f"    [1] Prompt files           ({len(bundle['prompt'])} file(s))")
            print(f"    [2] Excel & CSV results    ({len(bundle['excel'])} file(s))")
            print(f"    [3] Generated script       ({len(bundle['script'])} file(s))")
            print(f"    [4] Resume state & logs    ({len(bundle['state'])} file(s))")
            print("    [5] DELETE ALL of the above")
            sel = prompt_builder.ask_input("  Choose items to delete", "")
            tokens = {t.strip() for t in sel.split(",") if t.strip()}
            to_del: List[Path] = []
            if "5" in tokens:
                for g in ("prompt", "excel", "script", "state"):
                    to_del.extend(bundle[g])
            else:
                for k, g in (("1", "prompt"), ("2", "excel"), ("3", "script"), ("4", "state")):
                    if k in tokens:
                        to_del.extend(bundle[g])
            if to_del:
                _delete_files_with_confirm(to_del)
        except GoBack:
            continue


def flow_free_api_schedule_advisor() -> None:
    """Interactive Free-Tier API Availability & Best Run-Time Advisor (converted to user's local timezone)."""
    while True:
        settings = load_settings()
        now_local = datetime.datetime.now().astimezone()
        local_tz = now_local.tzinfo or datetime.timezone.utc
        utc_off = now_local.strftime("%z")
        utc_fmt = f"UTC{utc_off[:3]}:{utc_off[3:]}" if len(utc_off) == 5 else "Local"

        gem_reset, gem_rule = _next_quota_reset_local("gemini")
        or_reset, or_rule = _next_quota_reset_local("openrouter")
        gem_cd = _format_countdown(gem_reset - now_local)
        or_cd = _format_countdown(or_reset - now_local)

        gem_hhmm = gem_reset.strftime("%H:%M")
        or_hhmm = or_reset.strftime("%H:%M")
        gem_sweet_end = (gem_reset + datetime.timedelta(hours=4)).strftime("%H:%M")
        or_sweet_end = (or_reset + datetime.timedelta(hours=5)).strftime("%H:%M")

        best_hours, mod_hours, peak_hours = [], [], []
        bar_cells: List[str] = []
        hour_labels: List[str] = []
        marker_cells: List[str] = []
        cur_h = now_local.hour
        for h in range(24):
            load = _local_hour_load(h, local_tz)
            if load == "best":
                best_hours.append(h)
                bar_cells.append(ui.ok("██"))
            elif load == "moderate":
                mod_hours.append(h)
                bar_cells.append(ui.warn("▓▓"))
            else:
                peak_hours.append(h)
                bar_cells.append(ui.err("░░"))
            hour_labels.append(f"{h:02d}")
            marker_cells.append(ui.brand("▲▲") if h == cur_h else "  ")

        cur_load = _local_hour_load(cur_h, local_tz)
        if cur_load == "best":
            now_status = ui.ok("● OFF-PEAK NOW (Ideal time to run!)")
        elif cur_load == "moderate":
            now_status = ui.warn("● MODERATE TRAFFIC NOW (Usually smooth)")
        else:
            now_status = ui.err("● GLOBAL PEAK HOURS NOW (Higher chance of 503/429 on Free Tier)")

        def _render_advisor_header() -> None:
            ui.banner(
                "FREE API AVAILABILITY & BEST RUN TIMES",
                f"Local clock ({utc_fmt})  ·  Now: {now_local.strftime('%a %d/%m %H:%M')}",
                badge="SCHEDULER",
            )
            print()
            print(f"    {_dim('Current Window ')} {now_status}")
            print()
            print(f"    {_bold('DAILY FREE-TIER QUOTA RESETS (YOUR LOCAL TIME)')}")
            print(f"      {_brand('•')} {_bold('Google Gemini')}      Resets {ui.ok(gem_reset.strftime('%a %d/%m at %H:%M'))}  {_dim(f'(in {gem_cd} · {gem_rule})')}")
            print(f"                         {_dim(f'Best post-reset window: {gem_hhmm}–{gem_sweet_end} (100% fresh quota + low traffic)')}")
            print(f"      {_brand('•')} {_bold('OpenRouter :free')}   Resets {ui.ok(or_reset.strftime('%a %d/%m at %H:%M'))}  {_dim(f'(in {or_cd} · {or_rule})')}")
            print(f"                         {_dim(f'Best post-reset window: {or_hhmm}–{or_sweet_end} (fresh daily pool)')}")
            print()
            print(f"    {_bold('24-HOUR TRAFFIC FORECAST (YOUR LOCAL HOURS)')}")
            print(f"      {' '.join(hour_labels[:12])}")
            print(f"      {' '.join(bar_cells[:12])}")
            if any(h == cur_h for h in range(12)):
                print(f"      {' '.join(marker_cells[:12])}")
            print()
            print(f"      {' '.join(hour_labels[12:])}")
            print(f"      {' '.join(bar_cells[12:])}")
            if any(h == cur_h for h in range(12, 24)):
                print(f"      {' '.join(marker_cells[12:])}")
            print()
            print(f"      {ui.ok('██')} Best / Off-Peak : {_summarize_hour_ranges(best_hours)}")
            print(f"      {ui.warn('▓▓')} Moderate        : {_summarize_hour_ranges(mod_hours)}")
            print(f"      {ui.err('░░')} Peak (Avoid)    : {_summarize_hour_ranges(peak_hours)}  {_dim('(US + Europe workday)')}")
            print()
            print(f"    {_dim('Tip: Combine Option [5] Auto Free-Tier Fallback Chain + Option [3] Quota-Reset Schedule!')}")
            print()
            print(ui.divider())

        action = select_menu(
            [
                MenuOption("ping", "Test live API availability right now", f"Send 1-token ping to {settings['provider']} / {settings['model']}"),
                MenuOption("back", "Return to Main Menu", "Go back to ALDET home", hotkey="0"),
            ],
            default_index=0,
            allow_back=True,
            header_fn=_render_advisor_header,
        )
        if action == "back":
            return
        if action == "ping":
            print()
            t0 = time.time()
            ok_ping = test_api_connection(settings)
            dt = time.time() - t0
            if ok_ping:
                ui.print_notice("ok", f"API responded cleanly in {dt:.1f}s — ready for extraction right now!")
            else:
                ui.print_notice("warn", "API did not respond cleanly right now. Consider scheduling for the next Off-Peak or Quota Reset window.")
            ui.pause_enter("Press Enter to refresh schedule view...")


def flow_show_help() -> None:
    print()
    print(_brand("╭──────────────────────────────────────────────────────────────────────────╮"))
    print(_brand("│") + _bold("  ALDET QUICK-START GUIDE & FOLDER MAP                                    ") + _brand("│"))
    print(_brand("╰──────────────────────────────────────────────────────────────────────────╯"))
    print(f"""
  {_bold("1. HOW ALDET WORKS (3-STEP WORKFLOW)")}
     Step 1  Drop your article PDFs & supplements into {_bold("Articles/")}
     Step 2  Configure your AI key (Option [5]) and create or pick a prompt
     Step 3  Run extraction (Option [3]) -> collect tables in {_bold("Results/")}

  {_bold("2. OUTPUT WORKBOOK (6-SHEET EXCEL + UTF-8 CSV)")}
     • Summary     PRISMA-style screening overview & column completeness (%)
     • Database    One row per study case, cohort, sample, or condition
     • Dictionary  Definitions, units/scales, methods, and roles per column
     • Screening   Inventory of all files, inclusion/exclusion & duplicates
     • Evidence    Exact provenance (page, table/figure, excerpt) per value
     • Audit       Random sample of full rows + human review dropdowns

  {_bold("3. FOLDER STRUCTURE (WHAT YOU CAN & CANNOT EDIT)")}
     {_ok("Folders you use:")}
       Articles/   Place your input PDFs & supplementary files here
       Prompts/          Your 12-section extraction prompts & starter guide
       Results/          Finished Excel (.xlsx) & CSV (.csv) exports

     {_warn("System folder (do not edit manually):")}
       _internal/          Core engine, resume checkpoints & generated scripts

  {_bold("4. NAVIGATION")}
     • Use {_bold("↑ / ↓")} arrow keys + {_bold("Enter")} (or press {_bold("1–8")}) in any menu.
     • Use {_bold("← / →")} arrow keys to toggle Yes / No questions.
     • Press {_bold("Esc")} / {_bold("←")} (or type {_bold("'<'")} / {_bold("'back'")}) anytime to return to the previous step.
""")
    print(_dim("  " + "─" * 74))
    ui.pause_enter("Press Enter to return to the main menu...")


def _render_dashboard_header(settings: Dict[str, Any]) -> None:
    """Renders the commercial ALDET home header & live workspace status."""
    pinfo = PROVIDERS.get(settings["provider"], PROVIDERS["gemini"])
    is_local_custom = (
        settings["provider"] == "custom"
        and any(h in (settings.get("base_url") or "").lower() for h in ("localhost", "127.0.0.1"))
    )
    has_key = bool(get_saved_api_key(settings["provider"])) or is_local_custom
    key_badge = _ok("● Ready (saved locally in .env)") if has_key else _warn("○ Not configured yet  ->  Option [5]")

    fb_list = settings.get("fallback_models", [])
    fb_status = ", ".join(fb_list) if fb_list else "Disabled"

    articles_n = len(_list_input_article_files(ARTICLES_DIR))
    prompts_list = find_existing_prompts()
    prompts_n = len(prompts_list)
    results_n = len([
        p for p in RESULTS_DIR.glob("*.xlsx")
        if not p.name.startswith(".") and not p.name.startswith("~$") and not p.name.endswith(".tmp.xlsx")
    ])

    art_badge = _ok(f"{articles_n} file(s)") if articles_n > 0 else _warn("0 files")
    prm_badge = _ok(f"{prompts_n}") if prompts_n > 0 else _warn("0")
    res_badge = _ok(f"{results_n}") if results_n > 0 else _dim("0")

    ui.banner(
        "ALDET  ·  Academic Literature Data Extractor",
        "Multi-Provider AI Extraction  ·  6-Sheet Excel + CSV  ·  Human Audit",
        badge=APP_RELEASE_LABEL,
    )
    print()
    if active_project_name():
        print(f"    {_dim('Project     ')} {_bold(active_project_name())}   {_dim(f'(Projects/{PROJECT_DIR.name}/ — switch projects in the graphical app)')}")
    print(f"    {_dim('AI Engine   ')} {_bold(pinfo['name'])} {_dim('→')} {_brand(settings['model'])}   {_dim(f'(Fallback: {fb_status})')}")
    print(f"    {_dim('Plan & Caps ')} {settings.get('plan_label', settings['plan'])}  {_dim('·')}  {settings['rpm']} RPM · {settings['tpm']:,} TPM · {settings['rpd']} RPD")
    print(f"    {_dim('API Key     ')} {key_badge}")
    print(f"    {_dim('Workspace   ')} Articles/ ({art_badge})  {_dim('·')}  Prompts/ ({prm_badge})  {_dim('·')}  Results/ ({res_badge})")

    if not has_key or articles_n == 0:
        c1 = _ok("[✓]") if articles_n > 0 else _warn("[ ]")
        c2 = _ok("[✓]") if has_key else _warn("[ ]")
        c3 = _ok("[✓]") if prompts_n > 0 else _warn("[ ]")
        print()
        print("    " + _bold("Getting Started Checklist:"))
        print(f"      {c1}  Put your article PDFs in {_bold('Articles/')}  {_dim(f'({articles_n} detected)')}")
        print(f"      {c2}  Configure your AI Provider & API Key       {_dim('-> choose Option [5]')}")
        print(f"      {c3}  Create or select an extraction prompt      {_dim('-> Option [1] or [3]')}")

    print()
    print(ui.divider())


def main() -> None:
    os.chdir(BASE_DIR)
    init_projects()
    ensure_workspace_dirs()
    load_env_file()

    menu_options = [
        MenuOption("1", "Create new extraction prompt", "12-question guided wizard", group="EXTRACTION WORKFLOW", hotkey="1"),
        MenuOption("2", "Edit existing prompt", "Refine a saved protocol", group="EXTRACTION WORKFLOW", hotkey="2"),
        MenuOption("3", "Run / Resume / Pilot extraction", "Full run, Pilot (1-3) or Schedule", group="EXTRACTION WORKFLOW", hotkey="3"),
        MenuOption("4", "Audit an existing Excel workbook", "Generate Human Audit sheet", group="QUALITY & SETTINGS", hotkey="4"),
        MenuOption("5", "AI Provider, Model & API Key", "Configure provider, plan & test", group="QUALITY & SETTINGS", hotkey="5"),
        MenuOption("6", "Manage / Delete analyses", "Clean up prompts, results or state", group="QUALITY & SETTINGS", hotkey="6"),
        MenuOption("7", "Free API Best Hours & Quota Reset", "Off-peak heatmap, reset countdown & live ping", group="SUPPORT", hotkey="7"),
        MenuOption("8", "Quick-Start Guide & Folder Map", "How ALDET works", group="SUPPORT", hotkey="8"),
        MenuOption("9", "Exit", "Close ALDET", group="SUPPORT", hotkey="9"),
    ]

    while True:
        settings = load_settings()
        is_local = (
            settings["provider"] == "custom"
            and any(h in (settings.get("base_url") or "").lower() for h in ("localhost", "127.0.0.1"))
        )
        has_key = bool(get_saved_api_key(settings["provider"])) or is_local
        prompts_n = len(find_existing_prompts())
        default_idx = 4 if not has_key else (0 if prompts_n == 0 else 2)

        try:
            choice = select_menu(
                menu_options,
                default_index=default_idx,
                allow_back=False,
                header_fn=lambda: _render_dashboard_header(settings),
            )
        except KeyboardInterrupt:
            print(_dim("\n\n  Goodbye! Your prompts and results remain safely saved in Prompts/ and Results/.\n"))
            sys.exit(0)

        try:
            if choice == "1":
                flow_create_new_prompt()
            elif choice == "2":
                flow_edit_existing_prompt()
            elif choice == "3":
                flow_extract_with_existing_prompt()
            elif choice == "4":
                flow_audit_existing_excel()
            elif choice == "5":
                flow_configure_ai()
            elif choice == "6":
                flow_delete_analysis()
            elif choice == "7":
                flow_free_api_schedule_advisor()
            elif choice == "8":
                flow_show_help()
            elif choice == "9":
                print(_dim("\n  Goodbye! Your prompts and results remain safely saved in Prompts/ and Results/.\n"))
                sys.exit(0)
        except GoBack:
            continue


if __name__ == "__main__":
    main()
