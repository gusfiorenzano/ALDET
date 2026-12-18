"""
ALDET · Document viewer of the Review Audit screen.

PDFs are drawn with PDFium (pypdfium2): continuous pages, text that can be selected and copied,
zoom (buttons, Ctrl+wheel, pinch), page jump, and text search with every hit highlighted.
Pages render one at a time between events, so scrolling and zooming never wait for a render: a page
not rendered yet shows its last picture scaled (or a blank page) until its turn comes.
Word, Excel and other office supplements are converted once to PDF with LibreOffice (if installed) so
they keep their layout; without it, Word and Excel files are shown as formatted text and tables.
PDFium is not thread-safe, so every PDFium call runs in the GUI thread.
"""

import hashlib
import html
import os
import re
import shutil
import sys
import tempfile
import zipfile
import xml.etree.ElementTree as ET
from collections import OrderedDict
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from PySide6.QtCore import QEvent, QPoint, QPointF, QProcess, QRectF, QTimer, Qt, QUrl, Signal
from PySide6.QtGui import (
    QAction, QColor, QDesktopServices, QGuiApplication, QImage, QKeySequence, QPainter, QPixmap, QShortcut,
    QTextCursor, QTextDocument,
)
from PySide6.QtWidgets import (
    QComboBox, QHBoxLayout, QLabel, QLineEdit, QMenu, QScrollArea, QSpinBox, QStackedWidget, QTextBrowser,
    QToolButton, QVBoxLayout, QWidget,
)
from gui.theme import COLORS

try:
    import pypdfium2 as pdfium
except Exception:  # the viewer still opens files in the system viewer without it
    pdfium = None

PAGE_GAP = 12
MIN_ZOOM, MAX_ZOOM = 0.3, 5.0
MAX_PAGE_PIXELS = 16_000_000                   # a page picture larger than this is drawn scaled up
KEEP_PAGES_AROUND = 5                          # rendered pages kept in memory around the one on screen
ZOOM_RENDER_DELAY_MS = 160                     # wait for the wheel to stop before rendering a new zoom
HIT_COLOR = QColor(250, 204, 21, 90)           # every match
CURRENT_HIT_COLOR = QColor(249, 115, 22, 150)  # the selected match
SELECTION_COLOR = QColor(59, 130, 246, 90)
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff"}
TEXT_EXT = {".txt", ".csv", ".md", ".tsv"}
OFFICE_EXT = {".doc", ".docx", ".odt", ".rtf", ".xls", ".xlsx", ".ods", ".ppt", ".pptx", ".odp"}
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


# ---------------------------------------------------------------------- office files
def find_libreoffice() -> Optional[str]:
    for name in ("soffice", "libreoffice"):
        found = shutil.which(name)
        if found:
            return found
    for base in (os.environ.get("ProgramFiles", ""), os.environ.get("ProgramFiles(x86)", "")):
        if base:
            cand = Path(base) / "LibreOffice" / "program" / "soffice.exe"
            if cand.exists():
                return str(cand)
    if sys.platform == "darwin":
        cand = Path("/Applications/LibreOffice.app/Contents/MacOS/soffice")
        if cand.exists():
            return str(cand)
    return None


