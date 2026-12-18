"""Shared building blocks of the interface: page numbers and step names, cards, dialogs,
small custom widgets and the API ping thread."""

import io
import re
import time
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any, Dict, Optional

from PySide6.QtCore import QEvent, QObject, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QFont, QGuiApplication, QIcon
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QCompleter, QDialog, QFrame, QHBoxLayout, QLabel,
    QLineEdit, QMainWindow, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea,
    QStyledItemDelegate, QSystemTrayIcon, QTableWidget, QVBoxLayout, QWidget,
)

import diagnostics
import launcher
import prompt_builder
from gui.theme import COLORS


def polish_interaction(root: QWidget) -> None:
    """Hand cursor on everything clickable. Buttons take focus from the keyboard (Tab) only, so the
    focus ring appears for keyboard users and a mouse click does not leave a ring behind."""
    for btn in root.findChildren(QPushButton):
        btn.setCursor(Qt.PointingHandCursor)
        btn.setFocusPolicy(Qt.TabFocus)
    for w in root.findChildren(QComboBox) + root.findChildren(QCheckBox):
        w.setCursor(Qt.PointingHandCursor)
    for tbl in root.findChildren(QTableWidget):
        # Column titles line up with the text below them.
        tbl.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)



MAX_PROMPT_EDIT_BYTES = 5 * 1024 * 1024

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

_LINE_BREAK_RE = re.compile(r"\r\n|\r|\n")

_PROG_RE = re.compile(r"(\d+(?:\.\d+)?)%\s*\((\d+)/(\d+)\)")

_ETA_RE = re.compile(r"ETA:\s*(.+?)\s*$")

_SAVED_RE = re.compile(r"(?:Saved|Recovered) '(.+?)' — (\d+) record\(s\).*?· (\d+)/(\d+) articles saved")

_PAUSING_RE = re.compile(r"PAUSING — finishing (\d+) article")



def _make_card(style_name: str = "Card") -> QFrame:
    frame = QFrame()
    frame.setObjectName(style_name)
    return frame



# Readable line length: on a wide window the page content stays this wide, centered.
CONTENT_MAX_WIDTH = 1080


def _wrap_vertical_scroll(inner: QWidget) -> QScrollArea:
    """Wraps any page in a vertical-only scroll area so horizontal scrolling never occurs at any
    resolution, with the content centered at a readable width."""
    holder = QWidget()
    h = QHBoxLayout(holder)
    h.setContentsMargins(0, 0, 0, 0)
    h.setSpacing(0)
    inner.setMaximumWidth(CONTENT_MAX_WIDTH)
    h.addStretch(1)
    h.addWidget(inner, 1000)  # takes the width up to its maximum; the margins share the rest
    h.addStretch(1)
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    scroll.setWidget(holder)
    return scroll



def _open_local_path(path: Path) -> None:
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.resolve())))



def show_structured_error(
    parent: Optional[QWidget],
    context: str,
    error: Any,
    exc: Optional[BaseException] = None,
    open_logs_cb: Optional[Any] = None,
) -> None:
    log_path = diagnostics.log_developer_event("ERROR", context, str(error), exc=exc)
    title, explanation, fix = diagnostics.explain_error_for_user(error, context=context)
    safe_raw = launcher.redact_secrets(str(error)).strip()

    dlg = QDialog(parent)
    dlg.setWindowTitle(f"ALDET — {title}")
    dlg.resize(620, 380)
    lay = QVBoxLayout(dlg)
    lay.setContentsMargins(22, 20, 22, 18)
    lay.setSpacing(12)

    hdr = QLabel(title)
    hdr.setObjectName("ErrorTitle")
    lay.addWidget(hdr)

    what_lbl = QLabel(f"<b>What happened:</b><br>{explanation}")
    what_lbl.setWordWrap(True)
    lay.addWidget(what_lbl)

    fix_lbl = QLabel(f"<b>How to resolve it:</b><br><span style='color:{COLORS['link']};'>{fix}</span>")
    fix_lbl.setWordWrap(True)
    lay.addWidget(fix_lbl)

    tech_lbl = QLabel("Technical detail (saved to _internal/logs/aldet_error.log):")
    tech_lbl.setObjectName("Muted")
    lay.addWidget(tech_lbl)

    box = QPlainTextEdit(f"[{context}] {safe_raw}")
    box.setReadOnly(True)
    box.setMaximumHeight(100)
    box.setFont(QFont("Monospace", 9))
    lay.addWidget(box)

    btns = QHBoxLayout()
    btn_copy = QPushButton("Copy Developer Diagnostic Report")
    btn_copy.clicked.connect(lambda: QApplication.clipboard().setText(diagnostics.build_diagnostic_report()))
    btns.addWidget(btn_copy)

    if open_logs_cb:
        btn_logs = QPushButton("View Developer Logs")
        btn_logs.clicked.connect(lambda: (dlg.accept(), open_logs_cb()))
        btns.addWidget(btn_logs)
    else:
        btn_open_f = QPushButton("Open Log File")
        btn_open_f.clicked.connect(lambda: _open_local_path(log_path))
        btns.addWidget(btn_open_f)

    btns.addStretch(1)
    btn_ok = QPushButton("Close")
    btn_ok.setObjectName("PrimaryBtn")
    btn_ok.clicked.connect(dlg.accept)
    btns.addWidget(btn_ok)
    lay.addLayout(btns)
    polish_interaction(dlg)
    dlg.exec()



