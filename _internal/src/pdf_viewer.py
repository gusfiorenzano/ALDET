"""
ALDET · Document viewer of the Review Audit screen.

PDFs are drawn with PDFium (pypdfium2): continuous pages rendered lazily as they scroll into view,
zoom, page jump, and text search with every hit highlighted. Word, Excel-free text and image files
are shown as text or as a picture; anything else can be opened in the system's own viewer.
PDFium is not thread-safe, so everything runs in the GUI thread (a page renders in ~0.1 s).
"""

import re
import zipfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from PySide6.QtCore import QRectF, QTimer, Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QImage, QKeySequence, QPainter, QPixmap, QShortcut, QTextCursor, QTextDocument
from PySide6.QtWidgets import (
    QComboBox, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton, QScrollArea, QSpinBox,
    QStackedWidget, QToolButton, QVBoxLayout, QWidget,
)

try:
    import pypdfium2 as pdfium
except Exception:  # the viewer still opens files in the system viewer without it
    pdfium = None

PAGE_GAP = 12
MIN_ZOOM, MAX_ZOOM = 0.3, 4.0
HIT_COLOR = QColor(250, 204, 21, 90)       # every match
CURRENT_HIT_COLOR = QColor(249, 115, 22, 150)  # the selected match
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff"}
TEXT_EXT = {".txt", ".csv", ".md", ".tsv"}


def _docx_text(path: Path) -> str:
    """Paragraph text of a .docx (tables included, one row per line)."""
    with zipfile.ZipFile(path) as z:
        xml = z.read("word/document.xml").decode("utf-8", errors="replace")
    xml = re.sub(r"</w:p>", "\n", xml)
    xml = re.sub(r"</w:tc>", "\t", xml)
    xml = re.sub(r"<w:tab/>", "\t", xml)
    txt = re.sub(r"<[^>]+>", "", xml)
    for a, b in (("&lt;", "<"), ("&gt;", ">"), ("&quot;", '"'), ("&apos;", "'"), ("&amp;", "&")):
        txt = txt.replace(a, b)
    return re.sub(r"\n{3,}", "\n\n", txt).strip()


class _PdfPages(QWidget):
    """The stack of pages of one PDF, painted from a cache of rendered pixmaps."""

    def __init__(self, viewer: "DocumentViewer") -> None:
        super().__init__()
        self.viewer = viewer
        self.setAttribute(Qt.WA_OpaquePaintEvent, False)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt override
        v = self.viewer
        p = QPainter(self)
        p.fillRect(event.rect(), QColor("#1E293B"))
        if v.doc is None:
            return
        for i, (x, y, w, h) in enumerate(v.page_rects()):
            r = QRectF(x, y, w, h)
            if not r.intersects(QRectF(event.rect())):
                continue
            pix = v.pixmap(i)
            if pix is None:
                p.fillRect(r, QColor("white"))
            else:
                p.drawPixmap(int(x), int(y), pix)
            for k, (pg, rects) in enumerate(v.hits):
                if pg != i:
                    continue
                color = CURRENT_HIT_COLOR if k == v.hit_index else HIT_COLOR
                for (l, b, rr, t) in rects:
                    ph = v.page_sizes[i][1]
                    p.fillRect(QRectF(x + l * v.zoom, y + (ph - t) * v.zoom, (rr - l) * v.zoom, (t - b) * v.zoom), color)
        p.end()


