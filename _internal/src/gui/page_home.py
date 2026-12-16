"""Home page: where the user is in the workflow and what to do next."""

from html import escape as html_escape
from typing import Dict, Tuple

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget

import diagnostics
import filenames
import launcher
from gui.common import (
    _make_card, _wrap_vertical_scroll, btn_text, ClickableFrame, PAGE_ARTICLES, PAGE_AUDIT,
    PAGE_DESIGNER, PAGE_EDITOR, PAGE_EXTRACTION, PAGE_PROJECTS, PAGE_REQUIREMENTS, PAGE_SETTINGS,
    step_label, step_name, step_no, WORKFLOW_STEPS,
)
from gui.theme import SPACE


class HomePage:
    """MainWindow methods of this page (mixed into gui_app.MainWindow)."""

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
