"""
The Excel workbook and CSV: sheets, styling, summary, review flags and quality report.
"""

import copy
import csv
import datetime
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from aldet_shared import add_audit_sheet, ALL_AUDIT_COLUMNS
from extractor import state
from extractor.util import _to_int
from extractor.console import _banner, _log_warn, _TS, print
from extractor.config import (
    ARTICLE_LEVEL_COLUMN_KEYS, AUDIT_SAMPLE_PERCENT, AUTO_CREATE_NEW_COLUMNS, CANONICAL_HEADERS_DATABASE,
    DEFAULT_MODEL, DEFAULT_PROVIDER, EXCEL_OUTPUT, HEADERS_DICTIONARY, HEADERS_EVIDENCE, HEADERS_SCREENING,
    LOCAL_DICTIONARY_ROWS, OUTLIER_FACTOR, OUTLIER_MIN_VALUES, SCHEMA_ALLOWED_VALUES, SCHEMA_COLUMN_TYPES,
    SCHEMA_MODE, SHEET_THEMES,
)
from extractor.fields import _as_float, _record_label, is_missing_val, normalize_evidence_entry
from extractor.control import is_weaker_model, model_id, sanitize_spreadsheet_cell
from extractor.inputs import normalize_doi, normalize_text_for_matching
from extractor.schema import apply_schema_keys, header_for, sanitize_record
from extractor.evidence import ArticleTexts


def safe_save_workbook(wb: openpyxl.Workbook, excel_path: Path, max_attempts: int = 8) -> None:
    excel_path = Path(excel_path)
    excel_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = excel_path.with_suffix(".tmp.xlsx")
    for attempt in range(1, max_attempts + 1):
        try:
            wb.save(tmp_path)
            os.replace(tmp_path, excel_path)
            return
        except PermissionError:
            print(f"  [Excel Locked] Close '{excel_path.name}' in Excel/LibreOffice to save (Retry {attempt}/{max_attempts} in 5s)...", flush=True)
            time.sleep(5.0)
        except Exception:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
            raise
    fallback_path = excel_path.with_name(f"{excel_path.stem}_unsaved_backup.xlsx")
    wb.save(fallback_path)
    print(f"  [Backup Saved] Saved batch safely to '{fallback_path.name}'.")

