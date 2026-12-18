"""
ALDET · Review Audit window: check the Audit rows of a workbook against their articles.

Left: the Audit rows, then the selected row as Column | Value | Found in | Note (values and notes
editable) and a general observation. "Found in" comes from the Evidence sheet: the article or the
supplement, page and table of each value; selecting a value shows that place in the viewer.
Right: the row's main article and supplements (pdf_viewer), which can be hidden.
"Mark Audited & Next" sets VERIFIED / DIVERGENT and saves into the workbook (audit_session).
"""

import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from PySide6.QtCore import QEvent, QObject, QThread, QTimer, Qt
from PySide6.QtGui import QColor, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QComboBox, QDialog, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit, QPushButton, QSplitter, QTableWidget,
    QTableWidgetItem, QToolButton, QVBoxLayout, QWidget,
)

import aldet_shared
from audit_session import STATUS_DIVERGENT, STATUS_PENDING, STATUS_VERIFIED, AuditRow, AuditSession
from pdf_viewer import DocumentViewer
from gui.theme import COLORS

STATUS_ICON = {STATUS_VERIFIED: "✓", STATUS_DIVERGENT: "≠", STATUS_PENDING: "○"}
# Colour token per review status (looked up when drawn: the appearance is chosen at start-up).
STATUS_COLOR = {STATUS_VERIFIED: "success", STATUS_DIVERGENT: "warning", STATUS_PENDING: "text_muted"}
CHANGED_BG = QColor(251, 191, 36, 60)
SUPPLEMENT_COLOR = "purple"   # "Found in" a supplement: stands out from the main article
ARTICLE_COLOR = "link"
FILTERS = ("All rows", "Still to audit", "Audited")
COL_NAME, COL_VALUE, COL_WHERE, COL_NOTE = range(4)
# Saving rewrites the whole workbook, which competes with the article viewer for the CPU, so it
# waits until the reviewer pauses (no click, key or scroll) or until several rows are waiting.
SAVE_WHEN_IDLE_MS = 3000
SAVE_AFTER_ROWS = 5
_USER_INPUT = {QEvent.MouseButtonPress, QEvent.KeyPress, QEvent.Wheel}
_MISSING = ("", "nan", "null", "none", "n/a", "na", "not reported", "-")


def _text(v) -> str:
    return "" if v is None else str(v)


def _present(v) -> bool:
    return _text(v).strip().lower() not in _MISSING


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", Path(name).stem.lower())


