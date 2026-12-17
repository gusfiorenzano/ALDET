"""
Console output: thread-safe print (with the parallel worker's tag), colours, banners and step logs.
"""

import builtins
import os
import re
import sys
import threading
from typing import Any, Dict


# Windows: helper programs (LibreOffice, antiword) start without a console window.
_NO_WINDOW: Dict[str, Any] = {"creationflags": 0x08000000} if os.name == "nt" else {}

class _ThreadState(threading.local):
    """Per-thread status: several articles can be extracted at the same time (--workers)."""

    def __init__(self) -> None:
        self.last_api_error = ""
        self.last_used_model = ""
        self.tag = ""  # e.g. "[#3]": marks the lines a parallel worker prints
        self.finishing = False  # this thread's article was started before a pause: finish it
        self.dropped = False  # a pause came while this article was failing: not retried, redone next run
        self.req_count = 0  # AI answers received for the current article (Quality_Report)
        self.tok_count = 0  # tokens reported by the provider for the current article
        self.plan_model_used = ""  # --plan-model, when it answered for the current article

_TS = _ThreadState()

_PRINT_LOCK = threading.RLock()

_LINE_START_RE = re.compile(r"^(\s*)(?=\S)", re.MULTILINE)

def print(*args, **kwargs) -> None:  # noqa: A001 - shadows the builtin for this script only
    """Thread-safe print; a parallel worker's lines start with its batch tag."""
    tag = _TS.tag
    if tag and args and kwargs.get("file") is None:
        text = kwargs.pop("sep", " ").join(str(a) for a in args)
        args = (_LINE_START_RE.sub(lambda m: m.group(1) + tag + " ", text),)
    with _PRINT_LOCK:
        builtins.print(*args, **kwargs)

_ANSI_STRIP_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

def _force_utf8_streams() -> None:
    """Write UTF-8 even when stdout is a pipe on Windows (it then defaults to cp1252,
    which cannot encode the box-drawing banner and stops the run with UnicodeEncodeError)."""
    for stream in (sys.stdout, sys.stderr):
        try:
            if stream is not None and (stream.encoding or "").lower().replace("-", "") != "utf8":
                stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

_force_utf8_streams()

def _detect_ansi() -> bool:
    if os.environ.get("NO_COLOR") or not sys.stdout.isatty():
        return False
    if os.name == "nt":
        try:
            import ctypes
            k32 = ctypes.windll.kernel32
            h = k32.GetStdHandle(-11)
            mode = ctypes.c_ulong()
            if k32.GetConsoleMode(h, ctypes.byref(mode)):
                k32.SetConsoleMode(h, mode.value | 0x0004)
                return True
        except Exception:
            return False
    return True

_USE_COLOR = _detect_ansi()

def _st(text: str, code: str) -> str:
    return f"\033[{code}m{text}\033[0m" if _USE_COLOR else text

def _brand(s: str) -> str: return _st(s, "1;36")

def _accent(s: str) -> str: return _st(s, "36")

def _bold(s: str) -> str: return _st(s, "1;97")

def _ok(s: str) -> str: return _st(s, "1;32")

def _warn(s: str) -> str: return _st(s, "1;33")

def _err(s: str) -> str: return _st(s, "1;31")

def _dim(s: str) -> str: return _st(s, "90")

def _vlen(s: str) -> int:
    return len(_ANSI_STRIP_RE.sub("", s))

def _pad(s: str, width: int) -> str:
    return s + (" " * max(0, width - _vlen(s)))

def _divider(width: int = 74) -> str:
    return "  " + _dim("─" * width)

def _banner(title: str, subtitle: str = "", badge: str = "", width: int = 74) -> None:
    inner = width - 2
    print()
    print("  " + _brand("╭" + ("─" * inner) + "╮"))
    if badge:
        left = f"  {_bold(title)}"
        right = f"{_brand(badge)}  "
        gap = max(1, inner - _vlen(left) - _vlen(right))
        line1 = left + (" " * gap) + right
    else:
        line1 = _pad(f"  {_bold(title)}", inner)
    print("  " + _brand("│") + line1 + _brand("│"))
    if subtitle:
        print("  " + _brand("│") + _pad(f"  {_dim(subtitle)}", inner) + _brand("│"))
    print("  " + _brand("╰" + ("─" * inner) + "╯"))

def _log_step(tag: str, message: str) -> None:
    print(f"    {_brand('▸')} {_bold(tag)}  {message}", flush=True)

def _log_ok(message: str) -> None:
    print(f"    {_ok('✓')} {message}", flush=True)

def _log_warn(title: str, detail: str = "") -> None:
    print(f"    {_warn('!')} {_warn(title)}", flush=True)
    if detail:
        print(f"      {_dim(detail)}", flush=True)

def _log_err(title: str, detail: str = "") -> None:
    print(f"    {_err('✗')} {_err(title)}", flush=True)
    if detail:
        print(f"      {_dim(detail)}", flush=True)
