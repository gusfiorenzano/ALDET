"""
ALDET · "Find Articles Online" (Step 04 · Articles): search Europe PMC, PubMed and OpenAlex
(one query translated for each database, with limits, logged as PRISMA-S asks), read each
result's abstract, download the open-access PDFs and supplementary files, and fetch the paywalled ones through
CAPES / the institution: ALDET opens each article in the browser and moves the file the
researcher downloads from the Downloads folder into the project, with the right name.
"""

import datetime
import html
import json
import re
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, List, Optional

from PySide6.QtCore import QStandardPaths, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QFrame, QHBoxLayout,
    QHeaderView, QLabel, QLineEdit, QMessageBox, QPushButton, QSpinBox, QSplitter, QTableWidget,
    QTableWidgetItem, QTextBrowser, QVBoxLayout, QWidget,
)

import article_finder as af
import launcher
import list_import as li
from gui.theme import COLORS

SETTINGS_FILE_NAME = "article_finder.json"
LAST_SEARCH_FILE_NAME = "last_article_search.json"

ST_IN_PROJECT = "In project"
ST_CAPES = "Get via CAPES"
ST_SKIPPED = "Skipped"
STATUS_LABELS = {
    "downloaded": ST_IN_PROJECT,
    "capes": ST_IN_PROJECT,
    "not_open_access": ST_CAPES,
    "skipped": ST_SKIPPED,
}
COL_USE, COL_TITLE, COL_AUTHORS, COL_YEAR, COL_JOURNAL, COL_FOUND, COL_ACCESS, COL_STATUS = range(8)
YEAR_ANY = 1900  # the year boxes' lowest value, shown as "any"
RETRACTED_COLOR = "danger"  # colour token


def _settings_path() -> Path:
    return launcher.GLOBAL_STATE_DIR / SETTINGS_FILE_NAME


