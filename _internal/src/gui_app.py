#!/usr/bin/env python3
"""
ALDET — Academic Literature Data Extractor (PySide6 / Qt)
=========================================================
Desktop app (Fusion style) organized as one guided workflow:
  Home -> 01 Project -> 02 System Check -> 03 AI & API Key -> 04 Articles ->
  05 Prompt Designer -> 06 Prompt Editor -> 07 Run Extraction -> 08 Audit & Results
plus two tools (Free API Schedule, Files & Logs). Layouts shrink to fit small screens:
the sidebar folds away automatically when the window is narrow.
"""

import datetime
import getpass
import hashlib
from html import escape as html_escape
import io
import json
import os
import re
import codecs
import shutil
import sys
import tempfile
import time
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SRC_DIR = Path(__file__).resolve().parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from PySide6.QtCore import (
    QDateTime, QEvent, QObject, QProcess, QProcessEnvironment, QRect, QSize, Qt, QThread, QTimer, QUrl, Signal,
)
from PySide6.QtGui import (
    QCloseEvent,
    QColor,
    QDesktopServices,
    QFont,
    QGuiApplication,
    QIcon,
    QKeySequence,
    QLinearGradient,
    QPainter,
    QPalette,
    QPen,
    QPixmap,
    QShortcut,
    QTextCursor,
)
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCompleter,
    QStyledItemDelegate,
    QApplication,
    QCheckBox,
    QComboBox,
    QDateTimeEdit,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QSystemTrayIcon,
    QSplashScreen,
    QSplitter,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

import aldet_shared
import app_paths
import audit_session
import diagnostics
import filenames
import launcher
import prompt_builder

ASSETS_DIR = app_paths.ASSETS_DIR
ICON_PNG_256 = ASSETS_DIR / "aldet_icon.png"
ICON_PNG_64 = ASSETS_DIR / "aldet_icon_64.png"
ICON_PNG_32 = ASSETS_DIR / "aldet_icon_32.png"
ICON_SVG = ASSETS_DIR / "aldet_icon.svg"

MAX_PROMPT_EDIT_BYTES = 5 * 1024 * 1024
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_LINE_BREAK_RE = re.compile(r"\r\n|\r|\n")
_PROG_RE = re.compile(r"(\d+(?:\.\d+)?)%\s*\((\d+)/(\d+)\)")
_ETA_RE = re.compile(r"ETA:\s*(.+?)\s*$")
_SAVED_RE = re.compile(r"(?:Saved|Recovered) '(.+?)' — (\d+) record\(s\).*?· (\d+)/(\d+) articles saved")
_PAUSING_RE = re.compile(r"PAUSING — finishing (\d+) article")

# --------------------------------------------------------------------------
# DESIGN TOKENS — every colour, size and radius used by the app comes from here.
# Colours meet WCAG AA on the dark surfaces: text >= 4.5:1, control borders >= 3:1.
# --------------------------------------------------------------------------
COLORS = {
    "bg": "#0B1120",            # window background
    "surface": "#111827",       # cards
    "surface_alt": "#0F172A",   # bars, sidebar, inputs
    "raised": "#1E293B",        # secondary buttons, table headers
    "raised_hover": "#273449",
    "border": "#1E293B",        # card / divider lines (decorative)
    "border_control": "#5B6B82",  # input & checkbox outlines (3.3:1)
    "text": "#F1F5F9",
    "text_strong": "#F8FAFC",
    "text_muted": "#94A3B8",    # secondary text (6.9:1)
    "text_subtle": "#8896AB",   # section labels (6.0:1)
    "text_disabled": "#64748B",
    "accent": "#22D3EE",        # highlights, focus ring, active step
    "accent_bg": "#164E63",     # selected rows / active nav
    "primary": "#0E7490",       # primary button (white text 5.4:1)
    "primary_hover": "#0B6A84",
    "link": "#38BDF8",
    "success": "#34D399",
    "success_bg": "#064E3B",
    "warning": "#FBBF24",
    "warning_bg": "#78350F",
    "danger": "#F87171",
    "danger_bg": "#7F1D1D",
}
FONT = {"caption": 12, "body": 13, "title": 15, "page": 20, "metric": 24}
RADIUS = {"control": 6, "card": 8}
SPACE = {"page_x": 24, "page_y": 20, "card": 16, "gap": 12}


def _asset_url(name: str) -> str:
    return (ASSETS_DIR / name).resolve().as_posix()


_STYLE_TEMPLATE = """
QMainWindow, QDialog {
    background-color: $bg;
    color: $text;
    font-family: 'Segoe UI', 'Ubuntu', 'Noto Sans', sans-serif;
    font-size: ${body}px;
}
QWidget { color: $text; font-size: ${body}px; }
QToolTip {
    background-color: $raised; color: $text_strong;
    border: 1px solid $border_control; padding: 5px 8px; border-radius: 4px;
}
QMessageBox { background-color: $surface; }
QMessageBox QLabel { color: $text; }

QFrame#TopBar { background-color: $surface_alt; border-bottom: 1px solid $border; }
QFrame#FooterBar { background-color: $surface_alt; border-top: 1px solid $border; }
QFrame#Sidebar { background-color: $surface_alt; border-right: 1px solid $border; }
QFrame#Card { background-color: $surface; border: 1px solid $border; border-radius: ${card_r}px; }
QFrame#AccentCard { background-color: $surface_alt; border: 1px solid $primary; border-radius: ${card_r}px; }
QFrame#StepRow { background-color: $surface; border: 1px solid $border; border-radius: ${card_r}px; }
QFrame#StepRow:hover { background-color: #162033; border-color: $primary; }
QFrame#DropZone { background-color: $surface_alt; border: 2px dashed $border_control; border-radius: ${card_r}px; }
QFrame#DropZone[hover="true"] { border-color: $accent; background-color: #0F2A35; }

QLabel#PageTitle { font-size: ${page}px; font-weight: 700; color: $text_strong; }
QLabel#PageSubtitle { font-size: ${body}px; color: $text_muted; }
QLabel#SectionLabel { font-size: ${caption}px; font-weight: 700; color: $text_subtle; letter-spacing: 1px; }
QLabel#CardTitle { font-size: ${title}px; font-weight: 700; color: $text; }
QLabel#BigMetric { font-size: ${metric}px; font-weight: 700; color: $accent; }
QLabel#Muted { color: $text_muted; font-size: ${caption}px; }

/* Buttons: three roles only. Secondary (default), Primary (one main action per area), Danger (deletes). */
QPushButton {
    background-color: $raised; color: $text;
    border: 1px solid $border_control; border-radius: ${control_r}px;
    padding: 7px 14px; font-weight: 600; min-height: 18px;
}
QPushButton:hover { background-color: $raised_hover; }
QPushButton:pressed { background-color: $surface_alt; }
QPushButton:focus { border: 2px solid $accent; padding: 6px 13px; }
QPushButton:disabled { background-color: $surface_alt; color: $text_disabled; border-color: $border; }
QPushButton#PrimaryBtn { background-color: $primary; color: #FFFFFF; border: 1px solid $primary; }
QPushButton#PrimaryBtn:hover { background-color: $primary_hover; }
QPushButton#PrimaryBtn:focus { border: 2px solid $accent; }
QPushButton#PrimaryBtn:disabled { background-color: $surface_alt; color: $text_disabled; border-color: $border; }
QPushButton#DangerBtn { background-color: transparent; color: $danger; border: 1px solid $danger; }
QPushButton#DangerBtn:hover { background-color: $danger_bg; color: #FFFFFF; }
QPushButton::menu-indicator { image: url("$chevron_down"); subcontrol-position: right center; right: 8px; width: 10px; }
QPushButton#NavBtn {
    text-align: left; padding: 8px 12px; border-radius: ${control_r}px; border: none;
    background-color: transparent; color: $text_muted; font-weight: 600;
}
QPushButton#NavBtn:hover { background-color: $raised; color: $text; }
QPushButton#NavBtn:focus { border: 2px solid $accent; padding: 6px 10px; }
QPushButton#NavBtn[active="true"] { background-color: $accent_bg; color: $accent; border-left: 3px solid $accent; }
QPushButton#StepPill { padding: 5px 6px; border-radius: ${control_r}px; font-size: ${caption}px; }
QPushButton#StepPill[active="true"] { background-color: $primary; color: #FFFFFF; border-color: $accent; }
QPushButton#IconBtn { padding: 4px; }
QPushButton#SidebarToggle {
    background-color: $accent_bg; color: $accent; border: 1px solid $accent;
    padding: 4px 12px 4px 8px; font-weight: 700;
}
QPushButton#SidebarToggle:hover { background-color: $primary; color: #FFFFFF; }
QPushButton#WizNavBtn { border: 2px solid $accent; color: $accent; }
QPushButton#PrimaryBtn[attention="true"] { border: 3px solid #FBBF24; }
QPushButton#WizNavBtn:hover { background-color: $accent_bg; }
QPushButton#WizNavBtn:disabled { border: 1px solid $border; color: $text_disabled; background-color: $surface_alt; }

QMenu { background-color: $surface; color: $text; border: 1px solid $border_control; padding: 4px; }
QMenu::item { padding: 6px 22px 6px 14px; border-radius: 4px; }
QMenu::item:selected { background-color: $accent_bg; }
QMenu::item:disabled { color: $text_disabled; }
QMenu::separator { height: 1px; background: $border; margin: 4px 6px; }

/* Inputs */
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QDateTimeEdit, QPlainTextEdit, QTextEdit {
    background-color: $surface_alt; color: $text_strong;
    border: 1px solid $border_control; border-radius: ${control_r}px; padding: 6px 10px;
    selection-background-color: $primary; selection-color: #FFFFFF;
}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus, QDateTimeEdit:focus,
QPlainTextEdit:focus, QTextEdit:focus { border: 1px solid $accent; }
QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled {
    color: $text_disabled; border-color: $border;
}
QComboBox { padding-right: 28px; }
QComboBox::drop-down { subcontrol-origin: padding; subcontrol-position: center right; width: 26px; border: none; }
QComboBox::down-arrow { image: url("$chevron_down"); width: 12px; height: 12px; }
QComboBox QAbstractItemView {
    background-color: $surface_alt; color: $text_strong; border: 1px solid $border_control;
    selection-background-color: $accent_bg; selection-color: #FFFFFF; outline: 0;
}
QSpinBox, QDoubleSpinBox, QDateTimeEdit { padding-right: 24px; }
QSpinBox::up-button, QDoubleSpinBox::up-button, QDateTimeEdit::up-button {
    subcontrol-origin: border; subcontrol-position: top right; width: 22px; border: none;
    border-left: 1px solid $border; border-top-right-radius: ${control_r}px;
}
QSpinBox::down-button, QDoubleSpinBox::down-button, QDateTimeEdit::down-button {
    subcontrol-origin: border; subcontrol-position: bottom right; width: 22px; border: none;
    border-left: 1px solid $border; border-bottom-right-radius: ${control_r}px;
}
QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover, QSpinBox::down-button:hover,
QDoubleSpinBox::down-button:hover { background-color: $raised; }
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow, QDateTimeEdit::up-arrow { image: url("$chevron_up"); width: 10px; height: 10px; }
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow, QDateTimeEdit::down-arrow { image: url("$chevron_down"); width: 10px; height: 10px; }

QCheckBox { spacing: 8px; color: $text; font-weight: 600; }
QCheckBox::indicator {
    width: 16px; height: 16px; border-radius: 4px;
    border: 1px solid $border_control; background-color: $surface_alt;
}
QCheckBox::indicator:hover { border-color: $accent; }
QCheckBox::indicator:checked { background-color: $primary; border-color: $primary; image: url("$check"); }
QCheckBox::indicator:indeterminate { background-color: $accent_bg; border: 2px solid $primary; }
QCheckBox:focus { color: $accent; }
QRadioButton { spacing: 8px; color: $text; }
QRadioButton::indicator {
    width: 16px; height: 16px; border-radius: 9px;
    border: 1px solid $border_control; background-color: $surface_alt;
}
QRadioButton::indicator:hover { border-color: $accent; }
QRadioButton::indicator:checked { background-color: $accent; border: 4px solid $primary; }

QProgressBar {
    background-color: $raised; border: 1px solid $border_control; border-radius: ${control_r}px;
    text-align: center; color: $text_strong; font-weight: 700; min-height: 22px;
}
QProgressBar::chunk {
    background-color: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 $primary, stop:1 #10B981);
    border-radius: 5px;
}

QTableWidget, QListWidget {
    background-color: $surface_alt; alternate-background-color: $surface; color: $text;
    gridline-color: $border; border: 1px solid $border; border-radius: ${card_r}px;
}
QTableWidget::item, QListWidget::item { padding: 6px; }
/* Cell editor: the regular input padding is taller than a table row and would cut the text. */
QTableView QLineEdit { padding: 0px 6px; border-radius: 0px; }
QTableView::indicator {
    width: 16px; height: 16px; border-radius: 4px;
    border: 1px solid $border_control; background-color: $surface_alt;
}
QTableView::indicator:hover { border-color: $accent; }
QTableView::indicator:checked { background-color: $primary; border-color: $primary; image: url("$check"); }
QTableWidget::item:selected, QListWidget::item:selected { background-color: $accent_bg; color: #FFFFFF; }
QHeaderView::section {
    background-color: $raised; color: $text; padding: 7px; border: none;
    border-bottom: 1px solid $border_control; font-weight: 700;
}
QTableCornerButton::section { background-color: $raised; border: none; }

QTabWidget::pane { border: 1px solid $border; background-color: $surface; border-radius: ${card_r}px; }
QTabBar::tab {
    background-color: $surface_alt; color: $text_muted; padding: 8px 16px;
    border: 1px solid $border; border-bottom: none;
    border-top-left-radius: ${control_r}px; border-top-right-radius: ${control_r}px; font-weight: 600;
}
QTabBar::tab:selected { background-color: $accent_bg; color: $accent; }
QTabBar::tab:hover { color: $text; }

QSplitter::handle { background-color: $border; width: 3px; }
QScrollArea { border: none; background-color: transparent; }
QScrollBar:vertical { background: transparent; width: 12px; margin: 2px; }
QScrollBar::handle:vertical { background: $raised_hover; border-radius: 4px; min-height: 32px; }
QScrollBar::handle:vertical:hover { background: $border_control; }
QScrollBar:horizontal { background: transparent; height: 12px; margin: 2px; }
QScrollBar::handle:horizontal { background: $raised_hover; border-radius: 4px; min-width: 32px; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: none; }
"""


def build_stylesheet() -> str:
    from string import Template
    values = dict(COLORS)
    values.update(FONT)
    values.update({"control_r": RADIUS["control"], "card_r": RADIUS["card"]})
    values.update({
        "chevron_down": _asset_url("ui_chevron_down.svg"),
        "chevron_up": _asset_url("ui_chevron_up.svg"),
        "check": _asset_url("ui_check.svg"),
    })
    return Template(_STYLE_TEMPLATE).substitute(values)


DARK_STYLESHEET = build_stylesheet()


def build_app_icon() -> QIcon:
    icon = QIcon()
    for p, sz in ((ICON_PNG_32, 32), (ICON_PNG_64, 64), (ICON_PNG_256, 256)):
        if p.exists():
            pm = QPixmap(str(p))
            if not pm.isNull():
                icon.addPixmap(pm, QIcon.Normal, QIcon.Off)
                if sz == 256:
                    for extra_sz in (16, 24, 48, 128):
                        icon.addPixmap(pm.scaled(extra_sz, extra_sz, Qt.KeepAspectRatio, Qt.SmoothTransformation))
    if icon.isNull() and ICON_SVG.exists():
        icon = QIcon(str(ICON_SVG))
    return icon


def build_sidebar_toggle_icon(collapsed: bool) -> QIcon:
    """Draws an Antigravity/VS Code-style sidebar panel icon."""
    pm = QPixmap(18, 18)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    pen_color = QColor("#22D3EE")
    p.setPen(QPen(pen_color, 1.4))
    p.drawRoundedRect(2, 3, 14, 12, 2.2, 2.2)
    p.drawLine(7, 3, 7, 15)
    if not collapsed:
        p.fillRect(3, 4, 4, 10, QColor("#22D3EE"))
    p.end()
    return QIcon(pm)


def apply_dark_palette(app: QApplication) -> None:
    pal = QPalette()
    pal.setColor(QPalette.Window, QColor("#0B1120"))
    pal.setColor(QPalette.WindowText, QColor("#F1F5F9"))
    pal.setColor(QPalette.Base, QColor("#0F172A"))
    pal.setColor(QPalette.AlternateBase, QColor("#111827"))
    pal.setColor(QPalette.ToolTipBase, QColor("#1E293B"))
    pal.setColor(QPalette.ToolTipText, QColor("#F8FAFC"))
    pal.setColor(QPalette.Text, QColor("#F1F5F9"))
    pal.setColor(QPalette.Button, QColor("#1E293B"))
    pal.setColor(QPalette.ButtonText, QColor("#F1F5F9"))
    pal.setColor(QPalette.BrightText, QColor("#F87171"))
    pal.setColor(QPalette.Highlight, QColor("#0E7490"))
    pal.setColor(QPalette.HighlightedText, QColor("#FFFFFF"))
    # Placeholder text ("Paste your API key here...") must stay readable: 6:1 instead of Qt's faint default.
    pal.setColor(QPalette.PlaceholderText, QColor(COLORS["text_subtle"]))
    app.setPalette(pal)


def _make_card(style_name: str = "Card") -> QFrame:
    frame = QFrame()
    frame.setObjectName(style_name)
    return frame


def _wrap_vertical_scroll(inner: QWidget) -> QScrollArea:
    """Wraps any page in a vertical-only scroll area so horizontal scrolling never occurs at any resolution."""
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    scroll.setWidget(inner)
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
    hdr.setStyleSheet("font-size:20px; font-weight: 700; color: #F87171;")
    lay.addWidget(hdr)

    what_lbl = QLabel(f"<b>What happened:</b><br>{explanation}")
    what_lbl.setWordWrap(True)
    lay.addWidget(what_lbl)

    fix_lbl = QLabel(f"<b>How to resolve it:</b><br><span style='color:#38BDF8;'>{fix}</span>")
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
    MainWindow._polish_interaction(dlg)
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
SIDEBAR_WIDTH = 220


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
    t = QLabel(step_label(page))
    t.setObjectName("PageTitle")
    s = QLabel(subtitle)
    s.setObjectName("PageSubtitle")
    s.setWordWrap(True)
    s.setTextFormat(Qt.RichText)
    lay.addWidget(t)
    lay.addWidget(s)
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


