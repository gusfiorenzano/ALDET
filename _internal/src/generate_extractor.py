#!/usr/bin/env python3
"""
Prompt-to-Extractor Script Generator
====================================
Reads an operational data extraction prompt (.docx or .txt) created by
prompt_builder.py (or authored/edited manually in Word) and generates a
complete, standalone Python extraction script.

The generated script:
  - Supports 6 AI providers: Google Gemini, Anthropic Claude, OpenAI ChatGPT,
    DeepSeek, OpenRouter, and local/custom OpenAI-compatible endpoints
    (Ollama, LM Studio, vLLM, Mistral, etc.), with automatic PDF text fallback.
  - Enforces configurable RPM/TPM/RPD rate limiting, optional model fallback,
    graceful Ctrl+C pause/resume, scheduled start/stop windows, Pilot Mode,
    failed-article logging/retry, and live multi-batch ASCII progress bar + ETA.
  - Produces a styled 6-sheet English Excel workbook + UTF-8 CSV in results/:
      1. Summary    (PRISMA-style overview + per-column completeness %)
      2. Database   (canonical columns parsed from the prompt)
      3. Dictionary (variable metadata and definitions)
      4. Screening  (file inventory, inclusion/exclusion, DOI/title duplicate block)
      5. Evidence   (full per-value provenance and audit trail)
      6. Audit      (created in the app's Audit & Results step: full copied Database rows
                     + brown-headed Audit review columns with clickable dropdown)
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
        # A closed schema defines every column itself; only the record key is required.
        # Case variants (Source_file vs Source_File) are matched, never duplicated.
        present = {c.lower() for c in columns}
        mandatory_front = [c for c in ("Record_ID",) if c.lower() not in present]
        mandatory_back = []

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
            "a reported value without a key goes briefly into \"Notes\". Keys with listed values accept only those exact values.\n"
            "Essential rule: for missing or unverifiable values use null (or omit the key); never use 0, \"\" or \"Not reported\" for missing data.\n"
            "In Evidence, \"Column_Name\" is the record key (e.g., one of the keys above)."
        )
    else:
        missing_rule = (
            'Essential rule: For missing numeric values or unavailable data, strictly use the string "NaN" '
            '(never use null, empty string "", or 0 for unreported data).'
        )
        if meta.get("auto_create_new_columns"):
            missing_rule += (
                '\nA reported value that fits none of the columns above may go in a new column: list such values in the record\'s '
                '"Extra_Columns" as {"Column_Name": "...", "Value": "..."} pairs (ALDET adds the columns).'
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


SCREENING_CATEGORIES = ["Included", "Review", "Duplicate", "Out of scope", "Pending"]
VALUE_SOURCES = ["TEXT", "TABLE", "FIGURE", "FIGURE_LABEL", "DIGITIZED", "SUPPLEMENT_FIGURE", "CALCULATED"]
MISSING_REASONS = ["NOT_REPORTED", "NOT_APPLICABLE", "NOT_VERIFIABLE", "CONFLICT", "CRITERION_UNDEFINED"]


def column_kind(meta: Dict[str, Any], col: str) -> str:
    """'number', 'yesno', 'choice' or 'text': drives the response schema and the local value rules."""
    if meta.get("schema_mode"):
        if meta.get("col_allowed", {}).get(col):
            return "choice"
        return "number" if meta.get("col_types", {}).get(col) in ("number", "integer") else "text"
    jtype = infer_column_json_type(col, meta["col_descriptions"].get(col) or "")
    if jtype.startswith("number"):
        return "number"
    if jtype.startswith("Yes"):
        return "yesno"
    return "text"


def _obj(properties: Dict[str, Any], required: List[str]) -> Dict[str, Any]:
    return {"type": "object", "properties": properties, "required": required, "additionalProperties": False}


def _nullable(prop: Dict[str, Any]) -> Dict[str, Any]:
    """The value, or null (a missing value in a closed schema)."""
    desc = prop.pop("description", None)
    out: Dict[str, Any] = {"anyOf": [prop, {"type": "null"}]}
    if desc:
        out["description"] = desc
    return out


def build_response_schemas(meta: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """JSON Schemas the AI provider enforces on each kind of answer (structured output).

    With them the provider returns valid JSON with the right keys, types and allowed values, so
    fewer answers are lost to broken JSON or misnamed fields. Every request type has its own:
      plan      Screening + Database + Evidence (first answer for an article; also the full extraction)
      records   Database + Evidence (records requested by label)
      missing   Missing_Records (completeness check)
      repair    Database (schema corrections)
      evidence  Evidence (Evidence requests)
      review    Decisions (AI review of flagged values)
    Records never require a column: the answer omits NaN columns (OUTPUT SIZE RULES)."""
    string = {"type": "string"}
    schema_mode = bool(meta.get("schema_mode"))
    header_to_key = {h: k for k, h in meta.get("schema_keys", {}).items()}
    db_props: Dict[str, Any] = {"Record_Label": {"type": "string", "description": "Exact label of this record in Screening.Records_List"}}
    for col in meta["columns"]:
        key = header_to_key.get(col, col)
        if key in db_props:
            continue
        kind = column_kind(meta, col)
        desc = (meta["col_descriptions"].get(col) or "").strip()
        if col == "Record_ID":
            prop: Dict[str, Any] = {"type": "string"}
        elif col == "Year" and not schema_mode:
            prop = {"anyOf": [{"type": "integer"}, {"type": "string"}]}
        elif kind == "choice":
            prop = {"type": "string", "enum": list(meta["col_allowed"][col])}
        elif kind == "number":
            prop = {"type": "integer"} if meta.get("col_types", {}).get(col) == "integer" else {"type": "number"}
            if not schema_mode:
                prop = {"anyOf": [prop, {"type": "string"}]}  # "NaN"
        else:
            prop = {"type": "string"}
        if desc:
            prop["description"] = desc[:200]
        db_props[key] = _nullable(prop) if schema_mode and col != "Record_ID" else prop
    if meta.get("auto_create_new_columns"):
        db_props["Extra_Columns"] = {
            "type": "array",
            "description": "Values that fit no listed column (new columns): one {Column_Name, Value} per new column.",
            "items": _obj({"Column_Name": string, "Value": string}, ["Column_Name", "Value"]),
        }
    database = {"type": "array", "items": _obj(db_props, ["Record_Label"])}

    screening = {"type": "array", "items": _obj({
        "Article_ID": string,
        "Filename": string,
        "Document_Type": {"type": "string", "enum": ["Main article", "Supplementary material"]},
        "Title": string,
        "DOI": string,
        "Main_Document": string,
        "Expected_Supplements": string,
        "Available_Supplements": string,
        "Screening_Category": {"type": "string", "enum": SCREENING_CATEGORIES},
        "Justification": string,
        "Processing_Status": {"type": "string", "enum": ["COMPLETE", "PARTIAL", "FAILED"]},
        "Records_Identified": {"type": "integer"},
        "Records_Extracted": {"type": "integer"},
        "Records_List": {"type": "array", "items": string},
        "Pending_Issues": string,
    }, ["Filename", "Document_Type", "Screening_Category", "Records_Identified", "Records_List"])}

    evidence = {"type": "array", "items": _obj({
        "Record_ID": string,
        "Column_Name": string,
        "Original_Value": string,
        "Original_Unit": string,
        "Original_Basis": string,
        "Recorded_Value": string,
        "Value_Source": {"type": "string", "enum": VALUE_SOURCES},
        "Filename": string,
        "PDF_Page": string,
        "Printed_Page": string,
        "Section": string,
        "Table_Figure": string,
        "Sample_Series": string,
        "Short_Excerpt": {"type": "string", "description": "Text copied word for word from the file (ALDET looks for it in the file)"},
        "Conversion_Operation": string,
        "Missing_Reason": {"type": "string", "enum": MISSING_REASONS},
        "Pending_Issue": string,
    }, ["Record_ID", "Column_Name"])}

    decisions = {"type": "array", "items": _obj({
        "Issue_ID": string,
        "Action": {"type": "string", "enum": ["CONFIRMED", "CORRECTED", "SET_NAN"]},
        "Final_Value": string,
        "Justification": string,
        "Filename": string,
        "PDF_Page": string,
        "Short_Excerpt": {"type": "string", "description": "Text copied word for word from the file that supports Final_Value"},
    }, ["Issue_ID", "Action", "Final_Value", "Justification"])}

    return {
        "plan": _obj({"Screening": screening, "Database": database, "Evidence": evidence}, ["Screening", "Database", "Evidence"]),
        "records": _obj({"Database": database, "Evidence": evidence}, ["Database"]),
        "missing": _obj({"Missing_Records": {"type": "array", "items": string}}, ["Missing_Records"]),
        "repair": _obj({"Database": database}, ["Database"]),
        "evidence": _obj({"Evidence": evidence}, ["Evidence"]),
        "review": _obj({"Decisions": decisions}, ["Decisions"]),
    }


def build_column_kinds(meta: Dict[str, Any]) -> Dict[str, str]:
    """Kind of every column, by spreadsheet header and by JSON key (closed schemas)."""
    kinds = {col: column_kind(meta, col) for col in meta["columns"]}
    for key, header in meta.get("schema_keys", {}).items():
        if header in kinds:
            kinds[key] = kinds[header]
    return kinds


EXTRACTOR_TEMPLATE = r'''#!/usr/bin/env python3
"""
Automated Academic Literature Data Extractor
Domain: __RESEARCH_DOMAIN__
Generated automatically from: __PROMPT_FILENAME__

Multi-provider AI engine with RPM/TPM/RPD rate control, model fallback,
graceful Ctrl+C pause/resume, scheduled start/stop windows, Pilot Mode,
failed-article logging/retry, live multi-batch ASCII progress bar + ETA,
and styled 6-sheet English Excel workbook + UTF-8 CSV export.
"""

import os
import sys
import csv
import time
import json
import hashlib
import base64
import signal
import random
import argparse
import datetime
import tempfile
import shutil
import unicodedata
import re
import zipfile
import builtins
import threading
import xml.etree.ElementTree as ET
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path
from typing import List, Dict, Any, Optional, Tuple

import openpyxl
import requests
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter
from pypdf import PdfReader, PdfWriter
import logging

# pypdf warns once per font when the optional fontTools is missing; the text is still read.
logging.getLogger("pypdf").setLevel(logging.ERROR)

from aldet_shared import ALL_AUDIT_COLUMNS, add_audit_sheet, is_supplement_name, read_docx_xml_safely, redact_secrets, validate_http_url, weak_articles_in_report

genai = None
types = None
APIError = Exception

# ==============================================================================
# AI PROVIDER, MODEL & API PLAN RATE CONFIGURATION
# ==============================================================================
DEFAULT_PROVIDER = __DEFAULT_PROVIDER_REPR__
DEFAULT_MODEL = __DEFAULT_MODEL_REPR__
DEFAULT_FALLBACK_MODELS: List[str] = __DEFAULT_FALLBACK_MODELS_REPR__
DEFAULT_BASE_URL = __DEFAULT_BASE_URL_REPR__

FREE_TIER_RPM = __DEFAULT_RPM__
FREE_TIER_TPM = __DEFAULT_TPM__
FREE_TIER_DAILY_LIMIT = __DEFAULT_RPD__

PROVIDER_ENV_KEYS = {
    "gemini": "GEMINI_API_KEY",
    "claude": "ANTHROPIC_API_KEY",
    "openai": "OPENAI_API_KEY",
    "deepseek": "DEEPSEEK_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
    "custom": "CUSTOM_API_KEY",
}

PROVIDER_DEFAULT_URLS = {
    "openai": "https://api.openai.com/v1",
    "deepseek": "https://api.deepseek.com/v1",
    "openrouter": "https://openrouter.ai/api/v1",
    "custom": "http://localhost:11434/v1",
}

SUPPORTED_PROVIDERS = list(PROVIDER_ENV_KEYS.keys())

# One article per request: two articles in one call had to share a single output budget,
# which silently cut records from articles with many formulations/conditions.
DEFAULT_BATCH_SIZE = 1
MAX_BATCH_SIZE_MB = 3.5
MAX_BATCH_EST_TOKENS = 34000
MAX_FILES_PER_BATCH = 2
# Gemini 2.5+/3.x accept up to 65,536 output tokens (thinking tokens count against it).
# If a model rejects this value, ALDET falls back to FALLBACK_OUTPUT_TOKENS automatically.
MAX_OUTPUT_TOKENS = 65536
FALLBACK_OUTPUT_TOKENS = 32768
# Completeness: when an article has more records identified than returned (output limit hit),
# ALDET asks only for the missing records, RECORDS_PER_CONTINUATION at a time.
RECORDS_PER_CONTINUATION = 8
MAX_CONTINUATION_CALLS = 30
# Record list first: the first request for an article asks only for Screening and the list of every
# record (label per record); the records are then requested a few at a time. Any prompt benefits:
# the AI commits to the full list before spending its output budget on values.
ENUMERATE_FIRST = True
# What to do with an article that is already in the spreadsheet (same file, DOI or title):
# skip (default) | replace (the old rows are removed) | version (kept as a new article)
ON_DUPLICATE = "skip"
# Review_Flags sheet: values a person should look at (no Evidence, possible unit error, value
# removed by the schema, Evidence that does not support the value, incomplete article).
OUTLIER_FACTOR = 100.0
OUTLIER_MIN_VALUES = 8
# Completeness check: after the first answer, one short request asks the AI to re-read the article and
# list tested formulations missing from its own Records_List (small models tend to stop counting early).
VERIFY_RECORD_LIST = True
# Evidence is requested apart from the extraction, a few records at a time: in the same answer it
# competed with the records for the output budget and came back almost empty.
EVIDENCE_PASS = True
EVIDENCE_RECORDS_PER_CALL = 5
# Articles extracted at the same time (--workers). 0 = automatic: about one article per 3
# requests/min of the plan, so the RPM limit, not waiting for each answer, sets the pace.
MAX_PARALLEL_ARTICLES = 8
AUTO_PARALLEL_CAP = 4
# Articles that failed for a temporary reason (busy server, rate limit, timeout, network,
# broken JSON) are tried again at the end of the run, after a growing pause.
AUTO_RETRY_WAITS_SEC = (30, 90, 180)
HTTP_TIMEOUT_MS = 300000

DEFAULT_INPUT_DIR = "Articles"
STATE_FILE = "_internal/state/extraction_state.json"
FAILED_FILE = "_internal/state/failed_files.json"
EXCEL_OUTPUT = __EXCEL_OUTPUT_REPR__
RECORD_ID_PREFIX = __RECORD_PREFIX_REPR__
AUDIT_SAMPLE_PERCENT = __AUDIT_PERCENT__
AUTO_CREATE_NEW_COLUMNS = __AUTO_CREATE_NEW_COLUMNS__
EXTRACT_FROM_FIGURES = __EXTRACT_FROM_FIGURES__
EXTRACT_FROM_CHARTS = __EXTRACT_FROM_CHARTS__

PAUSE_REQUESTED = False
# Windows: helper programs (LibreOffice, antiword) start without a console window.
_NO_WINDOW: Dict[str, Any] = {"creationflags": 0x08000000} if os.name == "nt" else {}

class _ThreadState(threading.local):
    """Per-thread status: several articles can be extracted at the same time (--workers)."""

    def __init__(self) -> None:
        self.last_api_error = ""
        self.last_used_model = ""
        self.tag = ""  # e.g. "[#3]": marks the lines a parallel worker prints
        self.finishing = False  # this thread's article was started before a pause: finish it
        self.req_count = 0  # AI answers received for the current article (Quality_Report)
        self.tok_count = 0  # tokens reported by the provider for the current article
        self.plan_model_used = ""  # --plan-model, when it answered for the current article


_TS = _ThreadState()
_PRINT_LOCK = threading.RLock()
_LINE_START_RE = re.compile(r"^(\s*)(?=\S)", re.MULTILINE)


def print(*args, **kwargs) -> None:  # noqa: A001 - shadows the builtin for this script only
    """Thread-safe print; a parallel worker's lines start with its batch tag."""
    tag = _TS.tag
    if tag and args and kwargs.get("file") is None:
        text = kwargs.pop("sep", " ").join(str(a) for a in args)
        args = (_LINE_START_RE.sub(lambda m: m.group(1) + tag + " ", text),)
    with _PRINT_LOCK:
        builtins.print(*args, **kwargs)
EXHAUSTED_MODELS: set = set()
ACTIVE_FALLBACK_MODELS: List[str] = []


def _daily_quota_note(model: str, err_text: str = "") -> str:
    """What happens after a daily quota error, plus the quota the provider names."""
    m = re.search(r"quota_?id['\"]?\s*[:=]\s*['\"]?([A-Za-z0-9_\-]+)", err_text or "", re.I)
    v = re.search(r"quota_?value['\"]?\s*[:=]\s*['\"]?(\d+)", err_text or "", re.I)
    quota = f"Provider quota: {m.group(1)}" + (f" (limit {v.group(1)})" if v else "") + ". " if m else ""
    nxt = [f for f in ACTIVE_FALLBACK_MODELS if f != model and f not in EXHAUSTED_MODELS]
    if nxt:
        return quota + f"Trying the backup model '{nxt[0]}'."
    return quota + ("No backup model is set, so the run stops here. Resume after the daily reset, "
                    "or pick 'When: Start NOW and continue day after day' to wait for it automatically.")
_ANSI_STRIP_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def _detect_ansi() -> bool:
    if os.environ.get("NO_COLOR") or not sys.stdout.isatty():
        return False
    if os.name == "nt":
        try:
            import ctypes
            k32 = ctypes.windll.kernel32
            h = k32.GetStdHandle(-11)
            mode = ctypes.c_ulong()
            if k32.GetConsoleMode(h, ctypes.byref(mode)):
                k32.SetConsoleMode(h, mode.value | 0x0004)
                return True
        except Exception:
            return False
    return True


_USE_COLOR = _detect_ansi()


def _st(text: str, code: str) -> str:
    return f"\033[{code}m{text}\033[0m" if _USE_COLOR else text


def _brand(s: str) -> str: return _st(s, "1;36")
def _accent(s: str) -> str: return _st(s, "36")
def _bold(s: str) -> str: return _st(s, "1;97")
def _ok(s: str) -> str: return _st(s, "1;32")
def _warn(s: str) -> str: return _st(s, "1;33")
def _err(s: str) -> str: return _st(s, "1;31")
def _dim(s: str) -> str: return _st(s, "90")


def _vlen(s: str) -> int:
    return len(_ANSI_STRIP_RE.sub("", s))


def _pad(s: str, width: int) -> str:
    return s + (" " * max(0, width - _vlen(s)))


def _divider(width: int = 74) -> str:
    return "  " + _dim("─" * width)


def _banner(title: str, subtitle: str = "", badge: str = "", width: int = 74) -> None:
    inner = width - 2
    print()
    print("  " + _brand("╭" + ("─" * inner) + "╮"))
    if badge:
        left = f"  {_bold(title)}"
        right = f"{_brand(badge)}  "
        gap = max(1, inner - _vlen(left) - _vlen(right))
        line1 = left + (" " * gap) + right
    else:
        line1 = _pad(f"  {_bold(title)}", inner)
    print("  " + _brand("│") + line1 + _brand("│"))
    if subtitle:
        print("  " + _brand("│") + _pad(f"  {_dim(subtitle)}", inner) + _brand("│"))
    print("  " + _brand("╰" + ("─" * inner) + "╯"))


def _log_step(tag: str, message: str) -> None:
    print(f"    {_brand('▸')} {_bold(tag)}  {message}", flush=True)


def _log_ok(message: str) -> None:
    print(f"    {_ok('✓')} {message}", flush=True)


def _log_warn(title: str, detail: str = "") -> None:
    print(f"    {_warn('!')} {_warn(title)}", flush=True)
    if detail:
        print(f"      {_dim(detail)}", flush=True)


def _log_err(title: str, detail: str = "") -> None:
    print(f"    {_err('✗')} {_err(title)}", flush=True)
    if detail:
        print(f"      {_dim(detail)}", flush=True)


def describe_api_error(raw_err: Any) -> Tuple[str, str]:
    """Classifies raw API/network/parse errors into a clear title and plain-English explanation."""
    clean = redact_secrets(str(raw_err or "")).replace("\n", " ").strip()
    low = clean.lower()
    if any(k in low for k in ("perday", "requests_per_day", "requests per day", "daily limit", "quota exceeded for metric")):
        return (
            "Daily API Quota Reached",
            "Your provider's daily request cap was reached. Progress is saved — resume tomorrow or switch model/plan in AI & API Key.",
        )
    if any(k in low for k in ("401", "403", "api_key_invalid", "invalid_api_key", "unauthorized", "permission_denied", "authentication")):
        return (
            "API Authentication Error (401/403)",
            "Your API key was rejected or does not have access to this model. Verify your key in AI & API Key.",
        )
    if any(k in low for k in ("429", "resource_exhausted", "rate_limit", "too many requests")):
        return (
            "Rate Limit Reached (429)",
            "Too many requests or tokens sent in a short window. ALDET will pause automatically and retry.",
        )
    if any(k in low for k in ("500", "502", "503", "529", "overloaded", "unavailable", "service unavailable", "internal error")):
        return (
            "AI Server Temporarily Busy (5xx)",
            "The AI provider's server is overloaded or restarting. ALDET will wait and retry automatically.",
        )
    if any(k in low for k in ("404", "not found", "model_not_found")):
        return (
            "Model Not Found (404)",
            "This model ID is unavailable for your account/provider. Choose another model in AI & API Key.",
        )
    if any(k in low for k in ("timeout", "timed out", "readtimeout", "deadline_exceeded")):
        return (
            "Request Timed Out",
            "The AI took too long to finish this batch. ALDET will retry (or split multi-article batches into single papers).",
        )
    if any(k in low for k in ("json", "unterminated", "expecting", "extra data", "eof")):
        return (
            "Incomplete / Invalid JSON Response",
            "The AI returned a truncated or malformed JSON response. ALDET will retry automatically.",
        )
    if any(k in low for k in ("connection", "nameresolution", "ssl", "socket", "network", "dns")):
        return (
            "Network / Connection Error",
            "Could not reach the AI server. Check your internet connection or custom Base URL.",
        )
    return ("API / Extraction Error", clean[:240] if clean else "Unknown error occurred.")


def sanitize_spreadsheet_cell(val: Any) -> Any:
    """Prevents Excel/CSV formula injection on untrusted string values."""
    if not isinstance(val, str) or not val:
        return val
    if val[0] in ("=", "@", "\t", "\r"):
        return "'" + val
    if val[0] in ("+", "-"):
        try:
            float(val)
        except ValueError:
            return "'" + val
    return val


def is_retryable_failure(reason: str) -> bool:
    """False for failures that waiting cannot fix (bad key, unknown model, daily quota)."""
    low = (reason or "").lower()
    return not any(k in low for k in ("authentication", "model not found", "daily api quota"))


def _stop_new_work() -> bool:
    """True once a pause is requested, except for articles already in progress: those are
    finished (retries and record completion included) and saved before the run stops."""
    return PAUSE_REQUESTED and not _TS.finishing


def _handle_pause_signal(_signum=None, _frame=None):
    global PAUSE_REQUESTED
    if not PAUSE_REQUESTED:
        PAUSE_REQUESTED = True
        print()
        _log_warn(
            "PAUSE REQUESTED — no new article will start",
            "Articles already in progress are finished and saved to Excel, then the extraction stops. "
            "Everything saved so far is safe. Pause again to stop at once (articles in progress are then redone next time).",
        )
    else:
        print()
        _log_err("STOPPED IMMEDIATELY", "Articles that were in progress were not saved; they will be extracted again when you resume.")
        sys.stdout.flush()
        os._exit(130)  # worker threads would keep sys.exit() waiting


def _count_pause_requests(path: str) -> int:
    try:
        with open(path, "r", encoding="utf-8") as f:
            return len(f.read().split())
    except OSError:
        return 0


def _watch_pause_file(path: str) -> None:
    """ALDET's window asks for a pause by adding a line to this file (on Windows a signal
    cannot reach a windowless process): each new line counts as one press of Pause."""
    seen = _count_pause_requests(path)
    while True:
        time.sleep(0.5)
        n = _count_pause_requests(path)
        while seen < n:
            seen += 1
            _handle_pause_signal()


