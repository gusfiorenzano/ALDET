#!/usr/bin/env python3
"""
ALDET Diagnostics, Dependency Checker & Developer Error Logger
==============================================================
Provides:
  1. Secret-redacted developer error logging (_internal/logs/aldet_error.log)
  2. Plain-English error explanations + actionable recovery steps for users
  3. Complete Python / package / folder readiness verification
  4. Exportable developer diagnostic bundle (zero secrets or personal keys)
"""

import datetime
import importlib.metadata
import importlib.util
import os
import platform
import re
import sys
import time
import traceback
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import app_paths
import launcher

LOGS_DIR = launcher.INTERNAL_DIR / "logs"
ERROR_LOG_FILE = LOGS_DIR / "aldet_error.log"
MAX_LOG_BYTES = 2 * 1024 * 1024  # 2 MB cap with automatic rotation
_REQS_CACHE: Optional[Tuple[float, str, bool, List[Dict[str, str]]]] = None
_REQS_CACHE_TTL_SEC = 30.0

CORE_PACKAGES: List[Tuple[str, str, str]] = [
    ("PySide6-Essentials", "PySide6.QtWidgets", "Graphical desktop interface (lightweight Qt Essentials)"),
    ("openpyxl", "openpyxl", "6-sheet Excel (.xlsx) generation, styling & audit"),
    ("requests", "requests", "HTTP client for Claude, OpenAI, DeepSeek, OpenRouter & Local AI"),
    ("pypdf", "pypdf", "PDF page & text extraction"),
]
GEMINI_PACKAGE: Tuple[str, str, str] = (
    "google-genai",
    "google.genai",
    "Google Gemini API client & native PDF file upload",
)


def ensure_logs_dir() -> None:
    LOGS_DIR.mkdir(parents=True, exist_ok=True)