def export_database_to_csv(excel_path: Path) -> Optional[Path]:
    excel_path = Path(excel_path)
    if not excel_path.exists():
        return None
    wb = None
    try:
        wb = openpyxl.load_workbook(excel_path, data_only=True, read_only=True)
        if "Database" not in wb.sheetnames:
            return None
        ws = wb["Database"]
        csv_path = excel_path.with_suffix(".csv")
        with open(csv_path, "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.writer(f)
            for row in ws.iter_rows(values_only=True):
                writer.writerow(["" if v is None else sanitize_spreadsheet_cell(v) for v in row])
        return csv_path
    except Exception:
        return None
    finally:
        if wb is not None:
            try:
                wb.close()
            except Exception:
                pass

def update_summary_sheet(wb: openpyxl.Workbook) -> None:
    if "Summary" in wb.sheetnames:
        del wb["Summary"]
    ws_sum = wb.create_sheet("Summary", index=0)

    total_files, main_articles, supp_files = 0, 0, 0
    cat_counts = {"Included": 0, "Review": 0, "Duplicate": 0, "Out of scope": 0, "Pending": 0}
    model_counts: Dict[str, int] = {}
    if "Screening" in wb.sheetnames:
        ws_scr = wb["Screening"]
        scr_hdrs = [c.value for c in ws_scr[1]] if ws_scr.max_row >= 1 else []
        t_idx = scr_hdrs.index("Document_Type") + 1 if "Document_Type" in scr_hdrs else None
        c_idx = scr_hdrs.index("Screening_Category") + 1 if "Screening_Category" in scr_hdrs else None
        m_idx = scr_hdrs.index("Extraction_Model") + 1 if "Extraction_Model" in scr_hdrs else None
        for r in range(2, ws_scr.max_row + 1):
            total_files += 1
            dtype = str(ws_scr.cell(r, t_idx).value or "") if t_idx else ""
            cat = str(ws_scr.cell(r, c_idx).value or "").strip() if c_idx else ""
            if "supplementary" in dtype.lower():
                supp_files += 1
            else:
                main_articles += 1
                if m_idx:
                    m_val = str(ws_scr.cell(r, m_idx).value or "").strip()
                    if m_val and not is_missing_val(m_val):
                        model_counts[m_val] = model_counts.get(m_val, 0) + 1
                for k in cat_counts:
                    if cat.lower() == k.lower():
                        cat_counts[k] += 1
                        break

    n_records = 0
    col_stats: List[Tuple[str, int, int, float]] = []
    if "Database" in wb.sheetnames:
        ws_db = wb["Database"]
        n_records = max(0, ws_db.max_row - 1)
        if ws_db.max_row >= 1:
            for ci, cell in enumerate(ws_db[1], 1):
                cname = str(cell.value or "")
                if not cname:
                    continue
                filled = sum(1 for r in range(2, ws_db.max_row + 1) if not is_missing_val(ws_db.cell(r, ci).value))
                missing = n_records - filled
                pct = round((filled / n_records) * 100.0, 1) if n_records > 0 else 0.0
                col_stats.append((cname, filled, missing, pct))

    audit_total, audit_verified, audit_divergent = 0, 0, 0
    if "Audit" in wb.sheetnames:
        ws_aud = wb["Audit"]
        aud_hdrs = [c.value for c in ws_aud[1]] if ws_aud.max_row >= 1 else []
        st_idx = aud_hdrs.index("Audit_Status") + 1 if "Audit_Status" in aud_hdrs else None
        for r in range(2, ws_aud.max_row + 1):
            audit_total += 1
            st = str(ws_aud.cell(r, st_idx).value or "").strip().upper() if st_idx else ""
            if st == "VERIFIED":
                audit_verified += 1
            elif st == "DIVERGENT":
                audit_divergent += 1

    models_summary = ", ".join(f"{m} ({cnt})" for m, cnt in sorted(model_counts.items(), key=lambda x: -x[1])) if model_counts else "Not recorded"
    flag_counts: Dict[str, int] = {}
    if "Review_Flags" in wb.sheetnames:
        fh = [c.value for c in wb["Review_Flags"][1]]
        if "Check" in fh:
            for fr in wb["Review_Flags"].iter_rows(min_row=2, values_only=True):
                k = str(fr[fh.index("Check")] or "")
                flag_counts[k] = flag_counts.get(k, 0) + 1
    ws_sum.append(["Metric", "Value", "Notes", "Details"])
    for row in [
        ["Last Updated", datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "Automatic timestamp", ""],
        ["AI Model(s) Used", models_summary, "Exact provider / model per extracted article", "Screening & Database"],
        ["Total Files Screened", total_files, f"{main_articles} main article(s) + {supp_files} supplementary file(s)", "Screening sheet"],
        ["Included Articles", cat_counts["Included"], "Primary studies included in Database", "PRISMA Included"],
        ["Excluded - Review", cat_counts["Review"], "Reviews without original eligible data", "PRISMA Excluded"],
        ["Excluded - Duplicate", cat_counts["Duplicate"], "Blocked automatically by DOI / Title", "PRISMA Duplicate"],
        ["Excluded - Out of Scope", cat_counts["Out of scope"], "Outside protocol scope", "PRISMA Excluded"],
        ["Pending Articles", cat_counts["Pending"], "Requires human eligibility review", "Screening sheet"],
        ["Total Records Extracted", n_records, "Total rows in Database", "Database sheet"],
        ["Values Flagged for Review", sum(flag_counts.values()),
         " | ".join(f"{k}: {v}" for k, v in sorted(flag_counts.items())) or "None", "Review_Flags sheet"],
        ["Human Audit Sample", audit_total, f"Verified: {audit_verified} | Divergent: {audit_divergent} | Pending: {max(0, audit_total - audit_verified - audit_divergent)}", "Audit sheet"],
        ["", "", "", ""],
        ["Column_Name", "Filled_Rows", "Missing_NaN_Rows", "Completeness (%)"],
    ]:
        ws_sum.append(row)
    for cname, filled, missing, pct in col_stats:
        ws_sum.append([cname, filled, missing, pct])

_GREEN_VALUES = {"INCLUDED", "COMPLETE", "VERIFIED", "YES", "TEXT_FOUND", "VERIFIED_UNIT_CONVERSION", "TEXT_FOUND_CALCULATED"}
_AMBER_VALUES = {"PENDING", "PENDING_HUMAN", "PARTIAL", "NOT_DEFINED", "VERIFIED_NOT_VERBATIM", "TEXT_NOT_VERBATIM",
                 "VERIFIED_AMBIGUOUS_FORMAT", "FROM_INTRODUCTION", "FIGURE_REVIEW", "TEXT_FOUND_INTERPRETED"}
_ROSE_VALUES = {"DUPLICATE", "OUT OF SCOPE", "FAILED", "DIVERGENT", "CONFLICT", "NOT_FOUND", "VALUE_NOT_IN_EXCERPT", "FROM_REFERENCES"}

def sheet_marks(wb: openpyxl.Workbook) -> Dict[str, Tuple[Any, int, int]]:
    """Per sheet: (sheet, first row not yet written, column count). Lets style_workbook style only new rows."""
    return {ws.title: (ws, ws.max_row + 1, ws.max_column) for ws in wb.worksheets}

def style_workbook(wb: openpyxl.Workbook, styled: Optional[Dict[str, Tuple[Any, int, int]]] = None) -> None:
    """Styles every sheet. With `styled` (from sheet_marks before the rows were added), a sheet that is the
    same object with the same columns keeps the styling saved with it and only its new rows are styled:
    restyling every cell on each save made saving slower with every article."""
    thin_side = Side(style="thin", color="D9E1F2")
    hdr_bottom = Side(style="medium", color="112B44")
    cell_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)
    hdr_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=hdr_bottom)

    header_font = Font(name="Calibri", size=10.5, bold=True, color="FFFFFF")
    body_font = Font(name="Calibri", size=10, color="1F2937")
    nan_font = Font(name="Calibri", size=10, italic=True, color="9CA3AF")
    id_font = Font(name="Calibri", size=10, bold=True, color="1F4E78")

    zebra_fill = PatternFill(start_color="F5F8FC", end_color="F5F8FC", fill_type="solid")
    white_fill = PatternFill(start_color="FFFFFF", end_color="FFFFFF", fill_type="solid")
    fill_green = PatternFill(start_color="E2EFDA", end_color="E2EFDA", fill_type="solid")
    fill_amber = PatternFill(start_color="FFF2CC", end_color="FFF2CC", fill_type="solid")
    fill_rose = PatternFill(start_color="FCE4D6", end_color="FCE4D6", fill_type="solid")
    green_font = Font(name="Calibri", size=10, bold=True, color="274E13")
    amber_font = Font(name="Calibri", size=10, bold=True, color="7F6000")
    rose_font = Font(name="Calibri", size=10, bold=True, color="9C0006")
    db_hdr_fill = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
    audit_suffix_set = set(ALL_AUDIT_COLUMNS)
    wrap_keywords = ("title", "summary", "notes", "definition", "excerpt", "justification", "issues", "description", "discrepancies", "corrected")

    style_cache: Dict[Tuple[str, bool], Any] = {}
    for sheet in wb.worksheets:
        tab_hex, hdr_hex = SHEET_THEMES.get(sheet.title, ("1F4E78", "1F4E78"))
        sheet.sheet_properties.tabColor = tab_hex
        if sheet.max_row < 1 or not sheet.cell(1, 1).value:
            continue

        sheet.freeze_panes = None  # no frozen rows/columns: workbooks scroll freely
        sheet.auto_filter.ref = sheet.dimensions
        sheet.row_dimensions[1].height = 28
        hdr_fill = PatternFill(start_color=hdr_hex, end_color=hdr_hex, fill_type="solid")
        headers = [str(c.value or "") for c in sheet[1]]

        for cell in sheet[1]:
            cell.font = header_font
            cell.fill = (hdr_fill if str(cell.value or "") in audit_suffix_set else db_hdr_fill) if sheet.title == "Audit" else hdr_fill
            cell.border = hdr_border
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

        mark = (styled or {}).get(sheet.title)
        first_row = mark[1] if mark and mark[0] is sheet and mark[2] == sheet.max_column else 2
        center = Alignment(horizontal="center", vertical="center")
        right = Alignment(horizontal="right", vertical="center")
        left = {w: Alignment(horizontal="left", vertical="center", wrap_text=w) for w in (False, True)}
        looks = {  # kind -> (fill, font, alignment); None fill = the row's zebra fill
            "nan": (None, nan_font, center), "green": (fill_green, green_font, center),
            "amber": (fill_amber, amber_font, center), "rose": (fill_rose, rose_font, center),
            "id": (None, id_font, center), "num": (None, body_font, right),
            "text": (None, body_font, left[False]), "wrap": (None, body_font, left[True]),
        }
        col_wrap = [any(k in h.lower() for k in wrap_keywords) for h in headers]
        col_id = [h.lower().endswith("_id") or h.lower() == "database_row" for h in headers]
        n_cols = sheet.max_column
        for r_idx in range(max(first_row, 2), sheet.max_row + 1):
            even = r_idx % 2 == 0
            sheet.row_dimensions[r_idx].height = 22
            for c_idx in range(1, n_cols + 1):
                cell = sheet.cell(r_idx, c_idx)
                val = cell.value
                val_str = str(val).strip() if val is not None else ""
                val_up = val_str.upper()
                if val_str == "NaN" or val is None:
                    kind = "nan"
                elif val_up in _GREEN_VALUES:
                    kind = "green"
                elif val_up in _AMBER_VALUES:
                    kind = "amber"
                elif val_up in _ROSE_VALUES:
                    kind = "rose"
                elif c_idx <= len(headers) and col_id[c_idx - 1]:
                    kind = "id"
                elif isinstance(val, (int, float)):
                    kind = "num"
                else:
                    kind = "wrap" if c_idx <= len(headers) and col_wrap[c_idx - 1] else "text"
                # Setting font/fill/alignment one by one looks each up in the workbook's style tables, which
                # is slow on thousands of cells: style the first cell of each look, then copy its style ids.
                key = (kind, even)
                look = style_cache.get(key)
                if look is None:
                    fill, font, align = looks[kind]
                    cell.border = cell_border
                    cell.fill = fill or (zebra_fill if even else white_fill)
                    cell.font, cell.alignment = font, align
                    style_cache[key] = copy.copy(cell._style)
                else:
                    num_fmt = cell._style.numFmtId if cell._style is not None else 0  # keep the cell's number format
                    cell._style = copy.copy(look)
                    cell._style.numFmtId = num_fmt

        for col in sheet.iter_cols(min_row=1, max_row=min(sheet.max_row, 60)):
            col_idx = col[0].column
            hdr_low = headers[col_idx - 1].lower() if col_idx - 1 < len(headers) else ""
            max_len = max((len(str(c.value or "")) for c in col[:60]), default=10)
            width = min(max(max_len + 4, 22), 46) if any(k in hdr_low for k in wrap_keywords) else min(max(max_len + 4, 14), 34)
            sheet.column_dimensions[get_column_letter(col_idx)].width = width

