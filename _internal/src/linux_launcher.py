#!/usr/bin/env python3
"""
ALDET — Academic Literature Data Extractor (Linux launcher)
===========================================================
ALDET.desktop -> _internal/bin/START_ALDET.sh -> this file.

Makes ALDET start like any desktop app (the Linux twin of ALDET.exe):
  - Shows a branded splash window right away (no terminal) and keeps it up until
    the ALDET main window reports it is ready.
  - First run: checks Python 3.10+, creates the private environment (.venv) and
    installs _internal/requirements.txt, with live progress in the same window.
    Full output goes to _internal/logs/launcher.log.
  - Later runs: a marker in .venv (hash of requirements.txt) makes startup
    instant; an updated requirements.txt triggers an automatic update.
  - If ALDET fails to start, offers a one-click repair (and the missing system
    packages Debian/Ubuntu commonly lack: python3-venv, libxcb-cursor0).
  - Opening ALDET while it is already running brings that window forward.

Standard library only (it runs with the system python3 before .venv exists).
Window toolkits, in order: Tk, zenity, the terminal. Force one for testing or
troubleshooting with ALDET_LAUNCHER_UI=tk|zenity|terminal.
"""

import hashlib
import html
import os
import queue
import re
import select
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import single_instance  # noqa: E402

INTERNAL_DIR = SRC_DIR.parent
ROOT_DIR = INTERNAL_DIR.parent
VENV_DIR = ROOT_DIR / ".venv"
VENV_PY = VENV_DIR / "bin" / "python3"
MARKER = VENV_DIR / "aldet_ready.txt"
REQUIREMENTS = INTERNAL_DIR / "requirements.txt"
LOGS_DIR = INTERNAL_DIR / "logs"
SETUP_LOG = LOGS_DIR / "launcher.log"
GUI_LOG = LOGS_DIR / "gui_startup.log"
ASSETS_DIR = INTERNAL_DIR / "assets"
GUI_SCRIPT = SRC_DIR / "gui_app.py"

MIN_PYTHON = (3, 10)
READY_TIMEOUT = 120
APP_SUBTITLE = "Academic Literature Data Extractor"
SETUP_NOTE = "First-time setup · this only happens once"
ELLIPSIS = "…"


class SetupError(Exception):
    """A user-facing error: the message is shown as is."""


class Cancelled(Exception):
    """The user chose not to continue."""


# --------------------------------------------------------------------- helpers

def version_label() -> str:
    try:
        text = (SRC_DIR / "launcher.py").read_text(encoding="utf-8")
    except OSError:
        return ""
    num = re.search(r'^APP_VERSION_NUMBER\s*=\s*"([^"]+)"', text, re.M)
    stage = re.search(r'^APP_RELEASE_STAGE\s*=\s*"([^"]+)"', text, re.M)
    label = "v" + num.group(1) if num else ""
    if stage:
        label += " · " + stage.group(1)
    return label


class Log:
    fh = None

    @classmethod
    def open(cls) -> None:
        if cls.fh:
            return
        try:
            LOGS_DIR.mkdir(parents=True, exist_ok=True)
            cls.fh = open(str(SETUP_LOG), "a", encoding="utf-8", errors="replace")
            cls.write("\n===== ALDET launcher %s  %s =====" % (version_label(), time.strftime("%Y-%m-%d %H:%M:%S")))
        except OSError:
            cls.fh = None

    @classmethod
    def write(cls, text: str) -> None:
        if cls.fh:
            cls.fh.write(text.rstrip("\n") + "\n")
            cls.fh.flush()