def parse_schedule_time(time_str: str, reference: Optional[datetime.datetime] = None) -> datetime.datetime:
    ref = reference or datetime.datetime.now()
    s = time_str.strip()
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.datetime.strptime(s, fmt)
        except ValueError:
            pass
    for fmt in ("%H:%M", "%H:%M:%S"):
        try:
            parsed_t = datetime.datetime.strptime(s, fmt).time()
            candidate = datetime.datetime.combine(ref.date(), parsed_t)
            if candidate <= ref:
                candidate += datetime.timedelta(days=1)
            return candidate
        except ValueError:
            pass
    raise ValueError(f"Invalid schedule time format '{time_str}'. Use 'HH:MM' or 'YYYY-MM-DD HH:MM'.")


def wait_until_start_time(start_dt: datetime.datetime) -> bool:
    last_print = 0.0
    print(f"[Schedule] Extraction scheduled to start at: {start_dt.strftime('%Y-%m-%d %H:%M:%S')}")
    print("[Schedule] Waiting... (Press Ctrl+C anytime to cancel)")
    while datetime.datetime.now() < start_dt:
        if PAUSE_REQUESTED:
            print("[Schedule] Cancelled before start.")
            return False
        remaining = (start_dt - datetime.datetime.now()).total_seconds()
        now_t = time.time()
        if now_t - last_print >= 60.0 or remaining <= 10:
            mins, secs = divmod(max(0, int(remaining)), 60)
            hrs, mins = divmod(mins, 60)
            print(f"  -> [Schedule] Starts in {hrs:02d}h {mins:02d}m {secs:02d}s...", flush=True)
            last_print = now_t
        time.sleep(min(1.0, max(0.1, remaining)))
    print(f"[Schedule] Start time reached ({datetime.datetime.now().strftime('%H:%M:%S')}). Starting extraction!")
    return True


SUPPORTED_EXTENSIONS = {
    '.pdf': 'application/pdf',
    '.docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    '.doc': 'application/msword',
    '.xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    '.xls': 'application/vnd.ms-excel',
    '.csv': 'text/csv',
    '.txt': 'text/plain',
    '.png': 'image/png',
    '.jpg': 'image/jpeg',
    '.jpeg': 'image/jpeg',
    '.tif': 'image/tiff',
    '.tiff': 'image/tiff'
}

HEADERS_SCREENING = [
    "Document_ID", "Article_ID", "Filename", "Document_Type", "Title", "DOI",
    "Main_Document", "Expected_Supplements", "Available_Supplements",
    "Screening_Category", "Justification", "Canonical_ID", "Processing_Status",
    "Records_Identified", "Records_Extracted", "Extraction_Model", "Pending_Issues"
]

HEADERS_DICTIONARY = [
    "Column_Name", "Definition", "Data_Type", "Unit", "Basis_Denominator",
    "Entity_or_Phase", "Method", "Time_Condition", "Original_Nomenclatures",
    "Provisional_Role", "Allowed_Values", "Conversion_Rule", "Notes"
]

HEADERS_EVIDENCE = [
    "Evidence_ID", "Article_ID", "Record_ID", "Column_Name", "Original_Value",
    "Original_Unit", "Original_Basis", "Recorded_Value", "Value_Source",
    "Filename", "PDF_Page", "Printed_Page", "Section", "Table_Figure",
    "Sample_Series", "Short_Excerpt", "Conversion_Operation", "Missing_Reason",
    "Pending_Issue", "Reviewer", "Verification_Status"
]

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


SHEET_THEMES = {
    "Summary":    ("4B2C5E", "4B2C5E"),
    "Database":   ("1F4E78", "1F4E78"),
    "Dictionary": ("2E75B6", "2E75B6"),
    "Screening":  ("3B5998", "3B5998"),
    "Evidence":   ("375623", "375623"),
    "Audit":      ("833C0C", "833C0C"),
    "Review_Flags": ("BF8F00", "BF8F00"),
    "Quality_Report": ("7030A0", "7030A0"),
    "AI_Checks": ("2E75B6", "2E75B6"),
}

CANONICAL_HEADERS_DATABASE = __CANONICAL_HEADERS_REPR__
COLUMN_SYNONYM_MAP: Dict[str, str] = {}
# Closed schema (Markdown prompt with a | Key | Excel_header | Type | Allowed | Rule | table).
SCHEMA_MODE = __SCHEMA_MODE__
SCHEMA_KEY_TO_HEADER: Dict[str, str] = __SCHEMA_KEYS_REPR__
SCHEMA_COLUMN_TYPES: Dict[str, str] = __SCHEMA_TYPES_REPR__
SCHEMA_ALLOWED_VALUES: Dict[str, List[str]] = __SCHEMA_ALLOWED_REPR__
RECORD_ID_STYLE = __RECORD_ID_STYLE_REPR__
SCHEMA_REQUIRED_IF: Dict[str, str] = __SCHEMA_REQUIRED_IF_REPR__
# Records that break the schema (type, allowed value, Required_if, unknown key) are sent back to the
# AI with the list of problems, in groups, before anything still wrong is blanked and flagged.
SCHEMA_REPAIR_MAX_CALLS = 3
SCHEMA_REPAIR_RECORDS_PER_CALL = 8
# "None" is a real category when a column allows it (e.g. Comparator = None).
_NONE_IS_VALUE = any(str(a).strip().lower() == "none" for vals in SCHEMA_ALLOWED_VALUES.values() for a in vals)
CUSTOM_VALIDATION_RULES = __CUSTOM_VALIDATION_RULES_REPR__
EMBEDDED_OPERATIONAL_PROMPT = __EMBEDDED_PROMPT_REPR__
JSON_SCHEMA_INSTRUCTION = __JSON_SCHEMA_REPR__
# Second-pass (Evidence) rules written in the prompt, sent with each Evidence request.
EVIDENCE_GUIDE = __EVIDENCE_GUIDE_REPR__
LOCAL_DICTIONARY_ROWS: List[Dict[str, str]] = __LOCAL_DICTIONARY_REPR__
# JSON Schemas for structured output, one per request type (see the generator's build_response_schemas)
RESPONSE_SCHEMAS: Dict[str, Dict[str, Any]] = __RESPONSE_SCHEMAS_REPR__
# number | yesno | choice | text per column (header and JSON key): drives the local value rules
COLUMN_KINDS: Dict[str, str] = __COLUMN_KINDS_REPR__
ARTICLE_LEVEL_COLUMN_KEYS = {
    "article_title", "authors", "year", "doi", "article_summary", "journal", "publication_year",
}


def estimate_file_tokens(file_path: Path) -> int:
    try:
        size_mb = file_path.stat().st_size / (1024.0 * 1024.0)
    except Exception:
        size_mb = 1.0
    if file_path.suffix.lower() == '.pdf':
        return max(3500, int(size_mb * 4500))
    return max(1500, int(size_mb * 3500))


def estimate_batch_tokens(batch: List[Tuple[Path, List[Path]]], prompt_text: str) -> int:
    prompt_tokens = len(prompt_text) // 4 + 2500
    doc_tokens = sum(estimate_file_tokens(m) + sum(estimate_file_tokens(s) for s in supps) for m, supps in batch)
    return prompt_tokens + doc_tokens


def compute_backoff_seconds(
    err_msg: str,
    attempt: int,
    retry_after_header: Optional[str] = None,
    base_delay: float = 4.0,
    max_delay: float = 90.0,
) -> float:
    """Computes exponential backoff with jitter, honoring Retry-After / retryDelay when smaller/sensible."""
    if retry_after_header:
        try:
            hdr_val = float(retry_after_header)
            if 0.5 <= hdr_val <= max_delay:
                return hdr_val + random.uniform(0.5, 2.0)
        except ValueError:
            pass
    m = re.search(r"retryDelay['\"]?\s*:\s*['\"](\d+(?:\.\d+)?)s['\"]", err_msg or "")
    if m:
        try:
            return min(max_delay, max(2.0, float(m.group(1)) + random.uniform(0.5, 2.0)))
        except ValueError:
            pass
    return min(max_delay, base_delay * (2 ** attempt) + random.uniform(0.5, 2.5))


_ALL_LIMITERS: List[Any] = []


