"""Look of the interface: design tokens (colours, fonts, sizes), the Qt stylesheet, icons and palette."""

import os
import tempfile
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QGuiApplication, QIcon, QPalette, QPixmap
from PySide6.QtWidgets import QApplication

import app_paths


ASSETS_DIR = app_paths.ASSETS_DIR

ICON_PNG_256 = ASSETS_DIR / "aldet_icon.png"

ICON_PNG_64 = ASSETS_DIR / "aldet_icon_64.png"

ICON_PNG_32 = ASSETS_DIR / "aldet_icon_32.png"

ICON_SVG = ASSETS_DIR / "aldet_icon.svg"


# --------------------------------------------------------------------------
# DESIGN TOKENS — every colour, size and radius used by the app comes from here.
# Built on Apple's Human Interface Guidelines: the system colours (accessible variants where text
# needs it), the macOS type ramp, an 8-point spacing grid, and both appearances (light and dark),
# following the operating system's setting. Every pair meets WCAG AA: text >= 4.5:1 on the surfaces
# it sits on, control outlines >= 3:1.
# --------------------------------------------------------------------------
_DARK = {
    "bg": "#1E1E1E",            # window / content background
    "surface": "#2C2C2E",       # grouped content (cards)
    "surface_alt": "#252527",   # toolbar, sidebar, footer
    "field": "#1C1C1E",         # text fields, lists, tables
    "raised": "#3A3A3C",        # hover, table headers, secondary fills
    "raised_hover": "#48484A",
    "button": "#3A3A3C",        # push buttons
    "button_hover": "#48484A",
    "button_border": "#545458",
    "border": "#38383A",        # separators (decorative)
    "border_control": "#7C7C80",  # field & checkbox outlines (3:1)
    "text": "#E5E5EA",
    "text_strong": "#FFFFFF",
    "text_muted": "#AEAEB2",    # secondary label
    "text_subtle": "#A8A8AD",   # section headers
    "text_disabled": "#6E6E73",
    "accent": "#0A84FF",        # system blue: focus ring, selection, active marks
    "accent_text": "#5AA9FF",   # blue used as text (accessible)
    "accent_bg": "#0B2E57",     # selected rows, accent chips
    "primary": "#0A6CDB",       # default (prominent) button; white text 4.9:1
    "primary_hover": "#1A78E6",
    "primary_pressed": "#085DBD",
    "on_primary": "#FFFFFF",
    "selection": "#0A5DC2",     # selected item in a focused list (white text)
    "link": "#5AA9FF",
    "success": "#30DB5B",
    "success_bg": "#123A1E",
    "warning": "#FFB340",
    "warning_bg": "#45300A",
    "danger": "#FF7B73",
    "danger_bg": "#4A1A17",
    "purple": "#DA8FFF",
    "highlight_bg": "#5C4A12",  # search-term highlight
}

_LIGHT = {
    "bg": "#F5F5F7",
    "surface": "#FFFFFF",
    "surface_alt": "#ECECEE",
    "field": "#FFFFFF",
    "raised": "#E8E8ED",
    "raised_hover": "#DCDCE1",
    "button": "#FFFFFF",
    "button_hover": "#F2F2F7",
    "button_border": "#C7C7CC",
    "border": "#D2D2D7",
    "border_control": "#8A8A8E",
    "text": "#1D1D1F",
    "text_strong": "#000000",
    "text_muted": "#636366",
    "text_subtle": "#636366",
    "text_disabled": "#AEAEB2",
    "accent": "#007AFF",
    "accent_text": "#0066CC",
    "accent_bg": "#DCEBFF",
    "primary": "#0071E3",
    "primary_hover": "#0077ED",
    "primary_pressed": "#0062C4",
    "on_primary": "#FFFFFF",
    "selection": "#0064D6",
    "link": "#0066CC",
    "success": "#1A6E2F",
    "success_bg": "#DDF3E2",
    "warning": "#A04800",
    "warning_bg": "#FFEFD6",
    "danger": "#C9001A",
    "danger_bg": "#FFE2E0",
    "purple": "#8944AB",
    "highlight_bg": "#FFE58A",
}

