"""Audit & Results step: audit sample, review, column accuracy and AI prompt improvement."""

import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QDialog, QGridLayout, QHBoxLayout, QHeaderView, QLabel,
    QMessageBox, QPushButton, QSpinBox, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

import aldet_shared
import audit_session
import launcher
import prompt_builder
from gui.common import (
    _make_card, _open_local_path, _page_header, _wrap_vertical_scroll, FitComboBox, PAGE_AUDIT,
    PAGE_EXTRACTION, polish_interaction, show_structured_error,
)
from gui.theme import COLORS, SPACE


class AuditPage:
    """MainWindow methods of this page (mixed into gui_app.MainWindow)."""

    def _build_audit_page(self) -> QWidget:
        container = QWidget()
        lay = QVBoxLayout(container)
        lay.setContentsMargins(SPACE["page_x"], SPACE["page_y"], SPACE["page_x"], SPACE["page_y"])
        lay.setSpacing(12)

        _page_header(lay, PAGE_AUDIT, "Open your Excel table. To check the AI's work, ALDET can add an 'Audit' sheet with a "
                     "random sample of rows for you to compare against the articles.")
        how = QLabel(
            "<b>Pilot check, column by column:</b> click <b>Create Audit Sheet</b>, then <b>Review Audit</b>: each "
            "sampled row is shown beside its article (search it, switch to the supplements). Correct the wrong values, "
            "add a note to a column or to the whole row, and click <b>Mark Audited &amp; Next</b>. Then click "
            "<b>Column Accuracy</b>: ALDET compares each reviewed row with the AI's original and shows which columns "
            "need a better rule; <b>Improve Prompt with AI</b> there proposes new rules from the errors and your notes, "
            "and you choose which ones go into the prompt. "
            f"<span style='color:{COLORS['text_muted']};'>You can also review the Audit sheet in Excel: correct the cells, set "
            "<i>Audit_Status</i> to VERIFIED or DIVERGENT, save and close it.</span>"
        )
        how.setTextFormat(Qt.RichText)
        how.setWordWrap(True)
        how.setObjectName("Muted")
        lay.addWidget(how)

        card = _make_card()
        cg = QGridLayout(card)
        cg.setContentsMargins(16, 14, 16, 14)
        cg.setSpacing(10)
        self.cmb_audit_xlsx = FitComboBox()
        self.cmb_audit_xlsx.currentIndexChanged.connect(self._preview_selected_workbook_summary)
        self.spn_audit_pct = QSpinBox()
        self.spn_audit_pct.setRange(1, 100)
        self.spn_audit_pct.setValue(20)
        self.spn_audit_pct.setSuffix(" %")
        self.spn_audit_seed = QSpinBox()
        self.spn_audit_seed.setRange(1, 999999)
        self.spn_audit_seed.setValue(42)

        self.spn_audit_seed.setToolTip("The same number always picks the same rows (reproducible sample).")
        self.spn_audit_pct.setMaximumWidth(110)
        self.spn_audit_seed.setMaximumWidth(120)
        btn_open_wb = QPushButton("Open in Excel")
        btn_open_wb.clicked.connect(self.action_open_selected_audit_wb)
        btn_run_aud = QPushButton("Create Audit Sheet")
        btn_run_aud.clicked.connect(self.action_run_audit)
        btn_review = QPushButton("Review Audit")
        btn_review.setObjectName("PrimaryBtn")
        btn_review.setToolTip("Check the Audit rows here, each one beside its article and supplements.")
        btn_review.clicked.connect(self.action_review_audit)
        btn_acc = QPushButton("Column Accuracy")
        btn_acc.setToolTip("Compare the reviewed Audit rows with the AI's original rows: accuracy of every column.")
        btn_acc.clicked.connect(self.action_column_accuracy)

        cg.addWidget(QLabel("Workbook:"), 0, 0)
        cg.addWidget(self.cmb_audit_xlsx, 0, 1, 1, 5)
        cg.addWidget(btn_open_wb, 0, 6)
        cg.addWidget(QLabel("Audit sample:"), 1, 0)
        cg.addWidget(self.spn_audit_pct, 1, 1)
        cg.addWidget(QLabel("Seed:"), 1, 2)
        cg.addWidget(self.spn_audit_seed, 1, 3)
        cg.addWidget(btn_run_aud, 1, 4)
        cg.addWidget(btn_review, 1, 5)
        cg.addWidget(btn_acc, 1, 6)
        cg.setColumnStretch(1, 1)
        lay.addWidget(card)

        self.tbl_summary_preview = QTableWidget(0, 4)
        self.tbl_summary_preview.setAlternatingRowColors(True)
        self.tbl_summary_preview.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tbl_summary_preview.setHorizontalHeaderLabels(["Metric / Column", "Value / Filled", "Notes / Missing", "Details / %"])
        self.tbl_summary_preview.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.tbl_summary_preview.setMinimumHeight(260)
        lay.addWidget(self.tbl_summary_preview, 1)
        return _wrap_vertical_scroll(container)

    def refresh_audit_page(self) -> None:
        previous = self.cmb_audit_xlsx.currentData()
        xlsx_files = sorted(
            [p for p in launcher.RESULTS_DIR.glob("*.xlsx") if not p.name.startswith(".") and not p.name.startswith("~$") and not p.name.endswith(".tmp.xlsx")],
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        # Signals stay blocked while the list is rebuilt, so the workbook is read once (below),
        # not once more for the selection change that adding the first entry causes.
        self.cmb_audit_xlsx.blockSignals(True)
        try:
            self.cmb_audit_xlsx.clear()
            for p in xlsx_files:
                kb = p.stat().st_size / 1024.0
                self.cmb_audit_xlsx.addItem(f"{p.name}  ({kb:.1f} KB)", str(p))
            kept = self.cmb_audit_xlsx.findData(previous) if previous else -1
            if kept >= 0:
                self.cmb_audit_xlsx.setCurrentIndex(kept)
        finally:
            self.cmb_audit_xlsx.blockSignals(False)
        self._preview_selected_workbook_summary()

    def _preview_selected_workbook_summary(self) -> None:
        self.tbl_summary_preview.setRowCount(0)
        p_str = self.cmb_audit_xlsx.currentData()
        if not p_str or not Path(p_str).exists():
            return
        try:
            import openpyxl
            wb = openpyxl.load_workbook(p_str, read_only=True, data_only=True)
            try:
                if "Summary" not in wb.sheetnames:
                    return
                ws = wb["Summary"]
                for row in ws.iter_rows(min_row=2, values_only=True):
                    vals = [str(v) if v is not None else "" for v in (list(row) + ["", "", "", ""])[:4]]
                    if not any(vals):
                        continue
                    r = self.tbl_summary_preview.rowCount()
                    self.tbl_summary_preview.insertRow(r)
                    for c_i, txt in enumerate(vals):
                        self.tbl_summary_preview.setItem(r, c_i, QTableWidgetItem(txt))
            finally:
                wb.close()
        except Exception as e:
            show_structured_error(self, "Read Workbook Summary", e, exc=e, open_logs_cb=self.open_developer_logs_tab)

    def action_run_audit(self) -> None:
        try:
            p_str = self.cmb_audit_xlsx.currentData()
            if not p_str or not Path(p_str).exists():
                QMessageBox.warning(self, "No Workbook Selected", "Select an existing .xlsx workbook first.")
                return
            reviewed = self._reviewed_audit_rows(Path(p_str))
            if reviewed and QMessageBox.question(
                self, "Replace Reviewed Audit?",
                f"The Audit sheet of '{Path(p_str).name}' already has {reviewed} reviewed row(s) (VERIFIED or DIVERGENT).\n\n"
                "Creating a new Audit sheet replaces it and those reviews are lost. Continue?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            ) != QMessageBox.Yes:
                return
            ok = launcher.run_standalone_excel_audit(Path(p_str), percent=self.spn_audit_pct.value(), seed=self.spn_audit_seed.value())
            self._preview_selected_workbook_summary()
            if ok:
                QMessageBox.information(self, "Audit Sheet Ready", f"Generated {self.spn_audit_pct.value()}% Human Audit sheet in '{Path(p_str).name}'.")
            else:
                QMessageBox.warning(self, "Audit Notice", "Could not generate Audit sheet — verify that 'Database' contains extracted rows and the file is closed in Excel.")
        except Exception as e:
            show_structured_error(self, "Generate Human Audit Sheet", e, exc=e, open_logs_cb=self.open_developer_logs_tab)

    @staticmethod
    def _reviewed_audit_rows(path: Path) -> int:
        """Rows of the workbook's Audit sheet already marked VERIFIED or DIVERGENT (0 if none or unreadable)."""
        try:
            import openpyxl
            wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
            try:
                if "Audit" not in wb.sheetnames:
                    return 0
                rows = wb["Audit"].iter_rows(values_only=True)
                headers = [str(h or "") for h in next(rows, [])]
                if "Audit_Status" not in headers:
                    return 0
                i = headers.index("Audit_Status")
                return sum(1 for r in rows if len(r) > i and str(r[i] or "").strip().upper() in ("VERIFIED", "DIVERGENT"))
            finally:
                wb.close()
        except Exception:
            return 0

    def action_review_audit(self) -> None:
        """Opens the Review Audit window for the selected workbook's Audit sheet."""
        p_str = self.cmb_audit_xlsx.currentData()
        if not p_str or not Path(p_str).exists():
            QMessageBox.warning(self, "No Workbook Selected", "Select an existing .xlsx workbook first.")
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            from audit_review import AuditReviewDialog
            dlg = AuditReviewDialog(Path(p_str), launcher.ARTICLES_DIR, self)
        except ValueError as e:
            QMessageBox.information(self, "No Audit Sheet", str(e))
            return
        except PermissionError:
            QMessageBox.warning(self, "Workbook Is Open", "Close the workbook in Excel first, then click Review Audit again.")
            return
        except Exception as e:
            show_structured_error(self, "Review Audit", e, exc=e, open_logs_cb=self.open_developer_logs_tab)
            return
        finally:
            QApplication.restoreOverrideCursor()
        polish_interaction(dlg)
        dlg.exec()
        self._preview_selected_workbook_summary()

    def action_column_accuracy(self) -> None:
        """Pilot check: accuracy of every column from the reviewed Audit rows, saved as a sheet and shown here."""
        p_str = self.cmb_audit_xlsx.currentData()
        if not p_str or not Path(p_str).exists():
            QMessageBox.warning(self, "No Workbook Selected", "Select an existing .xlsx workbook first.")
            return
        path = Path(p_str)
        try:
            import openpyxl
            wb = openpyxl.load_workbook(path)
            try:
                if "Audit" not in wb.sheetnames:
                    QMessageBox.information(self, "No Audit Sheet", "Click Create Audit Sheet first, then review its rows in Excel.")
                    return
                overview, rows = aldet_shared.compute_column_accuracy(wb)
                if not overview["reviewed_records"]:
                    QMessageBox.information(
                        self, "Nothing Reviewed Yet",
                        "No Audit row is marked VERIFIED or DIVERGENT yet.\n\nIn Excel, correct the wrong cells of each "
                        "Audit row, set Audit_Status, save and close the file, then click Column Accuracy again.",
                    )
                    return
                rules = aldet_shared.dictionary_rules(wb)
                notes = audit_session.review_notes(wb)
                aldet_shared.write_accuracy_sheet(wb, rows)
                saved = True
                try:
                    tmp = path.with_suffix(".tmp.xlsx")
                    wb.save(tmp)
                    os.replace(tmp, path)
                except PermissionError:
                    saved = False
            finally:
                wb.close()
        except Exception as e:
            show_structured_error(self, "Column Accuracy", e, exc=e, open_logs_cb=self.open_developer_logs_tab)
            return
        self._show_accuracy_dialog(path, overview, rows, rules, saved, notes)

    def _show_accuracy_dialog(self, path: Path, overview: Dict[str, Any], rows: List[Dict[str, Any]],
                              rules: Dict[str, str], saved: bool, notes: Optional[Dict[str, Any]] = None) -> None:
        dlg = QDialog(self)
        dlg.setWindowTitle(f"Column Accuracy — {path.name}")
        dlg.resize(1000, 640)
        dl = QVBoxLayout(dlg)
        counts = overview["status_counts"]
        pending = sum(v for k, v in counts.items() if k not in ("VERIFIED", "DIVERGENT"))
        acc = overview["cell_accuracy_%"]
        head = QLabel(
            f"<b>{overview['reviewed_records']}</b> reviewed record(s) · {pending} still pending · "
            f"overall cell accuracy <b>{acc if acc is not None else '—'}%</b> · "
            f"<b>{overview['columns_below_90']}</b> column(s) below 90%."
            + (f"<br><span style='color:{COLORS['warning']};'>{overview['unmatched']} Audit row(s) had no matching Database row "
               "and were skipped.</span>" if overview["unmatched"] else "")
            + ("<br>Saved as the <b>Column_Accuracy</b> sheet of the workbook." if saved else
               f"<br><span style='color:{COLORS['warning']};'>The workbook is open in Excel, so the Column_Accuracy sheet was not "
               "saved. Close it and click Column Accuracy again to keep it.</span>")
            + "<br><b>Improve Prompt with AI</b> asks your AI for better rules for the weakest columns, from these "
              "errors and your review notes; you choose which ones go into the prompt, then run a new pilot."
        )
        head.setTextFormat(Qt.RichText)
        head.setWordWrap(True)
        dl.addWidget(head)
        cols = ["Column", "Audited_records", "Accuracy_%", "Wrong_value", "Missed", "Invented", "Examples"]
        tbl = QTableWidget(len(rows), len(cols))
        tbl.setHorizontalHeaderLabels(["Column", "Records", "Accuracy %", "Wrong", "Missed", "Invented", "Error examples (AI → correct)"])
        tbl.setEditTriggers(QAbstractItemView.NoEditTriggers)
        tbl.setAlternatingRowColors(True)
        for r, d in enumerate(rows):
            for c, key in enumerate(cols):
                it = QTableWidgetItem(str(d.get(key, "")))
                if key == "Accuracy_%" and d["Accuracy_%"] < 90:
                    it.setForeground(QColor(COLORS["danger"] if d["Accuracy_%"] < 70 else COLORS["warning"]))
                if key in ("Column", "Examples"):
                    it.setToolTip(str(d.get(key, "")) + (f"\n\nRule: {rules[d['Column']]}" if d["Column"] in rules else ""))
                tbl.setItem(r, c, it)
        hh = tbl.horizontalHeader()
        for c in range(6):
            hh.setSectionResizeMode(c, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(6, QHeaderView.Stretch)
        dl.addWidget(tbl, 1)
        btns = QHBoxLayout()
        b_improve = QPushButton("Improve Prompt with AI")
        b_improve.setObjectName("PrimaryBtn")
        b_improve.setToolTip("Sends the weakest columns, their current rules, the errors and your review notes to "
                             "your AI, then shows the proposed rules for you to accept or not.")
        b_improve.clicked.connect(lambda: self._improve_prompt_with_ai(dlg, path, overview, rows, rules, notes))
        b_open = QPushButton("Open in Excel")
        b_open.clicked.connect(lambda: _open_local_path(path))
        b_close = QPushButton("Close")
        b_close.clicked.connect(dlg.accept)
        btns.addWidget(b_improve)
        btns.addWidget(b_open)
        btns.addStretch(1)
        btns.addWidget(b_close)
        dl.addLayout(btns)
        polish_interaction(dlg)
        dlg.exec()

    def _improve_prompt_with_ai(self, dlg: QDialog, path: Path, overview: Dict[str, Any], rows: List[Dict[str, Any]],
                                rules: Dict[str, str], notes: Optional[Dict[str, Any]]) -> None:
        """Column Accuracy → AI-proposed rules → accepted ones written into the prompt, which is
        rebuilt (prompt file and extraction script) and selected on the Extraction page."""
        from prompt_improve_dialog import improve_prompt

        try:
            prompt = improve_prompt(dlg, path, overview, rows, rules, notes)
            if prompt is None:
                return
            settings = launcher.load_settings()
            script_path = launcher.GENERATED_SCRIPTS_DIR / f"extract_{prompt.stem}.py"
            launcher.generate_script_from_prompt(prompt, script_path, settings)
        except Exception as e:
            show_structured_error(dlg, "Improve Prompt with AI", e, exc=e, open_logs_cb=self.open_developer_logs_tab)
            return
        self._ext_pick_prompt = prompt
        self.refresh_wizard_prompt_selector()
        reloaded = False
        if self.wizard_filename == prompt.name and not self._wizard_is_dirty():
            cfg = prompt_builder.get_default_config()
            cfg.update(json.loads(prompt.with_suffix(".config.json").read_text(encoding="utf-8")))
            self.wizard_cfg = cfg
            self._load_cfg_into_wizard_widgets()
            self._wiz_saved_sig = self._wizard_signature()
            self._refresh_wizard_save_status()
            reloaded = True
        box = QMessageBox(dlg)
        box.setWindowTitle("Prompt Improved")
        box.setIcon(QMessageBox.Information)
        box.setText(f"The new rules are in Prompts/{prompt.name}, and its extraction script is rebuilt.")
        box.setInformativeText(
            "Run a new pilot extraction with it, then audit again to see whether accuracy improved."
            + ("" if reloaded or self.wizard_filename != prompt.name else
               "\n\nThe Prompt Designer has unsaved changes to this prompt: saving them there would replace the new rules.")
        )
        b_run = box.addButton("Go to Run Extraction", QMessageBox.AcceptRole)
        box.addButton("Stay Here", QMessageBox.RejectRole)
        box.setDefaultButton(b_run)
        box.exec()
        if box.clickedButton() == b_run:
            dlg.accept()
            self.switch_page(PAGE_EXTRACTION)

    def action_open_selected_audit_wb(self) -> None:
        p_str = self.cmb_audit_xlsx.currentData()
        if p_str and Path(p_str).exists():
            _open_local_path(Path(p_str))
