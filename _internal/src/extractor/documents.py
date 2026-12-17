"""
Reading articles: PDF text (cleaned, references trimmed), Word/Excel/legacy files, figures in
Word files, LibreOffice conversions. Everything is cached in _internal/state/.pdf_cache.
"""

import hashlib
import json
import logging
import os
import re
import shutil
import sys
import tempfile
import threading
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import openpyxl
from pypdf import PdfReader, PdfWriter

from aldet_shared import read_docx_xml_safely
from extractor import state
from extractor.util import _file_hash, _upload_key, sanitize_filename_for_upload
from extractor.console import _log_step, _NO_WINDOW
from extractor.config import EXTRACT_FROM_CHARTS, EXTRACT_FROM_FIGURES


# pypdf warns once per font when the optional fontTools is missing; the text is still read.
logging.getLogger("pypdf").setLevel(logging.ERROR)

PDF_CACHE_DIR = Path("_internal/state/.pdf_cache")

_TRAILING_SECTION_RE = re.compile(
    r"(?im)^(?:---\s*PDF\s+Page\s+\d+\s*---\s*\n+)?\s*(?:[■□▪●•◆]\s*)?(?:\d+(?:\.\d+)?\.?\s+)?"
    r"(?:references|bibliography|works\s+cited|literature\s+cited|acknowledg(?:e)?ments?|"
    r"funding\s+acknowledg(?:e)?ments?|author\s+contributions|competing\s+interests|"
    r"conflict(?:s)?\s+of\s+interest)\s*:?\s*$"
)

def _normalize_hf_line(line: str) -> str:
    """Normalizes a header/footer candidate by stripping page digits and collapsing whitespace."""
    s = re.sub(r"\d+", "#", line.strip())
    return re.sub(r"\s+", " ", s).strip().lower()

def clean_extracted_pdf_text(page_texts: List[str]) -> str:
    """
    Cleans PDF text before sending to AI:
      1. Detects and removes repeated headers/footers across pages
      2. Fixes hyphenated and broken line wraps inside paragraphs
      3. Collapses duplicate spaces and excessive blank lines
    """
    if not page_texts:
        return ""

    split_pages = [[ln.rstrip() for ln in pt.splitlines()] for pt in page_texts]
    repeated_norms: set = set()
    if len(split_pages) >= 3:
        counts: Dict[str, int] = {}
        for lines in split_pages:
            non_empty = [ln.strip() for ln in lines if ln.strip()]
            if not non_empty:
                continue
            candidates = set()
            for cand in (non_empty[:2] + non_empty[-2:]):
                if 4 <= len(cand) <= 120:
                    candidates.add(_normalize_hf_line(cand))
            for norm in candidates:
                counts[norm] = counts.get(norm, 0) + 1
        threshold = max(3, int(len(split_pages) * 0.45))
        repeated_norms = {k for k, v in counts.items() if v >= threshold}

    cleaned_pages: List[str] = []
    for p_idx, lines in enumerate(split_pages, 1):
        kept_lines: List[str] = []
        non_empty_indices = [i for i, ln in enumerate(lines) if ln.strip()]
        edge_set = set(non_empty_indices[:2] + non_empty_indices[-2:])
        for idx, ln in enumerate(lines):
            stripped = ln.strip()
            if not stripped:
                kept_lines.append("")
                continue
            if idx in edge_set and _normalize_hf_line(stripped) in repeated_norms:
                continue
            kept_lines.append(re.sub(r"[ \t]{2,}", " ", stripped))

        page_body = "\n".join(kept_lines)
        # Rejoin words split by end-of-line hyphenation
        page_body = re.sub(r"([A-Za-z])-\n([a-z])", r"\1\2", page_body)
        # Join broken single line wraps inside prose paragraphs (preserve double newlines & headings/lists)
        page_body = re.sub(
            r"(?<=[a-z0-9,;:\)])\n(?=[a-z(\[])",
            " ",
            page_body,
        )
        page_body = re.sub(r"\n{3,}", "\n\n", page_body).strip()
        if page_body:
            cleaned_pages.append(f"--- PDF Page {p_idx} ---\n{page_body}")

    return re.sub(r"[ \t]{2,}", " ", "\n\n".join(cleaned_pages)).strip()

def trim_trailing_pdf_sections(text: str) -> str:
    """Cuts trailing References / Bibliography / Acknowledgments sections (second half of paper only)."""
    if not text:
        return text
    min_pos = int(len(text) * 0.45)
    for m in _TRAILING_SECTION_RE.finditer(text):
        if m.start() >= min_pos:
            heading = m.group(0).strip().splitlines()[-1].strip()
            return text[:m.start()].rstrip() + f"\n\n[Trimmed trailing section: {heading}]"
    return text

# Figure / table captions on a page after the reference list: author manuscripts and some journals
# put their figures, tables or appendices there, so those pages are kept.
_CAPTION_LINE_RE = re.compile(r"(?im)^\s*(?:fig(?:ure)?s?\.?|table|scheme|appendix)\s*[A-Z]?S?\d+")

_TRIMMED_PDFS: Dict[str, Path] = {}

