"""Home page: where the user is in the workflow and what to do next."""

from html import escape as html_escape
from typing import Dict, Tuple

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget

import diagnostics
import filenames
import launcher
from gui.common import (
    _make_card, _wrap_vertical_scroll, btn_text, ClickableFrame, PAGE_ARTICLES, PAGE_AUDIT, PAGE_ICONS,
    PAGE_DESIGNER, PAGE_EDITOR, PAGE_EXTRACTION, PAGE_PROJECTS, PAGE_REQUIREMENTS, PAGE_SETTINGS,
    step_label, step_name, step_no, WORKFLOW_STEPS,
)
from gui import icons
from gui.theme import COLORS, SPACE

# Status pill of a Home row: text, text color, background.
_STATE_PILL = {
    "done": ("Done", COLORS["success"], COLORS["success_bg"]),
    "todo": ("To do", COLORS["warning"], COLORS["warning_bg"]),
    "optional": ("Optional", COLORS["text_muted"], COLORS["raised"]),
}


class HomePage:
    """MainWindow methods of this page (mixed into gui_app.MainWindow)."""

    def _build_overview_page(self) -> QWidget:
        container = QWidget()
        lay = QVBoxLayout(container)
        lay.setContentsMargins(SPACE["page_x"], SPACE["page_y"], SPACE["page_x"], SPACE["page_y"])
        lay.setSpacing(8)

        hero = _make_card("AccentCard")
        hl = QVBoxLayout(hero)
        hl.setContentsMargins(24, 20, 24, 20)
        hl.setSpacing(6)
        self.lbl_ov_project = QLabel("")
        self.lbl_ov_project.setTextFormat(Qt.RichText)
        self.lbl_ov_project.setWordWrap(True)
        hl.addWidget(self.lbl_ov_project)
        self.lbl_ov_next_desc = QLabel("")
        self.lbl_ov_next_desc.setWordWrap(True)
        self.lbl_ov_next_desc.setTextFormat(Qt.RichText)
        hl.addWidget(self.lbl_ov_next_desc)
        hl.addSpacing(8)
        nb = QHBoxLayout()
        self._ov_next_target_page: int = PAGE_PROJECTS
        self.btn_ov_next = QPushButton("Continue")
        self.btn_ov_next.setObjectName("PrimaryBtn")
        self.btn_ov_next.setMinimumHeight(36)
        self.btn_ov_next.setIcon(icons.icon("arrow_right", "#FFFFFF", 16))
        self.btn_ov_next.setLayoutDirection(Qt.RightToLeft)  # the arrow after the text
        self.btn_ov_next.clicked.connect(lambda: self.switch_page(self._ov_next_target_page))
        nb.addWidget(self.btn_ov_next)
        nb.addStretch(1)
        hl.addLayout(nb)
        lay.addWidget(hero)

        how = QLabel(
            "Put your articles in the project, describe what to extract, let the AI fill one Excel "
            "table, then check a random sample."
        )
        how.setObjectName("Muted")
        how.setWordWrap(True)
        lay.addWidget(how)

        lay.addSpacing(14)
        sec = QLabel("Your progress")
        sec.setObjectName("CardTitle")
        lay.addWidget(sec)
        lay.addSpacing(2)

        self.ov_rows: Dict[int, Tuple[QLabel, QLabel]] = {}
        for pg in WORKFLOW_STEPS:
            row = ClickableFrame()
            row.setToolTip(f"Open {step_label(pg)}")
            rl = QHBoxLayout(row)
            rl.setContentsMargins(12, 10, 14, 10)
            rl.setSpacing(14)
            tile = QLabel()
            tile.setFixedSize(36, 36)
            tile.setAlignment(Qt.AlignCenter)
            tile.setPixmap(icons.pixmap(PAGE_ICONS[pg], COLORS["text"], 18))
            tile.setStyleSheet(f"background-color: {COLORS['raised']}; border-radius: 9px;")
            texts = QVBoxLayout()
            texts.setSpacing(1)
            title = QLabel(f"{step_name(pg)} <span style='color:{COLORS['text_disabled']};'>· {step_no(pg)}</span>")
            title.setTextFormat(Qt.RichText)
            title.setStyleSheet(f"font-weight: 600; color: {COLORS['text_strong']}; background: transparent;")
            detail = QLabel("")
            detail.setObjectName("Muted")
            detail.setWordWrap(True)
            detail.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            texts.addWidget(title)
            texts.addWidget(detail)
            pill = QLabel("")
            pill.setAlignment(Qt.AlignCenter)
            pill.setFixedHeight(22)
            arrow = QLabel()
            arrow.setPixmap(icons.pixmap("chevron_right", COLORS["text_disabled"], 16))
            rl.addWidget(tile, 0, Qt.AlignVCenter)
            rl.addLayout(texts, 1)
            rl.addWidget(pill, 0, Qt.AlignVCenter)
            rl.addWidget(arrow, 0, Qt.AlignVCenter)
            row.clicked.connect(lambda p=pg: self.switch_page(p))
            lay.addWidget(row)
            self.ov_rows[pg] = (pill, detail)
        lay.addStretch(1)
        return _wrap_vertical_scroll(container)

    def _set_step_state(self, page: int, state: str, detail: str) -> None:
        """state: 'done', 'todo' or 'optional' (the row's status pill and the step list's icon)."""
        pill, lbl = self.ov_rows[page]
        text, fg, bg = _STATE_PILL[state]
        pill.setText(text)
        pill.setStyleSheet(f"background-color: {bg}; color: {fg}; border-radius: 11px; padding: 0 10px;"
                           " font-size: 12px; font-weight: 600;")
        lbl.setText(detail)
        if state == "done":
            self._nav_done.add(page)
        else:
            self._nav_done.discard(page)
        self._refresh_nav_icons()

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
            f"<span style='color:{COLORS['text_muted']};font-size:12px;'>Project</span><br>"
            f"<span style='font-family:Georgia,\"Noto Serif\",\"DejaVu Serif\",serif;font-size:24px;"
            f"color:{COLORS['text_strong']};'>{html_escape(proj_meta.get('name', ''))}</span>"
            + (f"<br><span style='color:{COLORS['text_muted']};'>{html_escape(desc[:200])}</span>" if desc else "")
        )
        self._ov_next_target_page = next_p
        self.lbl_ov_next_desc.setText(f"<span style='color:{COLORS['accent']};font-weight:600;'>Next</span>"
                                      f" &nbsp;{next_desc}")
        self.btn_ov_next.setText(btn_text(f"Go to {step_name(next_p)}"))
