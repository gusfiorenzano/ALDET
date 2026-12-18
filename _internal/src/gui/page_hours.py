"""Free API Schedule tool: best hours heatmap and quota reset times."""

import datetime
from typing import List

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

import launcher
from gui.common import (
    _make_card, _wrap_vertical_scroll, ApiPingThread, PAGE_HOURS, show_structured_error,
    step_label,
)
from gui.theme import COLORS, SPACE


class HoursPage:
    """MainWindow methods of this page (mixed into gui_app.MainWindow)."""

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
                bg, fg, tag = COLORS["success_bg"], COLORS["success"], "Best"
            elif ld == "moderate":
                mod_h.append(h)
                bg, fg, tag = COLORS["warning_bg"], COLORS["warning"], "Moderate"
            else:
                peak_h.append(h)
                bg, fg, tag = COLORS["danger_bg"], COLORS["danger"], "Peak"
            border = f"2px solid {COLORS['accent_text']}" if h == cur_h else f"1px solid {COLORS['raised']}"
            now_tag = " (NOW)" if h == cur_h else ""
            tile.setText(f"{h:02d}:00{now_tag}\n{tag}")
            tile.setStyleSheet(
                f"background-color:{bg}; color:{fg}; border:{border}; border-radius:6px; font-weight:700; font-size:12px;"
            )

        self.lbl_hrs_legend.setText(
            f"<span style='color:{COLORS['success']};font-weight:700;'>Best / Off-Peak:</span> {launcher._summarize_hour_ranges(best_h)} &nbsp;&nbsp;|&nbsp;&nbsp; "
            f"<span style='color:{COLORS['warning']};font-weight:700;'>Moderate:</span> {launcher._summarize_hour_ranges(mod_h)} &nbsp;&nbsp;|&nbsp;&nbsp; "
            f"<span style='color:{COLORS['danger']};font-weight:700;'>Peak (Avoid):</span> {launcher._summarize_hour_ranges(peak_h)}"
        )

    def action_hours_ping(self) -> None:
        s = launcher.load_settings()
        self.btn_hrs_ping.setEnabled(False)
        self.lbl_hrs_ping.setText(f"<span style='color:{COLORS['accent_text']};'>Pinging...</span>")
        self.ping_thread = ApiPingThread(s)
        self.ping_thread.finished_ping.connect(self._on_hours_ping_done)
        self.ping_thread.start()

    def _on_hours_ping_done(self, ok: bool, msg: str, dt: float) -> None:
        self.btn_hrs_ping.setEnabled(True)
        if ok:
            self.lbl_hrs_ping.setText(f"<span style='color:{COLORS['success']};font-weight:700;'>Available now ({dt:.1f}s) — {msg}</span>")
        else:
            self.lbl_hrs_ping.setText(f"<span style='color:{COLORS['danger']};font-weight:700;'>Unavailable / Error</span>")
            show_structured_error(self, "Live Availability Ping", msg, open_logs_cb=self.open_developer_logs_tab)
