"""Files & Error Logs tool: project files, read cache, data folder and diagnostic report."""

import datetime
import shutil
from html import escape as html_escape
from pathlib import Path
from typing import List

from PySide6.QtCore import QProcess, Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QFileDialog, QHBoxLayout, QHeaderView, QLabel,
    QMessageBox, QPlainTextEdit, QPushButton, QTableWidget, QTableWidgetItem, QTabWidget,
    QVBoxLayout, QWidget,
)

import app_paths
import diagnostics
import launcher
from gui.common import (
    _make_card, _open_local_path, _page_header, PAGE_MANAGE, show_structured_error,
)
from gui.theme import SPACE


class ManagePage:
    """MainWindow methods of this page (mixed into gui_app.MainWindow)."""

    def action_change_data_folder(self) -> None:
        """Lets the user pick another data folder (used from the next start), optionally copying the data."""
        import location_dialog

        if self.proc and self.proc.state() != QProcess.NotRunning:
            QMessageBox.warning(self, "ALDET Data Folder", "Pause the extraction or wait for it to finish first.")
            return
        old = app_paths.BASE_DIR
        new = location_dialog.ask_data_dir(self, old, first_start=False)
        if new is None or new == old:
            return
        try:
            if any((old / n).exists() for n in ("Projects", ".env")) and not (new / "Projects").exists():
                ans = QMessageBox.question(
                    self, "Copy Your Data?",
                    f"Copy your projects, API keys and settings from\n{old}\nto\n{new}?\n\n"
                    "The old folder is left as it is; you can delete it later.",
                )
                if ans == QMessageBox.Yes:
                    QApplication.setOverrideCursor(Qt.WaitCursor)
                    try:
                        for name in ("Projects", "_internal"):
                            if (old / name).is_dir():
                                shutil.copytree(old / name, new / name, dirs_exist_ok=True)
                        if (old / ".env").is_file():
                            shutil.copy2(old / ".env", new / ".env")
                    finally:
                        QApplication.restoreOverrideCursor()
        except Exception as e:
            app_paths.save_data_dir(old)  # keep using the old folder
            show_structured_error(self, "Change Data Folder", e, exc=e, open_logs_cb=self.open_developer_logs_tab)
            return
        QMessageBox.information(
            self, "ALDET Data Folder",
            f"ALDET will use this folder the next time it starts:\n{new}\n\nClose ALDET and open it again.",
        )

    def _build_manage_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(SPACE["page_x"], SPACE["page_y"], SPACE["page_x"], SPACE["page_y"])
        lay.setSpacing(12)

        _page_header(lay, PAGE_MANAGE, "Delete old test runs, or copy an error report to send to the developer.")

        loc_card = _make_card()
        loc_l = QHBoxLayout(loc_card)
        loc_l.setContentsMargins(16, 12, 16, 12)
        loc_l.setSpacing(10)
        lbl_data_dir = QLabel(f"<b>ALDET data folder:</b> {html_escape(str(app_paths.BASE_DIR))}")
        lbl_data_dir.setWordWrap(True)
        lbl_data_dir.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lbl_data_dir.setToolTip("Your projects, API keys (.env) and settings live here.")
        loc_l.addWidget(lbl_data_dir, 1)
        btn_open_data = QPushButton("Open Folder")
        btn_open_data.clicked.connect(lambda: _open_local_path(app_paths.BASE_DIR))
        loc_l.addWidget(btn_open_data)
        if app_paths.FROZEN:  # from source, the data folder is the repository folder
            btn_change_data = QPushButton("Change...")
            btn_change_data.clicked.connect(self.action_change_data_folder)
            loc_l.addWidget(btn_change_data)
        lay.addWidget(loc_card)

        self.manage_tabs = QTabWidget()
        lay.addWidget(self.manage_tabs, 1)

        tab_files = QWidget()
        fl = QVBoxLayout(tab_files)
        fl.setContentsMargins(14, 14, 14, 14)
        fl.setSpacing(10)

        f_note = QLabel("Input articles in Articles/ and the starter guide are protected and never listed for deletion.")
        f_note.setObjectName("Muted")
        f_note.setWordWrap(True)
        fl.addWidget(f_note)

        self.tbl_manage = QTableWidget(0, 5)
        self.tbl_manage.setAlternatingRowColors(True)
        self.tbl_manage.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tbl_manage.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tbl_manage.setHorizontalHeaderLabels(["Select", "Folder", "Filename", "Size", "Last Modified"])
        self.tbl_manage.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.tbl_manage.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.tbl_manage.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.tbl_manage.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self.tbl_manage.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeToContents)
        fl.addWidget(self.tbl_manage, 1)

        f_btns = QHBoxLayout()
        self.chk_manage_all = QCheckBox("Select all")
        self.chk_manage_all.toggled.connect(
            lambda on: self._set_all_manage_checks(Qt.Checked if on else Qt.Unchecked)
        )
        self.btn_clear_pdf_cache = QPushButton("Clear Article Read Cache")
        self.btn_clear_pdf_cache.setToolTip(
            "Articles already read for this project (texts in _internal/state/.pdf_cache/ and the record of "
            "uploaded files). Every prompt of the project reuses them."
        )
        self.btn_clear_pdf_cache.clicked.connect(self.action_clear_pdf_cache)
        b_del = QPushButton("Delete Checked Files")
        b_del.setObjectName("DangerBtn")
        b_del.clicked.connect(self.action_delete_checked_files)
        f_btns.addWidget(self.chk_manage_all)
        f_btns.addWidget(self.btn_clear_pdf_cache)
        f_btns.addStretch(1)
        f_btns.addWidget(b_del)
        fl.addLayout(f_btns)
        self.manage_tabs.addTab(tab_files, "Project Files")

        tab_logs = QWidget()
        ll = QVBoxLayout(tab_logs)
        ll.setContentsMargins(14, 14, 14, 14)
        ll.setSpacing(10)

        l_note = QLabel(
            "All application & extraction errors are automatically logged to _internal/logs/aldet_error.log "
            "with owner-only (0600) permissions and API keys redacted."
        )
        l_note.setObjectName("Muted")
        l_note.setWordWrap(True)
        ll.addWidget(l_note)

        self.txt_dev_log = QPlainTextEdit()
        self.txt_dev_log.setReadOnly(True)
        self.txt_dev_log.setFont(QFont("Monospace", 9.5))
        ll.addWidget(self.txt_dev_log, 1)

        l_btns = QHBoxLayout()
        b_lcopy = QPushButton("Copy Error Report")
        b_lcopy.setObjectName("PrimaryBtn")
        b_lcopy.clicked.connect(self.action_copy_diag_report)
        b_lexp = QPushButton("Export Report (.txt)...")
        b_lexp.clicked.connect(self.action_export_diag_report)
        b_lclr = QPushButton("Clear Log")
        b_lclr.setObjectName("DangerBtn")
        b_lclr.clicked.connect(self.action_clear_dev_log)
        l_btns.addWidget(b_lcopy)
        l_btns.addWidget(b_lexp)
        l_btns.addStretch(1)
        l_btns.addWidget(b_lclr)
        ll.addLayout(l_btns)
        self.manage_tabs.addTab(tab_logs, "Error Log")

        return page

    def _set_all_manage_checks(self, state: Qt.CheckState) -> None:
        for r in range(self.tbl_manage.rowCount()):
            it = self.tbl_manage.item(r, 0)
            if it:
                it.setCheckState(state)

    def refresh_manage_page(self) -> None:
        self.tbl_manage.setRowCount(0)
        self.chk_manage_all.blockSignals(True)
        self.chk_manage_all.setChecked(False)
        self.chk_manage_all.blockSignals(False)
        folders = [
            ("Prompts/", launcher.PROMPTS_DIR, ("*.docx", "*.txt", "*.md", "*.json")),
            ("Results/", launcher.RESULTS_DIR, ("*.xlsx", "*.csv")),
            ("_internal/state/", launcher.STATE_DIR, ("state_*.json", "failed_*.json")),
            ("_internal/state/.pdf_cache/", launcher.STATE_DIR / ".pdf_cache", ("*.txt",)),
            ("_internal/generated_scripts/", launcher.GENERATED_SCRIPTS_DIR, ("*.py",)),
        ]
        for label, folder_p, pats in folders:
            if not folder_p.exists():
                continue
            for pat in pats:
                for p in sorted(folder_p.glob(pat)):
                    if p.name.startswith(".") or p.name.startswith("~$") or p.stem.lower() == "prompt_data_extraction_guide":
                        continue
                    r = self.tbl_manage.rowCount()
                    self.tbl_manage.insertRow(r)
                    chk = QTableWidgetItem("")
                    chk.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                    chk.setCheckState(Qt.Unchecked)
                    chk.setData(Qt.UserRole, str(p))

                    mtime = datetime.datetime.fromtimestamp(p.stat().st_mtime).strftime("%d/%m/%Y %H:%M")
                    kb = p.stat().st_size / 1024.0
                    self.tbl_manage.setItem(r, 0, chk)
                    self.tbl_manage.setItem(r, 1, QTableWidgetItem(label))
                    self.tbl_manage.setItem(r, 2, QTableWidgetItem(p.name))
                    self.tbl_manage.setItem(r, 3, QTableWidgetItem(f"{kb:.1f} KB"))
                    self.tbl_manage.setItem(r, 4, QTableWidgetItem(mtime))

        pdf_cache_dir = launcher.STATE_DIR / ".pdf_cache"
        cached_files = [f for f in pdf_cache_dir.glob("*.txt") if f.is_file()] if pdf_cache_dir.exists() else []
        n_up = launcher.count_reusable_article_reads()
        n_ext = launcher.count_cached_article_extractions()
        self.btn_clear_pdf_cache.setEnabled(bool(cached_files) or bool(n_ext) or launcher.get_article_upload_registry().exists())
        self.btn_clear_pdf_cache.setText(f"Clear Article Read Cache ({len(cached_files)} text · {n_up} uploaded · {n_ext} extracted)")

        self.txt_dev_log.setPlainText(diagnostics.read_recent_error_log())

    def action_clear_pdf_cache(self) -> None:
        pdf_cache_dir = launcher.STATE_DIR / ".pdf_cache"
        cached_files = [f for f in pdf_cache_dir.glob("*.txt") if f.is_file()] if pdf_cache_dir.exists() else []
        registry = launcher.get_article_upload_registry()
        if registry.exists():
            cached_files.append(registry)
        art_cache_dir = launcher.STATE_DIR / ".article_cache"
        if art_cache_dir.is_dir():
            cached_files.extend(f for f in art_cache_dir.glob("*.json") if f.is_file())
        if not cached_files:
            QMessageBox.information(self, "Read Cache Empty", "No article has been read and cached for this project yet.")
            return
        ans = QMessageBox.question(
            self,
            "Clear Article Read Cache",
            "Forget every article this project has already read (converted texts, the record of uploaded "
            "files and the data the AI already extracted)? The next extraction, with any prompt, reads, sends "
            "and extracts every article again.\n\n"
            "Spreadsheets in Results/ and your original files in Articles/ are NOT touched.",
            QMessageBox.Yes | QMessageBox.No,
        )
        if ans == QMessageBox.Yes:
            for f in cached_files:
                try:
                    if launcher._is_within_dir(f, launcher.STATE_DIR):
                        f.unlink()
                except OSError as e:
                    diagnostics.log_developer_event("CACHE_CLEAR_ERROR", "Clear PDF Cache", str(e), exc=e)
            self.refresh_manage_page()

    def action_delete_checked_files(self) -> None:
        to_del: List[Path] = []
        for r in range(self.tbl_manage.rowCount()):
            it = self.tbl_manage.item(r, 0)
            if it and it.checkState() == Qt.Checked:
                p = Path(it.data(Qt.UserRole))
                if p.exists() and launcher._is_within_dir(p, launcher.BASE_DIR):
                    to_del.append(p)
        if not to_del:
            QMessageBox.information(self, "No Files Selected", "Check one or more files in the 'Select' column first.")
            return
        ans = QMessageBox.question(
            self,
            "Confirm Permanent Deletion",
            f"Permanently delete {len(to_del)} selected file(s)?",
            QMessageBox.Yes | QMessageBox.No,
        )
        if ans == QMessageBox.Yes:
            for p in to_del:
                try:
                    p.unlink()
                except OSError as e:
                    diagnostics.log_developer_event("DELETE_ERROR", "Manage Files", str(e), exc=e)
            self.refresh_manage_page()

    def action_copy_diag_report(self) -> None:
        QApplication.clipboard().setText(diagnostics.build_diagnostic_report())
        QMessageBox.information(self, "Copied", "Full Developer Diagnostic Report (with API keys redacted) copied to clipboard.")

    def action_export_diag_report(self) -> None:
        default_name = f"aldet_diagnostic_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}.txt"
        out_f, _ = QFileDialog.getSaveFileName(self, "Save Diagnostic Report", str(Path.home() / default_name), "Text Files (*.txt)")
        if out_f:
            try:
                Path(out_f).write_text(diagnostics.build_diagnostic_report(), encoding="utf-8")
                QMessageBox.information(self, "Report Exported", f"Saved diagnostic report to:\n{out_f}")
            except Exception as e:
                show_structured_error(self, "Export Diagnostic Report", e, exc=e)

    def action_clear_dev_log(self) -> None:
        diagnostics.clear_error_log()
        self.refresh_manage_page()