def open_path(path: Path) -> None:
    opener = shutil.which("xdg-open")
    if opener:
        subprocess.Popen([opener, str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)


def child_env() -> dict:
    env = os.environ.copy()
    env.update({
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUNBUFFERED": "1",
        "PIP_NO_INPUT": "1",
        "PIP_DISABLE_PIP_VERSION_CHECK": "1",
    })
    return env


def run_quiet(cmd, timeout: int = 180) -> int:
    try:
        return subprocess.run(cmd, cwd=str(ROOT_DIR), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              stdin=subprocess.DEVNULL, timeout=timeout).returncode
    except (OSError, subprocess.SubprocessError):
        return -1


class PipProgress:
    """Turns pip output lines into friendly progress details."""

    def __init__(self, ui) -> None:
        self.ui = ui
        self.pkg = ""
        self.last_error = ""

    def feed(self, line: str) -> None:
        s = line.strip()
        if s.startswith("Collecting "):
            self.pkg = re.split(r"[\s<>=!~\[;(]", s[len("Collecting "):], maxsplit=1)[0]
            self.ui.status(None, "Fetching %s%s" % (self.pkg, ELLIPSIS))
        elif s.startswith("Downloading ") and self.pkg:
            size = re.search(r"\(([^()]+)\)\s*$", s)
            if size:
                self.ui.status(None, "Downloading %s (%s)%s" % (self.pkg, size.group(1), ELLIPSIS))
            else:
                self.ui.status(None, "Downloading %s%s" % (self.pkg, ELLIPSIS))
        elif s.startswith("Using cached ") and self.pkg:
            self.ui.status(None, "Preparing %s%s" % (self.pkg, ELLIPSIS))
        elif s.startswith("Installing collected packages"):
            self.ui.status(None, "Installing components" + ELLIPSIS)
        elif s.startswith("Successfully installed"):
            self.ui.status(None, "Finishing up" + ELLIPSIS)
        elif s.startswith("ERROR"):
            self.last_error = s


def run_logged(cmd, progress=None):
    """Runs a command, logs its output, feeds lines to progress. Returns (code, output)."""
    Log.write("> " + " ".join(str(c) for c in cmd))
    lines = []
    try:
        proc = subprocess.Popen([str(c) for c in cmd], cwd=str(ROOT_DIR), env=child_env(),
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                universal_newlines=True, encoding="utf-8", errors="replace", bufsize=1)
    except OSError as exc:
        Log.write("  (could not start: %s)" % exc)
        return -1, str(exc)
    for line in proc.stdout:
        Log.write(line)
        lines.append(line)
        if len(lines) > 400:
            del lines[:200]
        if progress:
            progress.feed(line)
    code = proc.wait()
    Log.write("  (exit code %d)" % code)
    return code, "".join(lines)


# ----------------------------------------------------------------- environment

def requirements_hash() -> str:
    try:
        data = REQUIREMENTS.read_bytes().replace(b"\r", b"")
    except OSError:
        data = b""
    return hashlib.sha256(data).hexdigest()[:16]


def venv_usable() -> bool:
    return VENV_PY.exists() and os.access(str(VENV_PY), os.X_OK)


def gui_imports_ok() -> bool:
    return run_quiet([str(VENV_PY), "-c", "import PySide6.QtWidgets"]) == 0


def marker_state(digest: str) -> int:
    """1 = marker matches, 0 = differs, -1 = no marker."""
    try:
        return 1 if MARKER.read_text(encoding="ascii").strip() == digest else 0
    except (OSError, UnicodeDecodeError):
        return -1


def write_marker(digest: str) -> None:
    try:
        MARKER.write_text(digest, encoding="ascii")
    except OSError:
        pass


def environment_state(force_repair: bool) -> str:
    """ready | fresh | update | repair"""
    if not venv_usable():
        return "fresh"
    if force_repair:
        return "repair"
    digest = requirements_hash()
    marker = marker_state(digest)
    if marker == 1:
        return "ready"
    if marker == -1 and gui_imports_ok():
        # Environment made by an older ALDET or by hand: adopt it if it works.
        write_marker(digest)
        return "ready"
    return "update"


def install_system_package(ui, package: str, reason: str) -> bool:
    """Offers to install a Debian/Ubuntu package with pkexec (asks the user's password)."""
    if not (shutil.which("pkexec") and shutil.which("apt-get")):
        raise SetupError("%s\n\nInstall it with:\n    sudo apt install %s\n\nthen open ALDET again." % (reason, package))
    if not ui.ask("%s\n\nInstall it now? You will be asked for your password." % reason, "Install", "Cancel"):
        raise Cancelled()
    ui.status("Installing %s" % package, "Waiting for your password" + ELLIPSIS)
    Log.open()
    code, _ = run_logged(["pkexec", "apt-get", "install", "-y", package])
    if code != 0:
        raise SetupError("%s could not be installed.\n\nInstall it with:\n    sudo apt install %s" % (package, package))
    return True


def create_venv(ui, clear: bool) -> None:
    cmd = [sys.executable, "-m", "venv"]
    if clear or VENV_DIR.exists():
        cmd.append("--clear")
    cmd.append(str(VENV_DIR))
    for attempt in range(2):
        code, out = run_logged(cmd)
        if code == 0 and venv_usable():
            return
        missing = re.search(r"apt(?:-get)? install (python3[\w.]*-venv)", out)
        if attempt == 0 and (missing or "ensurepip" in out):
            package = missing.group(1) if missing else "python3-venv"
            install_system_package(ui, package, "ALDET needs the system package '%s' to create its Python environment." % package)
            ui.status(None, "Creating ALDET's private Python environment" + ELLIPSIS)
            cmd = [sys.executable, "-m", "venv", "--clear", str(VENV_DIR)]
            continue
        break
    raise SetupError("ALDET could not create its Python environment (.venv).")


def pip_install(ui) -> None:
    progress = PipProgress(ui)
    run_logged([VENV_PY, "-m", "pip", "install", "--upgrade", "pip"], progress)  # best effort
    code, _ = run_logged([VENV_PY, "-m", "pip", "install", "-r", REQUIREMENTS], progress)
    if code != 0:
        detail = ("\n\n" + progress.last_error) if progress.last_error else ""
        raise SetupError("ALDET could not install its components.%s\n\n"
                         "Check your internet connection and try again." % detail)
    ui.status(None, "Checking the interface" + ELLIPSIS)
    if not gui_imports_ok():
        raise SetupError("The ALDET interface (PySide6) was installed but cannot be loaded.")


def run_setup(ui, kind: str) -> None:
    Log.open()
    ui.setup_mode(kind == "fresh")
    if kind == "fresh":
        ui.status("Setting up ALDET · step 1 of 3", "Checking Python" + ELLIPSIS)
        if sys.version_info[:2] < MIN_PYTHON:
            raise SetupError("ALDET needs Python %d.%d or newer, but this computer has Python %d.%d.\n\n"
                             "Install a newer Python (e.g. sudo apt install python3) and open ALDET again."
                             % (MIN_PYTHON + sys.version_info[:2]))
        ui.status("Setting up ALDET · step 2 of 3", "Creating ALDET's private Python environment" + ELLIPSIS)
        create_venv(ui, clear=False)
        ui.status("Setting up ALDET · step 3 of 3", "Downloading components" + ELLIPSIS)
        pip_install(ui)
    else:
        if kind == "repair":
            ui.status("Repairing ALDET", "Reinstalling components" + ELLIPSIS)
        else:
            ui.status("Updating ALDET components", "This may take a few minutes" + ELLIPSIS)
        try:
            pip_install(ui)
        except SetupError:
            if kind != "repair":
                raise
            Log.write("Repair: rebuilding the environment from scratch.")
            ui.status("Repairing ALDET", "Rebuilding ALDET's Python environment" + ELLIPSIS)
            create_venv(ui, clear=True)
            pip_install(ui)
    write_marker(requirements_hash())
    Log.write("Setup finished.")


def install_desktop_icons() -> None:
    """Registers the ALDET icon in the user's hicolor theme (taskbars & ALDET.desktop)."""
    home = os.environ.get("HOME")
    if not home:
        return
    base = Path(os.environ.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share")) / "icons" / "hicolor"
    for src, size in (("aldet_icon.png", "256x256"), ("aldet_icon_64.png", "64x64"), ("aldet_icon_32.png", "32x32")):
        try:
            source = ASSETS_DIR / src
            target = base / size / "apps" / "aldet.png"
            if source.exists() and (not target.exists() or target.stat().st_size != source.stat().st_size):
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(str(source), str(target))
        except OSError:
            pass


# ------------------------------------------------------------------ launching

def launch_gui(qt_splash: bool):
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    read_fd, write_fd = os.pipe()
    env = os.environ.copy()
    env["ALDET_READY_FD"] = str(write_fd)
    if qt_splash:
        env["ALDET_SHOW_SPLASH"] = "1"
    with open(str(GUI_LOG), "wb") as log:
        proc = subprocess.Popen([str(VENV_PY), str(GUI_SCRIPT)], cwd=str(ROOT_DIR), env=env,
                                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                pass_fds=(write_fd,), start_new_session=True)
    os.close(write_fd)
    return proc, read_fd


def wait_ready(proc, read_fd: int) -> str:
    """ready | exited | failed | timeout"""
    deadline = time.time() + READY_TIMEOUT
    try:
        while time.time() < deadline:
            readable, _, _ = select.select([read_fd], [], [], 0.1)
            if readable:
                if os.read(read_fd, 64):
                    return "ready"
                # Pipe closed without a word: the app exited (or closed it early).
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    return "ready"
                return "exited" if proc.returncode == 0 else "failed"
            if proc.poll() is not None:
                return "exited" if proc.returncode == 0 else "failed"
        return "timeout"
    finally:
        os.close(read_fd)


def gui_log_last_line() -> str:
    try:
        lines = [ln.strip() for ln in GUI_LOG.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
    except OSError:
        return ""
    return lines[-1] if lines else ""


# ------------------------------------------------------------------------- UIs

def _mix(a: str, b: str, t: float) -> str:
    ca = [int(a[i:i + 2], 16) for i in (1, 3, 5)]
    cb = [int(b[i:i + 2], 16) for i in (1, 3, 5)]
    return "#%02x%02x%02x" % tuple(int(x + (y - x) * t) for x, y in zip(ca, cb))


class TkUi:
    """Branded splash/progress window, styled like ALDET.exe's on Windows."""

    BG = "#0B1120"
    LINE = "#1E293B"

    def __init__(self, require_smooth_fonts: bool = True) -> None:
        import tkinter as tk
        import tkinter.font as tkfont

        self.tk = tk
        self.q = queue.Queue()
        self.root = tk.Tk(className="aldet")
        self.root.withdraw()
        self.root.title("ALDET")
        self.root.configure(bg=self.BG)
        self.root.protocol("WM_DELETE_WINDOW", lambda: None)

        scale = self.root.winfo_fpixels("1i") / 96.0
        self.scale = min(max(scale, 1.0), 3.0)
        try:
            self.root.attributes("-type", "splash")
        except tk.TclError:
            self.root.overrideredirect(True)

        families = set(tkfont.families(self.root))
        family = next((f for f in ("Inter", "Cantarell", "Noto Sans", "Ubuntu", "DejaVu Sans", "Liberation Sans")
                       if f in families), None)
        if family is None:
            # Tk built without Xft (e.g. some conda builds) only has jagged X11 bitmap fonts.
            if require_smooth_fonts:
                self.root.destroy()
                raise RuntimeError("Tk has no anti-aliased fonts")
            family = "helvetica"
        self.f_title = tkfont.Font(self.root, family=family, size=-self.s(36), weight="bold")
        self.f_sub = tkfont.Font(self.root, family=family, size=-self.s(15))
        self.f_ver = tkfont.Font(self.root, family=family, size=-self.s(13), weight="bold")
        self.f_status = tkfont.Font(self.root, family=family, size=-self.s(15), weight="bold")
        self.f_detail = tkfont.Font(self.root, family=family, size=-self.s(13))
        self.f_button = tkfont.Font(self.root, family=family, size=-self.s(13), weight="bold")

        self._images = []
        for name in ("aldet_icon.png", "aldet_icon_64.png"):
            try:
                self._images.append(tk.PhotoImage(master=self.root, file=str(ASSETS_DIR / name)))
            except tk.TclError:
                pass
        if self._images:
            try:
                self.root.iconphoto(True, *self._images)
            except tk.TclError:
                pass
        self.logo = self._pick_logo(self.s(72))

        self.W, self.H = self.s(520), self.s(300)
        self.c = tk.Canvas(self.root, width=self.W, height=self.H, bg=self.BG, highlightthickness=0, bd=0)
        self.c.pack(fill="both", expand=True)
        self._draw_frame(self.H)
        if self.logo is not None:
            self.c.create_image(self.s(36), self.s(44), anchor="nw", image=self.logo)
        x = self.s(128)
        self.c.create_text(x, self.s(40), anchor="nw", text="ALDET", fill="#F8FAFC", font=self.f_title)
        self.c.create_text(x, self.s(92), anchor="nw", text=APP_SUBTITLE, fill="#94A3B8", font=self.f_sub)
        self.c.create_text(x, self.s(116), anchor="nw", text=version_label(), fill="#38BDF8", font=self.f_ver)

        self.t_status = self.c.create_text(self.s(36), self.s(186), anchor="nw", text="Starting ALDET" + ELLIPSIS,
                                           fill="#E2E8F0", font=self.f_status)
        self.t_detail = self.c.create_text(self.s(36), self.s(212), anchor="nw", text="", fill="#64748B",
                                           font=self.f_detail)
        self.t_note = self.c.create_text(self.s(36), self.H - self.s(36), anchor="nw", text="", fill="#475569",
                                         font=self.f_detail)
        px, py, pw = self.s(36), self.s(246), self.W - self.s(72)
        self.bar = (px, py, pw)
        self.c.create_rectangle(px, py, px + pw, py + self.s(4), fill=self.LINE, width=0, tags="progress")
        self.c.create_rectangle(0, 0, 0, 0, fill="#0891B2", width=0, tags=("progress", "seg"))
        self.t0 = time.time()

        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        self.root.geometry("%dx%d+%d+%d" % (self.W, self.H, (sw - self.W) // 2, (sh - self.H) // 2))
        self.root.deiconify()
        self.root.lift()
        self._tick()

    def s(self, v: float) -> int:
        return int(round(v * self.scale))

    def _pick_logo(self, target: int):
        best = None
        for img in self._images:
            for factor in (1, 2, 3, 4):
                size = img.width() // factor
                if best is None or abs(size - target) < abs(best[0] - target):
                    best = (size, img, factor)
        if best is None:
            return None
        return best[1] if best[2] == 1 else best[1].subsample(best[2])

    def _draw_frame(self, height: int) -> None:
        self.c.delete("frame")
        step = max(1, self.s(2))
        for x in range(0, self.W, step):
            self.c.create_rectangle(x, 0, x + step, self.s(3), width=0, tags="frame",
                                    fill=_mix("#0891B2", "#10B981", x / float(self.W)))
        self.c.create_rectangle(0, self.s(3), self.W - 1, height - 1, outline=self.LINE, width=1, tags="frame")
        self.c.tag_lower("frame")

    def _fit(self, text: str, font, width: int) -> str:
        if font.measure(text) <= width:
            return text
        while text and font.measure(text + ELLIPSIS) > width:
            text = text[:-1]
        return text + ELLIPSIS

    def _tick(self) -> None:
        px, py, pw = self.bar
        seg = pw * 0.3
        u = ((time.time() - self.t0) % 1.7) / 1.7
        u = u * u * (3 - 2 * u)
        pos = px - seg + (pw + seg) * u
        a, b = max(px, pos), min(px + pw, pos + seg)
        if b > a:
            self.c.coords("seg", a, py, b, py + self.s(4))
            self.c.itemconfigure("seg", fill=_mix("#0891B2", "#10B981", (a + b) / 2.0 / (px + pw)))
        else:
            self.c.coords("seg", 0, 0, 0, 0)

    def _pump(self) -> None:
        while True:
            try:
                item = self.q.get_nowait()
            except queue.Empty:
                break
            kind = item[0]
            if kind == "status":
                _, title, detail = item
                if title is not None:
                    self.c.itemconfigure(self.t_status, text=self._fit(title, self.f_status, self.W - self.s(72)))
                if detail is not None:
                    self.c.itemconfigure(self.t_detail, text=self._fit(detail, self.f_detail, self.W - self.s(72)))
            elif kind == "note":
                self.c.itemconfigure(self.t_note, text=item[1])
            elif kind == "ask":
                _, text, yes, no, event, holder = item
                holder["v"] = self._prompt(text, yes, no)
                event.set()
        self._tick()
        self.root.update()

    # -- API used by the worker thread -------------------------------------
    def status(self, title, detail) -> None:
        self.q.put(("status", title, detail))

    def setup_mode(self, on: bool) -> None:
        self.q.put(("note", SETUP_NOTE if on else ""))

    def ask(self, text: str, yes: str, no: str) -> bool:
        if threading.current_thread() is threading.main_thread():
            return self._prompt(text, yes, no)
        event, holder = threading.Event(), {}
        self.q.put(("ask", text, yes, no, event, holder))
        event.wait()
        return holder["v"]

    def error(self, text: str, log_path=None) -> None:
        if log_path and Path(log_path).exists():
            if self.ask(text, "Open log", "Close"):
                open_path(Path(log_path))
        else:
            self.ask(text, "Close", None)

    def run(self, fn):
        result = {}

        def target():
            try:
                result["v"] = fn()
            except BaseException as exc:  # handed back to the main thread
                result["e"] = exc

        worker = threading.Thread(target=target, daemon=True)
        worker.start()
        while worker.is_alive():
            self._pump()
            time.sleep(0.016)
        self._pump()
        if "e" in result:
            raise result["e"]
        return result.get("v")

    def close(self) -> None:
        try:
            self.root.destroy()
        except self.tk.TclError:
            pass

    # -- in-window question ---------------------------------------------------
    def _prompt(self, text: str, yes: str, no) -> bool:
        tk = self.tk
        c = self.c
        hidden = (self.t_status, self.t_detail, self.t_note)
        for item in hidden:
            c.itemconfigure(item, state="hidden")
        c.itemconfigure("progress", state="hidden")

        msg = c.create_text(self.s(36), self.s(168), anchor="nw", text=text, fill="#E2E8F0", font=self.f_detail,
                            width=self.W - self.s(72), tags="prompt")
        bottom = c.bbox(msg)[3]
        height = max(self.H, bottom + self.s(84))
        choice = {}

        def button(label, primary, cmd):
            return tk.Button(c, text=label, command=cmd, font=self.f_button, relief="flat", bd=0,
                             highlightthickness=0, cursor="hand2", padx=self.s(18), pady=self.s(7),
                             fg="#FFFFFF" if primary else "#E2E8F0",
                             bg="#0891B2" if primary else self.LINE,
                             activebackground="#0E7490" if primary else "#334155",
                             activeforeground="#FFFFFF")

        x = self.W - self.s(36)
        y = height - self.s(30)
        widgets = []
        b_yes = button(yes, True, lambda: choice.setdefault("v", True))
        widgets.append(b_yes)
        win_yes = c.create_window(x, y, anchor="se", window=b_yes, tags="prompt")
        if no:
            b_no = button(no, False, lambda: choice.setdefault("v", False))
            widgets.append(b_no)
            self.root.update_idletasks()
            c.create_window(x - b_yes.winfo_reqwidth() - self.s(10), y, anchor="se", window=b_no, tags="prompt")
        del win_yes

        self._resize(height)
        self.root.bind("<Return>", lambda e: choice.setdefault("v", True))
        self.root.bind("<Escape>", lambda e: choice.setdefault("v", False))
        b_yes.focus_set()
        try:
            self.root.focus_force()
        except tk.TclError:
            pass
        while "v" not in choice:
            self.root.update()
            time.sleep(0.016)

        self.root.unbind("<Return>")
        self.root.unbind("<Escape>")
        c.delete("prompt")
        for w in widgets:
            w.destroy()
        for item in hidden:
            c.itemconfigure(item, state="normal")
        c.itemconfigure("progress", state="normal")
        self._resize(self.H)
        return choice["v"]

    def _resize(self, height: int) -> None:
        self.c.configure(height=height)
        self._draw_frame(height)
        x, y = self.root.winfo_x(), self.root.winfo_y()
        sh = self.root.winfo_screenheight()
        if y + height > sh:
            y = max(0, sh - height)
        self.root.geometry("%dx%d+%d+%d" % (self.W, height, x, y))
        self.root.update_idletasks()


class ZenityUi:
    """Fallback when Tk is missing: zenity progress window and dialogs."""

    def __init__(self) -> None:
        self.zenity = shutil.which("zenity")
        self.proc = None
        self.title = "Starting ALDET" + ELLIPSIS
        self.detail = ""
        icon = ASSETS_DIR / "aldet_icon.png"
        self.icon = ["--window-icon=%s" % icon] if icon.exists() else []

    def _progress(self):
        if self.proc is None or self.proc.poll() is not None:
            try:
                self.proc = subprocess.Popen(
                    [self.zenity, "--progress", "--pulsate", "--no-cancel", "--auto-close", "--title=ALDET",
                     "--width=460", "--text=" + html.escape(self.title)] + self.icon,
                    stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    universal_newlines=True)
            except OSError:
                self.proc = None
        return self.proc

    def status(self, title, detail) -> None:
        if title is not None:
            self.title = title
        if detail is not None:
            self.detail = detail
        proc = self._progress()
        if proc:
            text = self.title + ("  —  " + self.detail if self.detail else "")
            try:
                proc.stdin.write("# %s\n" % html.escape(text).replace("\n", " "))
                proc.stdin.flush()
            except (OSError, ValueError):
                pass

    def setup_mode(self, on: bool) -> None:
        pass

    def ask(self, text: str, yes: str, no: str) -> bool:
        cmd = [self.zenity, "--question", "--title=ALDET", "--width=440", "--text=" + html.escape(text),
               "--ok-label=" + yes] + self.icon
        if no:
            cmd.append("--cancel-label=" + no)
        else:
            cmd = [self.zenity, "--info", "--title=ALDET", "--width=440", "--text=" + html.escape(text),
                   "--ok-label=" + yes] + self.icon
        return subprocess.call(cmd, stderr=subprocess.DEVNULL) == 0

    def error(self, text: str, log_path=None) -> None:
        if log_path and Path(log_path).exists():
            if self.ask(text, "Open log", "Close"):
                open_path(Path(log_path))
        else:
            subprocess.call([self.zenity, "--error", "--title=ALDET", "--width=440", "--text=" + html.escape(text)]
                            + self.icon, stderr=subprocess.DEVNULL)

    def run(self, fn):
        self._progress()
        return fn()

    def close(self) -> None:
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.stdin.close()
            except OSError:
                pass
            self.proc.terminate()


class TerminalUi:
    """Plain-text fallback for terminals (and for systems without Tk or zenity)."""

    def __init__(self) -> None:
        self.title = None

    def status(self, title, detail) -> None:
        if title is not None and title != self.title:
            self.title = title
            print("\n  " + title)
        if detail:
            print("    " + detail)

    def setup_mode(self, on: bool) -> None:
        if on:
            print("  ALDET — " + SETUP_NOTE)

    def ask(self, text: str, yes: str, no: str) -> bool:
        print("\n" + text + "\n")
        if not no:
            input("  Press Enter to close" + ELLIPSIS)
            return True
        try:
            answer = input("  %s? [Y/n] " % yes).strip().lower()
        except EOFError:
            return False
        return answer in ("", "y", "yes", "s", "sim")

    def error(self, text: str, log_path=None) -> None:
        print("\n  [Error] " + text.replace("\n", "\n  "))
        if log_path:
            print("  Details: %s" % log_path)
        try:
            input("\n  Press Enter to close" + ELLIPSIS)
        except EOFError:
            pass

    def run(self, fn):
        return fn()

    def close(self) -> None:
        pass


class NotifyUi(TerminalUi):
    """Last resort without any window toolkit or terminal: desktop notifications."""

    def ask(self, text: str, yes: str, no: str) -> bool:
        return False

    def error(self, text: str, log_path=None) -> None:
        sys.stderr.write("[ALDET] %s\n" % text)
        if shutil.which("notify-send"):
            subprocess.call(["notify-send", "-i", str(ASSETS_DIR / "aldet_icon.png"), "ALDET", text],
                            stderr=subprocess.DEVNULL)


def has_display() -> bool:
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def make_tk_ui(require_smooth_fonts: bool = True):
    if not has_display():
        return None
    try:
        return TkUi(require_smooth_fonts)
    except Exception:
        return None


def relaunch_in_terminal() -> bool:
    me = [sys.executable, str(Path(__file__).resolve())]
    for term, flag in (("x-terminal-emulator", "-e"), ("gnome-terminal", "--"), ("konsole", "-e"),
                       ("xfce4-terminal", "-x"), ("mate-terminal", "-x"), ("xterm", "-e")):
        exe = shutil.which(term)
        if exe:
            try:
                subprocess.Popen([exe, flag] + me, start_new_session=True)
                return True
            except OSError:
                continue
    return False


def make_ui():
    """A window for setup, questions and errors. Returns None if ALDET reopened in a terminal."""
    forced = os.environ.get("ALDET_LAUNCHER_UI", "").strip().lower()
    if forced in ("", "tk"):
        ui = make_tk_ui()
        if ui:
            return ui
    if forced in ("", "tk", "zenity") and has_display() and shutil.which("zenity"):
        return ZenityUi()
    if forced in ("", "tk"):
        ui = make_tk_ui(require_smooth_fonts=False)  # jagged fonts beat no window at all
        if ui:
            return ui
    if sys.stdin and sys.stdin.isatty():
        return TerminalUi()
    if forced != "terminal" and has_display() and relaunch_in_terminal():
        return None
    return NotifyUi()


# ------------------------------------------------------------------------ main

def main() -> int:
    os.chdir(str(ROOT_DIR))
    if single_instance.notify_running_instance():
        return 0
    install_desktop_icons()

    force_repair = False
    repaired = False
    ui = None
    try:
        while True:
            state = environment_state(force_repair)
            if state != "ready":
                if ui is None:
                    ui = make_ui()
                    if ui is None:
                        return 0  # continues in a terminal window
                try:
                    ui.run(lambda: run_setup(ui, state))
                except Cancelled:
                    return 1
                except SetupError as exc:
                    ui.error(str(exc), SETUP_LOG)
                    return 1
                ui.setup_mode(False)
                force_repair = False
            elif ui is None and os.environ.get("ALDET_LAUNCHER_UI", "").lower() in ("", "tk"):
                ui = make_tk_ui()  # instant splash; without Tk, the app shows its own

            if ui is not None:
                ui.status("Starting ALDET" + ELLIPSIS, "")
            proc, read_fd = launch_gui(qt_splash=ui is None)
            result = ui.run(lambda: wait_ready(proc, read_fd)) if ui else wait_ready(proc, read_fd)
            if result in ("ready", "exited", "timeout"):
                return 0

            # The app failed before its window appeared.
            last = gui_log_last_line()
            if ui is None:
                ui = make_ui()
                if ui is None:
                    return 1
            if "xcb-cursor" in last or "xcb-cursor" in _read_text(GUI_LOG):
                try:
                    ui.run(lambda: install_system_package(
                        ui, "libxcb-cursor0", "ALDET needs the system library 'libxcb-cursor0' to show its window."))
                except Cancelled:
                    return 1
                except SetupError as exc:
                    ui.error(str(exc))
                    return 1
                continue
            if not repaired:
                question = "ALDET could not start.%s\n\nRepair ALDET now? Its components will be downloaded and " \
                           "reinstalled (internet connection required)." % ("\n\n" + last if last else "")
                if not ui.ask(question, "Repair", "Close"):
                    return 1
                repaired = True
                force_repair = True
                continue
            ui.error("ALDET could not start, even after a repair.%s" % ("\n\n" + last if last else ""), GUI_LOG)
            return 1
    finally:
        if ui is not None:
            ui.close()


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


if __name__ == "__main__":
    sys.exit(main())
