"""
Helpers shared by ALDET's interface and the extraction engine (extractor/engine.py),
so both sides apply exactly the same rules.
Standard library only, except add_audit_sheet() (openpyxl, imported lazily).
"""

import math
import random
import re
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

# ------------------------------------------------------------------ secrets

_SECRET_PATTERNS = [
    re.compile(r"AIza[0-9A-Za-z_\-]{20,}"),
    re.compile(r"sk-(?:ant-|proj-|or-v1-)?[A-Za-z0-9_\-]{16,}"),
    re.compile(r"(?:xai-|gsk_)[A-Za-z0-9_\-]{16,}"),
    re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9_\-\.=]+"),
    re.compile(r"(?i)(x-api-key['\"]?\s*[:=]\s*['\"]?)[A-Za-z0-9_\-\.=]+"),
    re.compile(r"(?i)([?&](?:api_)?key=)[A-Za-z0-9_\-\.]+"),
]


def redact_secrets(text: Any) -> str:
    """Redacts API keys, bearer tokens, and URL key parameters before display or logging."""
    s = str(text or "")
    for pat in _SECRET_PATTERNS:
        s = pat.sub(r"\1[REDACTED]" if pat.groups else "[REDACTED]", s)
    return s


def validate_http_url(url: str) -> bool:
    """Allows only http(s) endpoints with a host (no file:// or other schemes)."""
    try:
        parsed = urlparse((url or "").strip())
    except ValueError:
        return False
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


# ------------------------------------------------------------------ Word files

MAX_DOCX_XML_BYTES = 20 * 1024 * 1024  # safety cap against malformed / zip-bomb .docx files


def read_docx_xml_safely(docx_path: Path, max_bytes: int = MAX_DOCX_XML_BYTES) -> bytes:
    """Reads word/document.xml from a .docx archive with a decompressed size cap."""
    with zipfile.ZipFile(docx_path) as zf:
        info = zf.getinfo("word/document.xml")
        if info.file_size > max_bytes:
            raise ValueError(f"DOCX XML payload in '{Path(docx_path).name}' exceeds {max_bytes // (1024 * 1024)} MB safety limit.")
        return zf.read(info)


# ------------------------------------------------------------------ supplementary files
# A file in Articles/ is supplementary material when its name contains one of these
# markers. The explicit, recommended marker is "<article name>_supplement" (then
# _supplement_2, _supplement_3 ...).

SUPPLEMENT_MARKER = "_supplement"
SUPPLEMENTARY_PATTERNS = [
    # A supplement word as a marker: at the start or the end of the name (optionally numbered),
    # "supplementary" anywhere, or "supplement" followed by figures/tables/data/material...
    # A title such as "Dietary_supplement_use" or "Water_supply" is NOT a supplement.
    r'^(?:supplement|suppl|supp|si|esm)(?:[_\-. ]|\d|$)',
    r'(?:^|[_\-. ])(?:supplementary|supplement|suppl|supp|si|esm)(?:[_\-. ]*\d+)?\.[a-z0-9]{1,5}$',
    r'(?:^|[_\-. ])(?:supplementary|supplementar[a-z]*|suplementar[a-z]*)(?:[_\-. ]|$)',  # en/pt/es adjective forms
    r'(?:^|[_\-. ])(?:supplement|suppl|supp)[_\-. ]*(?:figures?|tables?|data|materials?|info|information|files?|s?\d+)(?:[_\-. ]|$)',
    r'supporting[_\-. ]*info',
    r'(?:^|[_\-. ])mmc\d+\.',   # Elsevier: 1-s2.0-...-mmc1.pdf
    r'moesm\d',                  # Springer: ..._MOESM1_ESM.pdf
]


def is_supplement_name(name: str) -> bool:
    low = name.lower()
    return any(re.search(p, low) for p in SUPPLEMENTARY_PATTERNS)


# ------------------------------------------------------------------ audit sheet

