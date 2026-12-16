"""
ALDET · In-app audit review: the data behind the Review Audit screen (no Qt here).

The workbook stays the single source of truth, exactly as when the Audit sheet is reviewed in Excel:
  - corrected values go into the Audit row (a copy of its Database row);
  - Audit_Status becomes VERIFIED (nothing changed) or DIVERGENT (some value corrected),
    Audit_Date the day of the review, and the general observation goes into Observations;
  - a note on one column is an Excel comment on that cell of the Audit row.
So Column Accuracy and the AI report work the same whether the review was done here or in Excel.
"""

import datetime
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

import aldet_shared
import filenames

STATUS_PENDING, STATUS_VERIFIED, STATUS_DIVERGENT = "PENDING", "VERIFIED", "DIVERGENT"
NOTE_AUTHOR = "ALDET audit"


@dataclass
class AuditRow:
    sheet_row: int                      # row number in the Audit sheet
    audit_id: str
    db_row: Optional[int]               # row number in the Database sheet, if found
    status: str
    date: str
    observation: str
    original: Dict[str, Any]            # the AI's values (Database row; Audit row if not found)
    values: Dict[str, Any]              # current values of the Audit row (the reviewer's truth)
    notes: Dict[str, str] = field(default_factory=dict)  # column -> note
    dirty: bool = False

    def changed_columns(self, columns: List[str]) -> List[str]:
        return [c for c in columns if not aldet_shared.values_agree(self.original.get(c), self.values.get(c))]

    @property
    def reviewed(self) -> bool:
        return self.status in (STATUS_VERIFIED, STATUS_DIVERGENT)


def _find_header(headers: List[str], name: str) -> Optional[str]:
    low = name.lower()
    return next((h for h in headers if h.lower() == low), None)


def _cell_text(v: Any) -> str:
    return "" if v is None else str(v).strip()


def coerce_value(text: str, like: Any) -> Any:
    """Typed value for an edited cell: empty -> None; a number when the AI's value was a number."""
    t = (text or "").strip()
    if not t:
        return None
    if isinstance(like, (int, float)) and not isinstance(like, bool):
        try:
            f = float(t.replace(",", "."))
            return int(f) if f.is_integer() and isinstance(like, int) else f
        except ValueError:
            pass
    return t


