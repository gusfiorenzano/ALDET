#!/usr/bin/env python3
"""
ALDET Shared Terminal UI Components
===================================
Zero-dependency, cross-platform commercial CLI toolkit (Linux, macOS, Windows):
  - Arrow-key interactive menus (↑/↓ + Enter, number shortcuts, Esc/← to go back)
  - Arrow-key Yes/No toggles (←/→ + Enter, y/n shortcuts)
  - Clean boxed headers, progress bars, and high-readability questionnaire cards
  - Graceful automatic fallback to numbered input when running non-interactively
"""

import os
import re
import select
import shutil
import sys
import textwrap
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Callable, List, Optional, Sequence

BACK_TOKENS = {"<", "back", "voltar"}
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


class GoBack(Exception):
    """Raised when the user presses Esc/← or types '<' / 'back' to return to the previous step."""


def _detect_ansi_support() -> bool:
    if os.environ.get("NO_COLOR"):
        return False
    if not sys.stdout.isatty():
        return False
    if os.name == "nt":
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
            mode = ctypes.c_ulong()
            if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
                kernel32.SetConsoleMode(handle, mode.value | 0x0004)  # ENABLE_VIRTUAL_TERMINAL_PROCESSING
                return True
        except Exception:
            return False
    return True


USE_COLOR = _detect_ansi_support()


def is_interactive_tty() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def _st(text: str, code: str) -> str:
    return f"\033[{code}m{text}\033[0m" if USE_COLOR else text


def brand(text: str) -> str:
    return _st(text, "1;36")


def accent(text: str) -> str:
    return _st(text, "36")


def bold(text: str) -> str:
    return _st(text, "1;97")


def ok(text: str) -> str:
    return _st(text, "1;32")


def warn(text: str) -> str:
    return _st(text, "1;33")


def err(text: str) -> str:
    return _st(text, "1;31")


def dim(text: str) -> str:
    return _st(text, "90")


def visible_len(text: str) -> int:
    return len(_ANSI_RE.sub("", text))


def pad_visible(text: str, width: int) -> str:
    vlen = visible_len(text)
    if vlen >= width:
        return text
    return text + (" " * (width - vlen))


def clear_screen() -> None:
    if is_interactive_tty():
        sys.stdout.write("\033[2J\033[H")
        sys.stdout.flush()


def divider(width: int = 74, indent: str = "  ") -> str:
    return indent + dim("─" * width)


def banner(title: str, subtitle: str = "", badge: str = "", width: int = 74) -> None:
    inner = width - 2
    print()
    print("  " + brand("╭" + ("─" * inner) + "╮"))
    if badge:
        left = f"  {bold(title)}"
        right = f"{brand(badge)}  "
        gap = max(1, inner - visible_len(left) - visible_len(right))
        line1 = left + (" " * gap) + right
    else:
        line1 = pad_visible(f"  {bold(title)}", inner)
    print("  " + brand("│") + line1 + brand("│"))
    if subtitle:
        line2 = pad_visible(f"  {dim(subtitle)}", inner)
        print("  " + brand("│") + line2 + brand("│"))
    print("  " + brand("╰" + ("─" * inner) + "╯"))


def step_header(
    step: int,
    total: int,
    title: str,
    description: str = "",
    examples: Optional[Sequence[str]] = None,
    tip: str = "Enter = keep default  ·  < or back = previous question",
    clear: bool = True,
) -> None:
    """Renders a clean, spacious commercial card for each questionnaire step."""
    if clear:
        clear_screen()
    bar_w = 24
    filled = max(1, int(round((step / max(total, 1)) * bar_w)))
    bar = brand("━" * filled) + dim("─" * (bar_w - filled))
    pct = int(round((step / max(total, 1)) * 100))

    print()
    print(f"  {brand('ALDET')}  {dim('·')}  {bold('Prompt Designer')}   {dim(f'Question {step} of {total}')}   {bar}  {dim(f'{pct}%')}")
    print(divider())
    print()
    print(f"  {bold(title)}")
    if description:
        for line in description.splitlines():
            print(f"  {line}")
    if examples:
        print()
        print(f"  {dim('Examples:')}")
        for ex in examples:
            print(f"    {accent('•')} {dim(ex)}")
    if tip:
        print()
        print(f"  {dim(tip)}")
    print()