class ApiPingThread(QThread):
    finished_ping = Signal(bool, str, float)

    def __init__(self, settings: Dict[str, Any]):
        super().__init__()
        self.settings = dict(settings)

    def run(self) -> None:
        buf = io.StringIO()
        t0 = time.time()
        try:
            with redirect_stdout(buf):
                ok = launcher.test_api_connection(self.settings)
        except Exception as e:
            ok = False
            buf.write(str(e))
        dt = time.time() - t0
        msg = " ".join(line.strip() for line in buf.getvalue().splitlines() if line.strip())
        if not ok:
            diagnostics.log_developer_event(
                "API_PING_ERROR",
                "Connection Test",
                msg,
                extra={"provider": self.settings.get("provider"), "model": self.settings.get("model")},
            )
        self.finished_ping.emit(ok, msg, dt)



PAGE_OVERVIEW = 0

PAGE_REQUIREMENTS = 1

PAGE_SETTINGS = 2

PAGE_DESIGNER = 3

PAGE_EDITOR = 4

PAGE_EXTRACTION = 5

PAGE_AUDIT = 6

PAGE_HOURS = 7

PAGE_MANAGE = 8

PAGE_PROJECTS = 9

PAGE_ARTICLES = 10


# The guided workflow, in order. Step numbers shown in the app come from this list.
WORKFLOW_ORDER = [
    (PAGE_OVERVIEW, "Home"),
    (PAGE_PROJECTS, "Project"),
    (PAGE_REQUIREMENTS, "System Check"),
    (PAGE_SETTINGS, "AI & API Key"),
    (PAGE_ARTICLES, "Articles"),
    (PAGE_DESIGNER, "Prompt Designer"),
    (PAGE_EDITOR, "Prompt Editor"),
    (PAGE_EXTRACTION, "Run Extraction"),
    (PAGE_AUDIT, "Audit & Results"),
]

TOOL_PAGES = [(PAGE_HOURS, "Free API Schedule"), (PAGE_MANAGE, "Files & Error Logs")]

WORKFLOW_STEPS = [p for p, _ in WORKFLOW_ORDER if p != PAGE_OVERVIEW]

SIDEBAR_AUTO_HIDE_WIDTH = 1100

SIDEBAR_WIDTH = 228

# Line icon of each page (gui/icons.py), in the step list and on the Home rows.
PAGE_ICONS = {
    PAGE_OVERVIEW: "home", PAGE_PROJECTS: "folder", PAGE_REQUIREMENTS: "system", PAGE_SETTINGS: "key",
    PAGE_ARTICLES: "files", PAGE_DESIGNER: "wand", PAGE_EDITOR: "pen", PAGE_EXTRACTION: "play",
    PAGE_AUDIT: "audit", PAGE_HOURS: "clock", PAGE_MANAGE: "logs",
}



def step_no(page: int) -> int:
    return WORKFLOW_STEPS.index(page) + 1



def step_name(page: int) -> str:
    return dict(WORKFLOW_ORDER + TOOL_PAGES).get(page, "")



