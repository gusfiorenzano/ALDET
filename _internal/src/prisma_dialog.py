"""ALDET · PRISMA Records window: what was searched, imported and retrieved in the project."""

from html import escape
from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QHBoxLayout, QHeaderView, QLabel, QListWidget, QListWidgetItem, QPushButton,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

import launcher
import prisma_records as pr
from gui.theme import COLORS


def _open(path: Path) -> None:
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.resolve())))


class PrismaRecordsDialog(QDialog):
    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("PRISMA Records")
        self.setSizeGripEnabled(True)
        screen = (parent.screen() if parent is not None else None) or QGuiApplication.primaryScreen()
        if screen is not None:
            av = screen.availableGeometry()
            self.resize(min(1050, int(av.width() * 0.92)), min(700, int(av.height() * 0.88)))
        self.data = pr.collect(launcher.PROJECT_DIR, launcher.STATE_DIR)

        lay = QVBoxLayout(self)
        lay.setSpacing(10)
        intro = QLabel(
            "Numbers for the <b>PRISMA flow diagram</b> and the methods section, recorded automatically by "
            "<b>Find Articles Online</b> (searches and imported lists) and by the downloads. "
            f"Everything is saved in the project's <b>Search</b> folder "
            f"(<i>{escape(str(self.data['folder']))}</i>) as CSV files you can open in Excel.")
        intro.setWordWrap(True)
        intro.setTextFormat(Qt.RichText)
        lay.addWidget(intro)

        # --- identification
        h1 = QLabel("1 · Identification: records found in each source")
        h1.setObjectName("SectionLabel")
        lay.addWidget(h1)
        self.tbl = QTableWidget(0, 6)
        self.tbl.setHorizontalHeaderLabels(["Date", "Type", "Source", "Records", "Unique after duplicates", "Query / file"])
        self.tbl.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tbl.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tbl.verticalHeader().setVisible(False)
        self.tbl.setAlternatingRowColors(True)
        hh = self.tbl.horizontalHeader()
        for c in range(5):
            hh.setSectionResizeMode(c, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(5, QHeaderView.Stretch)
        for e in self.data["entries"]:
            r = self.tbl.rowCount()
            self.tbl.insertRow(r)
            recs = f"{e['records']:,}"
            if e["in_database"] > e["records"]:
                recs += f" of {e['in_database']:,}"
            if e["error"]:
                recs = f"failed ({e['error']})"
            for c, v in enumerate([e["date"], e["kind"], e["source"], recs, str(e["unique"]), e["detail"]]):
                it = QTableWidgetItem(v)
                if c == 5:
                    it.setToolTip(v)
                self.tbl.setItem(r, c, it)
        lay.addWidget(self.tbl, 2)
        if not self.data["entries"]:
            none = QLabel("No search or imported list yet. Use <b>Find Articles Online</b> in the Articles step: "
                          "search there, or <b>Import List</b> with the exports of Scopus, Web of Science, PubMed "
                          "or Rayyan.")
            none.setObjectName("Muted")
            none.setTextFormat(Qt.RichText)
            none.setWordWrap(True)
            lay.addWidget(none)
        else:
            tip = QLabel("Exploratory searches are listed too: report only the ones of your protocol. When the "
                         "records shown are fewer than the database total, only the first results were retrieved.")
            tip.setObjectName("Muted")
            tip.setWordWrap(True)
            lay.addWidget(tip)

        # --- retrieval
        h2 = QLabel("2 · Retrieval of full texts")
        h2.setObjectName("SectionLabel")
        lay.addWidget(h2)
        r = self.data["retrieval"]
        ret = QLabel(
            f"Reports sought for retrieval: <b>{r['sought']}</b> &nbsp;·&nbsp; "
            f"Retrieved: <b>{r['retrieved']}</b> <span style='color:{COLORS['text_muted']};'>(open access {r['open_access']} · "
            f"via CAPES / institution {r['capes']})</span> &nbsp;·&nbsp; "
            f"Not retrieved: <b>{r['not_retrieved_total']}</b> <span style='color:{COLORS['text_muted']};'>(no open copy "
            f"{r['not_retrieved']} · skipped in the CAPES flow {r['skipped']})</span><br>"
            f"<span style='color:{COLORS['text_muted']};'>Title/abstract screening and eligibility are not recorded here: take them "
            "from your screening tool (e.g. Rayyan) and from the <b>Screening</b> sheet of the extraction "
            "spreadsheet. <b>Export List</b> in Find Articles Online gives the status of every article.</span>")
        ret.setTextFormat(Qt.RichText)
        ret.setWordWrap(True)
        lay.addWidget(ret)

        # --- files
        h3 = QLabel("3 · Record files (double-click to open)")
        h3.setObjectName("SectionLabel")
        lay.addWidget(h3)
        self.lst = QListWidget()
        descr = {"search_log.csv": "every online search, per database",
                 "import_log.csv": "every imported file"}
        for p in self.data["files"]:
            d = descr.get(p.name) or ("full result list of a search" if p.name.startswith("results_") else
                                      "merged list of an import" if p.name.startswith("imported_") else
                                      "saved summary" if p.name.startswith("prisma_summary_") else "")
            it = QListWidgetItem(f"{p.name}" + (f"  —  {d}" if d else ""))
            it.setData(Qt.UserRole, str(p))
            self.lst.addItem(it)
        self.lst.itemDoubleClicked.connect(lambda it: _open(Path(it.data(Qt.UserRole))))
        lay.addWidget(self.lst, 1)

        # --- buttons
        row = QHBoxLayout()
        self.lbl_status = QLabel("")
        self.lbl_status.setObjectName("Muted")
        self.lbl_status.setWordWrap(True)
        row.addWidget(self.lbl_status, 1)
        b_copy = QPushButton("Copy Summary")
        b_copy.setToolTip("Copies the numbers above as text, to paste in your notes or thesis.")
        b_copy.clicked.connect(self._copy)
        row.addWidget(b_copy)
        b_save = QPushButton("Save Summary")
        b_save.setToolTip("Saves the summary as a .txt file in the Search folder.")
        b_save.clicked.connect(self._save)
        row.addWidget(b_save)
        b_folder = QPushButton("Open Search Folder")
        b_folder.setObjectName("PrimaryBtn")
        b_folder.clicked.connect(self._open_folder)
        row.addWidget(b_folder)
        b_close = QPushButton("Close")
        b_close.clicked.connect(self.close)
        row.addWidget(b_close)
        lay.addLayout(row)

    def _text(self) -> str:
        return pr.summary_text(self.data, launcher.active_project_name())

    def _copy(self) -> None:
        QGuiApplication.clipboard().setText(self._text())
        self.lbl_status.setText("Summary copied.")

    def _save(self) -> None:
        try:
            out = pr.save_summary(self.data, launcher.active_project_name())
            self.lbl_status.setText(f"Saved Search/{out.name}.")
        except OSError as e:
            self.lbl_status.setText(f"Could not save: {e}")

    def _open_folder(self) -> None:
        self.data["folder"].mkdir(parents=True, exist_ok=True)
        _open(self.data["folder"])