def ensure_local_dictionary(wb: openpyxl.Workbook, database_headers: List[Any]) -> None:
    """Fills the Dictionary from the protocol (no AI tokens) and documents any column the AI auto-created."""
    if "Dictionary" not in wb.sheetnames:
        wb.create_sheet("Dictionary").append(HEADERS_DICTIONARY)
    ws_dict = wb["Dictionary"]
    headers_dict = [c.value for c in ws_dict[1]]
    existing = {ws_dict.cell(r, 1).value for r in range(2, ws_dict.max_row + 1)}
    local = {row["Column_Name"]: row for row in LOCAL_DICTIONARY_ROWS}
    for col in database_headers:
        if not col or col in existing:
            continue
        if col in local:
            item = local[col]
        elif col == "Extraction_Model":
            item = {"Column_Name": col, "Definition": "Provider / model that produced this record.", "Data_Type": "Text", "Notes": "Added by ALDET"}
        else:
            item = {"Column_Name": col, "Definition": "Column created by the AI during extraction (not defined in the protocol); review before analysis.",
                    "Data_Type": "Text", "Notes": "Auto-created column"}
        ws_dict.append([sanitize_spreadsheet_cell(item.get(h, "NaN")) if not is_missing_val(item.get(h)) else "NaN" for h in headers_dict])
        existing.add(col)

def existing_article_files(wb: openpyxl.Workbook) -> Dict[str, str]:
    """{main article filename: Article_ID} for the articles already written (duplicates excluded)."""
    out: Dict[str, str] = {}
    if "Screening" not in wb.sheetnames:
        return out
    ws = wb["Screening"]
    headers = [c.value for c in ws[1]]
    try:
        f_i, a_i = headers.index("Filename"), headers.index("Article_ID")
    except ValueError:
        return out
    t_i = headers.index("Document_Type") if "Document_Type" in headers else None
    c_i = headers.index("Screening_Category") if "Screening_Category" in headers else None
    for row in ws.iter_rows(min_row=2, values_only=True):
        if t_i is not None and "supplementary" in str(row[t_i] or "").lower():
            continue
        if c_i is not None and str(row[c_i] or "").strip().lower() == "duplicate":
            continue
        fn, aid = str(row[f_i] or "").strip(), str(row[a_i] or "").strip()
        if fn and aid and fn not in out:
            out[fn] = aid
    return out

HEADERS_REVIEW_FLAGS = ["Flag_ID", "Article_ID", "Record_ID", "Column_Name", "Value", "Check", "Detail", "Reviewer_Decision"]

SCHEMA_NOTE_RE = re.compile(r"(?:^|;\s*)([^;:]+?):\s*('([^']*)'\s*is not an allowed value|non-numeric value '([^']*)' removed)")

