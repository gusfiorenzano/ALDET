"""Look of the interface: design tokens (colours, fonts, sizes), the Qt stylesheet, icons and palette."""

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QIcon, QPalette, QPixmap
from PySide6.QtWidgets import QApplication

import app_paths


ASSETS_DIR = app_paths.ASSETS_DIR

ICON_PNG_256 = ASSETS_DIR / "aldet_icon.png"

ICON_PNG_64 = ASSETS_DIR / "aldet_icon_64.png"

ICON_PNG_32 = ASSETS_DIR / "aldet_icon_32.png"

ICON_SVG = ASSETS_DIR / "aldet_icon.svg"


# --------------------------------------------------------------------------
# DESIGN TOKENS — every colour, size and radius used by the app comes from here.
# Colours meet WCAG AA on the dark surfaces: text >= 4.5:1, control borders >= 3:1.
# --------------------------------------------------------------------------
# Warm neutral dark theme: soft charcoal surfaces, off-white text, one calm blue accent.
COLORS = {
    "bg": "#262624",            # window background
    "surface": "#30302E",       # cards
    "surface_alt": "#1F1E1D",   # bars, sidebar, inputs
    "raised": "#3A3936",        # secondary buttons, table headers, hover
    "raised_hover": "#45443F",
    "border": "#3A3936",        # card / divider lines (decorative)
    "border_control": "#706C65",  # input & checkbox outlines (3:1)
    "text": "#ECEAE4",
    "text_strong": "#FAF9F5",
    "text_muted": "#A6A29A",    # secondary text (6:1)
    "text_subtle": "#A19D94",   # section labels (4.5:1 on cards)
    "text_disabled": "#77736B",
    "accent": "#7EA6E0",        # highlights, focus ring, active step
    "accent_bg": "#25334A",     # selected rows, accent chips
    "primary": "#3D6DB3",       # primary button (white text 5.2:1)
    "primary_hover": "#355F9E",
    "link": "#8DB4E8",
    "success": "#8CC490",
    "success_bg": "#24382A",
    "warning": "#E3B65E",
    "warning_bg": "#4A3A1C",
    "danger": "#EB7C70",
    "danger_bg": "#4D2421",
}

FONT = {"caption": 12, "body": 13, "title": 15, "page": 22, "metric": 24}

RADIUS = {"control": 8, "card": 12}

SPACE = {"page_x": 32, "page_y": 28, "card": 16, "gap": 12}


def _asset_url(name: str) -> str:
    return (ASSETS_DIR / name).resolve().as_posix()