def print_notice(kind: str, message: str) -> None:
    if kind == "ok":
        print(f"\n  {ok('✓')}  {message}")
    elif kind == "warn":
        print(f"\n  {warn('!')}  {message}")
    elif kind == "err":
        print(f"\n  {err('✗')}  {message}")
    else:
        print(f"\n  {brand('i')}  {message}")


def pause_enter(message: str = "Press Enter to continue...") -> None:
    try:
        input(f"\n  {dim(message)}")
    except EOFError:
        pass


# ==============================================================================
# CROSS-PLATFORM RAW KEYBOARD READER
# ==============================================================================

@contextmanager
def _raw_terminal():
    """Keeps stdin in raw mode for the full duration of a menu/toggle, restoring cleanly on exit."""
    if os.name == "nt":
        yield
        return
    import termios
    import tty

    fd = sys.stdin.fileno()
    old_settings = termios.tcgetattr(fd)
    try:
        tty.setraw(fd)
        yield
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)


def _read_key_raw() -> str:
    """Reads a single keypress while stdin is already in raw mode (Linux/macOS) or via msvcrt (Windows)."""
    if os.name == "nt":
        import msvcrt
        ch = msvcrt.getwch()
        if ch in ("\x00", "\xe0"):
            ch2 = msvcrt.getwch()
            return {"H": "UP", "P": "DOWN", "K": "LEFT", "M": "RIGHT"}.get(ch2, "")
        if ch in ("\r", "\n"):
            return "ENTER"
        if ch == "\x1b":
            return "ESC"
        if ch == "\x03":
            raise KeyboardInterrupt
        return ch

    fd = sys.stdin.fileno()
    ch = os.read(fd, 1).decode("utf-8", errors="ignore")
    if ch == "\x03":
        raise KeyboardInterrupt
    if ch in ("\r", "\n"):
        return "ENTER"
    if ch == "\x1b":
        r, _, _ = select.select([fd], [], [], 0.04)
        if not r:
            return "ESC"
        ch2 = os.read(fd, 1).decode("utf-8", errors="ignore")
        if ch2 in ("[", "O"):
            r2, _, _ = select.select([fd], [], [], 0.04)
            if r2:
                ch3 = os.read(fd, 1).decode("utf-8", errors="ignore")
                return {"A": "UP", "B": "DOWN", "C": "RIGHT", "D": "LEFT"}.get(ch3, "ESC")
        return "ESC"
    return ch


# ==============================================================================
# ARROW-KEY MENU SELECTOR
# ==============================================================================

@dataclass
class MenuOption:
    value: Any
    label: str
    description: str = ""
    badge: str = ""
    group: str = ""
    hotkey: str = ""


def _render_menu_lines(
    options: Sequence[MenuOption],
    selected_idx: int,
    label_width: int,
    show_numbers: bool = True,
    max_width: int = 0,
) -> List[str]:
    lines: List[str] = []
    last_group = ""
    for idx, opt in enumerate(options):
        if opt.group and opt.group != last_group:
            if lines:
                lines.append("")
            lines.append(f"    {bold(opt.group)}")
            last_group = opt.group

        is_sel = (idx == selected_idx)
        key_str = opt.hotkey if opt.hotkey else (str(idx + 1) if show_numbers and idx < 9 else " ")
        num_pill = f"[{key_str}]" if key_str.strip() else "   "

        lbl_padded = pad_visible(opt.label, label_width)
        desc_part = f"  {opt.description}" if opt.description else ""
        badge_part = f"  {opt.badge}" if opt.badge else ""

        if is_sel:
            pointer = brand("❯")
            row = f"   {pointer} {brand(num_pill)}  {bold(lbl_padded)}{accent(desc_part)}{badge_part}"
        else:
            row = f"     {dim(num_pill)}  {lbl_padded}{dim(desc_part)}{badge_part}"

        if max_width > 24 and visible_len(row) > max_width and opt.description:
            # Place long description on clean indented sub-line(s) so NO row wraps unexpectedly
            if is_sel:
                header_row = f"   {brand('❯')} {brand(num_pill)}  {bold(opt.label)}{badge_part}"
            else:
                header_row = f"     {dim(num_pill)}  {opt.label}{badge_part}"
            lines.append(header_row)
            sub_w = max(20, max_width - 12)
            for dline in (textwrap.wrap(opt.description, width=sub_w) or [opt.description]):
                lines.append(f"           {accent(dline) if is_sel else dim(dline)}")
        else:
            lines.append(row)
    return lines