_TRIM_LOCK = threading.Lock()

def pages_before_trailing_sections(page_texts: List[str], page_has_images: Optional[List[bool]] = None) -> int:
    """How many leading pages to keep: up to the page where the References / Acknowledgments start
    (in the second half of the text), plus any later page that still has a figure, table or appendix."""
    total = sum(len(t) for t in page_texts)
    if not total:
        return len(page_texts)
    min_pos, pos, start_page = int(total * 0.45), 0, None
    for i, t in enumerate(page_texts):
        if any(pos + m.start() >= min_pos for m in _TRAILING_SECTION_RE.finditer(t)):
            start_page = i
            break
        pos += len(t)
    if start_page is None:
        return len(page_texts)
    keep = start_page + 1
    for j in range(len(page_texts) - 1, start_page, -1):
        if _CAPTION_LINE_RE.search(page_texts[j]) or (page_has_images and page_has_images[j]):
            keep = j + 1
            break
    return keep

def pdf_for_upload(file_path: Path) -> Path:
    """The PDF sent whole to the AI. With "Skip reference and acknowledgment pages" on, a copy without
    the pages after the reference list starts (same file name, page numbers unchanged); the original
    otherwise, or whenever nothing can be cut. The Evidence check always reads the original."""
    if not state.TRIM_PDF_REFERENCES or file_path.suffix.lower() != ".pdf":
        return file_path
    key = _upload_key(file_path)
    with _TRIM_LOCK:
        if key in _TRIMMED_PDFS:
            return _TRIMMED_PDFS[key]
    result = file_path
    try:
        digest = _file_hash(file_path)[:20]
        out_dir = PDF_CACHE_DIR / "trimmed" / digest
        out = out_dir / file_path.name
        full_marker = out_dir / ".nothing_to_trim"
        if out.is_file() and out.stat().st_size > 0:
            result = out
        elif not full_marker.exists():
            reader = PdfReader(str(file_path))
            texts = [(p.extract_text() or "") for p in reader.pages]
            images: List[bool] = []
            for p in reader.pages:
                try:
                    images.append(len(p.images) > 0)
                except Exception:
                    images.append(False)
            keep = pages_before_trailing_sections(texts, images)
            out_dir.mkdir(parents=True, exist_ok=True)
            if 0 < keep < len(texts):
                writer = PdfWriter()
                for i in range(keep):
                    writer.add_page(reader.pages[i])
                tmp = out_dir / (file_path.name + ".tmp")
                with open(tmp, "wb") as fh:
                    writer.write(fh)
                os.replace(tmp, out)
                _log_step("Step 1/3 · Trimming", f"{sanitize_filename_for_upload(file_path.name)}: "
                          f"sending pages 1-{keep} of {len(texts)} (reference/acknowledgment pages left out)")
                result = out
            else:
                full_marker.write_text("", encoding="utf-8")
    except Exception:
        result = file_path
    with _TRIM_LOCK:
        _TRIMMED_PDFS[key] = result
    return result

def extract_text_from_pdf(file_path: Path, max_chars: int = 160000, trim_references: Optional[bool] = None) -> str:
    do_trim = state.TRIM_PDF_REFERENCES if trim_references is None else bool(trim_references)
    cache_file: Optional[Path] = None
    try:
        file_hash = _file_hash(file_path)
        cache_file = PDF_CACHE_DIR / f"{file_hash}_trim{1 if do_trim else 0}.txt"
        if cache_file.exists() and cache_file.stat().st_size > 0:
            return cache_file.read_text(encoding="utf-8", errors="replace")[:max_chars]
    except Exception:
        cache_file = None

    try:
        reader = PdfReader(str(file_path))
        raw_pages = [(p.extract_text() or "") for p in reader.pages]
        cleaned = clean_extracted_pdf_text(raw_pages)
        if do_trim:
            cleaned = trim_trailing_pdf_sections(cleaned)
        if cache_file is not None and cleaned:
            try:
                PDF_CACHE_DIR.mkdir(parents=True, exist_ok=True)
                tmp_c = cache_file.with_suffix(".txt.tmp")
                tmp_c.write_text(cleaned, encoding="utf-8")
                os.replace(tmp_c, cache_file)
            except OSError:
                pass
        return cleaned[:max_chars]
    except Exception as e:
        return f"[Could not extract text from PDF '{file_path.name}': {e}]"

# ---------------------------------------------------------------------------
# Table pages as text (--tables-as-text): the pages of a PDF that carry a table caption, laid out by
# pypdf so that columns stay apart, are sent next to the PDF itself. Models misread PDF tables more
# than any other part of an article; the aligned text gives them a second, easier view of the same
# table. More tokens per request, no extra request.
# ---------------------------------------------------------------------------

_TABLE_CAPTION_RE = re.compile(r"(?im)^\s*table\s+(?:[A-Z]?S?\d+|[IVXL]+\b)")

TABLES_TEXT_MAX_CHARS = 40000

TABLES_TEXT_CACHE_VERSION = "v1"