def step_label(page: int) -> str:
    """'Step 04 · Articles' for workflow pages, the plain name for the tools."""
    if page in WORKFLOW_STEPS:
        return f"Step {step_no(page):02d} · {step_name(page)}"
    return step_name(page)



def btn_text(text: str) -> str:
    """Button labels treat '&' as a keyboard-shortcut marker; show it literally."""
    return text.replace("&", "&&")



def _page_header(lay: QVBoxLayout, page: int, subtitle: str) -> QLabel:
    """Small "Step 4 of 8" line, the page name as title, then the subtitle."""
    if page in WORKFLOW_STEPS:
        eyebrow = QLabel(f"Step {step_no(page)} of {len(WORKFLOW_STEPS)}")
        eyebrow.setObjectName("Eyebrow")
        lay.addWidget(eyebrow)
    t = QLabel(step_name(page))
    t.setObjectName("PageTitle")
    s = QLabel(subtitle)
    s.setObjectName("PageSubtitle")
    s.setWordWrap(True)
    s.setTextFormat(Qt.RichText)
    lay.addWidget(t)
    lay.addWidget(s)
    lay.addSpacing(6)
    return s



class ColumnTableDelegate(QStyledItemDelegate):
    """Cell editor of the Prompt Designer's column table: a hint in every empty cell and,
    in the Group cell, suggestions taken from the groups already in the table."""

    PLACEHOLDERS = {
        1: "Group, e.g. Outcomes",
        2: "Column name, e.g. Temperature (°C)",
        3: "Empty = automatic from the column name",
        5: "e.g. Yes; No; Not_reported",
        6: "What goes in and what does NOT",
        7: "e.g. Design = RCT",
    }
    TYPE_COLUMN = 4

    def createEditor(self, parent, option, index):  # noqa: N802 - Qt override
        if index.column() == self.TYPE_COLUMN:
            combo = QComboBox(parent)
            combo.addItems(list(prompt_builder.SCHEMA_TYPES))
            return combo
        editor = super().createEditor(parent, option, index)
        if isinstance(editor, QLineEdit):
            editor.setPlaceholderText(self.PLACEHOLDERS.get(index.column(), ""))
            if index.column() == 1:
                model = index.model()
                groups = sorted({
                    str(model.index(r, 1).data() or "").strip() for r in range(model.rowCount())
                } - {""}, key=str.lower)
                completer = QCompleter(groups, editor)
                completer.setCaseSensitivity(Qt.CaseInsensitive)
                completer.setFilterMode(Qt.MatchContains)
                editor.setCompleter(completer)
        return editor

    def setEditorData(self, editor, index):  # noqa: N802 - Qt override
        if isinstance(editor, QComboBox) and index.column() == self.TYPE_COLUMN:
            i = editor.findText(str(index.data() or "text"))
            editor.setCurrentIndex(max(0, i))
            return
        super().setEditorData(editor, index)
        if isinstance(editor, QLineEdit) and index.column() == 3 and str(index.data(Qt.UserRole) or "") == "auto":
            editor.setText("")  # an automatic key is shown grey; typing replaces it, leaving it empty keeps it automatic

    def setModelData(self, editor, model, index):  # noqa: N802 - Qt override
        if isinstance(editor, QComboBox) and index.column() == self.TYPE_COLUMN:
            model.setData(index, editor.currentText())
            return
        super().setModelData(editor, model, index)



class FitComboBox(QComboBox):
    """Drop-down whose width does not grow with its longest entry (long entries are elided),
    so long model or file names never force the window wider than the screen."""

    def __init__(self) -> None:
        super().__init__()
        self.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.setMinimumContentsLength(10)

    def showPopup(self) -> None:  # noqa: N802 - Qt override
        super().showPopup()
        # Guard against a popup that comes out shorter than its rows (seen on Windows with display
        # scaling): grow it to show every entry, up to maxVisibleItems, without a scroll arrow.
        view = self.view()
        container = view.parentWidget()
        rows = min(self.count(), self.maxVisibleItems())
        if container is None or rows <= 0:
            return
        needed = sum(view.sizeHintForRow(i) for i in range(rows)) + 2 * view.frameWidth()
        missing = needed - view.height()
        if missing > 0:
            container.resize(container.width(), container.height() + missing)



