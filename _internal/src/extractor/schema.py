"""
Schema checks of the extracted records (types, allowed values, required-if) and AI repair.
"""

import re
from typing import Any, Dict, List

from extractor.util import _as_dict_list
from extractor.console import _log_ok, _log_step, _log_warn
from extractor.config import (
    CANONICAL_HEADERS_DATABASE, COLUMN_SYNONYM_MAP, RECORD_ID_PREFIX, RECORD_ID_STYLE, SCHEMA_ALLOWED_VALUES,
    SCHEMA_COLUMN_TYPES, SCHEMA_KEY_TO_HEADER, SCHEMA_MODE, SCHEMA_REPAIR_MAX_CALLS,
    SCHEMA_REPAIR_RECORDS_PER_CALL, SCHEMA_REQUIRED_IF,
)
from extractor.fields import _record_label, is_missing_val
from extractor.control import _stop_new_work


_HEADER_BY_LOWER = {h.lower(): h for h in CANONICAL_HEADERS_DATABASE}

def header_for(name: str) -> str:
    """Spreadsheet header for an internal or schema name (Source_File -> Source_file), case-insensitive."""
    if name in SCHEMA_KEY_TO_HEADER:
        return SCHEMA_KEY_TO_HEADER[name]
    return _HEADER_BY_LOWER.get(str(name).lower(), name)

def apply_schema_keys(record: Dict[str, Any]) -> Dict[str, Any]:
    """Renames JSON keys of a closed schema to their spreadsheet headers (in place)."""
    if not SCHEMA_MODE:
        return record
    for k in list(record.keys()):
        h = header_for(k)
        if h != k:
            v = record.pop(k)
            if h not in record or is_missing_val(record.get(h)):
                record[h] = v
    return record

def _schema_note(cleaned: Dict[str, Any], note: str) -> None:
    col = header_for("Pending_Issues")
    if col not in CANONICAL_HEADERS_DATABASE:
        col = header_for("Notes")
    prev = cleaned.get(col)
    cleaned[col] = note if is_missing_val(prev) or str(prev).strip() == "None" else f"{prev}; {note}"

def enforce_closed_schema(cleaned: Dict[str, Any]) -> Dict[str, Any]:
    """Drops keys outside the schema and values outside the declared type/vocabulary, noting each one."""
    if not SCHEMA_MODE:
        return cleaned
    internal = {"Article_ID", "Record_ID", "Record_Label", "Extraction_Model"}
    extra = [k for k in cleaned if k not in CANONICAL_HEADERS_DATABASE and k not in internal]
    for k in extra:
        cleaned.pop(k, None)
    if extra:
        _schema_note(cleaned, "Ignored keys outside the schema: " + ", ".join(sorted(extra)[:12]))
    for col, ctype in SCHEMA_COLUMN_TYPES.items():
        val = cleaned.get(col)
        if is_missing_val(val):
            continue
        allowed = SCHEMA_ALLOWED_VALUES.get(col)
        if allowed:
            sval = str(val).strip()
            if ctype == "integer":
                try:
                    sval = str(int(float(sval)))
                except ValueError:
                    pass
            match = next((a for a in allowed if sval.lower() == a.lower()), None)
            if match is None:
                cleaned[col] = "NaN"
                _schema_note(cleaned, f"{col}: '{str(val)[:40]}' is not an allowed value")
                continue
            cleaned[col] = int(match) if ctype == "integer" and match.lstrip("-").isdigit() else match
            continue
        if ctype in ("number", "integer"):
            if isinstance(val, bool):
                val = int(val)
            try:
                num = float(str(val).strip())
            except ValueError:
                cleaned[col] = "NaN"
                _schema_note(cleaned, f"{col}: non-numeric value '{str(val)[:40]}' removed")
                continue
            cleaned[col] = int(num) if ctype == "integer" or (num.is_integer() and "." not in str(val)) else num
    for col, cond in SCHEMA_REQUIRED_IF.items():
        if condition_holds(cleaned, cond) and is_missing_val(cleaned.get(col)):
            _schema_note(cleaned, f"{col} is empty but required when {cond}")
    return cleaned

