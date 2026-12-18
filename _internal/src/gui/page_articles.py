"""Articles step: add files, find articles, PRISMA records, supplements and file-name cleanup."""

import os
import shutil
from pathlib import Path
from typing import List, Tuple

from PySide6.QtCore import QProcess, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QFileDialog, QFormLayout, QHBoxLayout, QHeaderView, QLabel,
    QMessageBox, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

import filenames
import launcher
from gui.common import (
    _make_card, _open_local_path, _page_header, FileDropFrame, FitComboBox, PAGE_ARTICLES,
    PAGE_EXTRACTION, PAGE_OVERVIEW, polish_interaction, show_structured_error,
)
from gui.theme import COLORS, SPACE


class ArticlesPage:
    """MainWindow methods of this page (mixed into gui_app.MainWindow)."""

    def _build_articles_page(self) -> QWidget:
        container = QWidget()
        lay = QVBoxLayout(container)
        lay.setContentsMargins(SPACE["page_x"], SPACE["page_y"], SPACE["page_x"], SPACE["page_y"])
        lay.setSpacing(12)
        _page_header(
            lay, PAGE_ARTICLES,
            "Put the articles <b>and</b> their supplementary files in this project. Supported: PDF, Word (.doc/.docx), "
            "Excel (.xls/.xlsx), CSV, TXT and images. A file is read as supplementary when its name carries a "
            "supplement marker (step 3).",
        )

        drop = FileDropFrame()
        dl = QHBoxLayout(drop)
        dl.setContentsMargins(18, 14, 18, 14)
        dl.setSpacing(12)
        d_txt = QLabel(
            f"<b>1 · Add your files</b><br><span style='color:{COLORS['text_muted']};'>Drag files here from your file manager, "
            "or click Add Files. Files are copied (the originals are not changed) and get safe names.</span>"
        )
        d_txt.setTextFormat(Qt.RichText)
        d_txt.setWordWrap(True)
        btn_add = QPushButton("Add Files...")
        btn_add.setObjectName("PrimaryBtn")
        btn_add.clicked.connect(self.action_add_input_files)
        btn_folder = QPushButton("Open Folder")
        btn_folder.setToolTip("You can also copy files straight into this folder.")
        btn_folder.clicked.connect(lambda: _open_local_path(launcher.ARTICLES_DIR))
        btn_find = QPushButton("Find Articles Online...")
        btn_find.setToolTip(
            "Search Europe PMC, PubMed and OpenAlex, download the open-access PDFs and supplementary files, "
            "and get the paywalled ones through CAPES / your institution.")
        btn_find.clicked.connect(self.action_find_articles)
        dl.addWidget(d_txt, 1)
        dl.addWidget(btn_add)
        dl.addWidget(btn_find)
        dl.addWidget(btn_folder)
        drop.files_dropped.connect(self._add_article_paths)
        lay.addWidget(drop)

        self.card_names = _make_card()
        nl = QHBoxLayout(self.card_names)
        nl.setContentsMargins(18, 12, 18, 12)
        nl.setSpacing(12)
        self.lbl_names_status = QLabel("")
        self.lbl_names_status.setTextFormat(Qt.RichText)
        self.lbl_names_status.setWordWrap(True)
        self.btn_normalize = QPushButton("Clean File Names...")
        self.btn_normalize.clicked.connect(self.action_normalize_file_names)
        nl.addWidget(self.lbl_names_status, 1)
        nl.addWidget(self.btn_normalize)
        lay.addWidget(self.card_names)

        card_supp = _make_card()
        sl = QHBoxLayout(card_supp)
        sl.setContentsMargins(18, 12, 18, 12)
        sl.setSpacing(12)
        self.lbl_supp_status = QLabel("")
        self.lbl_supp_status.setTextFormat(Qt.RichText)
        self.lbl_supp_status.setWordWrap(True)
        self.btn_mark_supp = QPushButton("Mark as Supplement of...")
        self.btn_mark_supp.setToolTip(
            "Select one or more files in the list, then choose their article. They are renamed to "
            "<article name>_supplement.<ext> (then _supplement_2, ...), which always links them to that article."
        )
        self.btn_mark_supp.clicked.connect(self.action_mark_supplements)
        self.btn_unmark_supp = QPushButton("Unmark")
        self.btn_unmark_supp.setToolTip("Remove the supplement marker from the selected files so they are read as main articles.")
        self.btn_unmark_supp.clicked.connect(self.action_unmark_supplements)
        sl.addWidget(self.lbl_supp_status, 1)
        sl.addWidget(self.btn_mark_supp)
        sl.addWidget(self.btn_unmark_supp)
        lay.addWidget(card_supp)

        card_prisma = _make_card()
        pl = QHBoxLayout(card_prisma)
        pl.setContentsMargins(18, 12, 18, 12)
        pl.setSpacing(12)
        self.lbl_prisma_status = QLabel("")
        self.lbl_prisma_status.setTextFormat(Qt.RichText)
        self.lbl_prisma_status.setWordWrap(True)
        btn_prisma = QPushButton("PRISMA Records...")
        btn_prisma.setToolTip("Searches, imported lists and full texts retrieved, with the numbers for the PRISMA "
                              "flow diagram. Saved in the project's Search folder.")
        btn_prisma.clicked.connect(self.action_prisma_records)
        pl.addWidget(self.lbl_prisma_status, 1)
        pl.addWidget(btn_prisma)
        lay.addWidget(card_prisma)

        self.lbl_articles_count = QLabel("")
        self.lbl_articles_count.setObjectName("SectionLabel")
        lay.addWidget(self.lbl_articles_count)

        self.tbl_articles = QTableWidget(0, 4)
        self.tbl_articles.setAlternatingRowColors(True)
        self.tbl_articles.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tbl_articles.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tbl_articles.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.tbl_articles.verticalHeader().setVisible(False)
        self.tbl_articles.setWordWrap(False)
        self.tbl_articles.setTextElideMode(Qt.ElideMiddle)
        self.tbl_articles.setHorizontalHeaderLabels(["File", "Read as", "Type", "Size"])
        hh = self.tbl_articles.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        hh.setSectionResizeMode(1, QHeaderView.Interactive)
        hh.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self.tbl_articles.setColumnWidth(1, 300)
        self.tbl_articles.cellDoubleClicked.connect(self._open_article_row)
        lay.addWidget(self.tbl_articles, 1)
        return container

    def action_find_articles(self) -> None:
        from article_search_dialog import ArticleSearchDialog
        dlg = ArticleSearchDialog(self)
        self._polish_interaction(dlg)
        dlg.exec()
        self.refresh_articles_page()

    def action_prisma_records(self) -> None:
        from prisma_dialog import PrismaRecordsDialog
        dlg = PrismaRecordsDialog(self)
        self._polish_interaction(dlg)
        dlg.exec()

    def _refresh_prisma_card(self) -> None:
        import prisma_records
        d = prisma_records.collect(launcher.PROJECT_DIR, launcher.STATE_DIR)
        n_s = sum(1 for e in d["entries"] if e["kind"] == "Online search")
        n_i = len(d["entries"]) - n_s
        r = d["retrieval"]
        if d["entries"] or r["sought"]:
            self.lbl_prisma_status.setText(
                f"<b>4 · PRISMA records</b><br><span style='color:{COLORS['text_muted']};'>{n_s} database search(es) and {n_i} "
                f"imported file(s) logged · {r['retrieved']} of {r['sought']} full texts retrieved. ALDET records "
                "them for the PRISMA flow diagram in the project's <b>Search</b> folder.</span>")
        else:
            self.lbl_prisma_status.setText(
                f"<b>4 · PRISMA records</b><br><span style='color:{COLORS['text_muted']};'>Searches and imported lists made in "
                "<b>Find Articles Online</b> are logged automatically, with the records per database and the full "
                "texts retrieved, for the PRISMA flow diagram.</span>")

    def refresh_articles_page(self) -> None:
        self._refresh_prisma_card()
        files = sorted(launcher._list_input_article_files(launcher.ARTICLES_DIR), key=lambda p: p.name.lower())
        unsafe = {old for old, _ in filenames.plan_renames(launcher.ARTICLES_DIR)}
        links = filenames.match_supplements([p.name for p in files])
        self.tbl_articles.setRowCount(0)
        for p in files:
            r = self.tbl_articles.rowCount()
            self.tbl_articles.insertRow(r)
            shown = p.name.replace("\r", " ").replace("\n", " ↵ ")
            it = QTableWidgetItem(("⚠  " if p.name in unsafe else "") + shown)
            it.setData(Qt.UserRole, str(p))
            it.setToolTip(p.name + ("\n\nThis name should be cleaned (step 2 above)." if p.name in unsafe else ""))
            if p.name in unsafe:
                it.setForeground(QColor(COLORS["warning"]))
            try:
                kb = p.stat().st_size / 1024.0
            except OSError:
                kb = 0.0
            size = f"{kb / 1024.0:.1f} MB" if kb >= 1024 else f"{kb:.0f} KB"
            self.tbl_articles.setItem(r, 0, it)
            if p.name in links:
                main = links[p.name]
                role = QTableWidgetItem(f"Supplement of {main}" if main else "Supplement — no article found")
                role.setToolTip(
                    f"Read together with '{main}'." if main else
                    "No article name matches this supplement, so it will be skipped. "
                    "Select it and use 'Mark as Supplement of...' to link it."
                )
                role.setForeground(QColor(COLORS["accent_text"] if main else COLORS["warning"]))
            else:
                role = QTableWidgetItem("Article")
            self.tbl_articles.setItem(r, 1, role)
            self.tbl_articles.setItem(r, 2, QTableWidgetItem(p.suffix.lower().lstrip(".").upper()))
            self.tbl_articles.setItem(r, 3, QTableWidgetItem(size))
        n_supp = len(links)
        orphans = [k for k, v in links.items() if not v]
        self.lbl_articles_count.setText(
            f"{len(files)} FILE(S) IN ARTICLES/ — {len(files) - n_supp} ARTICLE(S), {n_supp} SUPPLEMENT(S) — "
            "DOUBLE-CLICK TO OPEN, CTRL/SHIFT-CLICK TO SELECT SEVERAL"
        )
        marker_help = (
            "<b>3 · Supplementary files</b>"
            + (f" &nbsp;<span style='color:{COLORS['warning']};font-weight:700;'>{len(orphans)} not linked to an article</span>" if orphans else "")
            + f"<br><span style='color:{COLORS['text_muted']};'>A file is read as a <b>supplement</b> when its name carries a marker: "
            "<b>_supplement</b> at the end (recommended), or <i>SI</i>, <i>ESM</i>, <i>supplementary</i>, "
            "<i>supporting information</i>, <i>MOESM</i>, <i>mmc1</i>. Example: <b>Smith2020.pdf</b> + "
            "<b>Smith2020_supplement.xlsx</b>. Select files below and click <i>Mark as Supplement of...</i> "
            "to add the marker for you; <i>Unmark</i> turns a file back into an article.</span>"
        )
        self.lbl_supp_status.setText(marker_help)
        self.btn_mark_supp.setEnabled(bool(files))
        self.btn_unmark_supp.setEnabled(n_supp > 0)
        if not files:
            self.lbl_names_status.setText(
                f"<b>2 · Clean file names</b><br><span style='color:{COLORS['text_muted']};'>Nothing to check yet — add files first.</span>"
            )
            self.btn_normalize.setEnabled(False)
            self.btn_normalize.setObjectName("")
        elif unsafe:
            self.lbl_names_status.setText(
                f"<b>2 · Clean file names</b> &nbsp;<span style='color:{COLORS['warning']};font-weight:700;'>{len(unsafe)} to fix</span><br>"
                f"<span style='color:{COLORS['text_muted']};'>Some names have line breaks, spaces, accents or symbols that can break on "
                "Windows, cloud folders or the AI upload. You will see the new names before anything is renamed; "
                "progress already saved is kept.</span>"
            )
            self.btn_normalize.setEnabled(True)
            self.btn_normalize.setObjectName("PrimaryBtn")
        else:
            self.lbl_names_status.setText(
                f"<b>2 · Clean file names</b> &nbsp;<span style='color:{COLORS['success']};font-weight:700;'>✓ all names are safe</span>"
            )
            self.btn_normalize.setEnabled(False)
            self.btn_normalize.setObjectName("")
        self.btn_normalize.style().unpolish(self.btn_normalize)
        self.btn_normalize.style().polish(self.btn_normalize)

    def _selected_article_names(self) -> List[str]:
        names: List[str] = []
        for r in sorted({idx.row() for idx in self.tbl_articles.selectedIndexes()}):
            it = self.tbl_articles.item(r, 0)
            if it and it.data(Qt.UserRole):
                names.append(Path(it.data(Qt.UserRole)).name)
        return names

    def _extraction_running_warning(self) -> bool:
        if self.proc and self.proc.state() != QProcess.NotRunning:
            QMessageBox.warning(
                self, "Extraction Running",
                "Pause the extraction (Run Extraction step) or wait for it to finish before renaming files.",
            )
            return True
        return False

    def _apply_article_renames(self, pairs: List[Tuple[str, str]], title: str) -> None:
        result = filenames.apply_renames(launcher.PROJECT_DIR, pairs)
        self._refresh_after_article_change()
        done, errors = result["renamed"], result["errors"]
        msg = f"Renamed {len(done)} file(s)."
        if result["progress_entries"]:
            msg += f"\nSaved progress updated for {result['progress_entries']} record(s), so nothing is processed twice."
        if errors:
            msg += f"\n\n{len(errors)} file(s) could not be renamed (open in another program?):\n"
            msg += "\n".join(f"- {old[:80]}: {why}" for old, why in errors[:8])
            QMessageBox.warning(self, title, msg)
        else:
            QMessageBox.information(self, title, msg)

    def _rename_preview_dialog(self, title: str, size: Tuple[int, int], intro_html: str, ok_text: str):
        """Dialog listing 'Current name -> New name' with Cancel / OK. Returns (dialog, layout, table, ok_button)."""
        dlg = QDialog(self)
        dlg.setWindowTitle(title)
        dlg.resize(*size)
        v = QVBoxLayout(dlg)
        v.setContentsMargins(20, 18, 20, 16)
        v.setSpacing(10)
        intro = QLabel(intro_html)
        intro.setWordWrap(True)
        intro.setTextFormat(Qt.RichText)
        v.addWidget(intro)
        tbl = QTableWidget(0, 2)
        tbl.setHorizontalHeaderLabels(["Current name", "New name"])
        tbl.verticalHeader().setVisible(False)
        tbl.setEditTriggers(QAbstractItemView.NoEditTriggers)
        tbl.setSelectionMode(QAbstractItemView.NoSelection)
        tbl.setAlternatingRowColors(True)
        tbl.setWordWrap(False)
        tbl.setTextElideMode(Qt.ElideMiddle)
        tbl.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        tbl.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        v.addWidget(tbl, 1)
        btns = QHBoxLayout()
        btns.addStretch(1)
        b_cancel = QPushButton("Cancel")
        b_ok = QPushButton(ok_text)
        b_ok.setObjectName("PrimaryBtn")
        btns.addWidget(b_cancel)
        btns.addWidget(b_ok)
        v.addLayout(btns)
        b_cancel.clicked.connect(dlg.reject)
        b_ok.clicked.connect(dlg.accept)
        return dlg, v, tbl, b_ok

    @staticmethod
    def _fill_rename_table(tbl: QTableWidget, pairs: List[Tuple[str, str]]) -> None:
        tbl.setRowCount(len(pairs))
        for row, (old, new) in enumerate(pairs):
            it_old = QTableWidgetItem(old.replace("\r", " ").replace("\n", " \u21b5 "))
            it_old.setToolTip(old)
            it_new = QTableWidgetItem(new)
            it_new.setToolTip(new)
            tbl.setItem(row, 0, it_old)
            tbl.setItem(row, 1, it_new)

    def action_mark_supplements(self) -> None:
        """Renames the selected files to '<article>_supplement[_N].<ext>' so they link to that article."""
        try:
            if self._extraction_running_warning():
                return
            selected = self._selected_article_names()
            if not selected:
                QMessageBox.information(
                    self, "Select Files First",
                    "Select the supplementary file(s) in the list (Ctrl/Shift-click for several), then click "
                    "'Mark as Supplement of...' again.",
                )
                return
            all_names = sorted(p.name for p in launcher._list_input_article_files(launcher.ARTICLES_DIR))
            mains = [n for n in all_names if n not in selected and not filenames.is_supplement_name(n)]
            if not mains:
                QMessageBox.warning(self, "No Article to Link", "There is no main article left to link these files to.")
                return
            # Best guess: the article sharing the most name words with the selected files.
            sel_words = set().union(*(filenames._match_words(os.path.splitext(n)[0]) for n in selected))
            best = max(mains, key=lambda m: len(filenames._match_words(os.path.splitext(m)[0]) & sel_words))

            dlg, v, tbl, b_ok = self._rename_preview_dialog(
                "Mark as Supplementary File(s)", (860, 480),
                f"<b>{len(selected)} file(s)</b> will be read as supplementary material of the article chosen below. "
                "They are renamed to <b>&lt;article name&gt;_supplement</b> (then _supplement_2, _3 ...), which "
                "links them to that article exactly. The original content is not changed and saved progress is kept.",
                "Rename and Mark",
            )
            form = QFormLayout()
            cmb_main = FitComboBox()
            for m in mains:
                cmb_main.addItem(m, m)
            cmb_main.setCurrentIndex(mains.index(best))
            form.addRow("Supplement of article:", cmb_main)
            v.insertLayout(1, form)

            def _preview() -> None:
                pairs = filenames.plan_mark_supplements(launcher.ARTICLES_DIR, selected, cmb_main.currentData())
                self._fill_rename_table(tbl, pairs)
                b_ok.setEnabled(bool(pairs))

            cmb_main.currentIndexChanged.connect(_preview)
            _preview()
            polish_interaction(dlg)
            if dlg.exec() != QDialog.Accepted:
                return
            pairs = filenames.plan_mark_supplements(launcher.ARTICLES_DIR, selected, cmb_main.currentData())
            self._apply_article_renames(pairs, "Supplements Marked")
        except Exception as e:
            show_structured_error(self, "Mark Supplementary Files", e, exc=e, open_logs_cb=self.open_developer_logs_tab)

    def action_unmark_supplements(self) -> None:
        """Removes the supplement marker at the end of the selected names (they become main articles)."""
        try:
            if self._extraction_running_warning():
                return
            selected = [n for n in self._selected_article_names() if filenames.is_supplement_name(n)]
            if not selected:
                QMessageBox.information(self, "Select Supplements First", "Select one or more files shown as 'Supplement' in the list.")
                return
            pairs, stuck = filenames.plan_unmark_supplements(launcher.ARTICLES_DIR, selected)
            msg = "\n".join(f"{o}  →  {n}" for o, n in pairs[:12]) + ("\n..." if len(pairs) > 12 else "")
            if stuck:
                msg += (
                    ("\n\n" if pairs else "") + f"{len(stuck)} file(s) keep a supplement word inside the name and must be "
                    "renamed by hand (Open Folder):\n" + "\n".join(f"- {n}" for n in stuck[:8])
                )
            if not pairs:
                QMessageBox.information(self, "Unmark Supplements", msg)
                return
            ans = QMessageBox.question(
                self, "Unmark Supplements",
                f"These file(s) will be read as main articles:\n\n{msg}\n\nRename now?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes,
            )
            if ans == QMessageBox.Yes:
                self._apply_article_renames(pairs, "Supplements Unmarked")
        except Exception as e:
            show_structured_error(self, "Unmark Supplementary Files", e, exc=e, open_logs_cb=self.open_developer_logs_tab)

    def _open_article_row(self, row: int, _col: int) -> None:
        it = self.tbl_articles.item(row, 0)
        if it and it.data(Qt.UserRole):
            _open_local_path(Path(it.data(Qt.UserRole)))

    def _refresh_after_article_change(self) -> None:
        cur = self.stack.currentIndex()
        if cur == PAGE_ARTICLES:
            self.refresh_articles_page()
        elif cur == PAGE_EXTRACTION:
            self.refresh_extract_page()
        elif cur == PAGE_OVERVIEW:
            self.refresh_overview()

    def action_add_input_files(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "Add Articles & Supplementary Files",
            str(Path.home()),
            "Supported Documents (*.pdf *.docx *.doc *.xlsx *.xls *.csv *.txt *.png *.jpg *.jpeg *.tif *.tiff);;All Files (*)",
        )
        if files:
            self._add_article_paths(files)

    def _add_article_paths(self, paths: List[str]) -> None:
        """Copies files into Articles/ under safe names (folders and unsupported types are skipped)."""
        try:
            launcher.ensure_workspace_dirs()
            copied = renamed = skipped = 0
            for f in paths:
                src = Path(f)
                if not src.is_file() or src.suffix.lower() not in launcher.SUPPORTED_ARTICLE_EXTENSIONS:
                    skipped += 1
                    continue
                safe_name = filenames.normalize_filename(src.name)
                dst = launcher.ARTICLES_DIR / safe_name
                if launcher._is_within_dir(dst, launcher.ARTICLES_DIR) and src.resolve() != dst.resolve():
                    shutil.copy2(src, dst)
                    copied += 1
                    renamed += safe_name != src.name
            self._refresh_after_article_change()
            msg = f"Copied {copied} file(s) into Articles/."
            if renamed:
                msg += (f"\n\n{renamed} file name(s) were cleaned up on the way (line breaks, accents and symbols "
                        "replaced) so they work on every system. The original files were not changed.")
            if skipped:
                msg += f"\n\n{skipped} item(s) skipped (folders or unsupported file types)."
            QMessageBox.information(self, "Articles Added", msg)
        except Exception as e:
            show_structured_error(self, "Add Input Articles", e, exc=e, open_logs_cb=self.open_developer_logs_tab)

    def action_normalize_file_names(self) -> None:
        """Preview and rename files in Articles/ to safe ASCII names, keeping the saved progress."""
        try:
            if self.proc and self.proc.state() != QProcess.NotRunning:
                QMessageBox.warning(
                    self, "Extraction Running",
                    "Pause the extraction (Run Extraction step) or wait for it to finish before renaming files.",
                )
                return
            pairs = filenames.plan_renames(launcher.ARTICLES_DIR)
            if not pairs:
                QMessageBox.information(
                    self, "File Names Already Safe",
                    "All files in Articles/ already have safe names. Nothing to rename.",
                )
                return
            dlg, _v, tbl, _b_ok = self._rename_preview_dialog(
                "Clean File Names", (980, 560),
                f"<b>{len(pairs)} file(s)</b> in Articles/ have names with line breaks, spaces, accents or symbols "
                "that can cause problems (Windows, cloud folders, AI uploads). They will be renamed as shown below."
                "<br><br>Extraction progress is kept: files already processed will <b>not</b> be processed again. "
                "Spreadsheets already in Results/ are <b>not</b> changed and keep the old names. "
                "A list of old and new names is saved in the project's logs.",
                f"Rename {len(pairs)} File(s)",
            )
            self._fill_rename_table(tbl, pairs)
            polish_interaction(dlg)
            if dlg.exec() != QDialog.Accepted:
                return
            self._apply_article_renames(pairs, "File Names Cleaned")
        except Exception as e:
            show_structured_error(self, "Normalize File Names", e, exc=e, open_logs_cb=self.open_developer_logs_tab)