def _docx_html(path: Path) -> str:
    """A .docx as simple HTML: headings, bold/italic/superscript runs and tables (merged cells kept)."""
    with zipfile.ZipFile(path) as z:
        root = ET.fromstring(z.read("word/document.xml"))
    body = root.find(f"{_W}body")

    def runs(p: ET.Element) -> str:
        out = []
        for r in p.iter(f"{_W}r"):
            pieces = []
            for t in r:
                if t.tag == f"{_W}t":
                    pieces.append(html.escape(t.text or ""))
                elif t.tag == f"{_W}tab":
                    pieces.append("&nbsp;&nbsp;&nbsp;&nbsp;")
                elif t.tag == f"{_W}br":
                    pieces.append("<br>")
            txt = "".join(pieces)
            if not txt:
                continue
            rpr = r.find(f"{_W}rPr")
            if rpr is not None:
                va = rpr.find(f"{_W}vertAlign")
                if va is not None and va.get(f"{_W}val") in ("superscript", "subscript"):
                    tag = "sup" if va.get(f"{_W}val") == "superscript" else "sub"
                    txt = f"<{tag}>{txt}</{tag}>"
                for flag in ("b", "i"):
                    el = rpr.find(f"{_W}{flag}")
                    if el is not None and el.get(f"{_W}val") not in ("0", "false"):
                        txt = f"<{flag}>{txt}</{flag}>"
            out.append(txt)
        return "".join(out)

    def para(p: ET.Element) -> str:
        style = p.find(f"{_W}pPr/{_W}pStyle")
        name = (style.get(f"{_W}val") or "").lower() if style is not None else ""
        content = runs(p)
        if not content:
            return ""
        if name.startswith("heading") or name == "title":
            return f"<h3>{content}</h3>"
        return f"<p>{content}</p>"

    def table(t: ET.Element) -> str:
        rows = []
        for tr in t.findall(f"{_W}tr"):
            cells = []
            for tc in tr.findall(f"{_W}tc"):
                span = tc.find(f"{_W}tcPr/{_W}gridSpan")
                colspan = f" colspan='{span.get(f'{_W}val')}'" if span is not None else ""
                inner = "<br>".join(x for x in (runs(p) for p in tc.iter(f"{_W}p")) if x)
                cells.append(f"<td{colspan}>{inner}</td>")
            rows.append("<tr>" + "".join(cells) + "</tr>")
        return "<table border='1' cellspacing='0' cellpadding='4'>" + "".join(rows) + "</table><br>"

    parts = []
    for el in (body if body is not None else []):
        if el.tag == f"{_W}p":
            parts.append(para(el))
        elif el.tag == f"{_W}tbl":
            parts.append(table(el))
    return "".join(parts)


def _xlsx_html(path: Path, max_rows: int = 3000, max_cols: int = 80) -> str:
    """Each sheet of a workbook as an HTML table (values, not formulas)."""
    import openpyxl
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        parts = []
        for ws in wb.worksheets:
            rows = []
            for k, row in enumerate(ws.iter_rows(values_only=True, max_col=max_cols)):
                if k >= max_rows:
                    rows.append(f"<tr><td colspan='{max_cols}'><i>… more rows: click ↗ to open the file</i></td></tr>")
                    break
                if all(v is None for v in row):
                    continue
                rows.append("<tr>" + "".join(f"<td>{'' if v is None else html.escape(str(v))}</td>" for v in row) + "</tr>")
            parts.append(f"<h3>{html.escape(ws.title)}</h3><table border='1' cellspacing='0' cellpadding='3'>"
                         + "".join(rows) + "</table>")
        return "".join(parts)
    finally:
        wb.close()


def _clean_pdf_text(t: str) -> str:
    """PDFium text as a person would paste it: plain line breaks, no soft hyphens."""
    t = t.replace("\r\n", "\n").replace("\r", "\n").replace("\x02", "").replace("￾", "")
    return re.sub(r"-\n(?=[a-z])", "", t)


# ---------------------------------------------------------------------- PDF pages
class _PdfPages(QWidget):
    """The stack of pages of one PDF: painting, selection with the mouse, context menu."""

    def __init__(self, viewer: "DocumentViewer") -> None:
        super().__init__()
        self.viewer = viewer
        self.setCursor(Qt.IBeamCursor)
        self.setFocusPolicy(Qt.ClickFocus)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt override
        v = self.viewer
        p = QPainter(self)
        area = QRectF(event.rect())
        p.fillRect(event.rect(), QColor(COLORS["raised"]))
        if v.doc is None:
            p.end()
            return
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        sel = v.selection_rects()
        for i, (x, y, w, h) in enumerate(v.page_rects()):
            r = QRectF(x, y, w, h)
            if not r.intersects(area):
                continue
            pix, fresh = v.cached_pixmap(i)
            if pix is None:
                p.fillRect(r, QColor("white"))
            else:
                p.drawPixmap(r, pix, QRectF(pix.rect()))
            if not fresh:
                v.want_render(i)
            ph = v.page_sizes[i][1]

            def box(rect: Tuple[float, float, float, float], x=x, y=y, ph=ph) -> QRectF:
                l, b, rr, t = rect
                return QRectF(x + l * v.zoom, y + (ph - t) * v.zoom, (rr - l) * v.zoom, (t - b) * v.zoom)

            for k, (pg, rects) in enumerate(v.hits):
                if pg == i:
                    color = CURRENT_HIT_COLOR if k == v.hit_index else HIT_COLOR
                    for rect in rects:
                        p.fillRect(box(rect), color)
            for rect in sel.get(i, []):
                p.fillRect(box(rect), SELECTION_COLOR)
        p.end()

    def mousePressEvent(self, e) -> None:  # noqa: N802 - Qt override
        if e.button() == Qt.LeftButton:
            self.viewer.selection_press(e.position())
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e) -> None:  # noqa: N802 - Qt override
        if e.buttons() & Qt.LeftButton:
            self.viewer.selection_drag(e.position())
            self.viewer.scroll.ensureVisible(int(e.position().x()), int(e.position().y()), 0, 24)

    def mouseDoubleClickEvent(self, e) -> None:  # noqa: N802 - Qt override
        if e.button() == Qt.LeftButton:
            self.viewer.select_word(e.position())

    def contextMenuEvent(self, e) -> None:  # noqa: N802 - Qt override
        self.viewer.show_context_menu(self.mapToGlobal(e.pos()))