class DocumentViewer(QWidget):
    """Shows one of a row's files (main article or a supplement), chosen in its own drop-down."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.files: List[Path] = []
        self.doc = None
        self.page_sizes: List[Tuple[float, float]] = []
        self.zoom = 1.0
        self.fit_width = True
        self._cache: Dict[int, QPixmap] = {}
        self.hits: List[Tuple[int, List[Tuple[float, float, float, float]]]] = []
        self.hit_index = -1
        self._last_query = ""

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)

        top = QHBoxLayout()
        top.setSpacing(6)
        self.cmb_file = QComboBox()
        self.cmb_file.setToolTip("The row's main article and its supplements.")
        self.cmb_file.currentIndexChanged.connect(self._on_file_changed)
        self.btn_external = QPushButton("Open Outside")
        self.btn_external.setToolTip("Open this file in your computer's own viewer.")
        self.btn_external.clicked.connect(self._open_external)
        top.addWidget(QLabel("File:"))
        top.addWidget(self.cmb_file, 1)
        top.addWidget(self.btn_external)
        lay.addLayout(top)

        bar = QHBoxLayout()
        bar.setSpacing(4)
        self.inp_find = QLineEdit()
        self.inp_find.setPlaceholderText("Search in this file (Enter = next match)")
        self.inp_find.setClearButtonEnabled(True)
        self.inp_find.returnPressed.connect(self.find_next)
        self.btn_prev_hit = QToolButton()
        self.btn_prev_hit.setText("▲")
        self.btn_prev_hit.setToolTip("Previous match (Shift+Enter)")
        self.btn_prev_hit.clicked.connect(self.find_prev)
        self.btn_next_hit = QToolButton()
        self.btn_next_hit.setText("▼")
        self.btn_next_hit.setToolTip("Next match (Enter)")
        self.btn_next_hit.clicked.connect(self.find_next)
        self.lbl_hits = QLabel("")
        self.lbl_hits.setMinimumWidth(80)
        self.spn_page = QSpinBox()
        self.spn_page.setMinimum(1)
        self.spn_page.setToolTip("Go to page")
        self.spn_page.editingFinished.connect(lambda: self.go_to_page(self.spn_page.value() - 1))
        self.lbl_pages = QLabel("/ 0")
        b_out = QToolButton()
        b_out.setText("−")
        b_out.setToolTip("Zoom out")
        b_out.clicked.connect(lambda: self.set_zoom(self.zoom / 1.2))
        b_in = QToolButton()
        b_in.setText("+")
        b_in.setToolTip("Zoom in")
        b_in.clicked.connect(lambda: self.set_zoom(self.zoom * 1.2))
        b_fit = QToolButton()
        b_fit.setText("Fit")
        b_fit.setToolTip("Fit the page width")
        b_fit.clicked.connect(self.fit_to_width)
        bar.addWidget(self.inp_find, 1)
        bar.addWidget(self.btn_prev_hit)
        bar.addWidget(self.btn_next_hit)
        bar.addWidget(self.lbl_hits)
        bar.addSpacing(8)
        bar.addWidget(QLabel("Page"))
        bar.addWidget(self.spn_page)
        bar.addWidget(self.lbl_pages)
        bar.addSpacing(8)
        bar.addWidget(b_out)
        bar.addWidget(b_in)
        bar.addWidget(b_fit)
        lay.addLayout(bar)
        QShortcut(QKeySequence("Shift+Return"), self.inp_find).activated.connect(self.find_prev)

        self.stack = QStackedWidget()
        self.pages = _PdfPages(self)
        self.scroll = QScrollArea()
        self.scroll.setWidget(self.pages)
        self.scroll.setWidgetResizable(False)
        self.scroll.setAlignment(Qt.AlignHCenter)
        self.scroll.verticalScrollBar().valueChanged.connect(self._on_scrolled)
        self.text_view = QPlainTextEdit()
        self.text_view.setReadOnly(True)
        self.image_view = QLabel()
        self.image_view.setAlignment(Qt.AlignCenter)
        img_scroll = QScrollArea()
        img_scroll.setWidget(self.image_view)
        img_scroll.setWidgetResizable(True)
        self.message = QLabel("")
        self.message.setAlignment(Qt.AlignCenter)
        self.message.setWordWrap(True)
        self.message.setTextFormat(Qt.RichText)
        for w in (self.scroll, self.text_view, img_scroll, self.message):
            self.stack.addWidget(w)
        lay.addWidget(self.stack, 1)
        self._resize_timer = QTimer(self)
        self._resize_timer.setSingleShot(True)
        self._resize_timer.timeout.connect(self._refit)
        self._show_message("Select an Audit row to see its article here.")

    # ------------------------------------------------------------------ files
    def set_files(self, files: List[Path], missing_hint: str = "") -> None:
        self.files = list(files)
        self.cmb_file.blockSignals(True)
        self.cmb_file.clear()
        for i, f in enumerate(self.files):
            self.cmb_file.addItem(("Main article: " if i == 0 else f"Supplement {i}: ") + f.name, str(f))
        self.cmb_file.blockSignals(False)
        self.cmb_file.setEnabled(len(self.files) > 1)
        self.btn_external.setEnabled(bool(self.files))
        if self.files:
            self._on_file_changed(0)
        else:
            self._close_doc()
            self._show_message(missing_hint or "No file of this row was found in Articles/.")

    def current_file(self) -> Optional[Path]:
        d = self.cmb_file.currentData()
        return Path(d) if d else None

    def _on_file_changed(self, _idx: int) -> None:
        path = self.current_file()
        self._close_doc()
        if path is None:
            return
        ext = path.suffix.lower()
        try:
            if ext == ".pdf":
                if pdfium is None:
                    self._show_message(
                        "The built-in PDF viewer needs the <b>pypdfium2</b> package.<br>Install it in the "
                        "<b>Requirements</b> step, or click <b>Open Outside</b>."
                    )
                    return
                self._open_pdf(path)
            elif ext in IMAGE_EXT:
                pix = QPixmap(str(path))
                self.image_view.setPixmap(pix)
                self.stack.setCurrentIndex(2)
                self._set_search_enabled(False)
            elif ext == ".docx":
                self._show_text(_docx_text(path))
            elif ext in TEXT_EXT:
                self._show_text(path.read_text(encoding="utf-8", errors="replace"))
            else:
                self._show_message(f"<b>{path.name}</b> cannot be shown here. Click <b>Open Outside</b>.")
        except Exception as e:
            self._show_message(f"Could not open <b>{path.name}</b>: {e}<br>Click <b>Open Outside</b>.")

    def _open_external(self) -> None:
        path = self.current_file()
        if path is not None:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def _show_message(self, html: str) -> None:
        self.message.setText(html)
        self.stack.setCurrentIndex(3)
        self._set_search_enabled(False)
        self.lbl_pages.setText("/ 0")

    def _show_text(self, text: str) -> None:
        self.text_view.setPlainText(text)
        self.stack.setCurrentIndex(1)
        self._set_search_enabled(True)
        self.spn_page.setEnabled(False)
        self.lbl_pages.setText("")

    def _set_search_enabled(self, on: bool) -> None:
        for w in (self.inp_find, self.btn_prev_hit, self.btn_next_hit):
            w.setEnabled(on)
        self.spn_page.setEnabled(on and self.doc is not None)
        self.lbl_hits.setText("")

    # ------------------------------------------------------------------ PDF
    def _close_doc(self) -> None:
        self._cache.clear()
        self.hits, self.hit_index, self._last_query = [], -1, ""
        self.lbl_hits.setText("")
        if self.doc is not None:
            try:
                self.doc.close()
            except Exception:
                pass
        self.doc = None
        self.page_sizes = []

    def _open_pdf(self, path: Path) -> None:
        self.doc = pdfium.PdfDocument(str(path))
        self.page_sizes = [self.doc.get_page_size(i) for i in range(len(self.doc))]
        self.spn_page.setMaximum(max(1, len(self.page_sizes)))
        self.spn_page.setValue(1)
        self.lbl_pages.setText(f"/ {len(self.page_sizes)}")
        self.stack.setCurrentIndex(0)
        self._set_search_enabled(True)
        if self.fit_width:
            self._refit()
            QTimer.singleShot(0, self._refit)  # again once the window has its final size
        else:
            self._layout_pages()
        self.scroll.verticalScrollBar().setValue(0)
        if self.inp_find.text().strip():
            self.find_next()

    def page_rects(self) -> List[Tuple[float, float, float, float]]:
        out, y = [], PAGE_GAP
        width = self.pages.width()
        for (w, h) in self.page_sizes:
            pw, ph = w * self.zoom, h * self.zoom
            out.append(((width - pw) / 2, y, pw, ph))
            y += ph + PAGE_GAP
        return out

    def _layout_pages(self) -> None:
        if not self.page_sizes:
            return
        max_w = max(w for w, _ in self.page_sizes) * self.zoom
        total_h = sum(h * self.zoom + PAGE_GAP for _, h in self.page_sizes) + PAGE_GAP
        self.pages.resize(int(max(max_w + 2 * PAGE_GAP, self.scroll.viewport().width())), int(total_h))
        self.pages.update()

    def pixmap(self, i: int) -> Optional[QPixmap]:
        if i in self._cache:
            return self._cache[i]
        if self.doc is None:
            return None
        page = self.doc[i]
        try:
            bm = page.render(scale=self.zoom, rev_byteorder=True, prefer_bgrx=True)
            fmt = QImage.Format_RGBX8888 if bm.n_channels == 4 else QImage.Format_RGB888
            img = QImage(bytes(bm.buffer), bm.width, bm.height, bm.stride, fmt).copy()
            bm.close()
        finally:
            page.close()
        pix = QPixmap.fromImage(img)
        self._cache[i] = pix
        # Keep only the pages around the one just drawn: long PDFs stay light in memory.
        for k in [k for k in self._cache if abs(k - i) > 6]:
            del self._cache[k]
        return pix

    def set_zoom(self, z: float, keep_fit: bool = False) -> None:
        z = max(MIN_ZOOM, min(MAX_ZOOM, z))
        if self.doc is None or abs(z - self.zoom) < 1e-3:
            self.zoom = z
            return
        cur = self.current_page()
        self.fit_width = keep_fit
        self.zoom = z
        self._cache.clear()
        self._layout_pages()
        self.go_to_page(cur)

    def fit_to_width(self) -> None:
        self.fit_width = True
        self._refit()

    def _refit(self) -> None:
        if self.doc is None or not self.page_sizes:
            return
        avail = self.scroll.viewport().width() - 2 * PAGE_GAP
        widest = max(w for w, _ in self.page_sizes)
        if avail > 50:
            self.set_zoom(avail / widest, keep_fit=True)
        self._layout_pages()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt override
        super().resizeEvent(event)
        if self.fit_width and self.doc is not None:
            self._resize_timer.start(120)

    def current_page(self) -> int:
        top = self.scroll.verticalScrollBar().value() + self.scroll.viewport().height() // 3
        for i, (_, y, _, h) in enumerate(self.page_rects()):
            if y + h + PAGE_GAP > top:
                return i
        return max(0, len(self.page_sizes) - 1)

    def go_to_page(self, i: int, y_in_page: float = 0.0) -> None:
        rects = self.page_rects()
        if not rects:
            return
        i = max(0, min(i, len(rects) - 1))
        self.scroll.verticalScrollBar().setValue(int(rects[i][1] + y_in_page - PAGE_GAP))

    def _on_scrolled(self, _v: int) -> None:
        if self.doc is not None:
            self.spn_page.blockSignals(True)
            self.spn_page.setValue(self.current_page() + 1)
            self.spn_page.blockSignals(False)

    # ------------------------------------------------------------------ search
    def _search_pdf(self, query: str) -> None:
        self.hits = []
        for i in range(len(self.page_sizes)):
            page = self.doc[i]
            tp = page.get_textpage()
            try:
                searcher = tp.search(query, match_case=False)
                while True:
                    m = searcher.get_next()
                    if not m:
                        break
                    start, count = m
                    n = tp.count_rects(start, count)
                    self.hits.append((i, [tp.get_rect(k) for k in range(n)]))
            finally:
                tp.close()
                page.close()

    def _step(self, forward: bool) -> None:
        query = self.inp_find.text().strip()
        if not query:
            self.hits, self.hit_index = [], -1
            self.lbl_hits.setText("")
            self.pages.update()
            return
        if self.stack.currentIndex() == 1:  # text view
            def _find() -> bool:
                return self.text_view.find(query) if forward else self.text_view.find(query, QTextDocument.FindBackward)
            if not _find():  # wrap around
                cur = self.text_view.textCursor()
                cur.movePosition(QTextCursor.Start if forward else QTextCursor.End)
                self.text_view.setTextCursor(cur)
                found = _find()
                self.lbl_hits.setText("" if found else "No match")
            else:
                self.lbl_hits.setText("")
            return
        if self.doc is None:
            return
        if query != self._last_query:
            self._last_query = query
            self._search_pdf(query)
            # Start from the page on screen, so the first hit is the nearest one.
            here = self.current_page()
            after = [k for k, (pg, _) in enumerate(self.hits) if pg >= here]
            first = after[0] if after else 0
            self.hit_index = first - 1 if forward else first
        if not self.hits:
            self.hit_index = -1
            self.lbl_hits.setText("No match")
            self.pages.update()
            return
        self.hit_index = (self.hit_index + (1 if forward else -1)) % len(self.hits)
        pg, rects = self.hits[self.hit_index]
        top = max(t for (_, _, _, t) in rects)
        y = (self.page_sizes[pg][1] - top) * self.zoom - self.scroll.viewport().height() / 3
        self.go_to_page(pg, max(0.0, y))
        self.lbl_hits.setText(f"{self.hit_index + 1} of {len(self.hits)}")
        self.pages.update()

    def find_next(self) -> None:
        self._step(True)

    def find_prev(self) -> None:
        self._step(False)