def select_menu(
    options: Sequence[MenuOption],
    title: str = "",
    subtitle: str = "",
    default_index: int = 0,
    allow_back: bool = True,
    header_fn: Optional[Callable[[], None]] = None,
    hint: str = "",
    clear: bool = False,
) -> Any:
    """
    Commercial arrow-key menu selector.
    - Interactive TTY: navigate with ↑/↓ (or k/j), confirm with Enter, quick-select with 1-9/hotkeys,
      go back with Esc / ← / '<' (when allow_back=True).
    - Non-TTY fallback: numbered input() prompt for compatibility with scripts & automated tests.
    """
    if not options:
        raise ValueError("select_menu requires at least one option")

    sel = max(0, min(default_index, len(options) - 1))
    label_width = min(40, max(22, max(visible_len(o.label) for o in options) + 2))

    # Build quick-hotkey lookup (1..9 + custom single-char hotkeys)
    hotkey_map = {}
    for idx, opt in enumerate(options):
        if opt.hotkey:
            hotkey_map[opt.hotkey.lower()] = idx
        elif idx < 9:
            hotkey_map[str(idx + 1)] = idx

    # Non-interactive fallback (piped stdin / automated tests)
    if not is_interactive_tty():
        if header_fn:
            header_fn()
        elif title:
            banner(title, subtitle)
        print()
        for line in _render_menu_lines(options, sel, label_width):
            print(line)
        print()
        default_key = options[sel].hotkey or str(sel + 1)
        prompt_str = f"  Select an option [{default_key}]: "
        try:
            raw = input(prompt_str).strip()
        except EOFError:
            raw = ""
        if not raw:
            return options[sel].value
        if allow_back and raw.lower() in BACK_TOKENS:
            raise GoBack()
        if raw.lower() in hotkey_map:
            return options[hotkey_map[raw.lower()]].value
        if raw.isdigit() and 1 <= int(raw) <= len(options):
            return options[int(raw) - 1].value
        return options[sel].value

    # Interactive TTY arrow-key loop
    nav_hint = hint or (
        "↑/↓ Navigate  ·  Enter Select  ·  1-9 Quick Pick  ·  Esc / ← Back"
        if allow_back
        else "↑/↓ Navigate  ·  Enter Select  ·  1-9 Quick Pick"
    )

    if clear or header_fn:
        clear_screen()
        if header_fn:
            header_fn()
        elif title:
            banner(title, subtitle)
    elif title:
        print()
        print(f"  {bold(title)}")
        if subtitle:
            print(f"  {dim(subtitle)}")

    print()
    lines_printed = 0

    def _physical_rows(ln: str, term_w: int) -> int:
        vlen = visible_len(ln)
        if vlen == 0:
            return 1
        return ((vlen - 1) // max(term_w, 1)) + 1

    def _draw() -> int:
        term_w = max(40, shutil.get_terminal_size((80, 24)).columns)
        menu_lines = _render_menu_lines(options, sel, label_width, max_width=term_w - 2)
        menu_lines.append("")
        for hline in (textwrap.wrap(nav_hint, width=max(24, term_w - 4)) or [nav_hint]):
            menu_lines.append(f"  {dim(hline)}")
        sys.stdout.write("\r\033[J")
        phys_total = 0
        for ln in menu_lines:
            sys.stdout.write("\r\033[2K" + ln + "\r\n")
            phys_total += _physical_rows(ln, term_w)
        sys.stdout.flush()
        return phys_total

    sys.stdout.write("\033[?25l")  # Hide cursor while navigating
    sys.stdout.flush()
    try:
        with _raw_terminal():
            lines_printed = _draw()
            while True:
                key = _read_key_raw()
                if key in ("UP", "k", "K"):
                    sel = (sel - 1) % len(options)
                elif key in ("DOWN", "j", "J"):
                    sel = (sel + 1) % len(options)
                elif key == "ENTER":
                    return options[sel].value
                elif allow_back and key in ("ESC", "LEFT", "<"):
                    raise GoBack()
                elif len(key) == 1 and key.lower() in hotkey_map:
                    sel = hotkey_map[key.lower()]
                    sys.stdout.write(f"\033[{lines_printed}A")
                    lines_printed = _draw()
                    return options[sel].value
                else:
                    continue

                sys.stdout.write(f"\033[{lines_printed}A")
                lines_printed = _draw()
    finally:
        sys.stdout.write("\033[?25h")  # Always restore cursor
        sys.stdout.flush()


# ==============================================================================
# ARROW-KEY YES / NO TOGGLE & HIGH-READABILITY TEXT INPUT
# ==============================================================================

def ask_yes_no(
    prompt: str,
    default_yes: bool = True,
    allow_back: bool = True,
    yes_label: str = "Yes",
    no_label: str = "No",
) -> bool:
    """Arrow-key horizontal Yes/No toggle with y/n shortcuts and Esc/← back support."""
    if not is_interactive_tty():
        hint = "Y/n" if default_yes else "y/N"
        while True:
            try:
                raw = input(f"  {prompt} [{hint}]: ").strip().lower()
            except EOFError:
                return default_yes
            if allow_back and raw in BACK_TOKENS:
                raise GoBack()
            if not raw:
                return default_yes
            if raw in ("y", "yes", "s", "sim"):
                return True
            if raw in ("n", "no", "nao", "não"):
                return False
            print("  Please answer y (yes) or n (no).")

    val = bool(default_yes)
    hint = "←/→ Toggle  ·  Enter Confirm  ·  Esc Back" if allow_back else "←/→ Toggle  ·  Enter Confirm"

    print(f"  {bold(prompt.strip())}")
    sys.stdout.write("\033[?25l")
    sys.stdout.flush()

    def _draw_toggle() -> None:
        if val:
            yes_part = brand(f"❯ [ {yes_label} ]")
            no_part = dim(f"    {no_label}  ")
        else:
            yes_part = dim(f"    {yes_label}  ")
            no_part = brand(f"❯ [ {no_label} ]")
        sys.stdout.write(f"\r\033[2K    {yes_part}    {no_part}      {dim(hint)}")
        sys.stdout.flush()

    try:
        with _raw_terminal():
            _draw_toggle()
            while True:
                key = _read_key_raw()
                if key in ("LEFT", "RIGHT", "UP", "DOWN", "\t", " "):
                    val = not val
                    _draw_toggle()
                elif key in ("y", "Y", "s", "S"):
                    val = True
                    _draw_toggle()
                    sys.stdout.write("\r\n")
                    return True
                elif key in ("n", "N"):
                    val = False
                    _draw_toggle()
                    sys.stdout.write("\r\n")
                    return False
                elif key == "ENTER":
                    sys.stdout.write("\r\n")
                    return val
                elif allow_back and key in ("ESC", "<"):
                    sys.stdout.write("\r\n")
                    raise GoBack()
    finally:
        sys.stdout.write("\033[?25h")
        sys.stdout.flush()


def ask_input(prompt: str, default: str = "", allow_back: bool = True, hint: str = "") -> str:
    """High-readability text input with muted default display and '<' / 'back' navigation."""
    clean_prompt = prompt.strip()
    if not is_interactive_tty():
        suffix = f" [{default}]" if default else ""
        try:
            ans = input(f"  {clean_prompt}{suffix}: ").strip()
        except EOFError:
            ans = ""
        if allow_back and ans.lower() in BACK_TOKENS:
            raise GoBack()
        return ans if ans else default

    print(f"  {bold(clean_prompt)}")
    if hint:
        print(f"  {dim(hint)}")
    if default:
        term_w = shutil.get_terminal_size((80, 24)).columns
        wrap_w = max(44, min(term_w - 13, 86))
        wrapped = textwrap.wrap(default, width=wrap_w) or [default]
        print(f"  {dim('Default:')} {dim(wrapped[0])}")
        for cont in wrapped[1:]:
            print(f"           {dim(cont)}")
    try:
        ans = input(f"  {brand('❯')} ").strip()
    except EOFError:
        ans = ""
    if allow_back and ans.lower() in BACK_TOKENS:
        raise GoBack()
    return ans if ans else default