class AuditSession:
    """One workbook's Audit sheet, loaded for review. Call save() to write the changes back."""

    def __init__(self, path: Path, articles_dir: Path) -> None:
        self.path = Path(path)
        self.articles_dir = Path(articles_dir)
        self._files_index: Optional[tuple] = None
        # The sheets are read straight from the .xlsx XML (several times faster than openpyxl, which
        # matters for a large Database sheet); only the Database rows the Audit refers to are decoded.
        xl = _XlsxReader(self.path)
        if "Audit" not in xl.sheet_names or "Database" not in xl.sheet_names:
            raise ValueError("This workbook has no Audit sheet yet. Click Create Audit Sheet first.")
        au = xl.row_elements("Audit")
        au_rows = {n: xl.values(el) for n, el in au.items()}
        if not au_rows.get(1):
            raise ValueError("The Audit sheet is empty. Click Create Audit Sheet to make a new one.")
        db = xl.row_elements("Database")
        au_headers = [_cell_text(v) for v in au_rows[1]]
        db_headers = [_cell_text(v) for v in (xl.values(db[1]) if 1 in db else [])]
        if "Audit_Status" not in au_headers:
            raise ValueError("The Audit sheet has no Audit_Status column. Click Create Audit Sheet to make a new one.")
        self.columns = [h for h in au_headers if h and h not in aldet_shared.ALL_AUDIT_COLUMNS]
        self._au_col = {h: i + 1 for i, h in enumerate(au_headers) if h}
        db_col = {h: i for i, h in enumerate(db_headers) if h}
        self.source_col = _find_header(self.columns, "Source_File")
        self.supp_col = _find_header(self.columns, "Supplements_Consulted")
        self.article_col = _find_header(self.columns, "Article_ID")
        self.record_col = _find_header(self.columns, "Record_ID")
        db_last = max(db) if db else 1

        def at(row: List[Any], i: Optional[int]) -> Any:
            return row[i] if i is not None and i < len(row) else None

        # Database rows by (Article_ID, Record_ID), as Column Accuracy matches them.
        by_key: Dict[tuple, int] = {}
        a_db, r_db = db_col.get(self.article_col or ""), db_col.get(self.record_col or "")
        if r_db is not None:
            key_cols = max(r_db, a_db if a_db is not None else 0) + 1
            for n in sorted(db):
                if n < 2:
                    continue
                row = xl.values(db[n], max_col=key_cols)
                k = (_cell_text(at(row, a_db)), _cell_text(at(row, r_db)))
                if k[1]:
                    by_key.setdefault(k, n)
        db_cache: Dict[int, List[Any]] = {}

        def db_values(n: int) -> List[Any]:
            if n not in db_cache:
                db_cache[n] = xl.values(db[n]) if n in db else []
            return db_cache[n]

        comments = _read_sheet_comments(self.path, "Audit")
        self.evidence = _evidence_index(xl)

        self.rows: List[AuditRow] = []
        for n in sorted(au_rows):
            if n < 2:
                continue
            row = au_rows[n]
            vals = {h: at(row, c - 1) for h, c in self._au_col.items()}
            if not any(_cell_text(v) for h, v in vals.items() if h in self.columns):
                continue
            key = (_cell_text(vals.get(self.article_col)) if self.article_col else "",
                   _cell_text(vals.get(self.record_col)) if self.record_col else "")
            db_r = by_key.get(key) if key[1] else None
            if db_r is None:
                m = re.search(r"\d+", _cell_text(vals.get("Database_Row")))
                db_r = int(m.group()) if m and 2 <= int(m.group()) <= db_last else None
            original = ({h: at(db_values(db_r), db_col[h]) for h in self.columns if h in db_col}
                        if db_r else {})
            for h in self.columns:
                original.setdefault(h, vals.get(h))
            notes = {h: comments[(n, self._au_col[h])] for h in self.columns if (n, self._au_col[h]) in comments}
            date_v = vals.get("Audit_Date")
            self.rows.append(AuditRow(
                sheet_row=n,
                audit_id=_cell_text(vals.get("Audit_ID")) or f"Row {n}",
                db_row=db_r,
                status=_cell_text(vals.get("Audit_Status")).upper() or STATUS_PENDING,
                date=date_v.strftime("%Y-%m-%d") if hasattr(date_v, "strftime") else _cell_text(date_v),
                observation=_cell_text(vals.get("Observations")),
                original=original,
                values={h: vals.get(h) for h in self.columns},
                notes=notes,
            ))

    # ------------------------------------------------------------------ files of a row
    def _index(self) -> tuple:
        """Files in Articles/ and the supplement links, built once per session (matching is slow)."""
        if self._files_index is None:
            present: Dict[str, Path] = {}
            if self.articles_dir.is_dir():
                present = {p.name: p for p in self.articles_dir.iterdir()
                           if p.is_file() and not p.name.startswith((".", "~$"))}
            links = filenames.match_supplements(sorted(present))
            supps: Dict[str, List[str]] = {}
            for s_name, m in sorted(links.items()):
                if m:
                    supps.setdefault(m, []).append(s_name)
            self._files_index = (present, {n.lower(): p for n, p in present.items()}, supps)
        return self._files_index

    def files_for(self, row: AuditRow) -> List[Path]:
        """The row's main article first, then its supplements (only files that exist in Articles/)."""
        present, by_lower, supps = self._index()
        if not present:
            return []

        def find(name: str) -> Optional[Path]:
            name = name.strip()
            if not name or name.lower() in ("nan", "none", "null"):
                return None
            for cand in (name, filenames.normalize_filename(name)):  # files may have been renamed safely since
                if cand in present:
                    return present[cand]
                if cand.lower() in by_lower:
                    return by_lower[cand.lower()]
            return None

        out: List[Path] = []
        main = find(_cell_text(row.values.get(self.source_col))) if self.source_col else None
        if main is None and self.source_col:
            main = find(_cell_text(row.original.get(self.source_col)))
        if main is not None:
            out.append(main)
        listed = _cell_text(row.values.get(self.supp_col)) if self.supp_col else ""
        for name in re.split(r"[;\n]+", listed):
            p = find(name)
            if p is not None and p not in out:
                out.append(p)
        if main is not None:  # supplements in Articles/ linked to this article by name, even if not listed
            for s_name in supps.get(main.name, []):
                if present[s_name] not in out:
                    out.append(present[s_name])
        return out

    def evidence_for(self, row: AuditRow, column: str) -> Optional[Dict[str, Any]]:
        """The Evidence entry of one value (file, page, table, excerpt), if the extraction wrote one."""
        if not self.evidence:
            return None
        art = _cell_text(row.original.get(self.article_col) or row.values.get(self.article_col)) if self.article_col else ""
        rec = _cell_text(row.original.get(self.record_col) or row.values.get(self.record_col)) if self.record_col else ""
        return self.evidence.get((art, rec, column.lower()))

    # ------------------------------------------------------------------ editing
    def set_value(self, row: AuditRow, column: str, text: str) -> None:
        new = coerce_value(text, row.original.get(column))
        if _cell_text(new) != _cell_text(row.values.get(column)):
            row.values[column] = new
            row.dirty = True

    def set_note(self, row: AuditRow, column: str, text: str) -> None:
        text = (text or "").strip()
        if text != row.notes.get(column, ""):
            if text:
                row.notes[column] = text
            else:
                row.notes.pop(column, None)
            row.dirty = True

    def set_observation(self, row: AuditRow, text: str) -> None:
        text = (text or "").strip()
        if text != row.observation:
            row.observation = text
            row.dirty = True

    def mark_audited(self, row: AuditRow) -> str:
        """VERIFIED when every value is still the AI's, DIVERGENT when any was corrected."""
        row.status = STATUS_DIVERGENT if row.changed_columns(self.columns) else STATUS_VERIFIED
        row.date = datetime.date.today().isoformat()
        row.dirty = True
        return row.status

    def reopen(self, row: AuditRow) -> None:
        row.status, row.date, row.dirty = STATUS_PENDING, "", True

    @property
    def has_changes(self) -> bool:
        return any(r.dirty for r in self.rows)

    def progress(self) -> tuple:
        return sum(1 for r in self.rows if r.reviewed), len(self.rows)

    # ------------------------------------------------------------------ saving
    def take_changes(self) -> List[Dict[str, Any]]:
        """Copies of the changed rows, which are then marked clean. Pass them to write_changes()
        (in a background thread if you like); give them back with restore_changes() if it fails."""
        out = []
        for r in self.rows:
            if r.dirty:
                out.append({"sheet_row": r.sheet_row, "values": dict(r.values), "notes": dict(r.notes),
                            "status": r.status, "date": r.date, "observation": r.observation})
                r.dirty = False
        return out

    def restore_changes(self, changes: List[Dict[str, Any]]) -> None:
        rows = {c["sheet_row"] for c in changes}
        for r in self.rows:
            if r.sheet_row in rows:
                r.dirty = True

    def write_changes(self, changes: List[Dict[str, Any]]) -> int:
        """Writes the changes into the workbook (atomic replace). Safe to run outside the GUI thread.
        Raises PermissionError when the file is open in Excel."""
        if not changes:
            return 0
        import openpyxl
        from openpyxl.comments import Comment

        wb = openpyxl.load_workbook(self.path)
        try:
            ws = wb["Audit"]
            col = {(_cell_text(c.value)): c.column for c in ws[1] if _cell_text(c.value)}
            for name in ("Audit_Date", "Observations"):  # Audit sheets from older versions
                if name not in col:
                    c = ws.max_column + 1
                    ws.cell(1, c, name)
                    col[name] = c
            for ch in changes:
                r = ch["sheet_row"]
                for h in self.columns:
                    if h not in col:
                        continue
                    cell = ws.cell(r, col[h])
                    if _cell_text(cell.value) != _cell_text(ch["values"].get(h)):
                        cell.value = ch["values"].get(h)
                    note = ch["notes"].get(h, "")
                    old = cell.comment.text.strip() if cell.comment is not None else ""
                    if note != old:
                        cell.comment = Comment(note, NOTE_AUTHOR, width=320, height=120) if note else None
                ws.cell(r, col["Audit_Status"], ch["status"])
                ws.cell(r, col["Audit_Date"], ch["date"] or None)
                ws.cell(r, col["Observations"], ch["observation"] or None)
            tmp = self.path.with_suffix(".tmp.xlsx")
            try:
                wb.save(tmp)
                os.replace(tmp, self.path)
            finally:
                if tmp.exists():
                    tmp.unlink(missing_ok=True)
        finally:
            wb.close()
        return len(changes)

    def save(self) -> int:
        """Writes every change now (in this thread). On failure the changes stay pending."""
        changes = self.take_changes()
        try:
            return self.write_changes(changes)
        except Exception:
            self.restore_changes(changes)
            raise


