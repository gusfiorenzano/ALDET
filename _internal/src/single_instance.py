"""
ALDET single-instance channel (standard library only).

The running ALDET window listens on a local socket (QLocalServer in gui_app.py).
Opening ALDET again just asks that window to come forward instead of starting a
second copy. The Linux launcher uses notify_running_instance() before showing
anything; gui_app.py uses server_name() for both the server and the client.
"""

import getpass
import hashlib
import os
import re
import socket
import sys
import tempfile
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent.parent


def server_name() -> str:
    """Per-user, per-installation name (a socket path on Linux/macOS, a pipe name on Windows)."""
    try:
        user = getpass.getuser()
    except Exception:
        user = "user"
    user = re.sub(r"[^A-Za-z0-9_.-]", "_", user)[:32]
    digest = hashlib.sha1(str(ROOT_DIR).encode("utf-8")).hexdigest()[:10]
    name = "aldet-%s-%s" % (user, digest)
    if sys.platform == "win32":
        return name
    return os.path.join(tempfile.gettempdir(), name + ".sock")


def notify_running_instance(timeout: float = 0.5) -> bool:
    """Returns True if an ALDET window is already running (and was asked to come forward)."""
    if sys.platform == "win32" or not hasattr(socket, "AF_UNIX"):
        return False
    path = server_name()
    if not os.path.exists(path):
        return False
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect(path)
        sock.sendall(b"activate\n")
        return True
    except OSError:
        return False
    finally:
        sock.close()