def rebuild_review_flags(wb: openpyxl.Workbook) -> None:
    """Rewrites the Review_Flags sheet from Database, Evidence and Screening.

    One row per value a person should check, so the review starts from a short list instead of
    every cell. Works for any prompt: numeric columns are the ones whose values are numbers.
      NO_EVIDENCE      numeric value without an Evidence entry for its record and column
      POSSIBLE_UNIT    value 100x above/below the column's median (wrong unit or decimal point?)
      SCHEMA_REMOVED   value outside the allowed vocabulary/type, removed and noted by ALDET
      EVIDENCE_ISSUE   the Evidence entry reports a conflict or does not support the value
      INCOMPLETE       article marked PARTIAL (fewer records extracted than identified)
      WEAKER_MODEL     article extracted by a model weaker than the run's (a backup model after the
                       main model's daily quota ran out)
    The Reviewer_Decision column is kept for flags that are still present."""
    if "Database" not in wb.sheetnames:
        return
    ws_db = wb["Database"]
    hdr = [c.value for c in ws_db[1]]
    if "Record_ID" not in hdr:
        return
    rid_i = hdr.index("Record_ID")
    aid_i = hdr.index("Article_ID") if "Article_ID" in hdr else None
    skip_cols = {"Record_ID", "Article_ID", "Year", "Extraction_Model", "Verification_Status"}
    skip_cols |= {c for c in hdr if c and (str(c).lower() in ARTICLE_LEVEL_COLUMN_KEYS or str(c).endswith("_ID"))}
    notes_cols = [i for i, c in enumerate(hdr) if c in (header_for("Pending_Issues"), header_for("Notes"), "Pending_Issues", "Notes")]
    rows = [r for r in ws_db.iter_rows(min_row=2, values_only=True) if r and r[rid_i]]

    numeric_cols: Dict[int, List[float]] = {}
    for i, c in enumerate(hdr):
        if not c or c in skip_cols or i in notes_cols:
            continue
        if SCHEMA_MODE and c in SCHEMA_COLUMN_TYPES:
            if SCHEMA_COLUMN_TYPES[c] not in ("number", "integer") or SCHEMA_ALLOWED_VALUES.get(c):
                continue
        vals = [_as_float(r[i]) for r in rows if not is_missing_val(r[i])]
        if vals and all(v is not None for v in vals):
            numeric_cols[i] = [v for v in vals if v is not None]

    evidence_keys: set = set()
    ev_issues: List[Tuple[str, str, str, str, str]] = []
    auto_flags: List[Tuple[str, str, str, str, str, str]] = []
    if "Evidence" in wb.sheetnames:
        ws_ev = wb["Evidence"]
        eh = [c.value for c in ws_ev[1]]
        gi = lambda name: eh.index(name) if name in eh else None
        e_r, e_c, e_a = gi("Record_ID"), gi("Column_Name"), gi("Article_ID")
        e_p, e_m, e_v = gi("Pending_Issue"), gi("Missing_Reason"), gi("Original_Value")
        e_k, e_kd = gi("Auto_Check"), gi("Auto_Check_Detail")
        for er in ws_ev.iter_rows(min_row=2, values_only=True):
            if e_r is None or e_c is None:
                break
            rid, col = str(er[e_r] or "").strip(), str(er[e_c] or "").strip()
            evidence_keys.add((rid, col))
            chk = str(er[e_k] or "") if e_k is not None else ""
            if chk in UNVERIFIED_CHECKS or chk == "FIGURE_REVIEW":
                auto_flags.append((str(er[e_a] or "") if e_a is not None else "", rid, col,
                                   str(er[e_v] or "") if e_v is not None else "",
                                   "FIGURE_REVIEW" if chk == "FIGURE_REVIEW" else "UNVERIFIED",
                                   (f"{chk}: " if chk != "FIGURE_REVIEW" else "") + (str(er[e_kd] or "") if e_kd is not None else "")))
            issue = er[e_p] if e_p is not None else None
            reason = str(er[e_m] or "").strip().upper() if e_m is not None else ""
            if not is_missing_val(issue) or reason == "CONFLICT":
                detail = str(issue) if not is_missing_val(issue) else "Evidence reports a CONFLICT"
                ev_issues.append((str(er[e_a] or "") if e_a is not None else "", rid, col,
                                  str(er[e_v] or "") if e_v is not None else "", detail[:300]))

    medians: Dict[int, float] = {}
    for i, vals in numeric_cols.items():
        nz = sorted(abs(v) for v in vals if v)
        if len(nz) >= OUTLIER_MIN_VALUES:
            medians[i] = nz[len(nz) // 2]

    flags: List[List[Any]] = []
    for r in rows:
        rid = str(r[rid_i]).strip()
        aid = str(r[aid_i]).strip() if aid_i is not None else (rid.split("_")[0] if "_" in rid else "")
        for i, vals in numeric_cols.items():
            v = r[i]
            if is_missing_val(v):
                continue
            col = hdr[i]
            if evidence_keys and (rid, col) not in evidence_keys:
                flags.append([aid, rid, col, v, "NO_EVIDENCE", "Numeric value without an Evidence entry"])
            med = medians.get(i)
            fv = _as_float(v)
            if med and fv and (abs(fv) > med * OUTLIER_FACTOR or abs(fv) < med / OUTLIER_FACTOR):
                flags.append([aid, rid, col, v, "POSSIBLE_UNIT",
                              f"{OUTLIER_FACTOR:g}x away from the column median ({med:g}): check unit or decimal point"])
        for ni in notes_cols:
            for m in SCHEMA_NOTE_RE.finditer(str(r[ni] or "")):
                flags.append([aid, rid, m.group(1).strip(), m.group(3) if m.group(3) is not None else m.group(4),
                              "SCHEMA_REMOVED", m.group(2)[:200]])
    for aid, rid, col, val, detail in ev_issues:
        flags.append([aid, rid, col, val, "EVIDENCE_ISSUE", detail])
    for aid, rid, col, val, check, detail in auto_flags:
        flags.append([aid, rid, col, val, check, detail[:300]])
    if "Screening" in wb.sheetnames:
        ws_s = wb["Screening"]
        sh = [c.value for c in ws_s[1]]
        if all(k in sh for k in ("Article_ID", "Processing_Status")):
            for sr in ws_s.iter_rows(min_row=2, values_only=True):
                if str(sr[sh.index("Processing_Status")] or "").upper() == "PARTIAL":
                    if "Document_Type" in sh and "supplementary" in str(sr[sh.index("Document_Type")] or "").lower():
                        continue
                    pend = sr[sh.index("Pending_Issues")] if "Pending_Issues" in sh else ""
                    flags.append([sr[sh.index("Article_ID")], "NaN", "NaN", "NaN", "INCOMPLETE",
                                  str(pend or "Fewer records extracted than identified")[:300]])

    main_model = state.MAIN_MODEL or DEFAULT_MODEL
    em_i = hdr.index("Extraction_Model") if "Extraction_Model" in hdr else None
    if em_i is not None and main_model:
        weak_seen: set = set()
        for r in rows:
            label = str(r[em_i] or "")
            rid = str(r[rid_i]).strip()
            aid = str(r[aid_i]).strip() if aid_i is not None else (rid.split("_")[0] if "_" in rid else rid)
            if aid in weak_seen or not is_weaker_model(label, main_model):
                continue
            weak_seen.add(aid)
            flags.append([aid or "NaN", "NaN", "NaN", "NaN", "WEAKER_MODEL",
                          f"Extracted by {model_id(label)}, weaker than {model_id(main_model)}: check it more "
                          f"carefully, or extract it again with {model_id(main_model)}"])

    decisions: Dict[Tuple[str, str, str, str], Any] = {}
    if "Review_Flags" in wb.sheetnames:
        old = wb["Review_Flags"]
        oh = [c.value for c in old[1]]
        if all(k in oh for k in ("Record_ID", "Column_Name", "Check", "Reviewer_Decision")):
            for orow in old.iter_rows(min_row=2, values_only=True):
                dec = orow[oh.index("Reviewer_Decision")]
                if not is_missing_val(dec):
                    decisions[(str(orow[oh.index("Record_ID")]), str(orow[oh.index("Column_Name")]),
                               str(orow[oh.index("Check")]), str(orow[oh.index("Article_ID")] if "Article_ID" in oh else ""))] = dec
        del wb["Review_Flags"]
    ws_f = wb.create_sheet("Review_Flags")
    ws_f.append(HEADERS_REVIEW_FLAGS)
    for n, (aid, rid, col, val, check, detail) in enumerate(flags, 1):
        dec = decisions.get((str(rid), str(col), check, str(aid)), "NaN")
        ws_f.append([f"FLAG-{n:04d}", aid, rid, col, sanitize_spreadsheet_cell(val if not is_missing_val(val) else "NaN"),
                     check, sanitize_spreadsheet_cell(detail), dec])

UNVERIFIED_CHECKS = {"NOT_FOUND", "VALUE_NOT_IN_EXCERPT", "FROM_REFERENCES", "FROM_INTRODUCTION"}

VERIFIED_CHECKS = {"VERIFIED", "VERIFIED_AMBIGUOUS_FORMAT", "VERIFIED_UNIT_CONVERSION", "VERIFIED_NOT_VERBATIM",
                   "TEXT_FOUND", "TEXT_NOT_VERBATIM", "TEXT_FOUND_CALCULATED"}

HEADERS_QUALITY = [
    "Article_ID", "Filename", "Screening_Category", "Processing_Status", "Records_Identified", "Records_Extracted",
    "Missing_Records", "Filled_Cells_pct", "Empty_Columns_n", "Empty_Columns", "Numeric_Values", "With_Evidence",
    "Verified_in_Text", "Not_Verified", "Figure_Review", "Review_Flags", "AI_Requests", "AI_Tokens", "Extraction_Model",
]

QUALITY_SKIP_COLUMNS = {"record_id", "article_id", "source_file", "supplements_consulted", "extraction_model",
                        "verification_status", "pending_issues", "notes", "original_code", "original_sample_code",
                        "record_category", "formulation_description"}

def append_quality_row(wb: openpyxl.Workbook, article_id: str, filename: str, category: str, status: str,
                       identified: int, records: List[Dict[str, Any]], missing_labels: List[str],
                       cost: Any, model_label: str) -> None:
    """One Quality_Report row per article: completeness, fill rate, Evidence checked in the text, flags, cost."""
    if "Quality_Report" not in wb.sheetnames:
        wb.create_sheet("Quality_Report").append(HEADERS_QUALITY)
    ws = wb["Quality_Report"]
    data_cols = [c for c in [x.value for x in wb["Database"][1]]
                 if c and str(c).lower() not in QUALITY_SKIP_COLUMNS and str(c).lower() not in ARTICLE_LEVEL_COLUMN_KEYS
                 and not str(c).endswith("_ID")]
    filled = sum(1 for r in records for c in data_cols if not is_missing_val(r.get(c)))
    total = len(records) * len(data_cols)
    empty = [c for c in data_cols if records and all(is_missing_val(r.get(c)) for r in records)]
    numeric = sum(1 for r in records for c in data_cols if _as_float(r.get(c)) is not None)

    ids = {str(r.get("Record_ID")) for r in records}
    with_ev, verified, unverified, figure = set(), 0, 0, 0
    if "Evidence" in wb.sheetnames:
        eh = [c.value for c in wb["Evidence"][1]]
        if "Record_ID" in eh and "Column_Name" in eh:
            ri, ci = eh.index("Record_ID"), eh.index("Column_Name")
            ki = eh.index("Auto_Check") if "Auto_Check" in eh else None
            for er in wb["Evidence"].iter_rows(min_row=2, values_only=True):
                if str(er[ri]) not in ids:
                    continue
                with_ev.add((str(er[ri]), str(er[ci])))
                chk = str(er[ki] or "") if ki is not None else ""
                verified += chk in VERIFIED_CHECKS
                unverified += chk in UNVERIFIED_CHECKS
                figure += chk == "FIGURE_REVIEW"
    numeric_with_ev = sum(1 for r in records for c in data_cols
                          if _as_float(r.get(c)) is not None and (str(r.get("Record_ID")), c) in with_ev)
    n_flags = 0
    if "Review_Flags" in wb.sheetnames:
        fh = [c.value for c in wb["Review_Flags"][1]]
        if "Article_ID" in fh:
            n_flags = sum(1 for fr in wb["Review_Flags"].iter_rows(min_row=2, values_only=True)
                          if str(fr[fh.index("Article_ID")] or "") == article_id)
    if "(cache)" in str(model_label):
        req, tok = "0 (cache)", 0
    elif isinstance(cost, dict):
        req, tok = cost.get("requests", "NaN"), cost.get("tokens") or "NaN"
    else:
        req, tok = "NaN", "NaN"
    ws.append([
        article_id, sanitize_spreadsheet_cell(filename), category, status, identified, len(records),
        sanitize_spreadsheet_cell("; ".join(missing_labels)[:1000]) if missing_labels else "None",
        round(100.0 * filled / total, 1) if total else "NaN", len(empty),
        sanitize_spreadsheet_cell(", ".join(empty)[:1000]) if empty else "None",
        numeric, numeric_with_ev, verified, unverified, figure, n_flags, req, tok, sanitize_spreadsheet_cell(model_label),
    ])

class ExcelManager:
    def __init__(self, excel_path: str = EXCEL_OUTPUT):
        self.excel_path = Path(excel_path)
        self.init_workbook()

    def init_workbook(self):
        self.excel_path.parent.mkdir(parents=True, exist_ok=True)
        if not self.excel_path.exists():
            wb = openpyxl.Workbook()
            ws_base = wb.active
            ws_base.title = "Database"
            base_hdrs = list(CANONICAL_HEADERS_DATABASE)
            if "Extraction_Model" not in base_hdrs:
                base_hdrs.append("Extraction_Model")
            ws_base.append(base_hdrs)
            wb.create_sheet("Dictionary").append(HEADERS_DICTIONARY)
            ensure_local_dictionary(wb, base_hdrs)
            wb.create_sheet("Screening").append(HEADERS_SCREENING)
            wb.create_sheet("Evidence").append(HEADERS_EVIDENCE)
            update_summary_sheet(wb)
            style_workbook(wb)
            safe_save_workbook(wb, self.excel_path)

    def _get_next_article_id(self, wb: openpyxl.Workbook) -> str:
        max_num = 0
        for sheet_name in ("Screening", "Database"):
            if sheet_name not in wb.sheetnames:
                continue
            ws = wb[sheet_name]
            if ws.max_row < 2:
                continue
            headers = [c.value for c in ws[1]]
            if "Article_ID" not in headers:
                continue
            ci = headers.index("Article_ID") + 1
            for r in range(2, ws.max_row + 1):
                m = re.match(r'^ART-(\d+)$', str(ws.cell(r, ci).value or "").strip())
                if m:
                    max_num = max(max_num, int(m.group(1)))
        return f"ART-{max_num + 1:03d}"

    def _find_duplicate_article(self, wb: openpyxl.Workbook, doi: str, title: str) -> Optional[str]:
        norm_doi = normalize_doi(doi)
        norm_title = normalize_text_for_matching(title)
        for sheet_name, title_col in (("Database", header_for("Article_Title")), ("Screening", "Title")):
            if sheet_name not in wb.sheetnames:
                continue
            ws = wb[sheet_name]
            if ws.max_row < 2:
                continue
            headers = [c.value for c in ws[1]]
            id_idx = headers.index("Article_ID") + 1 if "Article_ID" in headers else None
            doi_idx = headers.index("DOI") + 1 if "DOI" in headers else None
            tit_idx = headers.index(title_col) + 1 if title_col in headers else None
            type_idx = headers.index("Document_Type") + 1 if "Document_Type" in headers else None
            if not id_idx:
                continue
            for r in range(2, ws.max_row + 1):
                if type_idx and str(ws.cell(r, type_idx).value or "") == "Supplementary material":
                    continue
                ex_id = str(ws.cell(r, id_idx).value or "").strip()
                if not ex_id or ex_id == "NaN":
                    continue
                if norm_doi and doi_idx and normalize_doi(ws.cell(r, doi_idx).value) == norm_doi:
                    return ex_id
                if len(norm_title) >= 25 and tit_idx and normalize_text_for_matching(ws.cell(r, tit_idx).value) == norm_title:
                    return ex_id
        return None

    def _find_article_by_file(self, wb: openpyxl.Workbook, filename: str) -> Optional[str]:
        """Article_ID of the main article already written from this same file, if any."""
        return existing_article_files(wb).get(filename)

    def _remove_article(self, wb: openpyxl.Workbook, article_id: str) -> None:
        """Deletes every row of an article (Database, Screening, Evidence, Review_Flags)."""
        for name in ("Database", "Screening", "Evidence", "Review_Flags", "Quality_Report"):
            if name not in wb.sheetnames:
                continue
            ws = wb[name]
            headers = [c.value for c in ws[1]]
            if "Article_ID" in headers:
                col, match = headers.index("Article_ID") + 1, (lambda v: v == article_id)
            elif "Record_ID" in headers:  # schema prompts: Database has no Article_ID, Record_ID = ART-xxx_FORM-yyy
                col, match = headers.index("Record_ID") + 1, (lambda v: v.startswith(article_id + "_") or v == article_id)
            else:
                continue
            for r in range(ws.max_row, 1, -1):
                if match(str(ws.cell(r, col).value or "").strip()):
                    ws.delete_rows(r)

    def append_data(self, extraction_result: Dict[str, Any], main_path: Path, supplement_paths: List[Path], model_used: str = ""):
        wb = openpyxl.load_workbook(self.excel_path)
        marks: Optional[Dict[str, Tuple[Any, int, int]]] = sheet_marks(wb)
        model_label = model_used or _TS.last_used_model or f"{DEFAULT_PROVIDER} / {DEFAULT_MODEL}"
        try:
            raw_records = extraction_result.get("Database", [])
            if not isinstance(raw_records, list):
                raw_records = []
            first_rec = raw_records[0] if raw_records else {}

            scr_raw = extraction_result.get("Screening", [])
            scr_entries = [scr_raw] if isinstance(scr_raw, dict) else (scr_raw if isinstance(scr_raw, list) else [])
            main_scr = next((t for t in scr_entries if t.get("Document_Type") == "Main article" or t.get("Filename") == main_path.name), None) or (scr_entries[0] if scr_entries else {})

            default_title = first_rec.get("Article_Title") or main_scr.get("Title") or "NaN"
            default_doi = first_rec.get("DOI") or main_scr.get("DOI") or "NaN"
            supp_str = "; ".join([s.name for s in supplement_paths]) if supplement_paths else "NaN"

            duplicate_of_id = (self._find_article_by_file(wb, main_path.name)
                               or self._find_duplicate_article(wb, str(default_doi), str(default_title)))
            version_note = ""
            if duplicate_of_id and state.ON_DUPLICATE == "replace":
                self._remove_article(wb, duplicate_of_id)
                marks = None  # rows were removed: the zebra stripes shift, so restyle everything
                canonical_article_id, duplicate_of_id = duplicate_of_id, None
                version_note = "Replaced the earlier extraction of this article"
            else:
                canonical_article_id = self._get_next_article_id(wb)
                if duplicate_of_id and state.ON_DUPLICATE == "version":
                    version_note = f"New version of {duplicate_of_id} (same article extracted again)"
                    duplicate_of_id = None
            scr_cat = "Included" if state.SKIP_SCREENING else str(main_scr.get("Screening_Category") or "Included").strip()

            if duplicate_of_id:
                scr_cat, raw_records = "Duplicate", []
            elif scr_cat.lower() in ("out of scope", "review", "duplicate"):
                raw_records = []

            raw_records = [apply_schema_keys(r) for r in raw_records if isinstance(r, dict)]
            article_cols = [c for c in CANONICAL_HEADERS_DATABASE if c.lower() in ARTICLE_LEVEL_COLUMN_KEYS]
            if raw_records:
                first_vals = {c: raw_records[0].get(c) for c in article_cols if not is_missing_val(raw_records[0].get(c))}
                for raw_r in raw_records:
                    for c, v in first_vals.items():
                        if is_missing_val(raw_r.get(c)):
                            raw_r[c] = v
            got_labels = {_record_label(r) for r in raw_records if _record_label(r)}
            listed = main_scr.get("Records_List") if isinstance(main_scr.get("Records_List"), list) else []
            missing_labels = [str(x).strip() for x in listed if str(x).strip() and str(x).strip() not in got_labels]
            for raw_r in raw_records:
                if "Record_Label" not in CANONICAL_HEADERS_DATABASE:
                    raw_r.pop("Record_Label", None)

            records, id_rec_map = [], {}
            for idx, raw_r in enumerate(raw_records, 1):
                old_r_id = str(raw_r.get("Record_ID", "")).strip()
                san = sanitize_record(raw_r, canonical_article_id, idx)
                if old_r_id:
                    id_rec_map[old_r_id] = san["Record_ID"]
                records.append(san)

            identified = max(_to_int(extraction_result.get("_identified")), _to_int(main_scr.get("Records_Identified")))
            records_identified = max(identified, len(records))
            excluded = duplicate_of_id or scr_cat.lower() in ("out of scope", "review", "duplicate")
            is_partial = not excluded and (len(records) < identified or (bool(extraction_result.get("_truncated")) and identified == 0))
            processing_status = "PARTIAL" if is_partial else "COMPLETE"
            pending_issues = main_scr.get("Pending_Issues") or "None"
            if version_note:
                pending_issues = version_note if str(pending_issues).strip() in ("", "None", "NaN") else f"{pending_issues}; {version_note}"
            if is_partial:
                note = (f"Only {len(records)} of {identified} identified records were extracted (AI output limit)"
                        if identified else "AI response was cut by the output limit; records may be missing")
                pending_issues = note if str(pending_issues).strip() in ("", "None", "NaN") else f"{pending_issues}; {note}"

            ws_scr = wb["Screening"]
            headers_scr = [c.value for c in ws_scr[1]]
            if "Extraction_Model" not in headers_scr:
                headers_scr.append("Extraction_Model")
                ws_scr.cell(row=1, column=len(headers_scr), value="Extraction_Model")
                for prev_r in range(2, ws_scr.max_row + 1):
                    ws_scr.cell(row=prev_r, column=len(headers_scr), value="NaN")
            main_scr.update({
                "Filename": main_path.name,
                "Document_ID": canonical_article_id,
                "Article_ID": canonical_article_id,
                "Document_Type": "Main article",
                "Title": default_title if not is_missing_val(default_title) else "NaN",
                "DOI": default_doi if not is_missing_val(default_doi) else "NaN",
                "Main_Document": main_path.name,
                "Expected_Supplements": main_scr.get("Expected_Supplements") or ("Yes" if supplement_paths else "Not reported"),
                "Available_Supplements": supp_str if supplement_paths else "No",
                "Screening_Category": scr_cat,
                "Justification": f"Duplicate of {duplicate_of_id}" if duplicate_of_id else (main_scr.get("Justification") or "Primary study within scope"),
                "Canonical_ID": duplicate_of_id or canonical_article_id,
                "Processing_Status": processing_status,
                "Records_Identified": records_identified,
                "Records_Extracted": len(records),
                "Extraction_Model": model_label,
                "Pending_Issues": pending_issues,
            })
            ws_scr.append([sanitize_spreadsheet_cell(main_scr.get(h, "NaN")) if not is_missing_val(main_scr.get(h)) else "NaN" for h in headers_scr])

            for s_idx, s_path in enumerate(supplement_paths, 1):
                supp_entry = {
                    "Document_ID": f"{canonical_article_id}-SUPP-{s_idx:02d}",
                    "Article_ID": canonical_article_id,
                    "Filename": s_path.name,
                    "Document_Type": "Supplementary material",
                    "Title": f"Supplementary Material of: {default_title}",
                    "DOI": default_doi if not is_missing_val(default_doi) else "NaN",
                    "Main_Document": main_path.name,
                    "Expected_Supplements": "Not applicable",
                    "Available_Supplements": "Available and consulted",
                    "Screening_Category": scr_cat,
                    "Justification": f"Linked supplement analyzed jointly with {canonical_article_id}",
                    "Canonical_ID": duplicate_of_id or canonical_article_id,
                    "Processing_Status": processing_status,
                    "Records_Identified": records_identified,
                    "Records_Extracted": len(records),
                    "Extraction_Model": model_label,
                    "Pending_Issues": "None",
                }
                ws_scr.append([sanitize_spreadsheet_cell(supp_entry.get(h, "NaN")) for h in headers_scr])

            ws_base = wb["Database"]
            headers_base = [c.value for c in ws_base[1]]
            if "Extraction_Model" not in headers_base:
                headers_base.append("Extraction_Model")
                ws_base.cell(row=1, column=len(headers_base), value="Extraction_Model")
                for prev_r in range(2, ws_base.max_row + 1):
                    ws_base.cell(row=prev_r, column=len(headers_base), value="NaN")
            if records:
                if AUTO_CREATE_NEW_COLUMNS:
                    for rec in records:
                        for k in rec.keys():
                            if k not in headers_base:
                                headers_base.append(k)
                                ws_base.cell(row=1, column=len(headers_base), value=sanitize_spreadsheet_cell(k))
                                for prev_r in range(2, ws_base.max_row + 1):
                                    ws_base.cell(row=prev_r, column=len(headers_base), value="NaN")
                for rec in records:
                    rec[header_for("Source_File")] = main_path.name
                    rec[header_for("Supplements_Consulted")] = supp_str
                    rec["Extraction_Model"] = model_label
                    row_data = []
                    for h in headers_base:
                        val = rec.get(h, "NaN")
                        if is_missing_val(val):
                            row_data.append("NaN")
                        elif isinstance(val, (int, float)):
                            row_data.append(val)
                        elif isinstance(val, str):
                            vc = val.strip()
                            try:
                                row_data.append(float(vc) if "." in vc else int(vc))
                            except ValueError:
                                row_data.append(sanitize_spreadsheet_cell(vc))
                        else:
                            row_data.append(sanitize_spreadsheet_cell(str(val)))
                    ws_base.append(row_data)

            ensure_local_dictionary(wb, [c.value for c in wb["Database"][1]])

            ws_evid = wb["Evidence"]
            headers_evid = [c.value for c in ws_evid[1]]
            evid_entries = extraction_result.get("Evidence", [])
            for extra_h in ("Auto_Check", "Auto_Check_Detail"):
                if extra_h not in headers_evid:
                    headers_evid.append(extra_h)
                    ws_evid.cell(row=1, column=len(headers_evid), value=extra_h)
            rec_by_id = {str(r.get("Record_ID")): r for r in records}
            texts: Optional[ArticleTexts] = None
            if isinstance(evid_entries, list) and evid_entries and not duplicate_of_id:
                try:
                    texts = ArticleTexts(main_path, supplement_paths)
                except Exception:
                    texts = None
            if isinstance(evid_entries, list) and not duplicate_of_id:
                next_ev = ws_evid.max_row
                for ev in [normalize_evidence_entry(e) for e in evid_entries if isinstance(e, dict)]:
                    ev["Evidence_ID"] = f"EV-{next_ev:04d}"
                    next_ev += 1
                    ev["Article_ID"] = canonical_article_id
                    old_r = str(ev.get("Record_ID", "")).strip()
                    if old_r in id_rec_map:
                        ev["Record_ID"] = id_rec_map[old_r]
                    if SCHEMA_MODE and not is_missing_val(ev.get("Column_Name")):
                        ev["Column_Name"] = header_for(str(ev["Column_Name"]).strip())
                    if is_missing_val(ev.get("Filename")):
                        ev["Filename"] = main_path.name
                    rec_val = rec_by_id.get(str(ev.get("Record_ID")), {}).get(str(ev.get("Column_Name")))
                    if is_missing_val(rec_val):
                        rec_val = ev.get("Recorded_Value")
                    if texts is not None:
                        try:
                            ev["Auto_Check"], ev["Auto_Check_Detail"] = texts.check(ev, rec_val)
                        except Exception:
                            ev["Auto_Check"], ev["Auto_Check_Detail"] = "NOT_CHECKED", "Check failed"
                    ws_evid.append([sanitize_spreadsheet_cell(ev.get(h, "NaN")) if not is_missing_val(ev.get(h)) else "NaN" for h in headers_evid])

            try:
                rebuild_review_flags(wb)
            except Exception as flag_err:  # the flags are a help for review: never lose an article over them
                _log_warn("Review flags not updated", str(flag_err)[:160])
            if duplicate_of_id or scr_cat.lower() in ("out of scope", "review", "duplicate"):
                missing_labels = []
            try:
                append_quality_row(wb, canonical_article_id, main_path.name, scr_cat, processing_status,
                                   records_identified, records, missing_labels, extraction_result.get("_cost"), model_label)
            except Exception as q_err:
                _log_warn("Quality report not updated", str(q_err)[:160])
            update_summary_sheet(wb)
            style_workbook(wb, marks)
            safe_save_workbook(wb, self.excel_path)
        finally:
            wb.close()
        export_database_to_csv(self.excel_path)

def sample_human_verification(excel_path: str = EXCEL_OUTPUT, seed: int = 42, percent: int = AUDIT_SAMPLE_PERCENT):
    """Generates the 'Audit' sheet containing FULL copied Database rows + brown-headed audit columns."""
    if not os.path.exists(excel_path):
        print("[Audit] Excel output file has not been created yet.")
        return

    wb = openpyxl.load_workbook(excel_path)
    try:
        n_total, sampled = add_audit_sheet(wb, percent, seed)
        if not n_total:
            print("[Audit] No records found in Database for audit sampling.")
            return
        update_summary_sheet(wb)
        style_workbook(wb)
        safe_save_workbook(wb, Path(excel_path))
    finally:
        wb.close()
    export_database_to_csv(Path(excel_path))

    print()
    _banner(
        f"{percent}% HUMAN AUDIT SAMPLING SAVED",
        f"Sheet: 'Audit'  ·  Total Database rows: {n_total}  ·  Sampled: {len(sampled)}  ·  Seed: {seed}",
        badge="AUDIT",
    )
    print()
