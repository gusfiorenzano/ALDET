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

import sys
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import codecs
import getpass
import hashlib
import os
import re
import tempfile
import threading
import time
from html import escape as html_escape
from typing import Any, Dict, Optional

from PySide6.QtCore import QEvent, QProcess, QRect, QSize, Qt, QTimer
from PySide6.QtGui import (
    QCloseEvent, QColor, QFont, QGuiApplication, QIcon, QKeySequence, QLinearGradient, QPainter,
    QPen, QPixmap, QShortcut,
)
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QLabel, QMainWindow, QMessageBox, QPushButton, QSizePolicy,
    QSplashScreen, QStackedWidget, QVBoxLayout, QWidget,
)

import app_paths
import diagnostics
import launcher
import prompt_builder
from gui.common import (
    _open_local_path, ApiPingThread, AttentionNotifier, btn_text, clock_12h, ClickableLabel, PAGE_ARTICLES, PAGE_AUDIT,
    PAGE_DESIGNER, PAGE_EDITOR, PAGE_EXTRACTION, PAGE_HOURS, PAGE_MANAGE, PAGE_OVERVIEW,
    PAGE_PROJECTS, PAGE_REQUIREMENTS, PAGE_SETTINGS, polish_interaction, show_structured_error,
    SIDEBAR_AUTO_HIDE_WIDTH, SIDEBAR_WIDTH, step_name, step_no, TOOL_PAGES, WORKFLOW_ORDER,
    WORKFLOW_STEPS,
)
from gui.page_ai_settings import AiSettingsPage
from gui.page_articles import ArticlesPage
from gui.page_audit import AuditPage
from gui.page_designer import DesignerPage
from gui.page_editor import EditorPage
from gui.page_extraction import ExtractionPage
from gui.page_home import HomePage
from gui.page_hours import HoursPage
from gui.page_manage import ManagePage
from gui.page_projects import ProjectsPage
from gui.page_requirements import RequirementsPage
from gui.quota_popup import QuotaDropdown
from gui import icons
from gui.common import PAGE_ICONS
from gui.theme import (
    apply_theme, build_app_icon, COLORS,
    ICON_PNG_256, ICON_PNG_32,
)


