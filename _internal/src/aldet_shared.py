"""
Helpers shared by ALDET's interface and the extraction scripts it generates.

The generated scripts (rendered from generate_extractor.EXTRACTOR_TEMPLATE) import
this module, so both sides apply exactly the same rules. ALDET regenerates a
project's script before every run, so a script always matches this module.
Standard library only, except add_audit_sheet() (openpyxl, imported lazily).
"""

import math
import random
import re
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Tuple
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

AUDIT_COLUMNS = [
    "Audit_ID", "Database_Row", "Sampling_Rule",
    "Audit_Status", "Reviewer_Name", "Audit_Date",
    "Discrepancies_Found", "Corrected_Values_or_Notes",
]


AUDIT_RANDOM_RULE = "Random"
AUDIT_FLAGGED_RULE = "Flagged by automatic checks (QA_Status = FLAGGED)"
# Database columns written by ALDET itself: never counted as reviewer corrections.
_AUDIT_IGNORED_COLUMNS = set(AUDIT_COLUMNS) | {"Extraction_Model", "QA_Status", "QA_Flags", "Verification_Status"}


def _cell_str(val: Any) -> str:
    return "" if val is None else str(val).strip()


def _same_value(a: Any, b: Any) -> bool:
    sa, sb = _cell_str(a), _cell_str(b)
    missing = ("", "nan", "none", "null", "n/a")
    if sa.lower() in missing and sb.lower() in missing:
        return True
    try:
        return abs(float(sa) - float(sb)) <= 1e-9 * max(1.0, abs(float(sa)))
    except ValueError:
        return " ".join(sa.lower().split()) == " ".join(sb.lower().split())


def _database_rows(wb: Any) -> Tuple[List[Any], List[Dict[str, Any]]]:
    ws_base = wb["Database"]
    db_headers = [c.value for c in ws_base[1]]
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
    return db_headers, records


def _audit_rows(wb: Any) -> List[Dict[str, Any]]:
    if "Audit" not in wb.sheetnames:
        return []
    ws = wb["Audit"]
    headers = [c.value for c in ws[1]]
    rows = []
    for r in range(2, ws.max_row + 1):
        rows.append({h: ws.cell(r, ci).value for ci, h in enumerate(headers, 1) if h})
    return rows


def add_audit_sheet(wb: Any, percent: int, seed: int) -> Tuple[int, List[Dict[str, Any]]]:
    """Writes the workbook's 'Audit' sheet: full 'Database' rows plus the audit columns
    (PENDING / VERIFIED / DIVERGENT dropdown).

    - Rows a reviewer already worked on (status not PENDING) are kept as they are, edits included.
    - A random sample brings the random rows up to ceil(percent% x N) (fixed seed: reproducible).
    - Every record the automatic checks left FLAGGED is added too, under its own Sampling_Rule, so the
      random sample still estimates the error rate while flagged values get a human check.
    Returns (number of Database records, rows in the sheet); writes nothing if there are no records."""
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.datavalidation import DataValidation

    db_headers, records = _database_rows(wb)
    if not records:
        return 0, []
    by_key = {(rec["Article_ID"], rec["Record_ID"]): rec for rec in records}
    qa_idx = db_headers.index("QA_Status") if "QA_Status" in db_headers else None

    kept: List[Dict[str, Any]] = []
    for old in _audit_rows(wb):
        status = _cell_str(old.get("Audit_Status")).upper()
        key = (_cell_str(old.get("Article_ID")), _cell_str(old.get("Record_ID")))
        if status and status != "PENDING" and key in by_key:
            kept.append(old)
    kept_keys = {(_cell_str(o.get("Article_ID")), _cell_str(o.get("Record_ID"))) for o in kept}

    n_total = len(records)
    target = min(math.ceil((percent / 100.0) * n_total), n_total)
    kept_random = sum(1 for o in kept if _cell_str(o.get("Sampling_Rule")).startswith(AUDIT_RANDOM_RULE))
    pool = [rec for rec in records if (rec["Article_ID"], rec["Record_ID"]) not in kept_keys]
    sampled = random.Random(seed).sample(pool, min(max(0, target - kept_random), len(pool)))
    sampled_rows = {rec["row"] for rec in sampled}
    flagged = [rec for rec in pool if rec["row"] not in sampled_rows and qa_idx is not None
               and _cell_str(rec["values"][qa_idx]).upper() == "FLAGGED"]

    if "Audit" in wb.sheetnames:
        del wb["Audit"]
    ws_audit = wb.create_sheet("Audit")
    audit_headers = list(db_headers) + AUDIT_COLUMNS
    ws_audit.append(audit_headers)
    rule_label = f"{AUDIT_RANDOM_RULE} {percent}% (Seed {seed}) - {target} of {n_total} records"
    included: List[Dict[str, Any]] = []
    used_ids = set()
    for old in kept:
        rec = by_key[(_cell_str(old.get("Article_ID")), _cell_str(old.get("Record_ID")))]
        old = dict(old, Database_Row=f"Row {rec['row']}")
        ws_audit.append([old.get(h) for h in audit_headers])
        used_ids.add(_cell_str(old.get("Audit_ID")))
        included.append(rec)
    next_id = 1
    for rule, group in ((rule_label, sorted(sampled, key=lambda x: x["row"])), (AUDIT_FLAGGED_RULE, flagged)):
        for rec in group:
            while f"AUD-{next_id:03d}" in used_ids:
                next_id += 1
            used_ids.add(f"AUD-{next_id:03d}")
            ws_audit.append(list(rec["values"]) + [f"AUD-{next_id:03d}", f"Row {rec['row']}", rule, "PENDING", "", "", "", ""])
            included.append(rec)

    dv = DataValidation(type="list", formula1='"PENDING,VERIFIED,DIVERGENT"', allow_blank=False)
    ws_audit.add_data_validation(dv)
    status_col = get_column_letter(audit_headers.index("Audit_Status") + 1)
    dv.add(f"{status_col}2:{status_col}{max(2, ws_audit.max_row)}")
    return n_total, included