# The active appearance. apply_theme() fills it in place before any window is built, so code that
# reads COLORS["..."] while building widgets gets the right one.
COLORS = dict(_DARK)
APPEARANCE = "dark"

# macOS type ramp (points ~ pixels at 1x): Large Title 26, Title 1 22, Title 3 15, Body 13, Callout 12.
FONT = {"caption": 12, "small": 11, "body": 13, "title": 15, "title1": 22, "page": 26, "metric": 28}

FONT_FAMILY = ("'SF Pro Text', '.AppleSystemUIFont', 'Helvetica Neue', 'Segoe UI Variable Text', 'Segoe UI', "
               "'Inter', 'Cantarell', 'Ubuntu', 'Noto Sans', sans-serif")

RADIUS = {"control": 7, "card": 12}

# 8-point grid.
SPACE = {"page_x": 32, "page_y": 24, "card": 16, "gap": 12}


def detect_appearance() -> str:
    """'light' or 'dark', from ALDET_APPEARANCE when set, otherwise from the operating system
    (HIG: follow the system appearance instead of offering an app-specific one). Dark when the
    system does not say."""
    forced = os.environ.get("ALDET_APPEARANCE", "").strip().lower()
    if forced in ("light", "dark"):
        return forced
    try:
        scheme = QGuiApplication.styleHints().colorScheme()
        if scheme == Qt.ColorScheme.Light:
            return "light"
    except Exception:
        pass
    return "dark"


# Small glyphs the stylesheet needs as files (combo arrows, check mark), drawn in the active
# appearance's colours. Written once per appearance to a temporary folder.
_GLYPHS = {
    "chevron_down": '<path d="M2.5 4.5 6 8l3.5-3.5" fill="none" stroke="{c}" stroke-width="1.6" '
                    'stroke-linecap="round" stroke-linejoin="round"/>',
    "chevron_up": '<path d="M2.5 7.5 6 4l3.5 3.5" fill="none" stroke="{c}" stroke-width="1.6" '
                  'stroke-linecap="round" stroke-linejoin="round"/>',
    "check": '<path d="M2.5 6.2 5 8.6l4.6-5" fill="none" stroke="{c}" stroke-width="1.8" '
             'stroke-linecap="round" stroke-linejoin="round"/>',
}
_GLYPH_DIR = Path(tempfile.gettempdir()) / "aldet-ui-glyphs"


def _glyph_url(name: str, color: str) -> str:
    path = _GLYPH_DIR / f"{name}_{color.lstrip('#')}.svg"
    if not path.exists():
        _GLYPH_DIR.mkdir(parents=True, exist_ok=True)
        path.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="12" height="12" viewBox="0 0 12 12">'
                        + _GLYPHS[name].format(c=color) + "</svg>", encoding="utf-8")
    return path.resolve().as_posix()



