#!/usr/bin/env python3
"""
Prompt -> extraction job
========================
Reads an extraction prompt (.md, .docx or .txt, made by prompt_builder.py or written by hand),
parses its columns, schema and options, and writes the project's extraction script.

The script holds only the job's settings (extractor.job.CONFIG); the extraction itself is
extractor/engine.py (multi-provider AI, rate limits, pause/resume, 6-sheet Excel + CSV).
"""

import argparse
import json
import os
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from aldet_shared import read_docx_xml_safely


START_MARKERS = {
    "start of operational prompt",
    "begin operational prompt",
}
END_MARKERS = {
    "end of operational prompt",
}

NUMERIC_UNIT_RE = re.compile(
    r"\((?:%|°c|k|min|s|h|hr|hrs|days?|weeks?|months?|years?|nm|µm|um|mm|cm|m|"
    r"mg|g|kg|ml|l|mg/ml|g/l|g/mol|mmol/g|mol/l|mv|v|w|kw|rpm|hz|khz|mhz|"
    r"pa|kpa|mpa|bar|atm|mpa·s|g/cm³|g/cm3|mn/m|wt%|% w/w|% w/v|% m/m|% m/v|"
    r"0–1|0-1|dimensionless|unit declared|declared basis)\)",
    re.IGNORECASE,
)

NUMERIC_NAME_KEYWORDS = (
    "year", "n_replicates", "result_dispersion", "sample_size", "ph", "temperature",
    "duration", "time", "concentration", "yield", "purity", "moisture", "size",
    "diameter", "pressure", "speed", "power", "score", "ratio", "fraction",
    "density", "viscosity", "count", "rate", "dose", "dosage", "mass", "weight", "volume"
)

TEXT_OVERRIDE_KEYWORDS = (
    "method", "metric", "type", "description", "condition", "status", "criterion",
    "notes", "issues", "code", "title", "authors", "doi", "summary", "file",
    "supplements", "medium", "solvent", "equipment", "sequence", "agent",
    "role", "components", "additives", "group", "origin", "supplier", "batch",
    "lot", "event", "classification", "id", "category", "design", "modification",
    "setting", "scope", "comparator", "control", "instrument", "unit_or_scale",
    "class", "subject", "population", "context", "procedure", "steps"
)