class DocumentViewer(QWidget):
    """Shows one of a row's files (main article or a supplement), chosen in its own drop-down."""

    text_picked = Signal(str)  # "Use as Value": the selected text, for the dialog to put in a cell

    def __init__(self, parent: Optional[QWidget] = None, cache_dir: Optional[Path] = None) -> None:
        super().__init__(parent)
        self.files: List[Path] = []
        self.cache_dir = Path(cache_dir) if cache_dir else Path(tempfile.gettempdir()) / "aldet_viewer"
        self.doc = None
        self.page_sizes: List[Tuple[float, float]] = []
        self.zoom = 1.0
        self.fit_width = True
        self._cache: Dict[int, Tuple[float, QPixmap]] = {}
        self._queue: set = set()
        self._text: "OrderedDict[int, tuple]" = OrderedDict()
        self.hits: List[Tuple[int, List[Tuple[float, float, float, float]]]] = []
        self.hit_index = -1
        self._last_query = ""
        self._sel: Optional[Tuple[Tuple[int, int], Tuple[int, int]]] = None  # (anchor, end) as (page, char)
        self._sel_ranged = False   # False while the mouse has not left the first character
        self._sel_rects: Optional[Dict[int, list]] = None
        self._pending: Optional[Tuple[Optional[int], List[str]]] = None  # (page, queries) once a file opens
        self._convert: Optional[QProcess] = None
        self.can_pick_text = False

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)

        bar = QHBoxLayout()
        bar.setSpacing(4)
        self.cmb_file = QComboBox()
        self.cmb_file.setToolTip("The row's main article and its supplements.")
        self.cmb_file.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.cmb_file.setMinimumContentsLength(12)
        self.cmb_file.currentIndexChanged.connect(self._on_file_changed)
        self.inp_find = QLineEdit()
        self.inp_find.setPlaceholderText("Search (Enter = next)")
        self.inp_find.setClearButtonEnabled(True)
        self.inp_find.returnPressed.connect(self.find_next)
        self.inp_find.installEventFilter(self)
        self.btn_prev_hit = self._tool("▲", "Previous match (Shift+Enter)", self.find_prev)
        self.btn_next_hit = self._tool("▼", "Next match (Enter)", self.find_next)
        self.lbl_hits = QLabel("")
        self.lbl_hits.setMinimumWidth(56)
        self.spn_page = QSpinBox()
        self.spn_page.setMinimum(1)
        self.spn_page.setButtonSymbols(QSpinBox.NoButtons)
        self.spn_page.setToolTip("Go to page")
        self.spn_page.editingFinished.connect(lambda: self.go_to_page(self.spn_page.value() - 1))
        self.lbl_pages = QLabel("/ 0")
        self.btn_zoom_out = self._tool("−", "Zoom out (Ctrl+wheel, Ctrl+−)", lambda: self.zoom_by(1 / 1.2))
        self.lbl_zoom = QLabel("")
        self.lbl_zoom.setMinimumWidth(40)
        self.lbl_zoom.setAlignment(Qt.AlignCenter)
        self.btn_zoom_in = self._tool("+", "Zoom in (Ctrl+wheel, Ctrl++)", lambda: self.zoom_by(1.2))
        self.btn_fit = self._tool("Fit", "Fit the page width (Ctrl+0)", self.fit_to_width)
        self.btn_external = self._tool("↗", "Open this file in your computer's own viewer", self._open_external)
        bar.addWidget(self.cmb_file, 2)
        bar.addWidget(self.inp_find, 3)
        for w in (self.btn_prev_hit, self.btn_next_hit, self.lbl_hits, self.spn_page, self.lbl_pages):
            bar.addWidget(w)
        bar.addSpacing(6)
        for w in (self.btn_zoom_out, self.lbl_zoom, self.btn_zoom_in, self.btn_fit, self.btn_external):
            bar.addWidget(w)
        lay.addLayout(bar)
        QShortcut(QKeySequence("Shift+Return"), self.inp_find).activated.connect(self.find_prev)
        for keys, fn in (("Ctrl+C", self.copy_selection), ("Ctrl+=", lambda: self.zoom_by(1.2)),
                         ("Ctrl++", lambda: self.zoom_by(1.2)), ("Ctrl+-", lambda: self.zoom_by(1 / 1.2)),
                         ("Ctrl+0", self.fit_to_width)):
            sc = QShortcut(QKeySequence(keys), self)
            sc.setContext(Qt.WidgetWithChildrenShortcut)
            sc.activated.connect(fn)

        self.stack = QStackedWidget()
        self.pages = _PdfPages(self)
        self.scroll = QScrollArea()
        self.scroll.setWidget(self.pages)
        self.scroll.setWidgetResizable(False)
        self.scroll.setAlignment(Qt.AlignHCenter)
        self.scroll.verticalScrollBar().valueChanged.connect(self._on_scrolled)
        self._vp = self.scroll.viewport()
        self._vp.installEventFilter(self)
        self.text_view = QTextBrowser()
        self.text_view.setOpenLinks(False)
        self.text_view.setStyleSheet("QTextBrowser { background: white; color: #30302E; }")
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
        self._render_timer = QTimer(self)
        self._render_timer.setSingleShot(True)
        self._render_timer.timeout.connect(self._render_next)
        self._show_message("Select an Audit row to see its article here.")

    def _tool(self, text: str, tip: str, fn) -> QToolButton:
        b = QToolButton()
        b.setText(text)
        b.setToolTip(tip)
        b.setAutoRaise(True)
        b.clicked.connect(fn)
        return b

    # ------------------------------------------------------------------ files
    def set_files(self, files: List[Path], missing_hint: str = "", labels: Optional[List[str]] = None) -> None:
        self.files = list(files)
        self._pending = None
        self.cmb_file.blockSignals(True)
        self.cmb_file.clear()
        for i, f in enumerate(self.files):
            label = labels[i] if labels and i < len(labels) else ("Article" if i == 0 else f"Supplement {i}")
            self.cmb_file.addItem(f"{label}: {f.name}", str(f))
        self.cmb_file.blockSignals(False)
        self.cmb_file.setEnabled(len(self.files) > 1)
        self.btn_external.setEnabled(bool(self.files))
        if self.files:
            self._on_file_changed(0)
        else:
            self._stop_conversion()
            self._close_doc()
            self._show_message(missing_hint or "No file of this row was found in Articles/.")

    def current_file(self) -> Optional[Path]:
        d = self.cmb_file.currentData()
        return Path(d) if d else None

    def show_location(self, file_index: int, page: Optional[int], queries: List[str]) -> None:
        """Opens one of the files at a page (1-based, may be None) and highlights the first query found."""
        self._pending = (page, [q for q in queries if q and q.strip()])
        if 0 <= file_index < self.cmb_file.count() and file_index != self.cmb_file.currentIndex():
            self.cmb_file.setCurrentIndex(file_index)  # opens it; the pending search runs once it is open
        elif self.stack.currentIndex() in (0, 1):
            self._apply_pending()

    def _apply_pending(self) -> None:
        if self._pending is None:
            return
        page, queries = self._pending
        self._pending = None
        if self.doc is not None and page:
            self.go_to_page(page - 1)
        elif self.stack.currentIndex() == 1:
            self.text_view.moveCursor(QTextCursor.Start)
        for q in queries:
            self.inp_find.setText(q[:120])
            self._last_query = ""
            if self._step(True, report=False):
                return
        if queries:
            self.lbl_hits.setText("No match")

    def _stop_conversion(self) -> None:
        if self._convert is not None:
            proc, self._convert = self._convert, None
            proc.kill()

    def _on_file_changed(self, _idx: int) -> None:
        path = self.current_file()
        self._stop_conversion()
        self._close_doc()
        if path is None:
            return
        ext = path.suffix.lower()
        try:
            if ext == ".pdf":
                self._open_pdf_or_message(path)
            elif ext in IMAGE_EXT:
                self.image_view.setPixmap(QPixmap(str(path)))
                self.stack.setCurrentIndex(2)
                self._set_search_enabled(False)
                self._set_zoom_enabled(False)
            elif ext in OFFICE_EXT:
                cached = self._converted_pdf(path)
                if cached.is_file() and pdfium is not None:
                    self._open_pdf_or_message(cached)
                elif pdfium is not None and find_libreoffice():
                    self._start_conversion(path, cached)
                else:
                    self._show_office_fallback(path)
            elif ext in TEXT_EXT:
                self._show_text(path.read_text(encoding="utf-8", errors="replace"))
            else:
                self._show_message(f"<b>{html.escape(path.name)}</b> cannot be shown here. Click <b>↗</b> to open it.")
        except Exception as e:
            self._show_message(f"Could not open <b>{html.escape(path.name)}</b>: {html.escape(str(e))}<br>"
                               "Click <b>↗</b> to open it in your own viewer.")

    def _open_pdf_or_message(self, path: Path) -> None:
        if pdfium is None:
            self._show_message("The built-in PDF viewer needs the <b>pypdfium2</b> package.<br>Install it in the "
                               "<b>Requirements</b> step, or click <b>↗</b> to open the file outside.")
            return
        self._open_pdf(path)
        self._apply_pending()

    def _converted_pdf(self, path: Path) -> Path:
        st = path.stat()
        key = hashlib.sha1(f"{path.resolve()}|{st.st_size}|{int(st.st_mtime)}".encode("utf-8", "replace")).hexdigest()[:20]
        return self.cache_dir / f"{key}.pdf"

    def _start_conversion(self, src: Path, target: Path) -> None:
        """Converts an office file to PDF with LibreOffice in its own process (once; then cached)."""
        self._show_message(f"Preparing <b>{html.escape(src.name)}</b> with its original layout…<br>"
                           f"<span style='color:{COLORS['text_muted']};'>Only the first time this file is opened.</span>")
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        work = Path(tempfile.mkdtemp(prefix="aldet_conv_"))
        shutil.copy2(src, work / ("input" + src.suffix.lower()))
        proc = QProcess(self)
        proc.setProgram(find_libreoffice() or "soffice")
        profile = (self.cache_dir / "lo_profile").resolve().as_uri()
        proc.setArguments([f"-env:UserInstallation={profile}", "--headless", "--norestore",
                           "--convert-to", "pdf", "--outdir", str(work), str(work / ("input" + src.suffix.lower()))])
        finished = []

        def done(*_a) -> None:
            if finished:
                return
            finished.append(True)
            out = work / "input.pdf"
            ok = out.is_file() and out.stat().st_size > 0
            if ok:
                try:
                    shutil.move(str(out), str(target))
                except OSError:
                    ok = False
            shutil.rmtree(work, ignore_errors=True)
            proc.deleteLater()
            if self._convert is not proc:
                return  # another file was chosen meanwhile
            self._convert = None
            if ok:
                self._open_pdf_or_message(target)
            else:
                self._show_office_fallback(src)

        proc.finished.connect(done)
        proc.errorOccurred.connect(lambda err: err == QProcess.FailedToStart and done())
        self._convert = proc
        proc.start()

    def _show_office_fallback(self, path: Path) -> None:
        ext = path.suffix.lower()
        if ext == ".docx":
            self._show_html(_docx_html(path))
        elif ext == ".xlsx":
            self._show_html(_xlsx_html(path))
        else:
            self._show_message(f"<b>{html.escape(path.name)}</b> needs LibreOffice to be shown here.<br>"
                               "Click <b>↗</b> to open it in your own viewer.")
            return
        self._apply_pending()

    def _open_external(self) -> None:
        path = self.current_file()
        if path is not None:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def _show_message(self, html_text: str) -> None:
        self.message.setText(html_text)
        self.stack.setCurrentIndex(3)
        self._set_search_enabled(False)
        self.lbl_pages.setText("/ 0")
        self._set_zoom_enabled(False)

    def _show_text(self, text: str) -> None:
        self.text_view.setPlainText(text)
        self._after_text_shown()
        self._apply_pending()

    def _show_html(self, body: str) -> None:
        self.text_view.setHtml(f"<html><body style='font-size:10.5pt;'>{body}</body></html>")
        self._after_text_shown()

    def _after_text_shown(self) -> None:
        self.stack.setCurrentIndex(1)
        self._set_search_enabled(True)
        self.spn_page.setEnabled(False)
        self.lbl_pages.setText("")
        self._set_zoom_enabled(False)

    def _set_search_enabled(self, on: bool) -> None:
        for w in (self.inp_find, self.btn_prev_hit, self.btn_next_hit):
            w.setEnabled(on)
        self.spn_page.setEnabled(on and self.doc is not None)
        self.lbl_hits.setText("")

    def _set_zoom_enabled(self, on: bool) -> None:
        for w in (self.btn_zoom_in, self.btn_zoom_out, self.btn_fit):
            w.setEnabled(on)
        self.lbl_zoom.setText(f"{round(self.zoom * 100)}%" if on else "")

    # ------------------------------------------------------------------ PDF
    def _close_doc(self) -> None:
        self._render_timer.stop()
        self._cache.clear()
        self._queue.clear()
        self._sel, self._sel_rects, self._sel_ranged = None, None, False
        self.hits, self.hit_index, self._last_query = [], -1, ""
        self.lbl_hits.setText("")
        for page, tp in self._text.values():
            try:
                tp.close()
                page.close()
            except Exception:
                pass
        self._text.clear()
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
        self._set_zoom_enabled(True)
        if self.fit_width:
            self._refit()
            QTimer.singleShot(0, self._refit)  # again once the window has its final size
        else:
            self._layout_pages()
        self.scroll.verticalScrollBar().setValue(0)
        if self.inp_find.text().strip() and self._pending is None:
            self._step(True)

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
        self.lbl_zoom.setText(f"{round(self.zoom * 100)}%")

    def cached_pixmap(self, i: int) -> Tuple[Optional[QPixmap], bool]:
        """(the page's last picture, rendered at the current zoom?)."""
        hit = self._cache.get(i)
        if hit is None:
            return None, False
        return hit[1], abs(hit[0] - self.zoom) < 1e-3

    def want_render(self, i: int) -> None:
        self._queue.add(i)
        if not self._render_timer.isActive():
            self._render_timer.start(0)

    def _visible_pages(self) -> List[int]:
        top = self.scroll.verticalScrollBar().value()
        bottom = top + self.scroll.viewport().height()
        return [i for i, (_, y, _, h) in enumerate(self.page_rects()) if y < bottom and y + h > top]

    def _render_next(self) -> None:
        """Renders one waiting page (the visible ones first), then lets the event loop run again."""
        if self.doc is None:
            self._queue.clear()
            return
        visible = self._visible_pages()
        self._queue &= set(visible)
        if not self._queue:
            # Nothing on screen is waiting: prepare the page just below, so scrolling down finds it ready.
            nxt = (visible[-1] + 1) if visible else None
            if nxt is not None and nxt < len(self.page_sizes) and not self.cached_pixmap(nxt)[1]:
                self._render(nxt)
            return
        i = min(self._queue)
        self._queue.discard(i)
        self._render(i)
        x, y, w, h = self.page_rects()[i]
        self.pages.update(int(x) - 1, int(y) - 1, int(w) + 2, int(h) + 2)
        if self._queue:
            self._render_timer.start(0)

    def _render(self, i: int) -> None:
        w, h = self.page_sizes[i]
        scale = self.zoom * (self.devicePixelRatioF() or 1.0)
        if w * h * scale * scale > MAX_PAGE_PIXELS:
            scale = (MAX_PAGE_PIXELS / (w * h)) ** 0.5
        page = self.doc[i]
        try:
            bm = page.render(scale=scale, rev_byteorder=True, prefer_bgrx=True)
            fmt = QImage.Format_RGBX8888 if bm.n_channels == 4 else QImage.Format_RGB888
            img = QImage(bytes(bm.buffer), bm.width, bm.height, bm.stride, fmt).copy()
            bm.close()
        finally:
            page.close()
        self._cache[i] = (self.zoom, QPixmap.fromImage(img))
        here = self.current_page()
        for k in [k for k in self._cache if abs(k - here) > KEEP_PAGES_AROUND]:
            del self._cache[k]

    def zoom_by(self, factor: float, anchor: Optional[QPointF] = None) -> None:
        if self.doc is not None:
            self.set_zoom(self.zoom * factor, anchor=anchor)

    def set_zoom(self, z: float, keep_fit: bool = False, anchor: Optional[QPointF] = None) -> None:
        """New zoom; the point under `anchor` (viewport position; default: top centre) stays in place.
        Pages are drawn scaled from their last picture until they are rendered again."""
        z = max(MIN_ZOOM, min(MAX_ZOOM, z))
        if self.doc is None or abs(z - self.zoom) < 1e-3:
            self.zoom = z
            return
        vp = self.scroll.viewport()
        a = anchor if anchor is not None else QPointF(vp.width() / 2, 0)
        hs, vs = self.scroll.horizontalScrollBar(), self.scroll.verticalScrollBar()
        i, fx, fy = self._page_point(self.pages.mapFrom(vp, a.toPoint()))
        self.fit_width = keep_fit
        self.zoom = z
        self._layout_pages()
        x, y, _, _ = self.page_rects()[i]
        if hs.maximum() > 0:
            hs.setValue(int(x + fx * z - a.x()))
        vs.setValue(int(y + fy * z - a.y()))
        self._render_timer.start(ZOOM_RENDER_DELAY_MS)

    def _page_point(self, pos) -> Tuple[int, float, float]:
        """(page, x, y in PDF points from the page's top-left) of a point of the pages widget."""
        rects = self.page_rects()
        i = 0
        for k, (_, y, _, h) in enumerate(rects):
            i = k
            if pos.y() < y + h + PAGE_GAP:
                break
        x, y, _, _ = rects[i]
        return i, (pos.x() - x) / self.zoom, (pos.y() - y) / self.zoom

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

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 - Qt override
        et = event.type()
        if obj is getattr(self, "_vp", None):
            if et == QEvent.Wheel and event.modifiers() & Qt.ControlModifier:
                dy = event.angleDelta().y() or event.angleDelta().x()
                if dy:
                    self.zoom_by(1.2 ** (dy / 120), anchor=event.position())
                return True
            if et == QEvent.NativeGesture and event.gestureType() == Qt.ZoomNativeGesture:
                self.zoom_by(1 + event.value(), anchor=event.position())
                return True
        elif obj is self.inp_find and et == QEvent.KeyPress and event.key() == Qt.Key_Escape:
            self.inp_find.clear()
            self._step(True)
            return True
        return super().eventFilter(obj, event)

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

    # ------------------------------------------------------------------ text selection
    def _textpage(self, i: int):
        if i in self._text:
            self._text.move_to_end(i)
            return self._text[i][1]
        page = self.doc[i]
        tp = page.get_textpage()
        self._text[i] = (page, tp)
        while len(self._text) > 8:
            _, (op, otp) = self._text.popitem(last=False)
            otp.close()
            op.close()
        return tp

    def _char_at(self, pos: QPointF, snap: bool) -> Optional[Tuple[int, int]]:
        """(page, character index) under a point of the pages widget; with snap, the nearest character."""
        if self.doc is None:
            return None
        i, fx, fy = self._page_point(pos)
        x, y = fx, self.page_sizes[i][1] - fy
        tp = self._textpage(i)
        for tol in ((3, 12, 40) if snap else (3,)):
            k = tp.get_index(x, y, tol, tol)
            if k is not None and k >= 0:
                return i, k
        if snap:
            n = tp.count_chars()
            if n:
                return (i, 0) if fy < self.page_sizes[i][1] / 2 else (i, n - 1)
        return None

    def selection_press(self, pos: QPointF) -> None:
        self.pages.setFocus()
        c = self._char_at(pos, snap=False)
        self._sel = (c, c) if c else None
        self._sel_ranged, self._sel_rects = False, None
        self.pages.update()

    def selection_drag(self, pos: QPointF) -> None:
        if self.doc is None:
            return
        c = self._char_at(pos, snap=True)
        if c is None:
            return
        anchor = self._sel[0] if self._sel else c
        self._sel = (anchor, c)
        self._sel_ranged = self._sel_ranged or c != anchor
        self._sel_rects = None
        self.pages.update()

    def select_word(self, pos: QPointF) -> None:
        c = self._char_at(pos, snap=False)
        if c is None:
            return
        i, k = c
        tp = self._textpage(i)
        n = tp.count_chars()
        a = b = k
        while a > 0 and k - a < 60 and not tp.get_text_range(a - 1, 1).isspace():
            a -= 1
        while b < n - 1 and b - k < 60 and not tp.get_text_range(b + 1, 1).isspace():
            b += 1
        self._sel, self._sel_ranged, self._sel_rects = ((i, a), (i, b)), True, None
        self.pages.update()

    def _sel_spans(self) -> List[Tuple[int, int, int]]:
        """(page, first character, count) of each page of the selection."""
        if self._sel is None or not self._sel_ranged or self.doc is None:
            return []
        (pa, ia), (pb, ib) = sorted(self._sel)
        spans = []
        for p in range(pa, pb + 1):
            n = self._textpage(p).count_chars()
            s = ia if p == pa else 0
            e = ib if p == pb else n - 1
            if n and e >= s:
                spans.append((p, s, e - s + 1))
        return spans

    def selection_rects(self) -> Dict[int, list]:
        if self._sel_rects is None:
            out: Dict[int, list] = {}
            for p, s, cnt in self._sel_spans():
                tp = self._textpage(p)
                out[p] = [tp.get_rect(k) for k in range(tp.count_rects(s, cnt))]
            self._sel_rects = out
        return self._sel_rects

    def selected_text(self) -> str:
        if self.stack.currentIndex() == 1:
            return self.text_view.textCursor().selectedText().replace(" ", "\n").strip()
        parts = [self._textpage(p).get_text_range(s, cnt) for p, s, cnt in self._sel_spans()]
        return _clean_pdf_text("\n".join(parts)).strip()

    def copy_selection(self) -> None:
        t = self.selected_text()
        if t:
            QGuiApplication.clipboard().setText(t)

    def show_context_menu(self, global_pos: QPoint) -> None:
        text = self.selected_text()
        menu = QMenu(self)
        a_copy = QAction("Copy", menu)
        a_copy.setShortcut(QKeySequence("Ctrl+C"))
        a_copy.setEnabled(bool(text))
        a_copy.triggered.connect(self.copy_selection)
        menu.addAction(a_copy)
        if self.can_pick_text:
            a_pick = QAction("Use as Value of the Selected Column", menu)
            a_pick.setEnabled(bool(text))
            a_pick.triggered.connect(lambda: self.text_picked.emit(text))
            menu.addAction(a_pick)
        a_find = QAction("Search for It", menu)
        a_find.setEnabled(bool(text))
        a_find.triggered.connect(lambda: (self.inp_find.setText(text.splitlines()[0][:120] if text else ""),
                                          self.find_next()))
        menu.addAction(a_find)
        menu.exec(global_pos)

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

    def _step(self, forward: bool, report: bool = True) -> bool:
        """Moves to the next/previous match; True when there is one."""
        query = self.inp_find.text().strip()
        if not query:
            self.hits, self.hit_index = [], -1
            self.lbl_hits.setText("")
            self.pages.update()
            return False
        if self.stack.currentIndex() == 1:  # text view
            def _find() -> bool:
                return self.text_view.find(query) if forward else self.text_view.find(query, QTextDocument.FindBackward)
            found = _find()
            if not found:  # wrap around
                self.text_view.moveCursor(QTextCursor.Start if forward else QTextCursor.End)
                found = _find()
            self.lbl_hits.setText("" if found or not report else "No match")
            return found
        if self.doc is None:
            return False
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
            if report:
                self.lbl_hits.setText("No match")
            self.pages.update()
            return False
        self.hit_index = (self.hit_index + (1 if forward else -1)) % len(self.hits)
        pg, rects = self.hits[self.hit_index]
        top = max(t for (_, _, _, t) in rects)
        y = (self.page_sizes[pg][1] - top) * self.zoom - self.scroll.viewport().height() / 3
        self.go_to_page(pg, max(0.0, y))
        self.lbl_hits.setText(f"{self.hit_index + 1} of {len(self.hits)}")
        self.pages.update()
        return True

    def find_next(self) -> None:
        self._step(True)

    def find_prev(self) -> None:
        self._step(False)