AUDIT_COLUMNS = ["Audit_ID", "Database_Row", "Audit_Status", "Audit_Date", "Observations"]
# Audit columns of workbooks made by older versions: still styled and skipped as audit columns.
LEGACY_AUDIT_COLUMNS = ["Sampling_Rule", "Reviewer_Name", "Discrepancies_Found", "Corrected_Values_or_Notes"]
ALL_AUDIT_COLUMNS = set(AUDIT_COLUMNS) | set(LEGACY_AUDIT_COLUMNS)


def add_audit_sheet(wb: Any, percent: int, seed: int) -> Tuple[int, List[Dict[str, Any]]]:
    """Replaces the workbook's 'Audit' sheet with a random sample of ceil(percent% x N) full
    'Database' rows, in random order, plus the audit columns (PENDING / VERIFIED / DIVERGENT dropdown).
    Every Database column is copied, including cells past the last named header.
    Returns (number of Database records, sampled records); writes nothing if there are none."""
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.datavalidation import DataValidation

    ws_base = wb["Database"]
    # Last column holding anything (header or value): trailing formatted-but-empty columns are left out.
    n_cols = 0
    for row in ws_base.iter_rows(min_row=1, max_row=ws_base.max_row):
        for cell in reversed(row):
            if cell.value is not None and str(cell.value).strip() != "":
                n_cols = max(n_cols, cell.column)
                break
    db_headers = [ws_base.cell(1, c).value for c in range(1, n_cols + 1)]
    db_headers = [h if h is not None and str(h).strip() else f"Column_{c}" for c, h in enumerate(db_headers, 1)]
    id_rec_idx = db_headers.index("Record_ID") if "Record_ID" in db_headers else 1
    id_art_idx = db_headers.index("Article_ID") if "Article_ID" in db_headers else 0

    records: List[Dict[str, Any]] = []
    for r in range(2, ws_base.max_row + 1):
        row_vals = [ws_base.cell(r, c).value for c in range(1, len(db_headers) + 1)]
        if any(v is not None and str(v).strip() not in ("", "NaN") for v in row_vals):
            records.append({
                "row": r,
                "Article_ID": str(row_vals[id_art_idx] or "") if id_art_idx < len(row_vals) else "",
                "Record_ID": str(row_vals[id_rec_idx] or "") if id_rec_idx < len(row_vals) else "",
                "values": row_vals,
            })
    if not records:
        return 0, []

    n_total = len(records)
    # random.sample returns the records in random order; they are not re-sorted, so the reviewer
    # does not check them in extraction order. Database_Row links each one back to its row.
    sampled = random.Random(seed).sample(records, min(math.ceil((percent / 100.0) * n_total), n_total))

    if "Audit" in wb.sheetnames:
        del wb["Audit"]
    ws_audit = wb.create_sheet("Audit")
    audit_headers = list(db_headers) + AUDIT_COLUMNS
    ws_audit.append(audit_headers)
    for idx, rec in enumerate(sampled, 1):
        ws_audit.append(list(rec["values"]) + [f"AUD-{idx:03d}", f"Row {rec['row']}", "PENDING", "", ""])

    dv = DataValidation(type="list", formula1='"PENDING,VERIFIED,DIVERGENT"', allow_blank=False)
    ws_audit.add_data_validation(dv)
    status_col = get_column_letter(audit_headers.index("Audit_Status") + 1)
    dv.add(f"{status_col}2:{status_col}{ws_audit.max_row}")
    return n_total, sampled


# ------------------------------------------------------------------ column accuracy (pilot)
# The reviewer corrects wrong cells directly in the Audit row (a copy of the Database row)
# and sets Audit_Status to VERIFIED or DIVERGENT. Each audited cell is then compared with
# the original Database cell, which gives the AI's accuracy per column.

