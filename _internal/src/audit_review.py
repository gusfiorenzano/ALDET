"""
ALDET · Review Audit window: check the Audit rows of a workbook against their articles.

Left: the Audit rows, then the selected row as Column | Value | Note (values and notes editable)
and a general observation. Right: the row's main article and supplements (pdf_viewer).
"Mark Audited & Next" sets VERIFIED / DIVERGENT and saves into the workbook (audit_session).
"""

from pathlib import Path
from typing import Optional

from PySide6.QtCore import QEvent, QObject, QThread, QTimer, Qt
from PySide6.QtGui import QColor, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QComboBox, QDialog, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QMessageBox, QPlainTextEdit, QPushButton, QSplitter, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget,
)

import aldet_shared
from audit_session import STATUS_DIVERGENT, STATUS_PENDING, STATUS_VERIFIED, AuditRow, AuditSession
from pdf_viewer import DocumentViewer

STATUS_ICON = {STATUS_VERIFIED: "✓", STATUS_DIVERGENT: "≠", STATUS_PENDING: "○"}
STATUS_COLOR = {STATUS_VERIFIED: "#34D399", STATUS_DIVERGENT: "#FBBF24", STATUS_PENDING: "#94A3B8"}
CHANGED_BG = QColor(251, 191, 36, 60)
FILTERS = ("All rows", "Still to audit", "Audited")
# Saving rewrites the whole workbook, which competes with the article viewer for the CPU, so it
# waits until the reviewer pauses (no click, key or scroll) or until several rows are waiting.
SAVE_WHEN_IDLE_MS = 3000
SAVE_AFTER_ROWS = 5
_USER_INPUT = {QEvent.MouseButtonPress, QEvent.KeyPress, QEvent.Wheel}


def _text(v) -> str:
    return "" if v is None else str(v)


class _SaveThread(QThread):
    """Writes a batch of review changes into the workbook without freezing the window
    (openpyxl needs a few seconds to rewrite a large workbook)."""

    def __init__(self, session: AuditSession, changes: list) -> None:
        super().__init__()
        self.session, self.changes, self.error = session, changes, None

    def run(self) -> None:
        try:
            self.session.write_changes(self.changes)
        except Exception as e:  # reported in the GUI thread (finished signal)
            self.error = e