_NS_M = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_NS_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_NS_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
_CELL_REF = re.compile(r"([A-Za-z]{1,3})(\d+)$")


class _XlsxReader:
    """Reads the cell values of an .xlsx straight from its XML, as openpyxl's read-only
    data_only mode would (shared and inline strings, numbers, booleans, errors, dates, cached
    formula results), without building cell objects. Rows are decoded on demand."""

    def __init__(self, path: Path) -> None:
        import posixpath
        import zipfile
        import xml.etree.ElementTree as ET

        self._ET = ET
        with zipfile.ZipFile(path) as z:
            names = set(z.namelist())
            wbx = ET.fromstring(z.read("xl/workbook.xml"))
            rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
            targets = {r.get("Id"): r.get("Target", "") for r in rels.iter(f"{{{_NS_REL}}}Relationship")}
            self._parts: Dict[str, str] = {}
            for sh in wbx.iter(f"{{{_NS_M}}}sheet"):
                t = targets.get(sh.get(f"{{{_NS_R}}}id"), "")
                if t:
                    self._parts[sh.get("name", "")] = (t.lstrip("/") if t.startswith("/")
                                                        else posixpath.normpath(posixpath.join("xl", t)))
            self._xml = {n: z.read(p) for n, p in self._parts.items() if p in names}
            self._shared: List[str] = []
            if "xl/sharedStrings.xml" in names:
                t_tag, r_tag = f"{{{_NS_M}}}t", f"{{{_NS_M}}}r"
                for si in ET.fromstring(z.read("xl/sharedStrings.xml")).iter(f"{{{_NS_M}}}si"):
                    # plain text, or rich-text runs; phonetic hints (rPh) are not part of the value
                    self._shared.append("".join(x.text or "" for x in si if x.tag == t_tag)
                                        + "".join(t.text or "" for r in si if r.tag == r_tag for t in r.iter(t_tag)))
            self._date_styles = set()
            if "xl/styles.xml" in names:
                from openpyxl.styles.numbers import BUILTIN_FORMATS, is_date_format
                st = ET.fromstring(z.read("xl/styles.xml"))
                custom = {int(f.get("numFmtId", "0")): f.get("formatCode", "") for f in st.iter(f"{{{_NS_M}}}numFmt")}
                xfs = st.find(f"{{{_NS_M}}}cellXfs")
                for i, xf in enumerate(xfs if xfs is not None else []):
                    fid = int(xf.get("numFmtId", "0"))
                    code = custom.get(fid, BUILTIN_FORMATS.get(fid, ""))
                    if code and is_date_format(code):
                        self._date_styles.add(i)
        self._col_index: Dict[str, int] = {}

    @property
    def sheet_names(self) -> List[str]:
        return list(self._parts)

    def row_elements(self, sheet: str) -> Dict[int, Any]:
        """{row number: <row> element} of a sheet (rows without cells are absent)."""
        data = self._xml.get(sheet)
        if data is None:
            return {}
        out: Dict[int, Any] = {}
        n = 0
        for row in self._ET.fromstring(data).iter(f"{{{_NS_M}}}row"):
            n = int(row.get("r") or n + 1)
            out[n] = row
        return out

    def values(self, row: Any, max_col: Optional[int] = None) -> List[Any]:
        """The values of one <row>, as a list indexed by column - 1 (trailing empty cells dropped).
        With max_col, cells past that column are not decoded."""
        from openpyxl.utils.cell import column_index_from_string

        tag_v, tag_is, tag_t = f"{{{_NS_M}}}v", f"{{{_NS_M}}}is", f"{{{_NS_M}}}t"
        out: List[Any] = []
        ci = 0
        for c in row:
            m = _CELL_REF.match(c.get("r") or "")
            if m:
                letters = m.group(1).upper()
                ci = self._col_index.get(letters) or self._col_index.setdefault(letters, column_index_from_string(letters))
            else:
                ci += 1
            if max_col is not None and ci > max_col:
                break
            t = c.get("t", "n")
            val: Any = None
            for ch in c:
                if ch.tag == tag_v and ch.text is not None:
                    txt = ch.text
                    if t == "s":
                        val = self._shared[int(txt)]
                    elif t in ("str", "e", "inlineStr"):
                        val = txt
                    elif t == "b":
                        val = txt.strip() == "1"
                    elif t == "d":
                        val = _iso_datetime(txt)
                    else:
                        num = float(txt) if any(x in txt for x in ".eE") else int(txt)
                        if self._date_styles and int(c.get("s") or 0) in self._date_styles:
                            from openpyxl.utils.datetime import from_excel
                            val = from_excel(num)
                        else:
                            val = num
                elif ch.tag == tag_is:
                    val = "".join(x.text or "" for x in ch.iter(tag_t))
            if val is None:
                continue
            if len(out) < ci:
                out.extend([None] * (ci - len(out)))
            out[ci - 1] = val
        return out