ACCURACY_SHEET = "Column_Accuracy"
ACCURACY_HEADERS = [
    "Column", "Audited_records", "Accuracy_%", "Correct_value", "Correct_empty",
    "Wrong_value", "Missed", "Invented", "Examples",
]
# Columns that are identifiers, provenance or free notes: not a measure of extraction accuracy.
_ACCURACY_SKIP = {
    "article_id", "record_id", "source_file", "supplements_consulted", "extraction_model",
    "verification_status", "pending_issues", "notes", "article_summary", "record_label",
}
_EMPTY_TOKENS = {"", "nan", "null", "n/a", "na", "-"}


def _acc_is_empty(v: Any) -> bool:
    return v is None or str(v).strip().lower() in _EMPTY_TOKENS


def _acc_same(a: Any, b: Any) -> bool:
    """Same value: numbers within rounding noise, text ignoring case and repeated spaces."""
    try:
        fa, fb = float(str(a).strip().replace(",", ".")), float(str(b).strip().replace(",", "."))
        return abs(fa - fb) <= 1e-9 * max(1.0, abs(fa), abs(fb))
    except ValueError:
        return " ".join(str(a).split()).casefold() == " ".join(str(b).split()).casefold()


def values_agree(ai: Any, truth: Any) -> bool:
    """True when an audited cell still matches the AI's value (both empty counts as agreeing)."""
    if _acc_is_empty(ai) and _acc_is_empty(truth):
        return True
    return not _acc_is_empty(ai) and not _acc_is_empty(truth) and _acc_same(ai, truth)


def _short(v: Any, n: int = 40) -> str:
    s = "" if _acc_is_empty(v) else " ".join(str(v).split())
    return (s[: n - 1] + "…") if len(s) > n else (s or "empty")


