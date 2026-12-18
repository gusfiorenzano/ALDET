"""
Dropdown under the top-bar quota badge: today's use of every model the extraction uses, each with
a usage bar, what is left and when its quota resets.
"""

import datetime
import time
from html import escape as html_escape
from typing import Any, Dict, List

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QProgressBar, QVBoxLayout, QWidget

import launcher
from gui.common import clock_12h
from gui.theme import COLORS

PANEL_WIDTH = 400


def usage_color(u: Dict[str, Any]) -> str:
    if u["exhausted"] or u["pct"] >= 95:
        return COLORS["danger"]
    if u["pct"] >= 75:
        return COLORS["warning"]
    return COLORS["accent_text"]


class QuotaDropdown(QFrame):
    """A popup panel (closes on a click outside or Esc), anchored under a widget."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent, Qt.Popup | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.closed_at = 0.0
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.card = QFrame()
        self.card.setObjectName("QuotaCard")
        self.card.setStyleSheet(
            f"#QuotaCard {{ background-color: {COLORS['surface']}; border: 1px solid {COLORS['border_control']};"
            " border-radius: 10px; }"
            f"#QuotaCard QLabel {{ background: transparent; border: none; color: {COLORS['text']}; }}"
            f"#QuotaCard QFrame#QuotaSep {{ background-color: {COLORS['raised']}; border: none; }}"
        )
        outer.addWidget(self.card)
        self.body = QVBoxLayout(self.card)
        self.body.setContentsMargins(16, 14, 16, 14)
        self.body.setSpacing(12)
        self.setFixedWidth(PANEL_WIDTH)

    def hideEvent(self, event: Any) -> None:
        self.closed_at = time.monotonic()
        super().hideEvent(event)

    # ------------------------------------------------------------------
    def _label(self, html: str, size: int = 13, color: str = "", bold: bool = False) -> QLabel:
        lbl = QLabel(html)
        lbl.setTextFormat(Qt.RichText)
        lbl.setStyleSheet(f"font-size: {size}px; color: {color or COLORS['text']};"
                          + (" font-weight: 700;" if bold else ""))
        return lbl

    def _separator(self) -> QFrame:
        sep = QFrame()
        sep.setObjectName("QuotaSep")
        sep.setFixedHeight(1)
        return sep

    def _bar(self, u: Dict[str, Any]) -> QProgressBar:
        bar = QProgressBar()
        bar.setRange(0, 1000)
        bar.setValue(int(round(u["pct"] * 10)))
        bar.setTextVisible(False)
        bar.setFixedHeight(6)
        bar.setStyleSheet(
            f"QProgressBar {{ background-color: {COLORS['raised']}; border: none; border-radius: 3px;"
            " min-height: 6px; max-height: 6px; }"
            f"QProgressBar::chunk {{ background-color: {usage_color(u)}; border-radius: 3px; }}"
        )
        return bar

    def _model_row(self, u: Dict[str, Any]) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(7)

        top = QHBoxLayout()
        top.setSpacing(8)
        name = self._label(html_escape(u["model"]), 13, COLORS["text_strong"], bold=True)
        top.addWidget(name)
        chip_bg, chip_fg = (COLORS["accent_bg"], COLORS["accent_text"]) if u["active"] else (COLORS["raised"], COLORS["text_muted"])
        chip = QLabel(u["role"] + (" · in use" if u["active"] else ""))
        chip.setStyleSheet(f"background-color: {chip_bg}; color: {chip_fg}; border-radius: 9px;"
                           " padding: 2px 9px; font-size: 11px; font-weight: 600;")
        chip.setMinimumHeight(20)
        top.addWidget(chip)
        top.addStretch(1)
        pct_txt = "used up" if u["exhausted"] else f"{u['pct']:.0f}% used"
        top.addWidget(self._label(pct_txt, 12, usage_color(u), bold=True))
        v.addLayout(top)

        v.addWidget(self._bar(u))

        if u["exhausted"]:
            left = "nothing left until the reset"
        else:
            arts = f" (≈ {u['articles_left']:,} articles)" if u["articles_left"] is not None else ""
            left = f"{u['left']:,} left{arts}"
        limit_note = " (provider limit)" if u["limit_from_provider"] else ""
        v.addWidget(self._label(
            f"{u['requests_today']:,} of {u['rpd_limit']:,} requests{limit_note} · {left}", 12, COLORS["text_muted"]))
        return w

    def populate(self, settings: Dict[str, Any], models: List[Dict[str, Any]]) -> None:
        while self.body.count():
            item = self.body.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
            elif item.layout():
                lay = item.layout()
                while lay.count():
                    sub = lay.takeAt(0)
                    if sub.widget():
                        sub.widget().deleteLater()

        pname = launcher.PROVIDERS.get(settings.get("provider", "gemini"), {}).get("name", settings.get("provider", ""))
        reset_at = models[0]["reset_at"]
        head = QHBoxLayout()
        head.addWidget(self._label("Daily quota", 15, COLORS["text_strong"], bold=True))
        head.addStretch(1)
        head.addWidget(self._label(html_escape(pname), 12, COLORS["text_muted"]))
        # One provider, one daily reset for every model.
        self.body.addLayout(head)
        countdown = launcher._format_countdown(reset_at - datetime.datetime.now())
        self.body.addWidget(self._label(
            f"Resets {reset_at.strftime('%d/%m')} at {clock_12h(reset_at)} (your time) · in {countdown}",
            12, COLORS["text_muted"]))
        self.body.addWidget(self._separator())
        for i, u in enumerate(models):
            if i:
                self.body.addSpacing(8)
            self.body.addWidget(self._model_row(u))
        self.body.addWidget(self._separator())
        note = self._label(
            "Models in the order the extraction tries them; each has its own daily quota. ALDET counts "
            "only the requests it sends with this key.", 11, COLORS["text_subtle"])
        note.setWordWrap(True)
        self.body.addWidget(note)
        self.adjustSize()

    def show_under(self, anchor: QWidget) -> None:
        """Opens right-aligned under the anchor, kept inside its screen."""
        self.adjustSize()
        pos = anchor.mapToGlobal(QPoint(anchor.width() - self.width(), anchor.height() + 6))
        screen = QGuiApplication.screenAt(pos) or QGuiApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            pos.setX(max(avail.left() + 8, min(pos.x(), avail.right() - self.width() - 8)))
            pos.setY(min(pos.y(), avail.bottom() - self.height() - 8))
        self.move(pos)
        self.show()