_STYLE_TEMPLATE = """
QMainWindow, QDialog {
    background-color: $bg;
    color: $text;
    font-family: $font_family;
    font-size: ${body}px;
}
QWidget { color: $text; font-size: ${body}px; }
QToolTip {
    background-color: $surface; color: $text_strong;
    border: 1px solid $border; padding: 5px 8px; border-radius: 6px;
}
QMessageBox { background-color: $surface; }
QMessageBox QLabel { color: $text; }

/* Window chrome: unified toolbar, sidebar and footer share one quiet surface. */
QFrame#TopBar { background-color: $surface_alt; border-bottom: 1px solid $border; }
QFrame#FooterBar { background-color: $surface_alt; border-top: 1px solid $border; }
QFrame#Sidebar { background-color: $surface_alt; border-right: 1px solid $border; }
QFrame#Card { background-color: $surface; border: 1px solid $border; border-radius: ${card_r}px; }
QFrame#AccentCard { background-color: $surface; border: 1px solid $border; border-radius: ${card_r}px; }
QFrame#StepRow { background-color: $surface; border: 1px solid $border; border-radius: ${card_r}px; }
QFrame#StepRow:hover { background-color: $raised; }
QFrame#DropZone { background-color: $surface; border: 2px dashed $border_control; border-radius: ${card_r}px; }
QFrame#DropZone[hover="true"] { border-color: $accent; background-color: $accent_bg; }
QFrame#NoteBox { background-color: $raised; border: none; border-radius: ${control_r}px; }
QLabel#NoteBox { background-color: $raised; border: none; border-radius: ${control_r}px; padding: 10px; }
QLabel#WarningNote { background-color: $warning_bg; color: $text_strong; border-radius: ${control_r}px; padding: 8px; }

/* Type ramp: one system typeface, hierarchy from size and weight (no decorative fonts). */
QLabel#PageTitle { font-size: ${page}px; font-weight: 700; color: $text_strong; }
QLabel#PageSubtitle { font-size: ${body}px; color: $text_muted; }
QLabel#Eyebrow { font-size: ${caption}px; color: $accent_text; font-weight: 600; }
QLabel#SectionLabel { font-size: ${body}px; font-weight: 600; color: $text_subtle; }
QLabel#SectionHeader { font-size: ${title}px; font-weight: 700; color: $text_strong; }
QLabel#CardTitle { font-size: ${title}px; font-weight: 600; color: $text_strong; }
QLabel#DialogTitle { font-size: 17px; font-weight: 700; color: $text_strong; }
QLabel#ErrorTitle { font-size: 17px; font-weight: 700; color: $danger; }
QLabel#ErrorText { color: $danger; }
QLabel#StrongText { font-weight: 600; color: $text_strong; }
QLabel#AccentText { font-size: ${caption}px; font-weight: 600; color: $accent_text; }
QLabel#BigMetric { font-size: ${metric}px; font-weight: 700; color: $text_strong; }
QLabel#Muted { color: $text_muted; font-size: ${caption}px; }
QLabel#Brand { font-weight: 700; color: $text_strong; }
QLabel#Faint { color: $text_disabled; font-size: ${caption}px; }

/* Buttons: push button (default), prominent (one per area, the default action) and destructive. */
QPushButton {
    background-color: $button; color: $text_strong;
    border: 1px solid $button_border; border-radius: ${control_r}px;
    padding: 6px 14px; font-weight: 500; min-height: 18px;
}
QPushButton:hover { background-color: $button_hover; }
QPushButton:pressed { background-color: $raised_hover; }
QPushButton:focus { border: 2px solid $accent; padding: 5px 13px; }
QPushButton:disabled { background-color: $raised; color: $text_disabled; border-color: $raised; }
QPushButton#PrimaryBtn { background-color: $primary; color: $on_primary; border-color: $primary; font-weight: 600; }
QPushButton#PrimaryBtn:hover { background-color: $primary_hover; }
QPushButton#PrimaryBtn:pressed { background-color: $primary_pressed; }
QPushButton#PrimaryBtn:focus { border: 2px solid $accent_text; }
QPushButton#PrimaryBtn:disabled { background-color: $raised; color: $text_disabled; border-color: $raised; }
QPushButton#DangerBtn { color: $danger; }
QPushButton#DangerBtn:hover { background-color: $danger_bg; }
QPushButton::menu-indicator { image: url("$chevron_down"); subcontrol-position: right center; right: 8px; width: 10px; }
QPushButton#NavBtn {
    text-align: left; padding: 6px 10px; border-radius: ${control_r}px; border: none;
    background-color: transparent; color: $text; font-weight: 400;
}
QPushButton#NavBtn:hover { background-color: $raised; }
QPushButton#NavBtn:focus { border: 2px solid $accent; padding: 4px 8px; }
QPushButton#NavBtn[active="true"] { background-color: $raised_hover; color: $text_strong; font-weight: 600; }
QPushButton#StepPill { padding: 5px 6px; border-radius: ${control_r}px; font-size: ${caption}px; }
QPushButton#StepPill[active="true"] { background-color: $primary; color: $on_primary; }
QPushButton#IconBtn { padding: 4px; border: none; background-color: transparent; border-radius: ${control_r}px; }
QPushButton#IconBtn:hover { background-color: $raised; }
QPushButton#CrumbBtn {
    border: none; background-color: transparent; color: $text_strong; padding: 4px 10px; font-weight: 600;
}
QPushButton#CrumbBtn:hover { background-color: $raised; }
QPushButton#LargeBtn { font-size: ${title}px; }
QPushButton#LeftBtn { text-align: left; }
QLabel#NavSection { color: $text_subtle; font-size: ${small}px; font-weight: 700; padding: 0 10px 2px 10px; }
QPushButton#SidebarToggle {
    background-color: transparent; color: $text_muted; border: 1px solid transparent;
    padding: 4px 12px 4px 8px; font-weight: 500;
}
QPushButton#SidebarToggle:hover { background-color: $raised; color: $text; }
QPushButton#WizNavBtn { font-size: ${title}px; color: $accent_text; }
QPushButton#WizNavBtn:hover { background-color: $accent_bg; }
QPushButton#WizNavBtn:disabled { color: $text_disabled; background-color: $raised; border-color: $raised; }
QPushButton#PrimaryBtn[attention="true"] { border: 3px solid $warning; }

QMenu { background-color: $surface; color: $text; border: 1px solid $border; border-radius: 8px; padding: 5px; }
QMenu::item { padding: 5px 22px 5px 12px; border-radius: 5px; }
QMenu::item:selected { background-color: $selection; color: $on_primary; }
QMenu::item:disabled { color: $text_disabled; }
QMenu::separator { height: 1px; background: $border; margin: 5px 8px; }

/* Text fields and pop-up buttons */
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QDateTimeEdit, QPlainTextEdit, QTextEdit {
    background-color: $field; color: $text_strong;
    border: 1px solid $border_control; border-radius: ${control_r}px; padding: 5px 9px;
    selection-background-color: $selection; selection-color: $on_primary;
}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus, QDateTimeEdit:focus,
QPlainTextEdit:focus, QTextEdit:focus { border: 2px solid $accent; padding: 4px 8px; }
QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled {
    color: $text_disabled; border-color: $border;
}
/* combobox-popup: 0 opens a plain list below the box. Fusion's default menu-style popup is drawn
   over the current item, and on Windows with display scaling (125%, 150%) its height comes out
   too short, cutting entries off behind a scroll arrow. */
QComboBox { padding-right: 28px; combobox-popup: 0; }
QComboBox:focus { padding-right: 27px; }
QComboBox::drop-down { subcontrol-origin: padding; subcontrol-position: center right; width: 26px; border: none; }
QComboBox::down-arrow { image: url("$chevron_down"); width: 12px; height: 12px; }
QComboBox QAbstractItemView {
    background-color: $surface; color: $text_strong; border: 1px solid $border; padding: 4px;
    selection-background-color: $selection; selection-color: $on_primary; outline: 0;
}
QComboBox QAbstractItemView::item { min-height: 24px; padding: 2px 8px; }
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

QCheckBox { spacing: 8px; color: $text; }
QCheckBox::indicator {
    width: 16px; height: 16px; border-radius: 4px;
    border: 1px solid $border_control; background-color: $field;
}
QCheckBox::indicator:hover { border-color: $accent; }
QCheckBox::indicator:checked { background-color: $accent; border-color: $accent; image: url("$check"); }
QCheckBox::indicator:indeterminate { background-color: $accent_bg; border: 2px solid $accent; }
QCheckBox:focus { color: $accent_text; }
QRadioButton { spacing: 8px; color: $text; }
QRadioButton::indicator {
    width: 16px; height: 16px; border-radius: 9px;
    border: 1px solid $border_control; background-color: $field;
}
QRadioButton::indicator:hover { border-color: $accent; }
QRadioButton::indicator:checked { background-color: #FFFFFF; border: 5px solid $accent; width: 8px; height: 8px; }

/* Progress: a slim determinate bar. */
QProgressBar {
    background-color: $raised; border: none; border-radius: 4px;
    text-align: center; color: $text_strong; font-weight: 600; min-height: 18px; max-height: 18px;
}
QProgressBar::chunk { background-color: $accent; border-radius: 4px; }

/* Lists and tables: alternating rows, no grid lines, accent selection. */
QTableWidget, QListWidget {
    background-color: $field; alternate-background-color: $surface; color: $text;
    gridline-color: $border; border: 1px solid $border; border-radius: ${card_r}px;
    selection-background-color: $selection; selection-color: $on_primary;
}
QTableWidget::item, QListWidget::item { padding: 6px; }
/* Cell editor: the regular input padding is taller than a table row and would cut the text. */
QTableView QLineEdit, QTableView QLineEdit:focus { padding: 0px 6px; border-radius: 0px; }
QTableView::indicator {
    width: 16px; height: 16px; border-radius: 4px;
    border: 1px solid $border_control; background-color: $field;
}
QTableView::indicator:hover { border-color: $accent; }
QTableView::indicator:checked { background-color: $accent; border-color: $accent; image: url("$check"); }
QTableWidget::item:selected, QListWidget::item:selected { background-color: $selection; color: $on_primary; }
QHeaderView::section {
    background-color: $surface; color: $text_muted; padding: 6px 7px; border: none;
    border-bottom: 1px solid $border; font-weight: 600; font-size: ${caption}px;
}
QTableCornerButton::section { background-color: $surface; border: none; }

/* Tab views: a centred segmented control above the content. */
QTabWidget::pane { border: 1px solid $border; background-color: $surface; border-radius: ${card_r}px; top: -1px; }
QTabWidget::tab-bar { alignment: center; }
QTabBar { background: transparent; }
QTabBar::tab {
    background-color: $raised; color: $text; padding: 5px 16px; margin: 0 0 8px 0;
    border: none; font-weight: 500;
}
QTabBar::tab:first { border-top-left-radius: ${control_r}px; border-bottom-left-radius: ${control_r}px; }
QTabBar::tab:last { border-top-right-radius: ${control_r}px; border-bottom-right-radius: ${control_r}px; }
QTabBar::tab:only-one { border-radius: ${control_r}px; }
QTabBar::tab:selected { background-color: $primary; color: $on_primary; font-weight: 600; }
QTabBar::tab:hover:!selected { background-color: $raised_hover; }

QSplitter::handle { background-color: $border; width: 1px; }
QScrollArea { border: none; background-color: transparent; }
/* Scroll bars: thin overlay-style thumbs. */
QScrollBar:vertical { background: transparent; width: 10px; margin: 2px; }
QScrollBar::handle:vertical { background: $raised_hover; border-radius: 3px; min-height: 32px; }
QScrollBar::handle:vertical:hover { background: $border_control; }
QScrollBar:horizontal { background: transparent; height: 10px; margin: 2px; }
QScrollBar::handle:horizontal { background: $raised_hover; border-radius: 3px; min-width: 32px; }
QScrollBar::handle:horizontal:hover { background: $border_control; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: none; }
"""



