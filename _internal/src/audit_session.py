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
        import openpyxl

        self.path = Path(path)
        self.articles_dir = Path(articles_dir)
        wb = openpyxl.load_workbook(self.path)
        try:
            if "Audit" not in wb.sheetnames or "Database" not in wb.sheetnames:
                raise ValueError("This workbook has no Audit sheet yet. Click Create Audit Sheet first.")
            ws_au, ws_db = wb["Audit"], wb["Database"]
            au_headers = [_cell_text(c.value) for c in ws_au[1]]
            db_headers = [_cell_text(c.value) for c in ws_db[1]]
            missing = [h for h in ("Audit_Status",) if h not in au_headers]
            if missing:
                raise ValueError("The Audit sheet has no Audit_Status column. Click Create Audit Sheet to make a new one.")
            self.columns = [h for h in au_headers if h and h not in aldet_shared.ALL_AUDIT_COLUMNS]
            self._au_col = {h: i + 1 for i, h in enumerate(au_headers) if h}
            db_col = {h: i + 1 for i, h in enumerate(db_headers) if h}
            self.source_col = _find_header(self.columns, "Source_File")
            self.supp_col = _find_header(self.columns, "Supplements_Consulted")
            self.article_col = _find_header(self.columns, "Article_ID")
            self.record_col = _find_header(self.columns, "Record_ID")

            # Database rows by (Article_ID, Record_ID), as Column Accuracy matches them.
            by_key: Dict[tuple, int] = {}
            a_db, r_db = db_col.get(self.article_col or ""), db_col.get(self.record_col or "")
            if r_db:
                for r in range(2, ws_db.max_row + 1):
                    k = (_cell_text(ws_db.cell(r, a_db).value) if a_db else "", _cell_text(ws_db.cell(r, r_db).value))
                    if k[1]:
                        by_key.setdefault(k, r)

            self.rows: List[AuditRow] = []
            for r in range(2, ws_au.max_row + 1):
                vals = {h: ws_au.cell(r, c).value for h, c in self._au_col.items()}
                if not any(_cell_text(v) for h, v in vals.items() if h in self.columns):
                    continue
                key = (_cell_text(vals.get(self.article_col)) if self.article_col else "",
                       _cell_text(vals.get(self.record_col)) if self.record_col else "")
                db_r = by_key.get(key) if key[1] else None
                if db_r is None:
                    m = re.search(r"\d+", _cell_text(vals.get("Database_Row")))
                    db_r = int(m.group()) if m and int(m.group()) <= ws_db.max_row else None
                original = ({h: ws_db.cell(db_r, db_col[h]).value for h in self.columns if h in db_col}
                            if db_r else {})
                for h in self.columns:
                    original.setdefault(h, vals.get(h))
                notes = {}
                for h in self.columns:
                    cm = ws_au.cell(r, self._au_col[h]).comment
                    if cm is not None and cm.text.strip():
                        notes[h] = cm.text.strip()
                date_v = vals.get("Audit_Date")
                self.rows.append(AuditRow(
                    sheet_row=r,
                    audit_id=_cell_text(vals.get("Audit_ID")) or f"Row {r}",
                    db_row=db_r,
                    status=_cell_text(vals.get("Audit_Status")).upper() or STATUS_PENDING,
                    date=date_v.strftime("%Y-%m-%d") if hasattr(date_v, "strftime") else _cell_text(date_v),
                    observation=_cell_text(vals.get("Observations")),
                    original=original,
                    values={h: vals.get(h) for h in self.columns},
                    notes=notes,
                ))
        finally:
            wb.close()

    # ------------------------------------------------------------------ files of a row
    def files_for(self, row: AuditRow) -> List[Path]:
        """The row's main article first, then its supplements (only files that exist in Articles/)."""
        if not self.articles_dir.is_dir():
            return []
        present = {p.name: p for p in self.articles_dir.iterdir() if p.is_file() and not p.name.startswith((".", "~$"))}
        by_lower = {n.lower(): p for n, p in present.items()}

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
            links = filenames.match_supplements(sorted(present))
            for s, m in sorted(links.items()):
                if m == main.name and present[s] not in out:
                    out.append(present[s])
        return out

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
    def save(self) -> int:
        """Writes the changed rows into the workbook (atomic replace). Returns how many rows were written.
        Raises PermissionError when the file is open in Excel; the changes are kept for a new try."""
        dirty = [r for r in self.rows if r.dirty]
        if not dirty:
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
            for row in dirty:
                r = row.sheet_row
                for h in self.columns:
                    if h not in col:
                        continue
                    cell = ws.cell(r, col[h])
                    if _cell_text(cell.value) != _cell_text(row.values.get(h)):
                        cell.value = row.values.get(h)
                    note = row.notes.get(h, "")
                    old = cell.comment.text.strip() if cell.comment is not None else ""
                    if note != old:
                        cell.comment = Comment(note, NOTE_AUTHOR, width=320, height=120) if note else None
                ws.cell(r, col["Audit_Status"], row.status)
                ws.cell(r, col["Audit_Date"], row.date or None)
                ws.cell(r, col["Observations"], row.observation or None)
            tmp = self.path.with_suffix(".tmp.xlsx")
            try:
                wb.save(tmp)
                os.replace(tmp, self.path)
            finally:
                if tmp.exists():
                    tmp.unlink(missing_ok=True)
        finally:
            wb.close()
        for row in dirty:
            row.dirty = False
        return len(dirty)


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