def _iso_datetime(text: str) -> Any:
    try:
        return datetime.datetime.fromisoformat(text.rstrip("Z"))
    except ValueError:
        return text


def _read_sheet_comments(path: Path, sheet_name: str) -> Dict[tuple, str]:
    """{(row, column): text} of the Excel comments of one sheet, read from the .xlsx itself."""
    import posixpath
    import zipfile
    import xml.etree.ElementTree as ET

    from openpyxl.utils.cell import coordinate_from_string, column_index_from_string

    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
          "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
          "rel": "http://schemas.openxmlformats.org/package/2006/relationships"}
    out: Dict[tuple, str] = {}
    try:
        with zipfile.ZipFile(path) as z:
            wbx = ET.fromstring(z.read("xl/workbook.xml"))
            rid = next((s.get(f"{{{ns['r']}}}id") for s in wbx.iter(f"{{{ns['m']}}}sheet") if s.get("name") == sheet_name), None)
            rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
            target = next((r.get("Target") for r in rels.iter(f"{{{ns['rel']}}}Relationship") if r.get("Id") == rid), None)
            if not target:
                return out
            sheet_path = target.lstrip("/") if target.startswith("/") else posixpath.normpath(posixpath.join("xl", target))
            sheet_rels = posixpath.join(posixpath.dirname(sheet_path), "_rels", posixpath.basename(sheet_path) + ".rels")
            if sheet_rels not in z.namelist():
                return out
            for rel in ET.fromstring(z.read(sheet_rels)).iter(f"{{{ns['rel']}}}Relationship"):
                if not rel.get("Type", "").endswith("/comments"):
                    continue
                t = rel.get("Target", "")
                cpath = t.lstrip("/") if t.startswith("/") else posixpath.normpath(posixpath.join(posixpath.dirname(sheet_path), t))
                for cm in ET.fromstring(z.read(cpath)).iter(f"{{{ns['m']}}}comment"):
                    text = "".join(x.text or "" for x in cm.iter(f"{{{ns['m']}}}t")).strip()
                    if text:
                        letters, row = coordinate_from_string(cm.get("ref", "A1").split(":")[0])
                        out[(row, column_index_from_string(letters))] = text
    except (KeyError, zipfile.BadZipFile, ET.ParseError, ValueError):
        return out
    return out