class AuditReviewDialog(QDialog):
    def __init__(self, workbook: Path, articles_dir: Path, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.session = AuditSession(workbook, articles_dir)
        self.row: Optional[AuditRow] = None
        self._loading = False
        self.setWindowTitle(f"Review Audit — {Path(workbook).name}")
        self.setWindowFlags(self.windowFlags() | Qt.WindowMaximizeButtonHint | Qt.WindowMinimizeButtonHint)
        self.resize(1400, 860)

        self._save_thread: Optional[_SaveThread] = None
        self._save_again = False
        self._save_warned = False
        self._idle_timer = QTimer(self)
        self._idle_timer.setSingleShot(True)
        self._idle_timer.setInterval(SAVE_WHEN_IDLE_MS)
        self._idle_timer.timeout.connect(self._request_save)
        QApplication.instance().installEventFilter(self)

        root = QVBoxLayout(self)
        top = QHBoxLayout()
        self.btn_back = QPushButton("←  Back to ALDET")
        self.btn_back.setToolTip("Close this window and return to ALDET. Your review is saved.")
        self.btn_back.clicked.connect(self.reject)
        self.lbl_progress = QLabel("")
        self.lbl_progress.setTextFormat(Qt.RichText)
        self.lbl_progress.setWordWrap(True)
        self.lbl_saved = QLabel("")
        self.lbl_saved.setTextFormat(Qt.RichText)
        top.addWidget(self.btn_back)
        top.addWidget(self.lbl_progress, 1)
        top.addWidget(self.lbl_saved)
        root.addLayout(top)

        split = QSplitter(Qt.Horizontal)
        root.addWidget(split, 1)

        # ---- left: rows, then the selected row -------------------------------------------
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        frow = QHBoxLayout()
        self.cmb_filter = QComboBox()
        self.cmb_filter.addItems(FILTERS)
        self.cmb_filter.currentIndexChanged.connect(self._fill_row_list)
        frow.addWidget(QLabel("Show:"))
        frow.addWidget(self.cmb_filter, 1)
        ll.addLayout(frow)

        vsplit = QSplitter(Qt.Vertical)
        self.lst_rows = QListWidget()
        self.lst_rows.currentItemChanged.connect(self._on_row_selected)
        vsplit.addWidget(self.lst_rows)

        detail = QWidget()
        dl = QVBoxLayout(detail)
        dl.setContentsMargins(0, 4, 0, 0)
        crow = QHBoxLayout()
        self.inp_col_filter = QLineEdit()
        self.inp_col_filter.setPlaceholderText("Filter columns by name")
        self.inp_col_filter.setClearButtonEnabled(True)
        self.inp_col_filter.textChanged.connect(self._apply_col_filter)
        self.btn_find_value = QPushButton("Find Value in Article")
        self.btn_find_value.setToolTip("Search the article for the value of the selected column.")
        self.btn_find_value.clicked.connect(self._find_selected_value)
        self.btn_reset_value = QPushButton("Restore AI Value")
        self.btn_reset_value.setToolTip("Put back the value the AI wrote in the selected column.")
        self.btn_reset_value.clicked.connect(self._restore_ai_value)
        crow.addWidget(self.inp_col_filter, 1)
        crow.addWidget(self.btn_find_value)
        crow.addWidget(self.btn_reset_value)
        dl.addLayout(crow)

        self.tbl = QTableWidget(0, 3)
        self.tbl.setHorizontalHeaderLabels(["Column", "Value (correct it if wrong)", "Note on this column"])
        self.tbl.verticalHeader().setVisible(False)
        self.tbl.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tbl.setSelectionMode(QAbstractItemView.SingleSelection)
        self.tbl.setEditTriggers(QAbstractItemView.DoubleClicked | QAbstractItemView.SelectedClicked
                                 | QAbstractItemView.EditKeyPressed | QAbstractItemView.AnyKeyPressed)
        hh = self.tbl.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.Interactive)
        hh.setSectionResizeMode(1, QHeaderView.Interactive)
        hh.setSectionResizeMode(2, QHeaderView.Stretch)
        self.tbl.setColumnWidth(0, 200)
        self.tbl.setColumnWidth(1, 240)
        self.tbl.itemChanged.connect(self._on_cell_changed)
        self.tbl.itemDoubleClicked.connect(lambda it: it.column() == 0 and self._find_selected_value())
        dl.addWidget(self.tbl, 1)

        dl.addWidget(QLabel("Observation on this row and its extraction:"))
        self.inp_obs = QPlainTextEdit()
        self.inp_obs.setPlaceholderText("e.g. The AI merged two dose groups into one row; Table 3 was missed.")
        self.inp_obs.setMaximumHeight(80)
        self.inp_obs.textChanged.connect(self._on_obs_changed)
        dl.addWidget(self.inp_obs)

        brow = QHBoxLayout()
        self.btn_prev = QPushButton("← Previous")
        self.btn_prev.clicked.connect(lambda: self._move(-1))
        self.btn_reopen = QPushButton("Mark as Not Audited")
        self.btn_reopen.clicked.connect(self._reopen)
        self.btn_done = QPushButton("Mark Audited && Next →")
        self.btn_done.setObjectName("PrimaryBtn")
        self.btn_done.setToolTip("VERIFIED if every value is still the AI's, DIVERGENT if you corrected any. "
                                 "Saved into the workbook as soon as you pause, and always when you close this window. (Ctrl+Enter)")
        self.btn_done.clicked.connect(self._mark_and_next)
        brow.addWidget(self.btn_prev)
        brow.addWidget(self.btn_reopen)
        brow.addStretch(1)
        brow.addWidget(self.btn_done)
        dl.addLayout(brow)
        vsplit.addWidget(detail)
        vsplit.setSizes([180, 620])
        ll.addWidget(vsplit, 1)
        split.addWidget(left)

        # ---- right: the documents ----------------------------------------------------------
        self.viewer = DocumentViewer()
        split.addWidget(self.viewer)
        split.setSizes([560, 840])

        QShortcut(QKeySequence("Ctrl+Return"), self).activated.connect(self._mark_and_next)
        QShortcut(QKeySequence("Ctrl+F"), self).activated.connect(
            lambda: (self.viewer.inp_find.setFocus(), self.viewer.inp_find.selectAll()))

        self._fill_row_list()
        first_pending = next((r for r in self.session.rows if not r.reviewed), None)
        self._select(first_pending or (self.session.rows[0] if self.session.rows else None))

    # ------------------------------------------------------------------ row list
    def _visible_rows(self):
        f = self.cmb_filter.currentIndex()
        return [r for r in self.session.rows if f == 0 or (f == 1 and not r.reviewed) or (f == 2 and r.reviewed)]

    def _row_label(self, r: AuditRow) -> str:
        s = self.session
        art = _text(r.values.get(s.article_col)) if s.article_col else ""
        rec = _text(r.values.get(s.record_col)) if s.record_col else ""
        src = _text(r.values.get(s.source_col)) if s.source_col else ""
        ident = " · ".join(x for x in (art, rec) if x)
        return f"{STATUS_ICON.get(r.status, '○')}  {r.audit_id}  {ident}  —  {src[:60]}"

    def _fill_row_list(self) -> None:
        cur = self.row
        self.lst_rows.blockSignals(True)
        self.lst_rows.clear()
        for r in self._visible_rows():
            it = QListWidgetItem(self._row_label(r))
            it.setData(Qt.UserRole, r.sheet_row)
            it.setForeground(QColor(STATUS_COLOR.get(r.status, "#94A3B8")))
            self.lst_rows.addItem(it)
        self.lst_rows.blockSignals(False)
        if cur is not None:
            self._highlight_in_list(cur)
        self._update_progress()

    def _highlight_in_list(self, r: AuditRow) -> None:
        self.lst_rows.blockSignals(True)
        for i in range(self.lst_rows.count()):
            if self.lst_rows.item(i).data(Qt.UserRole) == r.sheet_row:
                self.lst_rows.setCurrentRow(i)
                break
        else:
            self.lst_rows.setCurrentRow(-1)
        self.lst_rows.blockSignals(False)

    def _refresh_list_item(self, r: AuditRow) -> None:
        for i in range(self.lst_rows.count()):
            it = self.lst_rows.item(i)
            if it.data(Qt.UserRole) == r.sheet_row:
                it.setText(self._row_label(r))
                it.setForeground(QColor(STATUS_COLOR.get(r.status, "#94A3B8")))
        self._update_progress()

    def _update_progress(self) -> None:
        done, total = self.session.progress()
        div = sum(1 for r in self.session.rows if r.status == STATUS_DIVERGENT)
        self.lbl_progress.setText(
            f"<b>{done} of {total}</b> rows audited ({div} with corrections). Click a row, compare it with the "
            "article on the right, correct wrong values, add notes, then <b>Mark Audited &amp; Next</b>. "
            "Everything is saved into the workbook; then click <b>Column Accuracy</b> on the Audit page."
        )

    def _on_row_selected(self, item: Optional[QListWidgetItem], _prev=None) -> None:
        if item is None:
            return
        target = next((r for r in self.session.rows if r.sheet_row == item.data(Qt.UserRole)), None)
        if target is not None and target is not self.row:
            self._select(target)

    def _move(self, step: int) -> None:
        rows = self._visible_rows()
        if not rows or self.row is None:
            return
        i = rows.index(self.row) if self.row in rows else -1
        self._select(rows[max(0, min(len(rows) - 1, i + step))])

    # ------------------------------------------------------------------ one row
    def _select(self, r: Optional[AuditRow]) -> None:
        if self.row is not None and self.row.dirty:
            self._schedule_save()
        self.row = r
        self._loading = True
        self.tbl.setUpdatesEnabled(False)
        self.tbl.setRowCount(0)
        self.inp_obs.setPlainText("")
        if r is None:
            self.tbl.setUpdatesEnabled(True)
            self._loading = False
            self.viewer.set_files([])
            return
        s = self.session
        for c in s.columns:
            i = self.tbl.rowCount()
            self.tbl.insertRow(i)
            name = QTableWidgetItem(c)
            name.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            name.setToolTip(f"{c}\nDouble-click to find its value in the article.")
            val = QTableWidgetItem(_text(r.values.get(c)))
            note = QTableWidgetItem(r.notes.get(c, ""))
            self.tbl.setItem(i, 0, name)
            self.tbl.setItem(i, 1, val)
            self.tbl.setItem(i, 2, note)
            self._paint_changed(i)
        self.tbl.setUpdatesEnabled(True)
        self.inp_obs.setPlainText(r.observation)
        self._loading = False
        self._apply_col_filter()
        self._update_row_header()
        self._highlight_in_list(r)
        files = s.files_for(r)
        src = _text(r.values.get(s.source_col)) if s.source_col else ""
        self.viewer.set_files(files, f"The file of this row ({src or 'not named'}) is not in Articles/.")

    def _update_row_header(self) -> None:
        if self.row is not None:
            self.btn_reopen.setEnabled(self.row.reviewed)

    def _paint_changed(self, i: int) -> None:
        r = self.row
        c = self.tbl.item(i, 0).text()
        val = self.tbl.item(i, 1)
        ai = r.original.get(c)
        self.tbl.blockSignals(True)
        if aldet_shared.values_agree(ai, r.values.get(c)):
            val.setBackground(QColor(0, 0, 0, 0))
            val.setToolTip("Same as the AI's value.")
        else:
            val.setBackground(CHANGED_BG)
            val.setToolTip(f"Corrected. The AI wrote: {_text(ai) or '(empty)'}")
        self.tbl.blockSignals(False)

    def _apply_col_filter(self) -> None:
        q = self.inp_col_filter.text().strip().lower()
        for i in range(self.tbl.rowCount()):
            self.tbl.setRowHidden(i, bool(q) and q not in self.tbl.item(i, 0).text().lower())

    def _on_cell_changed(self, item: QTableWidgetItem) -> None:
        if self._loading or self.row is None or item.column() == 0:
            return
        col = self.tbl.item(item.row(), 0).text()
        if item.column() == 1:
            self.session.set_value(self.row, col, item.text())
            self._paint_changed(item.row())
            self._update_row_header()
        else:
            self.session.set_note(self.row, col, item.text())

    def _on_obs_changed(self) -> None:
        if not self._loading and self.row is not None:
            self.session.set_observation(self.row, self.inp_obs.toPlainText())

    def _selected_table_row(self) -> int:
        rows = {i.row() for i in self.tbl.selectedIndexes()}
        return min(rows) if rows else self.tbl.currentRow()

    def _find_selected_value(self) -> None:
        i = self._selected_table_row()
        if i < 0 or self.row is None:
            return
        col = self.tbl.item(i, 0).text()
        val = _text(self.row.original.get(col)).strip()
        if not val or val.lower() in ("nan", "null", "none"):
            val = _text(self.row.values.get(col)).strip()
        if val and val.lower() not in ("nan", "null", "none"):
            self.viewer.inp_find.setText(val[:80])
            self.viewer.find_next()

    def _restore_ai_value(self) -> None:
        i = self._selected_table_row()
        if i < 0 or self.row is None:
            return
        col = self.tbl.item(i, 0).text()
        self.tbl.item(i, 1).setText(_text(self.row.original.get(col)))  # itemChanged records it

    # ------------------------------------------------------------------ status & saving
    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if event.type() in _USER_INPUT and self._idle_timer.isActive():
            self._idle_timer.start()  # still busy: wait for the next pause
        return False

    def _schedule_save(self) -> None:
        """Saves once the reviewer pauses, or now if several rows are waiting."""
        if sum(1 for r in self.session.rows if r.dirty) >= SAVE_AFTER_ROWS:
            self._request_save()
            return
        self.lbl_saved.setText("<span style='color:#94A3B8;'>● Saving when you pause…</span>")
        self._idle_timer.start()

    def _request_save(self) -> None:
        """Saves the pending changes in the background; a save asked for meanwhile runs right after."""
        self._idle_timer.stop()
        if self._save_thread is not None and self._save_thread.isRunning():
            self._save_again = True
            return
        changes = self.session.take_changes()
        if not changes:
            return
        self.lbl_saved.setText("<span style='color:#94A3B8;'>Saving…</span>")
        t = _SaveThread(self.session, changes)
        t.finished.connect(lambda t=t: self._on_saved(t))
        self._save_thread = t
        t.start()

    def _on_saved(self, t: _SaveThread) -> None:
        if t.error is None:
            self.lbl_saved.setText("<span style='color:#34D399;'>✓ Saved in the workbook</span>")
            self._save_warned = False
        else:
            self.session.restore_changes(t.changes)
            self.lbl_saved.setText("<span style='color:#F87171;font-weight:700;'>Not saved</span>")
            if not self._save_warned:  # one warning, not one per row
                self._save_warned = True
                self._warn_save_failed(t.error)
        t.deleteLater()
        if self._save_thread is t:
            self._save_thread = None
        if self._save_again:
            self._save_again = False
            self._request_save()

    def _warn_save_failed(self, error: Exception) -> None:
        if isinstance(error, PermissionError):
            QMessageBox.warning(
                self, "Workbook Is Open",
                f"'{self.session.path.name}' is open in Excel (or another program), so ALDET cannot save.\n\n"
                "Close it there; your changes here are kept and saved with the next row you mark.",
            )
        else:
            QMessageBox.critical(self, "Could Not Save", f"Saving the review failed:\n{error}\n\nYour changes here are kept.")

    def _save_now(self) -> bool:
        """Waits for a background save, then writes what is left (used when closing)."""
        self._idle_timer.stop()
        if self._save_thread is not None:
            self._save_thread.wait()
            QApplication.processEvents()
        if not self.session.has_changes:
            return True
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            self.session.save()
            return True
        except Exception as e:
            QApplication.restoreOverrideCursor()
            self._warn_save_failed(e)
            return False
        finally:
            if QApplication.overrideCursor() is not None:
                QApplication.restoreOverrideCursor()

    def _mark_and_next(self) -> None:
        if self.row is None:
            return
        r = self.row
        self.session.mark_audited(r)
        self._schedule_save()
        self._refresh_list_item(r)
        self._update_row_header()
        rows = self.session.rows
        start = rows.index(r)
        nxt = next((x for x in rows[start + 1:] + rows[:start] if not x.reviewed), None)
        if nxt is None:
            self._request_save()
            QMessageBox.information(
                self, "All Rows Audited",
                "Every Audit row is audited and saved.\n\nClose this window and click Column Accuracy to see which "
                "columns need a better rule, then Improve Prompt with AI to fix them.",
            )
            return
        if self.cmb_filter.currentIndex() == 2:
            self.cmb_filter.setCurrentIndex(0)
        elif self.cmb_filter.currentIndex() == 1:
            self._fill_row_list()
        self._select(nxt)

    def _reopen(self) -> None:
        if self.row is None:
            return
        self.session.reopen(self.row)
        self._schedule_save()
        self._refresh_list_item(self.row)
        self._update_row_header()

    def reject(self) -> None:
        """Esc, the window's close button and Close all end here (QDialog routes closeEvent to reject)."""
        if not self._save_now():
            ans = QMessageBox.question(
                self, "Close Without Saving?",
                "Some changes could not be saved (the workbook is open elsewhere). Close anyway and lose them?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            )
            if ans != QMessageBox.Yes:
                return
        QApplication.instance().removeEventFilter(self)
        self.viewer.set_files([])
        super().reject()