class MainWindow(QMainWindow):
    def __init__(self, app_icon: Optional[QIcon] = None) -> None:
        super().__init__()
        os.chdir(launcher.BASE_DIR)
        diagnostics.ensure_logs_dir()
        launcher.load_env_file()
        launcher.init_projects()  # opens the last project; also creates its folders

        self.setWindowTitle(f"ALDET {launcher.APP_VERSION_FULL} — Academic Literature Data Extractor")
        self.setMinimumSize(720, 520)
        self._fit_to_screen()
        if app_icon and not app_icon.isNull():
            self.setWindowIcon(app_icon)
        self.attention = AttentionNotifier(self, app_icon or QApplication.windowIcon())

        self.proc: Optional[QProcess] = None
        self.pip_proc: Optional[QProcess] = None
        self.ping_thread: Optional[ApiPingThread] = None
        self.wizard_cfg: Dict[str, Any] = prompt_builder.get_default_config()
        self.wizard_filename: str = "prompt_data_extraction_custom.md"
        self.wizard_step: int = 0
        self.editor_current_docx: Optional[Path] = None
        self._editor_loaded_mtime: float = 0.0
        self._editor_dirty: bool = False
        self._sidebar_user_hidden: bool = False
        self._ext_log_file_path: Optional[Path] = None
        self._ext_last_eta: str = "calculating..."
        self._ext_pause_state: str = ""  # "", "pausing" (finish articles in progress) or "stopping"
        self._ext_saved_n: int = 0
        self._ext_total_n: int = 0
        self._ext_output_name: str = ""
        self._ext_state_file: Optional[Path] = None
        self._ext_pick_prompt: Optional[Path] = None  # newly saved prompt, selected on the Extraction page
        self._ext_failed_file: Optional[Path] = None
        self._ext_pause_file: Optional[Path] = None  # the running script watches it (see _send_pause_signal)
        self._ext_out_decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._ext_out_partial: str = ""

        self.editor_analyze_timer = QTimer(self)
        self.editor_analyze_timer.setSingleShot(True)
        self.editor_analyze_timer.setInterval(350)
        self.editor_analyze_timer.timeout.connect(self._run_prompt_quality_analysis)

        self._wiz_saved_sig: str = ""
        self._wiz_saved_name: str = ""
        self.wiz_status_timer = QTimer(self)
        self.wiz_status_timer.setInterval(700)
        self.wiz_status_timer.timeout.connect(self._refresh_wizard_save_status)

        self.hours_timer = QTimer(self)
        self.hours_timer.setInterval(60000)
        self.hours_timer.timeout.connect(self.refresh_hours_page)

        root = QWidget()
        self.setCentralWidget(root)
        outer_v = QVBoxLayout(root)
        outer_v.setContentsMargins(0, 0, 0, 0)
        outer_v.setSpacing(0)

        # ------------------------------------------------------------------
        # TOP BAR: sidebar toggle, brand, project, active AI (elided to fit)
        # ------------------------------------------------------------------
        topbar = QFrame()
        topbar.setObjectName("TopBar")
        topbar.setFixedHeight(48)
        tb_h = QHBoxLayout(topbar)
        tb_h.setContentsMargins(10, 6, 14, 6)
        tb_h.setSpacing(10)

        # Show/hide the step list: first thing in the top bar, with a text label, so it is easy to find
        # and never moves when the list folds away.
        self.btn_toggle_sidebar = QPushButton()
        self.btn_toggle_sidebar.setObjectName("SidebarToggle")
        self.btn_toggle_sidebar.setFixedHeight(34)
        self.btn_toggle_sidebar.setIconSize(QSize(18, 18))
        self.btn_toggle_sidebar.setCursor(Qt.PointingHandCursor)
        self.btn_toggle_sidebar.setAccessibleName("Show or hide the step list")
        self.btn_toggle_sidebar.setIcon(build_sidebar_toggle_icon(False))
        self.btn_toggle_sidebar.setText("Hide Steps")
        self.btn_toggle_sidebar.setMinimumWidth(  # same width for both labels: the top bar never shifts
            self.btn_toggle_sidebar.fontMetrics().horizontalAdvance("Show Steps") + 64
        )
        self.btn_toggle_sidebar.setToolTip("Hide the step list on the left (Ctrl+B)")
        self.btn_toggle_sidebar.clicked.connect(self.toggle_sidebar)
        self.shortcut_sidebar = QShortcut(QKeySequence("Ctrl+B"), self)
        self.shortcut_sidebar.activated.connect(self.toggle_sidebar)
        tb_h.addWidget(self.btn_toggle_sidebar)
        tb_sep = QFrame()
        tb_sep.setFrameShape(QFrame.VLine)
        tb_sep.setStyleSheet(f"color: {COLORS['border_control']};")
        tb_h.addWidget(tb_sep)

        if ICON_PNG_32.exists():
            logo_top = QLabel()
            logo_top.setPixmap(QPixmap(str(ICON_PNG_32)).scaled(24, 24, Qt.KeepAspectRatio, Qt.SmoothTransformation))
            logo_top.setFixedSize(24, 24)
            tb_h.addWidget(logo_top)

        top_brand = QLabel("<b>ALDET</b>")
        top_brand.setTextFormat(Qt.RichText)
        top_brand.setToolTip("Academic Literature Data Extractor")
        tb_h.addWidget(top_brand)

        self.lbl_top_version = QLabel(f"{launcher.APP_VERSION} · {launcher.APP_RELEASE_STAGE.upper()}")
        self.lbl_top_version.setToolTip(f"ALDET {launcher.APP_VERSION_FULL}")
        self.lbl_top_version.setStyleSheet(
            "background-color: #0C4A6E; color: #7DD3FC; border-radius: 6px; padding: 2px 8px; "
            "font-size: 12px; font-weight: 700;"
        )
        tb_h.addWidget(self.lbl_top_version)

        self.btn_top_project = QPushButton("Project")
        self.btn_top_project.setCursor(Qt.PointingHandCursor)
        self.btn_top_project.setFixedHeight(30)
        self.btn_top_project.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        self.btn_top_project.clicked.connect(lambda: self.switch_page(PAGE_PROJECTS))
        tb_h.addSpacing(4)
        tb_h.addWidget(self.btn_top_project, 0)

        # The AI/usage text can be long: it may shrink (and is elided) instead of widening the window.
        self.lbl_top_ai = QLabel("")
        self.lbl_top_ai.setObjectName("Muted")
        self.lbl_top_ai.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.lbl_top_ai.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.lbl_top_ai.setMinimumWidth(0)
        tb_h.addWidget(self.lbl_top_ai, 1)
        outer_v.addWidget(topbar)

        # ------------------------------------------------------------------
        # BODY: SIDEBAR (STEP LIST) + PAGE + FOOTER
        # ------------------------------------------------------------------
        body_h = QHBoxLayout()
        body_h.setContentsMargins(0, 0, 0, 0)
        body_h.setSpacing(0)

        # The show/hide toggle lives in the top bar (see above); hidden, the step list folds away completely.
        self.sidebar = QFrame()
        self.sidebar.setObjectName("Sidebar")
        self.sidebar.setFixedWidth(SIDEBAR_WIDTH)
        sb_outer = QVBoxLayout(self.sidebar)
        sb_outer.setContentsMargins(8, 8, 8, 12)
        sb_outer.setSpacing(4)

        self.lbl_sidebar_title = QLabel("STEPS")
        self.lbl_sidebar_title.setObjectName("SectionLabel")
        self.lbl_sidebar_title.setContentsMargins(4, 4, 0, 0)
        sb_outer.addWidget(self.lbl_sidebar_title)

        self.sidebar_content = QWidget()
        sb = QVBoxLayout(self.sidebar_content)
        sb.setContentsMargins(2, 0, 2, 0)
        sb.setSpacing(3)
        sb_outer.addWidget(self.sidebar_content, 1)
        self._sidebar_expanded = True

        self.nav_buttons: Dict[int, QPushButton] = {}
        self._nav_base_text: Dict[int, str] = {}

        def _add_nav_section(label_txt: str) -> None:
            sb.addSpacing(10)
            sec = QLabel(label_txt)
            sec.setObjectName("SectionLabel")
            sb.addWidget(sec)
            sb.addSpacing(2)

        def _add_nav_btn(title_txt: str, page_idx: int) -> None:
            btn = QPushButton(btn_text(title_txt))
            btn.setObjectName("NavBtn")
            btn.setCursor(Qt.PointingHandCursor)
            btn.clicked.connect(lambda checked=False, i=page_idx: self.switch_page(i))
            sb.addWidget(btn)
            self.nav_buttons[page_idx] = btn
            self._nav_base_text[page_idx] = title_txt

        _add_nav_btn("Home", PAGE_OVERVIEW)
        _add_nav_section("WORKFLOW")
        for pg in WORKFLOW_STEPS:
            _add_nav_btn(f"{step_no(pg):02d}  {step_name(pg)}", pg)
        _add_nav_section("TOOLS")
        for pg, name in TOOL_PAGES:
            _add_nav_btn(name, pg)
        sb.addStretch(1)
        body_h.addWidget(self.sidebar)

        right_v = QVBoxLayout()
        right_v.setContentsMargins(0, 0, 0, 0)
        right_v.setSpacing(0)

        self.stack = QStackedWidget()
        right_v.addWidget(self.stack, 1)

        self.stack.addWidget(self._build_overview_page())       # 0
        self.stack.addWidget(self._build_requirements_page())   # 1
        self.stack.addWidget(self._build_settings_page())       # 2
        self.stack.addWidget(self._build_wizard_page())         # 3
        self.stack.addWidget(self._build_editor_page())         # 4
        self.stack.addWidget(self._build_extract_page())        # 5
        self.stack.addWidget(self._build_audit_page())          # 6
        self.stack.addWidget(self._build_hours_page())          # 7
        self.stack.addWidget(self._build_manage_page())         # 8
        self.stack.addWidget(self._build_projects_page())       # 9
        self.stack.addWidget(self._build_articles_page())       # 10

        footer = QFrame()
        footer.setObjectName("FooterBar")
        footer.setFixedHeight(52)
        ft_h = QHBoxLayout(footer)
        ft_h.setContentsMargins(20, 8, 20, 8)
        ft_h.setSpacing(10)

        self.lbl_footer_step = QLabel("")
        self.lbl_footer_step.setObjectName("Muted")
        self.lbl_footer_step.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        ft_h.addWidget(self.lbl_footer_step, 1)

        self.btn_footer_prev = QPushButton("← Back")
        self.btn_footer_prev.setToolTip("Previous step (Alt+Left)")
        self.btn_footer_prev.clicked.connect(self._on_footer_prev)
        self.btn_footer_next = QPushButton("Next →")
        self.btn_footer_next.setObjectName("PrimaryBtn")
        self.btn_footer_next.setMinimumWidth(170)
        self.btn_footer_next.setToolTip("Next step (Alt+Right)")
        self.btn_footer_next.clicked.connect(self._on_footer_next)
        QShortcut(QKeySequence("Alt+Left"), self).activated.connect(
            lambda: self._on_footer_prev() if self.btn_footer_prev.isVisible() else None
        )
        QShortcut(QKeySequence("Alt+Right"), self).activated.connect(
            lambda: self._on_footer_next() if self.btn_footer_next.isVisible() else None
        )
        ft_h.addWidget(self.btn_footer_prev)
        ft_h.addWidget(self.btn_footer_next)
        right_v.addWidget(footer)

        body_h.addLayout(right_v, 1)
        outer_v.addLayout(body_h, 1)

        self._polish_interaction(self)
        # Start with no control focused, so no focus ring shows until the user presses Tab.
        self.stack.setFocusPolicy(Qt.ClickFocus)
        self.stack.setFocus()
        self._refresh_project_identity()
        self.switch_page(PAGE_OVERVIEW)

    @staticmethod
    def _polish_interaction(root: QWidget) -> None:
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

    def _fit_to_screen(self) -> None:
        """Opens at a comfortable size that never exceeds the available screen area."""
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            self.resize(1180, 760)
            return
        avail = screen.availableGeometry()
        w = min(1280, int(avail.width() * 0.92))
        h = min(820, int(avail.height() * 0.9))
        self.resize(max(w, self.minimumWidth()), max(h, self.minimumHeight()))

    def _apply_sidebar_visibility(self, visible: bool) -> None:
        """Shown: the full step list. Hidden: the list folds away; the top-bar button brings it back."""
        self._sidebar_expanded = visible
        self.sidebar.setVisible(visible)
        self.btn_toggle_sidebar.setIcon(build_sidebar_toggle_icon(not visible))
        self.btn_toggle_sidebar.setText("Hide Steps" if visible else "Show Steps")
        self.btn_toggle_sidebar.setToolTip(("Hide" if visible else "Show") + " the step list on the left (Ctrl+B)")

    def toggle_sidebar(self) -> None:
        visible = not self._sidebar_expanded
        self._sidebar_user_hidden = not visible
        self._apply_sidebar_visibility(visible)

    def resizeEvent(self, event: Any) -> None:
        # Narrow window (small screen, half-screen snap): fold the step list away automatically, and
        # bring it back when there is room again, unless the user hid it on purpose.
        super().resizeEvent(event)
        if not hasattr(self, "sidebar"):
            return
        wide = self.width() >= SIDEBAR_AUTO_HIDE_WIDTH
        should_show = wide and not self._sidebar_user_hidden
        if self._sidebar_expanded != should_show and (not wide or not self._sidebar_user_hidden):
            self._apply_sidebar_visibility(should_show)

    def changeEvent(self, event: QEvent) -> None:
        # Coming back from Word / the file manager: pick up what changed outside ALDET.
        super().changeEvent(event)
        if event.type() == QEvent.ActivationChange and self.isActiveWindow() and hasattr(self, "stack"):
            cur = self.stack.currentIndex()
            if cur == PAGE_ARTICLES:
                self.refresh_articles_page()
            elif cur == PAGE_EDITOR:
                self._reload_prompt_if_changed_outside()

    def open_developer_logs_tab(self) -> None:
        self.switch_page(PAGE_MANAGE)
        self.manage_tabs.setCurrentIndex(1)

    def _update_footer_bar(self, idx: int) -> None:
        wf_pages = [p for p, _ in WORKFLOW_ORDER]
        if idx in wf_pages:
            pos = wf_pages.index(idx)
            if idx == PAGE_OVERVIEW:
                self.lbl_footer_step.setText(f"{len(WORKFLOW_STEPS)} steps from an empty project to a checked Excel table.")
            else:
                self.lbl_footer_step.setText(f"Step {step_no(idx)} of {len(WORKFLOW_STEPS)}")
            self.btn_footer_prev.setVisible(pos > 0)
            # Home has its own big "Go to ..." button; a second one in the footer would only compete with it.
            self.btn_footer_next.setVisible(idx != PAGE_OVERVIEW)
            if pos < len(WORKFLOW_ORDER) - 1:
                nxt = WORKFLOW_ORDER[pos + 1][0]
                self.btn_footer_next.setText(btn_text(f"Next: {step_name(nxt)} →"))
            else:
                self.btn_footer_next.setText("Open Results Folder")
        else:
            self.lbl_footer_step.setText("Tool")
            self.btn_footer_prev.setVisible(False)
            self.btn_footer_next.setVisible(True)
            self.btn_footer_next.setText("Back to Home")

    def _on_footer_prev(self) -> None:
        cur = self.stack.currentIndex()
        wf_pages = [p for p, _ in WORKFLOW_ORDER]
        if cur in wf_pages:
            pos = wf_pages.index(cur)
            if pos > 0:
                self.switch_page(wf_pages[pos - 1])

    def _on_footer_next(self) -> None:
        cur = self.stack.currentIndex()
        wf_pages = [p for p, _ in WORKFLOW_ORDER]
        if cur in wf_pages:
            pos = wf_pages.index(cur)
            if pos < len(wf_pages) - 1:
                self.switch_page(wf_pages[pos + 1])
            else:
                _open_local_path(launcher.RESULTS_DIR)
        else:
            self.switch_page(PAGE_OVERVIEW)

    def _refresh_top_ai_badge(self) -> None:
        s = launcher.load_settings()
        pname = launcher.PROVIDERS.get(s.get("provider", "gemini"), {}).get("name", s.get("provider", ""))
        usage = launcher.get_today_api_usage_summary(s)
        req_n = usage["requests_today"]
        rpd_n = usage["rpd_limit"]
        tok_n = usage["tokens_today"]
        pct = usage["pct"]
        tok_str = f"{tok_n / 1000.0:.1f}k tokens" if tok_n >= 1000 else f"{tok_n} tokens"
        if pct >= 95:
            u_color = "#F87171"
        elif pct >= 75:
            u_color = "#FBBF24"
        else:
            u_color = "#22D3EE"
        self.lbl_top_ai.setTextFormat(Qt.RichText)
        self.lbl_top_ai.setText(
            f"{html_escape(s.get('model', ''))} &nbsp;·&nbsp; "
            f"<span style='color:{u_color};font-weight:700;'>{req_n:,}/{rpd_n:,} requests today</span>"
        )
        self.lbl_top_ai.setToolTip(
            f"Active AI: {pname} — {s.get('model', '')}\n"
            f"API used today: {req_n:,} of {rpd_n:,} requests ({pct:.0f}%) · {tok_str}"
        )

    def _can_leave_current_page(self, target: int) -> bool:
        cur = self.stack.currentIndex()
        if cur == target:
            return True
        if cur == PAGE_DESIGNER and self._wizard_is_dirty():
            return self._confirm_leave_unsaved(
                "The Prompt Designer", lambda: self.action_save_wizard_prompt(quiet=True)
            )
        if cur == PAGE_EDITOR and self._editor_dirty and self.txt_prompt_editor.toPlainText().strip():
            name = self.editor_current_docx.name if self.editor_current_docx else "The prompt"
            return self._confirm_leave_unsaved(f"'{name}' in the Prompt Editor", self._editor_save_quiet)
        return True

    def _editor_save_quiet(self) -> bool:
        try:
            target = self.editor_current_docx or (launcher.PROMPTS_DIR / "prompt_data_extraction_custom.docx")
            if target.stem.lower() == "prompt_data_extraction_guide":
                self.action_editor_save_as()
            else:
                self._persist_editor_to_path(target)
            return not self._editor_dirty
        except Exception as e:
            show_structured_error(self, "Save Edited Prompt", e, exc=e, open_logs_cb=self.open_developer_logs_tab)
            return False

    def switch_page(self, idx: int) -> None:
        if not self._can_leave_current_page(idx):
            return
        self.stack.setCurrentIndex(idx)
        if idx == PAGE_DESIGNER:
            self.wiz_status_timer.start()
            self._refresh_wizard_save_status()
        else:
            self.wiz_status_timer.stop()
        for p_i, btn in self.nav_buttons.items():
            btn.setProperty("active", "true" if p_i == idx else "false")
            btn.style().unpolish(btn)
            btn.style().polish(btn)

        self._update_footer_bar(idx)
        self._refresh_top_ai_badge()

        if idx == PAGE_HOURS:
            self.hours_timer.start()
        else:
            self.hours_timer.stop()

        if idx == PAGE_OVERVIEW:
            self.refresh_overview()
        elif idx == PAGE_REQUIREMENTS:
            self.refresh_requirements_page(force=False)
        elif idx == PAGE_SETTINGS:
            self.load_settings_into_form()
        elif idx == PAGE_ARTICLES:
            self.refresh_articles_page()
        elif idx == PAGE_DESIGNER:
            self.refresh_wizard_prompt_selector()
        elif idx == PAGE_EDITOR:
            self.refresh_editor_page()
        elif idx == PAGE_EXTRACTION:
            self.refresh_extract_page()
        elif idx == PAGE_AUDIT:
            self.refresh_audit_page()
        elif idx == PAGE_HOURS:
            self.refresh_hours_page()
        elif idx == PAGE_MANAGE:
            self.refresh_manage_page()
        elif idx == PAGE_PROJECTS:
            self.refresh_projects_page()

    def closeEvent(self, event: QCloseEvent) -> None:
        """Warns the user if extraction is still running and offers to save progress cleanly."""
        if not self._can_leave_current_page(-1):
            event.ignore()
            return
        if self.proc and self.proc.state() != QProcess.NotRunning:
            box = QMessageBox(self)
            box.setWindowTitle("Extraction In Progress")
            box.setIcon(QMessageBox.Warning)
            box.setText("An AI data extraction is currently running.")
            box.setInformativeText(
                "Do you want to save your progress safely (pause at the current checkpoint) before closing?"
            )
            btn_save_close = box.addButton("Save Progress && Close", QMessageBox.AcceptRole)
            btn_force = box.addButton("Close Without Saving", QMessageBox.DestructiveRole)
            btn_cancel = box.addButton("Keep Running", QMessageBox.RejectRole)
            box.setDefaultButton(btn_save_close)
            box.exec()

            clicked = box.clickedButton()
            if clicked == btn_cancel:
                event.ignore()
                return
            if clicked == btn_save_close:
                if not self._send_pause_signal():
                    self.proc.terminate()
                self.proc.waitForFinished(4000)
                if self.proc.state() != QProcess.NotRunning:
                    self.proc.kill()
            elif clicked == btn_force:
                self.proc.kill()
                self.proc.waitForFinished(1500)
        event.accept()

    # ==========================================================================
    # PROJECTS: ONE FOLDER PER STUDY (ARTICLES, PROMPTS, RESULTS & HISTORY)
    # ==========================================================================

    def _build_projects_page(self) -> QWidget:
        container = QWidget()
        lay = QVBoxLayout(container)
        lay.setContentsMargins(SPACE["page_x"], SPACE["page_y"], SPACE["page_x"], SPACE["page_y"])
        lay.setSpacing(12)
        _page_header(
            lay, PAGE_PROJECTS,
            "Each study is a project with its own articles, prompts, results and history. "
            "Pick the project you want to work on, or create a new one — switching never loses anything.",
        )

        cur_card = _make_card("AccentCard")
        cl = QVBoxLayout(cur_card)
        cl.setContentsMargins(18, 12, 18, 12)
        cl.setSpacing(4)
        cur_sec = QLabel("YOU ARE WORKING ON")
        cur_sec.setObjectName("SectionLabel")
        cl.addWidget(cur_sec)
        self.lbl_proj_current = QLabel("")
        self.lbl_proj_current.setTextFormat(Qt.RichText)
        self.lbl_proj_current.setWordWrap(True)
        cl.addWidget(self.lbl_proj_current)
        lay.addWidget(cur_card)

        tools = QHBoxLayout()
        btn_new = QPushButton("+ New Project...")
        btn_new.setObjectName("PrimaryBtn")
        btn_new.clicked.connect(self.action_new_project)
        self.btn_proj_open = QPushButton("Open Selected")
        self.btn_proj_open.clicked.connect(self.action_open_selected_project)

        # Less frequent actions live in one menu (also on right-click in the table).
        self.menu_proj = QMenu(self)
        self.act_proj_edit = self.menu_proj.addAction("Rename / Edit Description...")
        self.act_proj_edit.triggered.connect(lambda: self.action_edit_project(self._selected_project_dir()))
        self.act_proj_dup = self.menu_proj.addAction("Duplicate (same prompts & AI settings)...")
        self.act_proj_dup.triggered.connect(self.action_duplicate_project)
        self.act_proj_folder = self.menu_proj.addAction("Open Project Folder")
        self.act_proj_folder.triggered.connect(
            lambda: _open_local_path(self._selected_project_dir() or launcher.PROJECT_DIR)
        )
        self.menu_proj.addSeparator()
        self.act_proj_archive = self.menu_proj.addAction("Archive")
        self.act_proj_archive.triggered.connect(self.action_toggle_archive_project)
        btn_more = QPushButton("More")
        btn_more.setMenu(self.menu_proj)

        self.chk_proj_archived = QCheckBox("Show archived")
        self.chk_proj_archived.toggled.connect(lambda _c: self.refresh_projects_page())
        tools.addWidget(btn_new)
        tools.addWidget(self.btn_proj_open)
        tools.addWidget(btn_more)
        tools.addStretch(1)
        tools.addWidget(self.chk_proj_archived)
        lay.addLayout(tools)

        self.tbl_projects = QTableWidget(0, 5)
        self.tbl_projects.setAlternatingRowColors(True)
        self.tbl_projects.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tbl_projects.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tbl_projects.setSelectionMode(QAbstractItemView.SingleSelection)
        self.tbl_projects.verticalHeader().setVisible(False)
        self.tbl_projects.setHorizontalHeaderLabels(["Project", "Articles", "Processed", "Workbooks", "Last Activity"])
        hh = self.tbl_projects.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        for col in range(1, 5):
            hh.setSectionResizeMode(col, QHeaderView.ResizeToContents)
        self.tbl_projects.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tbl_projects.customContextMenuRequested.connect(
            lambda pos: self.menu_proj.exec(self.tbl_projects.viewport().mapToGlobal(pos))
        )
        self.tbl_projects.itemSelectionChanged.connect(self._on_project_selection_changed)
        self.tbl_projects.cellDoubleClicked.connect(lambda _r, _c: self.action_open_selected_project())
        lay.addWidget(self.tbl_projects, 1)

        hint = QLabel(
            "Double-click a project to open it; right-click for more options. Projects live in the "
            "<code>Projects/</code> folder — copy a project's folder to back it up. API keys are shared by all projects."
        )
        hint.setObjectName("Muted")
        hint.setTextFormat(Qt.RichText)
        hint.setWordWrap(True)
        lay.addWidget(hint)
        return container

    @staticmethod
    def _fmt_project_date(value: Any) -> str:
        if isinstance(value, datetime.datetime):
            return value.strftime("%d/%m/%Y %H:%M")
        if isinstance(value, str) and value:
            try:
                return datetime.datetime.fromisoformat(value).strftime("%d/%m/%Y")
            except ValueError:
                return value[:10]
        return "—"

    def refresh_projects_page(self) -> None:
        cur = launcher.PROJECT_DIR
        meta = launcher.projects.load_meta(cur)
        stats = launcher.projects.project_stats(cur)
        desc = html_escape(meta.get("description") or "")
        self.lbl_proj_current.setText(
            f"<span style='font-size:20px;font-weight:700;color:#F8FAFC;'>{html_escape(meta.get('name', cur.name))}</span>"
            + (f"<br><span style='color:#94A3B8;'>{desc}</span>" if desc else "")
            + f"<br><span style='color:#94A3B8;'>{stats['articles']} article file(s) · {stats['processed']} processed · "
            f"{stats['prompts']} prompt(s) · {stats['results']} workbook(s) · created "
            f"{self._fmt_project_date(meta.get('created'))}</span>"
        )

        items = launcher.projects.list_projects(include_archived=self.chk_proj_archived.isChecked())
        self.tbl_projects.setRowCount(0)
        select_row = 0
        for row, m in enumerate(items):
            pdir: Path = m["path"]
            st = launcher.projects.project_stats(pdir)
            is_current = pdir.resolve() == cur.resolve()
            label = m.get("name", pdir.name)
            if is_current:
                label = f"● {label}   (open)"
                select_row = row
            if m.get("archived"):
                label = f"{label}   [archived]"
            cells = [
                label,
                str(st["articles"]),
                str(st["processed"]),
                str(st["results"]),
                self._fmt_project_date(st["last_activity"]),
            ]
            self.tbl_projects.insertRow(row)
            for col, txt in enumerate(cells):
                it = QTableWidgetItem(txt)
                if col == 0:
                    it.setData(Qt.UserRole, str(pdir))
                    tip = m.get("description") or ""
                    if m.get("duplicated_from"):
                        tip = (tip + "\n\n" if tip else "") + f"Duplicated from: {m['duplicated_from']}"
                    it.setToolTip(tip or f"Projects/{pdir.name}/")
                    if is_current:
                        f = it.font()
                        f.setBold(True)
                        it.setFont(f)
                        it.setForeground(QColor("#22D3EE"))
                if m.get("archived"):
                    it.setForeground(QColor("#8896AB"))
                self.tbl_projects.setItem(row, col, it)
        if items:
            self.tbl_projects.selectRow(select_row)
        self._on_project_selection_changed()

    def _selected_project_dir(self) -> Optional[Path]:
        rows = self.tbl_projects.selectionModel().selectedRows() if self.tbl_projects.selectionModel() else []
        if not rows:
            return None
        it = self.tbl_projects.item(rows[0].row(), 0)
        return Path(it.data(Qt.UserRole)) if it else None

    def _on_project_selection_changed(self) -> None:
        sel = self._selected_project_dir()
        has = sel is not None
        is_current = has and sel.resolve() == launcher.PROJECT_DIR.resolve()
        self.btn_proj_open.setEnabled(has and not is_current)
        self.act_proj_dup.setEnabled(has)
        self.act_proj_edit.setEnabled(has)
        self.act_proj_archive.setEnabled(has and not is_current)
        archived = has and bool(launcher.projects.load_meta(sel).get("archived"))
        self.act_proj_archive.setText("Restore from Archive" if archived else "Archive (hide from the list)")

    def _project_details_dialog(
        self, title: str, intro: str, name: str = "", description: str = "",
        ok_text: str = "Save", exclude: Optional[Path] = None, show_copy_articles: bool = False,
    ) -> Optional[Tuple[str, str, bool]]:
        dlg = QDialog(self)
        dlg.setWindowTitle(title)
        dlg.setMinimumWidth(480)
        v = QVBoxLayout(dlg)
        v.setContentsMargins(20, 18, 20, 16)
        v.setSpacing(10)
        if intro:
            lbl = QLabel(intro)
            lbl.setWordWrap(True)
            lbl.setTextFormat(Qt.RichText)
            v.addWidget(lbl)
        form = QFormLayout()
        inp_name = QLineEdit(name)
        inp_name.setPlaceholderText("e.g. Mindfulness interventions in schools")
        inp_name.setMaxLength(80)
        inp_desc = QPlainTextEdit(description)
        inp_desc.setPlaceholderText("Optional: research question, review scope, collaborators...")
        inp_desc.setFixedHeight(80)
        form.addRow("Project name:", inp_name)
        form.addRow("Description:", inp_desc)
        v.addLayout(form)
        chk_articles = QCheckBox("Also copy the article and supplementary files")
        if show_copy_articles:
            v.addWidget(chk_articles)
        err = QLabel("")
        err.setStyleSheet("color:#F87171;")
        v.addWidget(err)
        btns = QHBoxLayout()
        btns.addStretch(1)
        b_cancel = QPushButton("Cancel")
        b_ok = QPushButton(ok_text)
        b_ok.setObjectName("PrimaryBtn")
        b_ok.setDefault(True)
        btns.addWidget(b_cancel)
        btns.addWidget(b_ok)
        v.addLayout(btns)
        b_cancel.clicked.connect(dlg.reject)

        def _accept() -> None:
            clean = launcher.projects.clean_project_name(inp_name.text())
            if not clean:
                err.setText("Please type a project name.")
                return
            if launcher.projects.name_in_use(clean, exclude=exclude):
                err.setText("Another project already has this name.")
                return
            dlg.accept()

        b_ok.clicked.connect(_accept)
        inp_name.selectAll()
        inp_name.setFocus()
        MainWindow._polish_interaction(dlg)
        if dlg.exec() != QDialog.Accepted:
            return None
        return (
            launcher.projects.clean_project_name(inp_name.text()),
            inp_desc.toPlainText().strip(),
            chk_articles.isChecked(),
        )

    def _can_switch_project(self) -> bool:
        if self.proc and self.proc.state() != QProcess.NotRunning:
            QMessageBox.warning(
                self,
                "Extraction Running",
                f"An extraction is running in the project '{launcher.active_project_name()}'.\n\n"
                "Pause it (Run Extraction step) or wait for it to finish before switching projects. Its progress is saved automatically.",
            )
            return False
        if self.pip_proc and self.pip_proc.state() != QProcess.NotRunning:
            QMessageBox.warning(self, "Installation Running", "Please wait for the package installation to finish.")
            return False
        if self._editor_dirty and self.editor_current_docx is not None:
            ans = QMessageBox.question(
                self,
                "Unsaved Prompt Changes",
                f"'{self.editor_current_docx.name}' has unsaved changes in the Prompt Text Editor.\n\n"
                "Switch projects and discard those changes?",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if ans != QMessageBox.Yes:
                return False
        return True

    def _reset_project_ui_state(self) -> None:
        """Forgets what belonged to the previous project (editor file, designer draft, extraction log)."""
        self.wizard_cfg = prompt_builder.get_default_config()
        self.wizard_filename = "prompt_data_extraction_custom.md"
        self.wizard_step = 0
        self.editor_current_docx = None
        self._ext_pick_prompt = None
        self._clear_editor_silently()
        self.ext_log.clear()
        self._ext_log_file_path = None
        self.lbl_ext_log_path.setText("")
        self.lbl_ext_action.setText("Ready to start extraction.")
        self.ext_progress.setValue(0)
        try:
            self._load_cfg_into_wizard_widgets()
        except Exception:
            pass

    def _refresh_project_identity(self) -> None:
        name = launcher.active_project_name() or "No project"
        self.setWindowTitle(f"ALDET {launcher.APP_VERSION_FULL} — Academic Literature Data Extractor — {name}")
        shown = name if len(name) <= 30 else name[:28] + "…"
        self.btn_top_project.setText(f"Project: {shown}")
        self.btn_top_project.setToolTip(f"Current project: {name}\nClick to switch, create or manage projects.")

    def activate_project(self, project_dir: Path) -> None:
        if project_dir.resolve() == launcher.PROJECT_DIR.resolve():
            self.switch_page(PAGE_OVERVIEW)
            return
        if not self._can_switch_project():
            return
        try:
            launcher.set_active_project(project_dir)
        except Exception as e:
            show_structured_error(self, "Open Project", e, exc=e, open_logs_cb=self.open_developer_logs_tab)
            return
        self._reset_project_ui_state()
        self._refresh_project_identity()
        self.switch_page(PAGE_OVERVIEW)

    def action_open_selected_project(self) -> None:
        sel = self._selected_project_dir()
        if sel is None:
            return
        if launcher.projects.load_meta(sel).get("archived"):
            launcher.projects.set_archived(sel, False)
        self.activate_project(sel)

    def action_new_project(self) -> None:
        res = self._project_details_dialog(
            "New Project",
            "A new project starts with empty <b>Articles</b>, <b>Prompts</b> (with the starter guide) and "
            "<b>Results</b> folders. Your current AI provider, model and API key are reused.",
            ok_text="Create Project",
        )
        if not res:
            return
        if not self._can_switch_project():
            return
        name, desc, _ = res
        try:
            new_dir = launcher.projects.create_project(name, desc, copy_settings_from=launcher.SETTINGS_FILE)
        except Exception as e:
            show_structured_error(self, "New Project", e, exc=e, open_logs_cb=self.open_developer_logs_tab)
            return
        self.activate_project(new_dir)

    def action_duplicate_project(self) -> None:
        src = self._selected_project_dir() or launcher.PROJECT_DIR
        src_name = launcher.projects.load_meta(src).get("name", src.name)
        res = self._project_details_dialog(
            "Duplicate Project",
            f"Creates a new project from <b>{html_escape(src_name)}</b> with the same prompts and AI settings, "
            "so you can adapt the protocol for another study. Results and extraction history are not copied.",
            name=f"{src_name} (copy)",
            ok_text="Duplicate",
            show_copy_articles=True,
        )
        if not res:
            return
        if not self._can_switch_project():
            return
        name, desc, copy_articles = res
        try:
            new_dir = launcher.projects.duplicate_project(src, name, include_articles=copy_articles)
            if desc:
                meta = launcher.projects.load_meta(new_dir)
                meta["description"] = desc
                launcher.projects.save_meta(new_dir, meta)
        except Exception as e:
            show_structured_error(self, "Duplicate Project", e, exc=e, open_logs_cb=self.open_developer_logs_tab)
            return
        self.activate_project(new_dir)

    def action_edit_project(self, project_dir: Optional[Path]) -> None:
        if project_dir is None:
            return
        meta = launcher.projects.load_meta(project_dir)
        res = self._project_details_dialog(
            "Edit Project",
            "",
            name=meta.get("name", project_dir.name),
            description=meta.get("description", ""),
            exclude=project_dir,
        )
        if not res:
            return
        name, desc, _ = res
        is_current = project_dir.resolve() == launcher.PROJECT_DIR.resolve()
        running = self.proc and self.proc.state() != QProcess.NotRunning
        try:
            if is_current and running:
                # Keep the folder while an extraction writes into it; only the display name changes.
                meta.update({"name": name, "description": desc, "needs_naming": False})
                launcher.projects.save_meta(project_dir, meta)
                new_dir = project_dir
            else:
                new_dir = launcher.projects.rename_project(project_dir, name, desc)
            if is_current and new_dir != project_dir:
                launcher.set_active_project(new_dir)
        except Exception as e:
            show_structured_error(self, "Edit Project", e, exc=e, open_logs_cb=self.open_developer_logs_tab)
            return
        self._refresh_project_identity()
        if self.stack.currentIndex() == PAGE_PROJECTS:
            self.refresh_projects_page()

    def action_toggle_archive_project(self) -> None:
        sel = self._selected_project_dir()
        if sel is None or sel.resolve() == launcher.PROJECT_DIR.resolve():
            return
        archived = bool(launcher.projects.load_meta(sel).get("archived"))
        launcher.projects.set_archived(sel, not archived)
        self.refresh_projects_page()

    def prompt_project_name_if_needed(self) -> None:
        """First launch with projects: ask the user to name the (migrated or new) project."""
        meta = launcher.projects.load_meta(launcher.PROJECT_DIR)
        if not meta.get("needs_naming"):
            return
        if meta.get("migrated_from_legacy"):
            intro = (
                "<b>ALDET now organizes your work into projects.</b><br><br>"
                "Your existing articles, prompts, results and extraction history were moved into a project folder — "
                "nothing was deleted. Give this project a name (for example, the topic of your study):"
            )
            default_name = ""
        else:
            intro = (
                "<b>Welcome to ALDET!</b><br><br>Each study you run lives in its own project, with its own articles, "
                "prompts and results. Name your first project:"
            )
            default_name = ""
        res = self._project_details_dialog(
            "Name Your Project", intro, name=default_name, ok_text="Save Name", exclude=launcher.PROJECT_DIR,
        )
        if res:
            name, desc, _ = res
            new_dir = launcher.projects.rename_project(launcher.PROJECT_DIR, name, desc)
            if new_dir != launcher.PROJECT_DIR:
                launcher.set_active_project(new_dir)
        else:
            meta["needs_naming"] = False
            launcher.projects.save_meta(launcher.PROJECT_DIR, meta)
        self._refresh_project_identity()
        self.switch_page(self.stack.currentIndex())

    # ==========================================================================
    # HOME: WHERE YOU ARE AND WHAT TO DO NEXT
    # ==========================================================================

    def _build_overview_page(self) -> QWidget:
        container = QWidget()
        lay = QVBoxLayout(container)
        lay.setContentsMargins(SPACE["page_x"], SPACE["page_y"], SPACE["page_x"], SPACE["page_y"])
        lay.setSpacing(7)

        hero = _make_card("AccentCard")
        hl = QVBoxLayout(hero)
        hl.setContentsMargins(20, 12, 20, 12)
        hl.setSpacing(4)
        self.lbl_ov_project = QLabel("")
        self.lbl_ov_project.setTextFormat(Qt.RichText)
        self.lbl_ov_project.setWordWrap(True)
        hl.addWidget(self.lbl_ov_project)
        self.lbl_ov_next_desc = QLabel("")
        self.lbl_ov_next_desc.setWordWrap(True)
        self.lbl_ov_next_desc.setTextFormat(Qt.RichText)
        hl.addWidget(self.lbl_ov_next_desc)
        hl.addSpacing(4)
        nb = QHBoxLayout()
        self._ov_next_target_page: int = PAGE_PROJECTS
        self.btn_ov_next = QPushButton("Continue")
        self.btn_ov_next.setObjectName("PrimaryBtn")
        self.btn_ov_next.setMinimumHeight(36)
        self.btn_ov_next.clicked.connect(lambda: self.switch_page(self._ov_next_target_page))
        nb.addWidget(self.btn_ov_next)
        nb.addStretch(1)
        hl.addLayout(nb)
        lay.addWidget(hero)

        how = QLabel(
            "<b>How it works:</b> put your articles in the project → describe what you want to extract → "
            "ALDET reads every article with the AI and fills one Excel table → you check a random sample."
        )
        how.setObjectName("Muted")
        how.setWordWrap(True)
        how.setTextFormat(Qt.RichText)
        lay.addWidget(how)

        lay.addSpacing(6)
        sec = QLabel("YOUR PROGRESS — CLICK A STEP TO OPEN IT")
        sec.setObjectName("SectionLabel")
        lay.addWidget(sec)

        self.ov_rows: Dict[int, Tuple[QLabel, QLabel]] = {}
        for pg in WORKFLOW_STEPS:
            row = ClickableFrame()
            rl = QHBoxLayout(row)
            rl.setContentsMargins(10, 5, 14, 5)
            rl.setSpacing(12)
            icon = QLabel("")
            icon.setFixedWidth(26)
            icon.setAlignment(Qt.AlignCenter)
            title = QLabel(f"<b>{step_no(pg):02d}</b> &nbsp;{step_name(pg)}")
            title.setTextFormat(Qt.RichText)
            title.setMinimumWidth(150)
            detail = QLabel("")
            detail.setObjectName("Muted")
            detail.setWordWrap(True)
            detail.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            arrow = QLabel("›")
            arrow.setStyleSheet("color:#8896AB; font-size:20px; font-weight:700;")
            rl.addWidget(icon)
            rl.addWidget(title)
            rl.addWidget(detail, 1)
            rl.addWidget(arrow)
            row.clicked.connect(lambda p=pg: self.switch_page(p))
            lay.addWidget(row)
            self.ov_rows[pg] = (icon, detail)
        lay.addStretch(1)
        return _wrap_vertical_scroll(container)

    def _set_step_state(self, page: int, state: str, detail: str) -> None:
        """state: 'done' (green check), 'todo' (amber), 'optional' (grey)."""
        icon, lbl = self.ov_rows[page]
        sym, fg, bg = {
            "done": ("✓", "#6EE7B7", "#064E3B"),
            "todo": ("!", "#FBBF24", "#78350F"),
            "optional": ("–", "#94A3B8", "#1E293B"),
        }[state]
        icon.setText(sym)
        icon.setStyleSheet(f"background-color:{bg}; color:{fg}; border-radius:13px; font-weight:800; min-height:26px;")
        lbl.setText(detail)
        nav = self.nav_buttons.get(page)
        if nav is not None:
            nav.setText(btn_text(self._nav_base_text[page]) + ("  ✓" if state == "done" else ""))

    def refresh_overview(self) -> None:
        launcher.ensure_workspace_dirs()
        settings = launcher.load_settings()
        reqs_ok, reqs = diagnostics.check_all_requirements(force_refresh=False, provider=settings["provider"])
        missing_n = sum(1 for r in reqs if r["ok"] != "1")

        pinfo = launcher.PROVIDERS.get(settings["provider"], launcher.PROVIDERS["gemini"])
        is_local = settings["provider"] == "custom" and any(
            h in (settings.get("base_url") or "").lower() for h in ("localhost", "127.0.0.1")
        )
        has_key = bool(launcher.get_saved_api_key(settings["provider"])) or is_local

        proj_meta = launcher.projects.load_meta(launcher.PROJECT_DIR)
        stats = launcher.projects.project_stats(launcher.PROJECT_DIR)
        arts = launcher._list_input_article_files(launcher.ARTICLES_DIR)
        unsafe_n = len(filenames.plan_renames(launcher.ARTICLES_DIR))
        n_prompts = stats["prompts"]
        n_done = stats["processed"]
        n_res = stats["results"]

        self._set_step_state(PAGE_PROJECTS, "done", html_escape(proj_meta.get("name", "")))
        self._set_step_state(
            PAGE_REQUIREMENTS, "done" if reqs_ok else "todo",
            f"Everything needed for {pinfo['name']} is installed." if reqs_ok
            else f"{missing_n} package(s) missing — one click installs them.",
        )
        fb = settings.get("fallback_models") or []
        self._set_step_state(
            PAGE_SETTINGS, "done" if has_key else "todo",
            f"{pinfo['name']} · {html_escape(settings['model'])}" + (f" (+{len(fb)} backup)" if fb else "")
            if has_key else "Paste your API key (free keys work).",
        )
        if not arts:
            self._set_step_state(PAGE_ARTICLES, "todo", "No articles yet — add or drag your PDF/Word/Excel files.")
        elif unsafe_n:
            self._set_step_state(PAGE_ARTICLES, "todo", f"{len(arts)} file(s) · {unsafe_n} name(s) should be cleaned.")
        else:
            self._set_step_state(PAGE_ARTICLES, "done", f"{len(arts)} file(s) ready, all names safe.")
        self._set_step_state(
            PAGE_DESIGNER, "done" if n_prompts else "todo",
            f"{n_prompts} extraction prompt(s) saved." if n_prompts else "Answer 14 questions to build your prompt.",
        )
        self._set_step_state(PAGE_EDITOR, "optional", "Optional — fine-tune the prompt text and check its quality score.")
        if n_done and arts and n_done >= len(arts):
            self._set_step_state(PAGE_EXTRACTION, "done", f"{n_done} article(s) processed.")
        elif n_done:
            self._set_step_state(PAGE_EXTRACTION, "todo", f"{n_done} processed so far — resume to finish the rest.")
        else:
            self._set_step_state(PAGE_EXTRACTION, "todo", "Not started yet.")
        self._set_step_state(
            PAGE_AUDIT, "done" if n_res else "optional",
            f"{n_res} Excel workbook(s) in Results/." if n_res else "Your Excel results will appear here.",
        )

        if not reqs_ok:
            next_p, next_desc = PAGE_REQUIREMENTS, "A few Python packages are missing. ALDET can install them for you."
        elif not has_key:
            next_p, next_desc = PAGE_SETTINGS, "Connect an AI: choose a provider and paste its API key."
        elif not arts:
            next_p, next_desc = PAGE_ARTICLES, "Add the articles and supplementary files you want to extract."
        elif unsafe_n:
            next_p, next_desc = PAGE_ARTICLES, f"{unsafe_n} file name(s) have line breaks, accents or symbols — clean them first."
        elif not n_prompts:
            next_p, next_desc = PAGE_DESIGNER, "Tell ALDET what to extract: build your prompt in the Prompt Designer."
        elif not n_res or (n_done < len(arts)):
            next_p, next_desc = PAGE_EXTRACTION, f"Everything is set up: {len(arts)} file(s) and {n_prompts} prompt(s). Run the extraction."
        else:
            next_p, next_desc = PAGE_AUDIT, "All articles are processed. Check a sample and open your Excel table."
        desc = proj_meta.get("description") or ""
        self.lbl_ov_project.setText(
            "<span style='color:#94A3B8;font-size:12px;'>PROJECT</span><br>"
            f"<span style='font-size:20px;font-weight:700;color:#F8FAFC;'>{html_escape(proj_meta.get('name', ''))}</span>"
            + (f"<br><span style='color:#94A3B8;'>{html_escape(desc[:200])}</span>" if desc else "")
        )
        self._ov_next_target_page = next_p
        self.lbl_ov_next_desc.setText(f"<b style='color:#22D3EE;'>Next:</b> {next_desc}")
        self.btn_ov_next.setText(btn_text(f"Go to {step_label(next_p)}  →"))

    # ==========================================================================
    # STEP 04 · ARTICLES: ADD FILES AND CLEAN THEIR NAMES
    # ==========================================================================

    def _build_articles_page(self) -> QWidget:
        container = QWidget()
        lay = QVBoxLayout(container)
        lay.setContentsMargins(SPACE["page_x"], SPACE["page_y"], SPACE["page_x"], SPACE["page_y"])
        lay.setSpacing(12)
        _page_header(
            lay, PAGE_ARTICLES,
            "Put the articles <b>and</b> their supplementary files in this project. Supported: PDF, Word (.doc/.docx), "
            "Excel (.xls/.xlsx), CSV, TXT and images. A file is read as supplementary when its name carries a "
            "supplement marker (step 3).",
        )

        drop = FileDropFrame()
        dl = QHBoxLayout(drop)
        dl.setContentsMargins(18, 14, 18, 14)
        dl.setSpacing(12)
        d_txt = QLabel(
            "<b>1 · Add your files</b><br><span style='color:#94A3B8;'>Drag files here from your file manager, "
            "or click Add Files. Files are copied (the originals are not changed) and get safe names.</span>"
        )
        d_txt.setTextFormat(Qt.RichText)
        d_txt.setWordWrap(True)
        btn_add = QPushButton("Add Files...")
        btn_add.setObjectName("PrimaryBtn")
        btn_add.clicked.connect(self.action_add_input_files)
        btn_folder = QPushButton("Open Folder")
        btn_folder.setToolTip("You can also copy files straight into this folder.")
        btn_folder.clicked.connect(lambda: _open_local_path(launcher.ARTICLES_DIR))
        btn_find = QPushButton("Find Articles Online...")
        btn_find.setToolTip(
            "Search Europe PMC, PubMed and OpenAlex, download the open-access PDFs and supplementary files, "
            "and get the paywalled ones through CAPES / your institution.")
        btn_find.clicked.connect(self.action_find_articles)
        dl.addWidget(d_txt, 1)
        dl.addWidget(btn_add)
        dl.addWidget(btn_find)
        dl.addWidget(btn_folder)
        drop.files_dropped.connect(self._add_article_paths)
        lay.addWidget(drop)

        self.card_names = _make_card()
        nl = QHBoxLayout(self.card_names)
        nl.setContentsMargins(18, 12, 18, 12)
        nl.setSpacing(12)
        self.lbl_names_status = QLabel("")
        self.lbl_names_status.setTextFormat(Qt.RichText)
        self.lbl_names_status.setWordWrap(True)
        self.btn_normalize = QPushButton("Clean File Names...")
        self.btn_normalize.clicked.connect(self.action_normalize_file_names)
        nl.addWidget(self.lbl_names_status, 1)
        nl.addWidget(self.btn_normalize)
        lay.addWidget(self.card_names)

        card_supp = _make_card()
        sl = QHBoxLayout(card_supp)
        sl.setContentsMargins(18, 12, 18, 12)
        sl.setSpacing(12)
        self.lbl_supp_status = QLabel("")
        self.lbl_supp_status.setTextFormat(Qt.RichText)
        self.lbl_supp_status.setWordWrap(True)
        self.btn_mark_supp = QPushButton("Mark as Supplement of...")
        self.btn_mark_supp.setToolTip(
            "Select one or more files in the list, then choose their article. They are renamed to "
            "<article name>_supplement.<ext> (then _supplement_2, ...), which always links them to that article."
        )
        self.btn_mark_supp.clicked.connect(self.action_mark_supplements)
        self.btn_unmark_supp = QPushButton("Unmark")
        self.btn_unmark_supp.setToolTip("Remove the supplement marker from the selected files so they are read as main articles.")
        self.btn_unmark_supp.clicked.connect(self.action_unmark_supplements)
        sl.addWidget(self.lbl_supp_status, 1)
        sl.addWidget(self.btn_mark_supp)
        sl.addWidget(self.btn_unmark_supp)
        lay.addWidget(card_supp)

        card_prisma = _make_card()
        pl = QHBoxLayout(card_prisma)
        pl.setContentsMargins(18, 12, 18, 12)
        pl.setSpacing(12)
        self.lbl_prisma_status = QLabel("")
        self.lbl_prisma_status.setTextFormat(Qt.RichText)
        self.lbl_prisma_status.setWordWrap(True)
        btn_prisma = QPushButton("PRISMA Records...")
        btn_prisma.setToolTip("Searches, imported lists and full texts retrieved, with the numbers for the PRISMA "
                              "flow diagram. Saved in the project's Search folder.")
        btn_prisma.clicked.connect(self.action_prisma_records)
        pl.addWidget(self.lbl_prisma_status, 1)
        pl.addWidget(btn_prisma)
        lay.addWidget(card_prisma)

        self.lbl_articles_count = QLabel("")
        self.lbl_articles_count.setObjectName("SectionLabel")
        lay.addWidget(self.lbl_articles_count)

        self.tbl_articles = QTableWidget(0, 4)
        self.tbl_articles.setAlternatingRowColors(True)
        self.tbl_articles.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tbl_articles.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tbl_articles.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.tbl_articles.verticalHeader().setVisible(False)
        self.tbl_articles.setWordWrap(False)
        self.tbl_articles.setTextElideMode(Qt.ElideMiddle)
        self.tbl_articles.setHorizontalHeaderLabels(["File", "Read as", "Type", "Size"])
        hh = self.tbl_articles.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        hh.setSectionResizeMode(1, QHeaderView.Interactive)
        hh.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self.tbl_articles.setColumnWidth(1, 300)
        self.tbl_articles.cellDoubleClicked.connect(self._open_article_row)
        lay.addWidget(self.tbl_articles, 1)
        return container

    def action_find_articles(self) -> None:
        from article_search_dialog import ArticleSearchDialog
        dlg = ArticleSearchDialog(self)
        self._polish_interaction(dlg)
        dlg.exec()
        self.refresh_articles_page()

    def action_prisma_records(self) -> None:
        from prisma_dialog import PrismaRecordsDialog
        dlg = PrismaRecordsDialog(self)
        self._polish_interaction(dlg)
        dlg.exec()

    def _refresh_prisma_card(self) -> None:
        import prisma_records
        d = prisma_records.collect(launcher.PROJECT_DIR, launcher.STATE_DIR)
        n_s = sum(1 for e in d["entries"] if e["kind"] == "Online search")
        n_i = len(d["entries"]) - n_s
        r = d["retrieval"]
        if d["entries"] or r["sought"]:
            self.lbl_prisma_status.setText(
                f"<b>4 · PRISMA records</b><br><span style='color:#94A3B8;'>{n_s} database search(es) and {n_i} "
                f"imported file(s) logged · {r['retrieved']} of {r['sought']} full texts retrieved. ALDET records "
                "them for the PRISMA flow diagram in the project's <b>Search</b> folder.</span>")
        else:
            self.lbl_prisma_status.setText(
                "<b>4 · PRISMA records</b><br><span style='color:#94A3B8;'>Searches and imported lists made in "
                "<b>Find Articles Online</b> are logged automatically, with the records per database and the full "
                "texts retrieved, for the PRISMA flow diagram.</span>")

    def refresh_articles_page(self) -> None:
        self._refresh_prisma_card()
        files = sorted(launcher._list_input_article_files(launcher.ARTICLES_DIR), key=lambda p: p.name.lower())
        unsafe = {old for old, _ in filenames.plan_renames(launcher.ARTICLES_DIR)}
        links = filenames.match_supplements([p.name for p in files])
        self.tbl_articles.setRowCount(0)
        for p in files:
            r = self.tbl_articles.rowCount()
            self.tbl_articles.insertRow(r)
            shown = p.name.replace("\r", " ").replace("\n", " ↵ ")
            it = QTableWidgetItem(("⚠  " if p.name in unsafe else "") + shown)
            it.setData(Qt.UserRole, str(p))
            it.setToolTip(p.name + ("\n\nThis name should be cleaned (step 2 above)." if p.name in unsafe else ""))
            if p.name in unsafe:
                it.setForeground(QColor("#FBBF24"))
            try:
                kb = p.stat().st_size / 1024.0
            except OSError:
                kb = 0.0
            size = f"{kb / 1024.0:.1f} MB" if kb >= 1024 else f"{kb:.0f} KB"
            self.tbl_articles.setItem(r, 0, it)
            if p.name in links:
                main = links[p.name]
                role = QTableWidgetItem(f"Supplement of {main}" if main else "Supplement — no article found")
                role.setToolTip(
                    f"Read together with '{main}'." if main else
                    "No article name matches this supplement, so it will be skipped. "
                    "Select it and use 'Mark as Supplement of...' to link it."
                )
                role.setForeground(QColor("#7DD3FC" if main else "#FBBF24"))
            else:
                role = QTableWidgetItem("Article")
            self.tbl_articles.setItem(r, 1, role)
            self.tbl_articles.setItem(r, 2, QTableWidgetItem(p.suffix.lower().lstrip(".").upper()))
            self.tbl_articles.setItem(r, 3, QTableWidgetItem(size))
        n_supp = len(links)
        orphans = [k for k, v in links.items() if not v]
        self.lbl_articles_count.setText(
            f"{len(files)} FILE(S) IN ARTICLES/ — {len(files) - n_supp} ARTICLE(S), {n_supp} SUPPLEMENT(S) — "
            "DOUBLE-CLICK TO OPEN, CTRL/SHIFT-CLICK TO SELECT SEVERAL"
        )
        marker_help = (
            "<b>3 · Supplementary files</b>"
            + (f" &nbsp;<span style='color:#FBBF24;font-weight:700;'>{len(orphans)} not linked to an article</span>" if orphans else "")
            + "<br><span style='color:#94A3B8;'>A file is read as a <b>supplement</b> when its name carries a marker: "
            "<b>_supplement</b> at the end (recommended), or <i>SI</i>, <i>ESM</i>, <i>supplementary</i>, "
            "<i>supporting information</i>, <i>MOESM</i>, <i>mmc1</i>. Example: <b>Smith2020.pdf</b> + "
            "<b>Smith2020_supplement.xlsx</b>. Select files below and click <i>Mark as Supplement of...</i> "
            "to add the marker for you; <i>Unmark</i> turns a file back into an article.</span>"
        )
        self.lbl_supp_status.setText(marker_help)
        self.btn_mark_supp.setEnabled(bool(files))
        self.btn_unmark_supp.setEnabled(n_supp > 0)
        if not files:
            self.lbl_names_status.setText(
                "<b>2 · Clean file names</b><br><span style='color:#94A3B8;'>Nothing to check yet — add files first.</span>"
            )
            self.btn_normalize.setEnabled(False)
            self.btn_normalize.setObjectName("")
        elif unsafe:
            self.lbl_names_status.setText(
                f"<b>2 · Clean file names</b> &nbsp;<span style='color:#FBBF24;font-weight:700;'>{len(unsafe)} to fix</span><br>"
                "<span style='color:#94A3B8;'>Some names have line breaks, spaces, accents or symbols that can break on "
                "Windows, cloud folders or the AI upload. You will see the new names before anything is renamed; "
                "progress already saved is kept.</span>"
            )
            self.btn_normalize.setEnabled(True)
            self.btn_normalize.setObjectName("PrimaryBtn")
        else:
            self.lbl_names_status.setText(
                "<b>2 · Clean file names</b> &nbsp;<span style='color:#6EE7B7;font-weight:700;'>✓ all names are safe</span>"
            )
            self.btn_normalize.setEnabled(False)
            self.btn_normalize.setObjectName("")
        self.btn_normalize.style().unpolish(self.btn_normalize)
        self.btn_normalize.style().polish(self.btn_normalize)

    def _selected_article_names(self) -> List[str]:
        names: List[str] = []
        for r in sorted({idx.row() for idx in self.tbl_articles.selectedIndexes()}):
            it = self.tbl_articles.item(r, 0)
            if it and it.data(Qt.UserRole):
                names.append(Path(it.data(Qt.UserRole)).name)
        return names

    def _extraction_running_warning(self) -> bool:
        if self.proc and self.proc.state() != QProcess.NotRunning:
            QMessageBox.warning(
                self, "Extraction Running",
                "Pause the extraction (Run Extraction step) or wait for it to finish before renaming files.",
            )
            return True
        return False

    def _apply_article_renames(self, pairs: List[Tuple[str, str]], title: str) -> None:
        result = filenames.apply_renames(launcher.PROJECT_DIR, pairs)
        self._refresh_after_article_change()
        done, errors = result["renamed"], result["errors"]
        msg = f"Renamed {len(done)} file(s)."
        if result["progress_entries"]:
            msg += f"\nSaved progress updated for {result['progress_entries']} record(s), so nothing is processed twice."
        if errors:
            msg += f"\n\n{len(errors)} file(s) could not be renamed (open in another program?):\n"
            msg += "\n".join(f"- {old[:80]}: {why}" for old, why in errors[:8])
            QMessageBox.warning(self, title, msg)
        else:
            QMessageBox.information(self, title, msg)

    def _rename_preview_dialog(self, title: str, size: Tuple[int, int], intro_html: str, ok_text: str):
        """Dialog listing 'Current name -> New name' with Cancel / OK. Returns (dialog, layout, table, ok_button)."""
        dlg = QDialog(self)
        dlg.setWindowTitle(title)
        dlg.resize(*size)
        v = QVBoxLayout(dlg)
        v.setContentsMargins(20, 18, 20, 16)
        v.setSpacing(10)
        intro = QLabel(intro_html)
        intro.setWordWrap(True)
        intro.setTextFormat(Qt.RichText)
        v.addWidget(intro)
        tbl = QTableWidget(0, 2)
        tbl.setHorizontalHeaderLabels(["Current name", "New name"])
        tbl.verticalHeader().setVisible(False)
        tbl.setEditTriggers(QAbstractItemView.NoEditTriggers)
        tbl.setSelectionMode(QAbstractItemView.NoSelection)
        tbl.setAlternatingRowColors(True)
        tbl.setWordWrap(False)
        tbl.setTextElideMode(Qt.ElideMiddle)
        tbl.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        tbl.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        v.addWidget(tbl, 1)
        btns = QHBoxLayout()
        btns.addStretch(1)
        b_cancel = QPushButton("Cancel")
        b_ok = QPushButton(ok_text)
        b_ok.setObjectName("PrimaryBtn")
        btns.addWidget(b_cancel)
        btns.addWidget(b_ok)
        v.addLayout(btns)
        b_cancel.clicked.connect(dlg.reject)
        b_ok.clicked.connect(dlg.accept)
        return dlg, v, tbl, b_ok

    @staticmethod
    def _fill_rename_table(tbl: QTableWidget, pairs: List[Tuple[str, str]]) -> None:
        tbl.setRowCount(len(pairs))
        for row, (old, new) in enumerate(pairs):
            it_old = QTableWidgetItem(old.replace("\r", " ").replace("\n", " \u21b5 "))
            it_old.setToolTip(old)
            it_new = QTableWidgetItem(new)
            it_new.setToolTip(new)
            tbl.setItem(row, 0, it_old)
            tbl.setItem(row, 1, it_new)

    def action_mark_supplements(self) -> None:
        """Renames the selected files to '<article>_supplement[_N].<ext>' so they link to that article."""
        try:
            if self._extraction_running_warning():
                return
            selected = self._selected_article_names()
            if not selected:
                QMessageBox.information(
                    self, "Select Files First",
                    "Select the supplementary file(s) in the list (Ctrl/Shift-click for several), then click "
                    "'Mark as Supplement of...' again.",
                )
                return
            all_names = sorted(p.name for p in launcher._list_input_article_files(launcher.ARTICLES_DIR))
            mains = [n for n in all_names if n not in selected and not filenames.is_supplement_name(n)]
            if not mains:
                QMessageBox.warning(self, "No Article to Link", "There is no main article left to link these files to.")
                return
            # Best guess: the article sharing the most name words with the selected files.
            sel_words = set().union(*(filenames._match_words(os.path.splitext(n)[0]) for n in selected))
            best = max(mains, key=lambda m: len(filenames._match_words(os.path.splitext(m)[0]) & sel_words))

            dlg, v, tbl, b_ok = self._rename_preview_dialog(
                "Mark as Supplementary File(s)", (860, 480),
                f"<b>{len(selected)} file(s)</b> will be read as supplementary material of the article chosen below. "
                "They are renamed to <b>&lt;article name&gt;_supplement</b> (then _supplement_2, _3 ...), which "
                "links them to that article exactly. The original content is not changed and saved progress is kept.",
                "Rename and Mark",
            )
            form = QFormLayout()
            cmb_main = FitComboBox()
            for m in mains:
                cmb_main.addItem(m, m)
            cmb_main.setCurrentIndex(mains.index(best))
            form.addRow("Supplement of article:", cmb_main)
            v.insertLayout(1, form)

            def _preview() -> None:
                pairs = filenames.plan_mark_supplements(launcher.ARTICLES_DIR, selected, cmb_main.currentData())
                self._fill_rename_table(tbl, pairs)
                b_ok.setEnabled(bool(pairs))

            cmb_main.currentIndexChanged.connect(_preview)
            _preview()
            MainWindow._polish_interaction(dlg)
            if dlg.exec() != QDialog.Accepted:
                return
            pairs = filenames.plan_mark_supplements(launcher.ARTICLES_DIR, selected, cmb_main.currentData())
            self._apply_article_renames(pairs, "Supplements Marked")
        except Exception as e:
            show_structured_error(self, "Mark Supplementary Files", e, exc=e, open_logs_cb=self.open_developer_logs_tab)

    def action_unmark_supplements(self) -> None:
        """Removes the supplement marker at the end of the selected names (they become main articles)."""
        try:
            if self._extraction_running_warning():
                return
            selected = [n for n in self._selected_article_names() if filenames.is_supplement_name(n)]
            if not selected:
                QMessageBox.information(self, "Select Supplements First", "Select one or more files shown as 'Supplement' in the list.")
                return
            pairs, stuck = filenames.plan_unmark_supplements(launcher.ARTICLES_DIR, selected)
            msg = "\n".join(f"{o}  →  {n}" for o, n in pairs[:12]) + ("\n..." if len(pairs) > 12 else "")
            if stuck:
                msg += (
                    ("\n\n" if pairs else "") + f"{len(stuck)} file(s) keep a supplement word inside the name and must be "
                    "renamed by hand (Open Folder):\n" + "\n".join(f"- {n}" for n in stuck[:8])
                )
            if not pairs:
                QMessageBox.information(self, "Unmark Supplements", msg)
                return
            ans = QMessageBox.question(
                self, "Unmark Supplements",
                f"These file(s) will be read as main articles:\n\n{msg}\n\nRename now?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes,
            )
            if ans == QMessageBox.Yes:
                self._apply_article_renames(pairs, "Supplements Unmarked")
        except Exception as e:
            show_structured_error(self, "Unmark Supplementary Files", e, exc=e, open_logs_cb=self.open_developer_logs_tab)

    def _open_article_row(self, row: int, _col: int) -> None:
        it = self.tbl_articles.item(row, 0)
        if it and it.data(Qt.UserRole):
            _open_local_path(Path(it.data(Qt.UserRole)))

    def _refresh_after_article_change(self) -> None:
        cur = self.stack.currentIndex()
        if cur == PAGE_ARTICLES:
            self.refresh_articles_page()
        elif cur == PAGE_EXTRACTION:
            self.refresh_extract_page()
        elif cur == PAGE_OVERVIEW:
            self.refresh_overview()

    def action_add_input_files(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "Add Articles & Supplementary Files",
            str(Path.home()),
            "Supported Documents (*.pdf *.docx *.doc *.xlsx *.xls *.csv *.txt *.png *.jpg *.jpeg *.tif *.tiff);;All Files (*)",
        )
        if files:
            self._add_article_paths(files)

    def _add_article_paths(self, paths: List[str]) -> None:
        """Copies files into Articles/ under safe names (folders and unsupported types are skipped)."""
        try:
            launcher.ensure_workspace_dirs()
            copied = renamed = skipped = 0
            for f in paths:
                src = Path(f)
                if not src.is_file() or src.suffix.lower() not in launcher.SUPPORTED_ARTICLE_EXTENSIONS:
                    skipped += 1
                    continue
                safe_name = filenames.normalize_filename(src.name)
                dst = launcher.ARTICLES_DIR / safe_name
                if launcher._is_within_dir(dst, launcher.ARTICLES_DIR) and src.resolve() != dst.resolve():
                    shutil.copy2(src, dst)
                    copied += 1
                    renamed += safe_name != src.name
            self._refresh_after_article_change()
            msg = f"Copied {copied} file(s) into Articles/."
            if renamed:
                msg += (f"\n\n{renamed} file name(s) were cleaned up on the way (line breaks, accents and symbols "
                        "replaced) so they work on every system. The original files were not changed.")
            if skipped:
                msg += f"\n\n{skipped} item(s) skipped (folders or unsupported file types)."
            QMessageBox.information(self, "Articles Added", msg)
        except Exception as e:
            show_structured_error(self, "Add Input Articles", e, exc=e, open_logs_cb=self.open_developer_logs_tab)

    def action_normalize_file_names(self) -> None:
        """Preview and rename files in Articles/ to safe ASCII names, keeping the saved progress."""
        try:
            if self.proc and self.proc.state() != QProcess.NotRunning:
                QMessageBox.warning(
                    self, "Extraction Running",
                    "Pause the extraction (Run Extraction step) or wait for it to finish before renaming files.",
                )
                return
            pairs = filenames.plan_renames(launcher.ARTICLES_DIR)
            if not pairs:
                QMessageBox.information(
                    self, "File Names Already Safe",
                    "All files in Articles/ already have safe names. Nothing to rename.",
                )
                return
            dlg, _v, tbl, _b_ok = self._rename_preview_dialog(
                "Clean File Names", (980, 560),
                f"<b>{len(pairs)} file(s)</b> in Articles/ have names with line breaks, spaces, accents or symbols "
                "that can cause problems (Windows, cloud folders, AI uploads). They will be renamed as shown below."
                "<br><br>Extraction progress is kept: files already processed will <b>not</b> be processed again. "
                "Spreadsheets already in Results/ are <b>not</b> changed and keep the old names. "
                "A list of old and new names is saved in the project's logs.",
                f"Rename {len(pairs)} File(s)",
            )
            self._fill_rename_table(tbl, pairs)
            MainWindow._polish_interaction(dlg)
            if dlg.exec() != QDialog.Accepted:
                return
            self._apply_article_renames(pairs, "File Names Cleaned")
        except Exception as e:
            show_structured_error(self, "Normalize File Names", e, exc=e, open_logs_cb=self.open_developer_logs_tab)

    # ==========================================================================
    # PAGE 1: STEP 01 · PROVIDER-AWARE SYSTEM & REQUIREMENTS
    # ==========================================================================

    def _build_requirements_page(self) -> QWidget:
        container = QWidget()
        lay = QVBoxLayout(container)
        lay.setContentsMargins(SPACE["page_x"], SPACE["page_y"], SPACE["page_x"], SPACE["page_y"])
        lay.setSpacing(12)

        _page_header(lay, PAGE_REQUIREMENTS, "Checks that the Python packages for your AI provider and for reading PDF, Word and Excel files are installed.")

        banner_card = _make_card("AccentCard")
        bl = QVBoxLayout(banner_card)
        bl.setContentsMargins(16, 12, 16, 12)
        bl.setSpacing(10)
        self.lbl_req_summary = QLabel("")
        self.lbl_req_summary.setWordWrap(True)
        bl.addWidget(self.lbl_req_summary)

        btn_row = QHBoxLayout()
        btn_recheck = QPushButton("Check Again")
        btn_recheck.clicked.connect(lambda: self.refresh_requirements_page(force=True))
        self.btn_install_reqs = QPushButton("Install Missing Packages")
        self.btn_install_reqs.setObjectName("PrimaryBtn")
        self.btn_install_reqs.clicked.connect(self.action_install_requirements)
        btn_row.addWidget(btn_recheck)
        btn_row.addWidget(self.btn_install_reqs)
        if app_paths.FROZEN:
            # The packaged executable bundles every package: there is nothing to install.
            self.btn_install_reqs.setVisible(False)
        btn_row.addStretch(1)
        bl.addLayout(btn_row)
        lay.addWidget(banner_card)

        self.tbl_reqs = QTableWidget(0, 4)
        self.tbl_reqs.setAlternatingRowColors(True)
        self.tbl_reqs.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tbl_reqs.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tbl_reqs.setHorizontalHeaderLabels(["Component / Package", "Status", "Version", "Purpose"])
        self.tbl_reqs.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.tbl_reqs.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.tbl_reqs.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.tbl_reqs.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        self.tbl_reqs.setMinimumHeight(210)
        lay.addWidget(self.tbl_reqs, 2)

        log_lbl = QLabel("Installer Output Console:")
        log_lbl.setObjectName("Muted")
        lay.addWidget(log_lbl)
        self.req_console = QPlainTextEdit()
        self.req_console.setReadOnly(True)
        self.req_console.setFont(QFont("Monospace", 9))
        self.req_console.setMinimumHeight(110)
        self.req_console.setPlaceholderText("Installer messages appear here.")
        lay.addWidget(self.req_console, 1)
        return _wrap_vertical_scroll(container)

    def refresh_requirements_page(self, force: bool = False, provider_override: Optional[str] = None) -> None:
        if provider_override and provider_override in launcher.PROVIDERS:
            prov = provider_override
        elif hasattr(self, "cmb_prov") and self.cmb_prov.currentData() in launcher.PROVIDERS:
            prov = str(self.cmb_prov.currentData())
        else:
            prov = launcher.load_settings().get("provider", "gemini")
        pname = launcher.PROVIDERS.get(prov, {}).get("name", prov)
        all_ok, items = diagnostics.check_all_requirements(force_refresh=force, provider=prov)

        self.tbl_reqs.setRowCount(0)
        for item in items:
            r = self.tbl_reqs.rowCount()
            self.tbl_reqs.insertRow(r)
            it_name = QTableWidgetItem(item["name"])
            it_stat = QTableWidgetItem(item["status"])
            it_ver = QTableWidgetItem(item["version"])
            it_purp = QTableWidgetItem(item["purpose"])
            it_stat.setForeground(QColor("#34D399") if item["ok"] == "1" else QColor("#F87171"))
            f_bold = it_stat.font()
            f_bold.setBold(True)
            it_stat.setFont(f_bold)
            self.tbl_reqs.setItem(r, 0, it_name)
            self.tbl_reqs.setItem(r, 1, it_stat)
            self.tbl_reqs.setItem(r, 2, it_ver)
            self.tbl_reqs.setItem(r, 3, it_purp)

        if all_ok:
            self.lbl_req_summary.setText(
                f"<span style='color:#34D399;font-weight:700;'>ALL REQUIREMENTS VERIFIED ({pname})</span> — "
                "Python runtime, required packages, and workspace folders are ready."
            )
        else:
            self.lbl_req_summary.setText(
                f"<span style='color:#F87171;font-weight:700;'>ACTION REQUIRED ({pname})</span> — "
                "One or more required packages are missing. Click 'Install Missing Packages'."
            )

    def action_install_requirements(self) -> None:
        if app_paths.FROZEN:
            self.req_console.setPlainText(
                "This packaged version of ALDET already includes every package. "
                "If one is reported missing, download the latest release again."
            )
            return
        if self.pip_proc and self.pip_proc.state() != QProcess.NotRunning:
            return
        self.req_console.clear()
        prov = launcher.load_settings().get("provider", "gemini")
        pkgs = [diagnostics.pip_requirement(dist_name) for dist_name, _, _ in diagnostics.get_packages_for_provider(prov)]
        cmd_args = ["-m", "pip", "install", "--upgrade"] + pkgs

        self.req_console.appendPlainText(f"Running: {sys.executable} {' '.join(cmd_args)}\n")
        self.btn_install_reqs.setEnabled(False)

        self.pip_proc = QProcess(self)
        self.pip_proc.setWorkingDirectory(str(launcher.BASE_DIR))
        self.pip_proc.setProcessChannelMode(QProcess.MergedChannels)
        self.pip_proc.readyReadStandardOutput.connect(self._on_pip_output)
        self.pip_proc.finished.connect(self._on_pip_finished)
        self.pip_proc.start(sys.executable, cmd_args)

    def _on_pip_output(self) -> None:
        if not self.pip_proc:
            return
        txt = bytes(self.pip_proc.readAllStandardOutput()).decode("utf-8", errors="replace")
        self.req_console.moveCursor(QTextCursor.End)
        self.req_console.insertPlainText(txt)
        self.req_console.moveCursor(QTextCursor.End)

    def _on_pip_finished(self, exit_code: int, _status: Any) -> None:
        self.btn_install_reqs.setEnabled(True)
        self.refresh_requirements_page(force=True)
        if exit_code == 0:
            self.req_console.appendPlainText("\n[OK] All required packages installed successfully.")
            QMessageBox.information(self, "Requirements Installed", "All required packages were installed and verified.")
        else:
            out_tail = self.req_console.toPlainText()[-600:]
            show_structured_error(
                self,
                "Install Requirements (pip)",
                f"pip exited with code {exit_code}: {out_tail}",
                open_logs_cb=self.open_developer_logs_tab,
            )

    # ==========================================================================
    # PAGE 2: STEP 02 · AI & API CONFIGURATION (RELIABLE MODEL DROPDOWN)
    # ==========================================================================

    def _build_settings_page(self) -> QWidget:
        container = QWidget()
        lay = QVBoxLayout(container)
        lay.setContentsMargins(SPACE["page_x"], SPACE["page_y"], SPACE["page_x"], SPACE["page_y"])
        lay.setSpacing(12)

        _page_header(lay, PAGE_SETTINGS, "Choose the AI that will read your articles and paste its API key. The key is stored only on this computer (.env).")

        card = _make_card()
        form = QFormLayout(card)
        form.setContentsMargins(20, 18, 20, 18)
        form.setSpacing(12)

        self.cmb_prov = FitComboBox()
        for pk, pv in launcher.PROVIDERS.items():
            self.cmb_prov.addItem(pv["name"], pk)
        self.cmb_prov.currentIndexChanged.connect(self._on_provider_changed)

        # Non-editable QComboBox guarantees clicking anywhere ALWAYS opens the dropdown on any OS!
        self.cmb_model = FitComboBox()
        self.cmb_model.setEditable(False)
        self.cmb_model.currentIndexChanged.connect(self._on_model_combo_changed)

        self.inp_custom_model = QLineEdit()
        self.inp_custom_model.setPlaceholderText("Type exact custom model ID (e.g., claude-sonnet-5-5)")
        self.inp_custom_model.setVisible(False)

        model_box = QVBoxLayout()
        model_box.setSpacing(6)
        model_box.addWidget(self.cmb_model)
        model_box.addWidget(self.inp_custom_model)

        self.inp_baseurl = QLineEdit()
        self.inp_baseurl.setPlaceholderText("http://localhost:11434/v1")

        fb_h = QHBoxLayout()
        self.inp_fallbacks = QLineEdit()
        self.inp_fallbacks.setPlaceholderText("Comma-separated backup model IDs (leave blank to disable)")
        btn_auto_fb = QPushButton("Suggest Free Backups")
        btn_auto_fb.setToolTip("Fill in free models to use automatically when the main model hits its limit.")
        btn_auto_fb.clicked.connect(self.action_fill_free_fallback_chain)
        fb_h.addWidget(self.inp_fallbacks, 1)
        fb_h.addWidget(btn_auto_fb)

        self.cmb_plan = FitComboBox()
        self.cmb_plan.currentIndexChanged.connect(self._on_plan_or_model_changed)

        caps_h = QHBoxLayout()
        self.spn_rpm = QSpinBox()
        self.spn_rpm.setRange(1, 5000)
        self.spn_tpm = QSpinBox()
        self.spn_tpm.setRange(1000, 50000000)
        self.spn_tpm.setSingleStep(10000)
        self.spn_rpd = QSpinBox()
        self.spn_rpd.setRange(1, 1000000)
        caps_h.addWidget(QLabel("RPM:"))
        caps_h.addWidget(self.spn_rpm)
        caps_h.addWidget(QLabel("TPM:"))
        caps_h.addWidget(self.spn_tpm)
        caps_h.addWidget(QLabel("RPD:"))
        caps_h.addWidget(self.spn_rpd)
        caps_h.addStretch(1)

        key_h = QHBoxLayout()
        self.inp_apikey = QLineEdit()
        self.inp_apikey.setEchoMode(QLineEdit.Password)
        self.inp_apikey.setPlaceholderText("Paste your API key here...")
        self.btn_toggle_key = QPushButton("Show")
        self.btn_toggle_key.setCheckable(True)
        self.btn_toggle_key.toggled.connect(self._on_toggle_apikey_visibility)
        btn_get_k = QPushButton("Get a Key")
        btn_get_k.setToolTip("Opens the provider's page where you can create an API key.")
        btn_get_k.clicked.connect(self.action_open_key_url)
        key_h.addWidget(self.inp_apikey, 1)
        key_h.addWidget(self.btn_toggle_key)
        key_h.addWidget(btn_get_k)

        self.lbl_key_status = QLabel("")
        self.lbl_key_status.setWordWrap(True)

        form.addRow("AI Provider:", self.cmb_prov)
        form.addRow("Primary Model:", model_box)
        form.addRow("Custom Base URL:", self.inp_baseurl)
        form.addRow("Fallback Models:", fb_h)
        form.addRow("API Plan Preset:", self.cmb_plan)
        form.addRow("Rate Limits:", caps_h)
        form.addRow("API Key (.env):", key_h)
        form.addRow("", self.lbl_key_status)
        lay.addWidget(card)

        btns_h = QHBoxLayout()
        btn_save_s = QPushButton("Save")
        btn_save_s.clicked.connect(self.action_save_settings)
        self.btn_ping = QPushButton("Test Connection")
        self.btn_ping.setObjectName("PrimaryBtn")
        self.btn_ping.setToolTip("Saves your settings first, then sends one tiny request to check the key and model.")
        self.btn_ping.clicked.connect(self.action_test_connection)
        self.lbl_ping_res = QLabel("")
        self.lbl_ping_res.setWordWrap(True)
        btns_h.addWidget(self.btn_ping)
        btns_h.addWidget(btn_save_s)
        btns_h.addWidget(self.lbl_ping_res, 1)
        lay.addLayout(btns_h)
        lay.addStretch(1)
        return _wrap_vertical_scroll(container)

    def _on_toggle_apikey_visibility(self, checked: bool) -> None:
        self.inp_apikey.setEchoMode(QLineEdit.Normal if checked else QLineEdit.Password)
        self.btn_toggle_key.setText("Hide" if checked else "Show")
        if checked and not self.inp_apikey.text().strip():
            self.lbl_key_status.setText(
                "<span style='color:#FBBF24;font-weight:700;'>API key field is empty — paste your key above and click Save.</span>"
            )

    def _current_model_id_clean(self) -> str:
        data = self.cmb_model.currentData()
        if data == "__custom__":
            return self.inp_custom_model.text().strip()
        return str(data or "").strip()

    def _on_model_combo_changed(self) -> None:
        is_custom = (self.cmb_model.currentData() == "__custom__")
        self.inp_custom_model.setVisible(is_custom)
        self._on_plan_or_model_changed()

    def _on_provider_changed(self) -> None:
        pkey = self.cmb_prov.currentData() or "gemini"
        pinfo = launcher.PROVIDERS[pkey]
        self.cmb_model.blockSignals(True)
        self.cmb_model.clear()
        for mid, desc in pinfo["models"]:
            self.cmb_model.addItem(f"{mid}  —  {desc}", mid)
        self.cmb_model.addItem("Custom model ID (type manually)...", "__custom__")
        self.cmb_model.blockSignals(False)
        self.inp_custom_model.setVisible(False)
        self.inp_custom_model.clear()

        self.inp_baseurl.setEnabled(pkey == "custom")
        self.inp_baseurl.setText(pinfo.get("base_url", ""))

        self.cmb_plan.blockSignals(True)
        self.cmb_plan.clear()
        for pl_k, pl_v in pinfo["plans"].items():
            self.cmb_plan.addItem(pl_v["label"], pl_k)
        self.cmb_plan.addItem("Custom rate limits", "custom")
        self.cmb_plan.blockSignals(False)

        saved_k = launcher.get_saved_api_key(pkey)
        self.inp_apikey.setText(saved_k)
        self.btn_toggle_key.setChecked(False)
        self.inp_apikey.setEchoMode(QLineEdit.Password)
        self.btn_toggle_key.setText("Show")

        self._on_plan_or_model_changed()
        self._refresh_key_badge(pkey)
        self.refresh_requirements_page(force=True, provider_override=pkey)

    def _refresh_key_badge(self, pkey: str) -> None:
        pinfo = launcher.PROVIDERS[pkey]
        has_k = bool(launcher.get_saved_api_key(pkey))
        if has_k:
            self.lbl_key_status.setText(
                f"<span style='color:#34D399;font-weight:700;'>{pinfo['env_key']} is saved in .env (click 'Show' to view or paste a new key to replace it)</span>"
            )
        else:
            self.lbl_key_status.setText(
                f"<span style='color:#FBBF24;font-weight:700;'>No {pinfo['env_key']} saved in .env yet</span>"
            )

    def _on_plan_or_model_changed(self) -> None:
        pkey = self.cmb_prov.currentData() or "gemini"
        pl_k = self.cmb_plan.currentData()
        if not pl_k or pl_k == "custom" or pl_k not in launcher.PROVIDERS[pkey]["plans"]:
            return
        rates_map = launcher.PROVIDERS[pkey]["plans"][pl_k]["rates"]
        mid = self._current_model_id_clean()
        preset = rates_map.get(mid, rates_map["_default"])
        self.spn_rpm.setValue(preset["rpm"])
        self.spn_tpm.setValue(preset["tpm"])
        self.spn_rpd.setValue(preset["rpd"])

    def load_settings_into_form(self) -> None:
        s = launcher.load_settings()
        prov = s["provider"] if s.get("provider") in launcher.PROVIDERS else "gemini"
        pi = self.cmb_prov.findData(prov)
        self.cmb_prov.blockSignals(True)
        self.cmb_prov.setCurrentIndex(max(0, pi))
        self.cmb_prov.blockSignals(False)
        self._on_provider_changed()

        mi = self.cmb_model.findData(s["model"])
        if mi >= 0:
            self.cmb_model.setCurrentIndex(mi)
            self.inp_custom_model.setVisible(False)
        else:
            ci = self.cmb_model.findData("__custom__")
            self.cmb_model.setCurrentIndex(max(0, ci))
            self.inp_custom_model.setVisible(True)
            self.inp_custom_model.setText(s["model"])

        if s.get("base_url"):
            self.inp_baseurl.setText(s["base_url"])
        self.inp_fallbacks.setText(", ".join(s.get("fallback_models", [])))

        pli = self.cmb_plan.findData(s.get("plan", "free"))
        self.cmb_plan.setCurrentIndex(pli if pli >= 0 else self.cmb_plan.count() - 1)
        self.spn_rpm.setValue(int(s.get("rpm", 6)))
        self.spn_tpm.setValue(int(s.get("tpm", 180000)))
        self.spn_rpd.setValue(int(s.get("rpd", 450)))

    def action_fill_free_fallback_chain(self) -> None:
        pkey = self.cmb_prov.currentData() or "gemini"
        chain = launcher.PROVIDERS[pkey].get("free_fallback_chain", [])
        primary = self._current_model_id_clean()
        filtered = [m for m in chain if m != primary]
        if not filtered:
            filtered = [m for m, _ in launcher.PROVIDERS[pkey]["models"] if m != primary]
        self.inp_fallbacks.setText(", ".join(filtered))

    def action_open_key_url(self) -> None:
        pkey = self.cmb_prov.currentData() or "gemini"
        url = launcher.PROVIDERS[pkey].get("key_url", "")
        if url.startswith("http"):
            QDesktopServices.openUrl(QUrl(url))

    def _gather_and_persist_settings(self) -> Optional[Dict[str, Any]]:
        try:
            pkey = self.cmb_prov.currentData() or "gemini"
            mid = self._current_model_id_clean()
            if not mid:
                raise ValueError("Primary Model ID cannot be empty.")
            burl = self.inp_baseurl.text().strip()
            if pkey == "custom" and burl and not aldet_shared.validate_http_url(burl):
                raise ValueError("Custom Base URL must start with http:// or https://")
            fbs = [x.strip() for x in self.inp_fallbacks.text().split(",") if x.strip() and x.strip() != mid]
            pl_k = self.cmb_plan.currentData() or "custom"
            settings = {
                "provider": pkey,
                "model": mid,
                "fallback_models": fbs,
                "base_url": burl if pkey == "custom" else launcher.PROVIDERS[pkey].get("base_url", ""),
                "plan": pl_k,
                "plan_label": self.cmb_plan.currentText(),
                "rpm": self.spn_rpm.value(),
                "tpm": self.spn_tpm.value(),
                "rpd": self.spn_rpd.value(),
            }
            launcher.save_settings(settings)
            entered_k = self.inp_apikey.text().strip()
            if entered_k:
                launcher.save_api_key_to_env(pkey, entered_k)
            self._refresh_key_badge(pkey)
            self._refresh_top_ai_badge()
            self.refresh_requirements_page(force=True, provider_override=pkey)
            self.refresh_overview()
            return settings
        except Exception as e:
            show_structured_error(self, "Save AI Settings", e, exc=e, open_logs_cb=self.open_developer_logs_tab)
            return None

    def action_save_settings(self) -> None:
        s = self._gather_and_persist_settings()
        if s:
            self.lbl_ping_res.setText("<span style='color:#34D399;font-weight:700;'>Settings saved successfully.</span>")

    def action_test_connection(self) -> None:
        s = self._gather_and_persist_settings()
        if not s:
            return
        self.btn_ping.setEnabled(False)
        self.lbl_ping_res.setText("<span style='color:#22D3EE;'>Testing live API connection...</span>")
        self.ping_thread = ApiPingThread(s)
        self.ping_thread.finished_ping.connect(self._on_ping_done)
        self.ping_thread.start()

    def _on_ping_done(self, ok: bool, msg: str, dt: float) -> None:
        self.btn_ping.setEnabled(True)
        self._refresh_top_ai_badge()
        if ok:
            self.lbl_ping_res.setText(f"<span style='color:#34D399;font-weight:700;'>Connection OK ({dt:.1f}s) — {msg}</span>")
        else:
            self.lbl_ping_res.setText("<span style='color:#F87171;font-weight:700;'>Connection test failed.</span>")
            show_structured_error(self, "API Connection Test", msg, open_logs_cb=self.open_developer_logs_tab)

    # ==========================================================================
    # PAGE 3: STEP 03 · PROMPT DESIGNER (ZERO HORIZONTAL OVERFLOW)
    # ==========================================================================

    WIZ_STEPS = ["1 Topic", "2 Columns", "3 Rows · optional", "4 Articles · optional",
                 "5 Rules · optional", "6 Save"]
    WIZ_COLUMNS_STEP = 1
    # Columns of the schema table (column 0 is the row checkbox).
    COL_HEADERS = ["", "Group", "Column name (unit)", "Key", "Type", "Only these values ('; ')",
                   "What the AI should write here", "Required only if"]
    COL_GROUP, COL_NAME, COL_KEY, COL_TYPE, COL_ALLOWED, COL_RULE, COL_REQ = range(1, 8)
    # Shown only with "Show advanced settings": the simple view is just name + instruction.
    COL_ADVANCED = (COL_GROUP, COL_KEY, COL_TYPE, COL_ALLOWED, COL_REQ)

    def _build_wizard_page(self) -> QWidget:
        # No scroll area: the page is laid out to fit the window; text boxes grow and shrink with it.
        container = QWidget()
        lay = QVBoxLayout(container)
        lay.setContentsMargins(SPACE["page_x"], SPACE["page_y"], SPACE["page_x"], SPACE["page_y"])
        lay.setSpacing(8)
        _page_header(
            lay, PAGE_DESIGNER,
            "Answer a few questions in plain words and ALDET writes the instructions (the <i>prompt</i>) for the AI. "
            "<b>Only steps 1 and 2 are needed</b>; the optional steps already have safe defaults. "
            "Every box shows a short example in grey: write your own answer in its place.",
        )

        bar = QHBoxLayout()
        bar.setSpacing(8)
        bar.addWidget(QLabel("Start from:"))
        self.cmb_start_from = FitComboBox()
        self.cmb_start_from.setToolTip(
            "One of your saved prompts or drafts, or a blank form."
        )
        btn_load = QPushButton("Use")
        btn_load.setToolTip("Fill the form with the choice on the left.")
        btn_load.clicked.connect(self.action_wizard_start_from)
        btn_help = QPushButton("How does it work?")
        btn_help.clicked.connect(self._show_designer_help)
        self.lbl_wiz_loaded = QLabel("")
        self.lbl_wiz_loaded.setObjectName("Muted")
        self.lbl_wiz_loaded.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        btn_preview = QPushButton("Preview")
        btn_preview.setToolTip("Show the full prompt text that will be sent to the AI.")
        btn_preview.clicked.connect(self.action_preview_prompt)
        self.btn_wiz_save = QPushButton("Save Prompt")
        self.btn_wiz_save.setObjectName("PrimaryBtn")
        self.btn_wiz_save.setToolTip("Save to Prompts/. You can save at any question; unanswered ones keep sensible defaults.")
        self.btn_wiz_save.clicked.connect(self.action_save_wizard_prompt)
        btn_save_answers = QPushButton("Save Draft")
        btn_save_answers.setToolTip(
            "Not finished yet? Save your answers as a draft and come back later "
            "(reopen it from 'Start from'). The prompt is only built by Save Prompt."
        )
        btn_save_answers.clicked.connect(self.action_save_wizard_answers)
        bar.addWidget(self.cmb_start_from, 2)
        bar.addWidget(btn_load)
        bar.addWidget(btn_help)
        bar.addWidget(self.lbl_wiz_loaded, 1)
        self.lbl_wiz_saved = QLabel("")
        self.lbl_wiz_saved.setTextFormat(Qt.RichText)
        bar.addWidget(self.lbl_wiz_saved)
        bar.addWidget(btn_preview)
        bar.addWidget(btn_save_answers)
        bar.addWidget(self.btn_wiz_save)
        lay.addLayout(bar)

        # Step tabs (one row). They also show where you are, so no separate progress bar.
        pills_grid = QGridLayout()
        pills_grid.setSpacing(4)
        self.step_pills: List[QPushButton] = []
        per_row = len(self.WIZ_STEPS)
        for idx, slbl in enumerate(self.WIZ_STEPS):
            b = QPushButton(slbl)
            b.setObjectName("StepPill")
            b.setCursor(Qt.PointingHandCursor)
            b.setMinimumWidth(0)
            b.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
            b.clicked.connect(lambda checked=False, i=idx: self._goto_wizard_step(i))
            pills_grid.addWidget(b, idx // per_row, idx % per_row)
            self.step_pills.append(b)
        lay.addLayout(pills_grid)

        self.wiz_stack = QStackedWidget()
        lay.addWidget(self.wiz_stack, 1)
        self._populate_wizard_cards()
        for box in (
            self.inp_goal, self.inp_inc, self.inp_exc, self.inp_borderline, self.inp_newrow, self.inp_notnewrow,
            self.inp_special, self.tbl_cols,
        ):
            box.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Ignored)
            box.setMinimumHeight(56)

        # Question navigation: large, high-contrast buttons on both sides, with the position in between.
        nav_h = QHBoxLayout()
        nav_h.setSpacing(12)
        self.btn_wiz_prev = QPushButton("←  Previous Step")
        self.btn_wiz_prev.setObjectName("WizNavBtn")
        self.btn_wiz_prev.setStyleSheet("font-size: 15px;")
        self.btn_wiz_prev.setMinimumSize(220, 42)
        self.btn_wiz_prev.setToolTip("Previous step (Ctrl+PgUp)")
        self.btn_wiz_prev.clicked.connect(lambda: self._goto_wizard_step(max(0, self.wizard_step - 1)))
        self.btn_wiz_next = QPushButton("Next Step  →")
        self.btn_wiz_next.setObjectName("PrimaryBtn")
        self.btn_wiz_next.setStyleSheet("font-size: 15px;")
        self.btn_wiz_next.setMinimumSize(220, 42)
        self.btn_wiz_next.setToolTip("Next step (Ctrl+PgDown)")
        self.btn_wiz_next.clicked.connect(self._on_wizard_next)
        self.lbl_wiz_pos = QLabel("")
        self.lbl_wiz_pos.setObjectName("Muted")
        self.lbl_wiz_pos.setTextFormat(Qt.RichText)
        self.lbl_wiz_pos.setWordWrap(True)
        self.lbl_wiz_pos.setAlignment(Qt.AlignCenter)
        QShortcut(QKeySequence("Ctrl+PgUp"), container).activated.connect(
            lambda: self._goto_wizard_step(max(0, self.wizard_step - 1))
        )
        QShortcut(QKeySequence("Ctrl+PgDown"), container).activated.connect(self._on_wizard_next)
        nav_h.addWidget(self.btn_wiz_prev)
        nav_h.addWidget(self.lbl_wiz_pos, 1)
        nav_h.addWidget(self.btn_wiz_next)
        lay.addLayout(nav_h)

        self._load_cfg_into_wizard_widgets()
        self._goto_wizard_step(0)
        return container

    def _make_step_card(self, step_num: int, title: str, desc: str, examples: List[str], why: str = "",
                        optional: bool = False) -> Tuple[QWidget, QVBoxLayout]:
        card = _make_card()
        cl = QVBoxLayout(card)
        cl.setContentsMargins(18, 12, 18, 12)
        cl.setSpacing(8)

        badge = (
            " &nbsp;<span style='font-size:12px; color:#34D399; font-weight:600;'>OPTIONAL — the defaults work; "
            "skip it with Next Step if you are unsure</span>" if optional else ""
        )
        hdr = QLabel(f"{step_num}. {html_escape(title)}{badge}")
        hdr.setTextFormat(Qt.RichText)
        hdr.setStyleSheet("font-size: 15px; font-weight: 700; color: #22D3EE;")
        hdr.setWordWrap(True)
        d_lbl = QLabel(desc)
        d_lbl.setTextFormat(Qt.RichText)
        d_lbl.setWordWrap(True)
        cl.addWidget(hdr)
        cl.addWidget(d_lbl)
        if why:
            w_lbl = QLabel(f"<b>Why it matters:</b> {html_escape(why)}")
            w_lbl.setObjectName("Muted")
            w_lbl.setTextFormat(Qt.RichText)
            w_lbl.setWordWrap(True)
            cl.addWidget(w_lbl)

        if examples:
            ex_lbl = QLabel("<b>For example:</b><br>" + "<br>".join(f"• {html_escape(e)}" for e in examples))
            ex_lbl.setObjectName("Muted")
            ex_lbl.setTextFormat(Qt.RichText)
            ex_lbl.setWordWrap(True)
            cl.addWidget(ex_lbl)
        return card, cl

    @staticmethod
    def _lines_box(placeholder: str) -> QPlainTextEdit:
        box = QPlainTextEdit()
        box.setPlaceholderText(placeholder)
        return box

    def _populate_wizard_cards(self) -> None:
        # 1 · Topic and goal -----------------------------------------------------------------
        w, l = self._make_step_card(
            1, "What are your articles about?",
            "Describe your research in your own words, as you would to a colleague. Short answers are fine.",
            [],
            why="The AI reads every article with this in mind: it uses your area's vocabulary and "
                "recognizes which data matter for your question.",
        )
        self.inp_field = QLineEdit()
        self.inp_field.setPlaceholderText("e.g. Food Science, Nursing, Economics, Materials Science")
        self.inp_domain = QLineEdit()
        self.inp_domain.setPlaceholderText("e.g. Effect of physical exercise on blood pressure in older adults")
        self.inp_goal = self._lines_box(
            "e.g. Compare how the type, dose and duration of the intervention change the main outcome."
        )
        self.cmb_analysis = FitComboBox()
        for key, (label, _) in prompt_builder.INTENDED_ANALYSIS.items():
            self.cmb_analysis.addItem(label, key)
        self.inp_field.textChanged.connect(self._autofill_file_names)
        self.inp_domain.textChanged.connect(self._autofill_file_names)
        f = QFormLayout()
        f.setSpacing(10)
        f.addRow("Your research area:", self.inp_field)
        f.addRow("Topic of the articles:", self.inp_domain)
        f.addRow("What will you do with the table?", self.cmb_analysis)
        l.addLayout(f)
        l.addWidget(QLabel("What do you want to find out? (one or two sentences)"))
        l.addWidget(self.inp_goal, 1)
        self.wiz_stack.addWidget(_wrap_vertical_scroll(w))

        # 2 · Columns (the heart of the prompt) ---------------------------------------------
        w, l = self._make_step_card(
            2, "What information do you want from each article?",
            "Each line below becomes <b>one column of your Excel table</b>. Write the column name (with the unit in "
            "parentheses) and, in plain words, what the AI should write there. The AI fills only these columns. "
            "<span style='color:#94A3B8;'>Title, authors, year, DOI and IDs are added automatically: no need to list them.</span>",
            ["Temperature (°C)  →  The temperature of the test, as a single number.",
             "Country  →  The country where the data were collected, exactly as written in the article."],
        )
        # Column 0 holds a checkbox per row; the others are the column definition (one schema row).
        self.tbl_cols = QTableWidget(0, len(self.COL_HEADERS))
        self.tbl_cols.setAlternatingRowColors(True)
        self.tbl_cols.setHorizontalHeaderLabels(self.COL_HEADERS)
        for c, tip in (
            (self.COL_NAME, "The column title in Excel. Put the unit in parentheses, e.g. 'Temperature (°C)'."),
            (self.COL_RULE, "In plain words: what the AI should write here, and how (e.g. 'as a single number')."),
            (self.COL_GROUP, "Optional heading that groups related columns (e.g. 'Sample', 'Results')."),
            (self.COL_KEY, "JSON key the AI writes. Filled from the column name (grey) unless you type your own."),
            (self.COL_TYPE, "text, number (decimal) or integer. Number columns accept a single number only: no units, ±, ranges."),
            (self.COL_ALLOWED, "Closed list of values separated by '; '. Empty = free text or number."),
            (self.COL_REQ, "Optional condition checked by ALDET, e.g. 'Design = RCT', 'Comparator != None' or 'Dose filled'."),
        ):
            self.tbl_cols.horizontalHeaderItem(c).setToolTip(tip)
        hh = self.tbl_cols.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.Fixed)
        for c in range(1, len(self.COL_HEADERS)):
            hh.setSectionResizeMode(c, QHeaderView.Interactive)
        hh.setStretchLastSection(True)  # Required if takes the rest; the rule gets a wide fixed share
        for c, width in ((0, 34), (self.COL_GROUP, 120), (self.COL_NAME, 240), (self.COL_KEY, 150),
                         (self.COL_TYPE, 72), (self.COL_ALLOWED, 140), (self.COL_RULE, 360), (self.COL_REQ, 150)):
            self.tbl_cols.setColumnWidth(c, width)
        self.tbl_cols.setSelectionBehavior(QAbstractItemView.SelectRows)
        # Click a selected cell, press F2 or just start typing to edit; Tab moves to the next cell.
        self.tbl_cols.setEditTriggers(
            QAbstractItemView.DoubleClicked | QAbstractItemView.SelectedClicked
            | QAbstractItemView.EditKeyPressed | QAbstractItemView.AnyKeyPressed
        )
        self.tbl_cols.setItemDelegate(ColumnTableDelegate(self.tbl_cols))
        self.tbl_cols.verticalHeader().setDefaultSectionSize(34)
        self.tbl_cols.itemChanged.connect(self._on_col_item_changed)
        for c in self.COL_ADVANCED:
            self.tbl_cols.setColumnHidden(c, True)
        col_btns = QHBoxLayout()
        self.chk_cols_all = QCheckBox("Select all")
        self.chk_cols_all.setToolTip("Check or uncheck every column in the table.")
        self.chk_cols_all.clicked.connect(self._on_select_all_cols)
        b_add_c = QPushButton("+ Add Column")
        b_add_c.clicked.connect(self._add_blank_col_row)
        self.btn_rem_cols = QPushButton("Remove Checked")
        self.btn_rem_cols.setToolTip("Removes the checked columns (or, if none is checked, the selected rows).")
        self.btn_rem_cols.clicked.connect(self._remove_selected_col_rows)
        b_add_c.setObjectName("PrimaryBtn")
        self.chk_cols_advanced = QCheckBox("Show advanced settings")
        self.chk_cols_advanced.setToolTip(
            "Also show Group, Key, Type (text / number), a closed list of allowed values and "
            "'Required only if' conditions. ALDET checks them after every answer."
        )
        self.chk_cols_advanced.toggled.connect(self._on_cols_advanced_toggled)
        self.lbl_cols_count = QLabel("")
        self.lbl_cols_count.setObjectName("Muted")
        self.lbl_cols_count.setTextFormat(Qt.RichText)
        self.lbl_cols_count.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        col_btns.addWidget(b_add_c)
        col_btns.addWidget(self.btn_rem_cols)
        col_btns.addWidget(self.chk_cols_all)
        col_btns.addStretch(1)
        col_btns.addWidget(self.chk_cols_advanced)
        l.addLayout(col_btns)
        l.addWidget(self.tbl_cols, 1)
        l.addWidget(self.lbl_cols_count)
        self.wiz_stack.addWidget(w)  # no scroll wrapper: the table scrolls itself and takes all the height

        # 3 · Records ------------------------------------------------------------------------
        w, l = self._make_step_card(
            3, "What does one row of your table represent?",
            "One article often reports several samples, groups or conditions. Tell the AI when to write a separate row.",
            ["Drug trial: one row = one patient group (a new row for each dose).",
             "Lab study: one row = one tested sample (a new row when the recipe or test conditions change).",
             "Survey study: one row = one article (one summary row)."],
            why="Mixing several samples in one row, or splitting repeated measurements into many rows, "
                "are the most common extraction errors.",
            optional=True,
        )
        self.inp_unit = QLineEdit()
        self.inp_unit.setPlaceholderText("e.g. patient group, tested sample, interview participant, policy case")
        self.inp_prefix = QLineEdit()
        self.inp_prefix.setPlaceholderText("REC")
        self.inp_prefix.setMaximumWidth(160)
        self.cmb_arm_split = FitComboBox()
        self.cmb_arm_split.addItem("One row for EVERY group, dose & condition (Recommended)", "disaggregate_all")
        self.cmb_arm_split.addItem("Only primary groups + controls", "primary_and_control")
        self.cmb_arm_split.addItem("One summary row per article", "study_level_summary")
        self.inp_newrow = self._lines_box(
            "e.g. the dose, the material or the patient group changes. Empty = a general rule that fits any study."
        )
        self.inp_notnewrow = self._lines_box(
            "e.g. the same sample measured at several times; replicates. Empty = a general rule that fits any study."
        )
        self.inp_special = self._lines_box(
            "One rule per line, e.g. Keep control groups as their own rows. "
            "Empty = general rules (controls, null results, missing data)."
        )
        f = QFormLayout()
        f.setSpacing(8)
        f.addRow("One row = one:", self.inp_unit)
        f.addRow("Articles with several groups:", self.cmb_arm_split)
        f.addRow("Row ID prefix (2–5 letters):", self.inp_prefix)
        l.addLayout(f)
        for label, box in (("Start a new row when this changes:", self.inp_newrow),
                           ("Do NOT start a new row for:", self.inp_notnewrow),
                           ("Special cases (one per line):", self.inp_special)):
            l.addWidget(QLabel(label))
            l.addWidget(box, 1)
        self.wiz_stack.addWidget(_wrap_vertical_scroll(w))

        # 4 · Screening ----------------------------------------------------------------------
        w, l = self._make_step_card(
            4, "Which articles count for your review?",
            "Articles that do not fit are skipped and listed in the <b>Screening</b> sheet, so you can check them. "
            "Leave a box empty to keep the default shown in grey.",
            ["Include: original studies that measure the outcome you are studying.",
             "Skip: review articles, editorials, conference abstracts.",
             "Borderline: only a subgroup matches your topic -> include, extract that subgroup only"],
            optional=True,
        )
        self.inp_inc = self._lines_box("Default if empty: primary studies reporting original findings on the topic.")
        self.inp_exc = self._lines_box("Default if empty: reviews without original data, editorials, and off-topic studies.")
        self.inp_borderline = self._lines_box("e.g. Only the abstract is available -> Out of scope")
        for label, box in (("Include articles that:", self.inp_inc), ("Skip articles that:", self.inp_exc),
                           ("Doubtful cases, one per line as 'case -> decision':", self.inp_borderline)):
            l.addWidget(QLabel(label))
            l.addWidget(box, 1)
        self.wiz_stack.addWidget(_wrap_vertical_scroll(w))

        # 5 · Rules --------------------------------------------------------------------------
        w, l = self._make_step_card(
            5, "Rules of your field",
            "Choose how careful the AI must be. The other rules are for when a pilot run shows a recurring "
            "mistake: write one rule per line, in plain words.",
            [],
            why="Telling the AI what it must never assume, and which look-alike measurements it must never mix, "
                "removes the errors AI models make most often.",
            optional=True,
        )
        self.cmb_rigor = FitComboBox()
        self.cmb_rigor.addItem("Strict literal only — zero inference (Recommended)", "strict_literal")
        self.cmb_rigor.addItem("Allow exact calculations (formula noted)", "deterministic_math")
        self.cmb_rigor.addItem("Anchored qualitative synthesis (each tied to a verbatim quote)", "qualitative_synthesis")
        self.inp_assumptions = self._lines_box(
            "e.g. Never assume 'room temperature' means 25 °C. Empty = general rules (no unstated defaults, "
            "no outside knowledge)."
        )
        self.inp_confusable = self._lines_box("Measurement A vs. measurement B (e.g. baseline value vs. follow-up value)")
        self.inp_domain_rules = self._lines_box(
            "e.g. Treatment failure = relapse or death within 12 months; loss to follow-up is not failure."
        )
        self.inp_pitfalls = self._lines_box(
            "Traps specific to your field, e.g. Never mix values per person with values per household. "
            "Empty = general rules (no cited results, no merged groups)."
        )
        self.inp_fewshot = self._lines_box(
            "Optional worked example: a tricky source sentence and the exact values you expect."
        )
        self.tbl_derived = QTableWidget(0, 2)
        self.tbl_derived.setAlternatingRowColors(True)
        self.tbl_derived.setHorizontalHeaderLabels(["Derived column", "Decision rule (values, conditions, null cases)"])
        self.tbl_derived.horizontalHeader().setSectionResizeMode(0, QHeaderView.Interactive)
        self.tbl_derived.setColumnWidth(0, 220)
        self.tbl_derived.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.tbl_derived.setSelectionBehavior(QAbstractItemView.SelectRows)
        d_btns = QHBoxLayout()
        b_add_d = QPushButton("+ Add Derived Column")
        b_add_d.clicked.connect(lambda: self._add_table_row(self.tbl_derived, ["", ""]))
        b_rem_d = QPushButton("Remove Selected")
        b_rem_d.clicked.connect(lambda: self._remove_selected_rows(self.tbl_derived))
        d_btns.addWidget(b_add_d)
        d_btns.addWidget(b_rem_d)
        d_btns.addStretch(1)
        f = QFormLayout()
        f.addRow("How careful should the AI be?", self.cmb_rigor)
        l.addLayout(f)
        more, ml = self._collapsible(l, "More rules (for experienced users, or after a pilot run)")
        for label, box in (
            ("Never assume (e.g. 'room temperature' does not mean 25 °C):", self.inp_assumptions),
            ("Measurements that must never be mixed up:", self.inp_confusable),
            ("Definitions of your field (e.g. what counts as a failure):", self.inp_domain_rules),
            ("Other common mistakes to avoid:", self.inp_pitfalls),
        ):
            ml.addWidget(QLabel(label))
            ml.addWidget(box)
        ml.addWidget(QLabel("Columns calculated from other columns, with a fixed rule:"))
        ml.addLayout(d_btns)
        ml.addWidget(self.tbl_derived)
        ml.addWidget(QLabel("A worked example (a tricky sentence and the values you expect):"))
        ml.addWidget(self.inp_fewshot)
        for box in (self.inp_assumptions, self.inp_confusable, self.inp_domain_rules, self.inp_pitfalls, self.inp_fewshot):
            box.setMinimumHeight(74)
            box.setMaximumHeight(120)
        self.tbl_derived.setMinimumHeight(110)
        self.tbl_derived.setMaximumHeight(180)
        l.addStretch(1)
        self.wiz_stack.addWidget(_wrap_vertical_scroll(w))

        # 6 · Options and save ---------------------------------------------------------------
        w, l = self._make_step_card(
            6, "Name your files and save",
            "Give the Excel table and the prompt a name, then click <b>Save Prompt</b>. "
            "The other options already have safe defaults.",
            [],
        )
        self.chk_units = QCheckBox("Convert units automatically when the conversion is exact (e.g. h → days)")
        self.chk_figs = QCheckBox("Read numbers printed on figures and diagrams")
        self.chk_charts = QCheckBox("Estimate values from plotted charts (noted for human review)")
        self.cmb_vocab = FitComboBox()
        self.cmb_vocab.addItem("Standardize synonyms into one label", "controlled_synonyms")
        self.cmb_vocab.addItem("Keep each paper's exact terms", "verbatim_terms")
        self.cmb_dispersion = FitComboBox()
        self.cmb_dispersion.addItem("Value + typed dispersion columns (SD / SE / 95% CI / IQR)", "explicit_typed")
        self.cmb_dispersion.addItem("Value only; spread noted in Notes", "point_only")
        self.cmb_supp = FitComboBox()
        self.cmb_supp.addItem("Read main text + supplements together (prefer exact tables)", "cross_check_prefer_tables")
        self.cmb_supp.addItem("Main article first; supplements only to fill gaps", "main_primary_supp_fill")
        self.cmb_conflict = FitComboBox()
        self.cmb_conflict.addItem("Flag as conflict (null + note in Pending_Issues)", "flag_never_guess")
        self.cmb_conflict.addItem("Prefer the Results table; note the discrepancy", "prefer_results_table")
        # The fields hold only the name; the extension is fixed and shown beside them.
        self.inp_xlsx_name = QLineEdit()
        self.inp_docx_name = QLineEdit()
        f = QFormLayout()
        f.setSpacing(10)
        for label, field, ext in (
            ("Excel file (in Results/):", self.inp_xlsx_name, ".xlsx"),
            ("Prompt file (in Prompts/):", self.inp_docx_name, ".md"),
        ):
            field.setPlaceholderText("File name, without extension")
            row = QHBoxLayout()
            row.setSpacing(6)
            row.addWidget(field, 1)
            suffix = QLabel(ext)
            suffix.setObjectName("Muted")
            suffix.setToolTip("The file type is fixed.")
            suffix.setFixedWidth(suffix.fontMetrics().horizontalAdvance(".xlsx.") + 4)
            row.addWidget(suffix)
            f.addRow(label, row)
        l.addLayout(f)
        btn_save_here = QPushButton("Save Prompt")
        btn_save_here.setObjectName("PrimaryBtn")
        btn_save_here.setStyleSheet("font-size: 15px;")
        btn_save_here.setMinimumSize(220, 42)
        btn_save_here.setToolTip("Builds the prompt and the extraction program, and saves them in Prompts/.")
        btn_save_here.clicked.connect(lambda: self.action_save_wizard_prompt())
        save_row = QHBoxLayout()
        save_row.addWidget(btn_save_here)
        save_row.addStretch(1)
        l.addLayout(save_row)
        adv, al = self._collapsible(l, "Advanced options (optional)")
        for cb in (self.chk_units, self.chk_figs, self.chk_charts):
            al.addWidget(cb)
        f2 = QFormLayout()
        f2.setSpacing(10)
        f2.addRow("Different words for the same thing:", self.cmb_vocab)
        f2.addRow("Values with ± (spread):", self.cmb_dispersion)
        f2.addRow("Supplementary files:", self.cmb_supp)
        f2.addRow("When the article contradicts itself:", self.cmb_conflict)
        al.addLayout(f2)
        nxt = QLabel(
            "<b style='color:#FBBF24;'>After saving — the best way to get good results:</b><br>"
            "<b>1.</b> Run a small test (pilot) on 5–10 articles first.<br>"
            "<b>2.</b> Check the results in step 08 (Audit sheet and <b>Column Accuracy</b>).<br>"
            "<b>3.</b> Come back here, make the instructions of the weakest columns clearer, and save again."
        )
        nxt.setTextFormat(Qt.RichText)
        nxt.setWordWrap(True)
        nxt.setStyleSheet("background-color: #1E293B; border: 1px solid #334155; border-radius: 8px; padding: 10px;")
        l.addWidget(nxt)
        l.addStretch(1)
        self.wiz_stack.addWidget(_wrap_vertical_scroll(w))

    @staticmethod
    def _collapsible(parent: QVBoxLayout, title: str) -> Tuple[QWidget, QVBoxLayout]:
        """A section folded away by default: a button that shows or hides the widgets put in its layout."""
        btn = QPushButton(f"▸  {title}")
        btn.setCheckable(True)
        btn.setStyleSheet("text-align: left;")
        body = QWidget()
        body_l = QVBoxLayout(body)
        body_l.setContentsMargins(12, 4, 0, 4)
        body_l.setSpacing(8)
        body.setVisible(False)

        def _toggle(on: bool) -> None:
            body.setVisible(on)
            btn.setText(f"{'▾' if on else '▸'}  {title}")

        btn.toggled.connect(_toggle)
        parent.addWidget(btn)
        parent.addWidget(body)
        return body, body_l

    def _show_designer_help(self) -> None:
        QMessageBox.information(
            self, "How the Prompt Designer Works",
            "The Prompt Designer writes, for you, the instructions the AI follows to read your articles "
            "and fill an Excel table.\n\n"
            "1. Topic — say what your articles are about and what you want to find out.\n"
            "2. Columns — list the information you want. Each line becomes one column of the Excel table.\n"
            "3–5. Optional — fine-tune rows, which articles count and the rules of your field. "
            "The defaults are safe; skip them if unsure.\n"
            "6. Name the files and click Save Prompt.\n\n"
            "Tips\n"
            "• Each box shows a grey example; empty optional boxes keep a safe default.\n"
            "• To change a prompt you saved, pick it in 'Start from' and click Use.\n"
            "• Not finished? 'Save Draft' keeps your answers for later.\n"
            "• 'Preview' shows the full text the AI will receive.\n"
            "• Test on a few articles first, check the results, then improve the columns with errors.",
        )

    def _on_cols_advanced_toggled(self, on: bool) -> None:
        for c in self.COL_ADVANCED:
            self.tbl_cols.setColumnHidden(c, not on)
        self._sync_col_checks()

    def _cols_with_advanced_settings(self) -> int:
        n = 0
        for r in range(self.tbl_cols.rowCount()):
            cell = lambda c: (self.tbl_cols.item(r, c).text() if self.tbl_cols.item(r, c) else "").strip()
            if cell(self.COL_ALLOWED) or cell(self.COL_REQ) or cell(self.COL_TYPE) not in ("", "text"):
                n += 1
        return n

    @staticmethod
    def _strip_ext(name: str, ext: str) -> str:
        name = str(name or "").strip()
        return name[: -len(ext)] if name.lower().endswith(ext) else name

    @staticmethod
    def _add_table_row(tbl: QTableWidget, values: List[str]) -> None:
        r = tbl.rowCount()
        tbl.insertRow(r)
        for c, v in enumerate(values):
            it = QTableWidgetItem(str(v))
            it.setToolTip(str(v))
            tbl.setItem(r, c, it)

    @staticmethod
    def _remove_selected_rows(tbl: QTableWidget) -> None:
        for r in sorted({idx.row() for idx in tbl.selectedIndexes()}, reverse=True):
            tbl.removeRow(r)

    @staticmethod
    def _table_values(tbl: QTableWidget) -> List[List[str]]:
        rows: List[List[str]] = []
        for r in range(tbl.rowCount()):
            rows.append([(tbl.item(r, c).text() if tbl.item(r, c) else "").strip() for c in range(tbl.columnCount())])
        return rows

    def _add_col_row(self, name: str, desc: str, group: str = "", ctype: str = "text",
                     allowed: str = "", required_if: str = "", key: str = "") -> None:
        """Appends one schema row. An empty or derived key stays automatic (grey) and follows the name."""
        tbl = self.tbl_cols
        tbl.blockSignals(True)
        self._add_table_row(tbl, ["", group, name, "", ctype or "text", allowed, desc, required_if])
        r = tbl.rowCount() - 1
        check = QTableWidgetItem()
        check.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
        check.setCheckState(Qt.Unchecked)
        check.setToolTip("Check to select this column.")
        tbl.setItem(r, 0, check)
        auto = not key or key == prompt_builder.column_key(name)
        self._set_key_cell(r, key, auto)
        tbl.blockSignals(False)
        self._sync_col_checks()

    def _set_key_cell(self, row: int, key: str, auto: bool) -> None:
        """Key cell: automatic keys are grey and recomputed from the column name; typed keys are kept."""
        tbl = self.tbl_cols
        name_item = tbl.item(row, self.COL_NAME)
        name = name_item.text().strip() if name_item else ""
        it = tbl.item(row, self.COL_KEY)
        if it is None:
            it = QTableWidgetItem()
            tbl.setItem(row, self.COL_KEY, it)
        was = tbl.signalsBlocked()
        tbl.blockSignals(True)
        it.setText(prompt_builder.column_key(name) if auto and name else ("" if auto else key))
        it.setData(Qt.UserRole, "auto" if auto else "manual")
        it.setForeground(QColor(COLORS["text_disabled"]) if auto else QColor(COLORS["text"]))
        it.setToolTip("Automatic key (from the column name). Type to set your own." if auto else "Your own key.")
        tbl.blockSignals(was)

    def _add_blank_col_row(self) -> None:
        """Adds an empty row and puts the cursor in its name cell. Empty group and rule fall back to
        the defaults when the prompt is built."""
        tbl = self.tbl_cols
        self._add_col_row("", "", "", "text")
        r = tbl.rowCount() - 1
        tbl.scrollToBottom()
        tbl.setCurrentCell(r, self.COL_NAME)
        tbl.setFocus()
        tbl.editItem(tbl.item(r, self.COL_NAME))

    def _checked_col_rows(self) -> List[int]:
        return [
            r for r in range(self.tbl_cols.rowCount())
            if self.tbl_cols.item(r, 0) and self.tbl_cols.item(r, 0).checkState() == Qt.Checked
        ]

    def _sync_col_checks(self) -> None:
        """Keeps 'Select all' and the remove button in step with the row checkboxes."""
        total = self.tbl_cols.rowCount()
        n = len(self._checked_col_rows())
        self.chk_cols_all.blockSignals(True)
        self.chk_cols_all.setTristate(0 < n < total)
        self.chk_cols_all.setCheckState(
            Qt.Checked if total and n == total else (Qt.PartiallyChecked if n else Qt.Unchecked)
        )
        self.chk_cols_all.blockSignals(False)
        self.chk_cols_all.setEnabled(total > 0)
        self.btn_rem_cols.setText(f"Remove Checked ({n})" if n else "Remove Checked")
        if hasattr(self, "lbl_cols_count"):
            txt = (f"{total} column(s) · click a cell and type to edit" if total else
                   "<span style='color:#FBBF24;'>No columns yet.</span> Click <b>+ Add Column</b> and write your "
                   "first one, like the examples above.")
            adv = self._cols_with_advanced_settings()
            if adv and hasattr(self, "chk_cols_advanced") and not self.chk_cols_advanced.isChecked():
                txt += f" · <span style='color:#FBBF24;'>{adv} with advanced settings (hidden)</span>"
            self.lbl_cols_count.setText(txt)

    def _on_col_item_changed(self, item: QTableWidgetItem) -> None:
        if item.column() == 0:
            self._sync_col_checks()
        elif item.column() == self.COL_NAME:
            key_item = self.tbl_cols.item(item.row(), self.COL_KEY)
            if key_item is None or str(key_item.data(Qt.UserRole) or "auto") == "auto":
                self._set_key_cell(item.row(), "", True)
        elif item.column() == self.COL_KEY and str(item.data(Qt.UserRole) or "") != "":
            typed = re.sub(r"[^0-9A-Za-z_]+", "_", item.text().strip()).strip("_")
            self._set_key_cell(item.row(), typed, not typed)

    def _col_rows(self) -> List[List[str]]:
        """[name, rule, group, type, allowed, required_if, key] for every named row (key '' = automatic)."""
        cols: List[List[str]] = []
        for r in range(self.tbl_cols.rowCount()):
            cell = lambda c: (self.tbl_cols.item(r, c).text() if self.tbl_cols.item(r, c) else "").strip()
            name = cell(self.COL_NAME)
            if not name:
                continue
            key_item = self.tbl_cols.item(r, self.COL_KEY)
            key = "" if key_item is None or str(key_item.data(Qt.UserRole) or "auto") == "auto" else cell(self.COL_KEY)
            cols.append([name, cell(self.COL_RULE) or "Extract strictly as reported.",
                         cell(self.COL_GROUP) or prompt_builder.DEFAULT_GROUP, cell(self.COL_TYPE) or "text",
                         cell(self.COL_ALLOWED), cell(self.COL_REQ), key])
        return cols

    def _on_select_all_cols(self) -> None:
        # A click on a partly checked box selects everything; otherwise it toggles.
        state = Qt.Unchecked if len(self._checked_col_rows()) == self.tbl_cols.rowCount() else Qt.Checked
        self.tbl_cols.blockSignals(True)
        for r in range(self.tbl_cols.rowCount()):
            it = self.tbl_cols.item(r, 0)
            if it:
                it.setCheckState(state)
        self.tbl_cols.blockSignals(False)
        self._sync_col_checks()

    def _remove_selected_col_rows(self) -> None:
        rows = self._checked_col_rows()
        if rows:
            for r in reversed(rows):
                self.tbl_cols.removeRow(r)
        else:
            self._remove_selected_rows(self.tbl_cols)
        self._sync_col_checks()

    def _goto_wizard_step(self, idx: int) -> None:
        last = len(self.WIZ_STEPS) - 1
        self.wizard_step = idx
        self.wiz_stack.setCurrentIndex(idx)
        self.btn_wiz_prev.setEnabled(idx > 0)
        self.btn_wiz_next.setEnabled(idx < last)  # saving lives only in the top bar
        if idx == last:
            self.lbl_wiz_pos.setText("<b style='color:#FBBF24;'>Last step.</b> Click <b>Save Prompt</b> to finish.")
        else:
            self.lbl_wiz_pos.setText(f"Step {idx + 1} of {len(self.WIZ_STEPS)} · {self.WIZ_STEPS[idx].split(' ', 1)[1]}")
        self.btn_wiz_save.setProperty("attention", "true" if idx == last else "false")
        self.btn_wiz_save.style().unpolish(self.btn_wiz_save)
        self.btn_wiz_save.style().polish(self.btn_wiz_save)
        if idx == last:
            self._autofill_file_names()
        for i, b in enumerate(self.step_pills):
            b.setProperty("active", "true" if i == idx else "false")
            b.style().unpolish(b)
            b.style().polish(b)

    # Names that only stand in for a real one: the topic-based names replace them.
    _PLACEHOLDER_XLSX = ("", "Extracted_Research_Database")
    _PLACEHOLDER_PROMPT = ("", "prompt_data_extraction_custom")

    def _autofill_file_names(self) -> None:
        """Names the Excel table and the prompt after the topic (step 1) while the researcher has not
        typed names of their own. A loaded prompt keeps its names, so its progress and files stay linked."""
        slug = filenames.topic_slug(self.inp_domain.text()) or filenames.topic_slug(self.inp_field.text())
        if not slug:
            return
        for field, placeholders, name in (
            (self.inp_xlsx_name, self._PLACEHOLDER_XLSX, f"{slug}_Database"),
            (self.inp_docx_name, self._PLACEHOLDER_PROMPT, f"{slug}_Prompt"),
        ):
            cur = field.text().strip()
            if cur in placeholders or cur == str(field.property("autoName") or ""):
                field.setText(name)
                field.setProperty("autoName", name)

    def _wizard_signature(self) -> str:
        try:
            cfg, fname = self._collect_cfg_from_wizard_widgets()
        except Exception:
            return ""
        cfg.pop("date", None)
        return json.dumps([cfg, fname], sort_keys=True, ensure_ascii=False)

    def _wizard_is_dirty(self) -> bool:
        return bool(self._wiz_saved_sig) and self._wizard_signature() != self._wiz_saved_sig

    def _refresh_wizard_save_status(self) -> None:
        if self._wizard_is_dirty():
            self.lbl_wiz_saved.setText("<span style='color:#FBBF24;font-weight:700;'>● Unsaved changes</span>")
            self.lbl_wiz_saved.setToolTip("Your answers are not saved yet. Click Save Prompt.")
        elif self._wiz_saved_name:
            self.lbl_wiz_saved.setText("<span style='color:#34D399;font-weight:700;'>✓ Saved</span>")
            self.lbl_wiz_saved.setToolTip(f"Saved as Prompts/{self._wiz_saved_name}")
        else:
            self.lbl_wiz_saved.setText("")
            self.lbl_wiz_saved.setToolTip("")

    def _confirm_leave_unsaved(self, what: str, save_cb: Any) -> bool:
        """Asks before leaving a page with unsaved work. Returns True when leaving is fine."""
        box = QMessageBox(self)
        box.setWindowTitle("Unsaved Changes")
        box.setIcon(QMessageBox.Warning)
        box.setText(f"{what} has unsaved changes.")
        box.setInformativeText("Save them before you continue? If you leave without saving, the changes are lost.")
        b_save = box.addButton("Save and Continue", QMessageBox.AcceptRole)
        b_leave = box.addButton("Leave Without Saving", QMessageBox.DestructiveRole)
        box.addButton("Stay Here", QMessageBox.RejectRole)
        box.setDefaultButton(b_save)
        box.exec()
        clicked = box.clickedButton()
        if clicked == b_save:
            return bool(save_cb())
        return clicked == b_leave

    def _on_wizard_next(self) -> None:
        if self.wizard_step < len(self.WIZ_STEPS) - 1:
            self._goto_wizard_step(self.wizard_step + 1)

    def refresh_wizard_prompt_selector(self) -> None:
        cur = self.cmb_start_from.currentData()
        self.cmb_start_from.blockSignals(True)
        self.cmb_start_from.clear()
        listed = set()
        for p, _, ed in launcher.find_existing_prompts():
            cfg_p = p.with_suffix(".config.json")
            if cfg_p.exists():
                listed.add(cfg_p.resolve())
                self.cmb_start_from.addItem(f"My prompt: {p.name}  ({ed})", ("saved", str(cfg_p)))
        # Answers saved without building a prompt (see action_save_wizard_answers).
        if launcher.PROMPTS_DIR.exists():
            answers = [c for c in launcher.PROMPTS_DIR.glob("*.config.json") if c.resolve() not in listed]
            for cfg_p in sorted(answers, key=lambda c: c.stat().st_mtime, reverse=True):
                ed = datetime.datetime.fromtimestamp(cfg_p.stat().st_mtime).strftime("%d/%m/%Y %H:%M")
                name = cfg_p.name[: -len(".config.json")]
                self.cmb_start_from.addItem(f"My answers (no prompt yet): {name}  ({ed})", ("saved", str(cfg_p)))
        self.cmb_start_from.addItem("Blank form", ("blank", ""))
        if cur is not None:
            i = self.cmb_start_from.findData(cur)
            if i >= 0:
                self.cmb_start_from.setCurrentIndex(i)
        self.cmb_start_from.blockSignals(False)

    def action_wizard_start_from(self) -> None:
        data = self.cmb_start_from.currentData()
        if not data:
            return
        kind, value = data
        try:
            if kind == "saved":
                cfg_p = Path(value)
                cfg = prompt_builder.get_default_config()
                cfg.update(json.loads(cfg_p.read_text(encoding="utf-8")))
                self.wizard_cfg = cfg
                self.wizard_filename = cfg_p.with_suffix("").with_suffix(".md").name
                self._load_cfg_into_wizard_widgets()
                self.lbl_wiz_loaded.setText(f"Loaded {self.wizard_filename} — saving updates it.")
            else:
                self.wizard_cfg = prompt_builder.get_default_config()
                self.wizard_filename = "prompt_data_extraction_custom.md"
                self._load_cfg_into_wizard_widgets()
                self.lbl_wiz_loaded.setText("Blank form.")
            # A saved prompt already answers the topic: open it on its columns.
            self._goto_wizard_step(0 if kind == "blank" else self.WIZ_COLUMNS_STEP)
        except Exception as e:
            show_structured_error(self, "Load Prompt", e, exc=e, open_logs_cb=self.open_developer_logs_tab)

    def _set_combo_by_data(self, cmb: QComboBox, val: str) -> None:
        idx = cmb.findData(val)
        if idx >= 0:
            cmb.setCurrentIndex(idx)

    @staticmethod
    def _as_lines(value: Any) -> str:
        if isinstance(value, str):
            return value
        return "\n".join(str(v) for v in (value or []))

    @staticmethod
    def _from_lines(box: QPlainTextEdit) -> List[str]:
        return [ln.strip().lstrip("•-").strip() for ln in box.toPlainText().splitlines() if ln.strip().lstrip("•-").strip()]

    def _load_cfg_into_wizard_widgets(self) -> None:
        cfg = self.wizard_cfg
        base = prompt_builder.get_default_config()

        def _own(key: str) -> str:
            # Defaults stay out of the boxes (empty boxes keep them), so the researcher never has to delete them first.
            val = str(cfg.get(key, "") or "")
            return "" if val.strip() == str(base.get(key, "")).strip() else val

        def _own_lines(key: str) -> str:
            val = [str(v).strip() for v in (cfg.get(key) or [])] if not isinstance(cfg.get(key), str) else [cfg[key]]
            return "" if val == [str(v).strip() for v in base.get(key, [])] else self._as_lines(val)

        self.inp_field.setText(_own("research_field"))
        self.inp_domain.setText(_own("research_domain"))
        self.inp_goal.setPlainText(_own("research_goal"))
        self._set_combo_by_data(self.cmb_analysis, cfg.get("intended_analysis", "descriptive_mapping"))
        self.inp_inc.setPlainText(_own("inclusion_criteria"))
        self.inp_exc.setPlainText(_own("exclusion_criteria"))
        self.inp_borderline.setPlainText(self._as_lines(cfg.get("borderline_cases", [])))

        self.inp_unit.setText(_own("unit_of_observation"))
        self.inp_prefix.setText(_own("record_id_prefix"))
        self._set_combo_by_data(self.cmb_arm_split, cfg.get("arm_splitting_policy", "disaggregate_all"))
        self.inp_newrow.setPlainText(_own("new_row_triggers"))
        self.inp_notnewrow.setPlainText(_own("not_new_row"))
        self.inp_special.setPlainText(_own_lines("special_cases"))

        self.tbl_cols.setRowCount(0)
        for col in prompt_builder.get_schema_columns(cfg):
            self._add_col_row(col["header"], col["rule"], col["group"] or prompt_builder.DEFAULT_GROUP,
                              col["type"], col["allowed"], col["required_if"], col["key"])
        self._sync_col_checks()

        self.inp_confusable.setPlainText(self._as_lines(cfg.get("confusable_measurements", [])))
        self.inp_domain_rules.setPlainText(self._as_lines(cfg.get("domain_rules", [])))

        self.tbl_derived.setRowCount(0)
        for dname, drule in prompt_builder._get_derived_outcomes(cfg):
            self._add_table_row(self.tbl_derived, [dname, drule])

        self._set_combo_by_data(self.cmb_rigor, cfg.get("extraction_rigor", "strict_literal"))
        self.inp_assumptions.setPlainText(_own_lines("forbidden_assumptions"))

        self.chk_units.setChecked(bool(cfg.get("auto_convert_units", True)))
        self._set_combo_by_data(self.cmb_vocab, cfg.get("vocabulary_normalization", "controlled_synonyms"))
        self._set_combo_by_data(self.cmb_dispersion, cfg.get("dispersion_handling", "explicit_typed"))

        self.chk_figs.setChecked(bool(cfg.get("extract_from_figures", True)))
        self.chk_charts.setChecked(bool(cfg.get("extract_from_charts", False)))
        self._set_combo_by_data(self.cmb_supp, cfg.get("supplement_priority", "cross_check_prefer_tables"))
        self._set_combo_by_data(self.cmb_conflict, cfg.get("conflict_resolution", "flag_never_guess"))

        self.inp_pitfalls.setPlainText(_own_lines("custom_pitfalls"))
        self.inp_fewshot.setPlainText(cfg.get("few_shot_example", ""))

        self.inp_xlsx_name.setText(self._strip_ext(cfg.get("excel_filename", "Extracted_Research_Database.xlsx"), ".xlsx"))
        self.inp_docx_name.setText(self._strip_ext(self._strip_ext(self.wizard_filename, ".docx"), ".md"))
        for field in (self.inp_xlsx_name, self.inp_docx_name):
            field.setProperty("autoName", "")
        self._autofill_file_names()  # only replaces placeholder names (blank form or draft)
        self._wiz_saved_sig = self._wizard_signature()

    def _collect_cfg_from_wizard_widgets(self) -> Tuple[Dict[str, Any], str]:
        cfg = prompt_builder.get_default_config()
        cfg["research_field"] = self.inp_field.text().strip() or cfg["research_field"]
        cfg["research_domain"] = self.inp_domain.text().strip() or cfg["research_domain"]
        cfg["project_title"] = f"Data Extraction Protocol: {cfg['research_domain']}"
        cfg["research_goal"] = self.inp_goal.toPlainText().strip() or cfg["research_goal"]
        cfg["intended_analysis"] = self.cmb_analysis.currentData() or "descriptive_mapping"
        cfg["inclusion_criteria"] = self.inp_inc.toPlainText().strip() or cfg["inclusion_criteria"]
        cfg["exclusion_criteria"] = self.inp_exc.toPlainText().strip() or cfg["exclusion_criteria"]
        cfg["borderline_cases"] = self._from_lines(self.inp_borderline)

        cfg["unit_of_observation"] = self.inp_unit.text().strip() or cfg["unit_of_observation"]
        cfg["record_id_prefix"] = re.sub(r"[^A-Za-z0-9]", "", self.inp_prefix.text()).upper() or "REC"
        cfg["arm_splitting_policy"] = self.cmb_arm_split.currentData() or "disaggregate_all"
        cfg["new_row_triggers"] = " ".join(self.inp_newrow.toPlainText().split()) or cfg["new_row_triggers"]
        cfg["not_new_row"] = " ".join(self.inp_notnewrow.toPlainText().split()) or cfg["not_new_row"]
        cfg["special_cases"] = self._from_lines(self.inp_special) or cfg["special_cases"]

        cols = self._col_rows()
        cfg["custom_columns"] = cols

        cfg["confusable_measurements"] = self._from_lines(self.inp_confusable)
        cfg["domain_rules"] = self._from_lines(self.inp_domain_rules)
        # Answers without a widget any more (closed schema) keep a loaded prompt's values.
        for k in ("excluded_columns", "data_focus", "classify_variable_roles"):
            if k in self.wizard_cfg:
                cfg[k] = self.wizard_cfg[k]
        cfg["derived_outcomes"] = [[n, r] for n, r in self._table_values(self.tbl_derived) if n]

        cfg["extraction_rigor"] = self.cmb_rigor.currentData() or "strict_literal"
        cfg["auto_create_new_columns"] = False  # the Markdown prompt is a closed schema
        cfg["forbidden_assumptions"] = self._from_lines(self.inp_assumptions) or cfg["forbidden_assumptions"]

        cfg["auto_convert_units"] = self.chk_units.isChecked()
        cfg["vocabulary_normalization"] = self.cmb_vocab.currentData() or "controlled_synonyms"
        cfg["dispersion_handling"] = self.cmb_dispersion.currentData() or "explicit_typed"

        cfg["extract_from_figures"] = self.chk_figs.isChecked()
        cfg["extract_from_charts"] = self.chk_charts.isChecked()
        cfg["supplement_priority"] = self.cmb_supp.currentData() or "cross_check_prefer_tables"
        cfg["conflict_resolution"] = self.cmb_conflict.currentData() or "flag_never_guess"

        cfg["custom_pitfalls"] = self._from_lines(self.inp_pitfalls) or cfg["custom_pitfalls"]
        cfg["few_shot_example"] = " ".join(self.inp_fewshot.toPlainText().split())

        cfg["output_language"] = "English"  # all extracted text is always written in English
        # The audit share is chosen in the Audit & Results step; keep a loaded prompt's value.
        cfg["audit_sample_percent"] = int(self.wizard_cfg.get("audit_sample_percent", 20) or 20)
        cfg["excel_filename"] = prompt_builder._sanitize_filename(
            self.inp_xlsx_name.text(), ".xlsx", "Extracted_Research_Database.xlsx"
        ).replace(" ", "_")
        safe_docx = prompt_builder._sanitize_filename(
            self._strip_ext(self.inp_docx_name.text(), ".docx"), ".md", "prompt_data_extraction_custom.md"
        )
        return cfg, safe_docx

    def action_preview_prompt(self) -> None:
        try:
            cfg, fname = self._collect_cfg_from_wizard_widgets()
            text = prompt_builder.build_markdown_prompt(cfg, Path(fname).with_suffix(".config.json").name)
            dlg = QDialog(self)
            dlg.setWindowTitle(f"Full Prompt Preview — {fname}")
            dlg.resize(820, 620)
            dl = QVBoxLayout(dlg)
            viewer = QPlainTextEdit(text)
            viewer.setReadOnly(True)
            viewer.setFont(QFont("Monospace", 10))
            btn_c = QPushButton("Close Preview")
            btn_c.clicked.connect(dlg.accept)
            dl.addWidget(viewer, 1)
            dl.addWidget(btn_c)
            MainWindow._polish_interaction(dlg)
            dlg.exec()
        except Exception as e:
            show_structured_error(self, "Preview Prompt", e, exc=e, open_logs_cb=self.open_developer_logs_tab)

    def action_save_wizard_answers(self) -> bool:
        """Saves only the answers (Prompts/<name>.config.json): no prompt text, no extraction script."""
        try:
            cfg, fname = self._collect_cfg_from_wizard_widgets()
            launcher.ensure_workspace_dirs()
            out_docx = launcher.PROMPTS_DIR / fname
            if not launcher._is_within_dir(out_docx, launcher.PROMPTS_DIR):
                raise ValueError("Invalid target prompt filename.")
            out_cfg = out_docx.with_suffix(".config.json")
            out_cfg.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
            self.wizard_filename = out_docx.name
            self.refresh_wizard_prompt_selector()
            self._wiz_saved_sig = self._wizard_signature()
            self._wiz_saved_name = out_cfg.name
            self._refresh_wizard_save_status()
            self.lbl_wiz_loaded.setText(
                f"Answers saved as Prompts/{out_cfg.name}. Click Save Prompt when you want to build the prompt."
            )
            return True
        except Exception as e:
            show_structured_error(self, "Save Answers", e, exc=e, open_logs_cb=self.open_developer_logs_tab)
            return False

    def action_save_wizard_prompt(self, quiet: bool = False) -> bool:
        """Saves the designer answers as a prompt. quiet=True skips the 'what next' dialog."""
        if not self._col_rows():
            QMessageBox.warning(
                self, "No Columns Yet",
                "Add at least one column in step 2: each one becomes a column of your Excel table.\n\n"
                "Not finished? Use Save Draft to keep your answers for later.",
            )
            self._goto_wizard_step(self.WIZ_COLUMNS_STEP)
            return False
        try:
            cfg, fname = self._collect_cfg_from_wizard_widgets()
            launcher.ensure_workspace_dirs()
            out_docx = launcher.PROMPTS_DIR / fname
            if not launcher._is_within_dir(out_docx, launcher.PROMPTS_DIR):
                raise ValueError("Invalid target prompt filename.")
            saved_docx, _, _ = prompt_builder.save_prompt_artifacts(cfg, out_docx)
            settings = launcher.load_settings()
            script_path = launcher.GENERATED_SCRIPTS_DIR / f"extract_{saved_docx.stem}.py"
            if not launcher.generate_script_from_prompt(saved_docx, script_path, settings):
                raise RuntimeError(f"Failed to compile extraction script from '{saved_docx.name}'.")
            self.wizard_filename = saved_docx.name
            self.editor_current_docx = saved_docx
            self._ext_pick_prompt = saved_docx
            self.refresh_wizard_prompt_selector()
            self._wiz_saved_sig = self._wizard_signature()
            self._wiz_saved_name = saved_docx.name
            self._refresh_wizard_save_status()
            if quiet:
                return True
            box = QMessageBox(self)
            box.setWindowTitle("Prompt Saved")
            box.setIcon(QMessageBox.Information)
            box.setText(f"Your prompt is saved: Prompts/{saved_docx.name}")
            box.setInformativeText(
                "What next?\n• Run Extraction — start extracting data with this prompt (recommended).\n"
                "• Open in Prompt Editor — optional: read and fine-tune the text first.\n"
                "• Stay Here — keep changing your answers (save again afterwards)."
            )
            b_run = box.addButton("Run Extraction", QMessageBox.AcceptRole)
            b_edit = box.addButton("Open in Prompt Editor", QMessageBox.ActionRole)
            box.addButton("Stay Here", QMessageBox.RejectRole)
            box.setDefaultButton(b_run)
            box.exec()
            if box.clickedButton() == b_run:
                self.switch_page(PAGE_EXTRACTION)
            elif box.clickedButton() == b_edit:
                self.switch_page(PAGE_EDITOR)
            return True
        except Exception as e:
            show_structured_error(self, "Save Protocol", e, exc=e, open_logs_cb=self.open_developer_logs_tab)
            return False

    # ==========================================================================
    # PAGE 4: STEP 04 · PROMPT TEXT EDITOR & QUALITY COACH (NO SNIPPET BUTTONS)
    # ==========================================================================

    def _build_editor_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(SPACE["page_x"], SPACE["page_y"], SPACE["page_x"], SPACE["page_y"])
        lay.setSpacing(10)

        _page_header(lay, PAGE_EDITOR, "Optional: read and fine-tune the prompt text. The score on the right suggests improvements.")

        tl = QHBoxLayout()
        tl.setSpacing(8)
        self.cmb_editor_file = FitComboBox()
        self.cmb_editor_file.currentIndexChanged.connect(self.action_editor_load_selected)
        self.cmb_editor_sec = FitComboBox()
        self.cmb_editor_sec.addItem("Jump to section...", "")
        self.cmb_editor_sec.currentIndexChanged.connect(self._editor_jump_to_section)
        btn_save_ed = QPushButton("Save")
        btn_save_ed.setObjectName("PrimaryBtn")
        btn_save_ed.setToolTip("Save the .docx and .txt copies in Prompts/ (Ctrl+S)")
        btn_save_ed.clicked.connect(self.action_editor_save)
        self.shortcut_save_prompt = QShortcut(QKeySequence.Save, self)
        self.shortcut_save_prompt.activated.connect(
            lambda: self.action_editor_save() if self.stack.currentIndex() == PAGE_EDITOR else None
        )
        btn_save_as = QPushButton("Save As...")
        btn_save_as.clicked.connect(self.action_editor_save_as)
        btn_open_ext = QPushButton("Open in Word")
        btn_open_ext.setToolTip(
            "Open the .docx in Word / LibreOffice. When you come back to ALDET, the changes are loaded automatically."
        )
        btn_open_ext.clicked.connect(self.action_editor_open_external)
        tl.addWidget(self.cmb_editor_file, 3)
        tl.addWidget(self.cmb_editor_sec, 2)
        tl.addWidget(btn_save_ed)
        tl.addWidget(btn_save_as)
        tl.addWidget(btn_open_ext)
        lay.addLayout(tl)

        fbar = QHBoxLayout()
        self.inp_find = QLineEdit()
        self.inp_find.setPlaceholderText("Find... (Enter = next match)")
        self.inp_find.returnPressed.connect(self._editor_find_next)
        self.inp_replace = QLineEdit()
        self.inp_replace.setPlaceholderText("Replace with...")
        btn_rep = QPushButton("Replace All")
        btn_rep.clicked.connect(self._editor_replace_all)
        self.lbl_editor_stats = QLabel("0 chars · ~0 tok")
        self.lbl_editor_stats.setObjectName("Muted")
        fbar.addWidget(self.inp_find, 2)
        fbar.addWidget(self.inp_replace, 2)
        fbar.addWidget(btn_rep)
        fbar.addWidget(self.lbl_editor_stats)
        lay.addLayout(fbar)

        splitter = QSplitter(Qt.Horizontal)

        self.txt_prompt_editor = QPlainTextEdit()
        self.txt_prompt_editor.setFont(QFont("Monospace", 10))
        self.txt_prompt_editor.setLineWrapMode(QPlainTextEdit.WidgetWidth)
        self.txt_prompt_editor.textChanged.connect(self._on_editor_text_changed)
        splitter.addWidget(self.txt_prompt_editor)

        coach_card = _make_card()
        cl = QVBoxLayout(coach_card)
        cl.setContentsMargins(14, 14, 14, 14)
        cl.setSpacing(10)

        ct = QLabel("Quality Score & How to Improve")
        ct.setObjectName("CardTitle")
        cl.addWidget(ct)

        self.bar_prompt_score = QProgressBar()
        self.bar_prompt_score.setRange(0, 100)
        self.bar_prompt_score.setValue(0)
        cl.addWidget(self.bar_prompt_score)

        coach_scroll = QScrollArea()
        coach_scroll.setWidgetResizable(True)
        coach_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        coach_inner = QWidget()
        ci_l = QVBoxLayout(coach_inner)
        ci_l.setContentsMargins(0, 0, 4, 0)
        ci_l.setSpacing(8)
        self.lbl_coach_tips = QLabel("")
        self.lbl_coach_tips.setWordWrap(True)
        self.lbl_coach_tips.setTextFormat(Qt.RichText)
        ci_l.addWidget(self.lbl_coach_tips)
        ci_l.addStretch(1)
        coach_scroll.setWidget(coach_inner)
        cl.addWidget(coach_scroll, 1)

        splitter.addWidget(coach_card)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        lay.addWidget(splitter, 1)
        return page

    def refresh_editor_page(self) -> None:
        self.cmb_editor_file.blockSignals(True)
        self.cmb_editor_file.clear()
        prompts = launcher.find_existing_prompts()
        sel_idx = 0
        for idx, (p, origin, ed) in enumerate(prompts):
            self.cmb_editor_file.addItem(f"{p.name}  [{origin} · {ed}]", str(p))
            if self.editor_current_docx and p.resolve() == self.editor_current_docx.resolve():
                sel_idx = idx
        self.cmb_editor_file.blockSignals(False)
        if prompts:
            self.cmb_editor_file.setCurrentIndex(sel_idx)
            self.action_editor_load_selected()

    def _on_editor_text_changed(self) -> None:
        self._editor_dirty = True
        self.editor_analyze_timer.start()

    def _clear_editor_silently(self) -> None:
        """Empties the Prompt Editor without marking it as edited."""
        self.txt_prompt_editor.blockSignals(True)
        self.txt_prompt_editor.clear()
        self.txt_prompt_editor.blockSignals(False)
        self._editor_dirty = False

    def action_editor_load_selected(self, force_docx: bool = False) -> None:
        p_str = self.cmb_editor_file.currentData()
        if not p_str:
            self._clear_editor_silently()
            return
        p = Path(p_str)
        if not p.exists():
            return
        try:
            txt_candidate = p.with_suffix(".txt")
            use_txt = (
                not force_docx
                and p.suffix.lower() != ".md"
                and txt_candidate.exists()
                and 0 < txt_candidate.stat().st_size <= MAX_PROMPT_EDIT_BYTES
                and (not p.exists() or txt_candidate.stat().st_mtime >= p.stat().st_mtime - 1.0)
            )
            if p.suffix.lower() == ".md":
                # Markdown prompts are edited as they are, comments and tables included.
                if p.stat().st_size > MAX_PROMPT_EDIT_BYTES:
                    raise ValueError(f"File '{p.name}' exceeds 5 MB editor safety limit.")
                raw = p.read_text(encoding="utf-8", errors="replace")
            elif use_txt:
                raw = txt_candidate.read_text(encoding="utf-8", errors="replace")
            else:
                if p.stat().st_size > MAX_PROMPT_EDIT_BYTES:
                    raise ValueError(f"File '{p.name}' exceeds 5 MB editor safety limit.")
                import generate_extractor
                _, raw = generate_extractor.read_prompt_elements(p)
            self.editor_current_docx = p if p.suffix.lower() in (".docx", ".md") else p.with_suffix(".docx")
            self._editor_loaded_mtime = self._prompt_mtime(p)
            self.txt_prompt_editor.blockSignals(True)
            self.txt_prompt_editor.setPlainText(raw)
            self.txt_prompt_editor.blockSignals(False)
            self._editor_dirty = False
            self._populate_section_jump(raw)
            self._run_prompt_quality_analysis()
        except Exception as e:
            show_structured_error(self, "Load Prompt in Editor", e, exc=e, open_logs_cb=self.open_developer_logs_tab)

    @staticmethod
    def _prompt_mtime(p: Path) -> float:
        try:
            return p.stat().st_mtime
        except OSError:
            return 0.0

    def _reload_prompt_if_changed_outside(self) -> None:
        """Called when ALDET gets focus back: reloads a prompt that was edited and saved in Word."""
        p_str = self.cmb_editor_file.currentData()
        if not p_str:
            return
        p = Path(p_str)
        if self._prompt_mtime(p) <= self._editor_loaded_mtime + 1.0:
            return
        if self._editor_dirty:
            ans = QMessageBox.question(
                self, "Prompt Changed Outside ALDET",
                f"'{p.name}' was changed in another program, and you also have unsaved edits here.\n\n"
                "Load the version from the other program (your edits here are discarded)?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            )
            if ans != QMessageBox.Yes:
                self._editor_loaded_mtime = self._prompt_mtime(p)
                return
        self.action_editor_load_selected(force_docx=True)

    def _populate_section_jump(self, text: str) -> None:
        self.cmb_editor_sec.blockSignals(True)
        self.cmb_editor_sec.clear()
        self.cmb_editor_sec.addItem("Jump to section...", "")
        for ln in text.splitlines():
            s = ln.strip()
            if (re.match(r"^\d+\.?\s+[A-Z]", s) or re.match(r"^#{1,3}\s+\S", s)) and len(s) < 90:
                self.cmb_editor_sec.addItem(s, s)
        self.cmb_editor_sec.blockSignals(False)

    def _editor_jump_to_section(self) -> None:
        target = self.cmb_editor_sec.currentData()
        if not target:
            return
        cursor = self.txt_prompt_editor.textCursor()
        cursor.movePosition(QTextCursor.Start)
        self.txt_prompt_editor.setTextCursor(cursor)
        self.txt_prompt_editor.find(str(target))
        self.txt_prompt_editor.setFocus()

    def _editor_find_next(self) -> None:
        q = self.inp_find.text()
        if not q:
            return
        if not self.txt_prompt_editor.find(q):
            c = self.txt_prompt_editor.textCursor()
            c.movePosition(QTextCursor.Start)
            self.txt_prompt_editor.setTextCursor(c)
            self.txt_prompt_editor.find(q)

    def _editor_replace_all(self) -> None:
        q = self.inp_find.text()
        r = self.inp_replace.text()
        if not q:
            return
        cur = self.txt_prompt_editor.toPlainText()
        cnt = cur.count(q)
        if cnt == 0:
            QMessageBox.information(self, "Replace All", f"'{q}' was not found in the prompt.")
            return
        self.txt_prompt_editor.setPlainText(cur.replace(q, r))
        QMessageBox.information(self, "Replace All", f"Replaced {cnt} occurrence(s).")

    def _run_prompt_quality_analysis(self) -> None:
        raw = self.txt_prompt_editor.toPlainText()
        est_tok = len(raw) // 4
        self.lbl_editor_stats.setText(f"{len(raw):,} chars · ~{est_tok:,} tok")

        score, checks = prompt_builder.analyze_prompt_quality(raw)
        self.bar_prompt_score.setValue(score)
        self.bar_prompt_score.setFormat(f"Prompt Quality Score: {score}%")

        badge = {
            3: ("CRITICAL", "#F87171", "#3B1219"),
            2: ("IMPORTANT", "#FBBF24", "#3A2A0B"),
            1: ("POLISH", "#7DD3FC", "#0C2A3E"),
        }
        todo = [c for c in checks if not c["ok"]]
        done = [c for c in checks if c["ok"]]
        parts: List[str] = []
        if not raw.strip():
            parts.append("<p style='color:#94A3B8;'>Select or write a prompt to see suggestions.</p>")
        elif not todo:
            parts.append(
                "<p style='color:#34D399;font-weight:700;'>Every check passes. Next best step: run a Pilot "
                "extraction on 3–5 articles (Run Extraction step) and compare the rows with the papers.</p>"
            )
        else:
            parts.append(
                f"<p style='color:#CBD5E1;'><b>{len(todo)} suggestion(s)</b>, most important first. "
                "Each one names the problem, why it hurts extraction, and how to fix it.</p>"
            )
        for c in todo:
            label, fg, bg = badge.get(c["priority"], badge[1])
            block = (
                f"<div style='margin-bottom:12px;'>"
                f"<span style='background:{bg};color:{fg};font-weight:700;font-size:11px;'>&nbsp;{label}&nbsp;</span> "
                f"<span style='color:#F1F5F9;font-weight:700;'>{html_escape(c['title'])}</span><br>"
                f"<span style='color:#94A3B8;'><b>Why:</b> {html_escape(c['why'])}</span><br>"
                f"<span style='color:#CBD5E1;'><b>Fix:</b> {html_escape(c['fix'])}</span>"
            )
            if c.get("detail"):
                block += f"<br><span style='color:#FBBF24;'><b>Where:</b> {html_escape(c['detail'])}</span>"
            if c.get("example"):
                block += (
                    f"<br><span style='color:#94A3B8;'><b>Example:</b></span> "
                    f"<span style='color:#A5F3FC;font-family:monospace;'>{html_escape(c['example'])}</span>"
                )
            parts.append(block + "</div>")
        if done:
            parts.append(
                "<p style='color:#64748B;margin-top:6px;'><b>Already good:</b><br>"
                + "<br>".join(f"<span style='color:#34D399;'>✓</span> {html_escape(c['title'])}" for c in done)
                + "</p>"
            )
        self.lbl_coach_tips.setText("".join(parts))

    def _persist_editor_to_path(self, target_docx: Path) -> None:
        if not launcher._is_within_dir(target_docx, launcher.PROMPTS_DIR):
            raise ValueError("Prompts must be saved inside Prompts/.")
        raw = self.txt_prompt_editor.toPlainText().strip()
        if len(raw) < 40:
            raise ValueError("Prompt text is too short to build an extraction protocol.")
        if target_docx.suffix.lower() == ".md":
            target_docx.write_text(raw + "\n", encoding="utf-8")
            settings = launcher.load_settings()
            script_path = launcher.GENERATED_SCRIPTS_DIR / f"extract_{target_docx.stem}.py"
            if not launcher.generate_script_from_prompt(target_docx, script_path, settings):
                raise RuntimeError(f"Saved text, but failed to compile extractor script from '{target_docx.name}'.")
            self.editor_current_docx = target_docx
            self._ext_pick_prompt = target_docx
            self._editor_loaded_mtime = self._prompt_mtime(target_docx)
            self._editor_dirty = False
            self._populate_section_jump(raw)
            QMessageBox.information(
                self,
                "Prompt Saved & Compiled",
                f"Saved {target_docx.name} in Prompts/ and updated extraction script '{script_path.name}'.",
            )
            return
        saved_docx, saved_txt = prompt_builder.save_edited_prompt_text(raw, target_docx)
        settings = launcher.load_settings()
        script_path = launcher.GENERATED_SCRIPTS_DIR / f"extract_{saved_docx.stem}.py"
        if not launcher.generate_script_from_prompt(saved_docx, script_path, settings):
            raise RuntimeError(f"Saved text, but failed to compile extractor script from '{saved_docx.name}'.")
        self.editor_current_docx = saved_docx
        self._ext_pick_prompt = saved_docx
        self._editor_dirty = False
        self._populate_section_jump(raw)
        QMessageBox.information(
            self,
            "Prompt Saved & Compiled",
            f"Synchronized both files in Prompts/:\n"
            f"• {saved_docx.name}\n"
            f"• {saved_txt.name}\n\n"
            f"And updated extraction script '{script_path.name}'.",
        )

    def action_editor_save(self) -> None:
        try:
            target = self.editor_current_docx or (launcher.PROMPTS_DIR / "prompt_data_extraction_custom.docx")
            if target.stem.lower() == "prompt_data_extraction_guide":
                self.action_editor_save_as()
                return
            self._persist_editor_to_path(target)
            self.refresh_editor_page()
        except Exception as e:
            show_structured_error(self, "Save Edited Prompt", e, exc=e, open_logs_cb=self.open_developer_logs_tab)

    def action_editor_save_as(self) -> None:
        try:
            ext = ".md" if self.editor_current_docx and self.editor_current_docx.suffix.lower() == ".md" else ".docx"
            suggested = (
                f"prompt_custom_edited{ext}"
                if not self.editor_current_docx or self.editor_current_docx.stem.lower() == "prompt_data_extraction_guide"
                else f"{self.editor_current_docx.stem}_v2{ext}"
            )
            name, ok = QInputDialog.getText(
                self,
                "Save Prompt Copy in Prompts/",
                f"Enter new prompt filename ({ext}):",
                QLineEdit.Normal,
                suggested,
            )
            if not ok or not name.strip():
                return
            safe_docx = prompt_builder._sanitize_filename(name, ext, f"prompt_custom_edited{ext}")
            target = launcher.PROMPTS_DIR / safe_docx
            self._persist_editor_to_path(target)
            self.refresh_editor_page()
        except Exception as e:
            show_structured_error(self, "Save Prompt As Copy", e, exc=e, open_logs_cb=self.open_developer_logs_tab)

    def action_editor_open_external(self) -> None:
        p_str = self.cmb_editor_file.currentData()
        target = Path(p_str) if p_str else self.editor_current_docx
        if not target or not target.exists():
            QMessageBox.warning(self, "No Prompt File", "Select or create a prompt file first.")
            return
        if self._editor_dirty:
            ans = QMessageBox.question(
                self,
                "Unsaved Changes",
                "You have unsaved edits in the internal text editor.\n\n"
                "Save changes to disk before opening in the external editor?",
                QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel,
            )
            if ans == QMessageBox.Cancel:
                return
            if ans == QMessageBox.Yes:
                self.action_editor_save()
        self._editor_loaded_mtime = self._prompt_mtime(target)
        _open_local_path(target)

    # ==========================================================================
    # PAGE 5: STEP 05 · RUN EXTRACTION (LIVE MONITOR)
    # ==========================================================================

    def _build_extract_page(self) -> QWidget:
        container = QWidget()
        lay = QVBoxLayout(container)
        lay.setContentsMargins(SPACE["page_x"], SPACE["page_y"], SPACE["page_x"], SPACE["page_y"])
        lay.setSpacing(12)

        _page_header(lay, PAGE_EXTRACTION, "The AI reads each article and its supplements and writes the data to Excel. "
                     "Progress is saved after every article: you can pause, close ALDET and resume later.")
        self.lbl_ext_articles_badge = QLabel("")
        self.lbl_ext_articles_badge.setTextFormat(Qt.RichText)
        self.lbl_ext_articles_badge.setWordWrap(True)
        self.lbl_ext_articles_badge.linkActivated.connect(lambda _l: self.switch_page(PAGE_ARTICLES))
        lay.addWidget(self.lbl_ext_articles_badge)

        cfg_card = _make_card()
        grid = QGridLayout(cfg_card)
        grid.setContentsMargins(16, 14, 16, 14)
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(10)

        self.cmb_ext_prompt = FitComboBox()
        self.cmb_ext_prompt.currentIndexChanged.connect(self._update_extract_output_preview)
        self.lbl_ext_output_file = QLabel("")
        self.lbl_ext_output_file.setTextFormat(Qt.RichText)
        self.lbl_ext_output_file.setWordWrap(True)

        self.cmb_ext_mode = FitComboBox()
        self.cmb_ext_mode.addItems([
            "Resume from where you left off (Recommended)",
            "Reset progress & re-extract from scratch",
        ])
        self.cmb_ext_scope = FitComboBox()
        self.cmb_ext_scope.addItems([
            "Extract ALL remaining articles",
            "Pilot Test (first N articles)",
            "Retry ONLY previously failed articles",
            "Re-extract ONLY incomplete or poorly verified articles",
        ])
        self.cmb_ext_scope.setItemData(
            3, "Reads the Quality_Report of the current spreadsheet and extracts again only the articles marked "
               "PARTIAL, with many Evidence values not found in the article text, or with few values backed by "
               "Evidence. Their rows are replaced; every other article stays as it is.", Qt.ToolTipRole)
        self.spn_pilot_n = QSpinBox()
        self.spn_pilot_n.setRange(1, 50)
        self.spn_pilot_n.setValue(2)
        self.spn_pilot_n.setEnabled(False)
        self.cmb_ext_scope.currentIndexChanged.connect(lambda idx: self.spn_pilot_n.setEnabled(idx == 1))

        self.cmb_ext_sched = FitComboBox()
        self.cmb_ext_sched.addItems([
            "Start NOW and run until finished",
            "Start NOW, stop automatically after X hours",
            "Schedule specific date & time to start",
            "Start automatically at next Best / Off-Peak API hour",
            "Run OVERNIGHT (23:00 -> 06:00)",
            "Start at next Free-Tier Quota Reset (+5m)",
            "Start NOW and continue day after day (waits for each quota reset)",
        ])
        self.cmb_ext_sched.setItemData(
            6, "When the daily quota runs out, ALDET waits for the provider's reset (midnight Pacific Time for "
               "Gemini) and goes on with the same model, without switching to a backup model. Keep the computer "
               "on and ALDET open; Pause stops it with everything saved.", Qt.ToolTipRole)
        self.spn_sched_hrs = QDoubleSpinBox()
        self.spn_sched_hrs.setRange(0.5, 48.0)
        self.spn_sched_hrs.setSingleStep(0.5)
        self.spn_sched_hrs.setValue(2.0)
        self.spn_sched_hrs.setSuffix(" h")
        self.spn_sched_hrs.setVisible(False)

        self.dt_sched_start = QDateTimeEdit()
        self.dt_sched_start.setCalendarPopup(True)
        self.dt_sched_start.setDisplayFormat("dd/MM/yyyy HH:mm")
        self.dt_sched_start.setDateTime(QDateTime.currentDateTime().addSecs(3600))
        self.dt_sched_start.setVisible(False)

        self.lbl_sched_best_preview = QLabel("")
        self.lbl_sched_best_preview.setObjectName("Muted")
        self.lbl_sched_best_preview.setVisible(False)

        self.cmb_ext_sched.currentIndexChanged.connect(self._on_extract_schedule_changed)

        grid.addWidget(QLabel("Prompt:"), 0, 0)
        grid.addWidget(self.cmb_ext_prompt, 0, 1, 1, 3)
        grid.addWidget(QLabel("Saves to:"), 1, 0)
        grid.addWidget(self.lbl_ext_output_file, 1, 1, 1, 3)
        grid.addWidget(QLabel("Progress:"), 2, 0)
        grid.addWidget(self.cmb_ext_mode, 2, 1)
        grid.addWidget(QLabel("Scope:"), 2, 2)
        scope_h = QHBoxLayout()
        scope_h.addWidget(self.cmb_ext_scope, 1)
        scope_h.addWidget(self.spn_pilot_n)
        grid.addLayout(scope_h, 2, 3)

        grid.addWidget(QLabel("When:"), 3, 0)
        sched_h = QHBoxLayout()
        sched_h.addWidget(self.cmb_ext_sched, 1)
        sched_h.addWidget(self.spn_sched_hrs)
        sched_h.addWidget(self.dt_sched_start)
        sched_h.addWidget(self.lbl_sched_best_preview)
        grid.addLayout(sched_h, 3, 1, 1, 3)

        self.chk_trim_refs = QCheckBox(
            "Skip reference and acknowledgment pages (recommended)"
        )
        self.chk_trim_refs.setToolTip(
            "Leaves out the References, Bibliography, Acknowledgments and similar end sections of PDFs. PDFs read "
            "as text lose those sections; PDFs sent whole (Gemini, Claude, OpenAI) are sent without the pages after "
            "the reference list starts, keeping any later page that has a figure, table or appendix. Page numbers do "
            "not change, and the Evidence check still reads the whole original PDF. Saves tokens without losing data.")
        self.chk_trim_refs.setChecked(True)
        self.chk_article_cache = QCheckBox("Reuse articles already read in this project (no AI cost)")
        self.chk_article_cache.setToolTip(
            "ALDET keeps what the AI extracted from every article in this project, for any spreadsheet. "
            "An article already read with the same prompt (same file, same supplements) is written from that "
            "cache instead of being sent to the AI again. Uncheck it to make the AI read every article again."
        )
        self.chk_article_cache.setChecked(True)
        trim_h = QHBoxLayout()
        trim_h.addWidget(self.chk_trim_refs)
        trim_h.addSpacing(18)
        trim_h.addWidget(self.chk_article_cache)
        trim_h.addSpacing(18)
        self.chk_ext_review = QCheckBox("AI review of flagged values")
        self.chk_ext_review.setToolTip(
            "After each article, ALDET checks the values itself: is the value in the cited excerpt and page, is it a "
            "number where a number is expected, is it plausible (pH 0-14, % 0-100, no negative sizes...), and do the "
            "two models agree (double extraction). When something fails, ONE more request asks the AI to re-read the "
            "article and confirm, correct or clear each flagged value. Articles with nothing flagged cost nothing "
            "extra. Every decision is listed in the AI_Checks sheet; changed values go to Review_Flags for you to confirm.")
        self.chk_ext_review.setChecked(True)
        trim_h.addWidget(self.chk_ext_review)
        trim_h.addStretch(1)
        grid.addLayout(trim_h, 4, 0, 1, 4)

        self.spn_parallel = QSpinBox()
        self.spn_parallel.setRange(0, 8)
        self.spn_parallel.setSpecialValueText("Auto")
        self.spn_parallel.setValue(0)
        self.spn_parallel.setToolTip(
            "How many articles the AI reads at the same time. Auto picks it from your plan's requests per minute "
            "(about 1 article per 3 RPM, at most 4). The RPM, TPM and daily limits are always respected; "
            "more articles at a time only helps while the plan has room for more requests."
        )
        par_lbl = QLabel("Articles at a time:")
        grid.addWidget(par_lbl, 5, 0)
        grid.addWidget(self.spn_parallel, 5, 1, Qt.AlignLeft)

        self.cmb_ext_dup = FitComboBox()
        for label, key in (("Skip it (no AI cost)", "skip"), ("Replace its rows", "replace"),
                           ("Keep both (new version)", "version")):
            self.cmb_ext_dup.addItem(label, key)
        self.cmb_ext_dup.setToolTip(
            "An article that is already in the spreadsheet (same file, DOI or title): skip it, replace the rows "
            "written before, or keep both (the new extraction is written as a new article). If you resume a "
            "spreadsheet that already has some of the articles, ALDET also asks before starting."
        )
        grid.addWidget(QLabel("Already in spreadsheet:"), 5, 2)
        grid.addWidget(self.cmb_ext_dup, 5, 3)

        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
        lay.addWidget(cfg_card)

        ctrl_h = QHBoxLayout()
        self.btn_start_ext = QPushButton("Start Extraction")
        self.btn_start_ext.setObjectName("PrimaryBtn")
        self.btn_start_ext.setMinimumHeight(34)
        self.btn_start_ext.clicked.connect(self.action_start_extraction)
        self.btn_pause_ext = QPushButton("Pause Safely")
        self.btn_pause_ext.setMinimumHeight(34)
        self.btn_pause_ext.setToolTip(
            "No new article starts; the articles in progress are finished and saved, then the extraction stops. "
            "Everything already saved is kept. Start Extraction later continues where it stopped."
        )
        self.btn_pause_ext.setVisible(False)
        self.btn_pause_ext.clicked.connect(self.action_pause_extraction)
        ctrl_h.addWidget(self.btn_start_ext)
        ctrl_h.addWidget(self.btn_pause_ext)
        ctrl_h.addStretch(1)
        self.btn_ext_view_results = QPushButton("View Extraction Result")
        self.btn_ext_view_results.setMinimumHeight(34)
        self.btn_ext_view_results.setToolTip(
            "Opens the Excel table of the selected prompt (saved after every article). "
            "If it does not exist yet, opens the Results folder."
        )
        self.btn_ext_view_results.clicked.connect(self._open_extract_result)
        self.btn_ext_open_prompts = QPushButton("Open Prompts Folder")
        self.btn_ext_open_prompts.setMinimumHeight(34)
        self.btn_ext_open_prompts.setToolTip("Opens the project's Prompts/ folder.")
        self.btn_ext_open_prompts.clicked.connect(self._open_prompts_folder)
        ctrl_h.addWidget(self.btn_ext_view_results)
        ctrl_h.addWidget(self.btn_ext_open_prompts)
        lay.addLayout(ctrl_h)

        status_card = _make_card("AccentCard")
        st_l = QVBoxLayout(status_card)
        st_l.setContentsMargins(14, 10, 14, 10)
        st_l.setSpacing(6)
        st_top = QHBoxLayout()
        self.lbl_ext_action = QLabel("Ready to start extraction.")
        self.lbl_ext_action.setTextFormat(Qt.PlainText)
        self.lbl_ext_action.setStyleSheet("font-size: 13px; font-weight: 700; color: #F8FAFC;")
        self.lbl_ext_action.setWordWrap(True)
        self.lbl_ext_eta = QLabel("")
        self.lbl_ext_eta.setStyleSheet("font-size: 12px; font-weight: 600; color: #22D3EE;")
        st_top.addWidget(self.lbl_ext_action, 1)
        st_top.addWidget(self.lbl_ext_eta)
        st_l.addLayout(st_top)

        self.ext_progress = QProgressBar()
        self.ext_progress.setRange(0, 100)
        self.ext_progress.setValue(0)
        self.ext_progress.setFormat("Idle — 0 / 0 articles (0.0%)")
        st_l.addWidget(self.ext_progress)
        self.lbl_ext_saved = QLabel("")
        self.lbl_ext_saved.setObjectName("Muted")
        self.lbl_ext_saved.setTextFormat(Qt.RichText)
        self.lbl_ext_saved.setWordWrap(True)
        st_l.addWidget(self.lbl_ext_saved)
        lay.addWidget(status_card)

        log_hdr = QHBoxLayout()
        self.btn_toggle_ext_log = QPushButton("▸ Show Detailed Log (0 lines)")
        self.btn_toggle_ext_log.clicked.connect(self._toggle_extract_detailed_log)
        self.lbl_ext_log_path = QLabel("")
        self.lbl_ext_log_path.setObjectName("Muted")
        self.lbl_ext_log_path.setTextFormat(Qt.RichText)
        self.lbl_ext_log_path.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.lbl_ext_log_path.linkActivated.connect(lambda _l: self._open_current_extract_log_file())
        log_hdr.addWidget(self.btn_toggle_ext_log)
        log_hdr.addWidget(self.lbl_ext_log_path, 1)
        lay.addLayout(log_hdr)

        self.ext_log = QPlainTextEdit()
        self.ext_log.setReadOnly(True)
        self.ext_log.setFont(QFont("Monospace", 9.5))
        self.ext_log.setLineWrapMode(QPlainTextEdit.WidgetWidth)
        self.ext_log.setMaximumBlockCount(1000)
        self.ext_log.setMinimumHeight(210)
        self.ext_log.setVisible(False)
        lay.addWidget(self.ext_log, 3)
        lay.addStretch(1)  # keeps the controls together at the top while the log is hidden
        return _wrap_vertical_scroll(container)

    def _on_extract_schedule_changed(self, idx: int) -> None:
        self.spn_sched_hrs.setVisible(idx == 1)
        self.dt_sched_start.setVisible(idx == 2)
        self.lbl_sched_best_preview.setVisible(idx == 3)
        if idx == 3:
            best_dt = launcher.get_next_best_api_window_local()
            self.lbl_sched_best_preview.setText(f"Next best window: {best_dt.strftime('%d/%m/%Y at %H:%M')}")

    def _toggle_extract_detailed_log(self) -> None:
        vis = not self.ext_log.isVisible()
        self.ext_log.setVisible(vis)
        n_lines = self.ext_log.document().blockCount()
        self.btn_toggle_ext_log.setText(
            f"{'▾ Hide' if vis else '▸ Show'} Detailed Log ({n_lines} lines)"
        )

    def _open_current_extract_log_file(self) -> None:
        if self._ext_log_file_path and self._ext_log_file_path.exists():
            _open_local_path(self._ext_log_file_path)

    def _open_extract_result(self) -> None:
        p_str = self.cmb_ext_prompt.currentData()
        if p_str:
            xlsx_n, _csv_n = launcher.get_current_output_filenames(Path(p_str))
            xlsx_p = launcher.RESULTS_DIR / xlsx_n
            if xlsx_n and xlsx_p.is_file():
                _open_local_path(xlsx_p)
                return
        launcher.RESULTS_DIR.mkdir(parents=True, exist_ok=True)
        _open_local_path(launcher.RESULTS_DIR)

    def _open_prompts_folder(self) -> None:
        launcher.PROMPTS_DIR.mkdir(parents=True, exist_ok=True)
        _open_local_path(launcher.PROMPTS_DIR)

    def _update_extract_output_preview(self) -> None:
        p_str = self.cmb_ext_prompt.currentData()
        if not p_str:
            self.lbl_ext_output_file.setText("<span style='color:#94A3B8;'>No protocol selected.</span>")
            return
        p = Path(p_str)
        xlsx_n, csv_n = launcher.get_current_output_filenames(p)
        note = ""
        if (launcher.RESULTS_DIR / xlsx_n).exists():
            note = (" <span style='color:#94A3B8;'>· resuming adds to it; a new extraction (reset, or nothing "
                    "saved yet) goes to a new file with a _2, _3... suffix and never overwrites it</span>")
        self.lbl_ext_output_file.setText(
            f"Results/<b>{html_escape(xlsx_n)}</b> <span style='color:#94A3B8;'>and the same table as "
            f"{html_escape(Path(csv_n).suffix)}</span>{note}"
        )

    def refresh_extract_page(self) -> None:
        n_art = len(launcher._list_input_article_files(launcher.ARTICLES_DIR))
        n_read = launcher.count_reusable_article_reads()
        read_txt = (
            f"<b>{n_read}</b> already uploaded for this project <span style='color:#94A3B8;'>(every prompt "
            "reuses them for up to 48 h, so they are not sent again)</span> &nbsp;·&nbsp; " if n_read else ""
        )
        self.lbl_ext_articles_badge.setText(
            f"<b>{n_art}</b> file(s) in Articles/ &nbsp;·&nbsp; {read_txt}"
            f"<a href='articles' style='color:#38BDF8;'>add or check files ({step_label(PAGE_ARTICLES)})</a>"
        )

        cur_data = self.cmb_ext_prompt.currentData()
        self.cmb_ext_prompt.blockSignals(True)
        self.cmb_ext_prompt.clear()
        for p, origin, ed in launcher.find_existing_prompts():
            done_n = launcher.get_resume_count(launcher.get_prompt_state_file(p))
            fail_n = launcher.get_failed_count(launcher.get_prompt_failed_file(p))
            tags = []
            if done_n:
                tags.append(f"{done_n} done")
            if fail_n:
                tags.append(f"{fail_n} failed")
            tag_str = f" · {' · '.join(tags)}" if tags else ""
            self.cmb_ext_prompt.addItem(f"{p.name}  [{origin} · {ed}{tag_str}]", str(p))
        # A prompt just saved in the Designer or the Editor is selected; otherwise the choice is kept.
        picked = False
        if self._ext_pick_prompt is not None:
            want = self._ext_pick_prompt.resolve()
            for i in range(self.cmb_ext_prompt.count()):
                if Path(self.cmb_ext_prompt.itemData(i)).resolve() == want:
                    self.cmb_ext_prompt.setCurrentIndex(i)
                    picked = True
                    break
            self._ext_pick_prompt = None
        if cur_data and not picked:
            idx = self.cmb_ext_prompt.findData(cur_data)
            if idx >= 0:
                self.cmb_ext_prompt.setCurrentIndex(idx)
        self.cmb_ext_prompt.blockSignals(False)
        self._update_extract_output_preview()

    def _write_full_extract_log_lines(self, lines: List[str]) -> None:
        """Appends lines (ANSI codes and secrets removed) to the run's log file in one write."""
        if not self._ext_log_file_path or not lines:
            return
        text = "".join(launcher.redact_secrets(_ANSI_RE.sub("", ln).rstrip("\r\n")) + "\n" for ln in lines)
        try:
            fd = os.open(str(self._ext_log_file_path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as lf:
                lf.write(text)
        except OSError:
            pass

    def _set_saved_label(self, extra: str = "") -> None:
        if not self._ext_total_n:
            self.lbl_ext_saved.setText(extra)
            return
        where = f" in <b>Results/{html_escape(self._ext_output_name)}</b>" if self._ext_output_name else ""
        txt = f"<b style='color:#34D399;'>{self._ext_saved_n} of {self._ext_total_n} articles saved</b>{where}"
        self.lbl_ext_saved.setText(txt + (f" &nbsp;·&nbsp; {extra}" if extra else ""))

    def _pausing_message(self, in_progress: Optional[int] = None) -> str:
        what = f"the {in_progress} article(s) in progress are" if in_progress else "the articles in progress are"
        return (
            f"Pausing safely: no new article will start; {what} being finished and saved, then the extraction stops. "
            "Everything already saved is safe."
        )

    def _update_simplified_action_status(self, clean: str) -> None:
        low = clean.lower()
        m_saved = _SAVED_RE.search(clean)
        if m_saved:
            self._ext_saved_n, self._ext_total_n = int(m_saved.group(3)), int(m_saved.group(4))
            now_s = datetime.datetime.now().strftime("%H:%M:%S")
            self._set_saved_label(f"last saved at {now_s}: {html_escape(m_saved.group(1))} ({m_saved.group(2)} records)")
            if self._ext_total_n:
                self.ext_progress.setRange(0, self._ext_total_n)
                self.ext_progress.setValue(min(self._ext_saved_n, self._ext_total_n))
        if self._ext_pause_state == "pausing":
            m_p = _PAUSING_RE.search(clean)
            if m_p:
                self.lbl_ext_action.setText(self._pausing_message(int(m_p.group(1))))
            return
        if "[schedule]" in low and "starts in" in low:
            self.lbl_ext_action.setText(clean.strip().lstrip("-> "))
        elif "step 1/3" in low:
            self.lbl_ext_action.setText("Preparing and reading article files (using local PDF cache)...")
        elif "step 2/3" in low:
            self.lbl_ext_action.setText("Sending article batch to AI for structured data extraction...")
        elif "step 3/3" in low:
            self.lbl_ext_action.setText("Saving extracted records to Excel (.xlsx) & CSV...")
        elif "saved '" in low:
            self.lbl_ext_action.setText(clean.strip().lstrip("✓ ").split(" · ")[0])
        elif "[rpm sync]" in low or "[tpm sync]" in low or "exponential backoff" in low:
            self.lbl_ext_action.setText(f"Rate-limit / retry pacing: {clean.strip()}")
        elif "retrying" in low and "failed article" in low:
            self.lbl_ext_action.setText(f"Trying failed articles again: {clean.strip()}")
        elif "waiting" in low and "before trying again" in low:
            self.lbl_ext_action.setText(f"Trying failed articles again — {clean.strip().lstrip('! ')} so the AI server can recover...")
        elif "using backup model" in low:
            self.lbl_ext_action.setText(clean.strip())
        elif "extraction session complete" in low:
            self.lbl_ext_action.setText("Extraction complete — all queued articles finished.")
        elif "extraction paused safely" in low:
            self.lbl_ext_action.setText("Extraction paused safely at the latest article checkpoint.")

    def _append_log_line(self, raw_line: str, to_file: bool = True) -> None:
        clean = _ANSI_RE.sub("", raw_line).rstrip("\r\n")
        if to_file:
            self._write_full_extract_log_lines([clean])
        if not clean.strip():
            self.ext_log.appendPlainText("")
            return

        self._update_simplified_action_status(clean)

        m = _PROG_RE.search(clean)
        if m:
            done_v, tot_v = int(m.group(2)), int(m.group(3))
            m_eta = _ETA_RE.search(clean)
            if m_eta:
                self._ext_last_eta = m_eta.group(1).strip()
            if tot_v > 0:
                self.ext_progress.setRange(0, tot_v)
                self.ext_progress.setValue(done_v)
                pct = (done_v / tot_v) * 100.0
                prefix = "Pausing — " if self._ext_pause_state else "Total Progress: "
                self.ext_progress.setFormat(
                    f"{prefix}{done_v} / {tot_v} articles ({pct:.1f}%) · ETA: {self._ext_last_eta}"
                )
                self.lbl_ext_eta.setText(f"ETA: {self._ext_last_eta}")

        self.ext_log.appendPlainText(launcher.redact_secrets(clean))
        self.ext_log.moveCursor(QTextCursor.End)
        n_lines = self.ext_log.document().blockCount()
        self.btn_toggle_ext_log.setText(
            f"{'▾ Hide' if self.ext_log.isVisible() else '▸ Show'} Detailed Log ({n_lines} lines)"
        )

    def _pending_article_count(self, state_file: Path, done_already: int) -> int:
        """Main articles this run will send to the AI (before the article cache, which costs nothing)."""
        mains = [f for f in launcher._list_input_article_files(launcher.ARTICLES_DIR)
                 if not aldet_shared.is_supplement_name(f.name)]
        scope_idx = self.cmb_ext_scope.currentIndex()
        if scope_idx == 2:
            return launcher.get_failed_count(launcher.get_prompt_failed_file(Path(self.cmb_ext_prompt.currentData())))
        if scope_idx == 3:
            return len(self._weak_articles(Path(self.cmb_ext_prompt.currentData())))
        n = max(0, len(mains) - done_already)
        return min(n, self.spn_pilot_n.value()) if scope_idx == 1 else n

    def _confirm_model_and_cost(self, settings: Dict[str, Any], articles: int) -> Optional[Dict[str, Any]]:
        """Shows requests, tokens and days each model of the provider needs for this run, and lets the
        user pick the model. Returns the settings for the run (model and rates updated), or None."""
        if articles <= 0:
            return settings
        provider, plan = settings["provider"], settings.get("plan", "free")
        models = [m for m, _d in launcher.PROVIDERS.get(provider, {}).get("models", [])]
        if settings["model"] not in models:
            models.insert(0, settings["model"])
        avg, n_seen = launcher.average_records_per_article()
        usage = launcher.get_today_api_usage_summary(settings)
        rows = launcher.estimate_extraction_cost(provider, plan, models, articles, avg, usage.get("requests_today", 0))
        custom_plan = plan not in launcher.PROVIDERS.get(provider, {}).get("plans", {})

        dlg = QDialog(self)
        dlg.setWindowTitle("Before Starting: Model and Cost")
        v = QVBoxLayout(dlg)
        basis = (f"{avg:.0f} records per article on average in this project's earlier extractions ({n_seen} articles)"
                 if n_seen else f"about {launcher.EST_DEFAULT_RECORDS} records per article (no earlier extraction yet)")
        info = QLabel(
            f"<b>{articles} article(s)</b> will be sent to the AI. With {basis}, each article takes about "
            f"<b>{rows[0]['per_article']} requests</b>: the record list, a completeness check, the records in "
            f"groups of {launcher.EST_RECORDS_PER_CALL} and the Evidence in groups of {launcher.EST_EVIDENCE_PER_CALL}. "
            f"That is about <b>{rows[0]['requests']:,} requests</b> and <b>{rows[0]['tokens'] / 1e6:.1f} million input "
            f"tokens</b> (estimate). Articles already read with this prompt come from the cache and cost nothing.<br>"
            f"Already used today: {usage.get('requests_today', 0)} request(s). Paid plans charge per token: check "
            f"your provider's price list."
            + ("<br><i>Custom plan: the times use your own rate limits for the current model.</i>" if custom_plan else "")
        )
        info.setWordWrap(True)
        info.setTextFormat(Qt.RichText)
        v.addWidget(info)
        plan_h = QHBoxLayout()
        plan_lbl = QLabel("Record list and completeness check with:")
        cmb_plan = QComboBox()
        cmb_plan.addItem("The same model (one model for everything)", "")
        for m in models:
            cmb_plan.addItem(m, m)
        cmb_plan.setToolTip(
            "A stronger model can list the article's records (and check that none is missing) while the model "
            "picked below fills the values and the Evidence. Each model has its own daily quota, so on a free plan "
            "the stronger model is used only for these 2 requests per article.")
        plan_h.addWidget(plan_lbl)
        plan_h.addWidget(cmb_plan, 1)
        v.addLayout(plan_h)
        second_h = QHBoxLayout()
        cmb_second = QComboBox()
        cmb_second.addItem("Off (one model extracts)", "")
        for m in models:
            cmb_second.addItem(m, m)
        cmb_second.setToolTip(
            "Double extraction: a second model extracts the same records again, from its own daily quota, and ALDET "
            "compares the two answers value by value. Disagreements go to the AI review (or to Review_Flags). It costs "
            f"about one request of the second model per {launcher.EST_RECORDS_PER_CALL} records.")
        second_h.addWidget(QLabel("Double extraction (check) with:"))
        second_h.addWidget(cmb_second, 1)
        v.addLayout(second_h)
        tbl = QTableWidget(len(rows), 4)
        tbl.setHorizontalHeaderLabels(["Model for values and Evidence", "Daily quota (requests)", "Days needed",
                                       "Minimum time at your RPM/TPM"])
        tbl.setSelectionBehavior(QAbstractItemView.SelectRows)
        tbl.setSelectionMode(QAbstractItemView.SingleSelection)
        tbl.setEditTriggers(QAbstractItemView.NoEditTriggers)
        tbl.verticalHeader().setVisible(False)
        days_note = QLabel("")
        days_note.setWordWrap(True)
        days_note.setObjectName("Muted")
        days_note.setMinimumHeight(36)

        row_days: List[int] = []

        def update_note() -> None:
            sel_rows = tbl.selectionModel().selectedRows()
            i = sel_rows[0].row() if sel_rows else 0
            plan_m = cmb_plan.currentData() or ""
            split = rows[i]["plan_requests"] if rows and plan_m else 0
            days_note.setText(
                (f"{plan_m} answers {split:,} of the requests (2 per article) from its own daily quota; the days "
                 f"needed are those of the slower of the two models. " if split else "")
                + (("More than one day: ALDET waits for each quota reset and goes on by itself (When: continue day "
                    "after day)." if self.cmb_ext_sched.currentIndex() == 6 else
                    "More than one day: choose \"continue day after day\" under When, and ALDET waits for each "
                    "quota reset and goes on by itself.") if row_days and row_days[i] > 1 else ""))

        def fill_table() -> None:
            nonlocal rows
            plan_m = cmb_plan.currentData() or ""
            rows = launcher.estimate_extraction_cost(provider, plan, models, articles, avg,
                                                     usage.get("requests_today", 0), plan_model=plan_m)
            sel_rows = tbl.selectionModel().selectedRows() if tbl.selectionModel() else []
            keep = sel_rows[0].row() if sel_rows else next(
                (i for i, r in enumerate(rows) if r["model"] == settings["model"]), 0)
            row_days.clear()
            for i, r in enumerate(rows):
                rpd = settings.get("rpd") if (custom_plan and r["model"] == settings["model"]) else r["rpd"]
                days = r["days"] if not custom_plan else max(1, -(-r["main_requests"] // max(1, int(rpd or 1))))
                row_days.append(days)
                mins = r["minutes"]
                label = r["model"] + ("  (current)" if r["model"] == settings["model"] else "")
                for j, val in enumerate([label, f"{rpd:,}", str(days) + (" (today)" if days == 1 else ""),
                                         f"{mins // 60} h {mins % 60:02d} min" if mins >= 60 else f"{mins} min"]):
                    tbl.setItem(i, j, QTableWidgetItem(val))
            tbl.selectRow(keep)
            update_note()

        fill_table()
        tbl.itemSelectionChanged.connect(update_note)
        cmb_plan.currentIndexChanged.connect(lambda _i: fill_table())
        tbl.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        tbl.horizontalHeader().setStretchLastSection(True)
        v.addWidget(tbl)
        v.addWidget(days_note)
        note = QLabel("With the AI review on, an article whose values fail a check takes one more request (none when nothing "
                      "is flagged). Stronger models extract more records and values but usually have smaller free quotas. "
                      "The model you pick is used for this run only; the AI & API Key step keeps your default.")
        note.setWordWrap(True)
        note.setObjectName("Muted")
        v.addWidget(note)
        btns = QHBoxLayout()
        btns.addStretch(1)
        b_cancel = QPushButton("Cancel")
        b_ok = QPushButton("Start with Selected Model")
        b_ok.setObjectName("PrimaryBtn")
        b_cancel.clicked.connect(dlg.reject)
        b_ok.clicked.connect(dlg.accept)
        btns.addWidget(b_cancel)
        btns.addWidget(b_ok)
        v.addLayout(btns)
        dlg.resize(800, 540)
        if dlg.exec() != QDialog.Accepted:
            return None
        sel = tbl.selectionModel().selectedRows()
        chosen = rows[sel[0].row()] if sel else rows[0]
        run_settings = dict(settings)
        if chosen["model"] != settings["model"]:
            run_settings["model"] = chosen["model"]
            run_settings["fallback_models"] = [m for m in settings.get("fallback_models", []) if m != chosen["model"]]
            if not custom_plan:
                run_settings.update(chosen["rates"])
        second_m = cmb_second.currentData() or ""
        if second_m and second_m != run_settings["model"]:
            run_settings["second_model"] = second_m
            run_settings["second_rates"] = launcher.plan_rates(provider, plan, second_m) if not custom_plan else {
                "rpm": int(settings.get("rpm") or 5), "tpm": int(settings.get("tpm") or 180000),
                "rpd": int(settings.get("rpd") or 250)}
        plan_m = cmb_plan.currentData() or ""
        if plan_m and plan_m != run_settings["model"]:
            run_settings["plan_model"] = plan_m
            run_settings["plan_rates"] = launcher.plan_rates(provider, plan, plan_m) if not custom_plan else {
                "rpm": int(settings.get("rpm") or 5), "tpm": int(settings.get("tpm") or 180000),
                "rpd": int(settings.get("rpd") or 250)}
        return run_settings

    def _weak_articles(self, prompt_path: Path) -> Dict[str, str]:
        """Articles of the prompt's current spreadsheet that the Quality_Report marks for re-extraction."""
        xlsx_n = launcher.get_current_output_filenames(prompt_path)[0]
        return aldet_shared.weak_articles_in_report(launcher.RESULTS_DIR / xlsx_n) if xlsx_n else {}

    def _ask_about_duplicates(self, prompt_path: Path, state_file: Path) -> bool:
        """Resuming a spreadsheet that already holds some of the articles still to extract: ask what to do.
        Returns False if the user cancels."""
        out_xlsx = launcher.RESULTS_DIR / launcher.get_current_output_filenames(prompt_path)[0]
        in_sheet = launcher.articles_in_output(out_xlsx)
        if not in_sheet:
            return True
        try:
            done = set(json.loads(state_file.read_text(encoding="utf-8")).get("processed_files", {}))
        except Exception:
            done = set()
        clash = [f.name for f in launcher._list_input_article_files(launcher.ARTICLES_DIR)
                 if f.name in in_sheet and f.name not in done]
        if not clash:
            return True
        box = QMessageBox(self)
        box.setWindowTitle("Articles Already in the Spreadsheet")
        box.setIcon(QMessageBox.Question)
        shown = "\n".join(f"• {n} ({in_sheet[n]})" for n in clash[:8]) + (f"\n• ... and {len(clash) - 8} more" if len(clash) > 8 else "")
        box.setText(f"{len(clash)} article(s) to extract are already in {out_xlsx.name}:\n\n{shown}\n\nWhat should ALDET do with them?")
        b_skip = box.addButton("Skip them", QMessageBox.AcceptRole)
        b_rep = box.addButton("Replace their rows", QMessageBox.AcceptRole)
        b_ver = box.addButton("Keep both", QMessageBox.AcceptRole)
        box.addButton(QMessageBox.Cancel)
        box.setDefaultButton(b_skip)
        box.exec()
        clicked = box.clickedButton()
        key = {b_skip: "skip", b_rep: "replace", b_ver: "version"}.get(clicked)
        if not key:
            return False
        self.cmb_ext_dup.setCurrentIndex(max(0, self.cmb_ext_dup.findData(key)))
        return True

    def action_start_extraction(self) -> None:
        if self.proc and self.proc.state() != QProcess.NotRunning:
            return
        try:
            settings = launcher.load_settings()
            reqs_ok, reqs = diagnostics.check_all_requirements(force_refresh=False, provider=settings["provider"])
            if not reqs_ok:
                missing_names = ", ".join(r["name"] for r in reqs if r["ok"] != "1")
                show_structured_error(
                    self,
                    "Pre-Extraction Environment Check",
                    f"Missing required components: {missing_names}",
                    open_logs_cb=self.open_developer_logs_tab,
                )
                self.switch_page(PAGE_REQUIREMENTS)
                return

            prompt_str = self.cmb_ext_prompt.currentData()
            if not prompt_str:
                QMessageBox.warning(self, "No Prompt Yet", "Create an extraction prompt in the Prompt Designer first.")
                self.switch_page(PAGE_DESIGNER)
                return
            prompt_path = Path(prompt_str)
            is_local = settings["provider"] == "custom" and any(
                h in (settings.get("base_url") or "").lower() for h in ("localhost", "127.0.0.1")
            )
            if not launcher.get_saved_api_key(settings["provider"]) and not is_local:
                show_structured_error(
                    self,
                    "Start Extraction",
                    f"No API key configured for {launcher.PROVIDERS[settings['provider']]['name']}.",
                    open_logs_cb=self.open_developer_logs_tab,
                )
                self.switch_page(PAGE_SETTINGS)
                return
            if not launcher._list_input_article_files(launcher.ARTICLES_DIR):
                QMessageBox.warning(
                    self,
                    "No Input Articles",
                    "Articles/ has no supported files yet. Add your PDF, Word or Excel files in the Articles step.",
                )
                self.switch_page(PAGE_ARTICLES)
                return

            state_file0 = launcher.get_prompt_state_file(prompt_path)
            redo_weak = self.cmb_ext_scope.currentIndex() == 3
            if redo_weak:
                weak = self._weak_articles(prompt_path)
                if not weak:
                    QMessageBox.information(
                        self, "Nothing to Re-extract",
                        "The Quality_Report of the current spreadsheet marks no article as incomplete or poorly "
                        "verified (or the spreadsheet has no Quality_Report yet).")
                    return
                self.cmb_ext_mode.setCurrentIndex(0)  # same spreadsheet: only these articles' rows are replaced
            done0 = 0 if self.cmb_ext_mode.currentIndex() == 1 else launcher.get_resume_count(state_file0)
            if (not redo_weak and self.cmb_ext_mode.currentIndex() == 0 and done0 > 0
                    and not self._ask_about_duplicates(prompt_path, state_file0)):
                return
            run_settings = self._confirm_model_and_cost(settings, self._pending_article_count(state_file0, done0))
            if run_settings is None:
                return
            settings = run_settings

            self.ext_log.clear()
            diagnostics.ensure_logs_dir()
            launcher.PROJECT_LOGS_DIR.mkdir(parents=True, exist_ok=True)
            ts_log = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
            self._ext_log_file_path = launcher.PROJECT_LOGS_DIR / f"extraction_{prompt_path.stem}_{ts_log}.log"
            self.lbl_ext_log_path.setText(
                f"<a href='log' style='color:#38BDF8;'>Open the full log file</a> "
                f"({html_escape(self._ext_log_file_path.name)})"
            )
            self._ext_last_eta = "calculating..."
            self.lbl_ext_action.setText(f"Building extraction script for '{prompt_path.name}'...")
            self.lbl_ext_eta.setText("ETA: calculating...")

            script_path = launcher.GENERATED_SCRIPTS_DIR / f"extract_{prompt_path.stem}.py"
            self._append_log_line(f"▸ Building extraction script from '{prompt_path.name}' ({settings['provider']} / {settings['model']})...")
            QApplication.processEvents()
            if not launcher.generate_script_from_prompt(prompt_path, script_path, settings):
                raise RuntimeError(f"Could not generate extraction script from '{prompt_path.name}'.")

            state_file = launcher.get_prompt_state_file(prompt_path)
            failed_file = launcher.get_prompt_failed_file(prompt_path)
            total_articles = len(launcher._list_input_article_files(launcher.ARTICLES_DIR))
            done_already = 0 if self.cmb_ext_mode.currentIndex() == 1 else launcher.get_resume_count(state_file)
            self._ext_pause_state = ""
            self._ext_state_file = state_file
            self._ext_failed_file = failed_file
            self._ext_saved_n, self._ext_total_n = min(done_already, total_articles), total_articles
            new_extraction = self.cmb_ext_mode.currentIndex() == 1 or done_already == 0
            self._ext_output_name = launcher.choose_output_for_run(prompt_path, new_extraction)
            self._update_extract_output_preview()
            self._set_saved_label("already saved before this run" if done_already else "")
            if total_articles > 0:
                self.ext_progress.setRange(0, total_articles)
                self.ext_progress.setValue(min(done_already, total_articles))
                pct0 = (min(done_already, total_articles) / total_articles) * 100.0
                self.ext_progress.setFormat(
                    f"Total Progress: {done_already} / {total_articles} articles ({pct0:.1f}%) · ETA: calculating..."
                )
            args = [
                "--input-dir", str(launcher.ARTICLES_DIR),
                "--output", str(launcher.RESULTS_DIR / self._ext_output_name),
                "--state-file", str(state_file),
                "--failed-file", str(failed_file),
                "--provider", str(settings["provider"]),
                "--model", str(settings["model"]),
                "--fallback-models", ",".join(settings.get("fallback_models", [])),
                "--rpm", str(settings["rpm"]),
                "--tpm", str(settings["tpm"]),
                "--daily-limit", str(settings["rpd"]),
            ]
            if settings.get("base_url"):
                args.extend(["--base-url", str(settings["base_url"])])
            args.append("--trim-references" if self.chk_trim_refs.isChecked() else "--no-trim-references")
            if not self.chk_article_cache.isChecked():
                args.append("--no-article-cache")
            args.extend(["--workers", str(self.spn_parallel.value())])
            args.extend(["--on-duplicate", str(self.cmb_ext_dup.currentData() or "skip")])
            if settings.get("plan_model") and settings["plan_model"] != settings["model"]:
                args.extend(["--plan-model", str(settings["plan_model"]),
                             "--plan-rpm", str(settings["plan_rates"]["rpm"]),
                             "--plan-tpm", str(settings["plan_rates"]["tpm"]),
                             "--plan-daily-limit", str(settings["plan_rates"]["rpd"])])
            if settings.get("second_model") and settings["second_model"] != settings["model"]:
                args.extend(["--second-model", str(settings["second_model"]),
                             "--second-rpm", str(settings["second_rates"]["rpm"]),
                             "--second-daily-limit", str(settings["second_rates"]["rpd"])])
            if not self.chk_ext_review.isChecked():
                args.append("--no-review")
            if self.cmb_ext_mode.currentIndex() == 1:
                args.append("--reset-state")
            scope_idx = self.cmb_ext_scope.currentIndex()
            if scope_idx == 1:
                args.extend(["--max-articles", str(self.spn_pilot_n.value())])
            elif scope_idx == 2:
                args.append("--retry-failed-only")
            elif scope_idx == 3:
                args.append("--redo-weak")

            sched_idx = self.cmb_ext_sched.currentIndex()
            now = datetime.datetime.now()
            if sched_idx == 1:
                stop_dt = now + datetime.timedelta(hours=self.spn_sched_hrs.value())
                args.extend(["--stop-at", stop_dt.strftime("%Y-%m-%d %H:%M")])
            elif sched_idx == 2:
                chosen_dt = self.dt_sched_start.dateTime().toPython()
                if chosen_dt > now:
                    args.extend(["--start-at", chosen_dt.strftime("%Y-%m-%d %H:%M")])
            elif sched_idx == 3:
                best_dt = launcher.get_next_best_api_window_local().replace(tzinfo=None)
                if best_dt > now:
                    args.extend(["--start-at", best_dt.strftime("%Y-%m-%d %H:%M")])
            elif sched_idx == 4:
                t23 = datetime.datetime.combine(now.date(), datetime.time(23, 0))
                if t23 > now:
                    args.extend(["--start-at", t23.strftime("%Y-%m-%d %H:%M")])
                s06 = datetime.datetime.combine(now.date() + datetime.timedelta(days=1), datetime.time(6, 0))
                args.extend(["--stop-at", s06.strftime("%Y-%m-%d %H:%M")])
            elif sched_idx == 5:
                r_dt, _ = launcher._next_quota_reset_local(settings["provider"])
                r_start = (r_dt + datetime.timedelta(minutes=5)).replace(tzinfo=None)
                args.extend(["--start-at", r_start.strftime("%Y-%m-%d %H:%M")])
            elif sched_idx == 6:
                args.append("--wait-for-quota")

            launcher.load_env_file()
            self.proc = QProcess(self)
            # Run inside the project folder: the extractor's relative paths (Results/, _internal/state/)
            # then land in this project.
            self.proc.setWorkingDirectory(str(launcher.PROJECT_DIR))
            env = QProcessEnvironment.systemEnvironment()
            for k, v in os.environ.items():
                env.insert(k, v)
            env.insert("PYTHONUNBUFFERED", "1")
            # The generated script imports aldet_shared from ALDET's source folder.
            env.insert("PYTHONPATH", os.pathsep.join(p for p in (str(app_paths.SRC_DIR), os.environ.get("PYTHONPATH", "")) if p))
            env.insert("ALDET_ERROR_LOG", str(diagnostics.ERROR_LOG_FILE))
            # Pause requests go through a file: signals cannot reach a windowless process on Windows.
            self._ext_pause_file = launcher.STATE_DIR / "pause_request.txt"
            self._ext_pause_file.write_text("", encoding="utf-8")
            env.insert("ALDET_PAUSE_FILE", str(self._ext_pause_file))
            self._ext_out_decoder.reset()
            self._ext_out_partial = ""
            self.proc.setProcessEnvironment(env)
            self.proc.setProcessChannelMode(QProcess.MergedChannels)
            self.proc.readyReadStandardOutput.connect(self._on_proc_output)
            self.proc.finished.connect(self._on_proc_finished)

            self.btn_start_ext.setVisible(False)
            self._reset_pause_button()
            self.btn_pause_ext.setVisible(True)
            self.lbl_ext_action.setText("Extraction running...")
            cmd = app_paths.python_command(script_path, *args)
            self.proc.start(cmd[0], cmd[1:])
        except Exception as e:
            show_structured_error(self, "Start Extraction", e, exc=e, open_logs_cb=self.open_developer_logs_tab)

    def _on_proc_output(self) -> None:
        if not self.proc:
            return
        # Chunks may end inside a line or a multi-byte character: keep the rest for the next chunk.
        data = self._ext_out_partial + self._ext_out_decoder.decode(bytes(self.proc.readAllStandardOutput()))
        held = "\r" if data.endswith("\r") else ""  # may be the first half of "\r\n"
        lines = _LINE_BREAK_RE.split(data[: len(data) - len(held)])
        self._ext_out_partial = lines.pop() + held
        self._append_log_lines(lines)

    def _append_log_lines(self, lines: List[str]) -> None:
        should_refresh_usage = False
        self._write_full_extract_log_lines(lines)
        for line in lines:
            self._append_log_line(line, to_file=False)
            if "AI response received" in line or "Saved '" in line or "Daily Quota" in line:
                should_refresh_usage = True
        if should_refresh_usage:
            self._refresh_top_ai_badge()

    def _reset_pause_button(self) -> None:
        self.btn_pause_ext.setText("Pause Safely")
        self.btn_pause_ext.setObjectName("")
        self.btn_pause_ext.setEnabled(True)
        self.btn_pause_ext.style().unpolish(self.btn_pause_ext)
        self.btn_pause_ext.style().polish(self.btn_pause_ext)

    def _send_pause_signal(self) -> bool:
        """One more line in the pause file = one press of Pause for the running script (all systems)."""
        if not self._ext_pause_file:
            return False
        try:
            with open(self._ext_pause_file, "a", encoding="utf-8") as f:
                f.write("pause\n")
            return True
        except OSError:
            return False

    def action_pause_extraction(self) -> None:
        if not self.proc or self.proc.state() == QProcess.NotRunning:
            return
        if self._ext_pause_state == "":
            if not self._send_pause_signal():
                self.proc.terminate()
                return
            self._ext_pause_state = "pausing"
            self._append_log_line("! Pause requested — no new article will start; articles in progress are finished and saved.")
            self.lbl_ext_action.setText(self._pausing_message())
            self.ext_progress.setFormat(self.ext_progress.format().replace("Total Progress: ", "Pausing — "))
            # Second click: stop at once (articles in progress are redone on resume).
            self.btn_pause_ext.setText("Stop Now")
            self.btn_pause_ext.setObjectName("DangerBtn")
            self.btn_pause_ext.setToolTip("Stops immediately. Articles in progress are not saved and will be extracted again when you resume.")
            self.btn_pause_ext.style().unpolish(self.btn_pause_ext)
            self.btn_pause_ext.style().polish(self.btn_pause_ext)
            return
        if self._ext_pause_state == "pausing":
            box = QMessageBox(self)
            box.setWindowTitle("Stop Now?")
            box.setIcon(QMessageBox.Warning)
            box.setText("Stop the extraction immediately?")
            box.setInformativeText(
                f"The {self._ext_saved_n} article(s) already saved are kept. The article(s) in progress are not saved "
                "and will be extracted again when you resume.\n\nTo lose nothing, keep waiting: the pause finishes them first."
            )
            b_stop = box.addButton("Stop Now", QMessageBox.DestructiveRole)
            box.addButton("Keep Waiting", QMessageBox.RejectRole)
            box.exec()
            if box.clickedButton() != b_stop or not self.proc or self.proc.state() == QProcess.NotRunning:
                return
            self._ext_pause_state = "stopping"
            self.btn_pause_ext.setEnabled(False)
            self.lbl_ext_action.setText("Stopping now...")
            if not self._send_pause_signal():
                self.proc.kill()

    def _failed_article_names(self) -> List[str]:
        try:
            if self._ext_failed_file and self._ext_failed_file.exists():
                return list(json.loads(self._ext_failed_file.read_text(encoding="utf-8")).keys())
        except Exception:
            pass
        return []

    def _warn_failed_articles(self, failed: List[str], saved: int, total: int) -> None:
        box = QMessageBox(self)
        box.setWindowTitle("Extraction Finished with Errors")
        box.setIcon(QMessageBox.Warning)
        box.setText(f"{len(failed) or 'Some'} article(s) could not be extracted and are NOT in the Excel file.")
        names = "\n".join(f"• {n}" for n in failed[:12]) + (f"\n• ... and {len(failed) - 12} more" if len(failed) > 12 else "")
        box.setInformativeText(
            f"{saved} of {total} articles are saved. ALDET already tried these again automatically; the reason is in the "
            "detailed log (usually the AI server was busy).\n\n"
            + (names + "\n\n" if names else "")
            + "Try Again Now extracts only these; articles already saved are not redone."
        )
        b_retry = box.addButton("Try Again Now", QMessageBox.AcceptRole)
        box.addButton("Later", QMessageBox.RejectRole)
        box.setDefaultButton(b_retry)
        box.exec()
        if box.clickedButton() == b_retry:
            prev_scope = self.cmb_ext_scope.currentIndex()
            self.cmb_ext_mode.setCurrentIndex(0)  # resume: keep what is saved
            self.cmb_ext_scope.setCurrentIndex(2)  # only the failed articles
            self.action_start_extraction()
            self.cmb_ext_scope.setCurrentIndex(prev_scope)

    def _notify_extraction_done(self, saved: int, total: int, remaining: int) -> None:
        box = QMessageBox(self)  # AttentionNotifier flashes the taskbar if ALDET is in the background
        box.setWindowTitle("Extraction Finished")
        box.setIcon(QMessageBox.Information)
        box.setText("✓ The extraction finished and everything is OK.")
        info = f"{saved} of {total} articles were extracted and saved in the Excel table, with no errors."
        if remaining:
            info += f"\n\n{remaining} article(s) were not part of this run (e.g. a pilot test); Start Extraction continues with them."
        info += f"\n\nNext: check the AI's work in {step_label(PAGE_AUDIT)}."
        box.setInformativeText(info)
        b_view = box.addButton("View Result", QMessageBox.ActionRole)
        b_audit = box.addButton(f"Go to {step_name(PAGE_AUDIT)}", QMessageBox.ActionRole)
        b_ok = box.addButton("OK", QMessageBox.AcceptRole)
        box.setDefaultButton(b_ok)
        box.exec()
        if box.clickedButton() == b_view:
            self._open_extract_result()
        elif box.clickedButton() == b_audit:
            self.switch_page(PAGE_AUDIT)

    def _on_proc_finished(self, exit_code: int, _status: Any) -> None:
        tail = self._ext_out_partial + self._ext_out_decoder.decode(b"", final=True)
        self._ext_out_partial = ""
        if tail.strip():
            self._append_log_lines([tail])
        self._ext_pause_file = None
        self.btn_start_ext.setVisible(True)
        self.btn_pause_ext.setVisible(False)
        self._reset_pause_button()
        if self._ext_state_file:
            self._ext_saved_n = min(launcher.get_resume_count(self._ext_state_file), self._ext_total_n or 10**9)
        saved, total = self._ext_saved_n, self._ext_total_n
        remaining = max(0, total - saved)
        log_tail = self.ext_log.toPlainText()[-4000:]
        if self.ext_progress.maximum() == 0 or total == 0:
            self.ext_progress.setRange(0, 100)
            self.ext_progress.setValue(100 if exit_code == 0 else 0)
        else:
            self.ext_progress.setRange(0, total)
            self.ext_progress.setValue(min(saved, total))
        counts = f"{saved} / {total} articles saved" if total else ""
        if exit_code == 130 or self._ext_pause_state == "stopping":
            self.ext_progress.setFormat(f"Stopped — {counts}")
            self.lbl_ext_action.setText(
                f"Stopped immediately. {saved} of {total} articles are saved. Articles that were in progress were not saved; "
                "click Start Extraction to continue — they will be extracted again."
            )
        elif "EXTRACTION PAUSED SAFELY" in log_tail or self._ext_pause_state == "pausing":
            self.ext_progress.setFormat(f"Paused — {counts}")
            self.lbl_ext_action.setText(
                f"Paused safely. {saved} of {total} articles are saved; nothing was lost. "
                f"Click Start Extraction to continue with the {remaining} remaining."
            )
        elif "EXTRACTION FINISHED WITH ERRORS" in log_tail:
            failed = self._failed_article_names()
            n_failed = len(failed) or remaining
            self.ext_progress.setFormat(f"Finished with errors — {counts} · {n_failed} failed")
            self.lbl_ext_action.setText(
                f"⚠ Finished with errors: {n_failed} article(s) could not be extracted, even after automatic retries. "
                f"{saved} of {total} articles are saved. Click Start Extraction to try them again."
            )
            QTimer.singleShot(0, lambda: self._warn_failed_articles(failed, saved, total))
        elif "DAILY API LIMIT REACHED" in log_tail:
            self.ext_progress.setFormat(f"Daily limit reached — {counts}")
            self.lbl_ext_action.setText(f"Daily API limit reached. {saved} of {total} articles are saved; resume tomorrow.")
        elif "SCHEDULED STOP TIME REACHED" in log_tail:
            self.ext_progress.setFormat(f"Scheduled stop — {counts}")
            self.lbl_ext_action.setText(f"Scheduled stop time reached. {saved} of {total} articles are saved.")
        elif exit_code == 0 and "EXTRACTION SESSION COMPLETE" in log_tail:
            self.ext_progress.setFormat(f"✓ Finished — {counts}" if counts else "✓ Finished")
            left_txt = f" {remaining} article(s) are still left for a later run." if remaining else ""
            self.lbl_ext_action.setText(
                f"✓ Extraction finished successfully. {saved} of {total} articles are saved in the Excel table "
                f"with no errors.{left_txt}"
            )
            QTimer.singleShot(0, lambda: self._notify_extraction_done(saved, total, remaining))
        elif exit_code == 0:
            self.ext_progress.setFormat(f"Finished — {counts}" if counts else "Finished")
        else:
            self.ext_progress.setFormat(f"Stopped (code {exit_code}) — {counts}")
        self._set_saved_label()
        self.lbl_ext_eta.setText("")
        # Outcomes that show no dialog (paused, stopped, daily limit...) still deserve a heads-up.
        self.attention.request("ALDET — Extraction", self.ext_progress.format() or "The extraction stopped.")
        self._ext_pause_state = ""
        self.refresh_extract_page()
        self._refresh_top_ai_badge()
        if exit_code not in (0, 130):
            tail = self.ext_log.toPlainText()[-600:]
            show_structured_error(
                self,
                f"Extraction Process (Exit Code {exit_code})",
                tail or f"Extraction process exited with code {exit_code}.",
                open_logs_cb=self.open_developer_logs_tab,
            )

    # ==========================================================================
    # PAGE 6: STEP 06 · HUMAN AUDIT & RESULTS
    # ==========================================================================

    def _build_audit_page(self) -> QWidget:
        container = QWidget()
        lay = QVBoxLayout(container)
        lay.setContentsMargins(SPACE["page_x"], SPACE["page_y"], SPACE["page_x"], SPACE["page_y"])
        lay.setSpacing(12)

        _page_header(lay, PAGE_AUDIT, "Open your Excel table. To check the AI's work, ALDET can add an 'Audit' sheet with a "
                     "random sample of rows for you to compare against the articles.")
        how = QLabel(
            "<b>Pilot check, column by column:</b> click <b>Create Audit Sheet</b>, then <b>Review Audit</b>: each "
            "sampled row is shown beside its article (search it, switch to the supplements). Correct the wrong values, "
            "add a note to a column or to the whole row, and click <b>Mark Audited &amp; Next</b>. Then click "
            "<b>Column Accuracy</b>: ALDET compares each reviewed row with the AI's original and shows which columns "
            "need a better rule; <b>Improve Prompt with AI</b> there proposes new rules from the errors and your notes, "
            "and you choose which ones go into the prompt. "
            "<span style='color:#94A3B8;'>You can also review the Audit sheet in Excel: correct the cells, set "
            "<i>Audit_Status</i> to VERIFIED or DIVERGENT, save and close it.</span>"
        )
        how.setTextFormat(Qt.RichText)
        how.setWordWrap(True)
        how.setObjectName("Muted")
        lay.addWidget(how)

        card = _make_card()
        cg = QGridLayout(card)
        cg.setContentsMargins(16, 14, 16, 14)
        cg.setSpacing(10)
        self.cmb_audit_xlsx = FitComboBox()
        self.cmb_audit_xlsx.currentIndexChanged.connect(self._preview_selected_workbook_summary)
        self.spn_audit_pct = QSpinBox()
        self.spn_audit_pct.setRange(1, 100)
        self.spn_audit_pct.setValue(20)
        self.spn_audit_pct.setSuffix(" %")
        self.spn_audit_seed = QSpinBox()
        self.spn_audit_seed.setRange(1, 999999)
        self.spn_audit_seed.setValue(42)

        self.spn_audit_seed.setToolTip("The same number always picks the same rows (reproducible sample).")
        self.spn_audit_pct.setMaximumWidth(110)
        self.spn_audit_seed.setMaximumWidth(120)
        btn_open_wb = QPushButton("Open in Excel")
        btn_open_wb.clicked.connect(self.action_open_selected_audit_wb)
        btn_run_aud = QPushButton("Create Audit Sheet")
        btn_run_aud.clicked.connect(self.action_run_audit)
        btn_review = QPushButton("Review Audit")
        btn_review.setObjectName("PrimaryBtn")
        btn_review.setToolTip("Check the Audit rows here, each one beside its article and supplements.")
        btn_review.clicked.connect(self.action_review_audit)
        btn_acc = QPushButton("Column Accuracy")
        btn_acc.setToolTip("Compare the reviewed Audit rows with the AI's original rows: accuracy of every column.")
        btn_acc.clicked.connect(self.action_column_accuracy)

        cg.addWidget(QLabel("Workbook:"), 0, 0)
        cg.addWidget(self.cmb_audit_xlsx, 0, 1, 1, 5)
        cg.addWidget(btn_open_wb, 0, 6)
        cg.addWidget(QLabel("Audit sample:"), 1, 0)
        cg.addWidget(self.spn_audit_pct, 1, 1)
        cg.addWidget(QLabel("Seed:"), 1, 2)
        cg.addWidget(self.spn_audit_seed, 1, 3)
        cg.addWidget(btn_run_aud, 1, 4)
        cg.addWidget(btn_review, 1, 5)
        cg.addWidget(btn_acc, 1, 6)
        cg.setColumnStretch(1, 1)
        lay.addWidget(card)

        self.tbl_summary_preview = QTableWidget(0, 4)
        self.tbl_summary_preview.setAlternatingRowColors(True)
        self.tbl_summary_preview.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tbl_summary_preview.setHorizontalHeaderLabels(["Metric / Column", "Value / Filled", "Notes / Missing", "Details / %"])
        self.tbl_summary_preview.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.tbl_summary_preview.setMinimumHeight(260)
        lay.addWidget(self.tbl_summary_preview, 1)
        return _wrap_vertical_scroll(container)

    def refresh_audit_page(self) -> None:
        self.cmb_audit_xlsx.clear()
        xlsx_files = sorted(
            [p for p in launcher.RESULTS_DIR.glob("*.xlsx") if not p.name.startswith(".") and not p.name.startswith("~$") and not p.name.endswith(".tmp.xlsx")],
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for p in xlsx_files:
            kb = p.stat().st_size / 1024.0
            self.cmb_audit_xlsx.addItem(f"{p.name}  ({kb:.1f} KB)", str(p))
        self._preview_selected_workbook_summary()

    def _preview_selected_workbook_summary(self) -> None:
        self.tbl_summary_preview.setRowCount(0)
        p_str = self.cmb_audit_xlsx.currentData()
        if not p_str or not Path(p_str).exists():
            return
        try:
            import openpyxl
            wb = openpyxl.load_workbook(p_str, read_only=True, data_only=True)
            try:
                if "Summary" not in wb.sheetnames:
                    return
                ws = wb["Summary"]
                for row in ws.iter_rows(min_row=2, values_only=True):
                    vals = [str(v) if v is not None else "" for v in (list(row) + ["", "", "", ""])[:4]]
                    if not any(vals):
                        continue
                    r = self.tbl_summary_preview.rowCount()
                    self.tbl_summary_preview.insertRow(r)
                    for c_i, txt in enumerate(vals):
                        self.tbl_summary_preview.setItem(r, c_i, QTableWidgetItem(txt))
            finally:
                wb.close()
        except Exception as e:
            show_structured_error(self, "Read Workbook Summary", e, exc=e, open_logs_cb=self.open_developer_logs_tab)

    def action_run_audit(self) -> None:
        try:
            p_str = self.cmb_audit_xlsx.currentData()
            if not p_str or not Path(p_str).exists():
                QMessageBox.warning(self, "No Workbook Selected", "Select an existing .xlsx workbook first.")
                return
            reviewed = self._reviewed_audit_rows(Path(p_str))
            if reviewed and QMessageBox.question(
                self, "Replace Reviewed Audit?",
                f"The Audit sheet of '{Path(p_str).name}' already has {reviewed} reviewed row(s) (VERIFIED or DIVERGENT).\n\n"
                "Creating a new Audit sheet replaces it and those reviews are lost. Continue?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            ) != QMessageBox.Yes:
                return
            ok = launcher.run_standalone_excel_audit(Path(p_str), percent=self.spn_audit_pct.value(), seed=self.spn_audit_seed.value())
            self._preview_selected_workbook_summary()
            if ok:
                QMessageBox.information(self, "Audit Sheet Ready", f"Generated {self.spn_audit_pct.value()}% Human Audit sheet in '{Path(p_str).name}'.")
            else:
                QMessageBox.warning(self, "Audit Notice", "Could not generate Audit sheet — verify that 'Database' contains extracted rows and the file is closed in Excel.")
        except Exception as e:
            show_structured_error(self, "Generate Human Audit Sheet", e, exc=e, open_logs_cb=self.open_developer_logs_tab)

    @staticmethod
    def _reviewed_audit_rows(path: Path) -> int:
        """Rows of the workbook's Audit sheet already marked VERIFIED or DIVERGENT (0 if none or unreadable)."""
        try:
            import openpyxl
            wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
            try:
                if "Audit" not in wb.sheetnames:
                    return 0
                rows = wb["Audit"].iter_rows(values_only=True)
                headers = [str(h or "") for h in next(rows, [])]
                if "Audit_Status" not in headers:
                    return 0
                i = headers.index("Audit_Status")
                return sum(1 for r in rows if len(r) > i and str(r[i] or "").strip().upper() in ("VERIFIED", "DIVERGENT"))
            finally:
                wb.close()
        except Exception:
            return 0

    def action_review_audit(self) -> None:
        """Opens the Review Audit window for the selected workbook's Audit sheet."""
        p_str = self.cmb_audit_xlsx.currentData()
        if not p_str or not Path(p_str).exists():
            QMessageBox.warning(self, "No Workbook Selected", "Select an existing .xlsx workbook first.")
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            from audit_review import AuditReviewDialog
            dlg = AuditReviewDialog(Path(p_str), launcher.ARTICLES_DIR, self)
        except ValueError as e:
            QMessageBox.information(self, "No Audit Sheet", str(e))
            return
        except PermissionError:
            QMessageBox.warning(self, "Workbook Is Open", "Close the workbook in Excel first, then click Review Audit again.")
            return
        except Exception as e:
            show_structured_error(self, "Review Audit", e, exc=e, open_logs_cb=self.open_developer_logs_tab)
            return
        finally:
            QApplication.restoreOverrideCursor()
        MainWindow._polish_interaction(dlg)
        dlg.exec()
        self._preview_selected_workbook_summary()

    def action_column_accuracy(self) -> None:
        """Pilot check: accuracy of every column from the reviewed Audit rows, saved as a sheet and shown here."""
        p_str = self.cmb_audit_xlsx.currentData()
        if not p_str or not Path(p_str).exists():
            QMessageBox.warning(self, "No Workbook Selected", "Select an existing .xlsx workbook first.")
            return
        path = Path(p_str)
        try:
            import openpyxl
            wb = openpyxl.load_workbook(path)
            try:
                if "Audit" not in wb.sheetnames:
                    QMessageBox.information(self, "No Audit Sheet", "Click Create Audit Sheet first, then review its rows in Excel.")
                    return
                overview, rows = aldet_shared.compute_column_accuracy(wb)
                if not overview["reviewed_records"]:
                    QMessageBox.information(
                        self, "Nothing Reviewed Yet",
                        "No Audit row is marked VERIFIED or DIVERGENT yet.\n\nIn Excel, correct the wrong cells of each "
                        "Audit row, set Audit_Status, save and close the file, then click Column Accuracy again.",
                    )
                    return
                rules = aldet_shared.dictionary_rules(wb)
                notes = audit_session.review_notes(wb)
                aldet_shared.write_accuracy_sheet(wb, rows)
                saved = True
                try:
                    tmp = path.with_suffix(".tmp.xlsx")
                    wb.save(tmp)
                    os.replace(tmp, path)
                except PermissionError:
                    saved = False
            finally:
                wb.close()
        except Exception as e:
            show_structured_error(self, "Column Accuracy", e, exc=e, open_logs_cb=self.open_developer_logs_tab)
            return
        self._show_accuracy_dialog(path, overview, rows, rules, saved, notes)

    def _show_accuracy_dialog(self, path: Path, overview: Dict[str, Any], rows: List[Dict[str, Any]],
                              rules: Dict[str, str], saved: bool, notes: Optional[Dict[str, Any]] = None) -> None:
        dlg = QDialog(self)
        dlg.setWindowTitle(f"Column Accuracy — {path.name}")
        dlg.resize(1000, 640)
        dl = QVBoxLayout(dlg)
        counts = overview["status_counts"]
        pending = sum(v for k, v in counts.items() if k not in ("VERIFIED", "DIVERGENT"))
        acc = overview["cell_accuracy_%"]
        head = QLabel(
            f"<b>{overview['reviewed_records']}</b> reviewed record(s) · {pending} still pending · "
            f"overall cell accuracy <b>{acc if acc is not None else '—'}%</b> · "
            f"<b>{overview['columns_below_90']}</b> column(s) below 90%."
            + (f"<br><span style='color:#FBBF24;'>{overview['unmatched']} Audit row(s) had no matching Database row "
               "and were skipped.</span>" if overview["unmatched"] else "")
            + ("<br>Saved as the <b>Column_Accuracy</b> sheet of the workbook." if saved else
               "<br><span style='color:#FBBF24;'>The workbook is open in Excel, so the Column_Accuracy sheet was not "
               "saved. Close it and click Column Accuracy again to keep it.</span>")
            + "<br><b>Improve Prompt with AI</b> asks your AI for better rules for the weakest columns, from these "
              "errors and your review notes; you choose which ones go into the prompt, then run a new pilot."
        )
        head.setTextFormat(Qt.RichText)
        head.setWordWrap(True)
        dl.addWidget(head)
        cols = ["Column", "Audited_records", "Accuracy_%", "Wrong_value", "Missed", "Invented", "Examples"]
        tbl = QTableWidget(len(rows), len(cols))
        tbl.setHorizontalHeaderLabels(["Column", "Records", "Accuracy %", "Wrong", "Missed", "Invented", "Error examples (AI → correct)"])
        tbl.setEditTriggers(QAbstractItemView.NoEditTriggers)
        tbl.setAlternatingRowColors(True)
        for r, d in enumerate(rows):
            for c, key in enumerate(cols):
                it = QTableWidgetItem(str(d.get(key, "")))
                if key == "Accuracy_%" and d["Accuracy_%"] < 90:
                    it.setForeground(QColor("#F87171" if d["Accuracy_%"] < 70 else "#FBBF24"))
                if key in ("Column", "Examples"):
                    it.setToolTip(str(d.get(key, "")) + (f"\n\nRule: {rules[d['Column']]}" if d["Column"] in rules else ""))
                tbl.setItem(r, c, it)
        hh = tbl.horizontalHeader()
        for c in range(6):
            hh.setSectionResizeMode(c, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(6, QHeaderView.Stretch)
        dl.addWidget(tbl, 1)
        btns = QHBoxLayout()
        b_improve = QPushButton("Improve Prompt with AI")
        b_improve.setObjectName("PrimaryBtn")
        b_improve.setToolTip("Sends the weakest columns, their current rules, the errors and your review notes to "
                             "your AI, then shows the proposed rules for you to accept or not.")
        b_improve.clicked.connect(lambda: self._improve_prompt_with_ai(dlg, path, overview, rows, rules, notes))
        b_open = QPushButton("Open in Excel")
        b_open.clicked.connect(lambda: _open_local_path(path))
        b_close = QPushButton("Close")
        b_close.clicked.connect(dlg.accept)
        btns.addWidget(b_improve)
        btns.addWidget(b_open)
        btns.addStretch(1)
        btns.addWidget(b_close)
        dl.addLayout(btns)
        MainWindow._polish_interaction(dlg)
        dlg.exec()

    def _improve_prompt_with_ai(self, dlg: QDialog, path: Path, overview: Dict[str, Any], rows: List[Dict[str, Any]],
                                rules: Dict[str, str], notes: Optional[Dict[str, Any]]) -> None:
        """Column Accuracy → AI-proposed rules → accepted ones written into the prompt, which is
        rebuilt (prompt file and extraction script) and selected on the Extraction page."""
        from prompt_improve_dialog import improve_prompt

        try:
            prompt = improve_prompt(dlg, path, overview, rows, rules, notes)
            if prompt is None:
                return
            settings = launcher.load_settings()
            script_path = launcher.GENERATED_SCRIPTS_DIR / f"extract_{prompt.stem}.py"
            launcher.generate_script_from_prompt(prompt, script_path, settings)
        except Exception as e:
            show_structured_error(dlg, "Improve Prompt with AI", e, exc=e, open_logs_cb=self.open_developer_logs_tab)
            return
        self._ext_pick_prompt = prompt
        self.refresh_wizard_prompt_selector()
        reloaded = False
        if self.wizard_filename == prompt.name and not self._wizard_is_dirty():
            cfg = prompt_builder.get_default_config()
            cfg.update(json.loads(prompt.with_suffix(".config.json").read_text(encoding="utf-8")))
            self.wizard_cfg = cfg
            self._load_cfg_into_wizard_widgets()
            self._wiz_saved_sig = self._wizard_signature()
            self._refresh_wizard_save_status()
            reloaded = True
        box = QMessageBox(dlg)
        box.setWindowTitle("Prompt Improved")
        box.setIcon(QMessageBox.Information)
        box.setText(f"The new rules are in Prompts/{prompt.name}, and its extraction script is rebuilt.")
        box.setInformativeText(
            "Run a new pilot extraction with it, then audit again to see whether accuracy improved."
            + ("" if reloaded or self.wizard_filename != prompt.name else
               "\n\nThe Prompt Designer has unsaved changes to this prompt: saving them there would replace the new rules.")
        )
        b_run = box.addButton("Go to Run Extraction", QMessageBox.AcceptRole)
        box.addButton("Stay Here", QMessageBox.RejectRole)
        box.setDefaultButton(b_run)
        box.exec()
        if box.clickedButton() == b_run:
            dlg.accept()
            self.switch_page(PAGE_EXTRACTION)

    def action_open_selected_audit_wb(self) -> None:
        p_str = self.cmb_audit_xlsx.currentData()
        if p_str and Path(p_str).exists():
            _open_local_path(Path(p_str))

    # ==========================================================================
    # PAGE 7: FREE API BEST HOURS & QUOTA RESET HEATMAP
    # ==========================================================================

    def _build_hours_page(self) -> QWidget:
        container = QWidget()
        lay = QVBoxLayout(container)
        lay.setContentsMargins(SPACE["page_x"], SPACE["page_y"], SPACE["page_x"], SPACE["page_y"])
        lay.setSpacing(14)

        t = QLabel(step_label(PAGE_HOURS))
        t.setObjectName("PageTitle")
        self.lbl_hrs_sub = QLabel("")
        self.lbl_hrs_sub.setObjectName("PageSubtitle")
        self.lbl_hrs_sub.setWordWrap(True)
        lay.addWidget(t)
        lay.addWidget(self.lbl_hrs_sub)

        res_grid = QGridLayout()
        res_grid.setSpacing(12)
        c_gem = _make_card("AccentCard")
        cg_l = QVBoxLayout(c_gem)
        cg_t = QLabel("Google Gemini Free Tier Reset (00:00 Pacific Time)")
        cg_t.setObjectName("CardTitle")
        cg_t.setWordWrap(True)
        self.lbl_gem_reset = QLabel("")
        self.lbl_gem_reset.setObjectName("BigMetric")
        self.lbl_gem_sweet = QLabel("")
        self.lbl_gem_sweet.setObjectName("Muted")
        self.lbl_gem_sweet.setWordWrap(True)
        cg_l.addWidget(cg_t)
        cg_l.addWidget(self.lbl_gem_reset)
        cg_l.addWidget(self.lbl_gem_sweet)
        res_grid.addWidget(c_gem, 0, 0)

        c_or = _make_card("AccentCard")
        co_l = QVBoxLayout(c_or)
        co_t = QLabel("OpenRouter :free Reset (00:00 UTC)")
        co_t.setObjectName("CardTitle")
        co_t.setWordWrap(True)
        self.lbl_or_reset = QLabel("")
        self.lbl_or_reset.setObjectName("BigMetric")
        self.lbl_or_sweet = QLabel("")
        self.lbl_or_sweet.setObjectName("Muted")
        self.lbl_or_sweet.setWordWrap(True)
        co_l.addWidget(co_t)
        co_l.addWidget(self.lbl_or_reset)
        co_l.addWidget(self.lbl_or_sweet)
        res_grid.addWidget(c_or, 0, 1)
        lay.addLayout(res_grid)

        hm_card = _make_card()
        hm_l = QVBoxLayout(hm_card)
        hm_l.setContentsMargins(18, 16, 18, 16)
        hm_t = QLabel("24-Hour Global Traffic Forecast (Converted to Your Local Clock)")
        hm_t.setObjectName("CardTitle")
        hm_l.addWidget(hm_t)

        self.hour_tiles: List[QLabel] = []
        grid = QGridLayout()
        grid.setSpacing(6)
        for h in range(24):
            tile = QLabel(f"{h:02d}:00")
            tile.setAlignment(Qt.AlignCenter)
            tile.setMinimumHeight(48)
            self.hour_tiles.append(tile)
            grid.addWidget(tile, h // 6, h % 6)
        hm_l.addLayout(grid)

        self.lbl_hrs_legend = QLabel("")
        self.lbl_hrs_legend.setWordWrap(True)
        hm_l.addWidget(self.lbl_hrs_legend)
        lay.addWidget(hm_card)

        ping_h = QHBoxLayout()
        self.btn_hrs_ping = QPushButton("Ping Active Model Right Now")
        self.btn_hrs_ping.setObjectName("PrimaryBtn")
        self.btn_hrs_ping.clicked.connect(self.action_hours_ping)
        self.lbl_hrs_ping = QLabel("")
        self.lbl_hrs_ping.setWordWrap(True)
        ping_h.addWidget(self.btn_hrs_ping)
        ping_h.addWidget(self.lbl_hrs_ping, 1)
        lay.addLayout(ping_h)
        lay.addStretch(1)
        return _wrap_vertical_scroll(container)

    def refresh_hours_page(self) -> None:
        now_local = datetime.datetime.now().astimezone()
        local_tz = now_local.tzinfo or datetime.timezone.utc
        utc_off = now_local.strftime("%z")
        utc_fmt = f"UTC{utc_off[:3]}:{utc_off[3:]}" if len(utc_off) == 5 else "Local"
        cur_h = now_local.hour
        cur_load = launcher._local_hour_load(cur_h, local_tz)
        status_txt = {
            "best": "OFF-PEAK NOW — Ideal low-traffic window",
            "moderate": "MODERATE TRAFFIC NOW — Usually smooth",
            "peak": "PEAK GLOBAL TRAFFIC NOW — Higher chance of 503/429 on Free Tier",
        }[cur_load]
        self.lbl_hrs_sub.setText(f"Local clock ({utc_fmt}): {now_local.strftime('%a %d/%m %H:%M')}  ·  {status_txt}")

        gem_r, _ = launcher._next_quota_reset_local("gemini")
        or_r, _ = launcher._next_quota_reset_local("openrouter")
        self.lbl_gem_reset.setText(f"{gem_r.strftime('%H:%M')}  (in {launcher._format_countdown(gem_r - now_local)})")
        self.lbl_gem_sweet.setText(
            f"Next reset: {gem_r.strftime('%a %d/%m at %H:%M')}  ·  Best post-reset window: "
            f"{gem_r.strftime('%H:%M')}–{(gem_r + datetime.timedelta(hours=4)).strftime('%H:%M')}"
        )
        self.lbl_or_reset.setText(f"{or_r.strftime('%H:%M')}  (in {launcher._format_countdown(or_r - now_local)})")
        self.lbl_or_sweet.setText(
            f"Next reset: {or_r.strftime('%a %d/%m at %H:%M')}  ·  Best post-reset window: "
            f"{or_r.strftime('%H:%M')}–{(or_r + datetime.timedelta(hours=5)).strftime('%H:%M')}"
        )

        best_h, mod_h, peak_h = [], [], []
        for h, tile in enumerate(self.hour_tiles):
            ld = launcher._local_hour_load(h, local_tz)
            if ld == "best":
                best_h.append(h)
                bg, fg, tag = "#064E3B", "#6EE7B7", "Best"
            elif ld == "moderate":
                mod_h.append(h)
                bg, fg, tag = "#78350F", "#FBBF24", "Moderate"
            else:
                peak_h.append(h)
                bg, fg, tag = "#7F1D1D", "#F87171", "Peak"
            border = "2px solid #22D3EE" if h == cur_h else "1px solid #1E293B"
            now_tag = " (NOW)" if h == cur_h else ""
            tile.setText(f"{h:02d}:00{now_tag}\n{tag}")
            tile.setStyleSheet(
                f"background-color:{bg}; color:{fg}; border:{border}; border-radius:6px; font-weight:700; font-size:12px;"
            )

        self.lbl_hrs_legend.setText(
            f"<span style='color:#34D399;font-weight:700;'>Best / Off-Peak:</span> {launcher._summarize_hour_ranges(best_h)} &nbsp;&nbsp;|&nbsp;&nbsp; "
            f"<span style='color:#FBBF24;font-weight:700;'>Moderate:</span> {launcher._summarize_hour_ranges(mod_h)} &nbsp;&nbsp;|&nbsp;&nbsp; "
            f"<span style='color:#F87171;font-weight:700;'>Peak (Avoid):</span> {launcher._summarize_hour_ranges(peak_h)}"
        )

    def action_hours_ping(self) -> None:
        s = launcher.load_settings()
        self.btn_hrs_ping.setEnabled(False)
        self.lbl_hrs_ping.setText("<span style='color:#22D3EE;'>Pinging...</span>")
        self.ping_thread = ApiPingThread(s)
        self.ping_thread.finished_ping.connect(self._on_hours_ping_done)
        self.ping_thread.start()

    def _on_hours_ping_done(self, ok: bool, msg: str, dt: float) -> None:
        self.btn_hrs_ping.setEnabled(True)
        if ok:
            self.lbl_hrs_ping.setText(f"<span style='color:#34D399;font-weight:700;'>Available now ({dt:.1f}s) — {msg}</span>")
        else:
            self.lbl_hrs_ping.setText("<span style='color:#F87171;font-weight:700;'>Unavailable / Error</span>")
            show_structured_error(self, "Live Availability Ping", msg, open_logs_cb=self.open_developer_logs_tab)

    # ==========================================================================
    # PAGE 8: MANAGE FILES & DEVELOPER ERROR LOGS
    # ==========================================================================

    def action_change_data_folder(self) -> None:
        """Lets the user pick another data folder (used from the next start), optionally copying the data."""
        import location_dialog

        if self.proc and self.proc.state() != QProcess.NotRunning:
            QMessageBox.warning(self, "ALDET Data Folder", "Pause the extraction or wait for it to finish first.")
            return
        old = app_paths.BASE_DIR
        new = location_dialog.ask_data_dir(self, old, first_start=False)
        if new is None or new == old:
            return
        try:
            if any((old / n).exists() for n in ("Projects", ".env")) and not (new / "Projects").exists():
                ans = QMessageBox.question(
                    self, "Copy Your Data?",
                    f"Copy your projects, API keys and settings from\n{old}\nto\n{new}?\n\n"
                    "The old folder is left as it is; you can delete it later.",
                )
                if ans == QMessageBox.Yes:
                    QApplication.setOverrideCursor(Qt.WaitCursor)
                    try:
                        for name in ("Projects", "_internal"):
                            if (old / name).is_dir():
                                shutil.copytree(old / name, new / name, dirs_exist_ok=True)
                        if (old / ".env").is_file():
                            shutil.copy2(old / ".env", new / ".env")
                    finally:
                        QApplication.restoreOverrideCursor()
        except Exception as e:
            app_paths.save_data_dir(old)  # keep using the old folder
            show_structured_error(self, "Change Data Folder", e, exc=e, open_logs_cb=self.open_developer_logs_tab)
            return
        QMessageBox.information(
            self, "ALDET Data Folder",
            f"ALDET will use this folder the next time it starts:\n{new}\n\nClose ALDET and open it again.",
        )

    def _build_manage_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(SPACE["page_x"], SPACE["page_y"], SPACE["page_x"], SPACE["page_y"])
        lay.setSpacing(12)

        _page_header(lay, PAGE_MANAGE, "Delete old test runs, or copy an error report to send to the developer.")

        loc_card = _make_card()
        loc_l = QHBoxLayout(loc_card)
        loc_l.setContentsMargins(16, 12, 16, 12)
        loc_l.setSpacing(10)
        lbl_data_dir = QLabel(f"<b>ALDET data folder:</b> {html_escape(str(app_paths.BASE_DIR))}")
        lbl_data_dir.setWordWrap(True)
        lbl_data_dir.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lbl_data_dir.setToolTip("Your projects, API keys (.env) and settings live here.")
        loc_l.addWidget(lbl_data_dir, 1)
        btn_open_data = QPushButton("Open Folder")
        btn_open_data.clicked.connect(lambda: _open_local_path(app_paths.BASE_DIR))
        loc_l.addWidget(btn_open_data)
        if app_paths.FROZEN:  # from source, the data folder is the repository folder
            btn_change_data = QPushButton("Change...")
            btn_change_data.clicked.connect(self.action_change_data_folder)
            loc_l.addWidget(btn_change_data)
        lay.addWidget(loc_card)

        self.manage_tabs = QTabWidget()
        lay.addWidget(self.manage_tabs, 1)

        tab_files = QWidget()
        fl = QVBoxLayout(tab_files)
        fl.setContentsMargins(14, 14, 14, 14)
        fl.setSpacing(10)

        f_note = QLabel("Input articles in Articles/ and the starter guide are protected and never listed for deletion.")
        f_note.setObjectName("Muted")
        f_note.setWordWrap(True)
        fl.addWidget(f_note)

        self.tbl_manage = QTableWidget(0, 5)
        self.tbl_manage.setAlternatingRowColors(True)
        self.tbl_manage.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tbl_manage.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tbl_manage.setHorizontalHeaderLabels(["Select", "Folder", "Filename", "Size", "Last Modified"])
        self.tbl_manage.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.tbl_manage.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.tbl_manage.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.tbl_manage.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self.tbl_manage.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeToContents)
        fl.addWidget(self.tbl_manage, 1)

        f_btns = QHBoxLayout()
        self.chk_manage_all = QCheckBox("Select all")
        self.chk_manage_all.toggled.connect(
            lambda on: self._set_all_manage_checks(Qt.Checked if on else Qt.Unchecked)
        )
        self.btn_clear_pdf_cache = QPushButton("Clear Article Read Cache")
        self.btn_clear_pdf_cache.setToolTip(
            "Articles already read for this project (texts in _internal/state/.pdf_cache/ and the record of "
            "uploaded files). Every prompt of the project reuses them."
        )
        self.btn_clear_pdf_cache.clicked.connect(self.action_clear_pdf_cache)
        b_del = QPushButton("Delete Checked Files")
        b_del.setObjectName("DangerBtn")
        b_del.clicked.connect(self.action_delete_checked_files)
        f_btns.addWidget(self.chk_manage_all)
        f_btns.addWidget(self.btn_clear_pdf_cache)
        f_btns.addStretch(1)
        f_btns.addWidget(b_del)
        fl.addLayout(f_btns)
        self.manage_tabs.addTab(tab_files, "Project Files")

        tab_logs = QWidget()
        ll = QVBoxLayout(tab_logs)
        ll.setContentsMargins(14, 14, 14, 14)
        ll.setSpacing(10)

        l_note = QLabel(
            "All application & extraction errors are automatically logged to _internal/logs/aldet_error.log "
            "with owner-only (0600) permissions and API keys redacted."
        )
        l_note.setObjectName("Muted")
        l_note.setWordWrap(True)
        ll.addWidget(l_note)

        self.txt_dev_log = QPlainTextEdit()
        self.txt_dev_log.setReadOnly(True)
        self.txt_dev_log.setFont(QFont("Monospace", 9.5))
        ll.addWidget(self.txt_dev_log, 1)

        l_btns = QHBoxLayout()
        b_lcopy = QPushButton("Copy Error Report")
        b_lcopy.setObjectName("PrimaryBtn")
        b_lcopy.clicked.connect(self.action_copy_diag_report)
        b_lexp = QPushButton("Export Report (.txt)...")
        b_lexp.clicked.connect(self.action_export_diag_report)
        b_lclr = QPushButton("Clear Log")
        b_lclr.setObjectName("DangerBtn")
        b_lclr.clicked.connect(self.action_clear_dev_log)
        l_btns.addWidget(b_lcopy)
        l_btns.addWidget(b_lexp)
        l_btns.addStretch(1)
        l_btns.addWidget(b_lclr)
        ll.addLayout(l_btns)
        self.manage_tabs.addTab(tab_logs, "Error Log")

        return page

    def _set_all_manage_checks(self, state: Qt.CheckState) -> None:
        for r in range(self.tbl_manage.rowCount()):
            it = self.tbl_manage.item(r, 0)
            if it:
                it.setCheckState(state)

    def refresh_manage_page(self) -> None:
        self.tbl_manage.setRowCount(0)
        self.chk_manage_all.blockSignals(True)
        self.chk_manage_all.setChecked(False)
        self.chk_manage_all.blockSignals(False)
        folders = [
            ("Prompts/", launcher.PROMPTS_DIR, ("*.docx", "*.txt", "*.md", "*.json")),
            ("Results/", launcher.RESULTS_DIR, ("*.xlsx", "*.csv")),
            ("_internal/state/", launcher.STATE_DIR, ("state_*.json", "failed_*.json")),
            ("_internal/state/.pdf_cache/", launcher.STATE_DIR / ".pdf_cache", ("*.txt",)),
            ("_internal/generated_scripts/", launcher.GENERATED_SCRIPTS_DIR, ("*.py",)),
        ]
        for label, folder_p, pats in folders:
            if not folder_p.exists():
                continue
            for pat in pats:
                for p in sorted(folder_p.glob(pat)):
                    if p.name.startswith(".") or p.name.startswith("~$") or p.stem.lower() == "prompt_data_extraction_guide":
                        continue
                    r = self.tbl_manage.rowCount()
                    self.tbl_manage.insertRow(r)
                    chk = QTableWidgetItem("")
                    chk.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                    chk.setCheckState(Qt.Unchecked)
                    chk.setData(Qt.UserRole, str(p))

                    mtime = datetime.datetime.fromtimestamp(p.stat().st_mtime).strftime("%d/%m/%Y %H:%M")
                    kb = p.stat().st_size / 1024.0
                    self.tbl_manage.setItem(r, 0, chk)
                    self.tbl_manage.setItem(r, 1, QTableWidgetItem(label))
                    self.tbl_manage.setItem(r, 2, QTableWidgetItem(p.name))
                    self.tbl_manage.setItem(r, 3, QTableWidgetItem(f"{kb:.1f} KB"))
                    self.tbl_manage.setItem(r, 4, QTableWidgetItem(mtime))

        pdf_cache_dir = launcher.STATE_DIR / ".pdf_cache"
        cached_files = [f for f in pdf_cache_dir.glob("*.txt") if f.is_file()] if pdf_cache_dir.exists() else []
        n_up = launcher.count_reusable_article_reads()
        n_ext = launcher.count_cached_article_extractions()
        self.btn_clear_pdf_cache.setEnabled(bool(cached_files) or bool(n_ext) or launcher.get_article_upload_registry().exists())
        self.btn_clear_pdf_cache.setText(f"Clear Article Read Cache ({len(cached_files)} text · {n_up} uploaded · {n_ext} extracted)")

        self.txt_dev_log.setPlainText(diagnostics.read_recent_error_log())

    def action_clear_pdf_cache(self) -> None:
        pdf_cache_dir = launcher.STATE_DIR / ".pdf_cache"
        cached_files = [f for f in pdf_cache_dir.glob("*.txt") if f.is_file()] if pdf_cache_dir.exists() else []
        registry = launcher.get_article_upload_registry()
        if registry.exists():
            cached_files.append(registry)
        art_cache_dir = launcher.STATE_DIR / ".article_cache"
        if art_cache_dir.is_dir():
            cached_files.extend(f for f in art_cache_dir.glob("*.json") if f.is_file())
        if not cached_files:
            QMessageBox.information(self, "Read Cache Empty", "No article has been read and cached for this project yet.")
            return
        ans = QMessageBox.question(
            self,
            "Clear Article Read Cache",
            "Forget every article this project has already read (converted texts, the record of uploaded "
            "files and the data the AI already extracted)? The next extraction, with any prompt, reads, sends "
            "and extracts every article again.\n\n"
            "Spreadsheets in Results/ and your original files in Articles/ are NOT touched.",
            QMessageBox.Yes | QMessageBox.No,
        )
        if ans == QMessageBox.Yes:
            for f in cached_files:
                try:
                    if launcher._is_within_dir(f, launcher.STATE_DIR):
                        f.unlink()
                except OSError as e:
                    diagnostics.log_developer_event("CACHE_CLEAR_ERROR", "Clear PDF Cache", str(e), exc=e)
            self.refresh_manage_page()

    def action_delete_checked_files(self) -> None:
        to_del: List[Path] = []
        for r in range(self.tbl_manage.rowCount()):
            it = self.tbl_manage.item(r, 0)
            if it and it.checkState() == Qt.Checked:
                p = Path(it.data(Qt.UserRole))
                if p.exists() and launcher._is_within_dir(p, launcher.BASE_DIR):
                    to_del.append(p)
        if not to_del:
            QMessageBox.information(self, "No Files Selected", "Check one or more files in the 'Select' column first.")
            return
        ans = QMessageBox.question(
            self,
            "Confirm Permanent Deletion",
            f"Permanently delete {len(to_del)} selected file(s)?",
            QMessageBox.Yes | QMessageBox.No,
        )
        if ans == QMessageBox.Yes:
            for p in to_del:
                try:
                    p.unlink()
                except OSError as e:
                    diagnostics.log_developer_event("DELETE_ERROR", "Manage Files", str(e), exc=e)
            self.refresh_manage_page()

    def action_copy_diag_report(self) -> None:
        QApplication.clipboard().setText(diagnostics.build_diagnostic_report())
        QMessageBox.information(self, "Copied", "Full Developer Diagnostic Report (with API keys redacted) copied to clipboard.")

    def action_export_diag_report(self) -> None:
        default_name = f"aldet_diagnostic_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}.txt"
        out_f, _ = QFileDialog.getSaveFileName(self, "Save Diagnostic Report", str(Path.home() / default_name), "Text Files (*.txt)")
        if out_f:
            try:
                Path(out_f).write_text(diagnostics.build_diagnostic_report(), encoding="utf-8")
                QMessageBox.information(self, "Report Exported", f"Saved diagnostic report to:\n{out_f}")
            except Exception as e:
                show_structured_error(self, "Export Diagnostic Report", e, exc=e)

    def action_clear_dev_log(self) -> None:
        diagnostics.clear_error_log()
        self.refresh_manage_page()


def _set_windows_app_identity() -> None:
    """On Windows, groups ALDET under its own taskbar icon instead of Python's (matches ALDET.exe)."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("ALDET.AcademicLiteratureDataExtractor")
    except Exception:
        pass


def _single_instance_name() -> str:
    """Per-user, per-data-folder name of the running window's local socket (a pipe name on Windows)."""
    try:
        user = getpass.getuser()
    except Exception:
        user = "user"
    user = re.sub(r"[^A-Za-z0-9_.-]", "_", user)[:32]
    digest = hashlib.sha256(str(app_paths.BASE_DIR).encode("utf-8")).hexdigest()[:10]
    name = "aldet-%s-%s" % (user, digest)
    if sys.platform == "win32":
        return name
    # Prefer the per-user runtime folder (0700) over the shared /tmp, where another user could
    # create the socket first.
    runtime_dir = os.environ.get("XDG_RUNTIME_DIR", "")
    base = runtime_dir if runtime_dir and os.path.isdir(runtime_dir) else tempfile.gettempdir()
    return os.path.join(base, name + ".sock")


def _claim_single_instance(app: QApplication) -> Optional[QLocalServer]:
    """Returns a listening server, or None if ALDET is already running (it was asked to come forward)."""
    name = _single_instance_name()
    probe = QLocalSocket()
    probe.connectToServer(name)
    if probe.waitForConnected(300):
        probe.write(b"activate\n")
        probe.flush()
        probe.waitForBytesWritten(300)
        probe.disconnectFromServer()
        return None
    QLocalServer.removeServer(name)  # stale socket left by a crash
    server = QLocalServer(app)
    server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
    server.listen(name)
    return server


def _bring_window_forward(server: QLocalServer, win: QMainWindow) -> None:
    while server.hasPendingConnections():
        conn = server.nextPendingConnection()
        if conn is not None:
            conn.disconnected.connect(conn.deleteLater)
            conn.disconnectFromServer()
    if win.isMinimized():
        win.showNormal()
    win.show()
    win.raise_()
    win.activateWindow()


def _build_launch_splash() -> QSplashScreen:
    """Startup splash shown while the main window is being built."""
    w, h = 520, 300
    screen = QGuiApplication.primaryScreen()
    dpr = screen.devicePixelRatio() if screen else 1.0
    pm = QPixmap(int(w * dpr), int(h * dpr))
    pm.setDevicePixelRatio(dpr)
    pm.fill(QColor("#0B1120"))

    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    p.setPen(QPen(QColor("#1E293B"), 1))
    p.drawRect(0, 0, w - 1, h - 1)
    grad = QLinearGradient(0, 0, w, 0)
    grad.setColorAt(0.0, QColor("#0E7490"))
    grad.setColorAt(1.0, QColor("#34D399"))
    p.fillRect(0, 0, w, 3, grad)

    logo = QPixmap(str(ICON_PNG_256))
    if not logo.isNull():
        p.drawPixmap(QRect(36, 44, 72, 72), logo)

    def _text(rect: QRect, color: str, px: int, weight: QFont.Weight, txt: str) -> None:
        f = QFont(QApplication.font())
        f.setPixelSize(px)
        f.setWeight(weight)
        p.setFont(f)
        p.setPen(QColor(color))
        p.drawText(rect, int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), txt)

    _text(QRect(128, 40, w - 160, 48), "#F8FAFC", 36, QFont.Weight.Bold, "ALDET")
    _text(QRect(128, 88, w - 160, 24), "#94A3B8", 15, QFont.Weight.Normal, "Academic Literature Data Extractor")
    _text(QRect(128, 112, w - 160, 20), "#38BDF8", 13, QFont.Weight.Bold, launcher.APP_RELEASE_LABEL)
    _text(QRect(36, 184, w - 72, 26), "#E2E8F0", 15, QFont.Weight.Bold, "Starting ALDET\u2026")
    p.fillRect(36, 246, w - 72, 4, QColor("#1E293B"))
    seg = QLinearGradient(36, 0, 36 + (w - 72) * 0.3, 0)
    seg.setColorAt(0.0, QColor("#0E7490"))
    seg.setColorAt(1.0, QColor("#34D399"))
    p.fillRect(36, 246, int((w - 72) * 0.3), 4, seg)
    p.end()
    return QSplashScreen(pm)


def main() -> None:
    _set_windows_app_identity()
    app = QApplication.instance() or QApplication(sys.argv)  # aldet_app may have created it
    # Fusion style guarantees identical look & feel across Windows, Linux, and macOS
    app.setStyle("Fusion")
    app.setApplicationName("aldet")
    app.setApplicationDisplayName("ALDET — Academic Literature Data Extractor")
    QGuiApplication.setDesktopFileName("aldet")
    apply_dark_palette(app)
    app.setStyleSheet(DARK_STYLESHEET)

    instance_server = _claim_single_instance(app)
    if instance_server is None:
        app_paths.close_boot_splash()
        sys.exit(0)

    splash = _build_launch_splash()  # shown while the main window is being built
    splash.show()
    app.processEvents()
    app_paths.close_boot_splash()  # hand over from the bootloader's loading screen

    app_icon = build_app_icon()
    if not app_icon.isNull():
        app.setWindowIcon(app_icon)

    win = MainWindow(app_icon=app_icon)
    instance_server.newConnection.connect(lambda: _bring_window_forward(instance_server, win))

    def _global_exception_hook(exc_type, exc_value, exc_tb) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_tb)
            return
        diagnostics.log_developer_event("UNHANDLED_EXCEPTION", "Global GUI Hook", str(exc_value), exc=exc_value)
        show_structured_error(win, "Unhandled Application Error", exc_value, exc=exc_value, open_logs_cb=win.open_developer_logs_tab)

    sys.excepthook = _global_exception_hook
    win.show()
    splash.finish(win)
    QTimer.singleShot(250, win.prompt_project_name_if_needed)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