class RateLimiter:
    """Integrated RPM, 60s sliding-window TPM, and RPD rate controller."""
    def __init__(self, rpm: int = FREE_TIER_RPM, tpm: int = FREE_TIER_TPM, daily_limit: int = FREE_TIER_DAILY_LIMIT, state_file: str = STATE_FILE):
        self.rpm = max(1, int(rpm))
        self.interval = 60.0 / float(self.rpm)
        self.tpm_limit = tpm
        self.daily_limit = daily_limit
        self.state_file = state_file
        # Set when the provider answers that the daily quota is used up. Kept in memory only:
        # the request count saved for the day stays the real one.
        self.quota_exhausted = False
        self.last_call_start = 0.0
        self.last_request_duration = 0.0
        self.last_call_tokens = 0
        self.request_timestamps: List[float] = []
        self.token_history: List[Tuple[float, int]] = []
        # Parallel workers share this limiter: _lock guards the counters and the state file,
        # _slot_lock makes workers queue for request slots one at a time.
        self._lock = threading.RLock()
        self._slot_lock = threading.Lock()
        self.state = self.load_state()
        _ALL_LIMITERS.append(self)

    def load_state(self) -> Dict[str, Any]:
        today_str = datetime.date.today().isoformat()
        if os.path.exists(self.state_file):
            try:
                with open(self.state_file, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                    if data.get("date") == today_str:
                        data.setdefault("requests_today", 0)
                        data.setdefault("tokens_today", 0)
                        data.setdefault("processed_files", {})
                        return data
                    data["date"] = today_str
                    data["requests_today"] = 0
                    data["tokens_today"] = 0
                    return data
            except Exception:
                pass
        return {"date": today_str, "requests_today": 0, "tokens_today": 0, "processed_files": {}}

    def save_state(self):
        with self._lock:
            state_p = Path(self.state_file)
            state_p.parent.mkdir(parents=True, exist_ok=True)
            tmp_p = state_p.with_suffix(".json.tmp")
            with open(tmp_p, 'w', encoding='utf-8') as f:
                json.dump(self.state, f, indent=2, ensure_ascii=False)
            os.replace(tmp_p, state_p)

    def mark_processed(self, filename: str) -> None:
        with self._lock:
            self.state["processed_files"][filename] = datetime.datetime.now().isoformat()
            self.state["last_completed_article"] = filename
            self.save_state()

    def can_make_request(self) -> bool:
        with self._lock:
            today_str = datetime.date.today().isoformat()
            if self.state.get("date") != today_str:
                self.state["date"] = today_str
                self.state["requests_today"] = 0
                self.state["tokens_today"] = 0
                self.save_state()
            return not self.quota_exhausted and self.state["requests_today"] < self.daily_limit

    def record_request(self, estimated_tokens: int = 0):
        with self._lock:
            self.state["requests_today"] = int(self.state.get("requests_today", 0)) + 1
            if estimated_tokens > 0:
                self.state["tokens_today"] = int(self.state.get("tokens_today", 0)) + int(estimated_tokens)
                self.token_history.append((time.monotonic(), estimated_tokens))
            self.last_call_tokens = estimated_tokens
            self.save_state()

    def update_actual_tokens(self, actual_tokens: int, estimated_tokens: int):
        _TS.tok_count += max(0, int(actual_tokens or 0))
        with self._lock:
            effective_tok = max(actual_tokens, estimated_tokens)
            self.last_call_tokens = effective_tok
            if actual_tokens > 0:
                delta = int(actual_tokens) - int(estimated_tokens)
                self.state["tokens_today"] = max(0, int(self.state.get("tokens_today", 0)) + delta)
                self.save_state()
            if not self.token_history:
                self.token_history.append((time.monotonic(), effective_tok))
                return
            last_ts, _ = self.token_history[-1]
            self.token_history[-1] = (last_ts, effective_tok)

    def _prune_token_window(self, now: float):
        self.token_history = [(ts, tok) for ts, tok in self.token_history if now - ts < 62.0]
        self.request_timestamps = [ts for ts in self.request_timestamps if now - ts < 60.5]

    def record_request_duration(self, duration_sec: float) -> None:
        """Records real request latency so RPM cooldowns subtract actual request time."""
        self.last_request_duration = max(0.0, float(duration_sec))

    def wait_for_slot(self, estimated_tokens: int = 0):
        """Dynamic RPM + TPM rate limiter: spaces request starts by 60/RPM seconds and keeps the
        60-second request and token windows under their limits. Parallel workers queue here."""
        with self._slot_lock:
            with self._lock:
                self._prune_token_window(time.monotonic())
                since_last = time.monotonic() - self.last_call_start if self.last_call_start > 0 else None
                proportional_delay = (float(self.last_call_tokens) / float(max(self.tpm_limit, 1))) * 60.0 if self.last_call_tokens > 0 else 0.0
                required_interval = max(self.interval, proportional_delay)
            if since_last is not None and since_last < required_interval:
                sleep_needed = required_interval - since_last
                print(f"    {_dim(f'[RPM Sync] waiting {sleep_needed:.1f}s for the {self.rpm} requests/min limit...')}", flush=True)
                time.sleep(sleep_needed)

            while True:
                with self._lock:
                    now = time.monotonic()
                    self._prune_token_window(now)
                    if len(self.request_timestamps) < self.rpm:
                        break
                    wait_rpm = max(0.5, 60.2 - (now - self.request_timestamps[0]))
                    n_req = len(self.request_timestamps)
                print(f"    {_dim(f'[RPM Sync] {n_req}/{self.rpm} requests in last 60s — waiting {wait_rpm:.1f}s...')}", flush=True)
                time.sleep(wait_rpm)

            if estimated_tokens > 0:
                while True:
                    with self._lock:
                        now = time.monotonic()
                        self._prune_token_window(now)
                        used_tpm = sum(tok for _, tok in self.token_history)
                        if used_tpm == 0 or (used_tpm + estimated_tokens <= self.tpm_limit):
                            break
                        wait_tpm = max(1.0, 62.5 - (now - self.token_history[0][0]))
                    print(
                        f"    {_dim(f'[TPM Sync] Token window near limit ({used_tpm:,}/{self.tpm_limit:,} TPM) — pausing {wait_tpm:.1f}s...')}",
                        flush=True
                    )
                    time.sleep(wait_tpm)

            with self._lock:
                now = time.monotonic()
                self.last_call_start = now
                self.request_timestamps.append(now)


def normalize_text_for_matching(text: str) -> str:
    if not text:
        return ""
    s = unicodedata.normalize('NFKD', str(text)).encode('ascii', 'ignore').decode('ascii').lower()
    s = re.sub(r'[^a-z0-9]', ' ', s)
    return ' '.join(s.split())


def normalize_doi(doi: Any) -> str:
    if not doi or str(doi).strip() in ("", "NaN", "None", "null"):
        return ""
    s = str(doi).strip().lower()
    s = re.sub(r'^https?://(dx\.)?doi\.org/', '', s)
    s = re.sub(r'^doi:\s*', '', s)
    return s.strip()


def extract_docx_snippet(path: Path) -> str:
    try:
        xml_content = read_docx_xml_safely(path)
        tree = ET.fromstring(xml_content)
        ns = {'w': 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'}
        texts = [t.text for t in tree.findall('.//w:t', ns) if t.text]
        return ' '.join(texts[:60])
    except Exception:
        return ''


def is_supplementary_file(path: Path) -> bool:
    return is_supplement_name(path.name)


def catalog_input_files(input_dir: Path) -> Tuple[List[Path], Dict[str, List[Path]]]:
    all_files = [
        f for f in input_dir.iterdir()
        if f.is_file()
        and not f.name.startswith(".")
        and not f.name.startswith("~$")
        and f.suffix.lower() in SUPPORTED_EXTENSIONS
    ]
    supp_files = [f for f in all_files if is_supplementary_file(f)]
    main_papers = sorted([f for f in all_files if not is_supplementary_file(f)], key=lambda x: x.name)
    main_to_supps: Dict[str, List[Path]] = {m.name: [] for m in main_papers}

    marker_suffix = re.compile(
        r"[_\-. ]+(?:supplementary|supplement|suppl|supp|si|esm)"
        r"(?:[_\-. ]*(?:materials?|data|info|information|file))?(?:[_\-. ]*\d+)?$",
        re.IGNORECASE,
    )
    for s in supp_files:
        # Explicit marker ('<article name>_supplement', '_supplement_2', ...): exact link.
        base = marker_suffix.sub("", s.stem).lower()
        exact = [m for m in main_papers if m.stem.lower() == base]
        if exact:
            main_to_supps[exact[0].name].append(s)
            continue
        s_stem_norm = normalize_text_for_matching(s.stem)
        s_snippet_norm = normalize_text_for_matching(extract_docx_snippet(s) if s.suffix.lower() == '.docx' else "")
        best_main, best_score = None, 0.0
        for m in main_papers:
            words_m = set(normalize_text_for_matching(m.stem).split())
            words_s = set(s_stem_norm.split())
            words_snip = set(s_snippet_norm.split()) if s_snippet_norm else set()
            overlap_stem = len(words_m.intersection(words_s)) / max(len(words_m), 1)
            overlap_snip = len(words_m.intersection(words_snip)) / max(len(words_m), 1) if words_snip else 0.0
            score = max(overlap_stem, overlap_snip)
            if score > best_score:
                best_score, best_main = score, m
        if best_main and best_score >= 0.40:
            main_to_supps[best_main.name].append(s)
    return main_papers, main_to_supps


def build_smart_batches(
    pending_papers: List[Path],
    main_to_supps: Dict[str, List[Path]],
    prompt_len_chars: int = 30000,
    target_batch_size: int = DEFAULT_BATCH_SIZE,
    max_batch_mb: float = MAX_BATCH_SIZE_MB,
    max_batch_tokens: int = MAX_BATCH_EST_TOKENS,
    max_files_per_batch: int = MAX_FILES_PER_BATCH
) -> List[List[Tuple[Path, List[Path]]]]:
    base_prompt_tokens = (prompt_len_chars // 4) + 2500
    batches: List[List[Tuple[Path, List[Path]]]] = []
    current_batch: List[Tuple[Path, List[Path]]] = []
    current_mb, current_doc_tokens, current_file_count = 0.0, 0, 0

    for main_p in pending_papers:
        supps = main_to_supps.get(main_p.name, [])
        all_bundle = [main_p] + supps
        bundle_mb = sum((f.stat().st_size / (1024.0 * 1024.0)) for f in all_bundle if f.exists())
        bundle_tokens = sum(estimate_file_tokens(f) for f in all_bundle if f.exists())
        bundle_count = len(all_bundle)

        if current_batch and (
            len(current_batch) >= target_batch_size
            or (current_mb + bundle_mb > max_batch_mb)
            or (base_prompt_tokens + current_doc_tokens + bundle_tokens > max_batch_tokens)
            or (current_file_count + bundle_count > max_files_per_batch)
        ):
            batches.append(current_batch)
            current_batch, current_mb, current_doc_tokens, current_file_count = [], 0.0, 0, 0

        current_batch.append((main_p, supps))
        current_mb += bundle_mb
        current_doc_tokens += bundle_tokens
        current_file_count += bundle_count

    if current_batch:
        batches.append(current_batch)
    return batches


def extract_json_from_response(text: str) -> Dict[str, Any]:
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL | re.IGNORECASE).strip()
    if text.startswith("```json"):
        text = text[7:]
    elif text.startswith("```"):
        text = text[3:]
    if text.endswith("```"):
        text = text[:-3]
    text = text.strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError as e:
        start, end = text.find('{'), text.rfind('}')
        if start != -1 and end != -1 and end > start:
            return json.loads(text[start:end + 1])
        raise e


def _strip_json_wrappers(text: str) -> str:
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.DOTALL | re.IGNORECASE).strip()
    if text.startswith("```json"):
        text = text[7:]
    elif text.startswith("```"):
        text = text[3:]
    if text.endswith("```"):
        text = text[:-3]
    return text.strip()


def salvage_truncated_json(text: str) -> Dict[str, Any]:
    """Recovers every COMPLETE item of each top-level list from a JSON response cut off by the output limit.

    A response that hits the output-token limit ends mid-record, so json.loads fails on all of it.
    Instead of discarding (and paying again for) everything, keep the records that were fully written.
    """
    text = _strip_json_wrappers(text)
    decoder = json.JSONDecoder()
    out: Dict[str, Any] = {}
    for key in ("Screening", "Database", "Evidence", "Dictionary", "Missing_Records"):
        m = re.search(r'"' + key + r'"\s*:\s*\[', text)
        if not m:
            continue
        pos = m.end()
        items: List[Any] = []
        while True:
            while pos < len(text) and text[pos] in " \t\r\n,":
                pos += 1
            if pos >= len(text) or text[pos] == "]":
                break
            try:
                obj, pos = decoder.raw_decode(text, pos)
            except json.JSONDecodeError:
                break
            items.append(obj)
        out[key] = items
    return out


def parse_model_output(text: str, truncated: bool) -> Optional[Dict[str, Any]]:
    """Parses the model's JSON; on a truncated/broken response keeps the complete records and flags it."""
    if not truncated:
        try:
            parsed = extract_json_from_response(text)
            if isinstance(parsed, dict):
                return parsed
        except (json.JSONDecodeError, ValueError):
            pass
    salvaged = salvage_truncated_json(text)
    if not any(salvaged.get(k) for k in ("Screening", "Database", "Evidence", "Missing_Records")):
        return None
    salvaged["_truncated"] = True
    n_db = len(salvaged.get("Database", []))
    _log_warn(
        "Response cut by the output-token limit" if truncated else "Malformed JSON response",
        f"Kept {n_db} complete record(s); ALDET will request the missing records separately.",
    )
    return salvaged


def sanitize_filename_for_upload(name: str) -> str:
    s = name.replace('\r', ' ').replace('\n', ' ')
    s = unicodedata.normalize('NFKD', s).encode('ascii', 'ignore').decode('ascii')
    s = s.replace(':', '_').replace('–', '-').replace('—', '-')
    return re.sub(r'\s+', '_', s)


def wait_for_file_active(client: Any, uploaded_file: Any, timeout_sec: float = 60.0) -> Any:
    start_t = time.time()
    current = uploaded_file
    while True:
        state_obj = getattr(current, "state", None)
        state_str = str(getattr(state_obj, "name", state_obj) or "").upper()
        if not state_str or "ACTIVE" in state_str:
            return current
        if "FAILED" in state_str:
            raise RuntimeError(f"File API processing failed for '{current.name}' (state={state_str}).")
        if time.time() - start_t > timeout_sec:
            return current
        time.sleep(2.0)
        current = client.files.get(name=current.name)


def upload_file_safely(client: Any, file_path: Path, max_retries: int = 4) -> Any:
    clean_upload_name = sanitize_filename_for_upload(file_path.name)
    mime_type = SUPPORTED_EXTENSIONS.get(file_path.suffix.lower(), 'application/octet-stream')
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_upload_file = Path(tmpdir) / clean_upload_name
        shutil.copy2(file_path, tmp_upload_file)
        for attempt in range(max_retries):
            try:
                uploaded = client.files.upload(file=str(tmp_upload_file), config={'mime_type': mime_type} if mime_type else None)
                return wait_for_file_active(client, uploaded)
            except Exception:
                if attempt < max_retries - 1:
                    time.sleep((6.0 * (1.5 ** attempt)) + random.uniform(1.0, 3.0))
                else:
                    raise


# Gemini uploads are kept for the whole article (the follow-up calls that complete its records
# reuse them) and recorded per project in UPLOAD_REGISTRY_FILE, so later runs and other prompts of
# the same project reuse an article already read instead of sending it again. Gemini deletes
# uploaded files by itself after 48 hours; an entry close to that is uploaded again.
_UPLOAD_CACHE: Dict[str, Any] = {}
_UPLOAD_LOCK = threading.Lock()
UPLOAD_REGISTRY_FILE = Path("_internal/state/article_uploads.json")
UPLOAD_LIFETIME_S = 47 * 3600       # Gemini keeps a file 48 h
UPLOAD_MIN_LEFT_S = 2 * 3600        # reuse only while this much time is left
_HASHES: Dict[Tuple[str, float, int], str] = {}


def _upload_key(file_path: Path) -> str:
    return str(Path(file_path).resolve())


def _file_hash(file_path: Path) -> str:
    st = file_path.stat()
    k = (_upload_key(file_path), st.st_mtime, st.st_size)
    if k not in _HASHES:
        _HASHES[k] = _compute_file_sha256(file_path)
    return _HASHES[k]


def _load_upload_registry() -> Dict[str, Any]:
    try:
        data = json.loads(UPLOAD_REGISTRY_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_upload_registry(reg: Dict[str, Any]) -> None:
    try:
        UPLOAD_REGISTRY_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = UPLOAD_REGISTRY_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(reg, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, UPLOAD_REGISTRY_FILE)
    except Exception:
        pass


def _registry_entry(file_path: Path) -> Optional[Dict[str, Any]]:
    """The project's record of this file's upload, if it can still be reused."""
    try:
        entry = _load_upload_registry().get(_file_hash(file_path))
    except Exception:
        return None
    if not isinstance(entry, dict) or float(entry.get("expires", 0)) - time.time() < UPLOAD_MIN_LEFT_S:
        return None
    return entry


def is_uploaded(file_path: Path) -> bool:
    file_path = pdf_for_upload(file_path)
    with _UPLOAD_LOCK:
        if _upload_key(file_path) in _UPLOAD_CACHE:
            return True
    return _registry_entry(file_path) is not None


def _reuse_registered_upload(client: Any, file_path: Path) -> Any:
    entry = _registry_entry(file_path)
    if entry is None:
        return None
    try:
        up = client.files.get(name=entry["name"])
        state_obj = getattr(up, "state", None)
        state = str(getattr(state_obj, "name", state_obj) or "").upper()
        return None if state and "ACTIVE" not in state else up
    except Exception:
        return None  # deleted or expired on the server: upload again


def _register_upload(file_path: Path, up: Any) -> None:
    try:
        key, size = _file_hash(file_path), file_path.stat().st_size
    except Exception:
        return
    exp = getattr(up, "expiration_time", None)
    expires = exp.timestamp() if hasattr(exp, "timestamp") else time.time() + UPLOAD_LIFETIME_S
    with _UPLOAD_LOCK:
        now = time.time()
        reg = {k: v for k, v in _load_upload_registry().items()
               if isinstance(v, dict) and float(v.get("expires", 0)) > now}
        reg[key] = {
            "name": getattr(up, "name", ""), "file": file_path.name, "size": size,
            "uploaded": datetime.datetime.now().isoformat(timespec="seconds"), "expires": expires,
        }
        _save_upload_registry(reg)


def upload_cached(client: Any, file_path: Path) -> Any:
    file_path = pdf_for_upload(file_path)
    key = _upload_key(file_path)
    with _UPLOAD_LOCK:
        up = _UPLOAD_CACHE.get(key)
    if up is None:
        up = _reuse_registered_upload(client, file_path)
        if up is None:
            up = upload_file_safely(client, file_path)
            _register_upload(file_path, up)
        with _UPLOAD_LOCK:
            _UPLOAD_CACHE[key] = up
    return up


def release_uploads(client: Any, paths: List[Path]) -> None:
    """Forgets the article's uploads for this run only. The files stay on the server, recorded in
    UPLOAD_REGISTRY_FILE, for the project's other runs and prompts; Gemini deletes them after 48 h."""
    for fp in paths:
        with _TRIM_LOCK:
            sent = _TRIMMED_PDFS.get(_upload_key(fp), fp)
        with _UPLOAD_LOCK:
            _UPLOAD_CACHE.pop(_upload_key(fp), None)
            _UPLOAD_CACHE.pop(_upload_key(sent), None)
    release_article_caches(client, paths)


def match_item_to_paper(item: Dict[str, Any], batch: List[Tuple[Path, List[Path]]]) -> Optional[str]:
    if len(batch) == 1:
        return batch[0][0].name
    candidates = [str(item.get(k, "")).strip() for k in ("Source_File", "Main_Document", "Filename")]
    for main_p, supps in batch:
        valid_names = {main_p.name, sanitize_filename_for_upload(main_p.name)}
        valid_norms = {normalize_text_for_matching(main_p.stem)}
        for s in supps:
            valid_names.update({s.name, sanitize_filename_for_upload(s.name)})
            valid_norms.add(normalize_text_for_matching(s.stem))
        for cand in candidates:
            if not cand or cand == "NaN":
                continue
            if cand in valid_names:
                return main_p.name
            cn = normalize_text_for_matching(Path(cand).stem)
            if cn and cn in valid_norms:
                return main_p.name
    item_title = normalize_text_for_matching(item.get("Article_Title") or item.get("Title") or "")
    if item_title:
        best_name, best_score = None, 0.0
        words_t = set(item_title.split())
        for main_p, _ in batch:
            words_m = set(normalize_text_for_matching(main_p.stem).split())
            if words_m:
                score = len(words_t.intersection(words_m)) / max(len(words_m), 1)
                if score > best_score:
                    best_score, best_name = score, main_p.name
        if best_name and best_score >= 0.35:
            return best_name
    return None


def split_batch_extraction_by_paper(batch_data: Dict[str, Any], batch: List[Tuple[Path, List[Path]]]) -> Dict[str, Dict[str, Any]]:
    if len(batch) == 1:
        return {batch[0][0].name: batch_data}
    per_paper: Dict[str, Dict[str, Any]] = {
        main_p.name: {"Screening": [], "Database": [], "Dictionary": batch_data.get("Dictionary", []), "Evidence": []}
        for main_p, _ in batch
    }
    art_id_to_paper: Dict[str, str] = {}
    for section in ("Screening", "Database", "Evidence"):
        raw_list = batch_data.get(section, [])
        if isinstance(raw_list, dict):
            raw_list = [raw_list]
        elif not isinstance(raw_list, list):
            raw_list = []
        for item in raw_list:
            if not isinstance(item, dict):
                continue
            matched = match_item_to_paper(item, batch)
            art_id = str(item.get("Article_ID", "")).strip()
            if matched and art_id and art_id != "NaN":
                art_id_to_paper[art_id] = matched
            elif not matched and art_id in art_id_to_paper:
                matched = art_id_to_paper[art_id]
            if matched and matched in per_paper:
                per_paper[matched][section].append(item)
    if batch_data.get("_truncated"):
        for pdata in per_paper.values():
            pdata["_truncated"] = True
    return per_paper


PDF_CACHE_DIR = Path("_internal/state/.pdf_cache")
TRIM_PDF_REFERENCES = True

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
    if not TRIM_PDF_REFERENCES or file_path.suffix.lower() != ".pdf":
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


def _compute_file_sha256(file_path: Path) -> str:
    h = hashlib.sha256()
    with open(file_path, "rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


# ------------------------------------------------------------------------------
# Article read cache (per project, shared by every spreadsheet)
# ------------------------------------------------------------------------------
# What the AI extracted from an article is kept in the project's state folder, keyed by the
# exact bytes of the article and its supplements plus the extraction prompt. Any later
# extraction in the project (a new spreadsheet, a reset, another run of the same prompt) reuses
# it instead of asking the AI again. Only complete extractions are kept: a PARTIAL article is
# always extracted again.
ARTICLE_CACHE_DIR = Path("_internal/state/.article_cache")
ARTICLE_CACHE_VERSION = "v2"  # v2: record list first, completeness check, separate Evidence
USE_ARTICLE_CACHE = True


def _article_cache_key(main_path: Path, supps: List[Path], system_prompt: str) -> Optional[str]:
    try:
        h = hashlib.sha256(ARTICLE_CACHE_VERSION.encode())
        h.update(hashlib.sha256(system_prompt.encode("utf-8", errors="ignore")).digest())
        h.update(_compute_file_sha256(main_path).encode())
        for s in sorted(supps, key=lambda p: p.name):
            h.update(b"|" + _compute_file_sha256(s).encode())
        return h.hexdigest()
    except OSError:
        return None


def load_cached_article(main_path: Path, supps: List[Path], system_prompt: str) -> Optional[Tuple[Dict[str, Any], str]]:
    """(extraction, model used) saved for this article and prompt, or None."""
    if not USE_ARTICLE_CACHE:
        return None
    key = _article_cache_key(main_path, supps, system_prompt)
    if not key:
        return None
    try:
        data = json.loads((ARTICLE_CACHE_DIR / f"{key}.json").read_text(encoding="utf-8"))
        pdata = data.get("extraction")
        if isinstance(pdata, dict) and (pdata.get("Screening") or pdata.get("Database")):
            return pdata, str(data.get("model") or "")
    except (OSError, ValueError):
        pass
    return None


def save_cached_article(main_path: Path, supps: List[Path], system_prompt: str, pdata: Dict[str, Any], model_used: str) -> None:
    """Keeps a complete extraction for later runs; never stops the extraction if it cannot."""
    try:
        db = pdata.get("Database") or []
        identified = _to_int(pdata.get("_identified"))
        if (identified and len(db) < identified) or (pdata.get("_truncated") and not identified):
            return  # PARTIAL: not worth reusing
        key = _article_cache_key(main_path, supps, system_prompt)
        if not key:
            return
        ARTICLE_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        payload = {
            "file": main_path.name,
            "supplements": [s.name for s in supps],
            "model": model_used,
            "saved": datetime.datetime.now().isoformat(timespec="seconds"),
            "extraction": pdata,
        }
        target = ARTICLE_CACHE_DIR / f"{key}.json"
        tmp = target.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, default=str), encoding="utf-8")
        os.replace(tmp, target)
    except Exception:
        pass


def extract_text_from_pdf(file_path: Path, max_chars: int = 160000, trim_references: Optional[bool] = None) -> str:
    do_trim = TRIM_PDF_REFERENCES if trim_references is None else bool(trim_references)
    cache_file: Optional[Path] = None
    try:
        file_hash = _compute_file_sha256(file_path)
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
        with tempfile.TemporaryDirectory() as tmp:
            converted = _convert_with_libreoffice(file_path, ".docx", Path(tmp))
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
        with tempfile.TemporaryDirectory() as tmp:
            converted = _convert_with_libreoffice(file_path, ".xlsx", Path(tmp))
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
        cache_file = PDF_CACHE_DIR / f"{_compute_file_sha256(file_path)}_{ext.lstrip('.')}_{DOC_TEXT_CACHE_VERSION}.txt"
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
        cache_dir = PDF_CACHE_DIR / f"{_compute_file_sha256(file_path)}_figures_{DOC_IMAGE_CACHE_VERSION}"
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
        with tempfile.TemporaryDirectory() as tmp:
            converted = _convert_with_libreoffice(file_path, ".docx", Path(tmp))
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


def build_batch_instruction(batch: List[Tuple[Path, List[Path]]], system_prompt: str, include_system_prompt: bool = True) -> str:
    packages_lines: List[str] = []
    total_files = 0
    for pkg_idx, (main_path, supplement_paths) in enumerate(batch, 1):
        total_files += 1 + len(supplement_paths)
        clean_main = sanitize_filename_for_upload(main_path.name)
        supp_str = "; ".join([s.name for s in supplement_paths]) if supplement_paths else "None provided"
        packages_lines.append(
            f"PACKAGE {pkg_idx}:\n"
            f"  - Main Article (exact filename to record in JSON): '{main_path.name}' (attached as: '{clean_main}')\n"
            f"  - Linked Supplementary Files: '{supp_str}'"
        )
    custom_rules_block = ""
    if CUSTOM_VALIDATION_RULES:
        custom_rules_block = "\n5. PROTOCOL-SPECIFIC VALIDATION RULES:\n" + "\n".join(f"   - {r}" for r in CUSTOM_VALIDATION_RULES) + "\n"

    prefix = f"{system_prompt}\n\n--------------------------------------------------------------------------------\n" if include_system_prompt else ""
    return f"""{prefix}MULTI-DOCUMENT BATCH STRUCTURE & CRITICAL EXTRACTION CHECKLIST:
You have been provided {total_files} attached file(s) corresponding to {len(batch)} article package(s):

{chr(10).join(packages_lines)}

MANDATORY RULES FOR COMPLETE READING WITHOUT SKIPPING ANY DOCUMENT OR RECORD:
1. COMPLETE READING: Read ALL {total_files} attached document(s) in full (main articles + all supplements) and extract ALL {len(batch)} package(s) completely without omitting any article, supplement, or record.
2. EXACT SOURCE FILE ATTRIBUTION:
   - In 'Screening': create rows for the Main Article and every Supplementary File of EACH package.
   - In 'Database': on every extracted record row, set 'Source_File' to the exact Main Article filename and 'Supplements_Consulted' to its linked supplements.
   - In 'Evidence': set 'Filename' to the exact filename where each value was found.
3. SCREENING & SCOPE: Papers that are Reviews, Duplicates, or Out of scope must be tagged accordingly in 'Screening' and must NOT generate rows in 'Database'.
4. MISSING VALUES & PURE NUMBERS: Strictly use "NaN" for all unavailable values (never leave blank, null, or 0 for unreported data).{custom_rules_block}
{JSON_SCHEMA_INSTRUCTION}
"""


_GEMINI_PROMPT_CACHE: Dict[Tuple[str, str], Optional[str]] = {}
_GEMINI_PROMPT_CACHE_LOCK = threading.Lock()


def _get_gemini_prompt_cache_name(client: Any, model: str, system_prompt: str) -> Optional[str]:
    """Creates/reuses a Gemini explicit context cache for the fixed protocol when supported."""
    if not system_prompt or len(system_prompt) < 4200:
        return None
    cache_key = (model, hashlib.sha256(system_prompt.encode("utf-8", errors="ignore")).hexdigest()[:16])
    with _GEMINI_PROMPT_CACHE_LOCK:
        return _create_gemini_prompt_cache(client, model, system_prompt, cache_key)


def _create_gemini_prompt_cache(client: Any, model: str, system_prompt: str, cache_key: Tuple[str, str]) -> Optional[str]:
    if cache_key in _GEMINI_PROMPT_CACHE:
        return _GEMINI_PROMPT_CACHE[cache_key]
    try:
        cached = client.caches.create(
            model=model,
            config=types.CreateCachedContentConfig(
                system_instruction=system_prompt,
                ttl="3600s",
            ),
        )
        cname = getattr(cached, "name", None)
        _GEMINI_PROMPT_CACHE[cache_key] = cname
        if cname:
            _log_ok(f"Gemini Context Cache active for protocol ({model})")
        return cname
    except Exception:
        _GEMINI_PROMPT_CACHE[cache_key] = None
        return None


# Explicit context cache of one article (prompt + PDF + supplements), reused by every request about
# that article: record list, completeness check, record groups and Evidence groups. Only where the
# plan allows explicit caching for the model; otherwise the requests go as before and Gemini's
# implicit caching (automatic, same prefix: protocol first, then the documents) still applies.
ARTICLE_CONTEXT_CACHE = True
ARTICLE_CACHE_TTL = "1800s"
_ARTICLE_CTX: Dict[Tuple[str, str], Optional[str]] = {}
_NO_EXPLICIT_CACHE: set = set()
_ARTICLE_CTX_LOCK = threading.Lock()


def _article_context_cache(client: Any, model: str, system_prompt: str, main_path: Path, content_parts: List[Any]) -> Optional[str]:
    if not ARTICLE_CONTEXT_CACHE or model in _NO_EXPLICIT_CACHE:
        return None
    key = (model, _upload_key(main_path))
    with _ARTICLE_CTX_LOCK:
        if key in _ARTICLE_CTX:
            return _ARTICLE_CTX[key]
    name = None
    try:
        cached = client.caches.create(
            model=model,
            config=types.CreateCachedContentConfig(
                system_instruction=system_prompt, contents=content_parts, ttl=ARTICLE_CACHE_TTL,
            ),
        )
        name = getattr(cached, "name", None)
        if name:
            _log_ok(f"Article cached on the server for its follow-up requests ({model})")
    except Exception as e:
        msg = str(e).lower()
        if not any(k in msg for k in ("minimum", "too small", "min_total_token", "token count")):
            # Free plans of some models have no explicit caching: stop trying for this model.
            with _ARTICLE_CTX_LOCK:
                first = model not in _NO_EXPLICIT_CACHE
                _NO_EXPLICIT_CACHE.add(model)
            if first:
                _log_step("Context cache", f"not available for {model} on this plan · requests go as usual "
                          "(Gemini's automatic caching still applies)")
    with _ARTICLE_CTX_LOCK:
        _ARTICLE_CTX[key] = name
    return name


def _drop_article_context_cache(model: str, main_path: Path) -> None:
    with _ARTICLE_CTX_LOCK:
        _ARTICLE_CTX[(model, _upload_key(main_path))] = None


def release_article_caches(client: Any, paths: List[Path]) -> None:
    """Deletes the article's explicit caches once the article is done (they also expire by themselves)."""
    if client is None:
        return
    keys = {_upload_key(p) for p in paths}
    with _ARTICLE_CTX_LOCK:
        gone = [(k, n) for k, n in _ARTICLE_CTX.items() if k[1] in keys]
        for k, _n in gone:
            _ARTICLE_CTX.pop(k, None)
    for _k, name in gone:
        if name:
            try:
                client.caches.delete(name=name)
            except Exception:
                pass


def _gemini_add_document(client: Any, fpath: Path, content_parts: List[Any], uploaded_files: List[Any]) -> None:
    """Adds a Word/Excel/text document as text, followed by its embedded figures as uploaded images."""
    doc_text, figures = document_parts_with_figures(fpath)
    content_parts.append(doc_text)
    if not figures:
        return
    _log_step("Step 1/3 · Figures", f"{len(figures)} figure(s) from {sanitize_filename_for_upload(fpath.name)}")
    with tempfile.TemporaryDirectory() as tmp:
        for img in figures:
            img_path = Path(tmp) / f"{sanitize_filename_for_upload(fpath.stem)[:60]}_image{img['number']}.{'png' if img['mime'] == 'image/png' else 'jpg'}"
            img_path.write_bytes(img["data"])
            try:
                up = upload_file_safely(client, img_path)
            except Exception as e:
                cat, detail = describe_api_error(e)
                _log_warn(f"Skipped figure {img['number']} of '{fpath.name}' ({cat})", detail)
                continue
            uploaded_files.append(up)
            content_parts.append(figure_label(fpath, img))
            content_parts.append(up)


def retry_after_api_error(err: Any, attempt: int, max_retries: int, err_text: str = "", retry_after: Optional[str] = None) -> bool:
    """Records an API error; waits with exponential backoff and returns True if another attempt is left."""
    cat, detail = describe_api_error(err)
    _TS.last_api_error = f"{cat}: {detail}"
    if attempt < max_retries - 1:
        wait_s = compute_backoff_seconds(err_text or str(err), attempt, retry_after_header=retry_after)
        _log_warn(f"{cat} (Attempt {attempt + 1}/{max_retries})", f"{detail} Exponential backoff: {wait_s:.1f}s...")
        time.sleep(wait_s)
        return True
    _log_err(f"{cat} — failed after {max_retries} attempts", detail)
    return False


# Structured output: the provider enforces RESPONSE_SCHEMAS[...] on the answer. A model (or an old
# google-genai package, "*") that rejects the schema falls back to plain JSON mode for the rest of the run.
STRUCTURED_OUTPUT = True
STRUCTURED_OUTPUT_OFF: set = set()
_SCHEMA_OFF_LOCK = threading.Lock()


def structured_output_allowed(model: str) -> bool:
    return STRUCTURED_OUTPUT and "*" not in STRUCTURED_OUTPUT_OFF and model not in STRUCTURED_OUTPUT_OFF


def disable_structured_output(model: str, reason: str) -> None:
    with _SCHEMA_OFF_LOCK:
        if model in STRUCTURED_OUTPUT_OFF:
            return
        STRUCTURED_OUTPUT_OFF.add(model)
    _log_warn(f"'{model}' did not accept the response schema", f"Using plain JSON mode for this model ({str(reason)[:160]}).")


def is_schema_rejection(err_text: str) -> bool:
    low = (err_text or "").lower()
    return any(k in low for k in ("response_json_schema", "response_schema", "json_schema", "output_config",
                                  "schema", "response_format", "too many states", "anyof"))


def gemini_schema(schema: Any) -> Any:
    """Adds Gemini's propertyOrdering, so Screening (with Records_List) is written before Database."""
    if isinstance(schema, dict):
        out = {k: gemini_schema(v) for k, v in schema.items()}
        if isinstance(schema.get("properties"), dict):
            out["propertyOrdering"] = list(schema["properties"].keys())
        return out
    if isinstance(schema, list):
        return [gemini_schema(v) for v in schema]
    return schema


def expand_extra_columns(result: Any) -> None:
    """Turns each record's Extra_Columns list (new columns, structured output) into ordinary keys."""
    if not isinstance(result, dict):
        return
    for rec in result.get("Database") or []:
        if not isinstance(rec, dict):
            continue
        extra = rec.pop("Extra_Columns", None)
        if not isinstance(extra, list):
            continue
        for item in extra:
            if isinstance(item, dict):
                name = str(item.get("Column_Name") or "").strip()
                if name and name not in rec and not is_missing_val(item.get("Value")):
                    rec[name] = item.get("Value")


def process_batch_with_gemini(client: Any, model: str, batch: List[Tuple[Path, List[Path]]], system_prompt: str, rate_limiter: RateLimiter, max_retries: int = 4, extra_instruction: str = "", response_schema: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    uploaded_files = []
    content_parts: List[Any] = []
    try:
        for pkg_idx, (main_path, supplement_paths) in enumerate(batch, 1):
            clean_main = sanitize_filename_for_upload(main_path.name)
            if main_path.suffix.lower() in NATIVE_UPLOAD_EXTENSIONS:
                verb = "Reusing upload" if is_uploaded(main_path) else "Uploading"
                _log_step(f"Step 1/3 · {verb} ({pkg_idx}/{len(batch)})", f"{clean_main}")
                try:
                    up = upload_cached(client, main_path)
                    content_parts.append(up)
                except Exception as e:
                    cat, detail = describe_api_error(e)
                    _TS.last_api_error = f"Upload failed ({cat}): {detail}"
                    _log_err(f"Could not upload '{clean_main}' — {cat}", detail)
                    return None
            else:
                _log_step(f"Step 1/3 · Reading ({pkg_idx}/{len(batch)})", f"{clean_main} (converted to text)")
                _gemini_add_document(client, main_path, content_parts, uploaded_files)
            for s_path in supplement_paths:
                clean_supp = sanitize_filename_for_upload(s_path.name)
                if s_path.suffix.lower() not in NATIVE_UPLOAD_EXTENSIONS:
                    _log_step("Step 1/3 · Supplement", f"{clean_supp} (converted to text)")
                    _gemini_add_document(client, s_path, content_parts, uploaded_files)
                    continue
                _log_step("Step 1/3 · Supplement", f"{clean_supp}" + (" (reusing upload)" if is_uploaded(s_path) else ""))
                try:
                    up = upload_cached(client, s_path)
                    content_parts.append(up)
                except Exception as e:
                    cat, detail = describe_api_error(e)
                    _log_warn(f"Skipped supplement '{clean_supp}' ({cat})", f"{detail} Continuing with main article...")

        batch_instruction = build_batch_instruction(batch, system_prompt, include_system_prompt=False) + extra_instruction
        call_contents = content_parts + [batch_instruction]
        out_tokens = MAX_OUTPUT_TOKENS
        est_tokens = estimate_batch_tokens(batch, system_prompt + "\n" + batch_instruction)
        article_cache = None
        if len(batch) == 1 and not uploaded_files:
            article_cache = _article_context_cache(client, model, system_prompt, batch[0][0], content_parts)
        if article_cache:
            cache_name = article_cache
            call_contents = [batch_instruction]
        else:
            cache_name = _get_gemini_prompt_cache_name(client, model, system_prompt)

        use_schema = False
        for attempt in range(max_retries):
            if _stop_new_work() or not rate_limiter.can_make_request():
                return None
            rate_limiter.wait_for_slot(estimated_tokens=est_tokens)
            _log_step(
                "Step 2/3 · AI Reading",
                f"{_accent(model)} analyzing {sum(1 + len(sp) for _m, sp in batch)} file(s) {_dim(f'(Attempt {attempt + 1}/{max_retries})')}"
            )
            try:
                rate_limiter.record_request(estimated_tokens=est_tokens)
                start_gen_t = time.monotonic()
                chunks_text: List[str] = []
                chars_received = 0
                last_print = start_gen_t
                last_usage = None
                finish_reason = ""

                gen_cfg_kwargs: Dict[str, Any] = {
                    "response_mime_type": "application/json",
                    "temperature": 0.0,
                    "max_output_tokens": out_tokens,
                }
                if cache_name:
                    gen_cfg_kwargs["cached_content"] = cache_name
                else:
                    gen_cfg_kwargs["system_instruction"] = system_prompt
                use_schema = bool(response_schema) and structured_output_allowed(model)
                if use_schema:
                    gen_cfg_kwargs["response_json_schema"] = gemini_schema(response_schema)
                try:
                    gen_cfg = types.GenerateContentConfig(**gen_cfg_kwargs)
                except Exception as cfg_err:  # google-genai too old for response_json_schema
                    if not use_schema:
                        raise
                    STRUCTURED_OUTPUT_OFF.add("*")
                    _log_warn("Response schema not supported by the installed google-genai", f"Using plain JSON mode ({str(cfg_err)[:120]}).")
                    gen_cfg_kwargs.pop("response_json_schema", None)
                    use_schema = False
                    gen_cfg = types.GenerateContentConfig(**gen_cfg_kwargs)

                response_stream = client.models.generate_content_stream(
                    model=model,
                    contents=call_contents,
                    config=gen_cfg,
                )
                for chunk in response_stream:
                    ct = getattr(chunk, "text", None)
                    if ct:
                        chunks_text.append(ct)
                        chars_received += len(ct)
                    u = getattr(chunk, "usage_metadata", None)
                    if u:
                        last_usage = u
                    for cand in (getattr(chunk, "candidates", None) or []):
                        fr = getattr(cand, "finish_reason", None)
                        if fr:
                            finish_reason = str(getattr(fr, "name", fr))
                    now_t = time.monotonic()
                    if now_t - last_print >= 4.0:
                        print(f"      {_dim(f'↳ Streaming extracted data: {chars_received / 1024.0:.1f} KB ({now_t - start_gen_t:.0f}s elapsed)...')}", flush=True)
                        last_print = now_t

                elapsed_gen = time.monotonic() - start_gen_t
                rate_limiter.record_request_duration(elapsed_gen)
                if last_usage:
                    actual_total = getattr(last_usage, "total_token_count", 0) or 0
                    if actual_total > 0:
                        rate_limiter.update_actual_tokens(actual_total, est_tokens)
                truncated = "MAX_TOKENS" in finish_reason.upper()
                parsed = parse_model_output("".join(chunks_text), truncated)
                if parsed is None:
                    raise ValueError(f"Unterminated/invalid JSON response (finish_reason={finish_reason or 'unknown'})")
                thoughts = getattr(last_usage, "thoughts_token_count", 0) if last_usage else 0
                think_note = f" · thinking: {thoughts:,} tok" if thoughts else ""
                cached_tok = getattr(last_usage, "cached_content_token_count", 0) if last_usage else 0
                if cached_tok:
                    think_note += f" · from cache: {cached_tok:,} tok"
                _log_ok(f"AI response received ({chars_received / 1024.0:.1f} KB in {elapsed_gen:.1f}s{think_note})")
                return parsed
            except APIError as e:
                rate_limiter.record_request_duration(time.monotonic() - start_gen_t)
                err_msg = str(e)
                cat, detail = describe_api_error(err_msg)
                _TS.last_api_error = f"{cat}: {detail}"
                if cache_name and ("cachedcontent" in err_msg.lower() or "cached_content" in err_msg.lower() or "not found" in err_msg.lower()):
                    if article_cache and cache_name == article_cache:
                        _drop_article_context_cache(model, batch[0][0])
                        article_cache = None
                        call_contents = content_parts + [batch_instruction]
                    cache_name = None
                    _GEMINI_PROMPT_CACHE.pop(
                        (model, hashlib.sha256(system_prompt.encode("utf-8", errors="ignore")).hexdigest()[:16]),
                        None,
                    )
                    continue
                if use_schema and getattr(e, "code", None) == 400 and is_schema_rejection(err_msg):
                    disable_structured_output(model, err_msg)
                    continue
                if out_tokens > FALLBACK_OUTPUT_TOKENS and any(k in err_msg.lower() for k in ("max_output_tokens", "maxoutputtokens", "max output tokens")):
                    out_tokens = FALLBACK_OUTPUT_TOKENS
                    _log_warn(f"'{model}' rejected {MAX_OUTPUT_TOKENS:,} output tokens", f"Retrying with {out_tokens:,}.")
                    continue
                if any(k in err_msg for k in ["Generate Content API requests per day", "PerDay", "requests_per_day"]):
                    EXHAUSTED_MODELS.add(model)
                    _log_warn(f"Daily Quota Reached for '{model}'", _daily_quota_note(model, err_msg))
                    return None
                if not retry_after_api_error(err_msg, attempt, max_retries):
                    return None
            except Exception as e:
                rate_limiter.record_request_duration(time.monotonic() - start_gen_t)
                if len(batch) > 1 and any(k in str(e).lower() for k in ["timeout", "timed out", "unterminated", "eof"]):
                    cat, detail = describe_api_error(e)
                    _TS.last_api_error = f"{cat}: {detail}"
                    _log_warn(f"{cat} on multi-article batch", "Will split and retry each article individually for reliability.")
                    return None
                if not retry_after_api_error(e, attempt, max_retries):
                    return None
        return None
    finally:
        for up in uploaded_files:
            try:
                client.files.delete(name=up.name)
            except Exception:
                pass


def iter_document_parts(batch: List[Tuple[Path, List[Path]]], text_only: bool = False):
    """Provider-neutral content of a batch, file by file:
    ("text", text) | ("pdf", label, filename, base64) | ("image", label, mime, base64).
    text_only sends every file as extracted text (for endpoints without file support)."""
    image_count = 0
    for main_path, supps in batch:
        for fpath in [main_path] + supps:
            ext = fpath.suffix.lower()
            if text_only:
                yield ("text", document_as_text_part(fpath))
            elif ext == ".pdf":
                yield ("pdf", f"[Attached PDF: {fpath.name}]", fpath.name, base64.b64encode(pdf_for_upload(fpath).read_bytes()).decode("ascii"))
            elif ext in (".png", ".jpg", ".jpeg"):
                yield ("image", f"[Attached Image: {fpath.name}]", SUPPORTED_EXTENSIONS[ext], base64.b64encode(fpath.read_bytes()).decode("ascii"))
            else:
                doc_text, figures = document_parts_with_figures(fpath)
                yield ("text", doc_text)
                for img in figures:
                    if image_count >= MAX_IMAGES_PER_REQUEST:
                        yield ("text", f"[Further figures of '{fpath.name}' omitted: per-request image limit reached]")
                        break
                    image_count += 1
                    yield ("image", figure_label(fpath, img), img["mime"], base64.b64encode(img["data"]).decode("ascii"))


def _claude_stream(payload: Dict[str, Any], headers: Dict[str, str], timeout_sec: int) -> Tuple[int, str, Dict[str, Any], str, Dict[str, str]]:
    """Streams one Messages API call (server-sent events), so long answers with a large output budget
    never hit an HTTP timeout. Returns (status, text, usage, stop_reason, response headers)."""
    resp = requests.post("https://api.anthropic.com/v1/messages", headers=headers, json=dict(payload, stream=True),
                         stream=True, timeout=(30, max(60, timeout_sec)))
    try:
        if resp.status_code != 200:
            return resp.status_code, resp.text, {}, "", dict(resp.headers)
        text_parts: List[str] = []
        usage: Dict[str, Any] = {}
        stop_reason = ""
        last_print = start_t = time.monotonic()
        received = 0
        for raw_line in resp.iter_lines(decode_unicode=True):
            if not raw_line or not raw_line.startswith("data:"):
                continue
            try:
                event = json.loads(raw_line[5:].strip())
            except json.JSONDecodeError:
                continue
            etype = event.get("type")
            if etype == "message_start":
                usage.update((event.get("message") or {}).get("usage") or {})
            elif etype == "content_block_delta":
                delta = event.get("delta") or {}
                if delta.get("type") == "text_delta":
                    text_parts.append(delta.get("text", ""))
                    received += len(delta.get("text", ""))
            elif etype == "message_delta":
                stop_reason = (event.get("delta") or {}).get("stop_reason") or stop_reason
                usage.update(event.get("usage") or {})
            elif etype == "error":
                err = event.get("error") or {}
                raise RuntimeError(f"Claude stream error: {err.get('type', '')} {err.get('message', '')}")
            now_t = time.monotonic()
            if now_t - last_print >= 4.0:
                print(f"      {_dim(f'↳ Streaming extracted data: {received / 1024.0:.1f} KB ({now_t - start_t:.0f}s elapsed)...')}", flush=True)
                last_print = now_t
        return 200, "".join(text_parts), usage, stop_reason, dict(resp.headers)
    finally:
        resp.close()


def process_batch_with_claude(api_key: str, model: str, batch: List[Tuple[Path, List[Path]]], system_prompt: str, rate_limiter: RateLimiter, timeout_sec: int = 300, max_retries: int = 4, extra_instruction: str = "", response_schema: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    _log_step("Step 1/3 · Preparing", f"Encoding {len(batch)} article package(s) for Claude...")
    batch_instruction = build_batch_instruction(batch, system_prompt, include_system_prompt=False) + extra_instruction
    content_blocks: List[Dict[str, Any]] = []
    for part in iter_document_parts(batch):
        if part[0] == "text":
            content_blocks.append({"type": "text", "text": part[1]})
            continue
        kind, label, detail, b64 = part
        content_blocks.append({"type": "text", "text": label})
        if kind == "pdf":
            content_blocks.append({"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": b64}})
        else:
            content_blocks.append({"type": "image", "source": {"type": "base64", "media_type": detail, "data": b64}})
    if content_blocks:
        # Cache breakpoint after the documents: follow-up calls about the same article (missing records,
        # second extractor, review) differ only in the instruction after it, so they read the documents
        # from the prompt cache instead of paying for them again.
        content_blocks[-1] = dict(content_blocks[-1], cache_control={"type": "ephemeral"})
    content_blocks.append({"type": "text", "text": batch_instruction})
    est_tokens = estimate_batch_tokens(batch, system_prompt + "\n" + batch_instruction)

    headers = {"x-api-key": api_key, "anthropic-version": "2023-06-01", "content-type": "application/json"}
    use_prompt_cache = bool(system_prompt.strip())
    out_tokens = MAX_OUTPUT_TOKENS

    for attempt in range(max_retries):
        if _stop_new_work() or not rate_limiter.can_make_request():
            return None
        rate_limiter.wait_for_slot(estimated_tokens=est_tokens)
        _log_step(
            "Step 2/3 · AI Reading",
            f"Claude {_accent(model)} analyzing {len(batch)} article(s) {_dim(f'(Attempt {attempt + 1}/{max_retries})')}"
        )
        # No temperature: current Claude models reject sampling parameters (HTTP 400).
        payload: Dict[str, Any] = {
            "model": model,
            "max_tokens": out_tokens,
            "messages": [{"role": "user", "content": content_blocks}],
        }
        use_schema = bool(response_schema) and structured_output_allowed(model)
        if use_schema:
            payload["output_config"] = {"format": {"type": "json_schema", "schema": response_schema}}
        if use_prompt_cache:
            payload["system"] = [{"type": "text", "text": system_prompt, "cache_control": {"type": "ephemeral"}}]
        elif system_prompt.strip():
            payload["system"] = system_prompt
        start_gen_t = time.monotonic()
        try:
            rate_limiter.record_request(estimated_tokens=est_tokens)
            status, text_out, usage, stop_reason, resp_headers = _claude_stream(payload, headers, timeout_sec)
            rate_limiter.record_request_duration(time.monotonic() - start_gen_t)
            if status == 400:
                low = text_out.lower()
                if use_prompt_cache and "cache_control" in low:
                    use_prompt_cache = False
                    content_blocks = [{k: v for k, v in b.items() if k != "cache_control"} for b in content_blocks]
                    continue
                if out_tokens > FALLBACK_OUTPUT_TOKENS and "max_tokens" in low:
                    out_tokens = FALLBACK_OUTPUT_TOKENS
                    _log_warn(f"'{model}' rejected {MAX_OUTPUT_TOKENS:,} output tokens", f"Retrying with {out_tokens:,}.")
                    continue
                if use_schema and is_schema_rejection(text_out):
                    disable_structured_output(model, text_out)
                    continue
            if status in (429, 500, 502, 503, 529):
                if retry_after_api_error(f"HTTP {status}", attempt, max_retries, text_out, resp_headers.get("retry-after")):
                    continue
                return None
            if status != 200:
                raise RuntimeError(f"HTTP {status}: {text_out[:300]}")
            if stop_reason == "refusal":
                _TS.last_api_error = "Claude declined to answer this request (stop_reason=refusal)"
                _log_err("Claude declined this request", "Try another model for this article.")
                return None
            cache_read = usage.get("cache_read_input_tokens", 0) or 0
            actual_tok = (
                (usage.get("input_tokens", 0) or 0)
                + (usage.get("output_tokens", 0) or 0)
                + (usage.get("cache_creation_input_tokens", 0) or 0)
                + cache_read
            )
            if actual_tok > 0:
                rate_limiter.update_actual_tokens(actual_tok, est_tokens)
            parsed = parse_model_output(text_out, stop_reason == "max_tokens")
            if parsed is None:
                raise ValueError(f"Unterminated/invalid JSON response (stop_reason={stop_reason})")
            cache_note = f" · cache hit: {cache_read:,} tok" if cache_read > 0 else ""
            _log_ok(f"AI response received ({len(text_out) / 1024.0:.1f} KB in {time.monotonic() - start_gen_t:.1f}s{cache_note})")
            return parsed
        except Exception as e:
            rate_limiter.record_request_duration(time.monotonic() - start_gen_t)
            if not retry_after_api_error(e, attempt, max_retries):
                return None
    return None


def process_batch_with_openai(api_key: str, model: str, batch: List[Tuple[Path, List[Path]]], system_prompt: str, rate_limiter: RateLimiter, base_url: str = "https://api.openai.com/v1", timeout_sec: int = 300, max_retries: int = 4, prefer_text_pdf: bool = False, extra_instruction: str = "", response_schema: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    _log_step("Step 1/3 · Preparing", f"Preparing {len(batch)} article package(s)...")
    full_instruction = build_batch_instruction(batch, system_prompt) + extra_instruction

    def _build_blocks(use_text_pdf: bool) -> List[Dict[str, Any]]:
        blocks: List[Dict[str, Any]] = []
        for part in iter_document_parts(batch, text_only=use_text_pdf):
            if part[0] == "text":
                blocks.append({"type": "text", "text": part[1]})
                continue
            kind, label, detail, b64 = part
            blocks.append({"type": "text", "text": label})
            if kind == "pdf":
                blocks.append({"type": "file", "file": {"filename": detail, "file_data": f"data:application/pdf;base64,{b64}"}})
            else:
                blocks.append({"type": "image_url", "image_url": {"url": f"data:{detail};base64,{b64}"}})
        blocks.append({"type": "text", "text": full_instruction})
        return blocks

    use_text_mode = prefer_text_pdf
    use_json_format = not any(k in model.lower() for k in ("o1", "o3", "o4", "reasoner", "reasoning", "r1", ":free"))
    # json_schema (structured output) first; models that refuse it fall back to json_object, then to plain JSON.
    use_json_schema = use_json_format and bool(response_schema) and structured_output_allowed(model)
    est_tokens = estimate_batch_tokens(batch, full_instruction)
    endpoint = base_url.rstrip("/") + "/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}

    for attempt in range(max_retries):
        if _stop_new_work() or not rate_limiter.can_make_request():
            return None
        rate_limiter.wait_for_slot(estimated_tokens=est_tokens)
        _log_step(
            "Step 2/3 · AI Reading",
            f"{_accent(model)} analyzing {len(batch)} article(s) {_dim(f'(Attempt {attempt + 1}/{max_retries})')}"
        )
        payload: Dict[str, Any] = {"model": model, "messages": [{"role": "user", "content": _build_blocks(use_text_mode)}]}
        if not any(k in model.lower() for k in ("o1", "o3", "o4", "reasoner", "reasoning", "r1")):
            payload["temperature"] = 0.0
        if use_json_schema:
            payload["response_format"] = {"type": "json_schema", "json_schema": {"name": "aldet_answer", "strict": False, "schema": response_schema}}
        elif use_json_format:
            payload["response_format"] = {"type": "json_object"}
        try:
            start_gen_t = time.monotonic()
            rate_limiter.record_request(estimated_tokens=est_tokens)
            resp = requests.post(endpoint, headers=headers, json=payload, timeout=timeout_sec)
            rate_limiter.record_request_duration(time.monotonic() - start_gen_t)
            if resp.status_code in (400, 422):
                if use_json_schema and is_schema_rejection(resp.text):
                    use_json_schema = False
                    disable_structured_output(model, resp.text)
                    continue
                if not use_text_mode:
                    use_text_mode = True
                    _log_warn("PDF Attachment Not Supported by Endpoint", "Automatically switching to extracted-text mode and retrying...")
                    continue
                if use_json_schema:
                    use_json_schema = False
                    disable_structured_output(model, resp.text)
                    continue
                if use_json_format:
                    use_json_format = False
                    _log_warn("JSON Mode Flag Not Supported by Model", "Retrying with standard prompt-enforced JSON output...")
                    continue
            if resp.status_code in (429, 500, 502, 503):
                if resp.status_code == 429 and any(k in resp.text.lower() for k in ("per day", "daily", "rpd")):
                    cat, detail = describe_api_error(f"HTTP {resp.status_code}")
                    _TS.last_api_error = f"{cat}: {detail}"
                    EXHAUSTED_MODELS.add(model)
                    _log_warn(f"Daily Quota Reached for '{model}'", _daily_quota_note(model, resp.text))
                    return None
                if retry_after_api_error(f"HTTP {resp.status_code}", attempt, max_retries, resp.text, resp.headers.get("retry-after")):
                    continue
                return None
            resp.raise_for_status()
            body = resp.json()
            actual_tok = body.get("usage", {}).get("total_tokens", 0) or 0
            if actual_tok > 0:
                rate_limiter.update_actual_tokens(actual_tok, est_tokens)
            raw_txt = body["choices"][0]["message"]["content"]
            parsed = parse_model_output(raw_txt, body["choices"][0].get("finish_reason") == "length")
            if parsed is None:
                raise ValueError(f"Unterminated/invalid JSON response (finish_reason={body['choices'][0].get('finish_reason')})")
            _log_ok(f"AI response received ({len(raw_txt) / 1024.0:.1f} KB in {time.monotonic() - start_gen_t:.1f}s)")
            return parsed
        except Exception as e:
            rate_limiter.record_request_duration(time.monotonic() - start_gen_t)
            if not retry_after_api_error(e, attempt, max_retries):
                return None
    return None


# --wait-for-quota: when a model's daily quota runs out, wait for the provider's daily reset and go on
# with the same model (no backup model), so a long extraction spreads over several days on its own.
WAIT_FOR_QUOTA = False
RUN_STOP_AT: Optional[datetime.datetime] = None
_QUOTA_WAIT_LOCK = threading.Lock()
_LAST_QUOTA_RESET = [0.0]


def next_quota_reset(provider: str) -> datetime.datetime:
    """Local time of the next daily quota reset: midnight Pacific Time for Gemini, midnight UTC for
    OpenRouter, local midnight otherwise (a few minutes later, to be safe)."""
    now = datetime.datetime.now().astimezone()
    tz: Any = None
    if provider == "gemini":
        try:
            from zoneinfo import ZoneInfo
            tz = ZoneInfo("America/Los_Angeles")
        except Exception:
            tz = datetime.timezone(datetime.timedelta(hours=-8))
    elif provider == "openrouter":
        tz = datetime.timezone.utc
    base = now.astimezone(tz) if tz is not None else now
    nxt = (base + datetime.timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return (nxt + datetime.timedelta(minutes=3)).astimezone(now.tzinfo).replace(tzinfo=None)


def wait_for_quota_reset(rate_limiter: "RateLimiter", provider: str) -> bool:
    """Sleeps until the next daily reset, then clears the daily counters. False if the run was paused
    or reached its stop time meanwhile. Workers that hit the limit together wait once."""
    asked_at = time.time()
    with _QUOTA_WAIT_LOCK:
        if _LAST_QUOTA_RESET[0] > asked_at - 5:
            return True  # another worker has just waited for this reset
        reset_at = next_quota_reset(provider)
        if RUN_STOP_AT and reset_at >= RUN_STOP_AT:
            return False
        _log_warn(f"Daily quota used up · waiting until {reset_at.strftime('%d/%m %H:%M')} (quota reset)",
                  "The extraction goes on by itself with the same model. Keep the computer on; "
                  "Pause stops it, with everything done so far saved.")
        while datetime.datetime.now() < reset_at:
            if PAUSE_REQUESTED:
                return False
            time.sleep(1.0)
        for rl in list(_ALL_LIMITERS):
            with rl._lock:
                rl.state["date"] = datetime.date.today().isoformat()
                rl.state["requests_today"] = 0
                rl.state["tokens_today"] = 0
                rl.quota_exhausted = False
                rl.save_state()
        EXHAUSTED_MODELS.clear()
        _LAST_QUOTA_RESET[0] = time.time()
        _log_ok("New day of quota · continuing the extraction")
        return True


def process_batch(provider: str, api_key: str, gemini_client: Any, model: str, batch: List[Tuple[Path, List[Path]]], system_prompt: str, rate_limiter: RateLimiter, base_url: str = "", timeout_sec: int = 300, fallback_models: Optional[List[str]] = None, extra_instruction: str = "", schema_key: str = "plan", stop_run_when_exhausted: bool = True) -> Optional[Dict[str, Any]]:
    """One request for a batch. schema_key picks the response schema of the request type (RESPONSE_SCHEMAS);
    stop_run_when_exhausted=False (optional second model) never marks the run's quota as used up."""
    models_to_try = [model] + [m for m in (fallback_models or []) if m and m != model]
    schema = RESPONSE_SCHEMAS.get(schema_key) if STRUCTURED_OUTPUT else None
    while True:
        active_models = [m for m in models_to_try if m not in EXHAUSTED_MODELS]
        if active_models and rate_limiter.can_make_request():
            for idx, current_model in enumerate(active_models):
                if _stop_new_work():
                    return None
                if idx > 0 or current_model != model:
                    _log_warn(f"Using Backup Model '{current_model}'", "Rolling over to a backup model with separate quota/capacity.")
                if provider == "gemini":
                    result = process_batch_with_gemini(gemini_client, current_model, batch, system_prompt, rate_limiter, extra_instruction=extra_instruction, response_schema=schema)
                elif provider == "claude":
                    result = process_batch_with_claude(api_key, current_model, batch, system_prompt, rate_limiter, timeout_sec=timeout_sec, extra_instruction=extra_instruction, response_schema=schema)
                else:
                    url = base_url or PROVIDER_DEFAULT_URLS.get(provider, "https://api.openai.com/v1")
                    result = process_batch_with_openai(api_key, current_model, batch, system_prompt, rate_limiter, base_url=url, timeout_sec=timeout_sec, prefer_text_pdf=(provider in ("deepseek", "custom")), extra_instruction=extra_instruction, response_schema=schema)
                if result is not None:
                    expand_extra_columns(result)
                    _TS.last_used_model = f"{provider} / {current_model}"
                    _TS.req_count += 1
                    return result
                if not rate_limiter.can_make_request():
                    break
        quota_out = all(m in EXHAUSTED_MODELS for m in models_to_try) or not rate_limiter.can_make_request()
        if not quota_out:
            return None
        if not stop_run_when_exhausted:
            return None
        if WAIT_FOR_QUOTA and not _stop_new_work() and wait_for_quota_reset(rate_limiter, provider):
            continue
        rate_limiter.quota_exhausted = True
        return None


def is_missing_val(val: Any) -> bool:
    if val is None:
        return True
    s = str(val).strip()
    if s == "None" and _NONE_IS_VALUE:
        return False
    return s in ("", "NaN", "nan", "None", "null", "NULL", "N/A", "n/a", "-")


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
        res = call_ai(instruction, "repair")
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


def style_workbook(wb: openpyxl.Workbook) -> None:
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

        for r_idx in range(2, sheet.max_row + 1):
            row_fill = zebra_fill if r_idx % 2 == 0 else white_fill
            sheet.row_dimensions[r_idx].height = 22
            for c_idx in range(1, sheet.max_column + 1):
                cell = sheet.cell(r_idx, c_idx)
                hdr_low = headers[c_idx - 1].lower() if c_idx - 1 < len(headers) else ""
                val = cell.value
                val_str = str(val).strip() if val is not None else ""
                val_up = val_str.upper()
                cell.border = cell_border
                cell.fill = row_fill
                should_wrap = any(k in hdr_low for k in wrap_keywords)

                if val_str == "NaN" or val is None:
                    cell.font = nan_font
                    cell.alignment = Alignment(horizontal="center", vertical="center")
                elif val_up in ("INCLUDED", "COMPLETE", "VERIFIED", "YES", "TEXT_FOUND", "VERIFIED_UNIT_CONVERSION", "TEXT_FOUND_CALCULATED"):
                    cell.fill, cell.font = fill_green, green_font
                    cell.alignment = Alignment(horizontal="center", vertical="center")
                elif val_up in ("PENDING", "PENDING_HUMAN", "PARTIAL", "NOT_DEFINED", "VERIFIED_NOT_VERBATIM", "TEXT_NOT_VERBATIM",
                                "VERIFIED_AMBIGUOUS_FORMAT", "FROM_INTRODUCTION", "FIGURE_REVIEW"):
                    cell.fill, cell.font = fill_amber, amber_font
                    cell.alignment = Alignment(horizontal="center", vertical="center")
                elif val_up in ("DUPLICATE", "OUT OF SCOPE", "FAILED", "DIVERGENT", "CONFLICT", "NOT_FOUND", "VALUE_NOT_IN_EXCERPT", "FROM_REFERENCES"):
                    cell.fill, cell.font = fill_rose, rose_font
                    cell.alignment = Alignment(horizontal="center", vertical="center")
                elif hdr_low.endswith("_id") or hdr_low == "database_row":
                    cell.font = id_font
                    cell.alignment = Alignment(horizontal="center", vertical="center")
                elif isinstance(val, (int, float)):
                    cell.font = body_font
                    cell.alignment = Alignment(horizontal="right", vertical="center")
                else:
                    cell.font = body_font
                    cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=should_wrap)

        for col in sheet.columns:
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


def _as_float(val: Any) -> Optional[float]:
    if isinstance(val, bool) or is_missing_val(val):
        return None
    try:
        return float(str(val).strip().replace(",", "."))
    except ValueError:
        return None


def rebuild_review_flags(wb: openpyxl.Workbook) -> None:
    """Rewrites the Review_Flags sheet from Database, Evidence and Screening.

    One row per value a person should check, so the review starts from a short list instead of
    every cell. Works for any prompt: numeric columns are the ones whose values are numbers.
      NO_EVIDENCE      numeric value without an Evidence entry for its record and column
      POSSIBLE_UNIT    value 100x above/below the column's median (wrong unit or decimal point?)
      SCHEMA_REMOVED   value outside the allowed vocabulary/type, removed and noted by ALDET
      EVIDENCE_ISSUE   the Evidence entry reports a conflict or does not support the value
      INCOMPLETE       article marked PARTIAL (fewer records extracted than identified)
      RULE_VIOLATION   value breaks a value rule (number expected, pH 0-14, % 0-100, DOI format...)
      AI_CORRECTED     the AI review changed or removed the value (AI_Checks): confirm the change
      DUAL_DISAGREEMENT the two models disagree and the AI review did not decide it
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
        for i, c in enumerate(hdr):
            if c and i not in notes_cols and c not in skip_cols:
                msg = check_value_rules(c, r[i])
                if msg:
                    flags.append([aid, rid, c, r[i], "RULE_VIOLATION", msg])
    if "AI_Checks" in wb.sheetnames:
        ws_c = wb["AI_Checks"]
        ch = [c.value for c in ws_c[1]]
        if all(k in ch for k in ("Record_ID", "Column_Name", "Check", "AI_Decision")):
            live = {str(r[rid_i]).strip() for r in rows}
            g = lambda row, name: row[ch.index(name)] if name in ch else "NaN"
            for cr in ws_c.iter_rows(min_row=2, values_only=True):
                rid = str(g(cr, "Record_ID") or "").strip()
                if rid not in live:
                    continue
                dec = str(g(cr, "AI_Decision") or "")
                if dec in ("CORRECTED", "SET_NAN"):
                    flags.append([g(cr, "Article_ID"), rid, g(cr, "Column_Name"), g(cr, "Final_Value"), "AI_CORRECTED",
                                  f"{dec}: was {g(cr, 'Value_Before')} · {g(cr, 'AI_Justification')}"[:300]])
                elif dec.startswith("NOT_REVIEWED") and g(cr, "Check") == "DUAL_DISAGREEMENT":
                    flags.append([g(cr, "Article_ID"), rid, g(cr, "Column_Name"), g(cr, "Value_Before"), "DUAL_DISAGREEMENT",
                                  f"Second model: {g(cr, 'Second_Model_Value')}"[:300]])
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


# ---------------------------------------------------------------------------
# Evidence check against the article text (no AI request): is the excerpt in the
# file, does the value appear in it, and where in the article is it?
# ---------------------------------------------------------------------------

_NUM_TOKEN_RE = re.compile(r"[-\u2212\u2013]?\d[\d\u2009\u202f\u00a0 .,]*\d|[-\u2212\u2013]?\d")
_INTRO_RE = re.compile(r"(?im)^\s*(?:\d+\.?\s+)?introduction\s*$")
_METHODS_RE = re.compile(r"(?im)^\s*(?:\d+(?:\.\d+)?\.?\s+)?(?:materials?\s+and\s+methods|experimental(?:\s+section)?|methods|materials|methodology)\s*$")
_PAGE_MARK_RE = re.compile(r"---\s*PDF\s+Page\s+(\d+)\s*---", re.IGNORECASE)
UNIT_FACTORS = (1e3, 1e-3, 1e2, 1e-2, 1e4, 1e-4, 1e6, 1e-6, 60.0, 1 / 60.0, 3600.0, 1 / 3600.0, 24.0, 1 / 24.0)
FIGURE_SOURCES = {"FIGURE", "FIGURE_LABEL", "DIGITIZED", "SUPPLEMENT_FIGURE"}


def number_readings(token: str) -> Tuple[List[float], bool]:
    """Every value a printed number can mean, and whether its format is ambiguous.

    "2 000" / "2\u202f000" -> 2000; "2,5" -> 2.5; "1,234.5" -> 1234.5; "2,000" and "2.000" -> 2000 or 2
    (ambiguous: thousands separator in one convention, decimal in the other)."""
    t = token.strip().replace("\u2212", "-").replace("\u2013", "-")
    t = re.sub(r"(?<=\d)[\u2009\u202f\u00a0 ](?=\d{3}(?:\D|$))", "", t)
    t = re.sub(r"\s+", "", t).strip(".,")
    if not t or t == "-":
        return [], False
    try:
        if "," in t and "." in t:
            dec = "," if t.rfind(",") > t.rfind(".") else "."
            other = "." if dec == "," else ","
            return [float(t.replace(other, "").replace(dec, "."))], False
        for sep in (",", "."):
            if sep in t:
                if re.fullmatch(r"-?\d{1,3}(?:" + re.escape(sep) + r"\d{3})+", t):
                    as_thousands = float(t.replace(sep, ""))
                    as_decimal = float(t.replace(sep, ".")) if t.count(sep) == 1 else None
                    return ([as_thousands] + ([as_decimal] if as_decimal is not None else [])), as_decimal is not None
                if t.count(sep) == 1:
                    return [float(t.replace(sep, "."))], False
                return [], False
        return [float(t)], False
    except ValueError:
        return [], False


def _token_pieces(token: str) -> List[str]:
    """A number token and, when it holds plain spaces, each part on its own: in a table row "4.01 128"
    is two numbers, while "2 000" may be one (both readings are kept)."""
    parts = token.split()
    return [token] + (parts if len(parts) > 1 else [])


def value_in_text(value: Any, text: str) -> str:
    """'' if the number is not in the text, else VERIFIED / VERIFIED_AMBIGUOUS_FORMAT / VERIFIED_UNIT_CONVERSION."""
    target = _as_float(value)
    if target is None:
        sval = str(value or "").strip()
        if not sval:
            return ""
        compact_val = _compact_with_index(sval)[0]
        if sval.lower() in text.lower() or (len(compact_val) >= 2 and compact_val in _compact_with_index(text)[0]):
            return "VERIFIED"
        # "18.9 ± 0.4", "2.37 to 2.46 mm": every number of the value must be in the text
        nums = [r[0] for r in (number_readings(m.group(0))[0] for m in _NUM_TOKEN_RE.finditer(sval)) if r]
        found = [value_in_text(n, text) for n in nums]
        if nums and all(found):
            return "VERIFIED" if all(f == "VERIFIED" for f in found) else next(f for f in found if f != "VERIFIED")
        return ""
    best = ""
    for piece in (p for m in _NUM_TOKEN_RE.finditer(text) for p in _token_pieces(m.group(0))):
        readings, ambiguous = number_readings(piece)
        for r in readings:
            for cand in (r, -r):
                if abs(cand - target) <= 0.005 * max(abs(target), 1e-12):
                    if not ambiguous:
                        return "VERIFIED"
                    best = "VERIFIED_AMBIGUOUS_FORMAT"
                elif not best and target and any(abs(cand * f - target) <= 0.005 * abs(target) for f in UNIT_FACTORS):
                    best = "VERIFIED_UNIT_CONVERSION"
    return best


def _compact_with_index(text: str) -> Tuple[str, List[int]]:
    """Lower-case letters and digits only (line-break hyphens joined), with each char's original position."""
    text = re.sub(r"(?<=[a-z])-\s*\n\s*(?=[a-z])", lambda m: " " * len(m.group(0)), text)
    chars, idx = [], []
    for i, ch in enumerate(text.lower()):
        if ch.isalnum():
            chars.append(ch)
            idx.append(i)
    return "".join(chars), idx


CLOSE_MATCH_MIN = 0.8        # share of the excerpt's 3-word sequences on one page: a close match
NOT_VERBATIM_MIN_WORDS = 0.85  # share of its words on one page (with every number): not word for word


def _plain_words(text: str) -> List[str]:
    return re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", text).lower())


def _number_set(text: str) -> set:
    out = set()
    for m in _NUM_TOKEN_RE.finditer(text):
        for piece in _token_pieces(m.group(0)):
            out.update(round(abs(r), 6) for r in number_readings(piece)[0])
    return out


def _numbers_missing(excerpt: str, numbers: set) -> List[str]:
    """Numbers printed in the excerpt that are not in the set (a token counts if read whole or part by part)."""
    def present(tok: str) -> bool:
        readings = number_readings(tok)[0]
        return not readings or any(round(abs(r), 6) in numbers for r in readings)
    missing: List[str] = []
    for m in _NUM_TOKEN_RE.finditer(excerpt):
        pieces = _token_pieces(m.group(0))
        if present(pieces[0]) or (len(pieces) > 1 and all(present(p) for p in pieces[1:])):
            continue
        missing += [p for p in (pieces[1:] or pieces) if not present(p)]
    return missing


def _numbers_all_in(excerpt: str, numbers: set) -> bool:
    """True when every number printed in the excerpt (in any of its readings) is in the set."""
    return not _numbers_missing(excerpt, numbers)


class ArticleTexts:
    """Full text (references included) of an article's files, for the Evidence check."""

    def __init__(self, main_path: Path, supplement_paths: List[Path]):
        self.docs: Dict[str, Tuple[str, str, List[int], int, int, int]] = {}
        for i, p in enumerate([main_path] + list(supplement_paths)):
            try:
                if p.suffix.lower() == ".pdf":
                    txt = extract_text_from_pdf(p, max_chars=10 ** 8, trim_references=False)
                else:
                    txt = extract_text_from_non_pdf(p, max_chars=10 ** 8)
            except Exception:
                continue
            if not txt or txt.startswith("[Could not") or txt.startswith("[Image file"):
                continue
            compact, idx = _compact_with_index(txt)
            ref_start = len(txt) + 1
            if i == 0:
                min_pos = int(len(txt) * 0.45)
                ref_start = next((m.start() for m in _TRAILING_SECTION_RE.finditer(txt) if m.start() >= min_pos), ref_start)
            intro = _INTRO_RE.search(txt) if i == 0 else None
            meth = _METHODS_RE.search(txt, intro.end()) if intro else None
            intro_span = (intro.end(), meth.start()) if (intro and meth) else (-1, -1)
            self.docs[p.name] = (txt, compact, idx, ref_start, intro_span[0], intro_span[1])

    def _ordered(self, filename: Any) -> List[str]:
        names = list(self.docs)
        fn = normalize_text_for_matching(str(filename or ""))
        if fn:
            hit = [n for n in names if normalize_text_for_matching(n) == fn or fn in normalize_text_for_matching(n)
                   or normalize_text_for_matching(Path(n).stem) in fn]
            return hit + [n for n in names if n not in hit]
        return names

    def _pages(self, name: str) -> List[Dict[str, Any]]:
        """Per page of a file (built on first use): its span in the text, 3-word sequences, words and numbers.
        Each page also appears joined to the next, for an excerpt that runs over a page break."""
        cache = self.__dict__.setdefault("_page_cache", {})
        if name not in cache:
            txt = self.docs[name][0]
            marks = list(_PAGE_MARK_RE.finditer(txt))
            spans = [(int(m.group(1)), m.end(), marks[k + 1].start() if k + 1 < len(marks) else len(txt))
                     for k, m in enumerate(marks)] or [(0, 0, len(txt))]
            pages = []
            for no, a, b in spans:
                w = _plain_words(txt[a:b])
                pages.append({"page": no, "span": (a, b), "words": set(w), "numbers": _number_set(txt[a:b]),
                              "grams": {tuple(w[i:i + 3]) for i in range(len(w) - 2)}})
            joined = [{"page": x["page"], "span": (x["span"][0], y["span"][1]), "words": x["words"] | y["words"],
                       "numbers": x["numbers"] | y["numbers"], "grams": x["grams"] | y["grams"]}
                      for x, y in zip(pages, pages[1:])]
            cache[name] = pages + joined
        return cache[name]

    def _near_match(self, name: str, excerpt: str) -> Tuple[Optional[int], float, bool]:
        """(position in the text, share matched, word for word?) of an excerpt that is not found as written:
        a close match (most of its 3-word sequences on one page), or its words and every number on one page."""
        import bisect
        _, compact, idx, _, _, _ = self.docs[name]

        def where(pg: Dict[str, Any], pieces: List[str]) -> int:
            """Position in the text of the first piece found inside the page (the page start otherwise)."""
            a, b = bisect.bisect_left(idx, pg["span"][0]), bisect.bisect_left(idx, pg["span"][1])
            for piece in pieces:
                k = compact.find(_compact_with_index(piece)[0], a, b)
                if k >= 0:
                    return idx[k]
            return pg["span"][0]

        words = _plain_words(excerpt)
        grams = [tuple(words[i:i + 3]) for i in range(len(words) - 2)]
        best_pg, best = None, 0.0
        if len(grams) >= 2:
            for pg in self._pages(name):
                cov = sum(g in pg["grams"] for g in grams) / len(grams)
                if cov >= CLOSE_MATCH_MIN and cov > best:
                    best_pg, best = pg, cov
            if best_pg is not None:
                return where(best_pg, ["".join(g) for g in grams if g in best_pg["grams"]][:5]), best, True
        bag = set(words)
        if len(bag) >= 2:
            for pg in self._pages(name):
                cov = len(bag & pg["words"]) / len(bag)
                if cov >= NOT_VERBATIM_MIN_WORDS and _numbers_all_in(excerpt, pg["numbers"]):
                    return where(pg, sorted((w for w in bag & pg["words"] if len(w) >= 4), key=len, reverse=True)[:5]), cov, False
        return None, 0.0, False

    def _verdict(self, ev: Dict[str, Any], value: Any, name: str, orig: int, note: str, verbatim: bool) -> Tuple[str, str]:
        txt, _, _, ref_start, i0, i1 = self.docs[name]
        page = None
        for pm in _PAGE_MARK_RE.finditer(txt, 0, orig + 1):
            page = pm.group(1)
        loc = f"{name}" + (f", PDF page {page}" if page else "")
        stated = re.search(r"\d+", str(ev.get("PDF_Page") or ""))
        if page and stated and stated.group(0) != page:
            loc += f" - Evidence says page {stated.group(0)}"
        if note:
            loc += f"; {note}"
        if orig >= ref_start:
            return "FROM_REFERENCES", f"Excerpt found in the reference list ({loc}): probably another study"
        if i0 <= orig < i1:
            return "FROM_INTRODUCTION", f"Excerpt found in the Introduction ({loc}): check it is this study's value"
        if is_missing_val(value):
            return ("TEXT_FOUND" if verbatim else "TEXT_NOT_VERBATIM"), loc
        res = value_in_text(value, str(ev.get("Short_Excerpt") or ""))
        if res:
            return (res if verbatim else "VERIFIED_NOT_VERBATIM"), loc
        if str(ev.get("Value_Source") or "").upper().split(" ")[0] == "CALCULATED":
            return "TEXT_FOUND_CALCULATED", f"Excerpt found ({loc}); value is a calculation"
        return "VALUE_NOT_IN_EXCERPT", f"Excerpt found ({loc}) but {value} is not in it"

    def check(self, ev: Dict[str, Any], value: Any) -> Tuple[str, str]:
        """(Auto_Check, detail) for one Evidence entry and the value recorded in the Database."""
        excerpt = str(ev.get("Short_Excerpt") or "")
        source = str(ev.get("Value_Source") or "").upper().split(" ")[0]
        fig = str(ev.get("Table_Figure") or "")
        is_fig = source in FIGURE_SOURCES or fig.strip().lower().startswith(("fig", "scheme", "graph"))
        where = f"{fig if not is_missing_val(fig) else 'figure'}, page {ev.get('PDF_Page') or '?'}, {ev.get('Filename') or ''}".strip(", ")
        if is_missing_val(excerpt) or len(re.sub(r"\W", "", excerpt)) < 4:
            if is_fig:
                return "FIGURE_REVIEW", where
            return "NO_EXCERPT", "Evidence has no excerpt to look for"
        if not self.docs:
            return "NOT_CHECKED", "Article text not available"
        ex_compact, _ = _compact_with_index(excerpt)
        names = self._ordered(ev.get("Filename"))
        for name in names:
            _, compact, idx, _, _, _ = self.docs[name]
            pos = compact.find(ex_compact)
            if pos < 0 and len(ex_compact) >= 40:
                chunks = [ex_compact[k:k + 20] for k in range(0, len(ex_compact) - 19, 20)]
                hits = [compact.find(c) for c in chunks]
                found = [h for h in hits if h >= 0]
                if chunks and len(found) / len(chunks) >= 0.6:
                    pos = found[0]
            if pos >= 0:
                return self._verdict(ev, value, name, idx[pos], "", True)
        # not found as written: a close match, or a table header joined to a cell / a reworded sentence
        for name in names:
            orig, cov, verbatim = self._near_match(name, excerpt)
            if orig is not None:
                note = f"close match ({cov:.0%})" if verbatim else f"not word for word: {cov:.0%} of its words and every number on this page"
                return self._verdict(ev, value, name, orig, note, verbatim)
        if is_fig:
            return "FIGURE_REVIEW", where
        everywhere: set = set()
        for name in names:
            for pg in self._pages(name):
                everywhere |= pg["numbers"]
        absent = _numbers_missing(excerpt, everywhere)
        detail = "Excerpt not found in the article or its supplements"
        if absent:
            detail += "; these numbers appear nowhere in the files: " + ", ".join(dict.fromkeys(absent[:6]))
        return "NOT_FOUND", detail


UNVERIFIED_CHECKS = {"NOT_FOUND", "VALUE_NOT_IN_EXCERPT", "FROM_REFERENCES", "FROM_INTRODUCTION"}
VERIFIED_CHECKS = {"VERIFIED", "VERIFIED_AMBIGUOUS_FORMAT", "VERIFIED_UNIT_CONVERSION", "VERIFIED_NOT_VERBATIM",
                   "TEXT_FOUND", "TEXT_NOT_VERBATIM", "TEXT_FOUND_CALCULATED"}
HEADERS_QUALITY = [
    "Article_ID", "Filename", "Screening_Category", "Processing_Status", "Records_Identified", "Records_Extracted",
    "Missing_Records", "Filled_Cells_pct", "Empty_Columns_n", "Empty_Columns", "Numeric_Values", "With_Evidence",
    "Verified_in_Text", "Not_Verified", "Figure_Review", "Review_Flags", "AI_Requests", "AI_Tokens", "Extraction_Model",
    "Second_Model_Agreement", "AI_Review",
]


QUALITY_SKIP_COLUMNS = {"record_id", "article_id", "source_file", "supplements_consulted", "extraction_model",
                        "verification_status", "pending_issues", "notes", "original_code", "original_sample_code",
                        "record_category", "formulation_description"}


def append_quality_row(wb: openpyxl.Workbook, article_id: str, filename: str, category: str, status: str,
                       identified: int, records: List[Dict[str, Any]], missing_labels: List[str],
                       cost: Any, model_label: str, ai_stats: Any = None) -> None:
    """One Quality_Report row per article: completeness, fill rate, Evidence checked in the text, flags, cost."""
    if "Quality_Report" not in wb.sheetnames:
        wb.create_sheet("Quality_Report").append(HEADERS_QUALITY)
    ws = wb["Quality_Report"]
    q_hdr = [c.value for c in ws[1]]
    if q_hdr == HEADERS_QUALITY[:len(q_hdr)]:
        for k in range(len(q_hdr), len(HEADERS_QUALITY)):  # sheet written by an older version: add the new columns
            ws.cell(row=1, column=k + 1, value=HEADERS_QUALITY[k])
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
    agreement, review = "NaN", "NaN"
    if isinstance(ai_stats, dict):
        if ai_stats.get("compared"):
            agreement = f"{100.0 * ai_stats.get('agreed', 0) / ai_stats['compared']:.1f}% of {ai_stats['compared']} values"
        elif ai_stats.get("second_model"):
            agreement = "Not compared"
        n_issues = int(ai_stats.get("issues") or 0)
        review = (f"{n_issues} flagged · {ai_stats.get('reviewed', 0)} decided by the AI · {ai_stats.get('changed', 0)} changed"
                  if n_issues else "No value flagged")
    ws.append([
        article_id, sanitize_spreadsheet_cell(filename), category, status, identified, len(records),
        sanitize_spreadsheet_cell("; ".join(missing_labels)[:1000]) if missing_labels else "None",
        round(100.0 * filled / total, 1) if total else "NaN", len(empty),
        sanitize_spreadsheet_cell(", ".join(empty)[:1000]) if empty else "None",
        numeric, numeric_with_ev, verified, unverified, figure, n_flags, req, tok, sanitize_spreadsheet_cell(model_label),
        agreement, review,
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
        for name in ("Database", "Screening", "Evidence", "Review_Flags", "Quality_Report", "AI_Checks"):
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
            if duplicate_of_id and ON_DUPLICATE == "replace":
                self._remove_article(wb, duplicate_of_id)
                canonical_article_id, duplicate_of_id = duplicate_of_id, None
                version_note = "Replaced the earlier extraction of this article"
            else:
                canonical_article_id = self._get_next_article_id(wb)
                if duplicate_of_id and ON_DUPLICATE == "version":
                    version_note = f"New version of {duplicate_of_id} (same article extracted again)"
                    duplicate_of_id = None
            scr_cat = str(main_scr.get("Screening_Category") or "Included").strip()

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

            if not duplicate_of_id:
                write_ai_checks(wb, canonical_article_id, extraction_result.get("_ai_checks"), id_rec_map)
            try:
                rebuild_review_flags(wb)
            except Exception as flag_err:  # the flags are a help for review: never lose an article over them
                _log_warn("Review flags not updated", str(flag_err)[:160])
            if duplicate_of_id or scr_cat.lower() in ("out of scope", "review", "duplicate"):
                missing_labels = []
            try:
                append_quality_row(wb, canonical_article_id, main_path.name, scr_cat, processing_status,
                                   records_identified, records, missing_labels, extraction_result.get("_cost"), model_label,
                                   extraction_result.get("_ai_check_stats"))
            except Exception as q_err:
                _log_warn("Quality report not updated", str(q_err)[:160])
            update_summary_sheet(wb)
            style_workbook(wb)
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


def load_failed_log(failed_path: str) -> Dict[str, Any]:
    if os.path.exists(failed_path):
        try:
            with open(failed_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def save_failed_log(failed_path: str, data: Dict[str, Any]) -> None:
    Path(failed_path).parent.mkdir(parents=True, exist_ok=True)
    with open(failed_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def record_failed_file(failed_path: str, filename: str, reason: str) -> None:
    clean_reason = redact_secrets(str(reason))[:300]
    data = load_failed_log(failed_path)
    prev = data.get(filename, {})
    attempts = int(prev.get("attempts", 0)) + 1
    ts = datetime.datetime.now().isoformat()
    data[filename] = {"timestamp": ts, "reason": clean_reason, "attempts": attempts}
    save_failed_log(failed_path, data)
    try:
        dev_log = Path(os.environ.get("ALDET_ERROR_LOG") or "_internal/logs/aldet_error.log")
        dev_log.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(dev_log), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as lf:
            lf.write(
                f"{'=' * 78}\n"
                f"[{datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [EXTRACTION_ERROR] File: {filename} (Attempt #{attempts})\n"
                f"Reason: {clean_reason}\n\n"
            )
    except OSError:
        pass


def clear_failed_file(failed_path: str, filename: str) -> None:
    data = load_failed_log(failed_path)
    if filename in data:
        del data[filename]
        save_failed_log(failed_path, data)


def format_eta(seconds: float) -> str:
    secs = max(0, int(seconds))
    hrs, rem = divmod(secs, 3600)
    mins, s = divmod(rem, 60)
    if hrs > 0:
        return f"~{hrs}h {mins:02d}m remaining"
    if mins > 0:
        return f"~{mins}m {s:02d}s remaining"
    return f"~{s}s remaining"


def render_progress_bar(done: int, total: int, width: int = 24) -> str:
    ratio = min(1.0, max(0.0, float(done) / float(max(total, 1))))
    filled = int(round(ratio * width))
    bar = _brand("━" * filled) + _dim("─" * (width - filled))
    return f"{bar} {_bold(f'{ratio * 100.0:5.1f}%')} {_dim(f'({done}/{total})')}"


def _as_dict_list(val: Any) -> List[Dict[str, Any]]:
    if isinstance(val, dict):
        return [val]
    if isinstance(val, list):
        return [v for v in val if isinstance(v, dict)]
    return []


def _record_label(rec: Dict[str, Any]) -> str:
    return str(rec.get("Record_Label") or "").strip()


def _main_screening_entry(pdata: Dict[str, Any], main_path: Path) -> Dict[str, Any]:
    entries = _as_dict_list(pdata.get("Screening"))
    for t in entries:
        if t.get("Document_Type") == "Main article" or t.get("Filename") == main_path.name:
            return t
    return entries[0] if entries else {}


def _to_int(val: Any) -> int:
    try:
        return int(float(str(val).strip()))
    except (TypeError, ValueError):
        return 0


PLAN_INSTRUCTION = (
    "\n\n================================================================================\n"
    "FIRST STEP FOR THIS ARTICLE: SCREENING AND RECORD LIST ONLY (values are requested next, a few records at a time).\n"
    "Answer with the JSON object of the output format, with \"Database\": [] and \"Evidence\": [].\n"
    "Read the whole article and every supplementary file (text, tables, figure panels, captions). In the main-article "
    "Screening entry, put in \"Records_List\" one short unique label for EVERY record the protocol asks for (original "
    "sample code plus the condition that distinguishes it), in the order they appear, and set \"Records_Identified\" "
    "to the length of that list. Apply the protocol's inclusion rules to decide what is a record. Fill the other "
    "Screening fields as usual.\n"
)


def complete_missing_records(pdata: Dict[str, Any], main_path: Path, call_ai: Any, plan_ai: Any = None) -> Dict[str, Any]:
    """Requests, in small groups, the records the AI identified but did not return (output limit).

    Articles with few records finish in the first call and cost nothing extra; only articles whose
    Records_List is longer than what came back trigger follow-up calls, each asking for at most
    RECORDS_PER_CONTINUATION specific records.
    """
    db = _as_dict_list(pdata.get("Database"))
    pdata["Database"] = db
    evidence = _as_dict_list(pdata.get("Evidence"))
    pdata["Evidence"] = evidence
    scr = _main_screening_entry(pdata, main_path)
    if str(scr.get("Screening_Category") or "Included").strip().lower() in ("out of scope", "review", "duplicate"):
        return pdata
    labels: List[str] = []
    raw_list = scr.get("Records_List")
    if isinstance(raw_list, list):
        for x in raw_list:
            lx = str(x).strip()
            if lx and lx not in labels:
                labels.append(lx)
    if VERIFY_RECORD_LIST and not _stop_new_work():
        labels = verify_record_list(scr, labels, db, plan_ai or call_ai)
    if not db and not labels and not _stop_new_work():
        # Nothing listed (e.g. the AI ignored the record-list step): one full extraction, as before.
        _log_step("Extracting", "no record list came back · asking for the full extraction")
        full = call_ai("")
        if isinstance(full, dict):
            db.extend(_as_dict_list(full.get("Database")))
            evidence.extend(_as_dict_list(full.get("Evidence")))
            if full.get("_truncated"):
                pdata["_truncated"] = True
            fscr = next((e for e in _as_dict_list(full.get("Screening")) if e.get("Records_List")), None)
            if fscr:
                for x in fscr.get("Records_List") or []:
                    lx = str(x).strip()
                    if lx and lx not in labels:
                        labels.append(lx)
                scr["Records_List"] = labels
                scr["Records_Identified"] = max(_to_int(fscr.get("Records_Identified")), len(labels))
    identified = max(_to_int(scr.get("Records_Identified")), len(labels))
    pdata["_identified"] = identified

    calls = 0
    while len(db) < identified and calls < MAX_CONTINUATION_CALLS and not _stop_new_work():
        done = {_record_label(r) for r in db if _record_label(r)}
        if labels:
            missing = [lb for lb in labels if lb not in done]
            if not done and db:
                missing = labels[len(db):]
            if not missing:
                break
            target = missing[:RECORDS_PER_CONTINUATION]
            wanted = "Return exactly these records (use each label verbatim as its \"Record_Label\"):\n" + "\n".join(f"- {lb}" for lb in target)
        else:
            already = [_record_label(r) or str(r.get("Original_Code") or r.get("Record_ID") or "") for r in db]
            target = []
            wanted = (
                f"Return the next {min(RECORDS_PER_CONTINUATION, identified - len(db))} record(s) that are NOT among these already extracted ones:\n"
                + "\n".join(f"- {a}" for a in already if a)
            )
        instruction = (
            "\n\n================================================================================\n"
            "RECORD REQUEST FOR THIS ARTICLE:\n"
            f"Screening is already done: {identified} records identified, {len(db)} already extracted.\n"
            "Answer ONLY with a JSON object {\"Database\": [...], \"Evidence\": [...]}: no Screening, no Dictionary, no other records.\n"
            f"{wanted}\n"
            f"Number \"Record_ID\" continuing from {RECORD_ID_PREFIX}-{len(db) + 1:03d}. Apply the OUTPUT SIZE RULES "
            + ("(omit NaN columns; write the article-level columns in the first record of this answer).\n" if not db
               else "(omit NaN columns; article-level columns are not needed in these records).\n")
        )
        calls += 1
        _log_step("Completing records", f"{len(db)}/{identified} extracted · requesting {len(target) or 'next'} more (call {calls})")
        res = call_ai(instruction, "records")
        if not res:
            break
        added = 0
        for rec in _as_dict_list(res.get("Database")):
            lb = _record_label(rec)
            if lb and lb in done:
                continue
            db.append(rec)
            if lb:
                done.add(lb)
            added += 1
        evidence.extend(_as_dict_list(res.get("Evidence")))
        if added == 0:
            break
    if calls:
        if len(db) >= identified:
            _log_ok(f"Record completion: {len(db)}/{identified} record(s) after {calls} follow-up call(s)")
        else:
            _log_warn(f"Record completion: {len(db)}/{identified} record(s)", f"Stopped after {calls} follow-up call(s); the article is marked PARTIAL.")
    pdata = repair_schema_errors(pdata, call_ai)
    if EVIDENCE_PASS:
        pdata = collect_evidence(pdata, call_ai)
    return pdata


def verify_record_list(scr: Dict[str, Any], labels: List[str], db: List[Dict[str, Any]], call_ai: Any) -> List[str]:
    """Asks the AI once to re-read the article and name tested formulations missing from its list.

    The missing ones are appended to Records_List (and Records_Identified), so the continuation
    requests below extract them. On any failure the list is kept as it was."""
    known = list(labels) or [_record_label(r) or str(r.get("Original_Code") or r.get("Record_ID") or "") for r in db]
    known = [k for k in known if k]
    instruction = (
        "\n\n================================================================================\n"
        "COMPLETENESS CHECK FOR THIS ARTICLE (do not extract values now):\n"
        f"Your previous answer identified {len(known)} record(s):\n"
        + "\n".join(f"- {k}" for k in known)
        + "\n\nRe-read the WHOLE article and every supplementary file: all tables, figure panels, figure captions and "
        "methods. Following the record rules of the protocol (every change in composition, concentration, pH, oil, phase "
        "ratio, particle/modification or processing is a separate record), list every tested record that is NOT in the list "
        "above. Do not repeat records already listed, and do not split a listed record into parts.\n"
        "Answer ONLY with a JSON object {\"Missing_Records\": [\"short unique label\", ...]} "
        "(an empty list if nothing is missing): no Screening, no Database, no Evidence.\n"
    )
    _log_step("Checking records", f"{len(known)} identified · asking the AI for any it missed")
    res = call_ai(instruction, "missing")
    if not isinstance(res, dict):
        return labels
    raw = res.get("Missing_Records")
    if not isinstance(raw, list):
        return labels
    seen = {k.strip().lower() for k in known}
    extra: List[str] = []
    for x in raw:
        lx = str(x.get("Record_Label") or x.get("label") or "") if isinstance(x, dict) else str(x)
        lx = lx.strip()
        if lx and lx.lower() not in seen:
            seen.add(lx.lower())
            extra.append(lx)
    if not extra:
        _log_ok(f"Record check: no missing records ({len(known)} identified)")
        return labels
    new_labels = known + extra
    scr["Records_List"] = new_labels
    scr["Records_Identified"] = len(new_labels)
    _log_ok(f"Record check: {len(extra)} more record(s) found · {len(new_labels)} identified")
    return new_labels


EVIDENCE_SKIP_KEYS = {"record_label", "record_id", "article_id", "notes", "pending_issues", "formulation_description",
                      "verification_status", "source_file", "supplements_consulted", "extraction_model"}


def _evidence_view(rec: Dict[str, Any]) -> Dict[str, Any]:
    """The record as shown in an Evidence request: its id and the values that need a source."""
    out = {"Record_ID": rec.get("Record_ID")}
    for k, v in rec.items():
        if str(k).lower() in EVIDENCE_SKIP_KEYS or str(k).lower() in ARTICLE_LEVEL_COLUMN_KEYS or is_missing_val(v):
            continue
        out[k] = v
    label = _record_label(rec)
    if label:
        out["Record_Label"] = label
    return out


def collect_evidence(pdata: Dict[str, Any], call_ai: Any) -> Dict[str, Any]:
    """Requests the Evidence of the extracted records, EVIDENCE_RECORDS_PER_CALL records per request.

    Records first get unique Record_IDs, so each Evidence entry links to its record when the
    workbook is written. Evidence a request returns replaces whatever the first answer gave for the
    same records; records whose request fails keep the first answer's Evidence."""
    db = _as_dict_list(pdata.get("Database"))
    if not db:
        return pdata
    used: set = set()
    for i, rec in enumerate(db, 1):
        rid = str(rec.get("Record_ID") or "").strip()
        if not rid or rid in used or is_missing_val(rid):
            rid = f"R{i:03d}"
            while rid in used:
                rid += "b"
            rec["Record_ID"] = rid
        used.add(rid)

    guide = ("\nEvidence rules from the protocol:\n" + EVIDENCE_GUIDE + "\n") if EVIDENCE_GUIDE else ""
    new_evidence: List[Dict[str, Any]] = []
    covered: set = set()
    calls = 0

    def ask(group: List[Dict[str, Any]]) -> None:
        nonlocal calls
        if not group or _stop_new_work():
            return
        views = [_evidence_view(r) for r in group]
        instruction = (
            "\n\n================================================================================\n"
            "EVIDENCE REQUEST FOR THIS ARTICLE (records and Screening are already done):\n"
            "These are records you extracted from this article:\n"
            + json.dumps(views, ensure_ascii=False)
            + "\n\nFor EACH of these records, write one Evidence entry for every value shown (Column_Name = the key exactly "
            "as written, Record_ID = the record's Record_ID exactly as given), and one entry with Missing_Reason for each "
            "value of the protocol you left null because of a conflict, range, inequality or censored value. Locate every "
            "value in the files (filename, page, section, table or figure) and copy a short excerpt. Never change the "
            "record values here: if the article does not support a value, say so in Pending_Issue.\n"
            + guide
            + "Answer ONLY with a JSON object {\"Evidence\": [...]}: no Screening, no Database, no other records. "
            "Each Evidence entry uses EXACTLY these field names (they replace any other names given above): "
            + ", ".join(h for h in HEADERS_EVIDENCE if h not in ("Evidence_ID", "Article_ID", "Reviewer", "Verification_Status"))
            + ". Column_Name is always filled with the record key.\n"
        )
        calls += 1
        _log_step("Collecting evidence", f"{len(covered) + len(group)}/{len(db)} record(s) · request {calls}")
        res = call_ai(instruction, "evidence")
        if not isinstance(res, dict):
            return
        if res.get("_truncated") and len(group) > 1:
            half = (len(group) + 1) // 2
            ask(group[:half])
            ask(group[half:])
            return
        ids = {str(r["Record_ID"]) for r in group}
        by_label = {_record_label(r): str(r["Record_ID"]) for r in group if _record_label(r)}
        got = []
        for e in map(normalize_evidence_entry, _as_dict_list(res.get("Evidence"))):
            rid = str(e.get("Record_ID", "")).strip()
            if rid not in ids and rid in by_label:
                e["Record_ID"] = rid = by_label[rid]
            if rid in ids:
                got.append(e)
        if not got and len(group) == 1:
            got = [dict(normalize_evidence_entry(e), Record_ID=group[0]["Record_ID"]) for e in _as_dict_list(res.get("Evidence"))]
        if got:
            new_evidence.extend(got)
            covered.update(str(e.get("Record_ID", "")).strip() for e in got)

    for start in range(0, len(db), EVIDENCE_RECORDS_PER_CALL):
        ask(db[start:start + EVIDENCE_RECORDS_PER_CALL])

    old = [e for e in _as_dict_list(pdata.get("Evidence")) if str(e.get("Record_ID", "")).strip() not in covered]
    pdata["Evidence"] = old + new_evidence
    if calls:
        msg = f"Evidence: {len(new_evidence)} entr(ies) for {len(covered)}/{len(db)} record(s) in {calls} request(s)"
        if len(covered) < len(db):
            _log_warn(msg, "Records without Evidence keep what the first answer gave, if anything.")
        else:
            _log_ok(msg)
    return pdata


# ---------------------------------------------------------------------------
# AI checks, run per article once its records and Evidence are in:
# 1. Value rules (local, no request): numbers where numbers are expected, plausible ranges, Yes/No, DOI.
# 2. Double extraction (optional, --second-model): a second model extracts the same records, by label,
#    on its own quota; the two answers are compared value by value.
# 3. AI review (--review, default on): when a check failed (value not found in the article, broken
#    rule, the two models disagree), ONE more request per article asks the AI to re-read the article
#    and decide every flagged value. Nothing is asked when no check failed.
# Everything is listed in the AI_Checks sheet; open questions go to Review_Flags.
# ---------------------------------------------------------------------------
REVIEW_AFTER_EXTRACTION = True
MAX_REVIEW_ISSUES = 30
HEADERS_AI_CHECKS = ["Check_ID", "Article_ID", "Record_ID", "Column_Name", "Check", "Detail", "Value_Before",
                     "Second_Model_Value", "AI_Decision", "Final_Value", "AI_Justification"]
AI_CHECK_SKIP_KEYS = QUALITY_SKIP_COLUMNS | {"record_label", "extra_columns", "article_title", "authors",
                                             "article_summary", "record_description", "title"}
ISSUE_PRIORITY = {"DUAL_DISAGREEMENT": 0, "RULE_VIOLATION": 1, "NOT_VERIFIED": 2}
CHANGE_WORDS = ("change", "increase", "decrease", "reduction", "difference", "growth", "delta", "gain", "loss",
                "variation", "relative", "ratio", "log")
NONNEG_WORDS = ("time", "duration", "concentration", "mass", "weight", "volume", "size", "diameter", "density",
                "viscosity", "count", "dose", "dosage", "sample_size", "replicate", "yield", "age", "length",
                "width", "thickness", "area", "number_of")
INTEGER_WORDS = ("sample_size", "n_replicates", "replicates", "count", "number_of")
YES_NO_VALUES = {"yes", "no", "y", "n", "true", "false", "sim", "nao", "não", "si"}


def column_kind_of(col: str) -> str:
    return COLUMN_KINDS.get(col) or COLUMN_KINDS.get(header_for(col)) or "text"


def numbers_in(text: Any) -> List[float]:
    out: List[float] = []
    for m in _NUM_TOKEN_RE.finditer(str(text or "")):
        out.extend(number_readings(m.group(0))[0][:1])
    return out


def _unit_of(col: str) -> str:
    m = re.search(r"\(([^()]*)\)\s*$", col)
    return m.group(1).strip().lower() if m else ""


def check_value_rules(col: str, val: Any) -> Optional[str]:
    """The local rule one value breaks, or None. Generic rules that hold for any protocol."""
    if is_missing_val(val) or str(col).lower() in AI_CHECK_SKIP_KEYS:
        return None
    col = header_for(str(col))
    sval = str(val).strip()
    low = col.lower()
    kind = column_kind_of(col)
    if low == "doi":
        return None if re.search(r"10\.\d{4,9}/\S+", sval) else f"'{sval[:60]}' does not look like a DOI (10.xxxx/...)"
    if kind == "yesno":
        return None if sval.lower() in YES_NO_VALUES else f"expected Yes or No, got '{sval[:60]}'"
    if kind != "number":
        return None
    nums = numbers_in(sval)
    if not nums:
        return f"expected a number, got '{sval[:60]}'"
    v = nums[0]
    unit = _unit_of(col)
    is_change = any(w in low for w in CHANGE_WORDS)
    if low in ("year", "publication_year") or low.endswith("_year"):
        this_year = datetime.date.today().year
        if not (1800 <= v <= this_year + 1) or v != int(v):
            return f"year {sval} is not plausible (1800-{this_year + 1})"
        return None
    if re.search(r"(^|[^a-z])ph([^a-z]|$)", low) and not is_change and not (0 <= v <= 14):
        return f"pH {sval} is outside 0-14"
    if "%" in unit and not is_change and not (0 <= v <= 100):
        return f"{sval}% is outside 0-100"
    if unit == "k" and v <= 0:
        return f"{sval} K is not a valid absolute temperature"
    if not is_change and any(w in low for w in NONNEG_WORDS) and v < 0:
        return f"negative value {sval} for a quantity that cannot be negative"
    if any(w in low for w in INTEGER_WORDS) and v != int(v):
        return f"{sval} should be a whole number"
    return None


def _norm_words(text: Any) -> List[str]:
    return re.findall(r"[a-z0-9]+", normalize_text_for_matching(str(text or "")))


def values_agree(col: str, a: Any, b: Any) -> bool:
    ma, mb = is_missing_val(a), is_missing_val(b)
    if ma or mb:
        return ma and mb
    if column_kind_of(col) == "number":
        na, nb = numbers_in(a), numbers_in(b)
        if na and nb:
            return len(na) == len(nb) and all(abs(x - y) <= max(1e-9, 1e-3 * max(abs(x), abs(y))) for x, y in zip(na, nb))
    wa, wb = set(_norm_words(a)), set(_norm_words(b))
    if wa == wb:
        return True
    return bool(wa | wb) and len(wa & wb) / float(len(wa | wb)) >= 0.6


def _comparable(col: str, a: Any, b: Any) -> bool:
    if str(col).lower() in AI_CHECK_SKIP_KEYS or str(col).lower() in ARTICLE_LEVEL_COLUMN_KEYS or str(col).startswith("_"):
        return False
    if column_kind_of(col) == "text" and max(len(str(a or "")), len(str(b or ""))) > 80:
        return False  # long free text: two models word it differently without either being wrong
    return True


def second_model_records(db: List[Dict[str, Any]], call_second: Any) -> Dict[str, Dict[str, Any]]:
    """The second model's version of the records, asked by label, RECORDS_PER_CONTINUATION per request."""
    labels = [_record_label(r) for r in db if _record_label(r)]
    got: Dict[str, Dict[str, Any]] = {}
    calls = 0
    for start in range(0, len(labels), RECORDS_PER_CONTINUATION):
        if _stop_new_work():
            break
        group = labels[start:start + RECORDS_PER_CONTINUATION]
        instruction = (
            "\n\n================================================================================\n"
            "INDEPENDENT EXTRACTION OF THESE RECORDS (a check of another extraction; Screening is already done):\n"
            "Extract these records yourself from the files, following the protocol:\n"
            + "\n".join(f"- {lb}" for lb in group)
            + "\nAnswer ONLY with a JSON object {\"Database\": [...], \"Evidence\": []}: one record per label, with the label "
            "verbatim as its \"Record_Label\". Apply the OUTPUT SIZE RULES (omit NaN columns). No Evidence, no Screening.\n"
        )
        calls += 1
        _log_step("Double extraction", f"records {start + 1}-{start + len(group)} of {len(labels)} · request {calls}")
        res = call_second(instruction, "records")
        if not isinstance(res, dict):
            break
        for rec in _as_dict_list(res.get("Database")):
            lb = _record_label(rec)
            if lb in group and lb not in got:
                got[lb] = rec
    return got


def new_issue(kind: str, rec: Dict[str, Any], col: str, value: Any, detail: str, value_b: Any = "NaN") -> Dict[str, Any]:
    return {"type": kind, "rec": rec, "col": col, "value": value, "value_b": value_b, "detail": detail,
            "decision": "NOT_REVIEWED", "final": value, "why": ""}


def merge_issues(issues: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """One issue per value: the most important check, with the details of the others."""
    merged: Dict[Tuple[int, str], Dict[str, Any]] = {}
    for iss in sorted(issues, key=lambda i: ISSUE_PRIORITY.get(i["type"], 9)):
        key = (id(iss["rec"]), iss["col"])
        if key in merged:
            if iss["detail"] not in merged[key]["detail"]:
                merged[key]["detail"] += f"; {iss['detail']}"
            if iss["type"] == "DUAL_DISAGREEMENT":
                merged[key]["value_b"] = iss["value_b"]
        else:
            merged[key] = iss
    return list(merged.values())


def build_review_instruction(issues: List[Dict[str, Any]]) -> str:
    lines = []
    for iss in issues:
        rec = iss["rec"]
        second = f" · second model's value: {iss['value_b']}" if iss["type"] == "DUAL_DISAGREEMENT" else ""
        lines.append(f"[{iss['id']}] Record_ID \"{rec.get('Record_ID')}\" (\"{_record_label(rec)}\") · key \"{iss['col']}\" · "
                     f"current value: {iss['value']}{second} · problem: {iss['detail'][:300]}")
    rules = ""
    if CUSTOM_VALIDATION_RULES:
        rules = "\nProtocol rules the values must follow:\n" + "\n".join(f"- {r}" for r in CUSTOM_VALIDATION_RULES) + "\n"
    return (
        "\n\n================================================================================\n"
        "REVIEW REQUEST FOR THIS ARTICLE (records, Evidence and Screening are already done):\n"
        "Automatic checks raised the issues below about values extracted from the attached file(s). For EACH issue, "
        "re-read the relevant part of the files and decide:\n"
        "- CONFIRMED: the current value is right (Final_Value = the current value).\n"
        "- CORRECTED: the right value is different (Final_Value = the right value, in the column's unit and format).\n"
        "- SET_NAN: the files do not report this value for this record (Final_Value = \"NaN\").\n"
        "For every decision give Filename, PDF_Page (page counted in the PDF file) and a Short_Excerpt copied WORD FOR WORD "
        "from the file that supports Final_Value, and a one-sentence Justification. Decide only the listed issues.\n"
        + rules
        + "\nISSUES:\n" + "\n".join(lines)
        + "\n\nAnswer ONLY with a JSON object {\"Decisions\": [{\"Issue_ID\": \"I-01\", \"Action\": \"CONFIRMED | CORRECTED | SET_NAN\", "
        "\"Final_Value\": \"...\", \"Justification\": \"...\", \"Filename\": \"...\", \"PDF_Page\": \"...\", \"Short_Excerpt\": \"...\"}]} "
        "with one decision per issue: no Screening, no Database, no Evidence.\n"
    )


def _typed_value(col: str, val: Any) -> Any:
    sval = str(val if val is not None else "").strip()
    if is_missing_val(sval):
        return "NaN"
    if column_kind_of(col) == "number" and re.fullmatch(r"-?\d+(?:\.\d+)?", sval):
        return float(sval) if "." in sval else int(sval)
    return sval


def _same_cell(ev: Dict[str, Any], rid: str, col: str) -> bool:
    return str(ev.get("Record_ID", "")).strip() == rid and header_for(str(ev.get("Column_Name", "")).strip()) == header_for(col)


def apply_review(pdata: Dict[str, Any], issues: List[Dict[str, Any]], result: Any, texts: Optional["ArticleTexts"]) -> None:
    decisions = {str(d.get("Issue_ID") or "").strip(): d for d in _as_dict_list((result or {}).get("Decisions"))}
    evidence = pdata["Evidence"]
    for iss in issues:
        dec = decisions.get(iss["id"])
        action = str((dec or {}).get("Action") or "").strip().upper()
        if action not in ("CONFIRMED", "CORRECTED", "SET_NAN"):
            continue
        rec, col = iss["rec"], iss["col"]
        rid = str(rec.get("Record_ID", "")).strip()
        final = "NaN" if action == "SET_NAN" else _typed_value(col, dec.get("Final_Value"))
        if action == "CORRECTED" and values_agree(col, final, rec.get(col)):
            action = "CONFIRMED"
        if action == "CONFIRMED":
            final = rec.get(col, "NaN")
        iss["decision"], iss["final"] = action, final
        iss["why"] = str(dec.get("Justification") or "").strip()[:500]
        new_ev = normalize_evidence_entry({
            "Record_ID": rid, "Column_Name": col, "Original_Value": str(final), "Recorded_Value": str(final),
            "Value_Source": "TEXT", "Filename": dec.get("Filename") or "NaN", "PDF_Page": dec.get("PDF_Page") or "NaN",
            "Short_Excerpt": dec.get("Short_Excerpt") or "NaN",
            "Conversion_Operation": f"Set by the AI review ({action}): {iss['why']}"[:300] if action != "CONFIRMED" else "NaN",
        })
        verified = False
        if texts is not None and not is_missing_val(new_ev.get("Short_Excerpt")):
            try:
                verified = texts.check(new_ev, final)[0] in VERIFIED_CHECKS
            except Exception:
                verified = False
        if action == "SET_NAN":
            rec[col] = "NaN"
            new_ev["Missing_Reason"] = "NOT_VERIFIABLE"
        else:
            rec[col] = final
        if action != "CONFIRMED" or verified:
            # The review's own excerpt replaces the old Evidence of this value (a confirmed value only
            # when its excerpt is found in the file, so a still-unverified value stays flagged).
            evidence[:] = [e for e in evidence if not _same_cell(e, rid, col)]
            evidence.append(new_ev)
        if action == "CORRECTED" and texts is not None and not verified:
            iss["why"] += " [the review's excerpt was not found in the file]"


def run_ai_checks(pdata: Dict[str, Any], main_path: Path, supps: List[Path], call_ai: Any,
                  call_second: Any = None, second_label: str = "") -> Dict[str, Any]:
    """Value rules, optional double extraction and at most one review request for one article."""
    db = _as_dict_list(pdata.get("Database"))
    scr = _main_screening_entry(pdata, main_path)
    if not db or str(scr.get("Screening_Category") or "Included").strip().lower() in ("out of scope", "review", "duplicate"):
        return pdata
    pdata["Database"] = db
    pdata["Evidence"] = [normalize_evidence_entry(e) for e in _as_dict_list(pdata.get("Evidence"))]
    for i, rec in enumerate(db, 1):
        if is_missing_val(rec.get("Record_ID")):
            rec["Record_ID"] = f"R{i:03d}"
    issues: List[Dict[str, Any]] = []
    stats: Dict[str, Any] = {"second_model": second_label, "compared": 0, "agreed": 0, "second_records": 0}

    if call_second is not None and not _stop_new_work():
        saved_model = _TS.last_used_model
        try:
            second = second_model_records(db, call_second)
        finally:
            _TS.last_used_model = saved_model
        stats["second_records"] = len(second)
        for rec in db:
            rb = second.get(_record_label(rec))
            if rb is None:
                continue
            rb = apply_schema_keys(rb) if SCHEMA_MODE else rb
            ra_keys = {header_for(k): k for k in rec}
            for col_h in dict.fromkeys(list(ra_keys) + [header_for(k) for k in rb]):
                key = ra_keys.get(col_h, col_h)
                a = rec.get(key, "NaN")
                b = rb.get(col_h, rb.get(key, "NaN"))
                if not _comparable(key, a, b) or (is_missing_val(a) and is_missing_val(b)):
                    continue
                stats["compared"] += 1
                if values_agree(key, a, b):
                    stats["agreed"] += 1
                else:
                    issues.append(new_issue("DUAL_DISAGREEMENT", rec, key, a, f"{second_label or 'the second model'} extracted a different value", value_b=b))
        if stats["compared"]:
            _log_ok(f"Double extraction: {stats['agreed']}/{stats['compared']} values agree "
                    f"({100.0 * stats['agreed'] / stats['compared']:.1f}%) · {len(second)}/{len(db)} record(s) compared")

    texts: Optional[ArticleTexts] = None
    try:
        texts = ArticleTexts(main_path, supps)
    except Exception:
        texts = None
    by_id = {str(r.get("Record_ID")).strip(): r for r in db}
    if texts is not None:
        for ev in pdata["Evidence"]:
            rec = by_id.get(str(ev.get("Record_ID", "")).strip())
            col = str(ev.get("Column_Name") or "").strip()
            if rec is None or not col:
                continue
            key = col if col in rec else next((k for k in rec if header_for(k) == header_for(col)), col)
            val = rec.get(key)
            if is_missing_val(val) or str(key).lower() in AI_CHECK_SKIP_KEYS:
                continue
            try:
                chk, detail = texts.check(ev, val)
            except Exception:
                continue
            if chk in UNVERIFIED_CHECKS:
                issues.append(new_issue("NOT_VERIFIED", rec, key, val, f"{chk}: {detail}"))
    for rec in db:
        for key, val in list(rec.items()):
            msg = check_value_rules(key, val)
            if msg:
                issues.append(new_issue("RULE_VIOLATION", rec, key, val, msg))

    issues = merge_issues(issues)
    issues.sort(key=lambda i: ISSUE_PRIORITY.get(i["type"], 9))
    for n, iss in enumerate(issues, 1):
        iss["id"] = f"I-{n:02d}"
    to_review = issues[:MAX_REVIEW_ISSUES]
    for iss in issues[MAX_REVIEW_ISSUES:]:
        iss["decision"] = "NOT_REVIEWED (limit)"
    if to_review and REVIEW_AFTER_EXTRACTION and not _stop_new_work():
        _log_step("AI review", f"{len(to_review)} flagged value(s) · one request")
        res = call_ai(build_review_instruction(to_review), "review")
        if isinstance(res, dict):
            apply_review(pdata, to_review, res, texts)
            counts: Dict[str, int] = {}
            for iss in to_review:
                counts[iss["decision"]] = counts.get(iss["decision"], 0) + 1
            _log_ok("AI review: " + ", ".join(f"{v} {k.lower().replace('_', ' ')}" for k, v in counts.items()))
        else:
            _log_warn("AI review did not answer", "The flagged values stay in Review_Flags for a person to check.")
    elif to_review:
        _log_ok(f"AI checks: {len(to_review)} value(s) flagged for review (AI review is off)")

    pdata["_ai_checks"] = [{
        "Record_ID": str(i["rec"].get("Record_ID", "")), "Column_Name": header_for(i["col"]), "Check": i["type"],
        "Detail": i["detail"][:500], "Value_Before": i["value"], "Second_Model_Value": i["value_b"],
        "AI_Decision": i["decision"], "Final_Value": i["final"], "AI_Justification": i["why"] or "NaN",
    } for i in issues]
    stats["issues"] = len(issues)
    stats["changed"] = sum(1 for i in issues if i["decision"] in ("CORRECTED", "SET_NAN"))
    stats["reviewed"] = sum(1 for i in issues if i["decision"] in ("CORRECTED", "SET_NAN", "CONFIRMED"))
    pdata["_ai_check_stats"] = stats
    return pdata


def write_ai_checks(wb: openpyxl.Workbook, article_id: str, rows: Any, id_map: Dict[str, str]) -> None:
    if not isinstance(rows, list) or not rows:
        return
    if "AI_Checks" not in wb.sheetnames:
        wb.create_sheet("AI_Checks").append(HEADERS_AI_CHECKS)
    ws = wb["AI_Checks"]
    n = ws.max_row
    for row in rows:
        if not isinstance(row, dict):
            continue
        row = dict(row, Article_ID=article_id, Check_ID=f"CHK-{n:04d}")
        rid = str(row.get("Record_ID", "")).strip()
        row["Record_ID"] = id_map.get(rid, rid)
        n += 1
        ws.append([sanitize_spreadsheet_cell(row.get(h)) if not is_missing_val(row.get(h)) else "NaN" for h in HEADERS_AI_CHECKS])


def main():
    signal.signal(signal.SIGINT, _handle_pause_signal)
    signal.signal(signal.SIGTERM, _handle_pause_signal)
    if os.environ.get("ALDET_PAUSE_FILE"):
        threading.Thread(target=_watch_pause_file, args=(os.environ["ALDET_PAUSE_FILE"],), daemon=True).start()

    parser = argparse.ArgumentParser(description="Automated Academic Data Extractor (Multi-Provider AI + 6-Sheet Excel)")
    parser.add_argument("--provider", type=str, default=DEFAULT_PROVIDER, choices=SUPPORTED_PROVIDERS)
    parser.add_argument("--base-url", type=str, default=DEFAULT_BASE_URL)
    parser.add_argument("--input-dir", type=str, default=DEFAULT_INPUT_DIR)
    parser.add_argument("--output", type=str, default=EXCEL_OUTPUT)
    parser.add_argument("--state-file", type=str, default=STATE_FILE)
    parser.add_argument("--failed-file", type=str, default=FAILED_FILE)
    parser.add_argument("--reset-state", action="store_true")
    parser.add_argument("--max-articles", type=int, default=0)
    parser.add_argument("--retry-failed-only", action="store_true")
    parser.add_argument("--start-at", type=str, default=None)
    parser.add_argument("--stop-at", type=str, default=None)
    parser.add_argument("--model", type=str, default=DEFAULT_MODEL)
    parser.add_argument("--fallback-models", type=str, default=",".join(DEFAULT_FALLBACK_MODELS))
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE)
    parser.add_argument("--max-batch-mb", type=float, default=MAX_BATCH_SIZE_MB)
    parser.add_argument("--max-batch-tokens", type=int, default=MAX_BATCH_EST_TOKENS)
    parser.add_argument("--timeout-sec", type=int, default=HTTP_TIMEOUT_MS // 1000)
    parser.add_argument("--daily-limit", type=int, default=FREE_TIER_DAILY_LIMIT)
    parser.add_argument("--rpm", type=int, default=FREE_TIER_RPM)
    parser.add_argument("--tpm", type=int, default=FREE_TIER_TPM)
    parser.add_argument("--workers", type=int, default=0, help="Articles extracted at the same time (0 = automatic)")
    parser.add_argument("--audit-sample", action="store_true")
    parser.add_argument("--audit-percent", type=int, default=AUDIT_SAMPLE_PERCENT)
    parser.add_argument("--audit-seed", type=int, default=42)
    parser.add_argument("--single-file", type=str, default=None)
    parser.add_argument("--trim-references", dest="trim_references", action="store_true", default=True)
    parser.add_argument("--no-trim-references", dest="trim_references", action="store_false")
    parser.add_argument("--on-duplicate", choices=["skip", "replace", "version"], default="skip",
                        help="Article already in the spreadsheet: skip it, replace its rows, or keep both")
    parser.add_argument("--no-article-cache", dest="article_cache", action="store_false", default=True,
                        help="Ask the AI again even for articles this project has already read with this prompt")
    parser.add_argument("--plan-model", type=str, default="",
                        help="Model for the record list and the completeness check (default: --model)")
    parser.add_argument("--plan-rpm", type=int, default=0)
    parser.add_argument("--plan-tpm", type=int, default=0)
    parser.add_argument("--plan-daily-limit", type=int, default=0)
    parser.add_argument("--wait-for-quota", action="store_true",
                        help="When the daily quota runs out, wait for the reset and go on with the same model")
    parser.add_argument("--redo-weak", action="store_true",
                        help="Extract again only the articles the Quality_Report marks as incomplete or poorly verified")
    parser.add_argument("--review", dest="review", action="store_true", default=True,
                        help="One extra request per article, only when a check failed: the AI re-reads and decides the flagged values")
    parser.add_argument("--no-review", dest="review", action="store_false")
    parser.add_argument("--second-model", type=str, default="",
                        help="Double extraction: a second model extracts the same records on its own quota and the answers are compared")
    parser.add_argument("--second-rpm", type=int, default=0)
    parser.add_argument("--second-daily-limit", type=int, default=0)
    parser.add_argument("--no-structured-output", dest="structured_output", action="store_false", default=True,
                        help="Do not send the response JSON Schema to the provider (plain JSON mode)")
    args = parser.parse_args()

    global TRIM_PDF_REFERENCES, USE_ARTICLE_CACHE, ON_DUPLICATE, WAIT_FOR_QUOTA, RUN_STOP_AT
    global REVIEW_AFTER_EXTRACTION, STRUCTURED_OUTPUT
    REVIEW_AFTER_EXTRACTION = bool(args.review)
    STRUCTURED_OUTPUT = bool(args.structured_output)
    ON_DUPLICATE = "replace" if args.redo_weak else args.on_duplicate
    WAIT_FOR_QUOTA = bool(args.wait_for_quota)
    TRIM_PDF_REFERENCES = bool(args.trim_references)
    USE_ARTICLE_CACHE = bool(args.article_cache)

    if args.audit_sample:
        sample_human_verification(excel_path=args.output, seed=args.audit_seed, percent=args.audit_percent)
        return

    if args.reset_state and os.path.exists(args.state_file):
        # A new spreadsheet starts with no article done, but the requests already sent today
        # still count against the provider's daily quota: keep that count.
        kept: Dict[str, Any] = {}
        try:
            with open(args.state_file, "r", encoding="utf-8") as f:
                old = json.load(f)
            if old.get("date") == datetime.date.today().isoformat():
                kept = {k: old.get(k, 0) for k in ("date", "requests_today", "tokens_today")}
        except Exception:
            pass
        os.remove(args.state_file)
        if kept:
            with open(args.state_file, "w", encoding="utf-8") as f:
                json.dump({**kept, "processed_files": {}}, f, indent=2)
        print(f"[Reset] Started a new state file for '{args.state_file}' (today's request count kept).")

    if args.base_url and not validate_http_url(args.base_url):
        print("ERROR: --base-url must be a valid http:// or https:// URL.")
        sys.exit(1)

    env_key_name = PROVIDER_ENV_KEYS.get(args.provider, "GEMINI_API_KEY")
    api_key = os.environ.get(env_key_name)
    if not api_key and args.provider == "custom" and any(h in (args.base_url or "").lower() for h in ("localhost", "127.0.0.1")):
        api_key = "local-no-key"
    if not api_key:
        print(f"ERROR: {env_key_name} not found. Add it in ALDET's AI & API Key step.")
        sys.exit(1)

    start_dt = parse_schedule_time(args.start_at) if args.start_at else None
    stop_dt = parse_schedule_time(args.stop_at, reference=start_dt or datetime.datetime.now()) if args.stop_at else None
    RUN_STOP_AT = stop_dt
    if start_dt and not wait_until_start_time(start_dt):
        return

    gemini_client = None
    if args.provider == "gemini":
        try:
            from google import genai as _genai
            from google.genai import types as _types
            from google.genai.errors import APIError as _APIError
            globals()["genai"] = _genai
            globals()["types"] = _types
            globals()["APIError"] = _APIError
        except ImportError:
            print("ERROR: Package 'google-genai' not found. Install it with: pip install google-genai")
            sys.exit(1)
        gemini_client = genai.Client(api_key=api_key, http_options=types.HttpOptions(timeout=max(60, args.timeout_sec) * 1000))

    rate_limiter = RateLimiter(rpm=args.rpm, tpm=args.tpm, daily_limit=args.daily_limit, state_file=args.state_file)
    excel_manager = ExcelManager(args.output)
    system_prompt = EMBEDDED_OPERATIONAL_PROMPT
    fallback_list = [m.strip() for m in (args.fallback_models or "").split(",") if m.strip()]
    if WAIT_FOR_QUOTA:
        fallback_list = []  # same model every day: no backup model
    ACTIVE_FALLBACK_MODELS[:] = fallback_list
    plan_model = (args.plan_model or "").strip()
    plan_limiter: Optional[RateLimiter] = None
    if plan_model and plan_model != args.model:
        # Separate daily quota per model: the record-list model gets its own counters.
        plan_limiter = RateLimiter(rpm=args.plan_rpm or args.rpm, tpm=args.plan_tpm or args.tpm,
                                   daily_limit=args.plan_daily_limit or args.daily_limit,
                                   state_file=str(Path(args.state_file).with_suffix("")) + ".plan_model.json")
    else:
        plan_model = ""
    second_model = (args.second_model or "").strip()
    second_limiter: Optional[RateLimiter] = None
    if second_model and second_model != args.model:
        # Its own daily counters: the double extraction never uses the main model's quota.
        second_limiter = RateLimiter(rpm=args.second_rpm or args.rpm, tpm=args.tpm,
                                     daily_limit=args.second_daily_limit or args.daily_limit,
                                     state_file=str(Path(args.state_file).with_suffix("")) + ".second_model.json")
    else:
        second_model = ""

    input_dir = Path(args.input_dir)
    if not args.single_file:
        if not input_dir.exists():
            input_dir.mkdir(parents=True, exist_ok=True)
            print(f"[Notice] Created missing input directory '{args.input_dir}/'.")
            print(f"Please place your articles and supplementary files in '{args.input_dir}/' and run again.")
            return
        main_papers, main_to_supps = catalog_input_files(input_dir)
        if not main_papers:
            print(f"[Notice] No supported article files found in '{args.input_dir}/'.")
            print(f"Please place your articles and supplementary files in '{args.input_dir}/' and run again.")
            return
    else:
        sp = Path(args.single_file)
        if not sp.exists():
            print(f"ERROR: Single file '{args.single_file}' not found.")
            sys.exit(1)
        main_papers = [sp]
        main_to_supps = {sp.name: []}

    failed_map = load_failed_log(args.failed_file)
    pending_papers, already_done = [], 0
    weak: Dict[str, str] = {}
    if args.redo_weak:
        weak = weak_articles_in_report(excel_manager.excel_path)
        if not weak:
            print("[Notice] The Quality_Report of this spreadsheet marks no article as incomplete or poorly verified: nothing to extract again.")
            return
        USE_ARTICLE_CACHE = False  # the saved extraction is the weak one
        print(f"[Notice] Extracting again {len(weak)} article(s) marked in the Quality_Report (their rows are replaced):")
        for fn_w, why in sorted(weak.items()):
            print(f"    - {fn_w}: {why}")
    for mp in main_papers:
        if args.redo_weak:
            if mp.name in weak:
                pending_papers.append(mp)
            else:
                already_done += 1
        elif mp.name in rate_limiter.state["processed_files"]:
            already_done += 1
        elif args.retry_failed_only and mp.name not in failed_map:
            continue
        else:
            pending_papers.append(mp)
    if ON_DUPLICATE == "skip" and pending_papers and excel_manager.excel_path.exists():
        # Same file already written to this spreadsheet: skip it before any AI request.
        try:
            _wb_chk = openpyxl.load_workbook(excel_manager.excel_path, read_only=True)
            try:
                in_sheet = existing_article_files(_wb_chk)
            finally:
                _wb_chk.close()
        except Exception:
            in_sheet = {}
        skipped_dup = [mp for mp in pending_papers if mp.name in in_sheet]
        if skipped_dup:
            pending_papers = [mp for mp in pending_papers if mp.name not in in_sheet]
            for mp in skipped_dup:
                rate_limiter.mark_processed(mp.name)
            already_done += len(skipped_dup)
            print(f"[Notice] {len(skipped_dup)} article(s) already in this spreadsheet were skipped "
                  f"(choose Replace or Keep both to extract them again).")
    if args.max_articles and args.max_articles > 0:
        pending_papers = pending_papers[:args.max_articles]

    # Articles this project already read with this same prompt (in any earlier run, for any
    # spreadsheet) come from the article cache: no AI request, no tokens.
    cached_hits: List[Tuple[Path, List[Path], Dict[str, Any], str]] = []
    if USE_ARTICLE_CACHE:
        still_pending = []
        for mp in pending_papers:
            supps_mp = list(main_to_supps.get(mp.name, []))
            hit = load_cached_article(mp, supps_mp, system_prompt)
            if hit:
                cached_hits.append((mp, supps_mp, hit[0], hit[1]))
            else:
                still_pending.append(mp)
        pending_papers = still_pending

    batches = build_smart_batches(pending_papers, main_to_supps, len(system_prompt), max(1, args.batch_size), args.max_batch_mb, args.max_batch_tokens)

    _banner(
        "ALDET  ·  DATA EXTRACTION RUNNING",
        "Press Ctrl+C anytime to pause safely · progress saved per article",
        badge=args.provider.upper(),
    )
    print()
    print(f"    {_dim('AI Engine   ')} {_bold(args.provider.upper())} {_dim('→')} {_brand(args.model)}   {_dim('(Fallback: ' + (', '.join(fallback_list) if fallback_list else 'Disabled') + ')')}")
    if plan_model:
        print(f"    {_dim('Record list ')} {_brand(plan_model)}  {_dim('(record list and completeness check; ' + args.model + ' fills the values and Evidence)')}")
    if second_model:
        print(f"    {_dim('Double check')} {_brand(second_model)}  {_dim('(extracts the same records; differences go to the AI review)')}")
    print(f"    {_dim('AI checks   ')} {_bold('value rules' + (' + AI review of flagged values' if REVIEW_AFTER_EXTRACTION else ''))}"
          f"  {_dim('· structured output ' + ('on' if STRUCTURED_OUTPUT else 'off'))}")
    if WAIT_FOR_QUOTA:
        print(f"    {_dim('Quota       ')} {_bold('waits for the daily reset and continues')}  {_dim('(same model, no backup model)')}")
    print(f"    {_dim('Queue       ')} {_ok(f'{already_done} done')}  {_dim('·')}  {_bold(f'{len(pending_papers)} queued')}  {_dim(f'({len(batches)} batch(es))')}"
          + (f"  {_dim('·')}  {_ok(f'{len(cached_hits)} already read (cache)')}" if cached_hits else ""))
    print(f"    {_dim('Output      ')} {args.output}  {_dim('(+ .csv copy)')}")
    workers = int(args.workers or 0)
    if workers <= 0:
        workers = min(AUTO_PARALLEL_CAP, max(1, int(args.rpm) // 3))
    workers = max(1, min(MAX_PARALLEL_ARTICLES, workers, len(batches) or 1))
    if workers > 1:
        print(f"    {_dim('Parallel    ')} {_bold(f'{workers} articles at a time')}  {_dim(f'(within {args.rpm} requests/min · lines tagged [#batch])')}")
    print()
    print(_divider())

    processed_count = 0
    failed_session: List[Tuple[str, str]] = []
    batches_completed = 0
    session_start_t = time.time()
    skipped_for_retry: List[Tuple[Path, List[Path]]] = []
    total_session_articles = len(pending_papers)
    total_batches = len(batches)
    target_total = (already_done + total_session_articles + len(cached_hits)) if (args.max_articles and args.max_articles > 0) else len(main_papers)
    stop_reason = "completed"

    if cached_hits:
        print()
        _log_step("Article cache", f"{len(cached_hits)} article(s) already read by this project with this prompt: reusing them (no AI request)")
        for mp, supps_mp, pdata, model_c in cached_hits:
            excel_manager.append_data(pdata, mp, supps_mp, model_used=(model_c or f"{args.provider} / {args.model}") + " (cache)")
            rate_limiter.mark_processed(mp.name)
            clear_failed_file(args.failed_file, mp.name)
            already_done += 1
        _log_ok(f"{len(cached_hits)} article(s) written from the cache · {already_done}/{target_total} articles saved")
        print(_divider())

    def _overall_progress_line(done_batches: int) -> str:
        bar = render_progress_bar(already_done + processed_count, target_total)
        rem = max(0, total_session_articles - processed_count)
        if rem == 0:
            eta_label = _ok("Done!")
        elif processed_count > 0:
            avg_s = (time.time() - session_start_t) / float(processed_count)
            eta_label = _dim(f"ETA: {format_eta(avg_s * rem)}")
        else:
            eta_label = _dim("ETA: calculating...")
        return f"{bar}  {_dim(f'· Batches {done_batches}/{total_batches} ·')}  {eta_label}"

    def _ai_for(main_path: Path, supps: List[Path]) -> Any:
        return lambda extra, schema="plan": process_batch(
            args.provider, api_key, gemini_client, args.model, [(main_path, supps)], system_prompt, rate_limiter,
            args.base_url, args.timeout_sec, fallback_list, extra_instruction=extra, schema_key=schema)

    def _plan_ai_for(main_path: Path, supps: List[Path]) -> Any:
        """Record list and completeness check: the --plan-model when set, else the extraction model.
        If the plan model fails or its quota is used up (and the run does not wait), the extraction model answers."""
        main_ai = _ai_for(main_path, supps)
        if not plan_model or plan_limiter is None:
            return main_ai

        def _call(extra: str, schema: str = "plan") -> Any:
            if not _stop_new_work() and (plan_limiter.can_make_request() or WAIT_FOR_QUOTA):
                res = process_batch(args.provider, api_key, gemini_client, plan_model, [(main_path, supps)], system_prompt,
                                    plan_limiter, args.base_url, args.timeout_sec, [], extra_instruction=extra, schema_key=schema)
                if res is not None:
                    _TS.plan_model_used = plan_model
                    return res
                if _stop_new_work():
                    return None
                _log_warn(f"Record-list model '{plan_model}' did not answer", f"Using {args.model} for this step.")
            return main_ai(extra, schema)
        return _call

    def _second_ai_for(main_path: Path, supps: List[Path]) -> Any:
        """The --second-model, on its own quota; None when there is none. When its quota is used up, the
        double extraction is skipped (it never stops or delays the run)."""
        if not second_model or second_limiter is None:
            return None

        def _call(extra: str, schema: str = "records") -> Any:
            if _stop_new_work() or not second_limiter.can_make_request():
                return None
            return process_batch(args.provider, api_key, gemini_client, second_model, [(main_path, supps)], system_prompt,
                                 second_limiter, args.base_url, args.timeout_sec, [], extra_instruction=extra,
                                 schema_key=schema, stop_run_when_exhausted=False)
        return _call

    def _checked(pdata: Dict[str, Any], main_path: Path, supps: List[Path]) -> Dict[str, Any]:
        try:
            return run_ai_checks(pdata, main_path, supps, _ai_for(main_path, supps), _second_ai_for(main_path, supps), second_model)
        except Exception as chk_err:  # the checks help a review: never lose an article over them
            _log_warn("AI checks skipped for this article", str(chk_err)[:160])
            return pdata

    def _model_label() -> str:
        used = _TS.last_used_model or f"{args.provider} / {args.model}"
        if getattr(_TS, "plan_model_used", ""):
            used += f" (record list: {_TS.plan_model_used})"
        return used

    def _run_batch(b_idx: int, batch: List[Tuple[Path, List[Path]]]) -> Tuple[Optional[List[Tuple[Path, List[Path], Optional[Dict[str, Any]]]]], str, str]:
        """Worker thread: asks the AI for one batch and completes its records. Returns
        (papers, failure reason, model used); the main thread writes Excel and the state."""
        _TS.tag = _dim(f"[#{b_idx}]") if workers > 1 else ""
        _TS.last_api_error = ""
        _TS.last_used_model = ""
        _TS.finishing = not PAUSE_REQUESTED
        _TS.req_count, _TS.tok_count = 0, 0
        _TS.plan_model_used = ""
        try:
            if ENUMERATE_FIRST and len(batch) == 1:
                batch_ext = _plan_ai_for(*batch[0])(PLAN_INSTRUCTION)
            else:
                batch_ext = process_batch(args.provider, api_key, gemini_client, args.model, batch, system_prompt, rate_limiter, args.base_url, args.timeout_sec, fallback_list)
            if not batch_ext:
                return None, _TS.last_api_error or "AI provider returned an empty or failed response", ""
            per_paper = split_batch_extraction_by_paper(batch_ext, batch)
            papers: List[Tuple[Path, List[Path], Optional[Dict[str, Any]]]] = []
            for main_path, supps in batch:
                pdata = per_paper.get(main_path.name, {})
                if not pdata.get("Screening") and not pdata.get("Database") and len(batch) > 1:
                    papers.append((main_path, supps, None))  # retried on its own later
                    continue
                done_pdata = complete_missing_records(pdata, main_path, _ai_for(main_path, supps), _plan_ai_for(main_path, supps))
                done_pdata = _checked(done_pdata, main_path, supps)
                done_pdata["_cost"] = {"requests": _TS.req_count, "tokens": _TS.tok_count}
                papers.append((main_path, supps, done_pdata))
            return papers, "", _model_label()
        finally:
            release_uploads(gemini_client, [fp for m, sp in batch for fp in [m] + list(sp)])
            _TS.tag = ""
            _TS.finishing = False

    batch_queue = list(enumerate(batches, 1))
    batch_queue.reverse()  # pop() takes the next batch
    stop_announced = False
    in_flight: Dict[Any, Tuple[int, List[Tuple[Path, List[Path]]]]] = {}
    pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="aldet-article")
    try:
        while True:
            if PAUSE_REQUESTED and stop_reason == "completed":
                stop_reason = "paused"
            while len(in_flight) < workers and stop_reason == "completed":
                if PAUSE_REQUESTED:
                    stop_reason = "paused"
                    break
                if stop_dt and datetime.datetime.now() >= stop_dt:
                    stop_reason = "scheduled_stop"
                    break
                if not batch_queue:
                    break
                if not rate_limiter.can_make_request():
                    if WAIT_FOR_QUOTA:
                        if in_flight:
                            break  # the articles in progress wait for the reset themselves
                        if wait_for_quota_reset(rate_limiter, args.provider):
                            continue
                        stop_reason = "paused" if PAUSE_REQUESTED else "daily_limit"
                        break
                    stop_reason = "daily_limit"
                    break
                b_idx, batch = batch_queue.pop()
                print()
                print(f"  {_bold(f'BATCH {b_idx}/{total_batches}')}   {_overall_progress_line(batches_completed)}")
                for p_idx, (m_path, s_paths) in enumerate(batch, 1):
                    s_list = ", ".join(sanitize_filename_for_upload(s.name) for s in s_paths) if s_paths else "None"
                    print(f"    {_dim(f'Article {p_idx}:')} {_bold(sanitize_filename_for_upload(m_path.name))}   {_dim(f'(Supplements: {s_list})')}")
                print()
                in_flight[pool.submit(_run_batch, b_idx, batch)] = (b_idx, batch)
            if stop_reason != "completed" and in_flight and not stop_announced:
                stop_announced = True
                _log_warn(
                    f"PAUSING — finishing {len(in_flight)} article(s) in progress",
                    "Each one is saved to Excel as soon as it finishes; then the extraction stops.",
                )
            if not in_flight:
                break
            # Short timeout: keeps Ctrl+C / the Pause button responsive while workers run.
            finished, _ = wait(list(in_flight), timeout=0.5, return_when=FIRST_COMPLETED)
            for fut in finished:
                b_idx, batch = in_flight.pop(fut)
                try:
                    papers, reason, model_used = fut.result()
                except Exception as e:
                    cat, detail = describe_api_error(e)
                    _log_err(f"Unexpected Batch Error ({cat})", detail)
                    if len(batch) > 1:
                        _log_warn("Recovering batch", "Queued these articles for individual retry.")
                        skipped_for_retry.extend(batch)
                    else:
                        fn0 = batch[0][0].name
                        record_failed_file(args.failed_file, fn0, f"{cat}: {detail}")
                        failed_session.append((fn0, f"{cat}: {detail}"))
                    continue
                if papers is None:
                    if _stop_new_work() or not rate_limiter.can_make_request():
                        continue  # stopped, not failed: the articles stay queued for the next run
                    if len(batch) > 1:
                        _log_warn(f"Batch {b_idx} did not complete ({reason[:120]})", "Queued these articles to be retried individually at the end of the run.")
                        skipped_for_retry.extend(batch)
                    else:
                        fn0 = batch[0][0].name
                        record_failed_file(args.failed_file, fn0, reason)
                        failed_session.append((fn0, reason))
                        _log_err(f"Failed: '{sanitize_filename_for_upload(fn0)}'", reason + (" (ALDET tries it again at the end of the run)" if is_retryable_failure(reason) else ""))
                    continue
                for main_path, supps, pdata in papers:
                    fn = main_path.name
                    if pdata is None:
                        _log_warn(f"No data returned for '{sanitize_filename_for_upload(fn)}' in batch", "Queued for an individual retry.")
                        skipped_for_retry.append((main_path, supps))
                        continue
                    _log_step("Step 3/3 · Saving", f"Writing '{sanitize_filename_for_upload(fn)}' to Excel & CSV...")
                    save_cached_article(main_path, supps, system_prompt, json.loads(json.dumps(pdata, default=str)), model_used or f"{args.provider} / {args.model}")
                    excel_manager.append_data(pdata, main_path, supps, model_used=model_used or f"{args.provider} / {args.model}")
                    rate_limiter.mark_processed(fn)
                    clear_failed_file(args.failed_file, fn)
                    processed_count += 1
                    n_rec = len(pdata.get("Database", []))
                    _log_ok(f"Saved '{sanitize_filename_for_upload(fn)}' — {_bold(f'{n_rec} record(s)')} written · {already_done + processed_count}/{target_total} articles saved")
                batches_completed += 1
                print(f"  {_dim(f'Batch {b_idx}/{total_batches} finished')}  {_overall_progress_line(batches_completed)}")
                print(_divider())
    finally:
        pool.shutdown(wait=True)

    def _extract_one_again(main_path: Path, supps: List[Path]) -> bool:
        """Main thread: one more full attempt at one article. Saves it and returns True on success."""
        fn = main_path.name
        _TS.last_api_error = ""
        _TS.finishing = True
        try:
            try:
                _TS.req_count, _TS.tok_count = 0, 0
                _TS.plan_model_used = ""
                single_ext = _plan_ai_for(main_path, supps)(PLAN_INSTRUCTION if ENUMERATE_FIRST else "")
                if single_ext:
                    single_ext = complete_missing_records(single_ext, main_path, _ai_for(main_path, supps), _plan_ai_for(main_path, supps))
                    single_ext = _checked(single_ext, main_path, supps)
                    single_ext["_cost"] = {"requests": _TS.req_count, "tokens": _TS.tok_count}
            finally:
                _TS.finishing = False
                release_uploads(gemini_client, [main_path] + list(supps))
        except Exception as e:
            cat, detail = describe_api_error(e)
            _TS.last_api_error = f"{cat}: {detail}"
            single_ext = None
        if not single_ext:
            return False
        _log_step("Step 3/3 · Saving", f"Writing '{sanitize_filename_for_upload(fn)}' to Excel & CSV...")
        save_cached_article(main_path, supps, system_prompt, json.loads(json.dumps(single_ext, default=str)), _model_label())
        excel_manager.append_data(single_ext, main_path, supps, model_used=_model_label())
        rate_limiter.mark_processed(fn)
        clear_failed_file(args.failed_file, fn)
        n_rec = len(single_ext.get("Database", []))
        _log_ok(f"Recovered '{sanitize_filename_for_upload(fn)}' — {_bold(f'{n_rec} record(s)')} saved · {already_done + processed_count + 1}/{target_total} articles saved")
        return True

    def _retry_wait(seconds: int) -> bool:
        """Waits before a retry round; False if the run must stop instead (pause, stop time)."""
        end_t = time.time() + seconds
        while time.time() < end_t:
            if PAUSE_REQUESTED or (stop_dt and datetime.datetime.now() >= stop_dt):
                return False
            time.sleep(0.5)
        return True

    # Retry phase: articles split out of multi-article batches, then every article that failed for a
    # temporary reason, in up to len(AUTO_RETRY_WAITS_SEC) rounds with a growing pause before each.
    paths_by_name = {m.name: (m, list(sp)) for b in batches for m, sp in b}
    retry_queue: List[str] = []
    for m, _sp in skipped_for_retry:
        if m.name not in retry_queue:
            retry_queue.append(m.name)
    final_failures: Dict[str, str] = {}
    for fn, reason in failed_session:
        if is_retryable_failure(reason) and fn in paths_by_name:
            if fn not in retry_queue:
                retry_queue.append(fn)
        else:
            final_failures[fn] = reason
    no_wait_first = {m.name for m, _sp in skipped_for_retry}
    round_no = 0
    while retry_queue and stop_reason == "completed" and not PAUSE_REQUESTED and round_no < len(AUTO_RETRY_WAITS_SEC):
        wait_s = 0 if round_no == 0 and set(retry_queue) <= no_wait_first else AUTO_RETRY_WAITS_SEC[round_no]
        round_no += 1
        print()
        print(f"  {_bold(f'RETRYING {len(retry_queue)} FAILED ARTICLE(S)')}  {_dim(f'· automatic round {round_no}/{len(AUTO_RETRY_WAITS_SEC)}')}")
        print(_divider())
        if wait_s:
            _log_warn(f"Waiting {wait_s}s before trying again", "Gives the AI server time to recover. Pausing now keeps everything already saved.")
            if not _retry_wait(wait_s):
                stop_reason = "paused" if PAUSE_REQUESTED else "scheduled_stop"
                break
        still_failing: List[str] = []
        for idx, fn in enumerate(retry_queue):
            if PAUSE_REQUESTED:
                stop_reason = "paused"
            elif stop_dt and datetime.datetime.now() >= stop_dt:
                stop_reason = "scheduled_stop"
            elif not rate_limiter.can_make_request():
                stop_reason = "daily_limit"
            if stop_reason != "completed":
                still_failing.extend(retry_queue[idx:])
                break
            if fn in rate_limiter.state["processed_files"]:
                continue
            main_path, supps = paths_by_name[fn]
            print(f"\n    {_dim(f'Trying again ({idx + 1}/{len(retry_queue)}):')} {_bold(sanitize_filename_for_upload(fn))}")
            if _extract_one_again(main_path, supps):
                processed_count += 1
                continue
            reason = _TS.last_api_error or "The AI returned no data"
            record_failed_file(args.failed_file, fn, reason)
            if is_retryable_failure(reason):
                _log_err(f"Still failing: '{sanitize_filename_for_upload(fn)}'", reason)
                still_failing.append(fn)
                final_failures[fn] = reason
            else:
                _log_err(f"Failed: '{sanitize_filename_for_upload(fn)}' — not retried again", reason)
                final_failures[fn] = reason
        for fn in retry_queue:
            if fn in rate_limiter.state["processed_files"]:
                final_failures.pop(fn, None)
        retry_queue = still_failing
    for fn in retry_queue:
        if fn not in rate_limiter.state["processed_files"] and fn not in final_failures:
            final_failures[fn] = next((r for f, r in failed_session if f == fn), "Not retried (run stopped)")
    failed_session = [(fn, r) for fn, r in final_failures.items() if fn not in rate_limiter.state["processed_files"]]

    remaining_total = sum(1 for m in main_papers if m.name not in rate_limiter.state["processed_files"])
    stopped_early = PAUSE_REQUESTED or (stop_dt and datetime.datetime.now() >= stop_dt) or stop_reason in ("paused", "scheduled_stop", "daily_limit")
    if stop_reason == "completed" and failed_session:
        stop_reason = "errors"
    all_completed = (len(main_papers) > 0 and remaining_total == 0 and not stopped_early)
    pilot_completed = (bool(args.max_articles and args.max_articles > 0) and processed_count >= len(pending_papers) and (processed_count + len(cached_hits)) > 0 and not stopped_early)

    elapsed_total = time.time() - session_start_t
    e_mins, e_secs = divmod(int(elapsed_total), 60)
    e_hrs, e_mins = divmod(e_mins, 60)
    elapsed_str = f"{e_hrs}h {e_mins:02d}m {e_secs:02d}s" if e_hrs else (f"{e_mins}m {e_secs:02d}s" if e_mins else f"{e_secs}s")

    status_titles = {
        "completed": ("EXTRACTION SESSION COMPLETE", "Every queued article was extracted and saved", "DONE"),
        "errors": (
            "EXTRACTION FINISHED WITH ERRORS",
            f"{len(failed_session)} article(s) not extracted · Start Extraction tries them again",
            "ERRORS",
        ),
        "paused": ("EXTRACTION PAUSED SAFELY", "Every finished article is saved — click Start Extraction to resume", "PAUSED"),
        "scheduled_stop": ("SCHEDULED STOP TIME REACHED", "Every finished article is saved — click Start Extraction to resume", "SCHEDULED"),
        "daily_limit": ("DAILY API LIMIT REACHED", "Every finished article is saved — resume tomorrow, or change model/plan in AI & API Key", "QUOTA"),
    }
    st_title, st_sub, st_badge = status_titles.get(stop_reason, status_titles["completed"])
    _banner(st_title, st_sub, badge=st_badge)
    print()
    print(f"    {_dim('Progress    ')} {render_progress_bar(len(main_papers) - remaining_total, len(main_papers))}")
    print(f"    {_dim('This Run    ')} {_ok(f'{processed_count} extracted')}{_ok(f' + {len(cached_hits)} from cache') if cached_hits else ''}  {_dim('·')}  {_err(f'{len(failed_session)} failed') if failed_session else _dim('0 failed')}  {_dim('·')}  {_dim(f'{remaining_total} remaining')}  {_dim(f'· Elapsed {elapsed_str}')}")
    print(f"    {_dim('Output      ')} {args.output}  {_dim('(+ .csv copy)')}")
    if stop_reason != "completed" and remaining_total:
        print(f"    {_dim('Resume      ')} {_bold(f'{len(main_papers) - remaining_total}/{len(main_papers)} articles saved')}  {_dim(f'· the next run continues with the {remaining_total} remaining')}")

    if failed_session:
        print()
        tried = f" after {round_no} automatic retry round(s)" if round_no else ""
        print(f"    {_err(f'NOT EXTRACTED — {len(failed_session)} article(s) failed{tried}:')}")
        for f_name, f_reason in failed_session[:10]:
            print(f"      {_err('✗')} {_bold(sanitize_filename_for_upload(f_name))}")
            print(f"        {_dim(f_reason[:140])}")
        if len(failed_session) > 10:
            print(f"      {_dim(f'... and {len(failed_session) - 10} more (see {args.failed_file})')}")
        print(f"    {_dim('They are not in the Excel file yet. Click Start Extraction (Resume) to try them again; articles already saved are not redone.')}")

    print()
    print(_divider())
    # The Audit sheet is never added here: the user creates it in the Audit & Results step,
    # choosing the sample size, once the extraction is where they want it.
    if all_completed or pilot_completed:
        print(f"  {_dim('Next: open the Audit & Results step to create the Audit sheet (a random sample to check by hand).')}")


if __name__ == "__main__":
    main()
'''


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

    code = EXTRACTOR_TEMPLATE
    for placeholder, val in {
        "__RESEARCH_DOMAIN__": _docstring_safe(meta["research_domain"]),
        "__PROMPT_FILENAME__": _docstring_safe(meta["prompt_filename"]),
        "__DEFAULT_PROVIDER_REPR__": repr(provider),
        "__DEFAULT_MODEL_REPR__": repr(model),
        "__DEFAULT_FALLBACK_MODELS_REPR__": repr(fallback_models or []),
        "__DEFAULT_BASE_URL_REPR__": repr(base_url),
        "__DEFAULT_RPM__": str(rpm),
        "__DEFAULT_TPM__": str(tpm),
        "__DEFAULT_RPD__": str(daily_limit),
        "__EXCEL_OUTPUT_REPR__": repr(excel_output),
        "__RECORD_PREFIX_REPR__": repr(meta["record_prefix"]),
        "__AUDIT_PERCENT__": str(meta["audit_percent"]),
        "__AUTO_CREATE_NEW_COLUMNS__": repr(meta["auto_create_new_columns"]),
        "__EXTRACT_FROM_FIGURES__": repr(meta["extract_from_figures"]),
        "__EXTRACT_FROM_CHARTS__": repr(meta["extract_from_charts"]),
        "__CANONICAL_HEADERS_REPR__": cols_formatted,
        "__CUSTOM_VALIDATION_RULES_REPR__": rules_formatted,
        "__EMBEDDED_PROMPT_REPR__": repr(meta["operational_text"]),
        "__JSON_SCHEMA_REPR__": repr(json_schema),
        "__EVIDENCE_GUIDE_REPR__": repr(meta.get("evidence_guide", "")),
        "__LOCAL_DICTIONARY_REPR__": repr(build_local_dictionary(meta)),
        "__SCHEMA_MODE__": repr(meta.get("schema_mode", False)),
        "__SCHEMA_KEYS_REPR__": repr(meta.get("schema_keys", {})),
        "__SCHEMA_TYPES_REPR__": repr(meta.get("col_types", {})),
        "__SCHEMA_ALLOWED_REPR__": repr(meta.get("col_allowed", {})),
        "__RECORD_ID_STYLE_REPR__": repr(meta.get("record_id_style", "prefix")),
        "__SCHEMA_REQUIRED_IF_REPR__": repr(meta.get("col_required_if", {})),
        "__RESPONSE_SCHEMAS_REPR__": repr(build_response_schemas(meta)),
        "__COLUMN_KINDS_REPR__": repr(build_column_kinds(meta)),
    }.items():
        code = code.replace(placeholder, val)
    return code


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
    parser = argparse.ArgumentParser(description="Generate a standalone English data extraction script from an operational prompt.")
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
