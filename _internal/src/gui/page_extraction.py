"""Run Extraction step: start/pause the extraction process, live log, progress and results."""

import datetime
import json
import os
from html import escape as html_escape
from pathlib import Path
from typing import Any, Dict, List, Optional

from PySide6.QtCore import QDateTime, QProcess, QProcessEnvironment, Qt, QTimer
from PySide6.QtGui import QFont, QTextCursor
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDateTimeEdit, QDialog, QDoubleSpinBox,
    QGridLayout, QHBoxLayout, QHeaderView, QLabel, QMessageBox, QPlainTextEdit, QProgressBar,
    QPushButton, QSizePolicy, QSpinBox, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

import aldet_shared
import app_paths
import diagnostics
import launcher
from gui.common import (
    _ANSI_RE, _ETA_RE, _LINE_BREAK_RE, _make_card, _open_local_path, _page_header, _PAUSING_RE,
    _PROG_RE, _SAVED_RE, _wrap_vertical_scroll, FitComboBox, PAGE_ARTICLES, PAGE_AUDIT,
    PAGE_DESIGNER, PAGE_EXTRACTION, PAGE_REQUIREMENTS, PAGE_SETTINGS, show_structured_error,
    step_label, step_name,
)
from gui.theme import SPACE


class ExtractionPage:
    """MainWindow methods of this page (mixed into gui_app.MainWindow)."""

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
        trim_h.addStretch(1)
        grid.addLayout(trim_h, 4, 0, 1, 4)

        self.chk_ai_evidence = QCheckBox("Ask the AI for Evidence ALDET cannot find in the text")
        self.chk_ai_evidence.setToolTip(
            "Every extracted value needs Evidence (file, page, excerpt). ALDET keeps the Evidence the AI gave with "
            "the records when the article text confirms it, and finds values printed in the article by itself "
            "(no AI cost). Checked: the values left (read from figures, calculated, reworded, or printed in many "
            "places) are sent to the AI in a few more requests. Unchecked: no extra request; those values keep "
            "whatever Evidence the first answers gave and show up in Review_Flags when it is missing."
        )
        self.chk_ai_evidence.setChecked(True)
        grid.addWidget(self.chk_ai_evidence, 6, 0, 1, 4)

        self.chk_skip_screening = QCheckBox("Skip screening: extract data from every article")
        self.chk_skip_screening.setToolTip(
            "Unchecked (default): the AI first screens each article with the prompt's inclusion rules; Out of scope, "
            "Review and Duplicate articles get no rows in the Database. Checked: no eligibility check — you already "
            "chose the articles, so every one is extracted and written as Included (the AI's own opinion, when it "
            "differed, is kept in the Screening sheet's Justification)."
        )
        grid.addWidget(self.chk_skip_screening, 7, 0, 1, 4)

        self.chk_tables_text = QCheckBox("Also send the table pages of each PDF as text (helps weaker models read tables)")
        self.chk_tables_text.setToolTip(
            "Models misread PDF tables more than any other part of an article. Checked: the pages of each PDF that "
            "carry a table caption are also sent as text with the columns kept apart, next to the PDF itself. "
            "Each request gets bigger (more tokens, slower on free plans with a tokens-per-minute limit), but the "
            "number of requests does not change. Tables that are pictures (scanned) get no text. Articles already "
            "read without it are read again, not taken from the article cache."
        )
        grid.addWidget(self.chk_tables_text, 8, 0, 1, 4)

        self.spn_parallel = QSpinBox()
        self.spn_parallel.setRange(0, 8)
        self.spn_parallel.setSpecialValueText("Auto")
        self.spn_parallel.setValue(0)
        self.spn_parallel.setToolTip(
            "How many articles the AI reads at the same time. Auto picks it from your plan's requests per minute "
            "(1 article below 10 RPM, otherwise about 1 article per 3 RPM, at most 4). The RPM, TPM and daily limits are always respected; "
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
        stamp = datetime.datetime.now().strftime("[%H:%M:%S] ")
        clean = (launcher.redact_secrets(_ANSI_RE.sub("", ln).rstrip("\r\n")) for ln in lines)
        text = "".join((stamp + c if c.strip() else c) + "\n" for c in clean)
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

        self.ext_log.appendPlainText(datetime.datetime.now().strftime("[%H:%M:%S] ") + launcher.redact_secrets(clean))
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
        note = QLabel("Stronger models extract more records and values but usually have smaller free quotas. "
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
            self._write_full_extract_log_lines(
                [f"ALDET extraction log · started {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')} · prompt '{prompt_path.name}'"])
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
            if not self.chk_ai_evidence.isChecked():
                args.append("--no-ai-evidence")
            if self.chk_skip_screening.isChecked():
                args.append("--no-screening")
            if self.chk_tables_text.isChecked():
                args.append("--tables-as-text")
            args.extend(["--workers", str(self.spn_parallel.value())])
            args.extend(["--on-duplicate", str(self.cmb_ext_dup.currentData() or "skip")])
            if settings.get("plan_model") and settings["plan_model"] != settings["model"]:
                args.extend(["--plan-model", str(settings["plan_model"]),
                             "--plan-rpm", str(settings["plan_rates"]["rpm"]),
                             "--plan-tpm", str(settings["plan_rates"]["tpm"]),
                             "--plan-daily-limit", str(settings["plan_rates"]["rpd"])])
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
            # The output is read back as UTF-8: a piped stdout on Windows would otherwise be cp1252.
            env.insert("PYTHONIOENCODING", "utf-8:replace")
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
        self._write_full_extract_log_lines(
            [f"Extraction process ended {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')} (exit code {exit_code})"])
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