def audit_feedback(wb: Any, max_lessons: int = 12) -> Dict[str, Any]:
    """What the human audit says about the AI's work.

    Reviewers mark rows VERIFIED or DIVERGENT and may correct values directly in the copied
    Database cells of the Audit sheet (and/or describe them in the notes). Every edited cell is an
    error of that column. Returns counts (all audited rows and the random sample alone), accuracy
    per model and per column, and short 'lessons' that ALDET adds to the prompt of later runs."""
    out: Dict[str, Any] = {"reviewed": 0, "verified": 0, "random_reviewed": 0, "random_verified": 0,
                           "by_model": {}, "by_column": {}, "column_reviewed": 0, "lessons": []}
    if "Audit" not in wb.sheetnames or "Database" not in wb.sheetnames:
        return out
    db_headers, records = _database_rows(wb)
    by_key = {(rec["Article_ID"], rec["Record_ID"]): dict(zip(db_headers, rec["values"])) for rec in records}
    lessons: List[str] = []
    model_stats: Dict[str, List[int]] = {}
    for row in _audit_rows(wb):
        status = _cell_str(row.get("Audit_Status")).upper()
        if status not in ("VERIFIED", "DIVERGENT"):
            continue
        ok = status == "VERIFIED"
        out["reviewed"] += 1
        out["verified"] += int(ok)
        if _cell_str(row.get("Sampling_Rule")).startswith(AUDIT_RANDOM_RULE):
            out["random_reviewed"] += 1
            out["random_verified"] += int(ok)
        model = _cell_str(row.get("Extraction_Model")) or "Model not recorded"
        stats = model_stats.setdefault(model, [0, 0])
        stats[0] += int(ok)
        stats[1] += 1
        if ok:
            continue
        db_row = by_key.get((_cell_str(row.get("Article_ID")), _cell_str(row.get("Record_ID"))), {})
        note = " ".join(x for x in (_cell_str(row.get("Discrepancies_Found")), _cell_str(row.get("Corrected_Values_or_Notes"))) if x)
        edits = []
        for col, ai_val in db_row.items():
            if not col or col in _AUDIT_IGNORED_COLUMNS or col not in row:
                continue
            if not _same_value(ai_val, row.get(col)):
                edits.append((col, ai_val, row.get(col)))
                out["by_column"][col] = out["by_column"].get(col, 0) + 1
        for col, ai_val, human in edits:
            lesson = f"Column '{col}': the AI recorded '{_cell_str(ai_val)[:80]}' but the verified value is '{_cell_str(human)[:80]}'"
            lessons.append((lesson + (f" (reviewer: {note[:140]})" if note else ""))[:300])
        if not edits and note:
            lessons.append(f"Reviewer found an error: {note[:260]}")
    out["column_reviewed"] = out["reviewed"]
    out["by_model"] = {m: (v[0], v[1]) for m, v in model_stats.items()}
    seen = set()
    for lesson in reversed(lessons):  # most recent audit rows first
        if lesson not in seen:
            seen.add(lesson)
            out["lessons"].append(lesson)
        if len(out["lessons"]) >= max_lessons:
            break
    return out