_STYLE_TEMPLATE = """
QMainWindow, QDialog {
    background-color: $bg;
    color: $text;
    font-family: 'Segoe UI Variable Text', 'Segoe UI', 'SF Pro Text', 'Inter', 'Ubuntu', 'Noto Sans', sans-serif;
    font-size: ${body}px;
}
QWidget { color: $text; font-size: ${body}px; }
QToolTip {
    background-color: $raised; color: $text_strong;
    border: 1px solid $raised_hover; padding: 6px 9px; border-radius: 6px;
}
QMessageBox { background-color: $surface; }
QMessageBox QLabel { color: $text; }

QFrame#TopBar { background-color: $surface_alt; border-bottom: 1px solid $border; }
QFrame#FooterBar { background-color: $bg; border-top: 1px solid $border; }
QFrame#Sidebar { background-color: $surface_alt; border-right: 1px solid $border; }
QFrame#Card { background-color: $surface; border: 1px solid $border; border-radius: ${card_r}px; }
QFrame#AccentCard { background-color: $surface; border: 1px solid $raised_hover; border-radius: ${card_r}px; }
QFrame#StepRow { background-color: $surface; border: 1px solid $border; border-radius: ${card_r}px; }
QFrame#StepRow:hover { background-color: $raised; border-color: $raised_hover; }
QFrame#DropZone { background-color: $surface; border: 2px dashed $border_control; border-radius: ${card_r}px; }
QFrame#DropZone[hover="true"] { border-color: $accent; background-color: $accent_bg; }

/* Page titles in a serif, the rest in the system sans. */
QLabel#PageTitle {
    font-family: 'Georgia', 'Noto Serif', 'DejaVu Serif', serif;
    font-size: ${page}px; font-weight: 400; color: $text_strong;
}
QLabel#PageSubtitle { font-size: ${body}px; color: $text_muted; }
QLabel#Eyebrow { font-size: ${caption}px; color: $accent; font-weight: 600; }
QLabel#SectionLabel { font-size: ${caption}px; font-weight: 600; color: $text_subtle; letter-spacing: 0.5px; }
QLabel#CardTitle { font-size: ${title}px; font-weight: 600; color: $text_strong; }
QLabel#BigMetric { font-size: ${metric}px; font-weight: 600; color: $accent; }
QLabel#Muted { color: $text_muted; font-size: ${caption}px; }

/* Buttons: three roles only. Secondary (default), Primary (one main action per area), Danger (deletes). */
QPushButton {
    background-color: transparent; color: $text;
    border: 1px solid $raised_hover; border-radius: ${control_r}px;
    padding: 7px 14px; font-weight: 500; min-height: 18px;
}
QPushButton:hover { background-color: $raised; }
QPushButton:pressed { background-color: $surface_alt; }
QPushButton:focus { border: 2px solid $accent; padding: 6px 13px; }
QPushButton:disabled { background-color: transparent; color: $text_disabled; border-color: $border; }
QPushButton#PrimaryBtn { background-color: $primary; color: #FFFFFF; border: 1px solid $primary; font-weight: 600; }
QPushButton#PrimaryBtn:hover { background-color: $primary_hover; }
QPushButton#PrimaryBtn:focus { border: 2px solid $accent; }
QPushButton#PrimaryBtn:disabled { background-color: $surface_alt; color: $text_disabled; border-color: $border; }
QPushButton#DangerBtn { background-color: transparent; color: $danger; border: 1px solid $danger; }
QPushButton#DangerBtn:hover { background-color: $danger_bg; color: #FFFFFF; }
QPushButton::menu-indicator { image: url("$chevron_down"); subcontrol-position: right center; right: 8px; width: 10px; }
QPushButton#NavBtn {
    text-align: left; padding: 6px 10px; border-radius: ${control_r}px; border: none;
    background-color: transparent; color: $text_muted; font-weight: 500;
}
QPushButton#NavBtn:hover { background-color: $raised; color: $text; }
QPushButton#NavBtn:focus { border: 2px solid $accent; padding: 4px 8px; }
QPushButton#NavBtn[active="true"] { background-color: $raised; color: $text_strong; }
QPushButton#StepPill { padding: 5px 6px; border-radius: ${control_r}px; font-size: ${caption}px; }
QPushButton#StepPill[active="true"] { background-color: $primary; color: #FFFFFF; border-color: $primary; }
QPushButton#IconBtn { padding: 4px; border: none; background-color: transparent; border-radius: ${control_r}px; }
QPushButton#IconBtn:hover { background-color: $raised; }
QPushButton#CrumbBtn {
    border: none; background-color: transparent; color: $text; padding: 4px 10px; font-weight: 500;
}
QPushButton#CrumbBtn:hover { background-color: $raised; }
QLabel#NavSection { color: $text_subtle; font-size: ${caption}px; font-weight: 500; padding: 0 10px 2px 10px; }
QPushButton#SidebarToggle {
    background-color: transparent; color: $text_muted; border: 1px solid transparent;
    padding: 4px 12px 4px 8px; font-weight: 500;
}
QPushButton#SidebarToggle:hover { background-color: $raised; color: $text; }
QPushButton#WizNavBtn { border: 1px solid $accent; color: $accent; }
QPushButton#PrimaryBtn[attention="true"] { border: 3px solid $warning; }
QPushButton#WizNavBtn:hover { background-color: $accent_bg; }
QPushButton#WizNavBtn:disabled { border: 1px solid $border; color: $text_disabled; background-color: $surface_alt; }

QMenu { background-color: $surface; color: $text; border: 1px solid $raised_hover; border-radius: ${control_r}px; padding: 4px; }
QMenu::item { padding: 6px 22px 6px 14px; border-radius: 6px; }
QMenu::item:selected { background-color: $raised; }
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
    selection-background-color: $raised_hover; selection-color: $text_strong; outline: 0;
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

QCheckBox { spacing: 8px; color: $text; font-weight: 500; }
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
    background-color: $surface_alt; border: 1px solid $raised; border-radius: ${control_r}px;
    text-align: center; color: $text_strong; font-weight: 600; min-height: 22px;
}
QProgressBar::chunk { background-color: $primary; border-radius: 7px; }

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
QTableWidget::item:selected, QListWidget::item:selected { background-color: $raised_hover; color: $text_strong; }
QHeaderView::section {
    background-color: $surface; color: $text_muted; padding: 7px; border: none;
    border-bottom: 1px solid $raised_hover; font-weight: 600;
}
QTableCornerButton::section { background-color: $raised; border: none; }

QTabWidget::pane { border: 1px solid $border; background-color: $surface; border-radius: ${card_r}px; }
QTabBar::tab {
    background-color: transparent; color: $text_muted; padding: 8px 16px;
    border: none; border-bottom: 2px solid transparent; font-weight: 500;
}
QTabBar::tab:selected { color: $text_strong; border-bottom: 2px solid $accent; }
QTabBar::tab:hover { color: $text; }

QSplitter::handle { background-color: $border; width: 3px; }
QScrollArea { border: none; background-color: transparent; }
QScrollBar:vertical { background: transparent; width: 12px; margin: 2px; }
QScrollBar::handle:vertical { background: $raised_hover; border-radius: 5px; min-height: 32px; }
QScrollBar::handle:vertical:hover { background: $border_control; }
QScrollBar:horizontal { background: transparent; height: 12px; margin: 2px; }
QScrollBar::handle:horizontal { background: $raised_hover; border-radius: 5px; min-width: 32px; }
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



def apply_dark_palette(app: QApplication) -> None:
    pal = QPalette()
    c = COLORS
    for role, key in ((QPalette.Window, "bg"), (QPalette.WindowText, "text"), (QPalette.Base, "surface_alt"),
                      (QPalette.AlternateBase, "surface"), (QPalette.ToolTipBase, "raised"),
                      (QPalette.ToolTipText, "text_strong"), (QPalette.Text, "text"), (QPalette.Button, "raised"),
                      (QPalette.ButtonText, "text"), (QPalette.BrightText, "danger"), (QPalette.Highlight, "primary")):
        pal.setColor(role, QColor(c[key]))
    pal.setColor(QPalette.HighlightedText, QColor("#FFFFFF"))
    # Placeholder text ("Paste your API key here...") must stay readable: 6:1 instead of Qt's faint default.
    pal.setColor(QPalette.PlaceholderText, QColor(COLORS["text_subtle"]))
    app.setPalette(pal)