def read_prompt_elements(prompt_path: Path) -> Tuple[List[Tuple[str, Any]], str]:
    """Reads a .docx or .txt prompt file and returns (op_elements, operational_text)."""
    ext = prompt_path.suffix.lower()
    elements: List[Tuple[str, Any]] = []

    if ext == ".docx":
        xml_content = read_docx_xml_safely(prompt_path)
        tree = ET.fromstring(xml_content)
        ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
        body = tree.find("w:body", ns)
        if body is None:
            raise ValueError(f"Invalid DOCX structure in '{prompt_path}'.")

        for child in body:
            tag = child.tag.split("}")[-1]
            if tag == "p":
                texts = [t.text for t in child.findall(".//w:t", ns) if t.text]
                line = "".join(texts).strip()
                if line:
                    elements.append(("p", line))
            elif tag == "tbl":
                parsed_rows: List[List[str]] = []
                for row in child.findall(".//w:tr", ns):
                    cells: List[str] = []
                    for cell in row.findall(".//w:tc", ns):
                        ctexts = [t.text for t in cell.findall(".//w:t", ns) if t.text]
                        cells.append(" ".join("".join(ctexts).split()))
                    if any(c for c in cells):
                        parsed_rows.append(cells)
                if parsed_rows:
                    elements.append(("tbl", (parsed_rows[0], parsed_rows[1:])))
    elif ext == ".md":
        elements = _read_markdown_elements(prompt_path.read_text(encoding="utf-8-sig"))
    else:
        raw_text = prompt_path.read_text(encoding="utf-8-sig")  # -sig: Notepad may add a BOM
        blocks = [b.strip() for b in re.split(r"\n\s*\n", raw_text) if b.strip()]
        for blk in blocks:
            lines = [ln.strip() for ln in blk.splitlines() if ln.strip()]
            if len(lines) >= 2 and all("|" in ln for ln in lines):
                parsed_rows = [[c.strip() for c in ln.split("|")] for ln in lines]
                elements.append(("tbl", (parsed_rows[0], parsed_rows[1:])))
            else:
                for ln in lines:
                    elements.append(("p", ln))

    def _marker(text: str) -> str:
        # Tolerates decorated markers such as '=== START OF OPERATIONAL PROMPT ==='.
        return text.strip().strip("=#*:-_ \t").strip().lower()

    start_idx = next(
        (i for i, (t, c) in enumerate(elements) if t == "p" and _marker(c) in START_MARKERS),
        0,
    )
    default_end = len(elements) - 1
    if ext == ".md":
        # A Markdown prompt may carry a second pass (e.g. "# PASS 2 — EVIDENCE") meant for another tool;
        # ALDET builds its own Evidence request, so the operational text stops before it.
        default_end = next(
            (i - 1 for i, (t, c) in enumerate(elements) if t == "p" and MD_SECOND_PASS_RE.match(c)),
            default_end,
        )
    end_idx = next(
        (i for i, (t, c) in enumerate(elements) if t == "p" and _marker(c) in END_MARKERS),
        default_end,
    )
    op_elements = elements[start_idx : end_idx + 1]

    op_chunks: List[str] = []
    for etype, content in op_elements:
        if etype == "p":
            op_chunks.append(content)
        elif etype == "tbl":
            headers, rows = content
            tbl_lines = [" | ".join(headers)] + [" | ".join(r) for r in rows]
            op_chunks.append("\n".join(tbl_lines))

    operational_text = "\n\n".join(op_chunks)
    return op_elements, operational_text


MD_SECOND_PASS_RE = re.compile(r"^pass\s*2\b", re.IGNORECASE)
MD_SECOND_PASS_HEADING_RE = re.compile(r"^#+\s*pass\s*2\b.*$", re.IGNORECASE | re.MULTILINE)


def read_evidence_guide(prompt_path: Path) -> str:
    """Text of a Markdown prompt's second pass ("# PASS 2 — EVIDENCE"), without human-only comments.

    The first request no longer carries it; ALDET sends it with the separate Evidence requests, so the
    rules the user wrote for Evidence are still followed. Empty for prompts without that section."""
    if prompt_path.suffix.lower() != ".md":
        return ""
    text = re.sub(r"<!--.*?-->", "", prompt_path.read_text(encoding="utf-8-sig"), flags=re.DOTALL)
    m = MD_SECOND_PASS_HEADING_RE.search(text)
    return text[m.start():].strip() if m else ""
MD_TABLE_SEPARATOR_RE = re.compile(r"^\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$")