def compute_column_accuracy(wb: Any) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """Compares every reviewed Audit row (VERIFIED / DIVERGENT) with its Database row.

    Returns (overview, rows): rows hold one dict per column with the ACCURACY_HEADERS keys,
    worst column first. The overview counts audit statuses and overall cell accuracy.
    Rows are matched by Article_ID + Record_ID, falling back to the Audit's 'Row N'."""
    if "Database" not in wb.sheetnames or "Audit" not in wb.sheetnames:
        raise ValueError("The workbook needs both a 'Database' and an 'Audit' sheet.")
    ws_db, ws_au = wb["Database"], wb["Audit"]
    db_headers = [str(c.value or "") for c in ws_db[1]]
    au_headers = [str(c.value or "") for c in ws_au[1]]
    au_idx = {h: i for i, h in enumerate(au_headers)}

    def key_of(vals: List[Any], idx: Dict[str, int]) -> Tuple[str, str]:
        art = vals[idx["Article_ID"]] if "Article_ID" in idx else ""
        rec = vals[idx["Record_ID"]] if "Record_ID" in idx else ""
        return (str(art or "").strip(), str(rec or "").strip())

    db_idx = {h: i for i, h in enumerate(db_headers)}
    db_rows: Dict[int, List[Any]] = {}
    by_key: Dict[Tuple[str, str], List[Any]] = {}
    for r, row in enumerate(ws_db.iter_rows(min_row=2, values_only=True), start=2):
        vals = list(row) + [None] * max(0, len(db_headers) - len(row))
        db_rows[r] = vals
        k = key_of(vals, db_idx)
        if k[1]:
            by_key.setdefault(k, vals)

    columns = [h for h in db_headers if h and h in au_idx and h not in ALL_AUDIT_COLUMNS and h.lower() not in _ACCURACY_SKIP]
    stats = {c: {"Column": c, "Audited_records": 0, "Correct_value": 0, "Correct_empty": 0,
                 "Wrong_value": 0, "Missed": 0, "Invented": 0, "_ex": []} for c in columns}
    status_counts: Dict[str, int] = {}
    unmatched = 0
    for row in ws_au.iter_rows(min_row=2, values_only=True):
        vals = list(row) + [None] * max(0, len(au_headers) - len(row))
        if not any(v not in (None, "") for v in vals):
            continue
        status = str(vals[au_idx["Audit_Status"]] or "PENDING").strip().upper() if "Audit_Status" in au_idx else "PENDING"
        status_counts[status] = status_counts.get(status, 0) + 1
        if status not in ("VERIFIED", "DIVERGENT"):
            continue
        original = by_key.get(key_of(vals, au_idx)) if key_of(vals, au_idx)[1] else None
        if original is None and "Database_Row" in au_idx:
            m = re.search(r"\d+", str(vals[au_idx["Database_Row"]] or ""))
            original = db_rows.get(int(m.group())) if m else None
        if original is None:
            unmatched += 1
            continue
        rec_label = key_of(vals, au_idx)[1] or str(vals[au_idx.get("Audit_ID", 0)] or "")
        for c in columns:
            ai, truth = original[db_idx[c]], vals[au_idx[c]]
            s = stats[c]
            s["Audited_records"] += 1
            if _acc_is_empty(ai) and _acc_is_empty(truth):
                s["Correct_empty"] += 1
                continue
            if not _acc_is_empty(ai) and not _acc_is_empty(truth) and _acc_same(ai, truth):
                s["Correct_value"] += 1
                continue
            kind = "Missed" if _acc_is_empty(ai) else ("Invented" if _acc_is_empty(truth) else "Wrong_value")
            s[kind] += 1
            if len(s["_ex"]) < 3:
                s["_ex"].append(f"{rec_label}: AI '{_short(ai)}' → correct '{_short(truth)}'")

    rows: List[Dict[str, Any]] = []
    cells = correct = 0
    for c in columns:
        s = stats[c]
        n = s["Audited_records"]
        if not n:
            continue
        ok = s["Correct_value"] + s["Correct_empty"]
        cells += n
        correct += ok
        s["Accuracy_%"] = round(100.0 * ok / n, 1)
        s["Examples"] = " | ".join(s.pop("_ex"))
        rows.append(s)
    rows.sort(key=lambda d: (d["Accuracy_%"], -d["Audited_records"], d["Column"]))
    reviewed = status_counts.get("VERIFIED", 0) + status_counts.get("DIVERGENT", 0) - unmatched
    overview = {
        "reviewed_records": max(0, reviewed),
        "status_counts": status_counts,
        "unmatched": unmatched,
        "cells": cells,
        "cell_accuracy_%": round(100.0 * correct / cells, 1) if cells else None,
        "columns_below_90": sum(1 for d in rows if d["Accuracy_%"] < 90.0),
    }
    return overview, rows


def write_accuracy_sheet(wb: Any, rows: List[Dict[str, Any]]) -> None:
    """Replaces the Column_Accuracy sheet with the rows of compute_column_accuracy()."""
    from openpyxl.styles import Font, PatternFill

    if ACCURACY_SHEET in wb.sheetnames:
        del wb[ACCURACY_SHEET]
    ws = wb.create_sheet(ACCURACY_SHEET)
    ws.append(ACCURACY_HEADERS)
    for d in rows:
        ws.append([d.get(h, "") for h in ACCURACY_HEADERS])
    ws.sheet_properties.tabColor = "833C0C"
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill(start_color="833C0C", end_color="833C0C", fill_type="solid")
    red = PatternFill(start_color="F8D7DA", end_color="F8D7DA", fill_type="solid")
    amber = PatternFill(start_color="FFF2CC", end_color="FFF2CC", fill_type="solid")
    for r in range(2, ws.max_row + 1):
        acc = ws.cell(r, 3).value or 0
        if acc < 90:
            ws.cell(r, 3).fill = red if acc < 70 else amber
    for col, width in zip("ABCDEFGHI", (34, 16, 12, 14, 14, 13, 10, 10, 90)):
        ws.column_dimensions[col].width = width
    ws.auto_filter.ref = ws.dimensions