KEY_FOR_HEADER: Dict[str, str] = {h: k for k, h in SCHEMA_KEY_TO_HEADER.items()}

_COND_RE = re.compile(r"^\s*([A-Za-z0-9_ ()%/.\-°µ³²·]+?)\s*(!=|==|=|\s+is\s+filled|\s+filled|\s+is\s+not\s+null)\s*(.*?)\s*$", re.IGNORECASE)

def _key_of(header: str) -> str:
    return KEY_FOR_HEADER.get(header, header)

def condition_holds(record: Dict[str, Any], condition: str) -> bool:
    """Required_if: "Col != value", "Col = value" or "Col filled" (Col is a key or a header).
    An unknown or unreadable condition never holds, so it never blanks anything."""
    m = _COND_RE.match(str(condition or ""))
    if not m:
        return False
    col, op, value = header_for(m.group(1).strip()), m.group(2).strip().lower(), m.group(3).strip().strip("'\"")
    current = record.get(col)
    if is_missing_val(current):
        return False
    if op in ("=", "=="):
        return str(current).strip().lower() == value.lower()
    if op == "!=":
        return str(current).strip().lower() != value.lower()
    return True  # filled / is filled / is not null

def _value_problem(col: str, val: Any) -> str:
    """Why a non-missing value breaks the schema type or vocabulary of its column ('' when it does not)."""
    ctype = SCHEMA_COLUMN_TYPES.get(col, "text")
    allowed = SCHEMA_ALLOWED_VALUES.get(col)
    sval = str(val).strip()
    if allowed:
        probe = sval
        if ctype == "integer":
            try:
                probe = str(int(float(sval)))
            except ValueError:
                pass
        if not any(probe.lower() == a.lower() for a in allowed):
            return f"'{sval[:40]}' is not an allowed value (allowed: {'; '.join(allowed)})"
        return ""
    if ctype in ("number", "integer") and not isinstance(val, bool):
        try:
            float(sval)
        except ValueError:
            return f"'{sval[:40]}' is not a single number (no units, ±, ranges or text)"
    return ""

def schema_problems(record: Dict[str, Any]) -> List[str]:
    """Every schema problem of one raw AI record, phrased with the JSON keys the AI uses."""
    if not SCHEMA_MODE:
        return []
    rec = apply_schema_keys(dict(record))
    internal = {"Article_ID", "Record_ID", "Record_Label", "Extraction_Model"}
    problems: List[str] = []
    extra = [k for k in rec if k not in CANONICAL_HEADERS_DATABASE and k not in internal]
    if extra:
        problems.append("keys outside the schema: " + ", ".join(sorted(extra)[:12]) + " (move their values to Notes)")
    for col in SCHEMA_COLUMN_TYPES:
        val = rec.get(col)
        if is_missing_val(val):
            continue
        why = _value_problem(col, val)
        if why:
            problems.append(f"{_key_of(col)}: {why}")
    for col, cond in SCHEMA_REQUIRED_IF.items():
        if condition_holds(rec, cond) and is_missing_val(rec.get(col)):
            problems.append(f"{_key_of(col)} is empty but required when {cond}")
    return problems

def _repair_label(rec: Dict[str, Any]) -> str:
    lb = _record_label(rec)
    if lb:
        return lb
    for k, v in rec.items():
        if "original" in k.lower() and "code" in k.lower() and not is_missing_val(v):
            return str(v).strip()
    return ""

