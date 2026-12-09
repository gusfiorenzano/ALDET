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


def add_audit_sheet(wb: Any, percent: int, seed: int) -> Tuple[int, List[Dict[str, Any]]]:
    """Replaces the workbook's 'Audit' sheet with a random sample of ceil(percent% x N) full
    'Database' rows plus the audit columns (PENDING / VERIFIED / DIVERGENT dropdown).
    Returns (number of Database records, sampled records); writes nothing if there are none."""
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.datavalidation import DataValidation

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
    if not records:
        return 0, []

    n_total = len(records)
    sampled = random.Random(seed).sample(records, min(math.ceil((percent / 100.0) * n_total), n_total))
    sampled.sort(key=lambda x: x["row"])

    if "Audit" in wb.sheetnames:
        del wb["Audit"]
    ws_audit = wb.create_sheet("Audit")
    audit_headers = list(db_headers) + AUDIT_COLUMNS
    ws_audit.append(audit_headers)
    rule_label = f"Random {percent}% (Seed {seed}) - {len(sampled)} of {n_total} records"
    for idx, rec in enumerate(sampled, 1):
        ws_audit.append(list(rec["values"]) + [f"AUD-{idx:03d}", f"Row {rec['row']}", rule_label, "PENDING", "", "", "", ""])

    dv = DataValidation(type="list", formula1='"PENDING,VERIFIED,DIVERGENT"', allow_blank=False)
    ws_audit.add_data_validation(dv)
    status_col = get_column_letter(audit_headers.index("Audit_Status") + 1)
    dv.add(f"{status_col}2:{status_col}{ws_audit.max_row}")
    return n_total, sampled