def accuracy_report_text(overview: Dict[str, Any], rows: List[Dict[str, Any]], rules: Dict[str, str],
                         notes: Optional[Dict[str, Any]] = None, max_columns: int = 15,
                         max_notes: int = 8, max_observations: int = 30) -> str:
    """Plain-text report of the weakest columns, with their current rules, error examples and the
    reviewer's notes (audit_session.review_notes), used to ask the AI for better rules (prompt_improver)."""
    notes = notes or {}
    col_notes: Dict[str, List[str]] = notes.get("columns", {}) or {}
    observations: List[str] = notes.get("observations", []) or []
    weak = [d for d in rows if d["Accuracy_%"] < 100.0][:max_columns]
    lines = [
        "I extract data from scientific articles with an AI and a closed column schema. A human audit of "
        f"{overview['reviewed_records']} records measured the accuracy of each column. Below are the weakest "
        "columns, their current extraction rule, examples of errors (AI value → correct value) and the reviewer's "
        "notes.",
        "For each column, propose a rewritten rule (one or two sentences, in English) that would prevent these "
        "errors. Do not add columns and do not change keys. Missing values must stay null. If the reviewer's "
        "observations show a problem with how records (rows) are split or found, also propose a rule for it.",
        "",
    ]

    def _notes_of(column: str) -> List[str]:
        got = col_notes.get(column, [])
        return got[:max_notes] + ([f"(+{len(got) - max_notes} more)"] if len(got) > max_notes else [])

    for d in weak:
        lines.append(f"## {d['Column']} — accuracy {d['Accuracy_%']}% over {d['Audited_records']} records "
                     f"(wrong {d['Wrong_value']}, missed {d['Missed']}, invented {d['Invented']})")
        lines.append(f"Current rule: {rules.get(d['Column'], '(not found)')}")
        if d.get("Examples"):
            lines.append("Errors: " + d["Examples"])
        for n in _notes_of(d["Column"]):
            lines.append(f"Reviewer note: {n}")
        lines.append("")
    if not weak:
        lines.append("(Every audited column was 100% correct.)")
        lines.append("")
    weak_names = {d["Column"] for d in weak}
    others = [c for c in col_notes if c not in weak_names]
    if others:
        lines.append("## Reviewer notes on other columns")
        for c in others:
            lines.append(f"{c} (current rule: {rules.get(c, '(not found)')}):")
            lines.extend(f"- {n}" for n in _notes_of(c))
        lines.append("")
    if observations:
        lines.append("## Reviewer observations on whole records")
        lines.extend(f"- {o}" for o in observations[:max_observations])
        if len(observations) > max_observations:
            lines.append(f"- (+{len(observations) - max_observations} more)")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def dictionary_rules(wb: Any) -> Dict[str, str]:
    """Column -> extraction rule, from the workbook's Dictionary sheet (empty if absent)."""
    if "Dictionary" not in wb.sheetnames:
        return {}
    ws = wb["Dictionary"]
    headers = [str(c.value or "") for c in ws[1]]
    if "Column_Name" not in headers or "Definition" not in headers:
        return {}
    i_name, i_def = headers.index("Column_Name"), headers.index("Definition")
    out: Dict[str, str] = {}
    for row in ws.iter_rows(min_row=2, values_only=True):
        if row and row[i_name]:
            out[str(row[i_name])] = str(row[i_def] or "")
    return out


# Articles worth extracting again, read from the Quality_Report sheet (scope "Re-extract weak articles").
WEAK_MIN_NOT_VERIFIED = 3          # at least this many Evidence values not found in the article text...
WEAK_NOT_VERIFIED_SHARE = 0.30     # ...and at least this share of the Evidence values checked
WEAK_MIN_EVIDENCE_SHARE = 0.50     # numeric values with Evidence below this share...
WEAK_MIN_NUMERIC = 5               # ...in an article with at least this many numeric values