class MainWindow(
    ProjectsPage,
    HomePage,
    ArticlesPage,
    RequirementsPage,
    AiSettingsPage,
    DesignerPage,
    EditorPage,
    ExtractionPage,
    AuditPage,
    HoursPage,
    ManagePage,
    QMainWindow,
):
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
        tb_h.setSpacing(6)

        # Show/hide the step list: an icon button, first in the top bar, so it never moves.
        self.btn_toggle_sidebar = QPushButton()
        self.btn_toggle_sidebar.setObjectName("IconBtn")
        self.btn_toggle_sidebar.setFixedSize(32, 32)
        self.btn_toggle_sidebar.setIconSize(QSize(18, 18))
        self.btn_toggle_sidebar.setCursor(Qt.PointingHandCursor)
        self.btn_toggle_sidebar.setAccessibleName("Show or hide the step list")
        self.btn_toggle_sidebar.setIcon(icons.icon("sidebar", COLORS["text_muted"]))
        self.btn_toggle_sidebar.setToolTip("Hide the step list on the left (Ctrl+B)")
        self.btn_toggle_sidebar.clicked.connect(self.toggle_sidebar)
        self.shortcut_sidebar = QShortcut(QKeySequence("Ctrl+B"), self)
        self.shortcut_sidebar.activated.connect(self.toggle_sidebar)
        tb_h.addWidget(self.btn_toggle_sidebar)
        tb_h.addSpacing(4)

        if ICON_PNG_32.exists():
            logo_top = QLabel()
            logo_top.setPixmap(QPixmap(str(ICON_PNG_32)).scaled(20, 20, Qt.KeepAspectRatio, Qt.SmoothTransformation))
            logo_top.setFixedSize(20, 20)
            tb_h.addWidget(logo_top)

        top_brand = QLabel("ALDET")
        top_brand.setObjectName("Brand")
        top_brand.setToolTip("Academic Literature Data Extractor")
        tb_h.addWidget(top_brand)

        self.lbl_top_version = QLabel(f"{launcher.APP_VERSION} {launcher.APP_RELEASE_STAGE.lower()}")
        self.lbl_top_version.setToolTip(f"ALDET {launcher.APP_VERSION_FULL}")
        self.lbl_top_version.setObjectName("Muted")
        tb_h.addWidget(self.lbl_top_version)

        slash = QLabel("/")
        slash.setStyleSheet(f"color: {COLORS['text_disabled']}; font-size: 16px; padding: 0 2px;")
        tb_h.addWidget(slash)

        # Current project, like a breadcrumb: click to switch, create or manage projects.
        self.btn_top_project = QPushButton("Project")
        self.btn_top_project.setObjectName("CrumbBtn")
        self.btn_top_project.setIcon(icons.icon("folder", COLORS["text_muted"], 16))
        self.btn_top_project.setCursor(Qt.PointingHandCursor)
        self.btn_top_project.setFixedHeight(30)
        self.btn_top_project.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        self.btn_top_project.clicked.connect(lambda: self.switch_page(PAGE_PROJECTS))
        tb_h.addWidget(self.btn_top_project, 0)

        # The AI/usage text can be long: it may shrink (and is elided) instead of widening the window.
        self.lbl_top_ai = ClickableLabel("")
        self.lbl_top_ai.clicked.connect(self._show_quota_details)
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
        sb_outer.setContentsMargins(10, 12, 10, 12)
        sb_outer.setSpacing(0)

        self.sidebar_content = QWidget()
        sb = QVBoxLayout(self.sidebar_content)
        sb.setContentsMargins(0, 0, 0, 0)
        sb.setSpacing(2)
        sb_outer.addWidget(self.sidebar_content, 1)
        self._sidebar_expanded = True

        self.nav_buttons: Dict[int, QPushButton] = {}

        self._nav_done: set = set()

        def _add_nav_section(label_txt: str) -> None:
            sb.addSpacing(14)
            sec = QLabel(label_txt)
            sec.setObjectName("NavSection")
            sb.addWidget(sec)
            sb.addSpacing(2)

        def _add_nav_btn(title_txt: str, page_idx: int) -> None:
            btn = QPushButton("  " + btn_text(title_txt))  # room between the icon and the text
            btn.setObjectName("NavBtn")
            btn.setIconSize(QSize(17, 17))
            btn.setFixedHeight(34)
            btn.setCursor(Qt.PointingHandCursor)
            btn.clicked.connect(lambda checked=False, i=page_idx: self.switch_page(i))
            sb.addWidget(btn)
            self.nav_buttons[page_idx] = btn

        _add_nav_btn("Home", PAGE_OVERVIEW)
        _add_nav_section("Workflow")
        for pg in WORKFLOW_STEPS:
            _add_nav_btn(step_name(pg), pg)
            self.nav_buttons[pg].setToolTip(f"Step {step_no(pg)} of {len(WORKFLOW_STEPS)}")
        _add_nav_section("Tools")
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
        footer.setFixedHeight(56)
        ft_h = QHBoxLayout(footer)
        ft_h.setContentsMargins(28, 10, 28, 10)
        ft_h.setSpacing(10)

        self.lbl_footer_step = QLabel("")
        self.lbl_footer_step.setObjectName("Muted")
        self.lbl_footer_step.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        ft_h.addWidget(self.lbl_footer_step, 1)

        self.btn_footer_prev = QPushButton(" Back")
        self.btn_footer_prev.setIcon(icons.icon("arrow_left", COLORS["text"], 16))
        self.btn_footer_prev.setToolTip("Previous step (Alt+Left)")
        self.btn_footer_prev.clicked.connect(self._on_footer_prev)
        self.btn_footer_next = QPushButton("Next")
        self.btn_footer_next.setObjectName("PrimaryBtn")
        self.btn_footer_next.setIcon(icons.icon("arrow_right", COLORS["on_primary"], 16))
        self.btn_footer_next.setLayoutDirection(Qt.RightToLeft)  # the arrow after the text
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

    _polish_interaction = staticmethod(polish_interaction)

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

    def _refresh_nav_icons(self) -> None:
        """Each step's icon; a finished workflow step shows a green check unless it is open."""
        cur = self.stack.currentIndex() if hasattr(self, "stack") else -1
        for p_i, btn in self.nav_buttons.items():
            if p_i == cur:
                btn.setIcon(icons.icon(PAGE_ICONS.get(p_i, "home"), COLORS["accent"], 17))
            elif p_i in self._nav_done:
                btn.setIcon(icons.icon("check_circle", COLORS["success"], 17))
            else:
                btn.setIcon(icons.icon(PAGE_ICONS.get(p_i, "home"), COLORS["text_subtle"], 17))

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
                self.btn_footer_next.setText(btn_text(f"Next: {step_name(nxt)}"))
                self.btn_footer_next.setIcon(icons.icon("arrow_right", COLORS["on_primary"], 16))
            else:
                self.btn_footer_next.setText("Open Results Folder")
                self.btn_footer_next.setIcon(icons.icon("folder", COLORS["on_primary"], 16))
        else:
            self.lbl_footer_step.setText("Tool")
            self.btn_footer_prev.setVisible(False)
            self.btn_footer_next.setVisible(True)
            self.btn_footer_next.setText("Back to Home")
            self.btn_footer_next.setIcon(icons.icon("home", COLORS["on_primary"], 16))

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
        models = launcher.get_models_api_usage(s)
        usage = next(u for u in models if u["active"])
        main = models[0]
        # The main model's quota is used up and a backup model carries on: show the backup's quota.
        on_backup = usage is not main
        req_n, rpd_n, left_n = usage["requests_today"], usage["rpd_limit"], usage["left"]
        tok_n = usage["tokens_today"]
        pct = usage["pct"]
        reset_at = usage["reset_at"]
        reset_str = clock_12h(reset_at)  # always within the next 24 hours
        tok_str = f"{tok_n / 1000.0:.1f}k tokens" if tok_n >= 1000 else f"{tok_n} tokens"
        if pct >= 95:
            u_color = COLORS["danger"]
        elif pct >= 75:
            u_color = COLORS["warning"]
        else:
            u_color = COLORS["accent_text"]
        left_txt = "quota used up" if usage["exhausted"] else f"{left_n:,} requests left"
        per_art, arts_left = usage["requests_per_article"], usage["articles_left"]
        if arts_left is not None and not usage["exhausted"]:
            left_txt += f" (≈ {arts_left:,} article{'s' if arts_left != 1 else ''})"
        if per_art:
            art_tip = (f"Articles: about {per_art:.1f} requests per article in your extractions of the last "
                       f"{launcher.api_usage.HISTORY_DAYS} days (follow-ups and retries included), so the "
                       f"{left_n:,} requests left are about {arts_left:,} articles. Long articles, many "
                       "records or a bigger prompt need more.\n")
        else:
            art_tip = "Articles: the estimate of articles left appears once ALDET has extracted an article.\n"
        backup_html = (f" <span style='color:{COLORS['text_muted']};'>(backup · {html_escape(main['model'])} used up)</span>"
                       if on_backup else "")
        self.lbl_top_ai.setTextFormat(Qt.RichText)
        self.lbl_top_ai.setText(
            f"{html_escape(usage['model'])}{backup_html} &nbsp;·&nbsp; "
            f"<span style='color:{u_color};font-weight:700;'>{left_txt}</span> &nbsp;·&nbsp; resets {reset_str}"
        )
        limit_src = ("the limit the provider reported when the quota last ran out" if usage["limit_from_provider"]
                     else "the requests per day (RPD) set in AI & API Key" if not on_backup
                     else "the plan's requests per day for this model")
        backup_tip = (f"The daily quota of the main model {main['model']} is used up: the extraction goes on "
                      f"with the backup model {usage['model']}.\n" if on_backup else "")
        self.lbl_top_ai.setToolTip(
            f"Active AI: {pname} — {usage['model']}\n"
            f"{backup_tip}"
            f"Used today: {req_n:,} of {rpd_n:,} requests ({pct:.0f}%) · {tok_str}\n"
            f"Limit: {limit_src}.\n"
            f"{art_tip}"
            f"The quota resets at {reset_at.strftime('%d/%m')} {clock_12h(reset_at)} (your time).\n"
            "Estimate: ALDET counts only the requests it sends with this model and key. Use of the same "
            "key elsewhere is not seen until the provider reports the quota used up.\n"
            "Click to see the quota of every model the extraction uses."
        )

    def _show_quota_details(self) -> None:
        """Dropdown under the badge: the quota of every model the extraction uses, and its reset."""
        pop = getattr(self, "_quota_dropdown", None)
        if pop is None:
            pop = self._quota_dropdown = QuotaDropdown(self)
        # A click on the badge while the dropdown is open closes it (Qt closes the popup first).
        if pop.isVisible() or time.monotonic() - pop.closed_at < 0.25:
            pop.hide()
            return
        s = launcher.load_settings()
        pop.populate(s, launcher.get_models_api_usage(s))
        pop.show_under(self.lbl_top_ai)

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
        self._refresh_nav_icons()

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
    pm.fill(QColor(COLORS["bg"]))

    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    p.setPen(QPen(QColor(COLORS["raised"]), 1))
    p.drawRect(0, 0, w - 1, h - 1)
    grad = QLinearGradient(0, 0, w, 0)
    grad.setColorAt(0.0, QColor(COLORS["primary"]))
    grad.setColorAt(1.0, QColor(COLORS["accent_text"]))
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

    _text(QRect(128, 40, w - 160, 48), COLORS["text_strong"], 36, QFont.Weight.Bold, "ALDET")
    _text(QRect(128, 88, w - 160, 24), COLORS["text_muted"], 15, QFont.Weight.Normal, "Academic Literature Data Extractor")
    _text(QRect(128, 112, w - 160, 20), COLORS["link"], 13, QFont.Weight.Bold, launcher.APP_RELEASE_LABEL)
    _text(QRect(36, 184, w - 72, 26), COLORS["text"], 15, QFont.Weight.Bold, "Starting ALDET\u2026")
    p.fillRect(36, 246, w - 72, 4, QColor(COLORS["raised"]))
    seg = QLinearGradient(36, 0, 36 + (w - 72) * 0.3, 0)
    seg.setColorAt(0.0, QColor(COLORS["primary"]))
    seg.setColorAt(1.0, QColor(COLORS["accent_text"]))
    p.fillRect(36, 246, int((w - 72) * 0.3), 4, seg)
    p.end()
    return QSplashScreen(pm)



def _preload_slow_modules() -> None:
    """Imports openpyxl in a background thread once the window is up: its first import takes a
    second or more on Windows and would otherwise freeze the first visit to Audit & Results."""
    def _load() -> None:
        try:
            import openpyxl  # noqa: F401
        except Exception:
            pass  # a missing package is reported by System Check; the pages import it again when needed
    threading.Thread(target=_load, name="aldet-preload", daemon=True).start()


def main() -> None:
    _set_windows_app_identity()
    app = QApplication.instance() or QApplication(sys.argv)  # aldet_app may have created it
    # Fusion style guarantees identical look & feel across Windows, Linux, and macOS
    app.setStyle("Fusion")
    app.setApplicationName("aldet")
    app.setApplicationDisplayName("ALDET — Academic Literature Data Extractor")
    QGuiApplication.setDesktopFileName("aldet")
    apply_theme(app)  # light or dark, as the system is set: before any window is built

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
    QTimer.singleShot(1500, _preload_slow_modules)
    sys.exit(app.exec())



if __name__ == "__main__":
    main()
