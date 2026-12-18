"""Look of the interface: design tokens (colours, fonts, sizes), the Qt stylesheet, icons and palette."""

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPalette, QPen, QPixmap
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
/* combobox-popup: 0 opens a plain list below the box. Fusion's default menu-style popup is drawn
   over the current item, and on Windows with display scaling (125%, 150%) its height comes out
   too short, cutting entries off behind a scroll arrow. */
QComboBox { padding-right: 28px; combobox-popup: 0; }
QComboBox::drop-down { subcontrol-origin: padding; subcontrol-position: center right; width: 26px; border: none; }
QComboBox::down-arrow { image: url("$chevron_down"); width: 12px; height: 12px; }
QComboBox QAbstractItemView {
    background-color: $surface_alt; color: $text_strong; border: 1px solid $border_control;
    selection-background-color: $accent_bg; selection-color: #FFFFFF; outline: 0;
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