def _split_md_row(line: str) -> List[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _read_markdown_elements(raw_text: str) -> List[Tuple[str, Any]]:
    """Markdown prompt -> elements. HTML comments are notes for humans and are dropped;
    pipe tables become tables, headings and other lines become paragraphs."""
    text = re.sub(r"<!--.*?-->", "", raw_text, flags=re.DOTALL)
    elements: List[Tuple[str, Any]] = []
    table: List[List[str]] = []

    def flush_table() -> None:
        if table:
            elements.append(("tbl", (table[0], table[1:])))
            table.clear()

    for ln in text.splitlines():
        s = ln.strip()
        if s.startswith("|"):
            if not MD_TABLE_SEPARATOR_RE.match(s):
                table.append(_split_md_row(s))
            continue
        flush_table()
        if not s:
            continue
        if s.startswith("#"):
            s = s.lstrip("#").strip()
        elif s.startswith("* "):
            s = "- " + s[2:].strip()
        if s:
            elements.append(("p", s))
    flush_table()
    return elements


def _is_schema_table(headers: List[str]) -> bool:
    """A closed column schema: | Key | Excel_header | Type | Allowed | Rule |."""
    low = [h.strip().lower() for h in headers]
    return "key" in low and "excel_header" in low


SCHEMA_TYPE_TO_JSON = {"number": "number", "integer": "integer", "text": "string", "string": "string"}


def infer_column_json_type(col_name: str, description: str) -> str:
    """Infers a concise JSON schema value specification for a Database column."""
    low = col_name.lower()
    if NUMERIC_UNIT_RE.search(col_name):
        return "number | NaN"
    if any(k in low for k in TEXT_OVERRIDE_KEYWORDS):
        return "string"
    if any(k in low for k in NUMERIC_NAME_KEYWORDS):
        return "number | NaN"
    if "yes, no" in description.lower() or "yes | no" in description.lower():
        return "Yes | No | NaN"
    return "string"


def parse_prompt_metadata(
    op_elements: List[Tuple[str, Any]],
    operational_text: str,
    prompt_path: Path
) -> Dict[str, Any]:
    """Extracts columns, validation rules, policy flags, Excel filename, ID prefix, and audit %."""
    columns: List[str] = []
    col_descriptions: Dict[str, str] = {}
    validation_bullets: List[str] = []
    schema_keys: Dict[str, str] = {}      # JSON key -> spreadsheet header
    col_types: Dict[str, str] = {}        # header -> number | integer | text
    col_allowed: Dict[str, List[str]] = {}  # header -> closed vocabulary
    col_required_if: Dict[str, str] = {}  # header -> condition checked in code (e.g. "Comparator != None")

    for etype, content in op_elements:
        if etype == "p":
            stripped = content.strip()
            if stripped.startswith(("• ", "- ")):
                rule_text = stripped[2:].strip()
                if len(rule_text) >= 15:
                    validation_bullets.append(rule_text)
        elif etype == "tbl":
            headers, rows = content
            if headers and _is_schema_table(headers):
                idx = {h.strip().lower(): i for i, h in enumerate(headers)}

                def cell(row: List[str], name: str) -> str:
                    i = idx.get(name)
                    return row[i].strip() if i is not None and i < len(row) else ""

                for row in rows:
                    key, header = cell(row, "key"), cell(row, "excel_header")
                    if not key or not header or header in col_descriptions:
                        continue
                    ctype = cell(row, "type").lower() or "text"
                    allowed = [a.strip() for a in cell(row, "allowed").split(";") if a.strip()]
                    rule = cell(row, "rule")
                    columns.append(header)
                    col_descriptions[header] = rule + (f" Allowed: {' | '.join(allowed)}." if allowed else "")
                    schema_keys[key] = header
                    col_types[header] = ctype if ctype in SCHEMA_TYPE_TO_JSON else "text"
                    if allowed:
                        col_allowed[header] = allowed
                    req = cell(row, "required_if")
                    if req:
                        col_required_if[header] = req
                continue
            if not headers or "column" not in headers[0].strip().lower():
                continue
            for row in rows:
                if not row:
                    continue
                col_cell = row[0].strip()
                desc_cell = row[1].strip() if len(row) > 1 else ""
                for raw_col in col_cell.split(";"):
                    col_name = raw_col.strip()
                    if not col_name or col_name.lower() in ("column", "column or column family"):
                        continue
                    if col_name not in col_descriptions:
                        columns.append(col_name)
                        col_descriptions[col_name] = desc_cell

    schema_mode = bool(schema_keys)
    mandatory_front = ["Article_ID", "Record_ID", "Original_Code", "Article_Title", "Authors", "Year", "DOI"]
    mandatory_back = ["Source_File", "Supplements_Consulted", "Verification_Status", "Pending_Issues", "Notes"]
    if schema_mode:
        # A closed schema defines every column itself; only the record key is required, plus the columns
        # ALDET fills itself (ALDET_FILLED_COLUMNS: never asked of the AI, so a prompt can leave them out).
        # Case variants (Source_file vs Source_File) are matched, never duplicated.
        present = {c.lower() for c in columns}
        mandatory_front = [c for c in ("Record_ID",) if c.lower() not in present]
        mandatory_back = [c for c in ("Source_file", "Supplements_consulted") if c.lower() not in present]

    for col in reversed(mandatory_front):
        if col not in col_descriptions:
            columns.insert(0, col)
            col_descriptions[col] = f"Standardized {col.replace('_', ' ').lower()}."

    for col in mandatory_back:
        if col not in col_descriptions:
            columns.append(col)
            col_descriptions[col] = f"Standardized {col.replace('_', ' ').lower()}."

    m_xlsx = re.search(r"([A-Za-z0-9_\-]+\.xlsx)", operational_text)
    if m_xlsx:
        excel_filename = m_xlsx.group(1)
    elif prompt_path.suffix.lower() == ".md":
        # A Markdown prompt rarely names its workbook: use the prompt's own name, so two prompts
        # never write into the same generic file (must match launcher.get_expected_output_filenames).
        excel_filename = f"{re.sub(r'[^A-Za-z0-9_-]+', '_', prompt_path.stem).strip('_') or 'Extraction'}_Extraction.xlsx"
    else:
        excel_filename = "Extracted_Research_Database.xlsx"

    # "ART-xxx_FORM-yyy" (or any other prefix: ART-xxx_ARM-yyy) numbers records within each article.
    m_af = re.search(r"ART-x{2,3}_([A-Z][A-Z0-9]{1,7})-y{2,3}", operational_text)
    record_id_style = "article_form" if m_af else "prefix"
    m_rec = re.search(r"Record_ID\s*\(([A-Z0-9]+)-001", operational_text)
    if not m_rec:
        m_rec = re.search(r"and\s+([A-Z0-9]+)-001", operational_text)
    record_prefix = m_af.group(1) if m_af else (m_rec.group(1) if m_rec else "REC")

    m_audit = re.search(r"random human audit of (\d+)%", operational_text, re.IGNORECASE)
    audit_percent = int(m_audit.group(1)) if m_audit else 20

    m_dom = re.search(r"literature data on ([^.\n(]+)", operational_text, re.IGNORECASE)
    research_domain = m_dom.group(1).strip() if m_dom else "academic literature data extraction"

    up_text = operational_text.upper()
    return {
        "prompt_filename": prompt_path.name,
        "research_domain": research_domain,
        "excel_filename": excel_filename,
        "record_prefix": record_prefix,
        "audit_percent": audit_percent,
        "auto_create_new_columns": (not schema_mode) and "AUTO-CREATE NEW COLUMNS: DISABLED" not in up_text,
        "schema_mode": schema_mode,
        "schema_keys": schema_keys,
        "col_types": col_types,
        "col_allowed": col_allowed,
        "col_required_if": col_required_if,
        "record_id_style": record_id_style,
        "auto_convert_units": "AUTOMATIC UNIT CONVERSION: DISABLED" not in up_text,
        "extract_from_figures": "EXTRACT DATA FROM FIGURES: DISABLED" not in up_text,
        "extract_from_charts": "EXTRACT DATA FROM CHARTS/GRAPHS: DISABLED" not in up_text,
        "columns": columns,
        "col_descriptions": col_descriptions,
        "validation_bullets": validation_bullets,
        "operational_text": operational_text,
    }


ARTICLE_LEVEL_COLUMN_KEYS = {
    "article_title", "authors", "year", "doi", "article_summary", "journal", "publication_year",
}

# Written by ALDET on every record (extractor/workbook.py: the main file and the supplements sent with it),
# so the AI is never asked for them.
ALDET_FILLED_COLUMNS = {"source_file", "supplements_consulted"}

UNIT_IN_NAME_RE = re.compile(r"\(([^()]*)\)\s*$")


def build_local_dictionary(meta: Dict[str, Any]) -> List[Dict[str, str]]:
    """Dictionary rows built from the protocol itself, so the AI never has to write them.

    The Dictionary only documents the columns defined in the prompt, which are the same
    for every article. Asking the AI to rewrite it in every call spent thousands of output
    tokens per request and left less room for the actual records.
    """
    rows: List[Dict[str, str]] = []
    for col in meta["columns"]:
        desc = (meta["col_descriptions"].get(col) or "").strip() or "NaN"
        jtype = infer_column_json_type(col, desc)
        stype = meta.get("col_types", {}).get(col)
        if stype:
            jtype = {"number": "number", "integer": "number"}.get(stype, "string")
        if jtype.startswith("number"):
            data_type = "Numeric"
        elif jtype.startswith("Yes"):
            data_type = "Categorical (Yes/No)"
        else:
            data_type = "Text"
        m_unit = UNIT_IN_NAME_RE.search(col)
        low = col.lower()
        if low.endswith("_id") or low in ("doi", "record_id", "article_id"):
            role = "identifier"
        else:
            role = "NaN"
        rows.append({
            "Column_Name": col,
            "Definition": desc,
            "Data_Type": data_type,
            "Unit": m_unit.group(1).strip() if m_unit else "NaN",
            "Provisional_Role": role,
            "Allowed_Values": " | ".join(meta.get("col_allowed", {}).get(col, [])) or "NaN",
            "Notes": "Generated from the extraction protocol",
        })
    return rows


def build_json_schema_instruction(meta: Dict[str, Any]) -> str:
    """Builds the English JSON_SCHEMA_INSTRUCTION tailored to the parsed columns."""
    rec_prefix = meta["record_prefix"]
    db_fields_lines: List[str] = []
    schema_mode = meta.get("schema_mode", False)
    header_to_key = {h: k for k, h in meta.get("schema_keys", {}).items()}

    if schema_mode:
        for col in meta["columns"]:
            if col.lower() in ALDET_FILLED_COLUMNS:
                continue
            key = header_to_key.get(col, col)
            ctype = meta["col_types"].get(col, "text")
            allowed = meta["col_allowed"].get(col)
            if col == "Record_ID":
                spec = "string (any unique label; the application assigns the final Record_ID)"
            elif allowed:
                spec = " | ".join(allowed) + " | null"
            else:
                spec = {"number": "number | null", "integer": "integer | null"}.get(ctype, "string | null")
            db_fields_lines.append(f'      {json.dumps(key)}: {json.dumps(spec)}')

    for col in ([] if schema_mode else meta["columns"]):
        if col.lower() in ALDET_FILLED_COLUMNS:
            continue
        desc = meta["col_descriptions"].get(col, "")
        short_desc = desc[:130].rstrip(".") + ("..." if len(desc) > 130 else "") if desc else ""
        jtype = infer_column_json_type(col, desc)

        if col == "Article_ID":
            val_spec = "string (strict format ART-001)"
        elif col == "Record_ID":
            val_spec = f"string (strict format {rec_prefix}-001, {rec_prefix}-002...)"
        elif col == "Year":
            val_spec = "2024"
        elif col == "Source_File":
            val_spec = "string (MANDATORY: exact filename of the main article PDF for this record)"
        elif col == "Supplements_Consulted":
            val_spec = "string (supplementary filenames separated by '; ' or NaN)"
        elif col == "Verification_Status":
            val_spec = "PENDING_HUMAN"
        elif col == "Outcome_Criterion":
            val_spec = "NOT_DEFINED"
        elif col in ("Standardized_Primary_Outcome", "Standardized_Outcome"):
            val_spec = "NaN"
        else:
            val_spec = f"{jtype} ({short_desc})" if short_desc else jtype

        if col == "Year":
            db_fields_lines.append(f'      {json.dumps(col)}: 2024')
        else:
            db_fields_lines.append(f'      {json.dumps(col)}: {json.dumps(val_spec)}')

    db_block = ",\n".join(db_fields_lines)

    article_names = [header_to_key.get(c, c) for c in meta["columns"] if c.lower() in ARTICLE_LEVEL_COLUMN_KEYS]
    article_cols = ", ".join(article_names) or "the bibliographic columns"
    if schema_mode:
        missing_rule = (
            "CLOSED SCHEMA: inside each Database record use ONLY the keys listed above (exactly as written). Never add, rename or split keys;\n"
            "a reported value without a key follows the protocol's rule for such values. Keys with listed values accept only those exact values.\n"
            "Essential rule: for missing or unverifiable values use null (or omit the key); never use 0, \"\" or \"Not reported\" for missing data.\n"
            "In Evidence, \"Column_Name\" is the record key (e.g., one of the keys above)."
        )
    else:
        missing_rule = (
            'Essential rule: For missing numeric values or unavailable data, strictly use the string "NaN" '
            '(never use null, empty string "", or 0 for unreported data).'
        )

    return f"""
MANDATORY OUTPUT FORMAT: VALID JSON ONLY.
Do not include any introductory text or Markdown fences outside the pure JSON object.
The response must be a single JSON object with exactly three keys, in this order: "Screening", "Database", "Evidence",
containing records for ALL article packages sent in this request. Do NOT return a "Dictionary": the application builds it
from the protocol.

{{
  "Screening": [
    {{
      "Document_ID": "string (e.g., ART-001)",
      "Article_ID": "string (strict format ART-001)",
      "Filename": "string (exact filename of the PDF or supplementary file)",
      "Document_Type": "Main article | Supplementary material",
      "Title": "string",
      "DOI": "string",
      "Main_Document": "string (exact filename of the main article PDF it belongs to)",
      "Expected_Supplements": "string",
      "Available_Supplements": "string",
      "Screening_Category": "Included | Review | Duplicate | Out of scope | Pending",
      "Justification": "string",
      "Canonical_ID": "string",
      "Processing_Status": "COMPLETE | PARTIAL | FAILED",
      "Records_Identified": 0,
      "Records_Extracted": 0,
      "Records_List": ["short unique label of EVERY record identified in this article, in order (main article entry only)"],
      "Pending_Issues": "string"
    }}
  ],
  "Database": [
    {{
      "Record_Label": "string (the exact label of this record in Screening.Records_List)",
{db_block}
    }}
  ],
  "Evidence": [
    {{
      "Evidence_ID": "string",
      "Article_ID": "string",
      "Record_ID": "string",
      "Column_Name": "string",
      "Original_Value": "string",
      "Original_Unit": "string",
      "Original_Basis": "string",
      "Recorded_Value": "string",
      "Value_Source": "TEXT | TABLE | FIGURE_LABEL | DIGITIZED | CALCULATED",
      "Filename": "string (exact filename of the main article or specific supplementary file)",
      "PDF_Page": "string",
      "Printed_Page": "string",
      "Section": "string",
      "Table_Figure": "string",
      "Sample_Series": "string",
      "Short_Excerpt": "string",
      "Conversion_Operation": "string",
      "Missing_Reason": "NOT_REPORTED | NOT_APPLICABLE | NOT_VERIFIABLE | CONFLICT | CRITERION_UNDEFINED",
      "Pending_Issue": "string",
      "Reviewer": "string",
      "Verification_Status": "PENDING | VERIFIED | DIVERGENT"
    }}
  ]
}}
{missing_rule}

OUTPUT SIZE RULES (they override any other instruction about how the JSON is written; they never reduce WHICH records are extracted):
1. ENUMERATE FIRST: in the main-article Screening entry, list EVERY record you identified in "Records_List" (one short unique label each,
   e.g. original sample code + the condition that distinguishes it) and set "Records_Identified" to its length. Write Screening before Database.
2. COMPACT RECORDS: inside each Database record, OMIT every column whose value would be "NaN". The application fills omitted columns with "NaN".
3. ARTICLE-LEVEL COLUMNS ONCE: write {article_cols} only in the FIRST Database record of each article.
   The application copies them to the other records of that article.
4. NEVER merge, summarize or drop records to save space, and never pick a single "representative" record. If the response may not
   fit all records, write the records in the order of Records_List and stop cleanly: the application will request the remaining ones.
5. EVIDENCE COMES LATER: return "Evidence": [] in this answer. The application asks for the Evidence of the extracted records in
   separate, smaller requests, so the whole output budget here goes to Screening and Database.
"""


# The extraction engine is extractor/engine.py; the generated script only holds its settings.


_SCRIPT_TEMPLATE = '''#!/usr/bin/env python3
"""
ALDET extraction job
Domain: {domain}
Generated automatically from: {prompt}

Only the settings of this extraction (prompt, columns, AI model and limits) are here.
The extraction engine is ALDET's _internal/src/extractor/engine.py.
"""

CONFIG = {{
{config}
}}

if __name__ == "__main__":
    from extractor import job

    job.configure(CONFIG)
    from extractor import engine

    engine.main()
'''


def _indent_continuation(value: str) -> str:
    """Indents the continuation lines of a multi-line value so the CONFIG dict stays readable."""
    return value.replace("\n", "\n    ")


def _docstring_safe(text: str) -> str:
    """Text from a prompt (or its file name) placed inside the generated script's docstring:
    one line, no quotes or backslashes, so it can never end the docstring or break the script."""
    return re.sub(r"[\x00-\x1f\x7f]+", " ", str(text)).replace("\\", "/").replace('"', "'").strip()[:200]


def render_extractor_script(
    meta: Dict[str, Any],
    excel_override: Optional[str] = None,
    provider: str = "gemini",
    model: str = "gemini-4-neon",
    fallback_models: Optional[List[str]] = None,
    base_url: str = "",
    rpm: int = 6,
    tpm: int = 180000,
    daily_limit: int = 450,
) -> str:
    raw_excel = excel_override or meta["excel_filename"]
    excel_output = raw_excel if ("/" in raw_excel or "\\" in raw_excel) else f"Results/{raw_excel}"
    json_schema = build_json_schema_instruction(meta)
    cols_formatted = "[\n" + ",\n".join(f"    {json.dumps(c, ensure_ascii=False)}" for c in meta["columns"]) + "\n]"
    rules_formatted = "[\n" + ",\n".join(f"    {json.dumps(r, ensure_ascii=False)}" for r in meta["validation_bullets"]) + "\n]" if meta["validation_bullets"] else "[]"

    settings = {
        "DEFAULT_PROVIDER": repr(provider),
        "DEFAULT_MODEL": repr(model),
        "DEFAULT_FALLBACK_MODELS": repr(fallback_models or []),
        "DEFAULT_BASE_URL": repr(base_url),
        "FREE_TIER_RPM": str(rpm),
        "FREE_TIER_TPM": str(tpm),
        "FREE_TIER_DAILY_LIMIT": str(daily_limit),
        "EXCEL_OUTPUT": repr(excel_output),
        "RECORD_ID_PREFIX": repr(meta["record_prefix"]),
        "AUDIT_SAMPLE_PERCENT": str(meta["audit_percent"]),
        "AUTO_CREATE_NEW_COLUMNS": repr(meta["auto_create_new_columns"]),
        "EXTRACT_FROM_FIGURES": repr(meta["extract_from_figures"]),
        "EXTRACT_FROM_CHARTS": repr(meta["extract_from_charts"]),
        "CANONICAL_HEADERS_DATABASE": cols_formatted,
        "SCHEMA_MODE": repr(meta.get("schema_mode", False)),
        "SCHEMA_KEY_TO_HEADER": repr(meta.get("schema_keys", {})),
        "SCHEMA_COLUMN_TYPES": repr(meta.get("col_types", {})),
        "SCHEMA_ALLOWED_VALUES": repr(meta.get("col_allowed", {})),
        "RECORD_ID_STYLE": repr(meta.get("record_id_style", "prefix")),
        "SCHEMA_REQUIRED_IF": repr(meta.get("col_required_if", {})),
        "CUSTOM_VALIDATION_RULES": rules_formatted,
        "EMBEDDED_OPERATIONAL_PROMPT": repr(meta["operational_text"]),
        "JSON_SCHEMA_INSTRUCTION": repr(json_schema),
        "EVIDENCE_GUIDE": repr(meta.get("evidence_guide", "")),
        "LOCAL_DICTIONARY_ROWS": repr(build_local_dictionary(meta)),
    }
    config = "\n".join(f"    {name!r}: {_indent_continuation(val)}," for name, val in settings.items())
    return _SCRIPT_TEMPLATE.format(
        domain=_docstring_safe(meta["research_domain"]),
        prompt=_docstring_safe(meta["prompt_filename"]),
        config=config,
    )


def write_extractor_script(
    prompt_path: Path,
    out_path: Path,
    excel_override: Optional[str] = None,
    provider: str = "gemini",
    model: str = "gemini-4-neon",
    fallback_models: Optional[List[str]] = None,
    base_url: str = "",
    rpm: int = 6,
    tpm: int = 180000,
    daily_limit: int = 450,
) -> Dict[str, Any]:
    """Reads a prompt, writes its extraction script to out_path and returns the prompt metadata."""
    op_elements, operational_text = read_prompt_elements(Path(prompt_path))
    meta = parse_prompt_metadata(op_elements, operational_text, Path(prompt_path))
    meta["evidence_guide"] = read_evidence_guide(Path(prompt_path))
    script_code = render_extractor_script(
        meta,
        excel_override=excel_override,
        provider=provider,
        model=model,
        fallback_models=fallback_models,
        base_url=base_url,
        rpm=rpm,
        tpm=tpm,
        daily_limit=daily_limit,
    )
    compile(script_code, str(out_path), "exec")  # also catches errors ast.parse misses (e.g. global order)
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_name(out_path.name + ".tmp")
    tmp_path.write_text(script_code, encoding="utf-8")
    os.replace(tmp_path, out_path)
    return meta


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate the extraction script (job settings) from an operational prompt.")
    parser.add_argument("--prompt", type=str, default="Prompts/prompt_data_extraction_guide.docx")
    parser.add_argument("--output", type=str, default="_internal/generated_scripts/generated_data_extraction.py")
    parser.add_argument("--excel-output", type=str, default=None)
    parser.add_argument("--provider", type=str, default="gemini", choices=["gemini", "claude", "openai", "deepseek", "openrouter", "custom"])
    parser.add_argument("--base-url", type=str, default="")
    parser.add_argument("--model", type=str, default="gemini-4-neon")
    parser.add_argument("--fallback-models", type=str, default="")
    parser.add_argument("--rpm", type=int, default=6)
    parser.add_argument("--tpm", type=int, default=180000)
    parser.add_argument("--daily-limit", type=int, default=450)

    args = parser.parse_args()
    prompt_path = Path(args.prompt)
    if not prompt_path.exists():
        print(f"ERROR: Prompt file '{prompt_path}' not found.")
        sys.exit(1)

    fallback_models = [m.strip() for m in (args.fallback_models or "").split(",") if m.strip()]
    out_path = Path(args.output)
    meta = write_extractor_script(
        prompt_path,
        out_path,
        excel_override=args.excel_output,
        provider=args.provider,
        model=args.model,
        fallback_models=fallback_models,
        base_url=args.base_url,
        rpm=args.rpm,
        tpm=args.tpm,
        daily_limit=args.daily_limit,
    )

    print()
    print(f"  ✓ Extraction script ready: {out_path}")
    print(f"    Prompt   : {prompt_path.name}  ({len(meta['columns'])} canonical columns)")
    print(f"    Output   : {args.excel_output or meta['excel_filename']}  (6 sheets + CSV)")
    print(f"    AI Engine: {args.provider.upper()} -> {args.model}  (RPM={args.rpm} · TPM={args.tpm:,} · RPD={args.daily_limit})")
    print(f"    Fallback : {', '.join(fallback_models) if fallback_models else 'Disabled'}")


if __name__ == "__main__":
    main()