def _excerpt_queries(excerpt: str) -> List[str]:
    """Pieces of an Evidence excerpt to search for: a PDF line break or a reworded word breaks a long
    search, so short pieces from the start and the middle are tried first."""
    words = [w for w in re.split(r"\s+", excerpt.replace("…", " ").replace("...", " ").strip()) if w]
    if not words:
        return []
    out = []
    for start in (0, len(words) // 2):
        piece = " ".join(words[start:start + 6])
        if len(piece) >= 8 and piece not in out:
            out.append(piece)
    return out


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
        self.files: List[Path] = []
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
        self._locate_timer = QTimer(self)
        self._locate_timer.setSingleShot(True)
        self._locate_timer.setInterval(150)
        self._locate_timer.timeout.connect(self._locate_selected)
        QApplication.instance().installEventFilter(self)

        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(6)
        top = QHBoxLayout()
        self.btn_back = QPushButton("←  Back to ALDET")
        self.btn_back.setToolTip("Close this window and return to ALDET. Your review is saved.")
        self.btn_back.clicked.connect(self.reject)
        self.lbl_progress = QLabel("")
        self.lbl_progress.setTextFormat(Qt.RichText)
        self.lbl_progress.setToolTip(
            "Click a row, compare its values with the article, correct wrong values and add notes, then "
            "Mark Audited & Next (Ctrl+Enter). Everything is saved into the workbook; then click Column "
            "Accuracy on the Audit page.\n\nSelecting a value shows where the AI found it (Found in). "
            "Select text in the PDF and right-click it to copy it or use it as the value.")
        self.lbl_saved = QLabel("")
        self.lbl_saved.setTextFormat(Qt.RichText)
        self.btn_toggle_viewer = QPushButton("Hide Article")
        self.btn_toggle_viewer.setCheckable(True)
        self.btn_toggle_viewer.setToolTip("Hide or show the article viewer (F4).")
        self.btn_toggle_viewer.toggled.connect(self._toggle_viewer)
        top.addWidget(self.btn_back)
        top.addSpacing(8)
        top.addWidget(self.lbl_progress)
        top.addStretch(1)
        top.addWidget(self.lbl_saved)
        top.addWidget(self.btn_toggle_viewer)
        root.addLayout(top)

        self.split = QSplitter(Qt.Horizontal)
        root.addWidget(self.split, 1)

        # ---- left: rows, then the selected row -------------------------------------------
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.setSpacing(4)

        vsplit = QSplitter(Qt.Vertical)
        rows_box = QWidget()
        rl = QVBoxLayout(rows_box)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(4)
        self.cmb_filter = QComboBox()
        self.cmb_filter.addItems(FILTERS)
        self.cmb_filter.currentIndexChanged.connect(self._fill_row_list)
        rl.addWidget(self.cmb_filter)
        self.lst_rows = QListWidget()
        self.lst_rows.currentItemChanged.connect(self._on_row_selected)
        rl.addWidget(self.lst_rows, 1)
        vsplit.addWidget(rows_box)

        detail = QWidget()
        dl = QVBoxLayout(detail)
        dl.setContentsMargins(0, 4, 0, 0)
        dl.setSpacing(4)
        crow = QHBoxLayout()
        crow.setSpacing(4)
        self.inp_col_filter = QLineEdit()
        self.inp_col_filter.setPlaceholderText("Filter columns")
        self.inp_col_filter.setClearButtonEnabled(True)
        self.inp_col_filter.textChanged.connect(self._apply_col_filter)
        self.btn_find_value = QToolButton()
        self.btn_find_value.setText("Find in Article")
        self.btn_find_value.setToolTip("Show where the selected value is in the article or its supplement.")
        self.btn_find_value.clicked.connect(self._locate_selected)
        self.btn_reset_value = QToolButton()
        self.btn_reset_value.setText("Restore AI Value")
        self.btn_reset_value.setToolTip("Put back the value the AI wrote in the selected column.")
        self.btn_reset_value.clicked.connect(self._restore_ai_value)
        crow.addWidget(self.inp_col_filter, 1)
        crow.addWidget(self.btn_find_value)
        crow.addWidget(self.btn_reset_value)
        dl.addLayout(crow)

        self.tbl = QTableWidget(0, 4)
        self.tbl.setHorizontalHeaderLabels(["Column", "Value", "Found in", "Note"])
        self.tbl.horizontalHeaderItem(COL_VALUE).setToolTip("Correct the value if it is wrong (double-click or type).")
        self.tbl.horizontalHeaderItem(COL_WHERE).setToolTip(
            "Where the AI says it found the value (Evidence sheet): the article or a supplement, page, table.")
        self.tbl.horizontalHeaderItem(COL_NOTE).setToolTip("A note on this column, saved as an Excel comment.")
        self.tbl.verticalHeader().setVisible(False)
        self.tbl.setAlternatingRowColors(True)
        self.tbl.setWordWrap(False)
        self.tbl.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tbl.setSelectionMode(QAbstractItemView.SingleSelection)
        self.tbl.setEditTriggers(QAbstractItemView.DoubleClicked | QAbstractItemView.SelectedClicked
                                 | QAbstractItemView.EditKeyPressed | QAbstractItemView.AnyKeyPressed)
        hh = self.tbl.horizontalHeader()
        for c in (COL_NAME, COL_VALUE, COL_WHERE):
            hh.setSectionResizeMode(c, QHeaderView.Interactive)
        hh.setSectionResizeMode(COL_NOTE, QHeaderView.Stretch)
        self.tbl.setColumnWidth(COL_NAME, 170)
        self.tbl.setColumnWidth(COL_VALUE, 200)
        self.tbl.setColumnWidth(COL_WHERE, 150)
        self.tbl.itemChanged.connect(self._on_cell_changed)
        self.tbl.currentCellChanged.connect(lambda r, _c, pr, _pc: r != pr and not self._loading and self._locate_timer.start())
        dl.addWidget(self.tbl, 1)

        self.inp_obs = QPlainTextEdit()
        self.inp_obs.setPlaceholderText("Observation on this row and its extraction (optional), e.g. the AI merged "
                                        "two dose groups into one row; Table 3 was missed.")
        self.inp_obs.setMaximumHeight(56)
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
        vsplit.setStretchFactor(1, 1)
        vsplit.setSizes([150, 650])
        ll.addWidget(vsplit, 1)
        self.split.addWidget(left)

        # ---- right: the documents ----------------------------------------------------------
        cache = Path(articles_dir).parent / "_internal" / "state" / ".pdf_cache" / "viewer"
        self.viewer = DocumentViewer(cache_dir=cache)
        self.viewer.can_pick_text = True
        self.viewer.text_picked.connect(self._use_picked_text)
        self.split.addWidget(self.viewer)
        self.split.setStretchFactor(1, 1)
        self.split.setSizes([560, 840])

        # A dialog's Enter presses its default button (here: Back, which closes the window), so no
        # button is a default one, and Enter/Esc are handled in keyPressEvent.
        for b in self.findChildren(QPushButton):
            b.setAutoDefault(False)
            b.setDefault(False)
        QShortcut(QKeySequence("Ctrl+Return"), self).activated.connect(self._mark_and_next)
        QShortcut(QKeySequence("Ctrl+Enter"), self).activated.connect(self._mark_and_next)
        QShortcut(QKeySequence("Ctrl+F"), self).activated.connect(self._focus_search)
        QShortcut(QKeySequence("F4"), self).activated.connect(self.btn_toggle_viewer.toggle)

        self._fill_row_list()
        first_pending = next((r for r in self.session.rows if not r.reviewed), None)
        self._select(first_pending or (self.session.rows[0] if self.session.rows else None))

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt override
        # Enter in a search box or a table must not close the window (QDialog would press a button);
        # Esc would close it by accident: use Back to ALDET instead.
        if event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Escape):
            event.accept()
            return
        super().keyPressEvent(event)

    def _focus_search(self) -> None:
        if self.btn_toggle_viewer.isChecked():
            self.btn_toggle_viewer.setChecked(False)
        self.viewer.inp_find.setFocus()
        self.viewer.inp_find.selectAll()

    def _toggle_viewer(self, hidden: bool) -> None:
        self.viewer.setVisible(not hidden)
        self.btn_toggle_viewer.setText("Show Article" if hidden else "Hide Article")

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
            it.setForeground(QColor(COLORS[STATUS_COLOR.get(r.status, "text_muted")]))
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
                it.setForeground(QColor(COLORS[STATUS_COLOR.get(r.status, "text_muted")]))
        self._update_progress()

    def _update_progress(self) -> None:
        done, total = self.session.progress()
        div = sum(1 for r in self.session.rows if r.status == STATUS_DIVERGENT)
        self.lbl_progress.setText(f"<b>{done} of {total}</b> audited · {div} with corrections "
                                  f"<span style='color:{COLORS['text_muted']};'>ⓘ</span>")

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
    def _file_index(self, filename: Any) -> Optional[int]:
        """Index in self.files of the file an Evidence entry names (None: not one of the row's files)."""
        name = _text(filename).strip()
        if not name or not self.files:
            return None
        low, key = name.lower(), _norm(name)
        for i, f in enumerate(self.files):
            if f.name.lower() == low:
                return i
        for i, f in enumerate(self.files):
            fk = _norm(f.name)
            if key and fk and (key == fk or key in fk or fk in key):
                return i
        return None

    def _where(self, ev: Optional[Dict[str, Any]]) -> Tuple[str, str, Optional[int]]:
        """(short label, tooltip, file index) of a value's Evidence entry."""
        if not ev:
            return "", "No Evidence entry for this value.", None
        idx = self._file_index(ev.get("Filename"))
        fname = _text(ev.get("Filename")).strip()
        if idx == 0:
            label = "Article"
        elif idx is not None:
            label = f"Supp. {idx}" if len(self.files) > 2 else "Supplement"
        elif fname and self.files and _norm(fname) != _norm(self.files[0].name) and re.search(r"supp|esm|mmc|appendix|s\d", fname, re.I):
            label = "Supplement"
        else:
            label = "Article" if not fname else "File?"
        page = _text(ev.get("PDF_Page")).strip()
        if _present(page):
            label += f" p.{page}"
        fig = _text(ev.get("Table_Figure")).strip()
        if _present(fig):
            label += f" · {fig[:24]}"
        tip = [f"File: {fname or '(not named)'}"]
        for key, title in (("PDF_Page", "Page"), ("Section", "Section"), ("Table_Figure", "Table/figure"),
                           ("Value_Source", "Source"), ("Short_Excerpt", "Excerpt")):
            v = _text(ev.get(key)).strip()
            if _present(v):
                tip.append(f"{title}: {v[:400]}")
        if idx is None and fname:
            tip.append("This file is not among the row's files in Articles/.")
        return label, "\n".join(tip), idx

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
            self.files = []
            self.viewer.set_files([])
            return
        s = self.session
        self.files = s.files_for(r)
        for c in s.columns:
            i = self.tbl.rowCount()
            self.tbl.insertRow(i)
            name = QTableWidgetItem(c)
            name.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            name.setToolTip(c)
            val = QTableWidgetItem(_text(r.values.get(c)))
            label, tip, idx = self._where(s.evidence_for(r, c))
            where = QTableWidgetItem(label)
            where.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            where.setToolTip(tip)
            where.setData(Qt.UserRole, idx)
            if label:
                where.setForeground(QColor(COLORS[ARTICLE_COLOR if label.startswith("Article") else SUPPLEMENT_COLOR]))
            note = QTableWidgetItem(r.notes.get(c, ""))
            self.tbl.setItem(i, COL_NAME, name)
            self.tbl.setItem(i, COL_VALUE, val)
            self.tbl.setItem(i, COL_WHERE, where)
            self.tbl.setItem(i, COL_NOTE, note)
            self._paint_changed(i)
        self.tbl.setUpdatesEnabled(True)
        self.inp_obs.setPlainText(r.observation)
        self._loading = False
        self._apply_col_filter()
        self._update_row_header()
        self._highlight_in_list(r)
        src = _text(r.values.get(s.source_col)) if s.source_col else ""
        labels = ["Article"] + [f"Supplement {k}" for k in range(1, len(self.files))]
        self.viewer.set_files(self.files, f"The file of this row ({src or 'not named'}) is not in Articles/.", labels)

    def _update_row_header(self) -> None:
        if self.row is not None:
            self.btn_reopen.setEnabled(self.row.reviewed)

    def _paint_changed(self, i: int) -> None:
        r = self.row
        c = self.tbl.item(i, COL_NAME).text()
        val = self.tbl.item(i, COL_VALUE)
        ai = r.original.get(c)
        self.tbl.blockSignals(True)
        if aldet_shared.values_agree(ai, r.values.get(c)):
            val.setData(Qt.BackgroundRole, None)
            val.setToolTip(_text(r.values.get(c)))
        else:
            val.setBackground(CHANGED_BG)
            val.setToolTip(f"Corrected. The AI wrote: {_text(ai) or '(empty)'}")
        self.tbl.blockSignals(False)

    def _apply_col_filter(self) -> None:
        q = self.inp_col_filter.text().strip().lower()
        for i in range(self.tbl.rowCount()):
            self.tbl.setRowHidden(i, bool(q) and q not in self.tbl.item(i, COL_NAME).text().lower())

    def _on_cell_changed(self, item: QTableWidgetItem) -> None:
        if self._loading or self.row is None or item.column() not in (COL_VALUE, COL_NOTE):
            return
        col = self.tbl.item(item.row(), COL_NAME).text()
        if item.column() == COL_VALUE:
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

    def _locate_selected(self) -> None:
        """Shows the selected value in the viewer: the file and page of its Evidence, the excerpt
        highlighted; without Evidence, the value searched in the file on screen."""
        i = self._selected_table_row()
        if i < 0 or self.row is None or not self.viewer.isVisible() or not self.files:
            return
        col = self.tbl.item(i, COL_NAME).text()
        val = _text(self.row.original.get(col)).strip()
        if not _present(val):
            val = _text(self.row.values.get(col)).strip()
        queries = []
        ev = self.session.evidence_for(self.row, col)
        idx = self.tbl.item(i, COL_WHERE).data(Qt.UserRole)
        page = None
        if ev:
            queries += _excerpt_queries(_text(ev.get("Short_Excerpt")))
            m = re.search(r"\d+", _text(ev.get("PDF_Page")))
            page = int(m.group()) if m else None
        if _present(val):
            queries.append(val[:80])
        if ev and _present(ev.get("Table_Figure")):
            queries.append(_text(ev.get("Table_Figure")).strip()[:40])
        if not queries and page is None:
            return
        if idx is None:
            idx = self.viewer.cmb_file.currentIndex() if not ev else 0
        self.viewer.show_location(idx, page, queries)

    def _restore_ai_value(self) -> None:
        i = self._selected_table_row()
        if i < 0 or self.row is None:
            return
        col = self.tbl.item(i, COL_NAME).text()
        self.tbl.item(i, COL_VALUE).setText(_text(self.row.original.get(col)))  # itemChanged records it

    def _use_picked_text(self, text: str) -> None:
        i = self._selected_table_row()
        if i < 0 or self.row is None:
            QMessageBox.information(self, "Select a Column", "Click the column whose value this text is, then try again.")
            return
        self.tbl.item(i, COL_VALUE).setText(" ".join(text.split()))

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
        self.lbl_saved.setText(f"<span style='color:{COLORS['text_muted']};'>● Saving when you pause…</span>")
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
        self.lbl_saved.setText(f"<span style='color:{COLORS['text_muted']};'>Saving…</span>")
        t = _SaveThread(self.session, changes)
        t.finished.connect(lambda t=t: self._on_saved(t))
        self._save_thread = t
        t.start()

    def _on_saved(self, t: _SaveThread) -> None:
        if t.error is None:
            self.lbl_saved.setText(f"<span style='color:{COLORS['success']};'>✓ Saved</span>")
            self._save_warned = False
        else:
            self.session.restore_changes(t.changes)
            self.lbl_saved.setText(f"<span style='color:{COLORS['danger']};font-weight:700;'>Not saved</span>")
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
        """Back to ALDET, the window's close button and Close all end here (QDialog routes closeEvent to reject)."""
        if not self._save_now():
            ans = QMessageBox.question(
                self, "Close Without Saving?",
                "Some changes could not be saved (the workbook is open elsewhere). Close anyway and lose them?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            )
            if ans != QMessageBox.Yes:
                return
        QApplication.instance().removeEventFilter(self)
        self._locate_timer.stop()
        self.viewer.set_files([])
        super().reject()
