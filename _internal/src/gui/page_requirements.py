"""Requirements step: Python packages check and installation (pip)."""

import sys
from typing import Any, Optional

from PySide6.QtCore import QProcess, QProcessEnvironment
from PySide6.QtGui import QColor, QFont, QTextCursor
from PySide6.QtWidgets import (
    QAbstractItemView, QHBoxLayout, QHeaderView, QLabel, QMessageBox, QPlainTextEdit, QPushButton,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

import app_paths
import diagnostics
import launcher
from gui.common import (
    _make_card, _page_header, _wrap_vertical_scroll, PAGE_REQUIREMENTS, show_structured_error,
)
from gui.theme import COLORS, SPACE


class RequirementsPage:
    """MainWindow methods of this page (mixed into gui_app.MainWindow)."""

    def _build_requirements_page(self) -> QWidget:
        container = QWidget()
        lay = QVBoxLayout(container)
        lay.setContentsMargins(SPACE["page_x"], SPACE["page_y"], SPACE["page_x"], SPACE["page_y"])
        lay.setSpacing(12)

        _page_header(lay, PAGE_REQUIREMENTS, "Checks that the Python packages for your AI provider and for reading PDF, Word and Excel files are installed.")

        banner_card = _make_card("AccentCard")
        bl = QVBoxLayout(banner_card)
        bl.setContentsMargins(16, 12, 16, 12)
        bl.setSpacing(10)
        self.lbl_req_summary = QLabel("")
        self.lbl_req_summary.setWordWrap(True)
        bl.addWidget(self.lbl_req_summary)

        btn_row = QHBoxLayout()
        btn_recheck = QPushButton("Check Again")
        btn_recheck.clicked.connect(lambda: self.refresh_requirements_page(force=True))
        self.btn_install_reqs = QPushButton("Install Missing Packages")
        self.btn_install_reqs.setObjectName("PrimaryBtn")
        self.btn_install_reqs.clicked.connect(self.action_install_requirements)
        btn_row.addWidget(btn_recheck)
        btn_row.addWidget(self.btn_install_reqs)
        if app_paths.FROZEN:
            # The packaged executable bundles every package: there is nothing to install.
            self.btn_install_reqs.setVisible(False)
        btn_row.addStretch(1)
        bl.addLayout(btn_row)
        lay.addWidget(banner_card)

        self.tbl_reqs = QTableWidget(0, 4)
        self.tbl_reqs.setAlternatingRowColors(True)
        self.tbl_reqs.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tbl_reqs.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tbl_reqs.setHorizontalHeaderLabels(["Component / Package", "Status", "Version", "Purpose"])
        self.tbl_reqs.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.tbl_reqs.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.tbl_reqs.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.tbl_reqs.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        self.tbl_reqs.setMinimumHeight(210)
        lay.addWidget(self.tbl_reqs, 2)

        log_lbl = QLabel("Installer Output Console:")
        log_lbl.setObjectName("Muted")
        lay.addWidget(log_lbl)
        self.req_console = QPlainTextEdit()
        self.req_console.setReadOnly(True)
        self.req_console.setFont(QFont("Monospace", 9))
        self.req_console.setMinimumHeight(110)
        self.req_console.setPlaceholderText("Installer messages appear here.")
        lay.addWidget(self.req_console, 1)
        return _wrap_vertical_scroll(container)

    def refresh_requirements_page(self, force: bool = False, provider_override: Optional[str] = None) -> None:
        if provider_override and provider_override in launcher.PROVIDERS:
            prov = provider_override
        elif hasattr(self, "cmb_prov") and self.cmb_prov.currentData() in launcher.PROVIDERS:
            prov = str(self.cmb_prov.currentData())
        else:
            prov = launcher.load_settings().get("provider", "gemini")
        pname = launcher.PROVIDERS.get(prov, {}).get("name", prov)
        all_ok, items = diagnostics.check_all_requirements(force_refresh=force, provider=prov)

        self.tbl_reqs.setRowCount(0)
        for item in items:
            r = self.tbl_reqs.rowCount()
            self.tbl_reqs.insertRow(r)
            it_name = QTableWidgetItem(item["name"])
            it_stat = QTableWidgetItem(item["status"])
            it_ver = QTableWidgetItem(item["version"])
            it_purp = QTableWidgetItem(item["purpose"])
            it_stat.setForeground(QColor(COLORS["success"]) if item["ok"] == "1" else QColor(COLORS["danger"]))
            f_bold = it_stat.font()
            f_bold.setBold(True)
            it_stat.setFont(f_bold)
            self.tbl_reqs.setItem(r, 0, it_name)
            self.tbl_reqs.setItem(r, 1, it_stat)
            self.tbl_reqs.setItem(r, 2, it_ver)
            self.tbl_reqs.setItem(r, 3, it_purp)

        if all_ok:
            self.lbl_req_summary.setText(
                f"<span style='color:{COLORS['success']};font-weight:700;'>ALL REQUIREMENTS VERIFIED ({pname})</span> — "
                "Python runtime, required packages, and workspace folders are ready."
            )
        else:
            self.lbl_req_summary.setText(
                f"<span style='color:{COLORS['danger']};font-weight:700;'>ACTION REQUIRED ({pname})</span> — "
                "One or more required packages are missing. Click 'Install Missing Packages'."
            )

    def action_install_requirements(self) -> None:
        if app_paths.FROZEN:
            self.req_console.setPlainText(
                "This packaged version of ALDET already includes every package. "
                "If one is reported missing, download the latest release again."
            )
            return
        if self.pip_proc and self.pip_proc.state() != QProcess.NotRunning:
            return
        self.req_console.clear()
        prov = launcher.load_settings().get("provider", "gemini")
        pkgs = [diagnostics.pip_requirement(dist_name) for dist_name, _, _ in diagnostics.get_packages_for_provider(prov)]
        cmd_args = ["-m", "pip", "install", "--upgrade"] + pkgs

        self.req_console.appendPlainText(f"Running: {sys.executable} {' '.join(cmd_args)}\n")
        self.btn_install_reqs.setEnabled(False)

        self.pip_proc = QProcess(self)
        self.pip_proc.setWorkingDirectory(str(launcher.BASE_DIR))
        pip_env = QProcessEnvironment.systemEnvironment()
        pip_env.insert("PYTHONIOENCODING", "utf-8:replace")
        self.pip_proc.setProcessEnvironment(pip_env)
        self.pip_proc.setProcessChannelMode(QProcess.MergedChannels)
        self.pip_proc.readyReadStandardOutput.connect(self._on_pip_output)
        self.pip_proc.finished.connect(self._on_pip_finished)
        self.pip_proc.start(sys.executable, cmd_args)

    def _on_pip_output(self) -> None:
        if not self.pip_proc:
            return
        txt = bytes(self.pip_proc.readAllStandardOutput()).decode("utf-8", errors="replace")
        self.req_console.moveCursor(QTextCursor.End)
        self.req_console.insertPlainText(txt)
        self.req_console.moveCursor(QTextCursor.End)

    def _on_pip_finished(self, exit_code: int, _status: Any) -> None:
        self.btn_install_reqs.setEnabled(True)
        self.refresh_requirements_page(force=True)
        if exit_code == 0:
            self.req_console.appendPlainText("\n[OK] All required packages installed successfully.")
            QMessageBox.information(self, "Requirements Installed", "All required packages were installed and verified.")
        else:
            out_tail = self.req_console.toPlainText()[-600:]
            show_structured_error(
                self,
                "Install Requirements (pip)",
                f"pip exited with code {exit_code}: {out_tail}",
                open_logs_cb=self.open_developer_logs_tab,
            )
