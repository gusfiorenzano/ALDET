#!/usr/bin/env python3
"""
Prompt-to-Extractor Script Generator
====================================
Reads an operational data extraction prompt (.docx or .txt) created by
prompt_builder.py (or authored/edited manually in Word) and generates a
complete, standalone Python extraction script.

The generated script:
  - Supports 7 AI providers: Google Gemini, Anthropic Claude, OpenAI ChatGPT,
    DeepSeek, xAI Grok, OpenRouter, and local/custom OpenAI-compatible endpoints
    (Ollama, LM Studio, vLLM, Mistral, etc.), with automatic PDF text fallback.
  - Enforces configurable RPM/TPM/RPD rate limiting, optional model fallback,
    graceful Ctrl+C pause/resume, scheduled start/stop windows, Pilot Mode,
    failed-article logging/retry, and live multi-batch ASCII progress bar + ETA.
  - Produces a styled English Excel workbook + UTF-8 CSV in results/:
      1. Summary    (PRISMA-style overview + per-column completeness %)
      2. Database   (canonical columns parsed from the prompt)
      3. Dictionary (variable metadata and definitions)
      4. Screening  (file inventory, inclusion/exclusion, DOI/title duplicate block)
      5. Evidence   (full per-value provenance, with the automatic source check)
      6. Quality_Checks (issues found by the source check, validation rules and the
                     optional double extraction, and how the AI review resolved them)
      7. Audit      (created upon 100% or Pilot completion: random sample + FLAGGED
                     records, full Database rows + Audit review columns with dropdown)
"""

import argparse
import ast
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
    else:
        raw_text = prompt_path.read_text(encoding="utf-8")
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
    end_idx = next(
        (i for i, (t, c) in enumerate(elements) if t == "p" and _marker(c) in END_MARKERS),
        len(elements) - 1,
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

    for etype, content in op_elements:
        if etype == "p":
            stripped = content.strip()
            if stripped.startswith(("• ", "- ")):
                rule_text = stripped[2:].strip()
                if len(rule_text) >= 15:
                    validation_bullets.append(rule_text)
        elif etype == "tbl":
            headers, rows = content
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

    mandatory_front = ["Article_ID", "Record_ID", "Original_Code", "Article_Title", "Authors", "Year", "DOI"]
    mandatory_back = ["Source_File", "Supplements_Consulted", "Verification_Status", "Pending_Issues", "Notes"]

    for col in reversed(mandatory_front):
        if col not in col_descriptions:
            columns.insert(0, col)
            col_descriptions[col] = f"Standardized {col.replace('_', ' ').lower()}."

    for col in mandatory_back:
        if col not in col_descriptions:
            columns.append(col)
            col_descriptions[col] = f"Standardized {col.replace('_', ' ').lower()}."

    m_xlsx = re.search(r"([A-Za-z0-9_\-]+\.xlsx)", operational_text)
    excel_filename = m_xlsx.group(1) if m_xlsx else "Extracted_Research_Database.xlsx"

    m_rec = re.search(r"Record_ID\s*\(([A-Z0-9]+)-001", operational_text)
    if not m_rec:
        m_rec = re.search(r"and\s+([A-Z0-9]+)-001", operational_text)
    record_prefix = m_rec.group(1) if m_rec else "REC"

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
        "auto_create_new_columns": "AUTO-CREATE NEW COLUMNS: DISABLED" not in up_text,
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
            "Notes": "Generated from the extraction protocol",
        })
    return rows


# Database columns ALDET fills or overwrites itself: asking the AI for them only spends output tokens.
APP_FILLED_COLUMNS = {
    "Article_ID", "Source_File", "Supplements_Consulted", "Verification_Status", "Outcome_Criterion",
    "Standardized_Primary_Outcome", "Standardized_Outcome", "Extraction_Model",
}

SCREENING_CATEGORIES = ["Included", "Review", "Duplicate", "Out of scope", "Pending"]
VALUE_SOURCES = ["TEXT", "TABLE", "FIGURE_LABEL", "DIGITIZED", "CALCULATED"]
MISSING_REASONS = ["NaN", "NOT_REPORTED", "NOT_APPLICABLE", "NOT_VERIFIABLE", "CONFLICT", "CRITERION_UNDEFINED"]


def column_kind(col_name: str, description: str) -> str:
    """'number', 'yesno' or 'text': drives the response schema and the local validation rules."""
    jtype = infer_column_json_type(col_name, description)
    if jtype.startswith("number"):
        return "number"
    if jtype.startswith("Yes"):
        return "yesno"
    return "text"


def _obj(properties: Dict[str, Any], required: List[str]) -> Dict[str, Any]:
    return {"type": "object", "properties": properties, "required": required, "additionalProperties": False}