def load_finder_settings() -> Dict[str, Any]:
    try:
        d = json.loads(_settings_path().read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_finder_settings(d: Dict[str, Any]) -> None:
    _settings_path().parent.mkdir(parents=True, exist_ok=True)
    _settings_path().write_text(json.dumps(d, indent=1), encoding="utf-8")


class _SearchThread(QThread):
    progress = Signal(str)
    done = Signal(object, object, object)  # articles, summary, error

    def __init__(self, queries: Dict[str, str], limit: int, openalex_key: str) -> None:
        super().__init__()
        self.queries, self.limit, self.key = queries, limit, openalex_key

    def run(self) -> None:
        try:
            arts, summ = af.search(self.queries, self.limit, self.key, progress=self.progress.emit)
            self.done.emit(arts, summ, None)
        except Exception as e:
            self.done.emit(None, None, e)


class _AbstractThread(QThread):
    done = Signal(str, str)  # article key, abstract ('' when none was found)

    def __init__(self, article: af.Article) -> None:
        super().__init__()
        self.article = article

    def run(self) -> None:
        try:
            text = af.fetch_abstract(self.article)
        except Exception:
            text = ""
        self.done.emit(self.article.key(), text)


class _ImportThread(QThread):
    progress = Signal(str)
    done = Signal(object, object, object)  # articles, per-file summary, error

    def __init__(self, paths: List[Path], only_included: bool, openalex_key: str) -> None:
        super().__init__()
        self.paths, self.only_included, self.key = paths, only_included, openalex_key

    def run(self) -> None:
        try:
            arts, summ = li.import_files(self.paths, self.only_included, self.key, progress=self.progress.emit)
            self.done.emit(arts, summ, None)
        except Exception as e:
            self.done.emit(None, None, e)


class _DownloadThread(QThread):
    progress = Signal(str)
    one_done = Signal(str, object)  # article key, result dict
    finished_all = Signal()

    def __init__(self, articles: List[af.Article], folder: Path, email: str) -> None:
        super().__init__()
        self.articles, self.folder, self.email = articles, folder, email
        self.cancelled = False

    def run(self) -> None:
        taken: set = set()
        for i, a in enumerate(self.articles, 1):
            if self.cancelled:
                break
            self.progress.emit(f"{i}/{len(self.articles)} · {a.citation()[:90]}")
            try:
                res = af.download_open_access(a, self.folder, self.email, taken=taken,
                                              progress=lambda m, i=i: self.progress.emit(
                                                  f"{i}/{len(self.articles)} · {m}"))
            except Exception as e:  # one bad article must not stop the batch
                res = {"status": "not_open_access", "file": "", "supplements": [], "source": "",
                       "error": str(e)[:200]}
            self.one_done.emit(a.key(), res)
        self.finished_all.emit()


class ArticleSearchDialog(QDialog):
    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Find Articles Online")
        self.setSizeGripEnabled(True)
        self._fit_to_screen(parent)
        self.settings = load_finder_settings()
        self.articles: List[af.Article] = []
        self.registry: Dict[str, Any] = af.load_registry(launcher.STATE_DIR)
        self._search_thread: Optional[_SearchThread] = None
        self._import_thread: Optional[_ImportThread] = None
        self._import_add = False
        self._import_only_included = False
        self._dl_thread: Optional[_DownloadThread] = None
        self._abstract_threads: List[_AbstractThread] = []
        self._abstract_tried: set = set()
        self._summary_html = ""
        self.changed_files = False
        # CAPES mode
        self.capes_queue: List[af.Article] = []
        self.capes_current: Optional[af.Article] = None
        self.capes_main_file = ""
        self.watcher: Optional[af.DownloadWatcher] = None
        self.watch_timer = QTimer(self)
        self.watch_timer.setInterval(1500)
        self.watch_timer.timeout.connect(self._poll_downloads)
        # Auto-advance: the next article opens N seconds after the article's PDF was downloaded
        # (time to download supplementary files). A download still running at that moment is
        # waited for, so a late file never lands in the next article.
        self.auto_timer = QTimer(self)
        self.auto_timer.setInterval(1000)
        self.auto_timer.timeout.connect(self._auto_tick)
        self._auto_left = 0
        self._auto_deadline = 0.0

        lay = QVBoxLayout(self)
        lay.setSpacing(10)
        intro = QLabel(
            "Search the databases, tick the articles you want and click <b>Download Open Access</b>: "
            "ALDET downloads the free PDFs and their supplementary files legally (PubMed Central, "
            "publisher open-access links, Unpaywall). The paywalled ones go to <b>Get the Rest via CAPES</b>: "
            "ALDET opens each article in your browser; you download it with your CAFe login and ALDET moves "
            "the file into the project with the right name. Each search is logged in the project's "
            "<i>Search</i> folder as PRISMA-S asks: the exact query run in each database, its limits, the date "
            "and the records found (for the methods section and the PRISMA flow diagram)."
        )
        intro.setWordWrap(True)
        intro.setTextFormat(Qt.RichText)
        lay.addWidget(intro)

        # --- search bar
        row = QHBoxLayout()
        self.ed_query = QLineEdit(self.settings.get("last_query", ""))
        self.ed_query.setPlaceholderText('e.g.  creatine AND (sarcopenia OR "muscle mass") AND elderly')
        self.ed_query.returnPressed.connect(self.action_search)
        row.addWidget(self.ed_query, 1)
        self.btn_search = QPushButton("Search")
        self.btn_search.setObjectName("PrimaryBtn")
        self.btn_search.clicked.connect(self.action_search)
        row.addWidget(self.btn_search)
        self.btn_import = QPushButton("Import List...")
        self.btn_import.setToolTip(
            "Bring in the results exported from Scopus, Web of Science, PubMed, Embase... or the articles "
            "included in Rayyan (RIS, BibTeX, CSV, PubMed/MEDLINE, Web of Science text). Several files at once "
            "are merged and duplicates removed; then Download Open Access and the CAPES flow work on them.")
        self.btn_import.clicked.connect(self.action_import)
        row.addWidget(self.btn_import)
        self.btn_opts = QPushButton("Access Settings ▾")
        self.btn_opts.setCheckable(True)
        self.btn_opts.toggled.connect(lambda on: self.opts.setVisible(on))
        row.addWidget(self.btn_opts)
        lay.addLayout(row)

        # --- where to search
        row2 = QHBoxLayout()
        self.chk_db: Dict[str, QCheckBox] = {}
        chosen = self.settings.get("databases") or list(af.DATABASES)
        for db in af.DATABASES:
            c = QCheckBox(db)
            c.setChecked(db in chosen)
            c.toggled.connect(self._refresh_queries)
            self.chk_db[db] = c
            row2.addWidget(c)
        row2.addSpacing(12)
        row2.addWidget(QLabel("Search in:"))
        self.cb_scope = QComboBox()
        for key, label in af.SEARCH_SCOPES.items():
            self.cb_scope.addItem(label, key)
        self.cb_scope.setCurrentIndex(max(0, self.cb_scope.findData(self.settings.get("scope", af.SCOPE_TIAB))))
        self.cb_scope.setToolTip(
            "Title, abstract and keywords: precise and the same fields in every database (recommended).\n"
            "All fields: PubMed adds MeSH terms by itself (automatic term mapping), but Europe PMC and OpenAlex "
            "also search the full texts, which brings many articles that only mention the words.\n"
            "To add MeSH terms in PubMed while searching titles and abstracts, write them with [mh], "
            "e.g. (sarcopenia[mh] OR sarcopenia).")
        self.cb_scope.currentIndexChanged.connect(self._refresh_queries)
        row2.addWidget(self.cb_scope)
        row2.addSpacing(12)
        row2.addWidget(QLabel("Max per database:"))
        self.sp_limit = QSpinBox()
        self.sp_limit.setRange(10, 9999)
        self.sp_limit.setSingleStep(50)
        self.sp_limit.setValue(int(self.settings.get("limit", 200)))
        self.sp_limit.setToolTip("Records retrieved from each database, the most relevant first. A systematic "
                                 "review should retrieve every record found: narrow the query or raise this number.")
        row2.addWidget(self.sp_limit)
        row2.addStretch(1)
        self.btn_queries = QPushButton("Query per Database ▾")
        self.btn_queries.setCheckable(True)
        self.btn_queries.setToolTip("See (and adjust) the exact query sent to each database.")
        self.btn_queries.toggled.connect(lambda on: self.queries_box.setVisible(on))
        row2.addWidget(self.btn_queries)
        lay.addLayout(row2)

        # --- limits
        row3 = QHBoxLayout()
        row3.addWidget(QLabel("Years:"))
        this_year = datetime.date.today().year
        self.sp_year_from, self.sp_year_to = QSpinBox(), QSpinBox()
        for sp, key in ((self.sp_year_from, "year_from"), (self.sp_year_to, "year_to")):
            sp.setRange(YEAR_ANY, this_year + 1)
            sp.setSpecialValueText("any")
            sp.setValue(int(self.settings.get(key) or YEAR_ANY))
            sp.valueChanged.connect(self._refresh_queries)
        row3.addWidget(self.sp_year_from)
        row3.addWidget(QLabel("to"))
        row3.addWidget(self.sp_year_to)
        row3.addSpacing(12)
        row3.addWidget(QLabel("Languages:"))
        self.ed_langs = QLineEdit(self.settings.get("languages", ""))
        self.ed_langs.setPlaceholderText("any (recommended)")
        self.ed_langs.setMaximumWidth(150)
        self.ed_langs.setToolTip(
            "Leave empty to search every language: the Cochrane Handbook advises against language limits, "
            "which can bias a review.\nTo limit anyway, write codes or names: " +
            ", ".join(f"{c} ({v[2]})" for c, v in af.LANGUAGES.items()) + ".")
        self.ed_langs.textChanged.connect(self._refresh_queries)
        row3.addWidget(self.ed_langs)
        row3.addSpacing(12)
        row3.addWidget(QLabel("Exclude:"))
        self.chk_ex: Dict[str, QCheckBox] = {}
        excluded = self.settings.get("exclude") or []
        for key, label in af.EXCLUDE_TYPES.items():
            c = QCheckBox(label)
            c.setChecked(key in excluded)
            c.toggled.connect(self._refresh_queries)
            self.chk_ex[key] = c
            row3.addWidget(c)
        self.chk_ex["reviews"].setToolTip("For reviews of primary studies. Systematic reviews on the topic are still "
                                          "worth checking for their reference lists.")
        self.chk_ex["preprints"].setToolTip("Preprints are not peer reviewed; including them or not is a decision "
                                            "to report in the methods.")
        row3.addStretch(1)
        lay.addLayout(row3)

        tip = QLabel(
            "Write the query once with AND, OR, NOT, \"quoted phrases\", parentheses and truncation (child*): ALDET "
            "translates it for each database. Retracted articles are flagged in red. Each limit you use must be "
            "reported, with its reason, in the methods."
        )
        tip.setObjectName("Muted")
        tip.setTextFormat(Qt.RichText)
        tip.setWordWrap(True)
        lay.addWidget(tip)

        # --- per-database queries (as run; editable)
        self.queries_box = QFrame()
        self.queries_box.setFrameShape(QFrame.StyledPanel)
        qform = QFormLayout(self.queries_box)
        self.ed_db_query: Dict[str, QLineEdit] = {}
        for db in af.DATABASES:
            e = QLineEdit()
            e.setToolTip("Sent to the database exactly as written here and logged for PRISMA-S. Changing the query "
                         "or the limits above writes it again." + (
                             "\nOpenAlex: the value of the API's filter parameter." if db == "OpenAlex" else ""))
            self.ed_db_query[db] = e
            qform.addRow(f"{db}:", e)
        self.lbl_query_warn = QLabel("")
        self.lbl_query_warn.setObjectName("Muted")
        self.lbl_query_warn.setWordWrap(True)
        qform.addRow(self.lbl_query_warn)
        self.queries_box.setVisible(False)
        lay.addWidget(self.queries_box)
        self.ed_query.textChanged.connect(self._refresh_queries)

        # --- access settings
        self.opts = QFrame()
        self.opts.setFrameShape(QFrame.StyledPanel)
        form = QFormLayout(self.opts)
        self.ed_email = QLineEdit(self.settings.get("email", ""))
        self.ed_email.setPlaceholderText("your e-mail: Unpaywall asks for it to find more free PDFs (optional)")
        form.addRow("E-mail for Unpaywall:", self.ed_email)
        self.ed_oa_key = QLineEdit(self.settings.get("openalex_key", ""))
        self.ed_oa_key.setEchoMode(QLineEdit.Password)
        self.ed_oa_key.setPlaceholderText("optional free key from openalex.org/settings/api (more searches per day)")
        form.addRow("OpenAlex API key:", self.ed_oa_key)
        self.ed_proxy = QLineEdit(self.settings.get("proxy_prefix", ""))
        self.ed_proxy.setPlaceholderText("e.g. https://ezNN.periodicos.capes.gov.br/login?url=   (leave empty on campus)")
        self.ed_proxy.setToolTip(
            "Off campus, CAPES gives access through your institution's proxy. Log in on the CAPES portal "
            "with CAFe, open any article there and copy the start of the address up to 'login?url=' "
            "(or the part before the publisher's address). Use {url} or {doi} to place the article "
            "anywhere in the link. On the campus network leave it empty: access is by IP."
        )
        form.addRow("Institution proxy link:", self.ed_proxy)
        drow = QHBoxLayout()
        self.ed_dl = QLineEdit(self.settings.get("downloads_dir", "") or
                               QStandardPaths.writableLocation(QStandardPaths.DownloadLocation))
        b = QPushButton("Choose...")
        b.clicked.connect(self._choose_downloads)
        drow.addWidget(self.ed_dl, 1)
        drow.addWidget(b)
        form.addRow("Browser's Downloads folder:", drow)
        self.opts.setVisible(False)
        lay.addWidget(self.opts)

        # --- results
        self.lbl_summary = QLabel("")
        self.lbl_summary.setObjectName("SectionLabel")
        self.lbl_summary.setWordWrap(True)
        self.lbl_summary.setTextFormat(Qt.RichText)
        lay.addWidget(self.lbl_summary)

        self.tbl = QTableWidget(0, 8)
        self.tbl.setHorizontalHeaderLabels(["Use", "Title", "Authors", "Year", "Journal", "Found in", "Access", "Status"])
        self.tbl.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tbl.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tbl.setAlternatingRowColors(True)
        self.tbl.verticalHeader().setVisible(False)
        self.tbl.setWordWrap(False)
        self.tbl.setSortingEnabled(True)
        hh = self.tbl.horizontalHeader()
        hh.setSectionResizeMode(COL_TITLE, QHeaderView.Stretch)
        for c in (COL_USE, COL_YEAR, COL_FOUND, COL_ACCESS, COL_STATUS):
            hh.setSectionResizeMode(c, QHeaderView.ResizeToContents)
        self.tbl.setColumnWidth(COL_AUTHORS, 170)
        self.tbl.setColumnWidth(COL_JOURNAL, 170)
        self.tbl.cellDoubleClicked.connect(self._open_row_link)
        self.tbl.itemChanged.connect(lambda _i: self._update_buttons())
        self.tbl.currentCellChanged.connect(lambda r, _c, _pr, _pc: self._show_details(r))

        self.details = QTextBrowser()
        self.details.setOpenExternalLinks(True)
        self.details.setPlaceholderText("Select an article to read its abstract.")
        split = QSplitter(Qt.Vertical)
        split.addWidget(self.tbl)
        split.addWidget(self.details)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        split.setChildrenCollapsible(False)
        lay.addWidget(split, 1)

        sel = QHBoxLayout()
        for text, fn in (("Tick All", lambda: self._tick(lambda a: True)),
                         ("Tick Open Access", lambda: self._tick(lambda a: a.is_oa or bool(a.pmcid))),
                         ("Untick All", lambda: self._tick(lambda a: False))):
            b = QPushButton(text)
            b.clicked.connect(fn)
            sel.addWidget(b)
        self.ed_filter = QLineEdit()
        self.ed_filter.setPlaceholderText("Filter the list (title, abstract, authors, journal)...")
        self.ed_filter.setClearButtonEnabled(True)
        self.ed_filter.setToolTip("Only hides rows: the search and its PRISMA records are not changed. "
                                  "Tick All ticks the rows shown.")
        self.ed_filter.textChanged.connect(self._apply_filter)
        sel.addWidget(self.ed_filter, 1)
        hint = QLabel("Double-click a row to open the article's page.")
        hint.setObjectName("Muted")
        sel.addWidget(hint)
        self.btn_prisma = QPushButton("PRISMA Records...")
        self.btn_prisma.setToolTip("Every search and imported list, with the numbers of records per source and of "
                                   "full texts retrieved, for the PRISMA flow diagram.")
        self.btn_prisma.clicked.connect(self.action_prisma)
        sel.addWidget(self.btn_prisma)
        self.btn_export = QPushButton("Export List (CSV)...")
        self.btn_export.clicked.connect(self.action_export)
        sel.addWidget(self.btn_export)
        lay.addLayout(sel)

        # --- CAPES panel
        self.capes = QFrame()
        self.capes.setObjectName("Card")
        self.capes.setFrameShape(QFrame.StyledPanel)
        cl = QVBoxLayout(self.capes)
        self.lbl_capes = QLabel("")
        self.lbl_capes.setWordWrap(True)
        self.lbl_capes.setTextFormat(Qt.RichText)
        self.lbl_capes.setTextInteractionFlags(Qt.TextSelectableByMouse)
        cl.addWidget(self.lbl_capes)
        cb = QHBoxLayout()
        b_portal = QPushButton("Open CAPES Portal (log in with CAFe)")
        b_portal.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(af.CAPES_PORTAL)))
        cb.addWidget(b_portal)
        self.btn_capes_open = QPushButton("Open Article Again")
        self.btn_capes_open.clicked.connect(self._capes_open_current)
        cb.addWidget(self.btn_capes_open)
        cb.addStretch(1)
        self.btn_capes_skip = QPushButton("Skip (no access)")
        self.btn_capes_skip.clicked.connect(lambda: self._capes_next(skip=True))
        cb.addWidget(self.btn_capes_skip)
        self.btn_capes_next = QPushButton("Next Article →")
        self.btn_capes_next.setObjectName("PrimaryBtn")
        self.btn_capes_next.clicked.connect(lambda: self._capes_next(skip=False))
        cb.addWidget(self.btn_capes_next)
        self.btn_capes_stop = QPushButton("Stop")
        self.btn_capes_stop.clicked.connect(self._capes_stop)
        cb.addWidget(self.btn_capes_stop)
        cl.addLayout(cb)
        ab = QHBoxLayout()
        self.chk_auto_next = QCheckBox("Open the next article automatically")
        self.chk_auto_next.setToolTip(
            "Counts from the moment you download the article's PDF: after the seconds set here, ALDET opens "
            "the next article in your browser. Supplementary files downloaded in that time go with this article "
            "(a download still running when the time ends is waited for). You only have to download the PDFs "
            "in the browser; use Skip when you have no access.")
        self.chk_auto_next.setChecked(bool(self.settings.get("capes_auto_next", True)))
        self.chk_auto_next.toggled.connect(self._auto_toggled)
        ab.addWidget(self.chk_auto_next)
        ab.addWidget(QLabel("the PDF was downloaded, after"))
        self.sp_auto_wait = QSpinBox()
        self.sp_auto_wait.setRange(3, 300)
        self.sp_auto_wait.setSuffix(" s")
        self.sp_auto_wait.setValue(int(self.settings.get("capes_auto_wait", 15)))
        self.sp_auto_wait.setToolTip("Time to download supplementary files before the next article opens.")
        ab.addWidget(self.sp_auto_wait)
        ab.addStretch(1)
        cl.addLayout(ab)
        self.capes.setVisible(False)
        lay.addWidget(self.capes)

        # --- bottom bar
        bottom = QHBoxLayout()
        self.lbl_status = QLabel("")
        self.lbl_status.setObjectName("Muted")
        self.lbl_status.setWordWrap(True)
        bottom.addWidget(self.lbl_status, 1)
        self.btn_download = QPushButton("Download Open Access")
        self.btn_download.setObjectName("PrimaryBtn")
        self.btn_download.clicked.connect(self.action_download)
        bottom.addWidget(self.btn_download)
        self.btn_capes_start = QPushButton("Get the Rest via CAPES...")
        self.btn_capes_start.clicked.connect(self.action_capes)
        bottom.addWidget(self.btn_capes_start)
        self.btn_close = QPushButton("Close")
        self.btn_close.clicked.connect(self.close)
        bottom.addWidget(self.btn_close)
        lay.addLayout(bottom)

        self._refresh_queries()
        self._load_last_search()
        self._update_buttons()

    # ------------------------------------------------------------------ helpers
    def _fit_to_screen(self, parent: Optional[QWidget]) -> None:
        """Opens at a comfortable size that never exceeds the screen it opens on, so the
        bottom row (Download Open Access, CAPES, Close) is always visible."""
        screen = (parent.screen() if parent is not None else None) or QGuiApplication.primaryScreen()
        if screen is None:
            self.resize(1100, 680)
            return
        avail = screen.availableGeometry()
        w = min(1250, int(avail.width() * 0.94))
        h = min(780, int(avail.height() * 0.9))
        self.resize(w, h)
        self.move(avail.x() + (avail.width() - w) // 2, avail.y() + max(0, (avail.height() - h) // 2))

    def _save_settings(self) -> None:
        self.settings.update(
            email=self.ed_email.text().strip(),
            openalex_key=self.ed_oa_key.text().strip(),
            proxy_prefix=self.ed_proxy.text().strip(),
            downloads_dir=self.ed_dl.text().strip(),
            last_query=self.ed_query.text().strip(),
            databases=[db for db, c in self.chk_db.items() if c.isChecked()],
            limit=self.sp_limit.value(),
            scope=self.cb_scope.currentData(),
            year_from=self._year(self.sp_year_from),
            year_to=self._year(self.sp_year_to),
            languages=self.ed_langs.text().strip(),
            exclude=[k for k, c in self.chk_ex.items() if c.isChecked()],
            capes_auto_next=self.chk_auto_next.isChecked(),
            capes_auto_wait=self.sp_auto_wait.value(),
        )
        save_finder_settings(self.settings)

    @staticmethod
    def _year(sp: QSpinBox) -> int:
        return 0 if sp.value() <= YEAR_ANY else sp.value()

    def _filters(self) -> af.SearchFilters:
        return af.SearchFilters(
            scope=self.cb_scope.currentData() or af.SCOPE_TIAB,
            year_from=self._year(self.sp_year_from), year_to=self._year(self.sp_year_to),
            languages=af.parse_languages(self.ed_langs.text()),
            exclude=[k for k, c in self.chk_ex.items() if c.isChecked()])

    def _refresh_queries(self, *_args) -> None:
        """Writes each database's query from the main query and the limits."""
        queries = af.build_queries(self.ed_query.text(), self._filters())
        for db, e in self.ed_db_query.items():
            e.setText(queries.get(db, ""))
            e.setEnabled(self.chk_db[db].isChecked())
        warn = af.openalex_warnings(self.ed_query.text()) if self.chk_db["OpenAlex"].isChecked() else []
        langs_typed = [w for w in re.split(r"[,;\s]+", self.ed_langs.text().strip()) if w]
        if len(langs_typed) > len(self._filters().languages):
            warn.append("Some languages were not recognised: use " + ", ".join(af.LANGUAGES) + ".")
        self.lbl_query_warn.setText(" ".join(warn))
        if warn and not self.btn_queries.isChecked():
            self.btn_queries.setText("Query per Database ▾ (!)")
        else:
            self.btn_queries.setText("Query per Database ▾")

    def _choose_downloads(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Browser's Downloads folder", self.ed_dl.text())
        if d:
            self.ed_dl.setText(d)

    def _last_search_path(self) -> Path:
        return launcher.STATE_DIR / LAST_SEARCH_FILE_NAME

    def _load_last_search(self) -> None:
        try:
            d = json.loads(self._last_search_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        self.articles = [af.article_from_dict(x) for x in d.get("articles") or []]
        if d.get("query"):
            self.ed_query.setText(d["query"])
        self._summary_html = d.get("summary_html", "")
        self.lbl_summary.setText(self._summary_html)
        self._fill_table()

    def _store_last_search(self, summary_html: Optional[str] = None) -> None:
        if summary_html is not None:
            self._summary_html = summary_html
        try:
            launcher.STATE_DIR.mkdir(parents=True, exist_ok=True)
            self._last_search_path().write_text(json.dumps({
                "query": self.ed_query.text().strip(), "summary_html": self._summary_html,
                "articles": [asdict(a) for a in self.articles]}, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass

    def _status_of(self, a: af.Article) -> str:
        e = self.registry.get(a.key())
        if not e:
            return ""
        if e.get("status") in ("downloaded", "capes") and not (launcher.ARTICLES_DIR / e.get("file", "")).is_file():
            return ""  # file removed from the project since
        return STATUS_LABELS.get(e.get("status"), "")

    def _in_project(self, a: af.Article) -> bool:
        return self._status_of(a) == ST_IN_PROJECT

    def _fill_table(self) -> None:
        self.tbl.blockSignals(True)
        self.tbl.setSortingEnabled(False)
        self.tbl.setRowCount(len(self.articles))
        for r, a in enumerate(self.articles):
            use = QTableWidgetItem()
            use.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            use.setCheckState(Qt.Unchecked)
            use.setData(Qt.UserRole, a.key())
            self.tbl.setItem(r, COL_USE, use)
            authors = a.authors[0] + (" et al." if len(a.authors) > 1 else "") if a.authors else ""
            access = "Open" if (a.is_oa or a.pmcid or a.oa_pdf_url) else "Paywalled?"
            title = ("⚠ RETRACTED · " if a.retracted else "") + a.title
            vals = {COL_TITLE: title, COL_AUTHORS: authors, COL_YEAR: a.year, COL_JOURNAL: a.journal,
                    COL_FOUND: ", ".join(a.sources), COL_ACCESS: access, COL_STATUS: self._status_of(a)}
            for c, v in vals.items():
                it = QTableWidgetItem(v)
                if c == COL_TITLE:
                    it.setToolTip(f"{a.title}\n{', '.join(a.authors[:8])}\n{a.journal} {a.year}\nDOI: {a.doi or '—'}"
                                  + ("\nRetracted publication: check the retraction notice." if a.retracted else ""))
                    if a.retracted:
                        it.setForeground(QColor(COLORS[RETRACTED_COLOR]))
                self.tbl.setItem(r, c, it)
        self.tbl.setSortingEnabled(True)
        self.tbl.blockSignals(False)
        self._apply_filter()
        self._update_buttons()

    def _article_by_key(self) -> Dict[str, af.Article]:
        return {a.key(): a for a in self.articles}

    def _row_of(self, key: str) -> int:
        for r in range(self.tbl.rowCount()):
            it = self.tbl.item(r, COL_USE)
            if it and it.data(Qt.UserRole) == key:
                return r
        return -1

    def _set_row_status(self, key: str, text: str) -> None:
        r = self._row_of(key)
        if r >= 0:
            self.tbl.item(r, COL_STATUS).setText(text)

    def _ticked(self) -> List[af.Article]:
        by_key = self._article_by_key()
        out = []
        for r in range(self.tbl.rowCount()):
            it = self.tbl.item(r, COL_USE)
            if it and it.checkState() == Qt.Checked and it.data(Qt.UserRole) in by_key:
                out.append(by_key[it.data(Qt.UserRole)])
        return out

    def _tick(self, pred) -> None:
        """Ticks the rows shown whose article matches pred (never retracted ones: tick those by hand)."""
        by_key = self._article_by_key()
        self.tbl.blockSignals(True)
        for r in range(self.tbl.rowCount()):
            if self.tbl.isRowHidden(r):
                continue
            it = self.tbl.item(r, COL_USE)
            a = by_key.get(it.data(Qt.UserRole))
            ok = a and pred(a) and not self._in_project(a) and not a.retracted
            it.setCheckState(Qt.Checked if ok else Qt.Unchecked)
        self.tbl.blockSignals(False)
        self._update_buttons()

    def _busy(self) -> bool:
        return bool((self._search_thread and self._search_thread.isRunning()) or
                    (self._import_thread and self._import_thread.isRunning()) or
                    (self._dl_thread and self._dl_thread.isRunning()) or self.capes_current)

    def _update_buttons(self) -> None:
        busy = self._busy()
        todo = [a for a in self._ticked() if not self._in_project(a)]
        capes_todo = [a for a in todo if self.registry.get(a.key(), {}).get("status") in ("not_open_access", "skipped")]
        self.btn_search.setEnabled(not busy)
        self.btn_import.setEnabled(not busy)
        self.btn_download.setEnabled(not busy and bool(todo))
        self.btn_download.setText(f"Download Open Access ({len(todo)})" if todo else "Download Open Access")
        self.btn_capes_start.setEnabled(not busy and bool(capes_todo))
        self.btn_capes_start.setText(f"Get the Rest via CAPES ({len(capes_todo)})..." if capes_todo
                                     else "Get the Rest via CAPES...")
        if self._dl_thread and self._dl_thread.isRunning():
            self.btn_download.setText("Stop Download")
            self.btn_download.setEnabled(True)

    def _apply_filter(self, *_args) -> None:
        words = self.ed_filter.text().lower().split() if hasattr(self, "ed_filter") else []
        by_key = self._article_by_key()
        for r in range(self.tbl.rowCount()):
            it = self.tbl.item(r, COL_USE)
            a = by_key.get(it.data(Qt.UserRole)) if it else None
            if not words or a is None:
                self.tbl.setRowHidden(r, False)
                continue
            hay = " ".join([a.title, a.abstract, " ".join(a.authors), a.journal, a.year]).lower()
            self.tbl.setRowHidden(r, not all(w in hay for w in words))

    def _highlight(self, text: str) -> str:
        """HTML-escaped text with the query's words marked."""
        out = html.escape(text)
        pats = []
        for term in af.query_terms(self.ed_query.text()):
            stem = term.rstrip("*")
            if len(stem) < 3:
                continue
            p = re.escape(html.escape(stem)).replace(r"\ ", r"\s+")
            pats.append(r"\b" + p + (r"\w*" if term.endswith("*") else r"\b"))
        if pats:
            out = re.sub("(" + "|".join(pats) + ")",
                         fr"<span style='background:{COLORS['highlight_bg']};color:{COLORS['text_strong']};'>\1</span>", out, flags=re.IGNORECASE)
        return out

    def _show_details(self, row: int) -> None:
        it = self.tbl.item(row, COL_USE) if row >= 0 else None
        a = self._article_by_key().get(it.data(Qt.UserRole)) if it else None
        if a is None:
            self.details.clear()
            return
        links = []
        if a.doi:
            links.append(f"<a href='{html.escape(a.doi_url())}'>DOI {html.escape(a.doi)}</a>")
        if a.pmid:
            links.append(f"<a href='https://pubmed.ncbi.nlm.nih.gov/{html.escape(a.pmid)}/'>PubMed {html.escape(a.pmid)}</a>")
        if a.pmcid:
            links.append(f"<a href='https://pmc.ncbi.nlm.nih.gov/articles/{html.escape(a.pmcid)}/'>{html.escape(a.pmcid)}</a>")
        authors = ", ".join(a.authors[:12]) + (" et al." if len(a.authors) > 12 else "")
        meta = " · ".join(x for x in (a.journal, a.year, a.language) if x)
        parts = []
        if a.retracted:
            parts.append(f"<p style='color:{COLORS[RETRACTED_COLOR]};'><b>⚠ Retracted publication.</b> Read the retraction "
                         "notice before using any of its data.</p>")
        parts.append(f"<p><b>{self._highlight(a.title)}</b><br>{html.escape(authors)}<br>{html.escape(meta)}</p>")
        info = " · ".join(x for x in (
            ("Type: " + ", ".join(a.pub_types)) if a.pub_types else "", "Found in: " + ", ".join(a.sources)) if x)
        parts.append(f"<p>{html.escape(info)}<br>{' · '.join(links)}</p>")
        if a.abstract:
            parts.append("<p>" + self._highlight(a.abstract).replace("\n", "<br>") + "</p>")
        elif a.key() in self._abstract_tried:
            parts.append("<p><i>No abstract available in Europe PMC or OpenAlex: open the article's page.</i></p>")
        elif a.pmid or a.doi:
            parts.append("<p><i>Loading the abstract...</i></p>")
            self._load_abstract(a)
        else:
            parts.append("<p><i>No abstract available.</i></p>")
        self.details.setHtml("".join(parts))

    def _load_abstract(self, a: af.Article) -> None:
        if any(th.article.key() == a.key() and th.isRunning() for th in self._abstract_threads):
            return
        th = _AbstractThread(a)
        th.done.connect(self._abstract_done)
        self._abstract_threads = [x for x in self._abstract_threads if x.isRunning()] + [th]
        th.start()

    def _abstract_done(self, key: str, text: str) -> None:
        self._abstract_tried.add(key)
        a = self._article_by_key().get(key)
        if a is None:
            return
        if text:
            a.abstract = text
            self._store_last_search()
        r = self.tbl.currentRow()
        it = self.tbl.item(r, COL_USE) if r >= 0 else None
        if it and it.data(Qt.UserRole) == key:
            self._show_details(r)

    def _open_row_link(self, row: int, _col: int) -> None:
        a = self._article_by_key().get(self.tbl.item(row, COL_USE).data(Qt.UserRole))
        if a and a.landing_url():
            QDesktopServices.openUrl(QUrl(a.landing_url()))

    # ------------------------------------------------------------------ search
    def action_search(self) -> None:
        q = self.ed_query.text().strip()
        dbs = [db for db, c in self.chk_db.items() if c.isChecked()]
        if not q or not dbs or self._busy():
            if not dbs:
                QMessageBox.information(self, "Find Articles", "Tick at least one database.")
            return
        queries = {db: self.ed_db_query[db].text().strip() for db in dbs}
        if not any(queries.values()):
            QMessageBox.information(self, "Find Articles", "The query has no search words.")
            return
        self._save_settings()
        self._search_filters = self._filters()
        self._search_query = q
        self.lbl_status.setText("Searching...")
        self._search_thread = _SearchThread(queries, self.sp_limit.value(), self.ed_oa_key.text().strip())
        self._search_thread.progress.connect(self.lbl_status.setText)
        self._search_thread.done.connect(self._search_done)
        self._search_thread.start()
        self._update_buttons()

    def _search_done(self, arts, summary, err) -> None:
        self._search_thread = None
        if err is not None:
            self.lbl_status.setText(f"Search failed: {err}")
            self._update_buttons()
            return
        self.articles = arts
        parts = []
        for db, s in summary.items():
            if s["error"]:
                parts.append(f"{db}: <span style='color:{COLORS['danger']};'>failed ({s['error']})</span>")
            else:
                parts.append(f"{db}: {s['retrieved']} of {s['total']:,}")
        n_retrieved = sum(s["retrieved"] for s in summary.values())
        n_retracted = sum(1 for a in arts if a.retracted)
        summary_html = (f"<b>{len(arts)}</b> unique articles ({n_retrieved - len(arts)} duplicates removed"
                        + (f"; <span style='color:{COLORS[RETRACTED_COLOR]};'>{n_retracted} retracted</span>" if n_retracted
                           else "") + ") · " + " · ".join(parts)
                        + f" · limits: {html.escape(self._search_filters.limits_text())}")
        self.lbl_summary.setText(summary_html)
        self._abstract_tried = set()
        try:
            log = af.write_search_records(launcher.PROJECT_DIR / "Search", self._search_query, summary, arts,
                                          self._search_filters, f"ALDET {launcher.APP_VERSION_NUMBER}")
            self.lbl_status.setText(f"Search strategy saved for the methods (Search/{log.name}, PRISMA-S) and "
                                    "logged for PRISMA: see PRISMA Records.")
        except OSError as e:
            self.lbl_status.setText(f"Could not write the search log: {e}")
        self._store_last_search(summary_html)
        self._fill_table()
        if any(s["retrieved"] < s["total"] and not s["error"] for s in summary.values()):
            self.lbl_status.setText(self.lbl_status.text() + "  Only the first results of each database were "
                                    "retrieved: raise 'Max per database' or narrow the search.")

    # ------------------------------------------------------------------ import a list
    def action_import(self) -> None:
        if self._busy():
            return
        start = self.settings.get("import_dir") or str(launcher.PROJECT_DIR / "Search")
        files, _ = QFileDialog.getOpenFileNames(
            self, "Import article list (exports from the databases or Rayyan)", start,
            "Reference lists (*.ris *.bib *.csv *.tsv *.txt *.nbib *.medline);;All files (*)")
        if not files:
            return
        paths = [Path(f) for f in files]
        self.settings["import_dir"] = str(paths[0].parent)
        decisions: Dict[str, int] = {}
        for p in paths:
            try:
                for _a, d in li.read_file(p)[1]:
                    if d:
                        decisions[d] = decisions.get(d, 0) + 1
            except Exception:
                pass  # reported by the import itself
        only_included = False
        if decisions:
            n_inc = decisions.get(li.DECISION_INCLUDED, 0)
            others = ", ".join(f"{n} {d.lower()}" for d, n in decisions.items() if d != li.DECISION_INCLUDED)
            ans = QMessageBox.question(
                self, "Rayyan decisions found",
                f"The file has Rayyan screening decisions: {n_inc} included" + (f", {others}" if others else "")
                + ".\n\nImport only the included articles?\n(No = import every record, whatever the decision)",
                QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel, QMessageBox.Yes)
            if ans == QMessageBox.Cancel:
                return
            only_included = ans == QMessageBox.Yes
        add = False
        if self.articles:
            box = QMessageBox(self)
            box.setWindowTitle("Import List")
            box.setText(f"The window already lists {len(self.articles)} article(s).")
            b_add = box.addButton("Add to the List", QMessageBox.AcceptRole)
            box.addButton("Replace the List", QMessageBox.DestructiveRole)
            b_cancel = box.addButton(QMessageBox.Cancel)
            box.exec()
            if box.clickedButton() is b_cancel:
                return
            add = box.clickedButton() is b_add
        self._save_settings()
        self._import_add, self._import_only_included = add, only_included
        self.lbl_status.setText("Importing...")
        self._import_thread = _ImportThread(paths, only_included, self.ed_oa_key.text().strip())
        self._import_thread.progress.connect(self.lbl_status.setText)
        self._import_thread.done.connect(self._import_done)
        self._import_thread.start()
        self._update_buttons()

    def _import_done(self, arts, summary, err) -> None:
        self._import_thread = None
        if err is not None:
            self.lbl_status.setText(f"Import failed: {err}")
            self._update_buttons()
            return
        before = len(self.articles) if self._import_add else 0
        n_in = sum(s["imported"] for s in summary)
        self.articles = af.merge([self.articles, arts]) if self._import_add else arts
        parts = []
        for s in summary:
            if s["error"]:
                parts.append(f"{s['file']}: <span style='color:{COLORS['danger']};'>could not read ({s['error']})</span>")
            elif not s["records"]:
                parts.append(f"{s['file']}: <span style='color:{COLORS['danger']};'>no articles found ({s['format']})</span>")
            else:
                kept = f"{s['imported']} of {s['records']} (Rayyan included)" if (
                    self._import_only_included and s["decisions"]) else f"{s['records']}"
                parts.append(f"{s['file']}: {kept} · {s['source'] or s['format']}")
        n_open = sum(1 for a in self.articles if a.is_oa or a.pmcid or a.oa_pdf_url)
        added = len(self.articles) - before
        head = (f"<b>{len(self.articles)}</b> articles in the list ({added} added, " if self._import_add
                else f"<b>{len(self.articles)}</b> unique articles imported (")
        summary_html = (head + f"{n_in - added} duplicates removed; {n_open} with an open copy) · "
                        + " · ".join(parts))
        self.lbl_summary.setText(summary_html)
        self._abstract_tried = set()
        try:
            log = li.write_import_records(launcher.PROJECT_DIR / "Search", summary, self.articles,
                                          self._import_only_included)
            self.lbl_status.setText(f"Import logged for PRISMA (Search/{log.name}): see PRISMA Records. "
                                    "Ticked every article not in the project yet: click Download Open Access.")
        except OSError as e:
            self.lbl_status.setText(f"Could not write the import log: {e}")
        self._store_last_search(summary_html)
        self._fill_table()
        self._tick(lambda a: True)

    # ------------------------------------------------------------------ open access download
    def action_download(self) -> None:
        if self._dl_thread and self._dl_thread.isRunning():
            self._dl_thread.cancelled = True
            self.lbl_status.setText("Stopping after the current article...")
            return
        todo = [a for a in self._ticked() if not self._in_project(a)]
        if not todo:
            return
        self._save_settings()
        if not self.ed_email.text().strip():
            self.lbl_status.setText("Tip: add your e-mail in Access Settings so Unpaywall can find more free PDFs.")
        self._dl_counts = {"ok": 0, "no": 0, "supp": 0}
        self._dl_thread = _DownloadThread(todo, launcher.ARTICLES_DIR, self.ed_email.text().strip())
        self._dl_thread.progress.connect(self.lbl_status.setText)
        self._dl_thread.one_done.connect(self._download_one_done)
        self._dl_thread.finished_all.connect(self._download_finished)
        self._dl_thread.start()
        self._update_buttons()

    def _download_one_done(self, key: str, res: Dict[str, Any]) -> None:
        a = self._article_by_key().get(key)
        if not a:
            return
        self.registry[key] = af.registry_entry(a, res["status"], res.get("file", ""), res.get("supplements"),
                                               res.get("source", ""))
        af.save_registry(launcher.STATE_DIR, self.registry)
        if res["status"] == "downloaded":
            self.changed_files = True
            self._dl_counts["ok"] += 1
            self._dl_counts["supp"] += len(res.get("supplements") or [])
            n = len(res.get("supplements") or [])
            self._set_row_status(key, ST_IN_PROJECT + (f" + {n} suppl." if n else ""))
        else:
            self._dl_counts["no"] += 1
            self._set_row_status(key, ST_CAPES)

    def _download_finished(self) -> None:
        self._dl_thread = None
        c = self._dl_counts
        self.lbl_status.setText(
            f"Downloaded {c['ok']} article(s) with {c['supp']} supplementary file(s). "
            f"{c['no']} have no legal free copy: click 'Get the Rest via CAPES'.")
        if c["no"]:
            self._tick(lambda a: self.registry.get(a.key(), {}).get("status") == "not_open_access")
        self._update_buttons()

    # ------------------------------------------------------------------ CAPES flow
    def action_capes(self) -> None:
        queue = [a for a in self._ticked()
                 if self.registry.get(a.key(), {}).get("status") in ("not_open_access", "skipped")]
        if not queue:
            return
        self._save_settings()
        dl = Path(self.ed_dl.text().strip())
        if not dl.is_dir():
            QMessageBox.warning(self, "Get via CAPES",
                                "Set your browser's Downloads folder in Access Settings first.")
            self.btn_opts.setChecked(True)
            return
        no_link = [a for a in queue if not a.landing_url()]
        queue = [a for a in queue if a.landing_url()]
        if not queue:
            QMessageBox.information(self, "Get via CAPES", "These articles have no DOI or PubMed link to open.")
            return
        ans = QMessageBox.question(
            self, "Get the Rest via CAPES",
            f"ALDET will open {len(queue)} article(s) in your browser, one at a time.\n\n"
            "1. First, log in on the CAPES portal with CAFe (button 'Open CAPES Portal'), or be on the campus network.\n"
            "2. On each article page, download the PDF (and the supplementary files, if you want them).\n"
            "3. ALDET watches your Downloads folder and moves the files into the project:\n"
            "   the first PDF becomes the article, the next files become its supplements.\n"
            + (f"4. The next article opens by itself {self.sp_auto_wait.value()} s after you download the PDF "
               "(turn this off in the CAPES panel); 'Skip' when you have no access.\n\n"
               if self.chk_auto_next.isChecked() else
               "4. Click 'Next Article' to continue, or 'Skip' when you have no access.\n\n")
            + (f"{len(no_link)} article(s) without a DOI are left out.\n\n" if no_link else "")
            + "Start now?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes)
        if ans != QMessageBox.Yes:
            return
        self.capes_queue = queue
        self.watcher = af.DownloadWatcher(dl)
        self.capes.setVisible(True)
        self.watch_timer.start()
        self._capes_next(skip=False, first=True)

    def _capes_open_current(self) -> None:
        if self.capes_current:
            url = af.institutional_url(self.capes_current, self.ed_proxy.text().strip())
            QDesktopServices.openUrl(QUrl(url))

    def _capes_label(self) -> None:
        a = self.capes_current
        if not a:
            return
        left = len(self.capes_queue)
        if self.capes_main_file and self.auto_timer.isActive():
            nxt = "the next article opens" if self.capes_queue else "the list finishes"
            when = (f"in <b>{self._auto_left} s</b>" if self._auto_left > 0
                    else "as soon as the download in progress finishes")
            state = (f"<span style='color:{COLORS['success']};'>✔ Saved as <b>{self.capes_main_file}</b></span>. "
                     f"Download its supplementary files now if you want them: {nxt} {when}.")
        elif self.capes_main_file:
            state = (f"<span style='color:{COLORS['success']};'>✔ Saved as <b>{self.capes_main_file}</b></span>. "
                     "Download its supplementary files now if you want them (they are added automatically), "
                     "then click <b>Next Article</b>.")
        else:
            state = (f"<span style='color:{COLORS['warning']};'>Waiting for the PDF</span> in "
                     f"<i>{self.watcher.folder if self.watcher else ''}</i> ...")
        self.lbl_capes.setText(
            f"<b>Via CAPES</b> · {left} more after this one<br><b>{a.citation()}</b><br>"
            f"{a.journal} · DOI: {a.doi or '—'}<br>{state}")

    def _auto_start(self, downloaded_at: float) -> None:
        """Starts the countdown from the moment the article's PDF was downloaded."""
        self._auto_deadline = downloaded_at + self.sp_auto_wait.value()
        self._auto_update()

    def _auto_update(self) -> None:
        if self.chk_auto_next.isChecked() and self.capes_current and self.capes_main_file and self._auto_deadline:
            self._auto_left = max(0, int(round(self._auto_deadline - time.time())))
            self.auto_timer.start()
        else:
            self.auto_timer.stop()

    def _auto_toggled(self, _on: bool) -> None:
        self._auto_update()
        self._capes_label()

    def _auto_tick(self) -> None:
        self._auto_left = max(0, int(round(self._auto_deadline - time.time())))
        if self._auto_left <= 0 and not (self.watcher and self.watcher.busy()):
            self.auto_timer.stop()
            self._capes_next(skip=False)
            return
        self._capes_label()

    def _capes_next(self, skip: bool, first: bool = False) -> None:
        self.auto_timer.stop()
        self._auto_deadline = 0.0
        if self.capes_current and not first:
            key = self.capes_current.key()
            if not self.capes_main_file:
                self.registry[key] = af.registry_entry(self.capes_current, "skipped")
                self._set_row_status(key, ST_SKIPPED)
                af.save_registry(launcher.STATE_DIR, self.registry)
        self.capes_main_file = ""
        if not self.capes_queue:
            self._capes_stop(finished=True)
            return
        self.capes_current = self.capes_queue.pop(0)
        self._set_row_status(self.capes_current.key(), "Waiting for download...")
        self._capes_open_current()
        self._capes_label()
        self._update_buttons()

    def _capes_stop(self, finished: bool = False) -> None:
        if self.capes_current and not self.capes_main_file and not finished:
            self._set_row_status(self.capes_current.key(), self._status_of(self.capes_current))
        self.watch_timer.stop()
        self.auto_timer.stop()
        self.capes_current = None
        self.capes_queue = []
        self.capes_main_file = ""
        self.capes.setVisible(False)
        if finished:
            self.lbl_status.setText("CAPES list finished. Articles still marked 'Skipped' can be requested from "
                                    "the authors or the library (Export List gives their DOIs).")
        self._update_buttons()

    def _poll_downloads(self) -> None:
        if not self.watcher or not self.capes_current:
            return
        for path in self.watcher.poll():
            kind = af.file_kind(path)
            a = self.capes_current
            key = a.key()
            try:
                if kind == "pdf" and not self.capes_main_file:
                    try:
                        downloaded_at = min(time.time(), path.stat().st_mtime)
                    except OSError:
                        downloaded_at = time.time()
                    self.capes_main_file = af.move_in_main(path, launcher.ARTICLES_DIR, a)
                    self._auto_start(downloaded_at)
                    self.registry[key] = af.registry_entry(a, "capes", self.capes_main_file, [], "CAPES / institution")
                    self._set_row_status(key, ST_IN_PROJECT)
                elif kind in ("pdf", "supplement") and self.capes_main_file:
                    saved = af.move_in_supplement(path, launcher.ARTICLES_DIR, self.capes_main_file)
                    e = self.registry.setdefault(key, af.registry_entry(a, "capes", self.capes_main_file))
                    e["supplements"] = list(e.get("supplements") or []) + saved
                    self._set_row_status(key, f"{ST_IN_PROJECT} + {len(e['supplements'])} suppl.")
                else:
                    self.lbl_status.setText(f"Ignored {path.name} (not a PDF; the article's PDF is expected first).")
                    continue
            except OSError as e:
                self.lbl_status.setText(f"Could not move {path.name}: {e}")
                continue
            self.changed_files = True
            af.save_registry(launcher.STATE_DIR, self.registry)
            self.lbl_status.setText(f"Moved {path.name} into the project.")
            self._capes_label()

    # ------------------------------------------------------------------ PRISMA / export / close
    def action_prisma(self) -> None:
        from prisma_dialog import PrismaRecordsDialog
        PrismaRecordsDialog(self).exec()

    def action_export(self) -> None:
        if not self.articles:
            return
        default = str(launcher.PROJECT_DIR / "Search" / "article_list.csv")
        path, _ = QFileDialog.getSaveFileName(self, "Export article list", default, "CSV (*.csv)")
        if path:
            try:
                af.write_articles_csv(Path(path), self.articles, self.registry)
                self.lbl_status.setText(f"List saved: {path}")
            except OSError as e:
                QMessageBox.warning(self, "Export", f"Could not save the list:\n{e}")

    def closeEvent(self, ev) -> None:
        if self._dl_thread and self._dl_thread.isRunning():
            if QMessageBox.question(self, "Find Articles", "A download is running. Stop it and close?") != QMessageBox.Yes:
                ev.ignore()
                return
            self._dl_thread.cancelled = True
            self._dl_thread.wait(60000)
        if self._search_thread and self._search_thread.isRunning():
            self._search_thread.wait(60000)
        if self._import_thread and self._import_thread.isRunning():
            self._import_thread.wait(60000)
        for th in self._abstract_threads:
            if th.isRunning():
                th.wait(60000)
        self.watch_timer.stop()
        self.auto_timer.stop()
        self._save_settings()
        super().closeEvent(ev)