def _layout_page_text(page: Any) -> str:
    """One page laid out by pypdf, with column gaps (3+ spaces) written as ' | ' to save tokens."""
    try:
        raw = page.extract_text(extraction_mode="layout") or ""
    except Exception:
        return ""
    lines = [re.sub(r" {3,}", " | ", ln.strip()) for ln in raw.splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()

def pdf_tables_as_text(file_path: Path) -> str:
    """The table pages of a PDF as aligned text, with a short note for the AI; "" when it has none.
    With "Skip reference and acknowledgment pages" on, pages after the reference list are skipped
    unless they still carry a caption (as in pdf_for_upload)."""
    if file_path.suffix.lower() != ".pdf":
        return ""
    do_trim = state.TRIM_PDF_REFERENCES
    cache_file: Optional[Path] = None
    try:
        cache_file = PDF_CACHE_DIR / f"{_file_hash(file_path)}_tables{TABLES_TEXT_CACHE_VERSION}_trim{1 if do_trim else 0}.txt"
        if cache_file.exists():
            return cache_file.read_text(encoding="utf-8", errors="replace")
    except Exception:
        cache_file = None
    try:
        reader = PdfReader(str(file_path))
        plain = [(p.extract_text() or "") for p in reader.pages]
        last = pages_before_trailing_sections(plain) if do_trim else len(plain)
        chunks: List[str] = []
        used = 0
        for i in range(min(last, len(plain))):
            if not _TABLE_CAPTION_RE.search(plain[i]):
                continue
            body = _layout_page_text(reader.pages[i])
            if not body:
                continue
            chunk = f"--- Page {i + 1} ---\n{body}"
            if used + len(chunk) > TABLES_TEXT_MAX_CHARS:
                chunks.append(f"[Further table pages omitted: over {TABLES_TEXT_MAX_CHARS:,} characters]")
                break
            chunks.append(chunk)
            used += len(chunk)
        result = ""
        if chunks:
            result = (f"[Table pages of '{file_path.name}' as text, laid out by ALDET from the PDF: ' | ' marks a gap "
                      f"between columns. Use it to read the tables; when it and the PDF disagree, the PDF is right, "
                      f"and page numbers are those of the PDF.]\n\n" + "\n\n".join(chunks))
    except Exception:
        return ""
    if cache_file is not None:
        try:
            PDF_CACHE_DIR.mkdir(parents=True, exist_ok=True)
            tmp_c = cache_file.with_suffix(".txt.tmp")
            tmp_c.write_text(result, encoding="utf-8")
            os.replace(tmp_c, cache_file)
        except OSError:
            pass
    return result

def tables_text_part(file_path: Path) -> str:
    """pdf_tables_as_text() when the run sends table pages as text, else ""."""
    return pdf_tables_as_text(file_path) if state.TABLES_AS_TEXT else ""

# ---------------------------------------------------------------------------
# Non-PDF documents (Word, Excel, text). Supplementary materials often come as
# .doc/.docx/.xls/.xlsx: they are converted to structured text (tables kept as
# "cell | cell" rows) and sent to every provider as text.
# ---------------------------------------------------------------------------

NATIVE_UPLOAD_EXTENSIONS = {'.pdf', '.png', '.jpg', '.jpeg'}

DOC_TEXT_CACHE_VERSION = "v3"

_W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"

def _docx_xml_to_text(xml_bytes: bytes, rels: Optional[Dict[str, str]] = None,
                      image_order: Optional[List[str]] = None) -> str:
    """Word XML -> text with paragraphs on their own lines, tables as 'a | b | c' rows and,
    when rels/image_order are given, an [Image N] marker where each picture appears."""
    root = ET.fromstring(xml_bytes)
    body = root.find(f"{_W_NS}body")
    if body is None:
        return ""

    def para_text(p: Any) -> str:
        parts: List[str] = []
        for node in p.iter():
            if node.tag == f"{_W_NS}t" and node.text:
                parts.append(node.text)
            elif node.tag == f"{_W_NS}tab":
                parts.append("\t")
            elif node.tag in (f"{_W_NS}br", f"{_W_NS}cr"):
                parts.append(" ")
            elif rels is not None and image_order is not None and node.tag in (_A_BLIP, _V_IMAGEDATA):
                target = rels.get(node.get(f"{_R_NS}embed") or node.get(f"{_R_NS}id") or "")
                if target:
                    if target not in image_order:
                        image_order.append(target)
                    parts.append(f" [Image {image_order.index(target) + 1}] ")
        return "".join(parts).strip()

    lines: List[str] = []

    def walk(container: Any) -> None:
        for child in container:
            if child.tag == f"{_W_NS}p":
                t = para_text(child)
                if t:
                    lines.append(t)
            elif child.tag == f"{_W_NS}tbl":
                lines.append("[Table]")
                for tr in child.findall(f"{_W_NS}tr"):
                    cells = []
                    for tc in tr.findall(f"{_W_NS}tc"):
                        cell_parts = [para_text(p) for p in tc.iter(f"{_W_NS}p")]
                        cells.append(" ".join(c for c in cell_parts if c))
                    if any(cells):
                        lines.append(" | ".join(cells))
                lines.append("[End of table]")
            elif child.tag == f"{_W_NS}sdt":
                content = child.find(f"{_W_NS}sdtContent")
                if content is not None:
                    walk(content)

    walk(body)
    return "\n".join(lines)

def _read_cfb_streams(data: bytes, wanted: Tuple[str, ...]) -> Dict[str, bytes]:
    """Minimal reader for OLE2 compound files (legacy .doc/.xls containers)."""
    import struct
    if data[:8] != bytes.fromhex("d0cf11e0a1b11ae1"):
        raise ValueError("not an OLE2 compound file")
    sec_size = 1 << struct.unpack_from("<H", data, 0x1E)[0]
    mini_size = 1 << struct.unpack_from("<H", data, 0x20)[0]
    first_dir = struct.unpack_from("<I", data, 0x30)[0]
    mini_cutoff = struct.unpack_from("<I", data, 0x38)[0]
    first_minifat = struct.unpack_from("<I", data, 0x3C)[0]
    first_difat = struct.unpack_from("<I", data, 0x44)[0]
    n_difat = struct.unpack_from("<I", data, 0x48)[0]
    ENDCHAIN = 0xFFFFFFFE

    def sector(n: int) -> bytes:
        off = (n + 1) * sec_size
        return data[off:off + sec_size]

    fat_sectors = [s for s in struct.unpack_from("<109I", data, 0x4C) if s < 0xFFFFFFFA]
    d, seen = first_difat, 0
    while d < 0xFFFFFFFA and seen < n_difat:
        vals = struct.unpack_from(f"<{sec_size // 4}I", sector(d))
        fat_sectors += [s for s in vals[:-1] if s < 0xFFFFFFFA]
        d, seen = vals[-1], seen + 1
    fat: List[int] = []
    for s in fat_sectors:
        fat.extend(struct.unpack_from(f"<{sec_size // 4}I", sector(s)))

    def chain(start: int, table: List[int]) -> List[int]:
        out, cur = [], start
        while cur < len(table) and cur != ENDCHAIN and len(out) <= len(table):
            out.append(cur)
            cur = table[cur]
        return out

    def read_big(start: int) -> bytes:
        return b"".join(sector(s) for s in chain(start, fat))

    dir_data = read_big(first_dir)
    entries = []
    for i in range(0, len(dir_data) - 127, 128):
        e = dir_data[i:i + 128]
        name_len = struct.unpack_from("<H", e, 64)[0]
        name = e[:max(0, name_len - 2)].decode("utf-16-le", errors="ignore")
        etype = e[66]
        start = struct.unpack_from("<I", e, 116)[0]
        size = struct.unpack_from("<Q", e, 120)[0] & 0xFFFFFFFF
        entries.append((name, etype, start, size))
    root = next((e for e in entries if e[1] == 5), None)
    mini_stream = read_big(root[2]) if root else b""
    minifat: List[int] = []
    if first_minifat < 0xFFFFFFFA:
        mf = read_big(first_minifat)
        minifat = list(struct.unpack_from(f"<{len(mf) // 4}I", mf))

    out: Dict[str, bytes] = {}
    for name, etype, start, size in entries:
        if etype != 2 or name not in wanted:
            continue
        if size < mini_cutoff:
            raw = b"".join(mini_stream[s * mini_size:(s + 1) * mini_size] for s in chain(start, minifat))
        else:
            raw = read_big(start)
        out[name] = raw[:size]
    return out

def _legacy_doc_to_text(file_path: Path) -> str:
    """Text of a Word 97-2003 .doc file (piece table), tables kept as 'a | b' rows."""
    import struct
    streams = _read_cfb_streams(file_path.read_bytes(), ("WordDocument", "0Table", "1Table"))
    wd = streams.get("WordDocument", b"")
    if len(wd) < 0x200 or struct.unpack_from("<H", wd, 0)[0] != 0xA5EC:
        raise ValueError("not a Word 97-2003 document")
    flags = struct.unpack_from("<H", wd, 0x0A)[0]
    if flags & 0x0100:
        raise ValueError("the document is password-protected")
    table = streams.get("1Table" if flags & 0x0200 else "0Table", b"")
    csw = struct.unpack_from("<H", wd, 32)[0]
    pos = 34 + csw * 2
    cslw = struct.unpack_from("<H", wd, pos)[0]
    pos += 2 + cslw * 4 + 2
    fc_clx, lcb_clx = struct.unpack_from("<II", wd, pos + 33 * 8)
    clx = table[fc_clx:fc_clx + lcb_clx]

    i = 0
    while i < len(clx) and clx[i] == 0x01:  # skip Prc blocks
        i += 3 + struct.unpack_from("<h", clx, i + 1)[0]
    if i >= len(clx) or clx[i] != 0x02:
        raise ValueError("piece table not found")
    lcb = struct.unpack_from("<I", clx, i + 1)[0]
    plc = clx[i + 5:i + 5 + lcb]
    n = (lcb - 4) // 12
    cps = struct.unpack_from(f"<{n + 1}I", plc, 0)
    pieces: List[str] = []
    for k in range(n):
        fc = struct.unpack_from("<I", plc, (n + 1) * 4 + k * 8 + 2)[0]
        count = cps[k + 1] - cps[k]
        if fc & 0x40000000:
            off = (fc & ~0x40000000) // 2
            pieces.append(wd[off:off + count].decode("cp1252", errors="replace"))
        else:
            pieces.append(wd[fc:fc + 2 * count].decode("utf-16-le", errors="replace"))
    text = "".join(pieces)

    # Field codes: drop the instruction (\x13 ... \x14), keep the displayed result.
    text = re.sub(r"\x13[^\x13\x14\x15]*\x14", "", text)
    text = re.sub(r"\x13[^\x13\x14\x15]*\x15", "", text)
    text = text.replace("\x15", "")
    text = text.replace("\x07\r\x07", "\x07\x07")
    text = text.replace("\x07\x07", "\n").replace("\x07", " | ")
    text = text.replace("\r", "\n").replace("\x0b", "\n").replace("\x0c", "\n")
    text = text.replace("\x1e", "-").replace("\x1f", "").replace("\xa0", " ")
    text = re.sub(r"[\x00-\x08\x0e-\x1f]", "", text)
    text = re.sub(r"[ \t]+\n", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()

def _find_libreoffice() -> Optional[str]:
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

def _convert_with_libreoffice(file_path: Path, target_ext: str, workdir: Path) -> Optional[Path]:
    """Converts .doc -> .docx or .xls -> .xlsx with a headless LibreOffice, if installed."""
    soffice = _find_libreoffice()
    if not soffice:
        return None
    import subprocess
    src = workdir / ("input" + file_path.suffix.lower())
    shutil.copy2(file_path, src)
    profile = (workdir / "lo_profile").resolve().as_uri()
    try:
        subprocess.run(
            [soffice, f"-env:UserInstallation={profile}", "--headless", "--norestore",
             "--convert-to", target_ext.lstrip("."), "--outdir", str(workdir), str(src)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=180, check=False, **_NO_WINDOW,
        )
    except Exception:
        return None
    out = workdir / ("input" + target_ext)
    return out if out.exists() and out.stat().st_size > 0 else None

def _converted_copy(file_path: Path, target_ext: str) -> Optional[Path]:
    """.doc -> .docx / .xls -> .xlsx, converted once and kept in the project's read cache, so the
    text, the figures and every later run use the same copy instead of starting LibreOffice again."""
    try:
        out_dir = PDF_CACHE_DIR / "converted" / _file_hash(file_path)[:20]
    except OSError:
        out_dir = None
    if out_dir is not None:
        out = out_dir / ("converted" + target_ext)
        if out.is_file() and out.stat().st_size > 0:
            return out
        if (out_dir / ".failed").exists():
            return None  # LibreOffice already tried and could not convert this exact file
    if not _find_libreoffice():
        return None
    with tempfile.TemporaryDirectory() as tmp:
        converted = _convert_with_libreoffice(file_path, target_ext, Path(tmp))
        if out_dir is None:
            return None
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
            if not converted:
                (out_dir / ".failed").write_text("", encoding="utf-8")
                return None
            tmp_out = out_dir / ("converted" + target_ext + ".tmp")
            shutil.copy2(converted, tmp_out)
            os.replace(tmp_out, out)
            return out
        except OSError:
            return None

def _xlsx_to_text(file_path: Path) -> str:
    wb = openpyxl.load_workbook(file_path, data_only=True, read_only=True)
    try:
        lines = []
        for ws in wb.worksheets:
            lines.append(f"--- Sheet: {ws.title} ---")
            for row in ws.iter_rows(values_only=True):
                vals = [str(c) if c is not None else "" for c in row]
                if any(v.strip() for v in vals):
                    lines.append(" | ".join(vals).rstrip(" |"))
        return "\n".join(lines)
    finally:
        wb.close()

def _document_to_text_uncached(file_path: Path) -> str:
    ext = file_path.suffix.lower()
    if ext == ".docx":
        return _docx_to_text_and_images(file_path)[0]
    if ext in (".xlsx", ".xlsm"):
        return _xlsx_to_text(file_path)
    if ext in (".txt", ".csv"):
        return file_path.read_text(encoding="utf-8", errors="replace")
    if ext == ".doc":
        problems: List[str] = []
        try:
            text = _legacy_doc_to_text(file_path)
            if len(text.strip()) >= 20:
                return text
            problems.append("built-in reader found no text")
        except Exception as e:
            problems.append(f"built-in reader: {e}")
        converted = _converted_copy(file_path, ".docx")
        if converted:
            return _docx_to_text_and_images(converted)[0]
        for tool in ("antiword", "catdoc"):
            exe = shutil.which(tool)
            if exe:
                import subprocess
                try:
                    res = subprocess.run([exe, str(file_path)], capture_output=True, timeout=120, check=False, **_NO_WINDOW)
                except (OSError, subprocess.SubprocessError) as e:
                    problems.append(f"{tool}: {e}")
                    continue
                if res.returncode == 0 and res.stdout.strip():
                    return res.stdout.decode("utf-8", errors="replace")
        raise ValueError("; ".join(problems) + ". Open it in Word/LibreOffice and save it as .docx")
    if ext == ".xls":
        converted = _converted_copy(file_path, ".xlsx")
        if converted:
            return _xlsx_to_text(converted)
        raise ValueError("legacy .xls needs LibreOffice installed, or save it as .xlsx")
    raise ValueError("no text reader for this file type")

def extract_text_from_non_pdf(file_path: Path, max_chars: int = 120000) -> str:
    """Readable text of any supported non-PDF document (cached by file hash in the PDF text cache)."""
    ext = file_path.suffix.lower()
    if ext == ".pdf":
        return extract_text_from_pdf(file_path, max_chars=max_chars)
    if ext in (".png", ".jpg", ".jpeg", ".tif", ".tiff"):
        return f"[Image file '{file_path.name}' cannot be sent as text]"
    cache_file: Optional[Path] = None
    try:
        cache_file = PDF_CACHE_DIR / f"{_file_hash(file_path)}_{ext.lstrip('.')}_{DOC_TEXT_CACHE_VERSION}.txt"
        if cache_file.exists() and cache_file.stat().st_size > 0:
            return cache_file.read_text(encoding="utf-8", errors="replace")[:max_chars]
    except Exception:
        cache_file = None
    try:
        text = _document_to_text_uncached(file_path)
    except Exception as e:
        return f"[Could not extract text from '{file_path.name}': {e}]"
    if cache_file is not None and text.strip():
        try:
            PDF_CACHE_DIR.mkdir(parents=True, exist_ok=True)
            tmp_c = cache_file.with_suffix(".txt.tmp")
            tmp_c.write_text(text, encoding="utf-8")
            os.replace(tmp_c, cache_file)
        except OSError:
            pass
    if len(text) > max_chars:
        return text[:max_chars] + f"\n[... truncated: '{file_path.name}' is longer than {max_chars:,} characters]"
    return text

def document_as_text_part(file_path: Path) -> str:
    return f"[Attached document converted to text: {file_path.name}]\n{extract_text_from_non_pdf(file_path)}"

# ---------------------------------------------------------------------------
# Figures embedded in Word supplements: extracted, converted to PNG/JPEG
# (TIFF/GIF/BMP via Qt, EMF/WMF via LibreOffice), and sent to the AI as images
# labelled "Image N" to match the [Image N] markers in the document text.
# ---------------------------------------------------------------------------

MAX_IMAGES_PER_DOCUMENT = 40

MAX_IMAGES_PER_REQUEST = 90

MAX_IMAGE_SIDE_PX = 1600

MIN_IMAGE_BYTES = 3000

DOC_IMAGE_CACHE_VERSION = "v3"

_A_BLIP = "{http://schemas.openxmlformats.org/drawingml/2006/main}blip"

_V_IMAGEDATA = "{urn:schemas-microsoft-com:vml}imagedata"

_R_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"

_RELS_NS = "{http://schemas.openxmlformats.org/package/2006/relationships}"

def _docx_relationships(zf: zipfile.ZipFile) -> Dict[str, str]:
    """rId -> path inside the .docx zip (internal targets only)."""
    import posixpath
    try:
        root = ET.fromstring(zf.read("word/_rels/document.xml.rels"))
    except Exception:
        return {}
    rels: Dict[str, str] = {}
    for rel in root.findall(f"{_RELS_NS}Relationship"):
        if rel.get("TargetMode") == "External":
            continue
        target = rel.get("Target") or ""
        path = target.lstrip("/") if target.startswith("/") else posixpath.normpath(posixpath.join("word", target))
        rels[rel.get("Id") or ""] = path
    return rels

def _docx_to_text_and_images(file_path: Path) -> Tuple[str, List[str]]:
    """Text with [Image N] markers where pictures appear, plus the zip paths of those pictures in order."""
    with zipfile.ZipFile(file_path) as zf:
        rels = _docx_relationships(zf)
    order: List[str] = []
    text = _docx_xml_to_text(read_docx_xml_safely(file_path), rels=rels, image_order=order)
    return text, order

def _qt_image_module() -> Any:
    try:
        from PySide6 import QtCore, QtGui  # installed with ALDET's interface
        return QtCore, QtGui
    except Exception:
        return None

def _autocrop_white(img: Any, QtCore: Any, QtGui: Any) -> Any:
    """Trims the blank page around a vector drawing rendered by LibreOffice."""
    gray = img.convertToFormat(QtGui.QImage.Format_Grayscale8)
    w, h, bpl = gray.width(), gray.height(), gray.bytesPerLine()
    data = bytes(gray.constBits())[:bpl * h]
    top, bottom, left, right = None, None, w, 0
    for y in range(h):
        row = data[y * bpl:y * bpl + w]
        stripped_l = row.lstrip(b"\xff")
        if not stripped_l:
            continue
        if top is None:
            top = y
        bottom = y
        left = min(left, w - len(stripped_l))
        right = max(right, len(row.rstrip(b"\xff")))
    if top is None:
        return img
    pad = 12
    x0, y0 = max(0, left - pad), max(0, top - pad)
    x1, y1 = min(w, right + pad), min(h, bottom + 1 + pad)
    return img.copy(QtCore.QRect(x0, y0, x1 - x0, y1 - y0))

def _encode_image(data: bytes, ext: str, crop: bool = False) -> Optional[Tuple[bytes, str]]:
    """Returns (bytes, mime) as PNG/JPEG no larger than MAX_IMAGE_SIDE_PX, or None if unreadable."""
    ext = ext.lower()
    qt = _qt_image_module()
    if qt is None:
        if ext == ".png":
            return data, "image/png"
        if ext in (".jpg", ".jpeg"):
            return data, "image/jpeg"
        return None
    QtCore, QtGui = qt
    img = QtGui.QImage.fromData(data)
    if img.isNull():
        return None
    if crop:
        img = _autocrop_white(img, QtCore, QtGui)
    small_enough = max(img.width(), img.height()) <= MAX_IMAGE_SIDE_PX
    if not crop and small_enough and len(data) <= 1024 * 1024:
        if ext == ".png":
            return data, "image/png"
        if ext in (".jpg", ".jpeg"):
            return data, "image/jpeg"
    if not small_enough:
        img = img.scaled(MAX_IMAGE_SIDE_PX, MAX_IMAGE_SIDE_PX, QtCore.Qt.KeepAspectRatio, QtCore.Qt.SmoothTransformation)
    buf = QtCore.QBuffer()
    buf.open(QtCore.QIODevice.WriteOnly)
    if ext in (".jpg", ".jpeg") or (not img.hasAlphaChannel() and ext in (".tif", ".tiff", ".bmp")):
        img.convertToFormat(QtGui.QImage.Format_RGB888).save(buf, "JPEG", 88)
        mime = "image/jpeg"
    else:
        img.save(buf, "PNG")
        mime = "image/png"
    out = bytes(buf.data())
    buf.close()
    if mime == "image/png" and len(out) > 1024 * 1024:
        # Large photo-like PNGs (micrographs, photos): JPEG is ~5-10x smaller at no visible cost.
        buf = QtCore.QBuffer()
        buf.open(QtCore.QIODevice.WriteOnly)
        img.convertToFormat(QtGui.QImage.Format_RGB888).save(buf, "JPEG", 88)
        jpeg = bytes(buf.data())
        buf.close()
        if jpeg and len(jpeg) < len(out):
            out, mime = jpeg, "image/jpeg"
    return (out, mime) if out else None

def _drawing_box(png: bytes) -> Optional[Tuple[int, int, int, int]]:
    """(page_w, page_h, drawing_w, drawing_h) of a LibreOffice page render, or None."""
    qt = _qt_image_module()
    if qt is None:
        return None
    QtCore, QtGui = qt
    img = QtGui.QImage.fromData(png)
    if img.isNull():
        return None
    cropped = _autocrop_white(img, QtCore, QtGui)
    return img.width(), img.height(), cropped.width(), cropped.height()

def _render_vector_images(items: List[Tuple[int, bytes, str]]) -> Dict[int, bytes]:
    """EMF/WMF -> PNG with a headless LibreOffice.

    LibreOffice draws the picture at its nominal size on a whole page, so charts
    pasted small into Word come out unreadable (~150 px). After a first render we
    measure the drawing and render small ones again at 2-6x before cropping.
    """
    soffice = _find_libreoffice()
    if not soffice or not items:
        return {}
    import subprocess
    out: Dict[int, bytes] = {}
    with tempfile.TemporaryDirectory() as tmp:
        tmp_p = Path(tmp)
        profile = f"-env:UserInstallation={(tmp_p / 'lo_profile').resolve().as_uri()}"
        inputs: Dict[int, str] = {}
        for idx, data, ext in items:
            src = tmp_p / f"img{idx}{ext}"
            src.write_bytes(data)
            inputs[idx] = str(src)

        def convert(target: str, outdir: Path, files: List[str]) -> None:
            subprocess.run(
                [soffice, profile, "--headless", "--norestore", "--convert-to", target,
                 "--outdir", str(outdir)] + files,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=300, check=False, **_NO_WINDOW,
            )

        try:
            convert("png", tmp_p / "png", list(inputs.values()))
        except Exception:
            return {}
        groups: Dict[Tuple[int, int, int], List[int]] = {}
        for idx in inputs:
            png = tmp_p / "png" / f"img{idx}.png"
            if not png.exists() or png.stat().st_size == 0:
                continue
            out[idx] = png.read_bytes()
            box = _drawing_box(out[idx])
            if not box:
                continue
            page_w, page_h, draw_w, draw_h = box
            longest = max(draw_w, draw_h)
            if longest >= 900:
                continue
            factor = min(6, max(2, -(-1400 // max(longest, 1))))
            groups.setdefault((page_w * factor, page_h * factor, factor), []).append(idx)
        for (width, height, factor), idxs in groups.items():
            target = ('png:draw_png_Export:{"PixelWidth":{"type":"long","value":"%d"},'
                      '"PixelHeight":{"type":"long","value":"%d"}}' % (width, height))
            outdir = tmp_p / f"png_x{factor}"
            try:
                convert(target, outdir, [inputs[i] for i in idxs])
            except Exception:
                continue
            for idx in idxs:
                png = outdir / f"img{idx}.png"
                if png.exists() and png.stat().st_size > 0:
                    out[idx] = png.read_bytes()
    return out

def _collect_docx_images(docx_path: Path) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Images of a .docx in reading order. Returns (images, notes about skipped ones)."""
    notes: List[str] = []
    try:
        _text, order = _docx_to_text_and_images(docx_path)
        with zipfile.ZipFile(docx_path) as zf:
            names = set(zf.namelist())
            raw: List[Tuple[int, str, bytes]] = []
            for n, path in enumerate(order, 1):
                if path in names and zf.getinfo(path).file_size <= 40 * 1024 * 1024:
                    raw.append((n, path, zf.read(path)))
    except Exception as e:
        return [], [f"figures could not be read ({e})"]

    vector = [(n, data, Path(path).suffix.lower()) for n, path, data in raw
              if Path(path).suffix.lower() in (".emf", ".wmf", ".emz", ".wmz")]
    rendered = _render_vector_images(vector)
    if vector and not rendered:
        notes.append(f"{len(vector)} vector drawing(s) (EMF/WMF) skipped — install LibreOffice to include them")

    images: List[Dict[str, Any]] = []
    seen = set()
    for n, path, data in raw:
        ext = Path(path).suffix.lower()
        if ext in (".emf", ".wmf", ".emz", ".wmz"):
            if n not in rendered:
                continue
            encoded = _encode_image(rendered[n], ".png", crop=True)
        else:
            if len(data) < MIN_IMAGE_BYTES:
                continue  # icons, bullets, logos
            encoded = _encode_image(data, ext)
        if not encoded:
            notes.append(f"Image {n} ({Path(path).name}) has an unsupported format")
            continue
        digest = hashlib.sha256(encoded[0]).hexdigest()
        if digest in seen:
            continue
        seen.add(digest)
        images.append({"number": n, "source": Path(path).name, "data": encoded[0], "mime": encoded[1]})
    if len(images) > MAX_IMAGES_PER_DOCUMENT:
        notes.append(f"only the first {MAX_IMAGES_PER_DOCUMENT} of {len(images)} figures are sent")
        images = images[:MAX_IMAGES_PER_DOCUMENT]
    return images, notes

def extract_document_images(file_path: Path) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Figures embedded in a Word file (.docx; .doc through LibreOffice). Cached by file hash."""
    if not (EXTRACT_FROM_FIGURES or EXTRACT_FROM_CHARTS):
        return [], []
    ext = file_path.suffix.lower()
    if ext not in (".docx", ".doc"):
        return [], []
    cache_dir: Optional[Path] = None
    try:
        cache_dir = PDF_CACHE_DIR / f"{_file_hash(file_path)}_figures_{DOC_IMAGE_CACHE_VERSION}"
        manifest = cache_dir / "manifest.json"
        if manifest.exists():
            meta = json.loads(manifest.read_text(encoding="utf-8"))
            imgs = [dict(m, data=(cache_dir / m["file"]).read_bytes()) for m in meta.get("images", [])]
            return imgs, meta.get("notes", [])
    except Exception:
        cache_dir = None

    if ext == ".docx":
        images, notes = _collect_docx_images(file_path)
    else:
        converted = _converted_copy(file_path, ".docx")
        if converted:
            images, notes = _collect_docx_images(converted)
        else:
            images, notes = [], ["figures inside .doc files need LibreOffice (or save the file as .docx)"]

    if cache_dir is not None:
        try:
            cache_dir.mkdir(parents=True, exist_ok=True)
            entries = []
            for img in images:
                fname = f"image{img['number']}.{'png' if img['mime'] == 'image/png' else 'jpg'}"
                (cache_dir / fname).write_bytes(img["data"])
                entries.append({k: v for k, v in img.items() if k != "data"} | {"file": fname})
            (cache_dir / "manifest.json").write_text(json.dumps({"images": entries, "notes": notes}), encoding="utf-8")
        except Exception:
            pass
    return images, notes

def document_parts_with_figures(file_path: Path) -> Tuple[str, List[Dict[str, Any]]]:
    """(text part, figure images) for a non-PDF document."""
    text = document_as_text_part(file_path)
    images, notes = extract_document_images(file_path)
    if images:
        text += (f"\n[{len(images)} figure image(s) from '{file_path.name}' are attached right after this text. "
                 f"Each is labelled 'Image N' and matches the [Image N] marker where it appears in the text above. "
                 f"Read them like the figures of a PDF (record Table_Figure as the figure caption/number when available).]")
    for note in notes:
        text += f"\n[Note: {note}]"
    return text, images

def figure_label(file_path: Path, img: Dict[str, Any]) -> str:
    return f"[Image {img['number']} from '{file_path.name}' ({img['source']})]"