def _num(v: Any) -> float:
    try:
        return float(str(v).split()[0])
    except (TypeError, ValueError, IndexError):
        return 0.0


def weak_articles_in_report(xlsx_path: Path) -> Dict[str, str]:
    """{main article filename: reason} for the articles of a spreadsheet that should be extracted again:
    PARTIAL (records missing), many Evidence values not found in the article text, or few numeric values
    with Evidence. Uses the latest Quality_Report row of each article; {} if there is no report."""
    out: Dict[str, str] = {}
    try:
        import openpyxl
        wb = openpyxl.load_workbook(str(xlsx_path), read_only=True)
    except Exception:
        return out
    try:
        if "Quality_Report" not in wb.sheetnames:
            return out
        rows = wb["Quality_Report"].iter_rows(values_only=True)
        hdr = [str(h or "") for h in (next(rows, None) or [])]
        if "Filename" not in hdr:
            return out
        col = {h: i for i, h in enumerate(hdr)}

        def get(r: Any, name: str) -> Any:
            i = col.get(name)
            return r[i] if i is not None and i < len(r) else None

        latest: Dict[str, Any] = {}
        for r in rows:
            fn = str(get(r, "Filename") or "").strip()
            if fn:
                latest[fn] = r
        for fn, r in latest.items():
            cat = str(get(r, "Screening_Category") or "").strip().lower()
            if cat in ("duplicate", "out of scope", "review"):
                continue
            reasons = []
            if str(get(r, "Processing_Status") or "").strip().upper() == "PARTIAL":
                reasons.append(f"incomplete ({int(_num(get(r, 'Records_Extracted')))} of "
                               f"{int(_num(get(r, 'Records_Identified')))} records)")
            verified, not_verified = _num(get(r, "Verified_in_Text")), _num(get(r, "Not_Verified"))
            if not_verified >= WEAK_MIN_NOT_VERIFIED and not_verified >= WEAK_NOT_VERIFIED_SHARE * (verified + not_verified):
                reasons.append(f"{int(not_verified)} Evidence value(s) not found in the article")
            numeric, with_ev = _num(get(r, "Numeric_Values")), _num(get(r, "With_Evidence"))
            if numeric >= WEAK_MIN_NUMERIC and with_ev < WEAK_MIN_EVIDENCE_SHARE * numeric:
                reasons.append(f"only {int(with_ev)} of {int(numeric)} numeric values with Evidence")
            if reasons:
                out[fn] = "; ".join(reasons)
    finally:
        wb.close()
    return out


# ------------------------------------------------------------------ Gemini models of an API key

GEMINI_MODELS_URL = "https://generativelanguage.googleapis.com/v1beta/models"


def gemini_model_ids(api_key: str, timeout: float = 15.0) -> Optional[set]:
    """IDs of the models this Gemini API key can generate text with, as the API lists them
    (models.list), e.g. {'gemini-3.8-flash', ...}; None when the list could not be read.

    It catches retired or misspelled model IDs. A model released only to some users can still be
    listed: the extraction skips it at its first "denied access" answer (control.is_model_access_error).
    Reading the list does not count as a request."""
    import json
    import urllib.request
    if not api_key:
        return None
    ids: set = set()
    page = ""
    try:
        for _ in range(20):
            url = GEMINI_MODELS_URL + "?pageSize=1000" + (f"&pageToken={page}" if page else "")
            req = urllib.request.Request(url, headers={"x-goog-api-key": api_key})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            for m in data.get("models") or []:
                methods = m.get("supportedGenerationMethods") or []
                name = str(m.get("name") or "")
                if name and (not methods or "generateContent" in methods):
                    ids.add(name.split("/", 1)[-1])
            page = data.get("nextPageToken") or ""
            if not page:
                break
    except Exception:
        return None
    return ids or None