def build_response_schemas(meta: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """JSON Schemas the AI providers enforce on the answer (structured output).

    The provider then guarantees valid JSON with the right keys, types and allowed values, instead of
    ALDET relying on instructions and on repairing broken JSON. 'main' is the first answer for an article,
    'continuation' the follow-up calls for missing records and 'review' the verification pass.
    """
    string = {"type": "string"}
    db_props: Dict[str, Any] = {"Record_Label": {"type": "string", "description": "Exact label of this record in Screening.Records_List"}}
    for col in meta["columns"]:
        if col in APP_FILLED_COLUMNS:
            continue
        desc = (meta["col_descriptions"].get(col) or "").strip()
        kind = column_kind(col, desc)
        if col == "Year":
            prop: Dict[str, Any] = {"anyOf": [{"type": "integer"}, {"type": "string"}]}
        elif kind == "number":
            prop = {"anyOf": [{"type": "number"}, {"type": "string"}]}
        elif kind == "yesno":
            prop = {"type": "string", "enum": ["Yes", "No", "NaN"]}
        else:
            prop = {"type": "string"}
        if desc:
            prop["description"] = desc[:200]
        db_props[col] = prop
    if meta.get("auto_create_new_columns"):
        db_props["Extra_Columns"] = {
            "type": "array",
            "description": "Values that fit no protocol column: one {Column_Name, Value} per new column (ALDET adds the column).",
            "items": _obj({"Column_Name": string, "Value": string}, ["Column_Name", "Value"]),
        }
    database = {"type": "array", "items": _obj(db_props, ["Record_Label"])}

    screening = {"type": "array", "items": _obj({
        "Filename": string,
        "Document_Type": {"type": "string", "enum": ["Main article", "Supplementary material"]},
        "Title": string,
        "DOI": string,
        "Expected_Supplements": string,
        "Screening_Category": {"type": "string", "enum": SCREENING_CATEGORIES},
        "Justification": string,
        "Records_Identified": {"type": "integer"},
        "Records_List": {"type": "array", "items": string},
        "Pending_Issues": string,
    }, ["Filename", "Document_Type", "Screening_Category", "Records_Identified", "Records_List"])}

    evidence = {"type": "array", "items": _obj({
        "Record_ID": string,
        "Record_Label": string,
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
        "Short_Excerpt": {"type": "string", "description": "Verbatim text copied from the document (ALDET checks it against the file)"},
        "Conversion_Operation": string,
        "Missing_Reason": {"type": "string", "enum": MISSING_REASONS},
        "Pending_Issue": string,
    }, ["Column_Name", "Recorded_Value", "Value_Source", "Filename", "PDF_Page", "Short_Excerpt"])}

    review = {"type": "array", "items": _obj({
        "Issue_ID": string,
        "Record_Label": string,
        "Column_Name": string,
        "Action": {"type": "string", "enum": ["CORRECTED", "CONFIRMED", "SET_NAN"]},
        "Final_Value": string,
        "Justification": string,
        "Filename": string,
        "PDF_Page": string,
        "Short_Excerpt": {"type": "string", "description": "Verbatim text copied from the document that supports Final_Value"},
    }, ["Issue_ID", "Record_Label", "Column_Name", "Action", "Final_Value", "Justification"])}

    return {
        "main": _obj({"Screening": screening, "Database": database, "Evidence": evidence}, ["Screening", "Database", "Evidence"]),
        "continuation": _obj({"Database": database, "Evidence": evidence}, ["Database", "Evidence"]),
        "review": _obj({"Decisions": review}, ["Decisions"]),
    }


def build_column_kinds(meta: Dict[str, Any]) -> Dict[str, str]:
    return {col: column_kind(col, meta["col_descriptions"].get(col) or "") for col in meta["columns"]}


def build_json_schema_instruction(meta: Dict[str, Any]) -> str:
    """Builds the English JSON_SCHEMA_INSTRUCTION tailored to the parsed columns."""
    rec_prefix = meta["record_prefix"]
    db_fields_lines: List[str] = []

    for col in meta["columns"]:
        if col in APP_FILLED_COLUMNS:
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

    article_cols = ", ".join(c for c in meta["columns"] if c.lower() in ARTICLE_LEVEL_COLUMN_KEYS) or "the bibliographic columns"
    if meta.get("auto_create_new_columns"):
        extra_line = (',\n      "Extra_Columns": [{"Column_Name": "string (new column name)", "Value": "string"}] '
                      '(only for values that fit NO protocol column; omit otherwise)')
    else:
        extra_line = ""

    return f"""
MANDATORY OUTPUT FORMAT: VALID JSON ONLY.
Do not include any introductory text or Markdown fences outside the pure JSON object.
The response must be a single JSON object with exactly three keys, in this order: "Screening", "Database", "Evidence",
containing records for ALL article packages sent in this request. Do NOT return a "Dictionary": the application builds it
from the protocol. IDs, file attribution and verification columns are filled by the application: do not write them.

{{
  "Screening": [
    {{
      "Filename": "string (exact filename of the PDF or supplementary file)",
      "Document_Type": "Main article | Supplementary material",
      "Title": "string",
      "DOI": "string",
      "Expected_Supplements": "string",
      "Screening_Category": "Included | Review | Duplicate | Out of scope | Pending",
      "Justification": "string",
      "Records_Identified": 0,
      "Records_List": ["short unique label of EVERY record identified in this article, in order (main article entry only)"],
      "Pending_Issues": "string"
    }}
  ],
  "Database": [
    {{
      "Record_Label": "string (the exact label of this record in Screening.Records_List)",
{db_block}{extra_line}
    }}
  ],
  "Evidence": [
    {{
      "Record_ID": "string (Record_ID of the Database record)",
      "Record_Label": "string (Record_Label of the Database record)",
      "Column_Name": "string",
      "Original_Value": "string",
      "Original_Unit": "string",
      "Original_Basis": "string",
      "Recorded_Value": "string",
      "Value_Source": "TEXT | TABLE | FIGURE_LABEL | DIGITIZED | CALCULATED",
      "Filename": "string (exact filename of the main article or specific supplementary file)",
      "PDF_Page": "string (page number counted in the PDF file, first page = 1)",
      "Printed_Page": "string",
      "Section": "string",
      "Table_Figure": "string",
      "Sample_Series": "string",
      "Short_Excerpt": "string (VERBATIM text copied from the document, 5-40 words, containing the value; ALDET checks it against the file)",
      "Conversion_Operation": "string",
      "Missing_Reason": "NaN | NOT_REPORTED | NOT_APPLICABLE | NOT_VERIFIABLE | CONFLICT | CRITERION_UNDEFINED",
      "Pending_Issue": "string"
    }}
  ]
}}
Essential rule: For missing numeric values or unavailable data, strictly use the string "NaN" (never use null, empty string "", or 0 for unreported data).

OUTPUT SIZE RULES (they override any other instruction about how the JSON is written; they never reduce WHICH records are extracted):
1. ENUMERATE FIRST: in the main-article Screening entry, list EVERY record you identified in "Records_List" (one short unique label each,
   e.g. original sample code + the condition that distinguishes it) and set "Records_Identified" to its length. Write Screening before Database.
2. COMPACT RECORDS: inside each Database record, OMIT every column whose value would be "NaN". The application fills omitted columns with "NaN".
3. ARTICLE-LEVEL COLUMNS ONCE: write {article_cols} only in the FIRST Database record of each article.
   The application copies them to the other records of that article.
4. NEVER merge, summarize or drop records to save space, and never pick a single "representative" record. If the response may not
   fit all records, write the records in the order of Records_List and stop cleanly: the application will request the remaining ones.
"""


EXTRACTOR_TEMPLATE = r'''#!/usr/bin/env python3
"""
Automated Academic Literature Data Extractor
Domain: __RESEARCH_DOMAIN__
Generated automatically from: __PROMPT_FILENAME__

Multi-provider AI engine with RPM/TPM/RPD rate control, model fallback,
graceful Ctrl+C pause/resume, scheduled start/stop windows, Pilot Mode,
failed-article logging/retry, live multi-batch ASCII progress bar + ETA,
automatic quality checks (source check, validation rules, optional double
extraction and AI review) and a styled English Excel workbook + UTF-8 CSV export.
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
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import List, Dict, Any, Optional, Tuple

import openpyxl
import requests
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter
from pypdf import PdfReader

from aldet_shared import AUDIT_COLUMNS, add_audit_sheet, audit_feedback, is_supplement_name, read_docx_xml_safely, redact_secrets, validate_http_url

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
MAX_CONTINUATION_CALLS = 15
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
# Models (or "*" for the whole run) whose endpoint rejected the response schema: they get plain JSON mode.
STRUCTURED_OUTPUT_OFF: set = set()
LAST_API_ERROR = ""
LAST_USED_MODEL = ""
EXHAUSTED_MODELS: set = set()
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
            "Your provider's daily request cap was reached. Progress is saved — resume tomorrow or switch model/plan in Option [5].",
        )
    if any(k in low for k in ("401", "403", "api_key_invalid", "invalid_api_key", "unauthorized", "permission_denied", "authentication")):
        return (
            "API Authentication Error (401/403)",
            "Your API key was rejected or does not have access to this model. Verify your key in Option [5].",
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
            "This model ID is unavailable for your account/provider. Choose another model in Option [5].",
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


def _handle_pause_signal(signum, frame):
    global PAUSE_REQUESTED
    if not PAUSE_REQUESTED:
        PAUSE_REQUESTED = True
        print()
        _log_warn("Pause Requested (Ctrl+C)", "Finishing current safe checkpoint and saving progress... Press Ctrl+C again to force quit.")
    else:
        print()
        _log_err("Force Exit", "Exiting immediately.")
        sys.exit(130)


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
    "Records_Identified", "Records_Extracted", "Extraction_Model", "Pending_Issues",
    "Second_Extractor", "Dual_Cells_Compared", "Dual_Cells_Agreed", "Quality_Summary"
]
# Columns ALDET adds after the protocol's own Database columns.
DATABASE_APP_COLUMNS = ["Extraction_Model", "QA_Status", "QA_Flags"]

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
    "Pending_Issue", "Reviewer", "Verification_Status", "Auto_Check", "Auto_Check_Note"
]

# Every automatic quality check that found something: dual-extraction disagreements, broken
# validation rules and values not found in the source file, with how each one was resolved.
HEADERS_QUALITY = [
    "Check_ID", "Article_ID", "Record_ID", "Record_Label", "Column_Name", "Check_Type",
    "Value_Extractor_A", "Value_Extractor_B", "Final_Value", "Resolution", "Detail",
]

SHEET_THEMES = {
    "Summary":    ("4B2C5E", "4B2C5E"),
    "Database":   ("1F4E78", "1F4E78"),
    "Dictionary": ("2E75B6", "2E75B6"),
    "Screening":  ("3B5998", "3B5998"),
    "Evidence":   ("375623", "375623"),
    "Quality_Checks": ("7030A0", "7030A0"),
    "Audit":      ("833C0C", "833C0C"),
}

CANONICAL_HEADERS_DATABASE = __CANONICAL_HEADERS_REPR__
COLUMN_SYNONYM_MAP: Dict[str, str] = {}
CUSTOM_VALIDATION_RULES = __CUSTOM_VALIDATION_RULES_REPR__
EMBEDDED_OPERATIONAL_PROMPT = __EMBEDDED_PROMPT_REPR__
JSON_SCHEMA_INSTRUCTION = __JSON_SCHEMA_REPR__
LOCAL_DICTIONARY_ROWS: List[Dict[str, str]] = __LOCAL_DICTIONARY_REPR__
# JSON Schemas enforced by the provider (structured output) and the kind of every Database column.
RESPONSE_SCHEMAS: Dict[str, Dict[str, Any]] = __RESPONSE_SCHEMAS_REPR__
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


class RateLimiter:
    """Integrated RPM, 60s sliding-window TPM, and RPD rate controller."""
    def __init__(self, rpm: int = FREE_TIER_RPM, tpm: int = FREE_TIER_TPM, daily_limit: int = FREE_TIER_DAILY_LIMIT, state_file: str = STATE_FILE):
        self.rpm = max(1, int(rpm))
        self.interval = 60.0 / float(self.rpm)
        self.tpm_limit = tpm
        self.daily_limit = daily_limit
        self.state_file = state_file
        self.last_call_start = 0.0
        self.last_request_duration = 0.0
        self.last_call_tokens = 0
        self.request_timestamps: List[float] = []
        self.token_history: List[Tuple[float, int]] = []
        self.state = self.load_state()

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
        state_p = Path(self.state_file)
        state_p.parent.mkdir(parents=True, exist_ok=True)
        tmp_p = state_p.with_suffix(".json.tmp")
        with open(tmp_p, 'w', encoding='utf-8') as f:
            json.dump(self.state, f, indent=2, ensure_ascii=False)
        os.replace(tmp_p, state_p)

    def can_make_request(self) -> bool:
        today_str = datetime.date.today().isoformat()
        if self.state.get("date") != today_str:
            self.state["date"] = today_str
            self.state["requests_today"] = 0
            self.state["tokens_today"] = 0
            self.save_state()
        return self.state["requests_today"] < self.daily_limit

    def record_request(self, estimated_tokens: int = 0):
        self.state["requests_today"] = int(self.state.get("requests_today", 0)) + 1
        if estimated_tokens > 0:
            self.state["tokens_today"] = int(self.state.get("tokens_today", 0)) + int(estimated_tokens)
            self.token_history.append((time.monotonic(), estimated_tokens))
        self.last_call_tokens = estimated_tokens
        self.save_state()

    def update_actual_tokens(self, actual_tokens: int, estimated_tokens: int):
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
        """Dynamic RPM + TPM rate limiter that measures real request time and waits only the exact remainder."""
        now = time.monotonic()
        self._prune_token_window(now)

        if self.last_call_start > 0:
            real_elapsed = now - self.last_call_start
            proportional_delay = (float(self.last_call_tokens) / float(max(self.tpm_limit, 1))) * 60.0 if self.last_call_tokens > 0 else 0.0
            required_interval = max(self.interval, proportional_delay)
            if real_elapsed < required_interval:
                sleep_needed = required_interval - real_elapsed
                print(f"    {_dim(f'[RPM Sync] Request took {self.last_request_duration:.1f}s — waiting {sleep_needed:.1f}s for {self.rpm} RPM window...')}", flush=True)
                time.sleep(sleep_needed)

        while True:
            now = time.monotonic()
            self._prune_token_window(now)
            if len(self.request_timestamps) < self.rpm:
                break
            oldest_req = self.request_timestamps[0]
            wait_rpm = max(0.5, 60.2 - (now - oldest_req))
            print(f"    {_dim(f'[RPM Sync] {len(self.request_timestamps)}/{self.rpm} requests in last 60s — waiting {wait_rpm:.1f}s...')}", flush=True)
            time.sleep(wait_rpm)

        if estimated_tokens > 0:
            while True:
                now = time.monotonic()
                self._prune_token_window(now)
                used_tpm = sum(tok for _, tok in self.token_history)
                if used_tpm == 0 or (used_tpm + estimated_tokens <= self.tpm_limit):
                    break
                oldest_ts = self.token_history[0][0]
                wait_tpm = max(1.0, 62.5 - (now - oldest_ts))
                print(
                    f"    {_dim(f'[TPM Sync] Token window near limit ({used_tpm:,}/{self.tpm_limit:,} TPM) — pausing {wait_tpm:.1f}s...')}",
                    flush=True
                )
                time.sleep(wait_tpm)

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
    for key in ("Screening", "Database", "Evidence", "Dictionary"):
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
    if not salvaged.get("Screening") and not salvaged.get("Database"):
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
    r"(?im)^(?:---\s*PDF\s+Page\s+\d+\s*---\s*\n+)?\s*(?:\d+(?:\.\d+)?\.?\s+)?"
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


def _compute_file_sha256(file_path: Path) -> str:
    h = hashlib.sha256()
    with open(file_path, "rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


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
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=180, check=False,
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
                res = subprocess.run([exe, str(file_path)], capture_output=True, timeout=120)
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
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=300, check=False,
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
        digest = hashlib.sha1(encoded[0]).hexdigest()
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


def build_batch_instruction(batch: List[Tuple[Path, List[Path]]], system_prompt: str, include_system_prompt: bool = True, review_mode: bool = False) -> str:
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
    if review_mode:
        # Verification pass: the documents again, but no extraction checklist or output format
        # (the review request appended after this states its own task and answer format).
        return f"""{prefix}ATTACHED DOCUMENTS ({total_files} file(s)):

{chr(10).join(packages_lines)}
"""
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


def _get_gemini_prompt_cache_name(client: Any, model: str, system_prompt: str) -> Optional[str]:
    """Creates/reuses a Gemini explicit context cache for the fixed protocol when supported."""
    if not system_prompt or len(system_prompt) < 4200:
        return None
    cache_key = (model, hashlib.sha256(system_prompt.encode("utf-8", errors="ignore")).hexdigest()[:16])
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


# Files uploaded for the article being processed, reused by every call about it (first answer,
# missing-record requests, second extractor, review): each file is uploaded once instead of once per
# call, and identical file references keep the request prefix identical, which lets Gemini's
# implicit caching apply. release_gemini_uploads() deletes them when the article is finished.
_GEMINI_UPLOADS: Dict[str, Any] = {}


def gemini_upload_cached(client: Any, file_path: Path, key: Optional[str] = None) -> Any:
    key = key or str(file_path.resolve())
    if key not in _GEMINI_UPLOADS:
        _GEMINI_UPLOADS[key] = upload_file_safely(client, file_path)
    return _GEMINI_UPLOADS[key]


def release_gemini_uploads(client: Any) -> None:
    for up in list(_GEMINI_UPLOADS.values()):
        try:
            client.files.delete(name=up.name)
        except Exception:
            pass
    _GEMINI_UPLOADS.clear()


def _gemini_add_document(client: Any, fpath: Path, content_parts: List[Any]) -> None:
    """Adds a Word/Excel/text document as text, followed by its embedded figures as uploaded images."""
    doc_text, figures = document_parts_with_figures(fpath)
    content_parts.append(doc_text)
    if not figures:
        return
    _log_step("Step 1/3 · Figures", f"{len(figures)} figure(s) from {sanitize_filename_for_upload(fpath.name)}")
    with tempfile.TemporaryDirectory() as tmp:
        for img in figures:
            key = f"{fpath.resolve()}#figure{img['number']}"
            try:
                if key in _GEMINI_UPLOADS:
                    up = _GEMINI_UPLOADS[key]
                else:
                    img_path = Path(tmp) / f"{sanitize_filename_for_upload(fpath.stem)[:60]}_image{img['number']}.{'png' if img['mime'] == 'image/png' else 'jpg'}"
                    img_path.write_bytes(img["data"])
                    up = gemini_upload_cached(client, img_path, key=key)
            except Exception as e:
                cat, detail = describe_api_error(e)
                _log_warn(f"Skipped figure {img['number']} of '{fpath.name}' ({cat})", detail)
                continue
            content_parts.append(figure_label(fpath, img))
            content_parts.append(up)


def retry_after_api_error(err: Any, attempt: int, max_retries: int, err_text: str = "", retry_after: Optional[str] = None) -> bool:
    """Records an API error; waits with exponential backoff and returns True if another attempt is left."""
    global LAST_API_ERROR
    cat, detail = describe_api_error(err)
    LAST_API_ERROR = f"{cat}: {detail}"
    if attempt < max_retries - 1:
        wait_s = compute_backoff_seconds(err_text or str(err), attempt, retry_after_header=retry_after)
        _log_warn(f"{cat} (Attempt {attempt + 1}/{max_retries})", f"{detail} Exponential backoff: {wait_s:.1f}s...")
        time.sleep(wait_s)
        return True
    _log_err(f"{cat} — failed after {max_retries} attempts", detail)
    return False


def structured_output_allowed(model: str) -> bool:
    return "*" not in STRUCTURED_OUTPUT_OFF and model not in STRUCTURED_OUTPUT_OFF


def disable_structured_output(model: str, reason: str) -> None:
    STRUCTURED_OUTPUT_OFF.add(model)
    _log_warn(f"'{model}' did not accept the response schema", f"Using plain JSON mode for this model ({reason[:120]}).")


def is_schema_rejection(err_text: str) -> bool:
    low = (err_text or "").lower()
    return any(k in low for k in ("response_json_schema", "response_schema", "json_schema", "output_config", "schema"))


def gemini_schema(schema: Dict[str, Any]) -> Dict[str, Any]:
    """Adds Gemini's propertyOrdering so Screening (with Records_List) is written before Database."""
    if isinstance(schema, dict):
        out = {k: gemini_schema(v) for k, v in schema.items()}
        if isinstance(schema.get("properties"), dict):
            out["propertyOrdering"] = list(schema["properties"].keys())
        return out
    if isinstance(schema, list):
        return [gemini_schema(v) for v in schema]
    return schema


def process_batch_with_gemini(client: Any, model: str, batch: List[Tuple[Path, List[Path]]], system_prompt: str, rate_limiter: RateLimiter, max_retries: int = 4, extra_instruction: str = "", response_schema: Optional[Dict[str, Any]] = None, review_mode: bool = False) -> Optional[Dict[str, Any]]:
    global LAST_API_ERROR
    content_parts: List[Any] = []
    for pkg_idx, (main_path, supplement_paths) in enumerate(batch, 1):
        clean_main = sanitize_filename_for_upload(main_path.name)
        if main_path.suffix.lower() in NATIVE_UPLOAD_EXTENSIONS:
            reused = str(main_path.resolve()) in _GEMINI_UPLOADS
            _log_step(f"Step 1/3 · {'Reusing upload' if reused else 'Uploading'} ({pkg_idx}/{len(batch)})", f"{clean_main}")
            try:
                content_parts.append(gemini_upload_cached(client, main_path))
            except Exception as e:
                cat, detail = describe_api_error(e)
                LAST_API_ERROR = f"Upload failed ({cat}): {detail}"
                _log_err(f"Could not upload '{clean_main}' — {cat}", detail)
                return None
        else:
            _log_step(f"Step 1/3 · Reading ({pkg_idx}/{len(batch)})", f"{clean_main} (converted to text)")
            _gemini_add_document(client, main_path, content_parts)
        for s_path in supplement_paths:
            clean_supp = sanitize_filename_for_upload(s_path.name)
            if s_path.suffix.lower() not in NATIVE_UPLOAD_EXTENSIONS:
                _log_step("Step 1/3 · Supplement", f"{clean_supp} (converted to text)")
                _gemini_add_document(client, s_path, content_parts)
                continue
            _log_step("Step 1/3 · Supplement", f"{clean_supp}")
            try:
                content_parts.append(gemini_upload_cached(client, s_path))
            except Exception as e:
                cat, detail = describe_api_error(e)
                _log_warn(f"Skipped supplement '{clean_supp}' ({cat})", f"{detail} Continuing with main article...")

    batch_instruction = build_batch_instruction(batch, system_prompt, include_system_prompt=False, review_mode=review_mode) + extra_instruction
    call_contents = content_parts + [batch_instruction]
    out_tokens = MAX_OUTPUT_TOKENS
    est_tokens = estimate_batch_tokens(batch, system_prompt + "\n" + batch_instruction)
    cache_name = _get_gemini_prompt_cache_name(client, model, system_prompt)

    for attempt in range(max_retries):
        if PAUSE_REQUESTED or not rate_limiter.can_make_request():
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
                gen_config = types.GenerateContentConfig(**gen_cfg_kwargs)
            except Exception as cfg_err:
                if not use_schema:
                    raise
                # google-genai too old for response_json_schema: plain JSON mode for the whole run.
                STRUCTURED_OUTPUT_OFF.add("*")
                _log_warn("This google-genai version has no response schema support", f"Using plain JSON mode ({str(cfg_err)[:100]}).")
                gen_cfg_kwargs.pop("response_json_schema", None)
                use_schema = False
                gen_config = types.GenerateContentConfig(**gen_cfg_kwargs)

            response_stream = client.models.generate_content_stream(
                model=model,
                contents=call_contents,
                config=gen_config,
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
            _log_ok(f"AI response received ({chars_received / 1024.0:.1f} KB in {elapsed_gen:.1f}s{think_note})")
            return parsed
        except APIError as e:
            rate_limiter.record_request_duration(time.monotonic() - start_gen_t)
            err_msg = str(e)
            cat, detail = describe_api_error(err_msg)
            LAST_API_ERROR = f"{cat}: {detail}"
            if cache_name and ("cachedcontent" in err_msg.lower() or "cached_content" in err_msg.lower() or "not found" in err_msg.lower()):
                cache_name = None
                _GEMINI_PROMPT_CACHE.pop(
                    (model, hashlib.sha256(system_prompt.encode("utf-8", errors="ignore")).hexdigest()[:16]),
                    None,
                )
                continue
            if out_tokens > FALLBACK_OUTPUT_TOKENS and any(k in err_msg.lower() for k in ("max_output_tokens", "maxoutputtokens", "max output tokens")):
                out_tokens = FALLBACK_OUTPUT_TOKENS
                _log_warn(f"'{model}' rejected {MAX_OUTPUT_TOKENS:,} output tokens", f"Retrying with {out_tokens:,}.")
                continue
            if use_schema and getattr(e, "code", None) == 400 and is_schema_rejection(err_msg):
                disable_structured_output(model, err_msg)
                continue
            if any(k in err_msg for k in ["Generate Content API requests per day", "PerDay", "requests_per_day"]):
                EXHAUSTED_MODELS.add(model)
                _log_warn(f"Daily Quota Reached for '{model}'", "This model hit its daily limit. ALDET will try your next backup model if configured.")
                return None
            if not retry_after_api_error(err_msg, attempt, max_retries):
                return None
        except Exception as e:
            rate_limiter.record_request_duration(time.monotonic() - start_gen_t)
            if len(batch) > 1 and any(k in str(e).lower() for k in ["timeout", "timed out", "unterminated", "eof"]):
                cat, detail = describe_api_error(e)
                LAST_API_ERROR = f"{cat}: {detail}"
                _log_warn(f"{cat} on multi-article batch", "Will split and retry each article individually for reliability.")
                return None
            if not retry_after_api_error(e, attempt, max_retries):
                return None
    return None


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
                yield ("pdf", f"[Attached PDF: {fpath.name}]", fpath.name, base64.b64encode(fpath.read_bytes()).decode("ascii"))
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


def process_batch_with_claude(api_key: str, model: str, batch: List[Tuple[Path, List[Path]]], system_prompt: str, rate_limiter: RateLimiter, timeout_sec: int = 300, max_retries: int = 4, extra_instruction: str = "", response_schema: Optional[Dict[str, Any]] = None, review_mode: bool = False) -> Optional[Dict[str, Any]]:
    global LAST_API_ERROR
    _log_step("Step 1/3 · Preparing", f"Encoding {len(batch)} article package(s) for Claude...")
    batch_instruction = build_batch_instruction(batch, system_prompt, include_system_prompt=False, review_mode=review_mode) + extra_instruction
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
        if PAUSE_REQUESTED or not rate_limiter.can_make_request():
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
                LAST_API_ERROR = "Claude declined to answer this request (stop_reason=refusal)"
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


def process_batch_with_openai(api_key: str, model: str, batch: List[Tuple[Path, List[Path]]], system_prompt: str, rate_limiter: RateLimiter, base_url: str = "https://api.openai.com/v1", timeout_sec: int = 300, max_retries: int = 4, prefer_text_pdf: bool = False, extra_instruction: str = "", response_schema: Optional[Dict[str, Any]] = None, review_mode: bool = False, allow_json_schema: bool = False) -> Optional[Dict[str, Any]]:
    global LAST_API_ERROR
    _log_step("Step 1/3 · Preparing", f"Preparing {len(batch)} article package(s)...")
    full_instruction = build_batch_instruction(batch, system_prompt, review_mode=review_mode) + extra_instruction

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
    # Non-strict json_schema: strict mode would force every column to be written, against the
    # "omit NaN columns" rule that keeps answers short. Endpoints that refuse it fall back to json_object.
    use_json_schema = use_json_format and allow_json_schema and bool(response_schema) and structured_output_allowed(model)
    est_tokens = estimate_batch_tokens(batch, full_instruction)
    endpoint = base_url.rstrip("/") + "/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}

    for attempt in range(max_retries):
        if PAUSE_REQUESTED or not rate_limiter.can_make_request():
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
            payload["response_format"] = {"type": "json_schema", "json_schema": {"name": "aldet_extraction", "schema": response_schema, "strict": False}}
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
                    continue
                if use_json_format:
                    use_json_format = False
                    _log_warn("JSON Mode Flag Not Supported by Model", "Retrying with standard prompt-enforced JSON output...")
                    continue
            if resp.status_code in (429, 500, 502, 503):
                if resp.status_code == 429 and any(k in resp.text.lower() for k in ("per day", "daily", "rpd")):
                    cat, detail = describe_api_error(f"HTTP {resp.status_code}")
                    LAST_API_ERROR = f"{cat}: {detail}"
                    EXHAUSTED_MODELS.add(model)
                    _log_warn(f"Daily Quota Reached for '{model}'", "Rolling over to backup model if configured.")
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


def process_batch(provider: str, api_key: str, gemini_client: Any, model: str, batch: List[Tuple[Path, List[Path]]], system_prompt: str, rate_limiter: RateLimiter, base_url: str = "", timeout_sec: int = 300, fallback_models: Optional[List[str]] = None, extra_instruction: str = "", schema_key: str = "main", review_mode: bool = False, stop_run_when_exhausted: bool = True) -> Optional[Dict[str, Any]]:
    """One AI call for a batch, trying the backup models in turn.

    schema_key picks the response schema ('main', 'continuation', 'review'). stop_run_when_exhausted=False
    is for optional calls (second extractor): their models running out of quota must not end the run.
    """
    global LAST_USED_MODEL
    response_schema = RESPONSE_SCHEMAS.get(schema_key)
    models_to_try = [model] + [m for m in (fallback_models or []) if m and m != model]
    active_models = [m for m in models_to_try if m not in EXHAUSTED_MODELS]
    if not active_models:
        if stop_run_when_exhausted:
            rate_limiter.state["requests_today"] = rate_limiter.daily_limit
            rate_limiter.save_state()
        return None
    for idx, current_model in enumerate(active_models):
        if PAUSE_REQUESTED:
            return None
        if idx > 0 or current_model != model:
            _log_warn(f"Using Backup Model '{current_model}'", "Rolling over to a backup model with separate quota/capacity.")
        if provider == "gemini":
            result = process_batch_with_gemini(gemini_client, current_model, batch, system_prompt, rate_limiter, extra_instruction=extra_instruction, response_schema=response_schema, review_mode=review_mode)
        elif provider == "claude":
            result = process_batch_with_claude(api_key, current_model, batch, system_prompt, rate_limiter, timeout_sec=timeout_sec, extra_instruction=extra_instruction, response_schema=response_schema, review_mode=review_mode)
        else:
            url = base_url or PROVIDER_DEFAULT_URLS.get(provider, "https://api.openai.com/v1")
            result = process_batch_with_openai(api_key, current_model, batch, system_prompt, rate_limiter, base_url=url, timeout_sec=timeout_sec, prefer_text_pdf=(provider in ("deepseek", "custom")), extra_instruction=extra_instruction, response_schema=response_schema, review_mode=review_mode, allow_json_schema=(provider in ("openai", "openrouter")))
        if result is not None:
            LAST_USED_MODEL = f"{provider} / {current_model}"
            return result
    if stop_run_when_exhausted and all(m in EXHAUSTED_MODELS for m in models_to_try):
        rate_limiter.state["requests_today"] = rate_limiter.daily_limit
        rate_limiter.save_state()
    return None


def is_missing_val(val: Any) -> bool:
    if val is None:
        return True
    return str(val).strip() in ("", "NaN", "nan", "None", "null", "NULL", "N/A", "n/a", "-")


def sanitize_record(record: Dict[str, Any], canonical_article_id: str, record_index: int) -> Dict[str, Any]:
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
    cleaned["Record_ID"] = f"{RECORD_ID_PREFIX}-{record_index:03d}"
    for std_col in ("Standardized_Primary_Outcome", "Standardized_Outcome"):
        if std_col in cleaned:
            cleaned[std_col] = "NaN"
    if "Outcome_Criterion" in cleaned:
        cleaned["Outcome_Criterion"] = "NOT_DEFINED"
    if "Verification_Status" in cleaned:
        if is_missing_val(cleaned.get("Verification_Status")) or str(cleaned.get("Verification_Status")).upper() == "VERIFIED":
            cleaned["Verification_Status"] = "PENDING_HUMAN"
    return cleaned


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

    def _count_values(sheet_name: str, header: str) -> Dict[str, int]:
        out: Dict[str, int] = {}
        if sheet_name not in wb.sheetnames:
            return out
        ws_c = wb[sheet_name]
        hdrs = [c.value for c in ws_c[1]] if ws_c.max_row >= 1 else []
        if header not in hdrs:
            return out
        ci = hdrs.index(header) + 1
        for r in range(2, ws_c.max_row + 1):
            v = str(ws_c.cell(r, ci).value or "").strip()
            if v and not is_missing_val(v):
                out[v] = out.get(v, 0) + 1
        return out

    def _fmt_counts(counts: Dict[str, int]) -> str:
        return " | ".join(f"{k}: {v}" for k, v in sorted(counts.items(), key=lambda x: -x[1])) or "Not available"

    qa_counts = _count_values("Database", "QA_Status")
    check_counts = _count_values("Evidence", "Auto_Check")
    resolution_counts = _count_values("Quality_Checks", "Resolution")
    dual_compared = dual_agreed = 0
    if "Screening" in wb.sheetnames:
        ws_s2 = wb["Screening"]
        h2 = [c.value for c in ws_s2[1]]
        if "Dual_Cells_Compared" in h2 and "Dual_Cells_Agreed" in h2 and "Document_Type" in h2:
            ci_c, ci_a, ci_t = h2.index("Dual_Cells_Compared") + 1, h2.index("Dual_Cells_Agreed") + 1, h2.index("Document_Type") + 1
            for r in range(2, ws_s2.max_row + 1):
                if "supplementary" in str(ws_s2.cell(r, ci_t).value or "").lower():
                    continue
                try:
                    dual_compared += int(float(ws_s2.cell(r, ci_c).value))
                    dual_agreed += int(float(ws_s2.cell(r, ci_a).value))
                except (TypeError, ValueError):
                    pass
    try:
        feedback = audit_feedback(wb)
    except Exception:
        feedback = {}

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
        ["Human Audit Sample", audit_total, f"Verified: {audit_verified} | Divergent: {audit_divergent} | Pending: {max(0, audit_total - audit_verified - audit_divergent)}", "Audit sheet"],
        ["Record Quality Status", sum(qa_counts.values()), _fmt_counts(qa_counts), "OK = no issue · REVIEWED = issues decided by the AI review · FLAGGED = needs a human"],
        ["Evidence Source Check", sum(check_counts.values()), _fmt_counts(check_counts), "Excerpts and values looked up in the cited files (Evidence sheet)"],
        ["Automatic Check Issues", sum(resolution_counts.values()), _fmt_counts(resolution_counts), "Quality_Checks sheet"],
        ["Double Extraction Agreement", f"{100.0 * dual_agreed / dual_compared:.1f}%" if dual_compared else "Not used",
         f"{dual_agreed} of {dual_compared} values identical between the two extractors" if dual_compared else "Enable a second model in Run Extraction",
         "Percent agreement before review (Screening sheet)"],
    ]:
        ws_sum.append(row)
    reviewed = feedback.get("reviewed", 0)
    if reviewed:
        ws_sum.append(["Audit Accuracy (all audited rows)", f"{100.0 * feedback['verified'] / reviewed:.1f}%",
                       f"{feedback['verified']} of {reviewed} audited rows verified without errors", "Audit sheet (VERIFIED / DIVERGENT)"])
        if feedback.get("random_reviewed"):
            ws_sum.append(["Audit Accuracy (random sample)", f"{100.0 * feedback['random_verified'] / feedback['random_reviewed']:.1f}%",
                           f"{feedback['random_verified']} of {feedback['random_reviewed']} randomly sampled rows",
                           "Unbiased estimate of the error rate"])
        for model_name, (m_ok, m_n) in sorted(feedback.get("by_model", {}).items(), key=lambda x: -x[1][1]):
            ws_sum.append([f"Audit Accuracy · {model_name}", f"{100.0 * m_ok / m_n:.1f}%", f"{m_ok} of {m_n} audited rows", "Compare models / prompts"])
    ws_sum.append(["", "", "", ""])
    by_column = feedback.get("by_column", {})
    col_header = ["Column_Name", "Filled_Rows", "Missing_NaN_Rows", "Completeness (%)"]
    if by_column:
        col_header += ["Audit_Errors", "Audit_Accuracy (%)"]
    ws_sum.append(col_header)
    for cname, filled, missing, pct in col_stats:
        row = [cname, filled, missing, pct]
        if by_column:
            n_err = by_column.get(cname, 0)
            row += [n_err, round(100.0 * (1.0 - n_err / float(feedback["column_reviewed"])), 1) if feedback.get("column_reviewed") else "NaN"]
        ws_sum.append(row)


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
    audit_suffix_set = set(AUDIT_COLUMNS)
    wrap_keywords = ("title", "summary", "notes", "definition", "excerpt", "justification", "issues", "description", "discrepancies", "corrected", "flags", "detail", "auto_check_note")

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
                elif val_up in ("INCLUDED", "COMPLETE", "VERIFIED", "YES", "OK", "CONFIRMED"):
                    cell.fill, cell.font = fill_green, green_font
                    cell.alignment = Alignment(horizontal="center", vertical="center")
                elif val_up in ("PENDING", "PENDING_HUMAN", "PARTIAL", "NOT_DEFINED", "REVIEWED", "CORRECTED", "SET_TO_NAN",
                                "OK_OTHER_PAGE", "VALUE_ON_PAGE", "EXCERPT_NOT_FOUND", "NO_TEXT_LAYER", "NOT_REVIEWED", "NOT_REVIEWED_LIMIT"):
                    cell.fill, cell.font = fill_amber, amber_font
                    cell.alignment = Alignment(horizontal="center", vertical="center")
                elif val_up in ("DUPLICATE", "OUT OF SCOPE", "FAILED", "DIVERGENT", "CONFLICT", "FLAGGED", "NOT_FOUND",
                                "VALUE_NOT_IN_SOURCE", "FILE_NOT_FOUND") or val_up.endswith(("_STILL_INVALID", "_UNSUPPORTED")):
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


def ensure_headers(ws: Any, wanted: List[str]) -> List[Any]:
    """Adds the missing columns to a sheet created by an older ALDET (earlier rows get NaN)."""
    headers = [c.value for c in ws[1]]
    for name in wanted:
        if name not in headers:
            headers.append(name)
            ws.cell(row=1, column=len(headers), value=name)
            for prev_r in range(2, ws.max_row + 1):
                ws.cell(row=prev_r, column=len(headers), value="NaN")
    return headers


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
            base_hdrs += [c for c in DATABASE_APP_COLUMNS if c not in base_hdrs]
            ws_base.append(base_hdrs)
            wb.create_sheet("Dictionary").append(HEADERS_DICTIONARY)
            ensure_local_dictionary(wb, base_hdrs)
            wb.create_sheet("Screening").append(HEADERS_SCREENING)
            wb.create_sheet("Evidence").append(HEADERS_EVIDENCE)
            wb.create_sheet("Quality_Checks").append(HEADERS_QUALITY)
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
        for sheet_name, title_col in (("Database", "Article_Title"), ("Screening", "Title")):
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

    def append_data(self, extraction_result: Dict[str, Any], main_path: Path, supplement_paths: List[Path], model_used: str = ""):
        wb = openpyxl.load_workbook(self.excel_path)
        model_label = model_used or LAST_USED_MODEL or f"{DEFAULT_PROVIDER} / {DEFAULT_MODEL}"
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

            duplicate_of_id = self._find_duplicate_article(wb, str(default_doi), str(default_title))
            canonical_article_id = self._get_next_article_id(wb)
            scr_cat = str(main_scr.get("Screening_Category") or "Included").strip()

            if duplicate_of_id:
                scr_cat, raw_records = "Duplicate", []
            elif scr_cat.lower() in ("out of scope", "review", "duplicate"):
                raw_records = []

            raw_records = [r for r in raw_records if isinstance(r, dict)]
            article_cols = [c for c in CANONICAL_HEADERS_DATABASE if c.lower() in ARTICLE_LEVEL_COLUMN_KEYS]
            if raw_records:
                first_vals = {c: raw_records[0].get(c) for c in article_cols if not is_missing_val(raw_records[0].get(c))}
                for raw_r in raw_records:
                    for c, v in first_vals.items():
                        if is_missing_val(raw_r.get(c)):
                            raw_r[c] = v
            records, id_rec_map, label_rec_map = [], {}, {}
            for idx, raw_r in enumerate(raw_records, 1):
                expand_extra_columns(raw_r)
                old_r_id = str(raw_r.get("Record_ID", "")).strip()
                label = _record_label(raw_r)
                if "Record_Label" not in CANONICAL_HEADERS_DATABASE:
                    raw_r.pop("Record_Label", None)
                for k in [k for k in raw_r if k.startswith("_")]:
                    raw_r.pop(k, None)
                san = sanitize_record(raw_r, canonical_article_id, idx)
                if old_r_id:
                    id_rec_map[old_r_id] = san["Record_ID"]
                if label:
                    label_rec_map[label] = san["Record_ID"]
                records.append(san)

            identified = max(_to_int(extraction_result.get("_identified")), _to_int(main_scr.get("Records_Identified")))
            records_identified = max(identified, len(records))
            excluded = duplicate_of_id or scr_cat.lower() in ("out of scope", "review", "duplicate")
            is_partial = not excluded and (len(records) < identified or (bool(extraction_result.get("_truncated")) and identified == 0))
            processing_status = "PARTIAL" if is_partial else "COMPLETE"
            pending_issues = main_scr.get("Pending_Issues") or "None"
            if is_partial:
                note = (f"Only {len(records)} of {identified} identified records were extracted (AI output limit)"
                        if identified else "AI response was cut by the output limit; records may be missing")
                pending_issues = note if str(pending_issues).strip() in ("", "None", "NaN") else f"{pending_issues}; {note}"

            ws_scr = wb["Screening"]
            headers_scr = ensure_headers(ws_scr, HEADERS_SCREENING)
            dual = extraction_result.get("_dual") or {}
            q_rows = extraction_result.get("_quality_rows") or []
            n_open = sum(1 for r in q_rows if r["Resolution"].startswith("NOT_REVIEWED") or r["Resolution"].endswith(("_STILL_INVALID", "_UNSUPPORTED")))
            q_parts = []
            if dual.get("compared"):
                q_parts.append(f"Double extraction: {dual['agreed']}/{dual['compared']} values agree ({100.0 * dual['agreed'] / dual['compared']:.1f}%)")
            if q_rows:
                q_parts.append(f"{len(q_rows)} issue(s) found by the automatic checks, {n_open} left for human review")
            elif records:
                q_parts.append("No issue found by the automatic checks")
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
                "Second_Extractor": dual.get("model") or "NaN",
                "Dual_Cells_Compared": dual.get("compared", "NaN") if dual else "NaN",
                "Dual_Cells_Agreed": dual.get("agreed", "NaN") if dual else "NaN",
                "Quality_Summary": " · ".join(q_parts) or "NaN",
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
            headers_base = ensure_headers(ws_base, DATABASE_APP_COLUMNS)
            if records:
                if AUTO_CREATE_NEW_COLUMNS:
                    for rec in records:
                        for k in rec.keys():
                            if k not in headers_base and k not in ("QA_Status", "QA_Flags"):
                                headers_base.append(k)
                                ws_base.cell(row=1, column=len(headers_base), value=sanitize_spreadsheet_cell(k))
                                for prev_r in range(2, ws_base.max_row + 1):
                                    ws_base.cell(row=prev_r, column=len(headers_base), value="NaN")
                for rec in records:
                    rec["Source_File"] = main_path.name
                    rec["Supplements_Consulted"] = supp_str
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
            headers_evid = ensure_headers(ws_evid, HEADERS_EVIDENCE)
            evid_entries = extraction_result.get("Evidence", [])
            removed_labels = set(extraction_result.get("_removed_labels") or [])
            if isinstance(evid_entries, list) and not duplicate_of_id:
                next_ev = ws_evid.max_row
                for ev in evid_entries:
                    if not isinstance(ev, dict):
                        continue
                    label = _record_label(ev)
                    if label and label in removed_labels:
                        continue  # evidence of a record the review removed
                    old_r = str(ev.get("Record_ID", "")).strip()
                    ev["Record_ID"] = label_rec_map.get(label) or id_rec_map.get(old_r) or old_r or "NaN"
                    ev["Evidence_ID"] = f"EV-{next_ev:04d}"
                    next_ev += 1
                    ev["Article_ID"] = canonical_article_id
                    if is_missing_val(ev.get("Filename")):
                        ev["Filename"] = main_path.name
                    if is_missing_val(ev.get("Verification_Status")):
                        ev["Verification_Status"] = "PENDING"
                    ws_evid.append([sanitize_spreadsheet_cell(ev.get(h, "NaN")) if not is_missing_val(ev.get(h)) else "NaN" for h in headers_evid])

            if q_rows and records and not duplicate_of_id:
                if "Quality_Checks" not in wb.sheetnames:
                    wb.create_sheet("Quality_Checks").append(HEADERS_QUALITY)
                ws_q = wb["Quality_Checks"]
                headers_q = ensure_headers(ws_q, HEADERS_QUALITY)
                next_q = ws_q.max_row
                for row in q_rows:
                    row = dict(row, Check_ID=f"QC-{next_q:04d}", Article_ID=canonical_article_id,
                               Record_ID=label_rec_map.get(row["Record_Label"], "removed" if row["Resolution"] == "REMOVED" else "NaN"))
                    next_q += 1
                    ws_q.append([sanitize_spreadsheet_cell(row.get(h, "NaN")) if not is_missing_val(row.get(h)) else "NaN" for h in headers_q])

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


def complete_missing_records(pdata: Dict[str, Any], main_path: Path, call_ai: Any) -> Dict[str, Any]:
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
    identified = max(_to_int(scr.get("Records_Identified")), len(labels))
    pdata["_identified"] = identified

    calls = 0
    while len(db) < identified and calls < MAX_CONTINUATION_CALLS and not PAUSE_REQUESTED:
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
            "CONTINUATION REQUEST FOR THIS ARTICLE (the previous answer stopped at the output limit):\n"
            f"Screening is already done: {identified} records identified, {len(db)} already extracted.\n"
            "Answer ONLY with a JSON object {\"Database\": [...], \"Evidence\": [...]}: no Screening, no Dictionary, no other records.\n"
            f"{wanted}\n"
            f"Number \"Record_ID\" continuing from {RECORD_ID_PREFIX}-{len(db) + 1:03d}. Apply the OUTPUT SIZE RULES "
            "(omit NaN columns; article-level columns are not needed in these records).\n"
        )
        calls += 1
        _log_step("Completing records", f"{len(db)}/{identified} extracted · requesting {len(target) or 'next'} more (call {calls})")
        res = call_ai(instruction)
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
    return pdata


# ==============================================================================
# QUALITY CHECKS
# 1. Source check (local, no AI): is each Evidence excerpt really in the cited file and page,
#    and is the extracted value really in it?
# 2. Validation rules (local, no AI): types, plausible ranges, Yes/No, DOI format.
# 3. Double extraction (optional): a second model extracts the article independently and
#    the two answers are compared cell by cell.
# 4. Review (optional, at most ONE extra request per article, only when a check failed): the AI
#    re-reads the article and decides every flagged value; the outcome goes to Quality_Checks.
# ==============================================================================
MAX_REVIEW_ISSUES = 40
QUALITY_SKIP_COLUMNS = {
    "Article_ID", "Record_ID", "Record_Label", "Source_File", "Supplements_Consulted", "Extraction_Model",
    "Verification_Status", "Outcome_Criterion", "Standardized_Primary_Outcome", "Standardized_Outcome",
    "Pending_Issues", "Notes", "QA_Status", "QA_Flags", "Extra_Columns",
}
ISSUE_PRIORITY = {"DUAL_DISAGREEMENT": 0, "ONLY_IN_SECOND": 1, "ONLY_IN_FIRST": 1, "RULE_VIOLATION": 2, "VALUE_NOT_IN_SOURCE": 3}
REVIEW_TRIGGER_CHECKS = {"NOT_FOUND", "VALUE_NOT_IN_SOURCE"}
NUMBER_RE = re.compile(r"(?<![\w.])[-−]?\d+(?:[.,]\d+)*")
CHANGE_WORDS = ("change", "increase", "decrease", "reduction", "difference", "growth", "delta", "gain", "loss", "variation", "relative")
NONNEG_WORDS = ("time", "duration", "concentration", "mass", "weight", "volume", "size", "diameter", "density", "viscosity",
                "count", "dose", "dosage", "sample_size", "replicate", "yield", "age", "length", "width", "thickness", "area", "number_of")
INTEGER_WORDS = ("sample_size", "n_replicates", "replicates", "count", "number_of")
YES_NO_VALUES = {"yes", "no", "y", "n", "true", "false", "sim", "nao", "si"}
_PAGE_CACHE: Dict[str, List[Dict[str, Any]]] = {}


def _match_norm(text: Any) -> str:
    s = unicodedata.normalize("NFKD", str(text or ""))
    s = "".join(ch for ch in s if not unicodedata.combining(ch)).lower()
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def numbers_in(text: Any) -> List[float]:
    """Numbers written in a text; '1,5' is read as 1.5 and '1,500' as both 1.5 and 1500."""
    out: List[float] = []
    for m in NUMBER_RE.finditer(str(text or "").replace("−", "-")):
        tok = m.group(0)
        cands = {tok.replace(",", "")}
        if tok.count(",") == 1 and "." not in tok:
            cands.add(tok.replace(",", "."))
        for c in cands:
            try:
                out.append(float(c))
            except ValueError:
                pass
    return out


def _num_key(v: float) -> float:
    return round(v, 6)


def _trigrams(norm_text: str) -> set:
    w = norm_text.split()
    return {" ".join(w[i:i + 3]) for i in range(len(w) - 2)}


def document_pages(path: Path) -> List[Dict[str, Any]]:
    """Text of each page of a PDF (or of the whole document for other formats): normalized text,
    word trigrams and the numbers it contains. Cached per file, so checks cost nothing extra."""
    key = str(path.resolve())
    if key in _PAGE_CACHE:
        return _PAGE_CACHE[key]
    raw_pages: List[str] = []
    ext = path.suffix.lower()
    try:
        if ext == ".pdf":
            cache_file = PDF_CACHE_DIR / f"{_compute_file_sha256(path)}_pages_v1.json"
            if cache_file.exists():
                raw_pages = json.loads(cache_file.read_text(encoding="utf-8"))
            else:
                raw_pages = [(pg.extract_text() or "") for pg in PdfReader(str(path)).pages]
                try:
                    PDF_CACHE_DIR.mkdir(parents=True, exist_ok=True)
                    cache_file.write_text(json.dumps(raw_pages, ensure_ascii=False), encoding="utf-8")
                except OSError:
                    pass
        elif ext not in (".png", ".jpg", ".jpeg", ".tif", ".tiff"):
            raw_pages = [extract_text_from_non_pdf(path, max_chars=4_000_000)]
    except Exception:
        raw_pages = []
    pages = []
    for raw in raw_pages:
        joined = re.sub(r"(\w)-\s*\n\s*(\w)", r"\1\2", raw or "")  # undo end-of-line hyphenation
        norm = _match_norm(joined)
        pages.append({"norm": norm, "trigrams": None, "numbers": {_num_key(v) for v in numbers_in(joined)}})
    _PAGE_CACHE[key] = pages
    return pages


def _excerpt_pages(pages: List[Dict[str, Any]], excerpt: str) -> List[int]:
    """1-based pages that contain the excerpt (verbatim, or 60% of its word trigrams for PDF layout noise)."""
    norm = _match_norm(excerpt)
    if len(norm) < 12:
        return []
    exact = [i + 1 for i, pg in enumerate(pages) if norm in pg["norm"]]
    if exact:
        return exact
    tri = _trigrams(norm)
    if len(tri) < 3:
        return []
    found = []
    for i, pg in enumerate(pages):
        if pg["trigrams"] is None:
            pg["trigrams"] = _trigrams(pg["norm"])
        if len(tri & pg["trigrams"]) / float(len(tri)) >= 0.6:
            found.append(i + 1)
    return found


def _first_int(text: Any) -> Optional[int]:
    m = re.search(r"\d+", str(text or ""))
    return int(m.group(0)) if m else None


def resolve_source_file(filename: Any, files: List[Path]) -> Optional[Path]:
    name = str(filename or "").strip()
    if not name or is_missing_val(name):
        return files[0] if files else None
    for f in files:
        if f.name == name or sanitize_filename_for_upload(f.name) == name:
            return f
    low = _match_norm(Path(name).stem)
    for f in files:
        if low and (low in _match_norm(f.stem) or _match_norm(f.stem) in low):
            return f
    return None


def check_evidence(ev: Dict[str, Any], files: List[Path]) -> Tuple[str, str]:
    """Checks one Evidence entry against the file it cites. Returns (Auto_Check, note)."""
    value_text = ev.get("Original_Value") if not is_missing_val(ev.get("Original_Value")) else ev.get("Recorded_Value")
    if is_missing_val(value_text):
        return "SKIPPED", "No value recorded (missing value)"
    path = resolve_source_file(ev.get("Filename"), files)
    if path is None:
        return "FILE_NOT_FOUND", f"The cited file '{ev.get('Filename')}' is not among this article's files"
    pages = document_pages(path)
    if not pages or sum(len(pg["norm"]) for pg in pages) < 200:
        return "NO_TEXT_LAYER", "The file has no readable text (scanned or image): check by hand"
    source = str(ev.get("Value_Source") or "").upper()
    values = numbers_in(value_text)
    check_value = bool(values) and source not in ("CALCULATED", "DIGITIZED")
    stated = _first_int(ev.get("PDF_Page")) if len(pages) > 1 else None
    found = _excerpt_pages(pages, str(ev.get("Short_Excerpt") or ""))

    def has_value(numset: set) -> bool:
        return any(_num_key(v) in numset or _num_key(abs(v)) in numset for v in values)

    if found:
        where = ", ".join(str(p) for p in found[:5])
        if check_value:
            excerpt_nums = {_num_key(v) for v in numbers_in(ev.get("Short_Excerpt"))}
            if not has_value(excerpt_nums) and not any(has_value(pages[p - 1]["numbers"]) for p in found):
                return "VALUE_NOT_IN_SOURCE", f"Excerpt found (page {where}) but the value '{value_text}' is not in it"
        if stated is None or stated in found:
            return "OK", f"Excerpt found{'' if len(pages) == 1 else f' on page {where}'}"
        return "OK_OTHER_PAGE", f"Excerpt found on page {where}, not on the cited page {stated}"
    if check_value:
        value_pages = [i + 1 for i, pg in enumerate(pages) if has_value(pg["numbers"])]
        if stated is not None and stated in value_pages:
            return "VALUE_ON_PAGE", "Excerpt not found verbatim, but the value is on the cited page"
        if value_pages:
            return "EXCERPT_NOT_FOUND", f"Excerpt not found; the value appears on page(s) {', '.join(str(p) for p in value_pages[:6])}"
        return "NOT_FOUND", f"Neither the excerpt nor the value '{value_text}' was found in '{path.name}'"
    if is_missing_val(ev.get("Short_Excerpt")):
        return "NO_EXCERPT", "No excerpt given"
    return "EXCERPT_NOT_FOUND", "Excerpt not found in the file"


def _unit_of(col: str) -> str:
    m = re.search(r"\(([^()]*)\)\s*$", col)
    return m.group(1).strip().lower() if m else ""


def check_value_rules(col: str, val: Any) -> Optional[str]:
    """Local validation rule broken by one Database value, or None."""
    if is_missing_val(val) or col in QUALITY_SKIP_COLUMNS:
        return None
    sval = str(val).strip()
    low = col.lower()
    kind = COLUMN_KINDS.get(col, "text")
    if low == "doi":
        return None if re.search(r"10\.\d{4,9}/\S+", sval) else f"'{sval}' does not look like a DOI (10.xxxx/...)"
    if kind == "yesno":
        return None if _match_norm(sval) in YES_NO_VALUES else f"expected Yes or No, got '{sval[:60]}'"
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


def _values_agree(col: str, a: Any, b: Any) -> bool:
    ma, mb = is_missing_val(a), is_missing_val(b)
    if ma or mb:
        return ma and mb
    na, nb = numbers_in(a), numbers_in(b)
    if COLUMN_KINDS.get(col) == "number" and na and nb:
        return len(na) == len(nb) and all(abs(x - y) <= max(1e-9, 1e-3 * max(abs(x), abs(y))) for x, y in zip(na, nb))
    ta, tb = _match_norm(a), _match_norm(b)
    if ta == tb:
        return True
    wa, wb = set(ta.split()), set(tb.split())
    return bool(wa | wb) and len(wa & wb) / float(len(wa | wb)) >= 0.6


def _comparable(col: str, a: Any, b: Any) -> bool:
    if col in QUALITY_SKIP_COLUMNS or col.startswith("_"):
        return False
    if COLUMN_KINDS.get(col, "text") == "text" and max(len(str(a or "")), len(str(b or ""))) > 80:
        return False  # long free text: wording differs between extractors without being an error
    return True


def expand_extra_columns(rec: Dict[str, Any]) -> None:
    """Turns the schema's Extra_Columns list into ordinary columns (auto-created columns)."""
    extra = rec.pop("Extra_Columns", None)
    if not isinstance(extra, list):
        return
    for item in extra:
        if isinstance(item, dict):
            name = str(item.get("Column_Name") or "").strip()
            if name and name not in rec and not is_missing_val(item.get("Value")):
                rec[name] = item.get("Value")


def prepare_records(pdata: Dict[str, Any]) -> List[Dict[str, Any]]:
    db = [r for r in _as_dict_list(pdata.get("Database"))]
    article_cols = [c for c in CANONICAL_HEADERS_DATABASE if c.lower() in ARTICLE_LEVEL_COLUMN_KEYS]
    for rec in db:
        expand_extra_columns(rec)
    if db:
        first_vals = {c: db[0].get(c) for c in article_cols if not is_missing_val(db[0].get(c))}
        for rec in db:
            for c, v in first_vals.items():
                if is_missing_val(rec.get(c)):
                    rec[c] = v
    for idx, rec in enumerate(db, 1):
        if not _record_label(rec):
            rec["Record_Label"] = str(rec.get("Original_Code") or rec.get("Record_ID") or f"record {idx}")
    pdata["Database"] = db
    return db


def match_records(db_a: List[Dict[str, Any]], db_b: List[Dict[str, Any]]):
    """Pairs the records of two extractions: same label first, then the most similar values."""
    pairs, used_b = [], set()
    by_label: Dict[str, int] = {}
    for j, rb in enumerate(db_b):
        by_label.setdefault(_match_norm(_record_label(rb)), j)
    rest_a = []
    for ra in db_a:
        j = by_label.get(_match_norm(_record_label(ra)))
        if j is not None and j not in used_b:
            pairs.append((ra, db_b[j]))
            used_b.add(j)
        else:
            rest_a.append(ra)
    only_a = []
    for ra in rest_a:
        best_j, best_score = None, 0.0
        for j, rb in enumerate(db_b):
            if j in used_b:
                continue
            cols = [c for c in set(ra) | set(rb) if _comparable(c, ra.get(c), rb.get(c))
                    and not (is_missing_val(ra.get(c)) and is_missing_val(rb.get(c)))]
            if len(cols) < 2:
                continue
            score = sum(1 for c in cols if _values_agree(c, ra.get(c), rb.get(c))) / float(len(cols))
            if score > best_score:
                best_j, best_score = j, score
        if best_j is not None and best_score >= 0.5:
            pairs.append((ra, db_b[best_j]))
            used_b.add(best_j)
        else:
            only_a.append(ra)
    only_b = [rb for j, rb in enumerate(db_b) if j not in used_b]
    return pairs, only_a, only_b


def new_issue(check_type: str, rec: Dict[str, Any], col: str, value_a: Any, detail: str, value_b: Any = "NaN") -> Dict[str, Any]:
    return {"type": check_type, "rec": rec, "label": _record_label(rec), "col": col, "value_a": value_a,
            "value_b": value_b, "detail": detail, "resolution": "NOT_REVIEWED", "final": value_a}


def compare_extractions(pdata: Dict[str, Any], pdata_b: Dict[str, Any], model_b: str) -> List[Dict[str, Any]]:
    db_a = pdata["Database"]
    db_b = prepare_records(pdata_b)
    pairs, only_a, only_b = match_records(db_a, db_b)
    issues: List[Dict[str, Any]] = []
    compared = agreed = 0
    for ra, rb in pairs:
        cols = [c for c in dict.fromkeys(list(ra) + list(rb)) if _comparable(c, ra.get(c), rb.get(c))]
        for col in cols:
            a, b = ra.get(col, "NaN"), rb.get(col, "NaN")
            if is_missing_val(a) and is_missing_val(b):
                continue
            compared += 1
            if _values_agree(col, a, b):
                agreed += 1
            else:
                issues.append(new_issue("DUAL_DISAGREEMENT", ra, col, a, "The two extractors disagree", value_b=b))
    for ra in only_a:
        issues.append(new_issue("ONLY_IN_FIRST", ra, "*", "record", f"Record found only by the first extractor ({model_b} did not find it)"))
    ev_b = _as_dict_list(pdata_b.get("Evidence"))
    for rb in only_b:
        old_id = str(rb.get("Record_ID") or "")
        rb["Record_ID"] = f"B-{old_id or len(db_a) + 1}"
        rb["_from_second"] = True
        db_a.append(rb)
        for ev in ev_b:
            if (old_id and str(ev.get("Record_ID") or "") == old_id) or _record_label(ev) == _record_label(rb):
                pdata["Evidence"].append(dict(ev, Record_ID=rb["Record_ID"], Record_Label=_record_label(rb)))
        issues.append(new_issue("ONLY_IN_SECOND", rb, "*", "record", f"Record found only by the second extractor ({model_b})"))
    pdata["_dual"] = {"model": model_b, "compared": compared, "agreed": agreed,
                      "only_first": len(only_a), "only_second": len(only_b)}
    pct = f"{100.0 * agreed / compared:.1f}%" if compared else "n/a"
    _log_ok(f"Double extraction: {agreed}/{compared} values agree ({pct}) · "
            f"{len(only_a)} record(s) only in the 1st · {len(only_b)} only in the 2nd")
    return issues


def source_and_rule_checks(pdata: Dict[str, Any], files: List[Path]) -> List[Dict[str, Any]]:
    """Runs the local source check on every Evidence entry and the validation rules on every value."""
    db = pdata["Database"]
    by_id = {str(r.get("Record_ID") or ""): r for r in db if r.get("Record_ID")}
    by_label = {_record_label(r): r for r in db if _record_label(r)}
    issues: List[Dict[str, Any]] = []
    counts: Dict[str, int] = {}
    for ev in pdata["Evidence"]:
        status, note = check_evidence(ev, files)
        ev["Auto_Check"], ev["Auto_Check_Note"] = status, note
        counts[status] = counts.get(status, 0) + 1
        if status not in REVIEW_TRIGGER_CHECKS:
            continue
        rec = by_label.get(_record_label(ev)) or by_id.get(str(ev.get("Record_ID") or ""))
        col = str(ev.get("Column_Name") or "")
        if rec is None or not col or is_missing_val(rec.get(col)):
            continue
        if not _values_agree(col, rec.get(col), ev.get("Recorded_Value")) and not _values_agree(col, rec.get(col), ev.get("Original_Value")):
            continue  # the evidence describes an older value of this cell
        issues.append(new_issue("VALUE_NOT_IN_SOURCE", rec, col, rec.get(col), f"Source check: {note}"))
    for rec in db:
        for col, val in list(rec.items()):
            msg = check_value_rules(col, val)
            if msg:
                issues.append(new_issue("RULE_VIOLATION", rec, col, val, msg))
    if counts:
        summary = ", ".join(f"{k} {v}" for k, v in sorted(counts.items(), key=lambda x: -x[1]))
        _log_ok(f"Source check of {len(pdata['Evidence'])} evidence item(s): {summary}")
    return issues


def merge_issues(issues: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """One issue per (record, column): the most important type, with the details of all checks."""
    merged: Dict[Tuple[int, str], Dict[str, Any]] = {}
    for iss in sorted(issues, key=lambda i: ISSUE_PRIORITY.get(i["type"], 9)):
        key = (id(iss["rec"]), iss["col"])
        if key in merged:
            if iss["detail"] not in merged[key]["detail"]:
                merged[key]["detail"] += f"; {iss['detail']}"
        else:
            merged[key] = iss
    return list(merged.values())


def _compact_record(rec: Dict[str, Any]) -> str:
    keep = {k: v for k, v in rec.items() if not k.startswith("_") and not is_missing_val(v) and k not in ("QA_Status", "QA_Flags")}
    return json.dumps(keep, ensure_ascii=False)[:1500]


def build_review_instruction(issues: List[Dict[str, Any]]) -> str:
    lines = []
    for iss in issues:
        if iss["col"] == "*":
            lines.append(f'[{iss["id"]}] Record "{iss["label"]}" (whole record) · problem: {iss["detail"]}')
            continue
        second = f' · second extractor: {iss["value_b"]}' if iss["type"] == "DUAL_DISAGREEMENT" else ""
        lines.append(f'[{iss["id"]}] Record "{iss["label"]}" · Column "{iss["col"]}" · current value: {iss["value_a"]}{second} · problem: {iss["detail"]}')
    records = []
    seen = set()
    for iss in issues:
        if id(iss["rec"]) not in seen:
            seen.add(id(iss["rec"]))
            records.append(f'- "{iss["label"]}": {_compact_record(iss["rec"])}')
    rules = ""
    if CUSTOM_VALIDATION_RULES:
        rules = "PROTOCOL RULES THE VALUES MUST FOLLOW:\n" + "\n".join(f"- {r}" for r in CUSTOM_VALIDATION_RULES) + "\n\n"
    return (
        "\n\n================================================================================\n"
        "VERIFICATION REQUEST FOR THIS ARTICLE\n"
        "Data were already extracted from the attached document(s) following the extraction protocol (system instructions), "
        "and automatic checks raised the issues below. For EACH issue, re-read the relevant part of the document(s) and decide:\n"
        "- CONFIRMED: the current value is correct (Final_Value = the current value).\n"
        "- CORRECTED: the correct value is different (Final_Value = the correct value, in the column's unit and format).\n"
        "- SET_NAN: the document does not report this value (Final_Value = \"NaN\").\n"
        "For issues about a whole record (Column_Name \"*\"): CONFIRMED if that record really exists in the document as a distinct "
        "record under the protocol, SET_NAN if it does not (duplicate, merged or not in the article).\n"
        "For every decision give Filename, PDF_Page (page counted in the PDF file) and a VERBATIM Short_Excerpt copied from the document "
        "that supports Final_Value, and a one-sentence Justification. Do not change anything that is not listed.\n\n"
        + rules +
        "Answer ONLY with JSON: {\"Decisions\": [{\"Issue_ID\": \"I-01\", \"Record_Label\": \"...\", \"Column_Name\": \"...\", "
        "\"Action\": \"CONFIRMED | CORRECTED | SET_NAN\", \"Final_Value\": \"...\", \"Justification\": \"...\", \"Filename\": \"...\", "
        "\"PDF_Page\": \"...\", \"Short_Excerpt\": \"...\"}]} with one decision per issue.\n\n"
        "ISSUES:\n" + "\n".join(lines) + "\n\nCURRENT VALUES OF THE RECORDS CONCERNED:\n" + "\n".join(records) + "\n"
    )


def _typed_value(col: str, val: Any) -> Any:
    sval = str(val).strip()
    if is_missing_val(sval):
        return "NaN"
    if COLUMN_KINDS.get(col) == "number" and re.fullmatch(r"-?\d+(?:\.\d+)?", sval):
        return float(sval) if "." in sval else int(sval)
    return sval


def apply_review(pdata: Dict[str, Any], issues: List[Dict[str, Any]], result: Optional[Dict[str, Any]], files: List[Path]) -> None:
    decisions = {str(d.get("Issue_ID") or "").strip(): d for d in _as_dict_list((result or {}).get("Decisions"))}
    for iss in issues:
        dec = decisions.get(iss["id"])
        if not dec:
            continue
        action = str(dec.get("Action") or "").strip().upper()
        rec, col = iss["rec"], iss["col"]
        justification = str(dec.get("Justification") or "").strip()
        if col == "*":
            if action == "SET_NAN":
                iss["resolution"], iss["final"] = "REMOVED", "record removed"
                rec["_remove"] = True
            elif action in ("CONFIRMED", "CORRECTED"):
                iss["resolution"], iss["final"] = "CONFIRMED", "record kept"
            iss["detail"] += f" · Review: {justification}" if justification else ""
            continue
        if action not in ("CONFIRMED", "CORRECTED", "SET_NAN"):
            continue
        final = "NaN" if action == "SET_NAN" else _typed_value(col, dec.get("Final_Value"))
        if action == "CORRECTED" and _values_agree(col, final, rec.get(col)):
            action = "CONFIRMED"
        if action == "CONFIRMED":
            final = rec.get(col, "NaN")
        rec[col] = final
        iss["final"] = final
        iss["resolution"] = {"CONFIRMED": "CONFIRMED", "CORRECTED": "CORRECTED", "SET_NAN": "SET_TO_NAN"}[action]
        if justification:
            iss["detail"] += f" · Review: {justification}"
        if action != "CONFIRMED":
            for old_ev in pdata["Evidence"]:
                if str(old_ev.get("Column_Name") or "") == col and (
                        _record_label(old_ev) == _record_label(rec)
                        or (rec.get("Record_ID") and str(old_ev.get("Record_ID") or "") == str(rec.get("Record_ID")))):
                    old_ev["Verification_Status"] = "SUPERSEDED"
                    old_ev["Pending_Issue"] = f"Superseded by the verification pass ({iss['resolution']})"
        if action != "SET_NAN":
            ev = {
                "Record_ID": rec.get("Record_ID", ""), "Record_Label": _record_label(rec), "Column_Name": col,
                "Original_Value": str(final), "Recorded_Value": str(final), "Value_Source": "TEXT",
                "Filename": dec.get("Filename") or "NaN", "PDF_Page": dec.get("PDF_Page") or "NaN",
                "Short_Excerpt": dec.get("Short_Excerpt") or "NaN",
                "Pending_Issue": f"Set by the verification pass ({iss['resolution']}): {justification}"[:300],
            }
            ev["Auto_Check"], ev["Auto_Check_Note"] = check_evidence(ev, files)
            pdata["Evidence"].append(ev)
            if ev["Auto_Check"] in REVIEW_TRIGGER_CHECKS:
                iss["resolution"] += "_UNSUPPORTED"
                iss["detail"] += f" · The review's own excerpt failed the source check ({ev['Auto_Check_Note']})"
        broken = check_value_rules(col, final)
        if broken:
            iss["resolution"] += "_STILL_INVALID"
            iss["detail"] += f" · Still breaks a rule: {broken}"


def finish_quality(pdata: Dict[str, Any], issues: List[Dict[str, Any]]) -> None:
    """Writes QA_Status / QA_Flags on every record and the rows of the Quality_Checks sheet."""
    pdata["_removed_labels"] = [_record_label(r) for r in pdata["Database"] if r.get("_remove")]
    pdata["Database"] = [r for r in pdata["Database"] if not r.get("_remove")]
    unresolved_states = ("NOT_REVIEWED", "NOT_REVIEWED_LIMIT")
    per_rec: Dict[int, List[Dict[str, Any]]] = {}
    for iss in issues:
        per_rec.setdefault(id(iss["rec"]), []).append(iss)
    for rec in pdata["Database"]:
        rec_issues = per_rec.get(id(rec), [])
        open_issues = [i for i in rec_issues if i["resolution"] in unresolved_states
                       or i["resolution"].endswith(("_STILL_INVALID", "_UNSUPPORTED"))]
        if open_issues:
            rec["QA_Status"] = "FLAGGED"
            rec["QA_Flags"] = "; ".join(f"{i['type']}: {i['col']}" for i in open_issues)[:500]
        elif rec_issues:
            rec["QA_Status"] = "REVIEWED"
            rec["QA_Flags"] = "; ".join(f"{i['resolution']}: {i['col']}" for i in rec_issues)[:500]
        else:
            rec["QA_Status"] = "OK"
            rec["QA_Flags"] = "NaN"
        rec.pop("_from_second", None)
    pdata["_quality_rows"] = [{
        "Record_Label": iss["label"], "Column_Name": iss["col"], "Check_Type": iss["type"],
        "Value_Extractor_A": iss["value_a"], "Value_Extractor_B": iss["value_b"], "Final_Value": iss["final"],
        "Resolution": iss["resolution"], "Detail": iss["detail"][:600],
    } for iss in issues]


class ExtractionContext:
    """Everything needed to call the AI for one run, plus the quality options chosen by the user."""

    def __init__(self, args: Any, api_key: str, gemini_client: Any, system_prompt: str, rate_limiter: RateLimiter, fallback_list: List[str]):
        self.args = args
        self.api_key = api_key
        self.client = gemini_client
        self.system_prompt = system_prompt
        self.rate_limiter = rate_limiter
        self.fallbacks = fallback_list
        self.review = bool(args.review)
        self.second_model = (args.second_model or "").strip()
        if self.second_model == args.model:
            self.second_model = ""
        self.second_limiter: Optional[RateLimiter] = None
        if self.second_model:
            # Each Gemini free-tier model has its own per-minute and per-day quota: the second extractor
            # gets its own limiter (and state file), so it neither slows down nor stops the main extraction.
            self.second_limiter = RateLimiter(rpm=args.rpm, tpm=args.tpm, daily_limit=args.daily_limit,
                                              state_file=str(Path(args.state_file).with_suffix(".second.json")))

    def call(self, batch: List[Tuple[Path, List[Path]]], extra: str = "", schema_key: str = "main", review_mode: bool = False,
             second: bool = False) -> Optional[Dict[str, Any]]:
        a = self.args
        if second:
            return process_batch(a.provider, self.api_key, self.client, self.second_model, batch, self.system_prompt,
                                 self.second_limiter, a.base_url, a.timeout_sec, [], extra_instruction=extra,
                                 schema_key=schema_key, review_mode=review_mode, stop_run_when_exhausted=False)
        return process_batch(a.provider, self.api_key, self.client, a.model, batch, self.system_prompt, self.rate_limiter,
                             a.base_url, a.timeout_sec, self.fallbacks, extra_instruction=extra, schema_key=schema_key,
                             review_mode=review_mode)


def finalize_article(ctx: ExtractionContext, pdata: Dict[str, Any], main_path: Path, supps: List[Path]) -> Dict[str, Any]:
    """Completes the article's records, then runs the quality checks (and the optional second extraction
    and review). Requests are only spent where they are needed, to respect free-tier daily quotas."""
    batch = [(main_path, supps)]
    files = [main_path] + list(supps)
    pdata = complete_missing_records(pdata, main_path, lambda extra: ctx.call(batch, extra, "continuation"))
    pdata["_model_a"] = LAST_USED_MODEL
    scr = _main_screening_entry(pdata, main_path)
    if str(scr.get("Screening_Category") or "Included").strip().lower() in ("out of scope", "review", "duplicate"):
        return pdata
    pdata["Evidence"] = _as_dict_list(pdata.get("Evidence"))
    prepare_records(pdata)
    if not pdata["Database"]:
        return pdata

    issues: List[Dict[str, Any]] = []
    if ctx.second_model and ctx.second_model not in EXHAUSTED_MODELS:
        if ctx.second_limiter.can_make_request() and not PAUSE_REQUESTED:
            _log_step("Quality · Double extraction", f"Second, independent extraction with {_accent(ctx.second_model)}...")
            pdata_b = ctx.call(batch, second=True)
            if pdata_b:
                pdata_b = complete_missing_records(pdata_b, main_path, lambda extra: ctx.call(batch, extra, "continuation", second=True))
                issues += compare_extractions(pdata, pdata_b, ctx.second_model)
            else:
                _log_warn("Second extraction unavailable for this article", "The article is kept with a single extraction.")
        else:
            _log_warn(f"Daily limit reached for the second model '{ctx.second_model}'", "Continuing with single extraction.")
    if ctx.second_model and ctx.second_model in EXHAUSTED_MODELS and not pdata.get("_dual"):
        pdata["_dual"] = {"model": f"{ctx.second_model} (quota exhausted)", "compared": 0, "agreed": 0}

    issues += source_and_rule_checks(pdata, files)
    issues = merge_issues(issues)
    for n, iss in enumerate(issues, 1):
        iss["id"] = f"I-{n:02d}"

    if issues:
        to_review = issues[:MAX_REVIEW_ISSUES]
        for iss in issues[MAX_REVIEW_ISSUES:]:
            iss["resolution"] = "NOT_REVIEWED_LIMIT"
        if ctx.review and not PAUSE_REQUESTED and ctx.rate_limiter.can_make_request():
            _log_step("Quality · Review", f"{len(to_review)} flagged value(s) sent back to the AI for verification (1 request)...")
            result = ctx.call(batch, build_review_instruction(to_review), "review", review_mode=True)
            if result:
                apply_review(pdata, to_review, result, files)
                n_done = sum(1 for i in to_review if i["resolution"] not in ("NOT_REVIEWED", "NOT_REVIEWED_LIMIT"))
                n_fixed = sum(1 for i in to_review if i["resolution"].startswith(("CORRECTED", "SET_TO_NAN", "REMOVED")))
                _log_ok(f"Review: {n_done}/{len(to_review)} issue(s) decided · {n_fixed} value(s) corrected")
            else:
                _log_warn("Review request failed", "Flagged values are kept and marked FLAGGED for human audit.")
        elif ctx.review:
            _log_warn("Review skipped (daily limit or pause)", "Flagged values are marked FLAGGED for human audit.")
    finish_quality(pdata, issues)
    return pdata


def build_audit_lessons_block(excel_path: str) -> str:
    """Prompt block with the corrections reviewers made in the project's Audit sheet (few-shot feedback)."""
    if not os.path.exists(excel_path):
        return ""
    wb = None
    try:
        wb = openpyxl.load_workbook(excel_path, read_only=False)
        feedback = audit_feedback(wb)
    except Exception:
        return ""
    finally:
        if wb is not None:
            try:
                wb.close()
            except Exception:
                pass
    lessons = feedback.get("lessons") or []
    if not lessons:
        return ""
    _log_ok(f"Using {len(lessons)} lesson(s) from the human audit of earlier extractions")
    return (
        "\n\n================================================================================\n"
        "LESSONS FROM THE HUMAN AUDIT OF EARLIER EXTRACTIONS IN THIS PROJECT\n"
        "Reviewers checked earlier extractions against the articles and found these errors. Do not repeat them:\n"
        + "\n".join(f"- {lesson}" for lesson in lessons) + "\n"
    )


def main():
    signal.signal(signal.SIGINT, _handle_pause_signal)
    signal.signal(signal.SIGTERM, _handle_pause_signal)

    parser = argparse.ArgumentParser(description="Automated Academic Data Extractor (Multi-Provider AI + Excel workbook)")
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
    parser.add_argument("--audit-sample", action="store_true")
    parser.add_argument("--audit-percent", type=int, default=AUDIT_SAMPLE_PERCENT)
    parser.add_argument("--audit-seed", type=int, default=42)
    parser.add_argument("--single-file", type=str, default=None)
    parser.add_argument("--trim-references", dest="trim_references", action="store_true", default=True)
    parser.add_argument("--no-trim-references", dest="trim_references", action="store_false")
    parser.add_argument("--review", dest="review", action="store_true", default=True,
                        help="Send values flagged by the automatic checks back to the AI (at most 1 request per article).")
    parser.add_argument("--no-review", dest="review", action="store_false")
    parser.add_argument("--second-model", type=str, default="",
                        help="Double extraction: a second model extracts each article independently and the answers are compared.")
    parser.add_argument("--audit-lessons", dest="audit_lessons", action="store_true", default=True,
                        help="Add the corrections from the workbook's Audit sheet to the prompt.")
    parser.add_argument("--no-audit-lessons", dest="audit_lessons", action="store_false")
    parser.add_argument("--no-structured-output", action="store_true",
                        help="Do not send the response JSON schema to the provider (plain JSON mode).")
    args = parser.parse_args()
    if args.no_structured_output:
        STRUCTURED_OUTPUT_OFF.add("*")

    global TRIM_PDF_REFERENCES
    TRIM_PDF_REFERENCES = bool(args.trim_references)

    if args.audit_sample:
        sample_human_verification(excel_path=args.output, seed=args.audit_seed, percent=args.audit_percent)
        return

    if args.reset_state and os.path.exists(args.state_file):
        os.remove(args.state_file)
        print(f"[Reset] Removed previous state file '{args.state_file}'.")

    if args.base_url and not validate_http_url(args.base_url):
        print("ERROR: --base-url must be a valid http:// or https:// URL.")
        sys.exit(1)

    env_key_name = PROVIDER_ENV_KEYS.get(args.provider, "GEMINI_API_KEY")
    api_key = os.environ.get(env_key_name)
    if not api_key and args.provider == "custom" and any(h in (args.base_url or "").lower() for h in ("localhost", "127.0.0.1")):
        api_key = "local-no-key"
    if not api_key:
        print(f"ERROR: {env_key_name} not found. Configure it in launcher Option [5] or .env.")
        sys.exit(1)

    start_dt = parse_schedule_time(args.start_at) if args.start_at else None
    stop_dt = parse_schedule_time(args.stop_at, reference=start_dt or datetime.datetime.now()) if args.stop_at else None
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
    if args.audit_lessons:
        system_prompt += build_audit_lessons_block(args.output)
    fallback_list = [m.strip() for m in (args.fallback_models or "").split(",") if m.strip()]
    ctx = ExtractionContext(args, api_key, gemini_client, system_prompt, rate_limiter, fallback_list)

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
    for mp in main_papers:
        if mp.name in rate_limiter.state["processed_files"]:
            already_done += 1
        elif args.retry_failed_only and mp.name not in failed_map:
            continue
        else:
            pending_papers.append(mp)
    if args.max_articles and args.max_articles > 0:
        pending_papers = pending_papers[:args.max_articles]

    batches = build_smart_batches(pending_papers, main_to_supps, len(system_prompt), max(1, args.batch_size), args.max_batch_mb, args.max_batch_tokens)

    _banner(
        "ALDET  ·  DATA EXTRACTION RUNNING",
        "Press Ctrl+C anytime to pause safely · progress saved per article",
        badge=args.provider.upper(),
    )
    print()
    print(f"    {_dim('AI Engine   ')} {_bold(args.provider.upper())} {_dim('→')} {_brand(args.model)}   {_dim('(Fallback: ' + (', '.join(fallback_list) if fallback_list else 'Disabled') + ')')}")
    print(f"    {_dim('Queue       ')} {_ok(f'{already_done} done')}  {_dim('·')}  {_bold(f'{len(pending_papers)} queued')}  {_dim(f'({len(batches)} batch(es))')}")
    print(f"    {_dim('Output      ')} {args.output}  {_dim('(+ .csv copy)')}")
    checks = ["source check", "validation rules"]
    if ctx.second_model:
        checks.append(f"double extraction with {ctx.second_model}")
    if ctx.review:
        checks.append("AI review of flagged values")
    print(f"    {_dim('Checks      ')} {', '.join(checks)}")
    print()
    print(_divider())

    processed_count = 0
    failed_session: List[Tuple[str, str]] = []
    batches_completed = 0
    session_start_t = time.time()
    skipped_for_retry: List[Tuple[Path, List[Path]]] = []
    total_session_articles = len(pending_papers)
    total_batches = len(batches)
    target_total = (already_done + total_session_articles) if (args.max_articles and args.max_articles > 0) else len(main_papers)
    stop_reason = "completed"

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

    for b_idx, batch in enumerate(batches, 1):
        if gemini_client is not None:
            release_gemini_uploads(gemini_client)
        if PAUSE_REQUESTED:
            stop_reason = "paused"
            break
        if stop_dt and datetime.datetime.now() >= stop_dt:
            stop_reason = "scheduled_stop"
            break
        if not rate_limiter.can_make_request():
            stop_reason = "daily_limit"
            break

        print()
        print(f"  {_bold(f'BATCH {b_idx}/{total_batches}')}   {_overall_progress_line(batches_completed)}")
        for p_idx, (m_path, s_paths) in enumerate(batch, 1):
            s_list = ", ".join(sanitize_filename_for_upload(s.name) for s in s_paths) if s_paths else "None"
            print(f"    {_dim(f'Article {p_idx}:')} {_bold(sanitize_filename_for_upload(m_path.name))}   {_dim(f'(Supplements: {s_list})')}")
        print()

        try:
            batch_ext = process_batch(args.provider, api_key, gemini_client, args.model, batch, system_prompt, rate_limiter, args.base_url, args.timeout_sec, fallback_list)
            if not batch_ext:
                reason = LAST_API_ERROR or "AI provider returned an empty or failed response"
                if len(batch) > 1:
                    _log_warn(f"Batch {b_idx} did not complete ({reason[:120]})", "Queued these articles to be retried individually at the end of the run.")
                    skipped_for_retry.extend(batch)
                else:
                    fn0 = batch[0][0].name
                    record_failed_file(args.failed_file, fn0, reason)
                    failed_session.append((fn0, reason))
                    _log_err(f"Failed: '{sanitize_filename_for_upload(fn0)}'", f"{reason} (Saved to failed log — retry later via Option [3])")
                continue

            per_paper = split_batch_extraction_by_paper(batch_ext, batch)
            for main_path, supps in batch:
                fn = main_path.name
                pdata = per_paper.get(fn, {})
                if not pdata.get("Screening") and not pdata.get("Database") and len(batch) > 1:
                    _log_warn(f"No data returned for '{sanitize_filename_for_upload(fn)}' in batch", "Queued for an individual retry.")
                    skipped_for_retry.append((main_path, supps))
                    continue
                try:
                    pdata = finalize_article(ctx, pdata, main_path, supps)
                finally:
                    if gemini_client is not None:
                        release_gemini_uploads(gemini_client)
                _log_step("Step 3/3 · Saving", f"Writing '{sanitize_filename_for_upload(fn)}' to Excel & CSV...")
                excel_manager.append_data(pdata, main_path, supps, model_used=pdata.get("_model_a") or LAST_USED_MODEL or f"{args.provider} / {args.model}")
                rate_limiter.state["processed_files"][fn] = datetime.datetime.now().isoformat()
                rate_limiter.state["last_completed_article"] = fn
                rate_limiter.save_state()
                clear_failed_file(args.failed_file, fn)
                processed_count += 1
                n_rec = len(pdata.get("Database", []))
                _log_ok(f"Saved '{sanitize_filename_for_upload(fn)}' — {_bold(f'{n_rec} record(s)')} written")

            batches_completed += 1
            print(f"  {_dim(f'Batch {b_idx}/{total_batches} finished')}  {_overall_progress_line(batches_completed)}")
            print(_divider())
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

    if skipped_for_retry and not PAUSE_REQUESTED:
        print()
        print(f"  {_bold(f'INDIVIDUAL RETRY PHASE')}  {_dim(f'({len(skipped_for_retry)} article(s) being retried one-by-one)')}")
        print(_divider())
        for main_path, supps in skipped_for_retry:
            if gemini_client is not None:
                release_gemini_uploads(gemini_client)
            if PAUSE_REQUESTED:
                stop_reason = "paused"
                break
            if stop_dt and datetime.datetime.now() >= stop_dt:
                stop_reason = "scheduled_stop"
                break
            if not rate_limiter.can_make_request():
                stop_reason = "daily_limit"
                break
            fn = main_path.name
            if fn in rate_limiter.state["processed_files"]:
                continue
            print(f"\n    {_dim('Retrying individually:')} {_bold(sanitize_filename_for_upload(fn))}")
            try:
                single_ext = process_batch(args.provider, api_key, gemini_client, args.model, [(main_path, supps)], system_prompt, rate_limiter, args.base_url, args.timeout_sec, fallback_list)
                if single_ext:
                    try:
                        single_ext = finalize_article(ctx, single_ext, main_path, supps)
                    finally:
                        if gemini_client is not None:
                            release_gemini_uploads(gemini_client)
                    _log_step("Step 3/3 · Saving", f"Writing '{sanitize_filename_for_upload(fn)}' to Excel & CSV...")
                    excel_manager.append_data(single_ext, main_path, supps, model_used=single_ext.get("_model_a") or LAST_USED_MODEL or f"{args.provider} / {args.model}")
                    rate_limiter.state["processed_files"][fn] = datetime.datetime.now().isoformat()
                    rate_limiter.save_state()
                    clear_failed_file(args.failed_file, fn)
                    processed_count += 1
                    n_rec = len(single_ext.get("Database", []))
                    _log_ok(f"Recovered '{sanitize_filename_for_upload(fn)}' — {_bold(f'{n_rec} record(s)')} saved")
                else:
                    reason = LAST_API_ERROR or "Individual retry returned no data"
                    record_failed_file(args.failed_file, fn, reason)
                    failed_session.append((fn, reason))
                    _log_err(f"Still failed: '{sanitize_filename_for_upload(fn)}'", reason)
            except Exception as e:
                cat, detail = describe_api_error(e)
                record_failed_file(args.failed_file, fn, f"{cat}: {detail}")
                failed_session.append((fn, f"{cat}: {detail}"))
                _log_err(f"Failed: '{sanitize_filename_for_upload(fn)}' ({cat})", detail)

    if gemini_client is not None:
        release_gemini_uploads(gemini_client)
    remaining_total = sum(1 for m in main_papers if m.name not in rate_limiter.state["processed_files"])
    stopped_early = PAUSE_REQUESTED or (stop_dt and datetime.datetime.now() >= stop_dt) or stop_reason in ("paused", "scheduled_stop", "daily_limit")
    all_completed = (len(main_papers) > 0 and remaining_total == 0 and not stopped_early)
    pilot_completed = (bool(args.max_articles and args.max_articles > 0) and processed_count >= len(pending_papers) and processed_count > 0 and not stopped_early)

    elapsed_total = time.time() - session_start_t
    e_mins, e_secs = divmod(int(elapsed_total), 60)
    e_hrs, e_mins = divmod(e_mins, 60)
    elapsed_str = f"{e_hrs}h {e_mins:02d}m {e_secs:02d}s" if e_hrs else (f"{e_mins}m {e_secs:02d}s" if e_mins else f"{e_secs}s")

    status_titles = {
        "completed": ("EXTRACTION SESSION COMPLETE", "All queued batches finished", "DONE"),
        "paused": ("EXTRACTION PAUSED SAFELY", "All completed articles are saved — resume anytime via Option [3]", "PAUSED"),
        "scheduled_stop": ("SCHEDULED STOP TIME REACHED", "Progress saved — resume anytime via Option [3]", "SCHEDULED"),
        "daily_limit": ("DAILY API LIMIT REACHED", "Progress saved — resume tomorrow or switch model/plan in Option [5]", "QUOTA"),
    }
    st_title, st_sub, st_badge = status_titles.get(stop_reason, status_titles["completed"])
    _banner(st_title, st_sub, badge=st_badge)
    print()
    print(f"    {_dim('Progress    ')} {render_progress_bar(len(main_papers) - remaining_total, len(main_papers))}")
    print(f"    {_dim('This Run    ')} {_ok(f'{processed_count} extracted')}  {_dim('·')}  {_err(f'{len(failed_session)} failed') if failed_session else _dim('0 failed')}  {_dim('·')}  {_dim(f'{remaining_total} remaining')}  {_dim(f'· Elapsed {elapsed_str}')}")
    print(f"    {_dim('Output      ')} {args.output}  {_dim('(+ .csv copy)')}")

    if failed_session:
        print()
        print(f"    {_err('Failed Articles (saved for easy retry):')}")
        for f_name, f_reason in failed_session[:10]:
            print(f"      {_err('✗')} {_bold(sanitize_filename_for_upload(f_name))}")
            print(f"        {_dim(f_reason[:140])}")
        if len(failed_session) > 10:
            print(f"      {_dim(f'... and {len(failed_session) - 10} more (see {args.failed_file})')}")
        print(f"    {_dim('Tip: Run Option [3] -> Retry ONLY failed articles to re-process them.')}")

    print()
    print(_divider())
    if all_completed or pilot_completed:
        sample_human_verification(excel_path=args.output, seed=args.audit_seed, percent=args.audit_percent)
    else:
        print(f"  {_dim(f'Audit sheet will be generated automatically once all articles finish (or anytime via Option [4]).')}")


if __name__ == "__main__":
    main()
'''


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
        "__RESEARCH_DOMAIN__": meta["research_domain"].replace('"""', "'''"),
        "__PROMPT_FILENAME__": meta["prompt_filename"],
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
        "__LOCAL_DICTIONARY_REPR__": repr(build_local_dictionary(meta)),
        "__RESPONSE_SCHEMAS_REPR__": repr(build_response_schemas(meta)),
        "__COLUMN_KINDS_REPR__": repr(build_column_kinds(meta)),
    }.items():
        code = code.replace(placeholder, val)
    return code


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
    op_elements, operational_text = read_prompt_elements(prompt_path)
    meta = parse_prompt_metadata(op_elements, operational_text, prompt_path)
    script_code = render_extractor_script(
        meta,
        excel_override=args.excel_output,
        provider=args.provider,
        model=args.model,
        fallback_models=fallback_models,
        base_url=args.base_url,
        rpm=args.rpm,
        tpm=args.tpm,
        daily_limit=args.daily_limit,
    )
    ast.parse(script_code)

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(script_code, encoding="utf-8")
    try:
        os.chmod(out_path, 0o755)
    except OSError:
        pass

    print()
    print(f"  ✓ Extraction script ready: {out_path}")
    print(f"    Prompt   : {prompt_path.name}  ({len(meta['columns'])} canonical columns)")
    print(f"    Output   : {args.excel_output or meta['excel_filename']}  (Excel + CSV)")
    print(f"    AI Engine: {args.provider.upper()} -> {args.model}  (RPM={args.rpm} · TPM={args.tpm:,} · RPD={args.daily_limit})")
    print(f"    Fallback : {', '.join(fallback_models) if fallback_models else 'Disabled'}")


if __name__ == "__main__":
    main()