def clock_12h(dt: Any) -> str:
    """A time with AM/PM, e.g. "5:00 AM" (the same in every locale)."""
    return f"{dt.hour % 12 or 12}:{dt.minute:02d} {'AM' if dt.hour < 12 else 'PM'}"


class ClickableLabel(QLabel):
    """A label that can be clicked (the top-bar quota badge)."""

    clicked = Signal()

    def __init__(self, text: str = "") -> None:
        super().__init__(text)
        self.setCursor(Qt.PointingHandCursor)

    def mouseReleaseEvent(self, event: Any) -> None:
        if event.button() == Qt.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()
        super().mouseReleaseEvent(event)


class ClickableFrame(QFrame):
    """A card that behaves like a button (used for the Home checklist rows)."""

    clicked = Signal()

    def __init__(self, object_name: str = "StepRow") -> None:
        super().__init__()
        self.setObjectName(object_name)
        self.setCursor(Qt.PointingHandCursor)

    def mouseReleaseEvent(self, event: Any) -> None:
        if event.button() == Qt.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()
        super().mouseReleaseEvent(event)



class FileDropFrame(QFrame):
    """Dashed area that accepts files dragged from the file manager."""

    files_dropped = Signal(list)

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("DropZone")
        self.setAcceptDrops(True)

    def _set_hover(self, on: bool) -> None:
        self.setProperty("hover", "true" if on else "false")
        self.style().unpolish(self)
        self.style().polish(self)

    def dragEnterEvent(self, event: Any) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            self._set_hover(True)

    def dragLeaveEvent(self, event: Any) -> None:
        self._set_hover(False)

    def dropEvent(self, event: Any) -> None:
        self._set_hover(False)
        paths = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
        if paths:
            event.acceptProposedAction()
            self.files_dropped.emit(paths)



class AttentionNotifier(QObject):
    """Makes ALDET ask for attention while it is minimized or behind other windows.

    Whenever a dialog or message box appears and the user is not looking at ALDET, the taskbar
    entry flashes (Windows) / gets the "urgent" mark (Linux) until ALDET is brought back, and a
    desktop notification is shown. Clicking the notification brings ALDET to the front.
    """

    def __init__(self, win: QMainWindow, icon: Optional[QIcon] = None) -> None:
        super().__init__(win)
        self._win = win
        self._icon = icon if icon and not icon.isNull() else QIcon()
        self._tray: Optional[QSystemTrayIcon] = None
        self._last_msg_at = 0.0
        QApplication.instance().installEventFilter(self)

    def user_is_away(self) -> bool:
        return (
            self._win.isMinimized()
            or not self._win.isVisible()
            or QGuiApplication.applicationState() != Qt.ApplicationState.ApplicationActive
        )

    def request(self, title: str, message: str = "") -> None:
        if not self.user_is_away():
            return
        QApplication.alert(self._win, 0)  # keeps flashing until ALDET is activated
        if not QSystemTrayIcon.isSystemTrayAvailable() or self._icon.isNull():
            return
        if time.monotonic() - self._last_msg_at < 3:
            return  # one event often opens a dialog right after its status update: one notification is enough
        self._last_msg_at = time.monotonic()
        if self._tray is None:
            self._tray = QSystemTrayIcon(self._icon, self)
            self._tray.setToolTip("ALDET")
            self._tray.activated.connect(lambda *_: self.bring_forward())
            self._tray.messageClicked.connect(self.bring_forward)
        self._tray.show()
        self._tray.showMessage(title or "ALDET", message or "ALDET needs your attention.", self._icon, 15000)

    def bring_forward(self) -> None:
        if self._win.isMinimized():
            self._win.showNormal()
        self._win.show()
        self._win.raise_()
        self._win.activateWindow()

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        et = event.type()
        if et == QEvent.Type.Show and isinstance(obj, QDialog) and obj.isWindow():
            if isinstance(obj, QMessageBox):
                text = re.sub(r"<[^>]+>", "", obj.text() or "").strip()
                QTimer.singleShot(0, lambda t=obj.windowTitle(), m=text: self.request(t, m))
            else:
                QTimer.singleShot(0, lambda t=obj.windowTitle(): self.request(t, "ALDET is waiting for you."))
        elif et == QEvent.Type.ApplicationActivate and self._tray is not None:
            self._tray.hide()  # the user is back: the tray icon was only there for the notification
        return False