def build_stylesheet() -> str:
    from string import Template
    values = dict(COLORS)
    values.update(FONT)
    values.update({"control_r": RADIUS["control"], "card_r": RADIUS["card"], "font_family": FONT_FAMILY})
    values.update({
        "chevron_down": _glyph_url("chevron_down", COLORS["text_muted"]),
        "chevron_up": _glyph_url("chevron_up", COLORS["text_muted"]),
        "check": _glyph_url("check", "#FFFFFF"),
    })
    return Template(_STYLE_TEMPLATE).substitute(values)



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



def apply_theme(app: QApplication, appearance: str = "") -> str:
    """Selects the light or dark appearance (the system's when not given), then sets the palette and
    the stylesheet. Call it before building any window: widgets read COLORS while they are built."""
    global APPEARANCE
    APPEARANCE = appearance or detect_appearance()
    COLORS.clear()
    COLORS.update(_LIGHT if APPEARANCE == "light" else _DARK)
    pal = QPalette()
    c = COLORS
    for role, key in ((QPalette.Window, "bg"), (QPalette.WindowText, "text"), (QPalette.Base, "field"),
                      (QPalette.AlternateBase, "surface"), (QPalette.ToolTipBase, "surface"),
                      (QPalette.ToolTipText, "text_strong"), (QPalette.Text, "text"), (QPalette.Button, "raised"),
                      (QPalette.ButtonText, "text_strong"), (QPalette.BrightText, "danger"),
                      (QPalette.Highlight, "selection"), (QPalette.HighlightedText, "on_primary"),
                      (QPalette.Link, "link"), (QPalette.LinkVisited, "link"), (QPalette.Mid, "border"),
                      (QPalette.PlaceholderText, "text_subtle")):
        pal.setColor(role, QColor(c[key]))
    app.setPalette(pal)
    app.setStyleSheet(build_stylesheet())
    return APPEARANCE