def log_developer_event(
    level: str,
    context: str,
    message: str,
    exc: Optional[BaseException] = None,
    extra: Optional[Dict[str, Any]] = None,
) -> Path:
    """Writes a timestamped, secret-redacted diagnostic entry to _internal/logs/aldet_error.log."""
    ensure_logs_dir()
    try:
        if ERROR_LOG_FILE.exists() and ERROR_LOG_FILE.stat().st_size > MAX_LOG_BYTES:
            backup = ERROR_LOG_FILE.with_suffix(".log.old")
            if backup.exists():
                backup.unlink(missing_ok=True)
            ERROR_LOG_FILE.replace(backup)
    except OSError:
        pass

    ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    safe_msg = launcher.redact_secrets(message)
    lines = [
        "=" * 78,
        f"[{ts}] [{level.upper()}] Context: {context}",
        f"ALDET: {launcher.APP_VERSION_FULL} | OS: {platform.platform()} | Python: {sys.version.split()[0]}",
        f"Message: {safe_msg}",
    ]
    if extra:
        try:
            safe_extra = launcher.redact_secrets(str(extra))
            lines.append(f"Details: {safe_extra}")
        except Exception:
            pass
    if exc is not None:
        tb_str = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        lines.append("Traceback:")
        lines.append(launcher.redact_secrets(tb_str).rstrip())
    lines.append("")

    try:
        fd = os.open(str(ERROR_LOG_FILE), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        try:
            os.chmod(ERROR_LOG_FILE, 0o600)
        except OSError:
            pass
    except OSError:
        pass
    return ERROR_LOG_FILE


def explain_error_for_user(raw_error: Any, context: str = "") -> Tuple[str, str, str]:
    """
    Translates any exception or error text into:
      (short_title, plain_english_explanation, recommended_fix)
    """
    clean = launcher.redact_secrets(str(raw_error or "")).strip()
    low = clean.lower()

    if any(k in low for k in ("permission denied", "errno 13", "being used by another process", "winerror 32")):
        return (
            "File Locked or Permission Denied",
            "ALDET could not write to a file because it is currently open in another program (such as Excel or LibreOffice Calc) or lacks write permission.",
            "Close any open .xlsx / .docx files in Excel or LibreOffice and try again.",
        )
    if any(k in low for k in ("401", "403", "api_key_invalid", "invalid_api_key", "unauthorized", "authentication", "no api key")):
        return (
            "Invalid or Missing API Key",
            "The AI provider rejected the API key or no key has been saved yet for the selected provider.",
            "Open Step 2 (AI & API Configuration), paste a valid API key for your chosen provider, click Save, and run Test Connection.",
        )
    if any(k in low for k in ("perday", "requests_per_day", "requests per day", "daily limit", "quota exceeded")):
        return (
            "Daily Free-Tier Quota Reached",
            "Your AI account reached its daily request limit for the current model.",
            "Enable the Auto Free-Tier Fallback Chain in Step 2 (AI & API Configuration), or schedule extraction for the next quota reset in Free API Hours.",
        )
    if any(k in low for k in ("429", "resource_exhausted", "rate_limit", "too many requests")):
        return (
            "API Rate Limit Reached (HTTP 429)",
            "Too many requests or tokens were sent within one minute.",
            "Lower RPM/TPM in Step 2 (AI & API Configuration) or enable a Fallback Chain so ALDET switches models automatically.",
        )
    if any(k in low for k in ("500", "502", "503", "529", "overloaded", "service unavailable", "unavailable")):
        return (
            "AI Provider Server Temporarily Overloaded",
            "The AI company's servers are experiencing heavy global traffic right now.",
            "Check 'Tools -> Free API Hours' for off-peak windows, or enable a Fallback Chain so ALDET retries with backup models.",
        )
    if any(k in low for k in ("404", "model_not_found", "not found")) and ("model" in low or "api" in context.lower()):
        return (
            "Selected AI Model Not Available (404)",
            "The model ID currently selected is not available for your API account or provider.",
            "Go to Step 2 (AI & API Configuration) and select one of the recommended models from the dropdown list.",
        )
    if any(k in low for k in ("nameresolution", "failed to establish a new connection", "connection refused", "network is unreachable", "ssl", "timed out", "timeout")):
        return (
            "Network or Connection Timeout",
            "ALDET could not reach the AI server or package repository over the network.",
            "Check your internet connection (or local Ollama/LM Studio server URL if using Local/Custom mode) and try again.",
        )
    if any(k in low for k in ("no module named", "modulenotfounderror", "importerror")):
        return (
            "Missing Python Dependency",
            "One of the required Python libraries is not installed in the current environment.",
            "Open Step 1 (System & Requirements) and click 'Install / Repair All Requirements'.",
        )
    if any(k in low for k in ("badzipfile", "not a zip file", "corrupt", "xml")):
        return (
            "Unreadable or Corrupted Document",
            "One of the .docx or .xlsx files could not be parsed (it may be incomplete, password-protected, or saved in an older binary format).",
            "Verify that your files open normally in Word/Excel and re-save as standard .docx / .xlsx if needed.",
        )
    return (
        "Unexpected Application Error",
        clean[:320] if clean else "An unexpected error occurred while performing this operation.",
        "Details were saved to the Developer Error Log (_internal/logs/aldet_error.log). You can export the log in 'Tools -> Manage Files & Logs'.",
    )


def pip_requirement(dist_name: str) -> str:
    """The version range from _internal/requirements.txt for a package (e.g. Qt kept on a
    release that still supports Windows 10), or the bare name when none is given."""
    try:
        lines = (app_paths.RESOURCE_DIR / "requirements.txt").read_text(encoding="utf-8").splitlines()
    except OSError:
        return dist_name
    for line in lines:
        spec = line.split("#", 1)[0].strip()
        name = re.split(r"[<>=!~;\[ ]", spec, maxsplit=1)[0]
        if name and name.lower() == dist_name.lower():
            return spec
    return dist_name


def get_packages_for_provider(provider: Optional[str] = None) -> List[Tuple[str, str, str]]:
    """Returns only the packages required for the user's active AI provider."""
    active = (provider or launcher.load_settings().get("provider", "gemini")).strip().lower()
    if active == "gemini":
        return [CORE_PACKAGES[0], GEMINI_PACKAGE] + CORE_PACKAGES[1:]
    return list(CORE_PACKAGES)


def check_all_requirements(force_refresh: bool = False, provider: Optional[str] = None) -> Tuple[bool, List[Dict[str, str]]]:
    """
    Checks Python version, active-provider packages, and workspace folder write access.
    Uses a short 30s cache keyed by active provider for instant UI navigation.
    """
    global _REQS_CACHE
    active_prov = (provider or launcher.load_settings().get("provider", "gemini")).strip().lower()
    now_t = time.monotonic()
    if (
        not force_refresh
        and _REQS_CACHE is not None
        and _REQS_CACHE[1] == active_prov
        and (now_t - _REQS_CACHE[0]) < _REQS_CACHE_TTL_SEC
    ):
        return _REQS_CACHE[2], _REQS_CACHE[3]

    results: List[Dict[str, str]] = []
    all_ok = True

    # 1. Python runtime check
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    py_ok = (sys.version_info.major, sys.version_info.minor) >= (3, 10)
    if not py_ok:
        all_ok = False
    in_venv = (sys.prefix != getattr(sys, "base_prefix", sys.prefix))
    results.append({
        "name": "Python Runtime (>= 3.10)",
        "purpose": f"Core execution engine ({'Virtualenv active' if in_venv else 'System Python'})",
        "version": py_ver,
        "status": "READY" if py_ok else "OUTDATED",
        "ok": "1" if py_ok else "0",
    })

    # 2. Provider-aware Python packages (zero-import spec + metadata check for fast startup)
    for dist_name, import_name, purpose in get_packages_for_provider(active_prov):
        ver = ""
        pkg_ok = False
        try:
            spec_ok = importlib.util.find_spec(import_name) is not None
        except Exception:
            spec_ok = False
        if spec_ok:
            pkg_ok = True
            try:
                ver = importlib.metadata.version(dist_name)
            except importlib.metadata.PackageNotFoundError:
                if dist_name == "PySide6-Essentials":
                    try:
                        ver = importlib.metadata.version("PySide6")
                    except importlib.metadata.PackageNotFoundError:
                        ver = "installed"
                else:
                    ver = "installed"
        if not pkg_ok:
            all_ok = False
        results.append({
            "name": dist_name,
            "purpose": purpose,
            "version": ver if pkg_ok else "Not installed",
            "status": "READY" if pkg_ok else "MISSING",
            "ok": "1" if pkg_ok else "0",
        })

    # 3. Workspace folders write check
    launcher.ensure_workspace_dirs()
    ensure_logs_dir()
    folders_ok = True
    for d in (launcher.ARTICLES_DIR, launcher.PROMPTS_DIR, launcher.RESULTS_DIR, launcher.STATE_DIR, LOGS_DIR):
        if not d.exists() or not os.access(d, os.W_OK):
            folders_ok = False
    if not folders_ok:
        all_ok = False
    results.append({
        "name": "Workspace Folders",
        "purpose": "Read/write access to Articles/, Prompts/, Results/ & _internal/",
        "version": "5 folders verified" if folders_ok else "Permission issue",
        "status": "READY" if folders_ok else "ERROR",
        "ok": "1" if folders_ok else "0",
    })

    _REQS_CACHE = (now_t, active_prov, all_ok, results)
    return all_ok, results


def read_recent_error_log(max_chars: int = 40000) -> str:
    ensure_logs_dir()
    if not ERROR_LOG_FILE.exists():
        return "No errors recorded yet. Log file: _internal/logs/aldet_error.log"
    try:
        txt = ERROR_LOG_FILE.read_text(encoding="utf-8", errors="replace")
        if not txt.strip():
            return "No errors recorded yet. Log file: _internal/logs/aldet_error.log"
        return txt[-max_chars:] if len(txt) > max_chars else txt
    except OSError as e:
        return f"Could not read error log: {e}"


def clear_error_log() -> None:
    ensure_logs_dir()
    if ERROR_LOG_FILE.exists():
        ERROR_LOG_FILE.write_text("", encoding="utf-8")


def build_diagnostic_report() -> str:
    """Builds a complete, secret-free diagnostic report ready to share with a developer."""
    all_ok, reqs = check_all_requirements()
    settings = launcher.load_settings()
    safe_settings = {k: v for k, v in settings.items() if "key" not in k.lower()}
    has_key = bool(launcher.get_saved_api_key(settings.get("provider", "gemini")))
    n_art = len(launcher._list_input_article_files(launcher.ARTICLES_DIR))
    n_prm = len(launcher.find_existing_prompts())
    n_res = len([p for p in launcher.RESULTS_DIR.glob("*.xlsx") if not p.name.startswith(".") and not p.name.startswith("~$")])

    lines = [
        "ALDET DEVELOPER DIAGNOSTIC REPORT",
        "=" * 78,
        f"Generated At   : {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"App Version    : {launcher.APP_VERSION}",
        f"Release Stage  : {launcher.APP_RELEASE_STAGE} (Software Release Life Cycle)",
        f"OS / Platform  : {platform.platform()}",
        f"Python         : {sys.version}",
        f"Executable     : {sys.executable}",
        f"Environment OK : {'YES' if all_ok else 'NO'}",
        f"API Key Set    : {'YES (redacted)' if has_key else 'NO'}",
        f"Active Settings: {safe_settings}",
        f"Workspace      : Articles={n_art} | Prompts={n_prm} | Results={n_res}",
        "",
        "REQUIREMENTS CHECK:",
    ]
    for r in reqs:
        lines.append(f"  - {r['name']:<26s} | {r['status']:<8s} | {r['version']} | {r['purpose']}")
    lines.extend([
        "",
        "RECENT ERROR LOG (_internal/logs/aldet_error.log):",
        "-" * 78,
        read_recent_error_log(25000),
    ])
    return "\n".join(lines)
