"""Prompt Editor step: edit the prompt text, find/replace, sections and quality coach."""

import re
from html import escape as html_escape
from pathlib import Path
from typing import List

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QKeySequence, QShortcut, QTextCursor
from PySide6.QtWidgets import (
    QHBoxLayout, QInputDialog, QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QProgressBar,
    QPushButton, QScrollArea, QSplitter, QVBoxLayout, QWidget,
)

import launcher
import prompt_builder
from gui.common import (
    _make_card, _open_local_path, _page_header, FitComboBox, MAX_PROMPT_EDIT_BYTES, PAGE_EDITOR,
    show_structured_error,
)
from gui.theme import COLORS, SPACE


class EditorPage:
    """MainWindow methods of this page (mixed into gui_app.MainWindow)."""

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
            3: ("CRITICAL", COLORS["danger"], COLORS["danger_bg"]),
            2: ("IMPORTANT", COLORS["warning"], COLORS["warning_bg"]),
            1: ("POLISH", COLORS["accent_text"], COLORS["accent_bg"]),
        }
        todo = [c for c in checks if not c["ok"]]
        done = [c for c in checks if c["ok"]]
        parts: List[str] = []
        if not raw.strip():
            parts.append(f"<p style='color:{COLORS['text_muted']};'>Select or write a prompt to see suggestions.</p>")
        elif not todo:
            parts.append(
                f"<p style='color:{COLORS['success']};font-weight:700;'>Every check passes. Next best step: run a Pilot "
                "extraction on 3–5 articles (Run Extraction step) and compare the rows with the papers.</p>"
            )
        else:
            parts.append(
                f"<p style='color:{COLORS['text']};'><b>{len(todo)} suggestion(s)</b>, most important first. "
                "Each one names the problem, why it hurts extraction, and how to fix it.</p>"
            )
        for c in todo:
            label, fg, bg = badge.get(c["priority"], badge[1])
            block = (
                f"<div style='margin-bottom:12px;'>"
                f"<span style='background:{bg};color:{fg};font-weight:700;font-size:11px;'>&nbsp;{label}&nbsp;</span> "
                f"<span style='color:{COLORS['text']};font-weight:700;'>{html_escape(c['title'])}</span><br>"
                f"<span style='color:{COLORS['text_muted']};'><b>Why:</b> {html_escape(c['why'])}</span><br>"
                f"<span style='color:{COLORS['text']};'><b>Fix:</b> {html_escape(c['fix'])}</span>"
            )
            if c.get("detail"):
                block += f"<br><span style='color:{COLORS['warning']};'><b>Where:</b> {html_escape(c['detail'])}</span>"
            if c.get("example"):
                block += (
                    f"<br><span style='color:{COLORS['text_muted']};'><b>Example:</b></span> "
                    f"<span style='color:{COLORS['accent_text']};font-family:monospace;'>{html_escape(c['example'])}</span>"
                )
            parts.append(block + "</div>")
        if done:
            parts.append(
                f"<p style='color:{COLORS['text_disabled']};margin-top:6px;'><b>Already good:</b><br>"
                + "<br>".join(f"<span style='color:{COLORS['success']};'>✓</span> {html_escape(c['title'])}" for c in done)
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