def repair_schema_errors(pdata: Dict[str, Any], call_ai: Any) -> Dict[str, Any]:
    """Sends records that break the schema back to the AI once, with the exact problems found.

    Only records with problems cost extra calls, grouped SCHEMA_REPAIR_RECORDS_PER_CALL at a time.
    A corrected record replaces the original only when it has fewer problems; whatever is still
    wrong is blanked and written to Pending_Issues when the record is saved."""
    if not SCHEMA_MODE or SCHEMA_REPAIR_MAX_CALLS <= 0:
        return pdata
    db = _as_dict_list(pdata.get("Database"))
    bad = [(i, _repair_label(r), schema_problems(r)) for i, r in enumerate(db)]
    bad = [(i, lb, pr) for i, lb, pr in bad if pr and lb]
    if not bad:
        return pdata
    _log_step("Schema check", f"{len(bad)} record(s) break the COLUMNS schema · asking the AI to correct them")
    fixed = 0
    calls = 0
    for start in range(0, len(bad), SCHEMA_REPAIR_RECORDS_PER_CALL):
        if calls >= SCHEMA_REPAIR_MAX_CALLS or _stop_new_work():
            break
        group = bad[start:start + SCHEMA_REPAIR_RECORDS_PER_CALL]
        listing = "\n".join(f"- Record_Label \"{lb}\": " + " | ".join(pr) for _i, lb, pr in group)
        instruction = (
            "\n\n================================================================================\n"
            "CORRECTION REQUEST FOR THIS ARTICLE: the application checked your records against the COLUMNS schema\n"
            "and found these problems:\n"
            f"{listing}\n"
            "Answer ONLY with a JSON object {\"Database\": [...]} holding the corrected COMPLETE records listed above\n"
            "(every key of each record, not only the corrected ones), each with the same \"Record_Label\". No other records.\n"
            "Fix only the listed problems, using the article. If a value cannot be fixed from the article, write null\n"
            "and explain it briefly in Pending_Issues. Never add keys outside the COLUMNS tables.\n"
        )
        calls += 1
        res = call_ai(instruction)
        if not res:
            break
        by_label = {_repair_label(r): r for r in _as_dict_list(res.get("Database")) if _repair_label(r)}
        for i, lb, pr in group:
            new = by_label.get(lb)
            if not new:
                continue
            merged = {**db[i], **new}
            for k in list(merged):
                # A key left out of the correction means null: drop it when it was outside the schema
                # or held a value that broke it, so the old error does not come back through the merge.
                if k in new or k in ("Record_Label", "Record_ID"):
                    continue
                h = header_for(k)
                if h not in CANONICAL_HEADERS_DATABASE or (not is_missing_val(merged[k]) and _value_problem(h, merged[k])):
                    merged.pop(k)
            if len(schema_problems(merged)) < len(pr):
                db[i] = merged
                fixed += 1
    pdata["Database"] = db
    left = sum(1 for r in db if schema_problems(r))
    msg = f"{fixed} record(s) corrected after {calls} call(s)"
    if left:
        _log_warn(f"Schema check: {msg}", f"{left} record(s) still have problems; those values are blanked and listed in Pending_Issues.")
    else:
        _log_ok(f"Schema check: {msg}")
    return pdata

def sanitize_record(record: Dict[str, Any], canonical_article_id: str, record_index: int) -> Dict[str, Any]:
    record = apply_schema_keys(dict(record))
    cleaned: Dict[str, Any] = {}
    for k, v in record.items():
        k_clean = COLUMN_SYNONYM_MAP.get(k.strip(), k.strip())
        v_norm = "NaN" if is_missing_val(v) else v
        if k_clean not in cleaned or is_missing_val(cleaned[k_clean]):
            cleaned[k_clean] = v_norm
    for col in CANONICAL_HEADERS_DATABASE:
        if col not in cleaned or is_missing_val(cleaned[col]):
            cleaned[col] = "NaN"
    cleaned["Article_ID"] = canonical_article_id
    if RECORD_ID_STYLE == "article_form":
        cleaned["Record_ID"] = f"{canonical_article_id}_{RECORD_ID_PREFIX}-{record_index:03d}"
    else:
        cleaned["Record_ID"] = f"{RECORD_ID_PREFIX}-{record_index:03d}"
    for std_col in ("Standardized_Primary_Outcome", "Standardized_Outcome"):
        if std_col in cleaned:
            cleaned[std_col] = "NaN"
    if "Outcome_Criterion" in cleaned:
        cleaned["Outcome_Criterion"] = "NOT_DEFINED"
    if "Verification_Status" in cleaned:
        if is_missing_val(cleaned.get("Verification_Status")) or str(cleaned.get("Verification_Status")).upper() == "VERIFIED":
            cleaned["Verification_Status"] = "PENDING_HUMAN"
    return enforce_closed_schema(cleaned)