def review_notes(wb: Any) -> Dict[str, Any]:
    """Notes written during the review, for the AI report: {'columns': {column: [notes]},
    'observations': [text]} from the comments and Observations of reviewed Audit rows."""
    out: Dict[str, Any] = {"columns": {}, "observations": []}
    if "Audit" not in wb.sheetnames:
        return out
    ws = wb["Audit"]
    headers = [_cell_text(c.value) for c in ws[1]]
    if "Audit_Status" not in headers:
        return out
    i_status = headers.index("Audit_Status") + 1
    i_obs = headers.index("Observations") + 1 if "Observations" in headers else None
    i_id = headers.index("Audit_ID") + 1 if "Audit_ID" in headers else None
    for r in range(2, ws.max_row + 1):
        if _cell_text(ws.cell(r, i_status).value).upper() not in (STATUS_VERIFIED, STATUS_DIVERGENT):
            continue
        label = _cell_text(ws.cell(r, i_id).value) if i_id else f"Row {r}"
        for c, h in enumerate(headers, 1):
            if not h or h in aldet_shared.ALL_AUDIT_COLUMNS:
                continue
            cm = ws.cell(r, c).comment
            if cm is not None and cm.text.strip():
                out["columns"].setdefault(h, []).append(f"{label}: {cm.text.strip()}")
        if i_obs:
            obs = _cell_text(ws.cell(r, i_obs).value)
            if obs:
                out["observations"].append(f"{label}: {obs}")
    return out


def _evidence_index(xl: "_XlsxReader") -> Dict[tuple, Dict[str, Any]]:
    """{(Article_ID, Record_ID, column name in lower case): Evidence entry} from the Evidence sheet.
    Also keyed with an empty Article_ID, for Audit sheets without that column (Record_ID alone)."""
    rows = xl.row_elements("Evidence")
    if 1 not in rows:
        return {}
    headers = [_cell_text(v) for v in xl.values(rows[1])]
    out: Dict[tuple, Dict[str, Any]] = {}
    for n in sorted(rows):
        if n < 2:
            continue
        vals = xl.values(rows[n])
        ev = {h: (vals[i] if i < len(vals) else None) for i, h in enumerate(headers) if h}
        col = _cell_text(ev.get("Column_Name")).lower()
        rec = _cell_text(ev.get("Record_ID"))
        if not col or not rec:
            continue
        out.setdefault((_cell_text(ev.get("Article_ID")), rec, col), ev)
        out.setdefault(("", rec, col), ev)
    return out
