"""
Record and Evidence fields: missing values, numbers, record labels and Evidence field names.
"""

import re
from typing import Any, Dict, Optional

from extractor.config import HEADERS_EVIDENCE, SCHEMA_ALLOWED_VALUES


def _field_norm(name: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(name).lower())

# Evidence field names a prompt may use (e.g. the PASS 2 table of a Markdown prompt) -> ALDET's headers.
EVIDENCE_FIELD_ALIASES = {_field_norm(h): h for h in HEADERS_EVIDENCE}

EVIDENCE_FIELD_ALIASES.update({
    "columnkey": "Column_Name", "column": "Column_Name", "key": "Column_Name", "field": "Column_Name",
    "file": "Filename", "sourcefile": "Filename", "page": "PDF_Page", "pdfpagenumber": "PDF_Page",
    "tableorfigure": "Table_Figure", "figure": "Table_Figure", "table": "Table_Figure",
    "excerpt": "Short_Excerpt", "quote": "Short_Excerpt", "conversion": "Conversion_Operation",
    "pendingissues": "Pending_Issue", "recordlabel": "Record_ID",
})

def normalize_evidence_entry(ev: Dict[str, Any]) -> Dict[str, Any]:
    """Maps an Evidence entry's keys to ALDET's Evidence headers, whatever spelling the AI used
    (Column_key, File_name, PDF_page...). Value_quality, which has no column, is kept next to
    Value_Source; other unknown keys are dropped."""
    out: Dict[str, Any] = {}
    quality = None
    for k, v in ev.items():
        nk = _field_norm(k)
        if nk == "valuequality":
            quality = v
            continue
        h = EVIDENCE_FIELD_ALIASES.get(nk)
        if h and (h not in out or is_missing_val(out[h])):
            out[h] = v
    if not is_missing_val(quality):
        src = out.get("Value_Source")
        out["Value_Source"] = f"{src} ({quality})" if not is_missing_val(src) else str(quality)
    return out

# "None" is a real category when a column allows it (e.g. Comparator = None).
_NONE_IS_VALUE = any(str(a).strip().lower() == "none" for vals in SCHEMA_ALLOWED_VALUES.values() for a in vals)

def is_missing_val(val: Any) -> bool:
    if val is None:
        return True
    s = str(val).strip()
    if s == "None" and _NONE_IS_VALUE:
        return False
    return s in ("", "NaN", "nan", "None", "null", "NULL", "N/A", "n/a", "-")

def _as_float(val: Any) -> Optional[float]:
    if isinstance(val, bool) or is_missing_val(val):
        return None
    try:
        return float(str(val).strip().replace(",", "."))
    except ValueError:
        return None

def _record_label(rec: Dict[str, Any]) -> str:
    return str(rec.get("Record_Label") or "").strip()
