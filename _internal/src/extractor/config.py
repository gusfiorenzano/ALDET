"""
Fixed settings of the engine (batch sizes, output limits, file names) and the job's settings
from extractor.job.CONFIG (provider, model, columns, schema, prompt), plus sheet headers.
"""

from typing import Dict, List

from extractor.job import CONFIG as _JOB


# ==============================================================================
# AI PROVIDER, MODEL & API PLAN RATE CONFIGURATION
# ==============================================================================
DEFAULT_PROVIDER = _JOB["DEFAULT_PROVIDER"]

DEFAULT_MODEL = _JOB["DEFAULT_MODEL"]

DEFAULT_FALLBACK_MODELS: List[str] = _JOB["DEFAULT_FALLBACK_MODELS"]

DEFAULT_BASE_URL = _JOB["DEFAULT_BASE_URL"]

FREE_TIER_RPM = _JOB["FREE_TIER_RPM"]

FREE_TIER_TPM = _JOB["FREE_TIER_TPM"]

FREE_TIER_DAILY_LIMIT = _JOB["FREE_TIER_DAILY_LIMIT"]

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

# Gemini models from strongest to weakest. A reading kept in the article cache is reused only when the
# model that made it is the run's model or a stronger one in this list (a weaker or unlisted model's
# reading is extracted again), and articles extracted by a backup model weaker than the run's model are
# flagged WEAKER_MODEL in Review_Flags.
MODEL_STRENGTH_ORDER = [
    "gemini-4-carbon",
    "gemini-4-neon",
    "gemini-4-hydrogen",
    "gemini-3.8-flash",
    "gemini-3.6-flash",
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
]

# Thinking level asked of Gemini models (minimal, low, medium, high; "" = the model's default).
# "medium" reasons better over tables and articles with many records; it costs time and output
# tokens, not requests. A model that rejects it is asked again with its default.
GEMINI_THINKING_LEVEL = "medium"

# Completeness: when an article has more records identified than returned (output limit hit),
# ALDET asks only for the missing records, RECORDS_PER_CONTINUATION at a time.
RECORDS_PER_CONTINUATION = 8

MAX_CONTINUATION_CALLS = 30

# Record list first: the first request for an article asks only for Screening and the list of every
# record (label per record); the records are then requested a few at a time. Any prompt benefits:
# the AI commits to the full list before spending its output budget on values.
ENUMERATE_FIRST = True

# Review_Flags sheet: values a person should look at (no Evidence, possible unit error, value
# removed by the schema, Evidence that does not support the value, incomplete article).
OUTLIER_FACTOR = 100.0

OUTLIER_MIN_VALUES = 8

# Completeness check: after the first answer, one short request asks the AI to re-read the article and
# list tested formulations missing from its own Records_List (small models tend to stop counting early).
VERIFY_RECORD_LIST = True

# Evidence step after the extraction (extractor/completion.collect_evidence): Evidence the AI gave with
# the records is kept when the article text confirms it, values printed in the article are located by
# ALDET, and only the rest is requested from the AI (unless the run uses --no-ai-evidence), at most
# EVIDENCE_VALUES_PER_CALL values of EVIDENCE_RECORDS_PER_CALL records per request. The AI answers each
# value with a short hint ("1 min|p3|Table 2", about 15 tokens) and ALDET builds the whole Evidence entry.
EVIDENCE_PASS = True

EVIDENCE_RECORDS_PER_CALL = 40

EVIDENCE_VALUES_PER_CALL = 400

# Articles extracted at the same time (--workers). 0 = automatic: one article below
# AUTO_PARALLEL_MIN_RPM, otherwise about one article per 3 requests/min of the plan, so the
# RPM limit, not waiting for each answer, sets the pace.
MAX_PARALLEL_ARTICLES = 8

AUTO_PARALLEL_CAP = 4

# Below this many requests/min, automatic mode extracts one article at a time: parallel articles
# would only split the same small quota and collide on rate-limit waits and retries.
AUTO_PARALLEL_MIN_RPM = 10

# First wait after a busy-server (5xx) error; it doubles on each retry (about 15s, 30s, 60s).
SERVER_BUSY_BACKOFF_BASE_SEC = 15.0

# Articles that failed for a temporary reason (busy server, rate limit, timeout, network,
# broken JSON) are tried again at the end of the run, after a growing pause.
AUTO_RETRY_WAITS_SEC = (30, 90, 180)

HTTP_TIMEOUT_MS = 300000

DEFAULT_INPUT_DIR = "Articles"

STATE_FILE = "_internal/state/extraction_state.json"

FAILED_FILE = "_internal/state/failed_files.json"

EXCEL_OUTPUT = _JOB["EXCEL_OUTPUT"]

RECORD_ID_PREFIX = _JOB["RECORD_ID_PREFIX"]

AUDIT_SAMPLE_PERCENT = _JOB["AUDIT_SAMPLE_PERCENT"]

AUTO_CREATE_NEW_COLUMNS = _JOB["AUTO_CREATE_NEW_COLUMNS"]

EXTRACT_FROM_FIGURES = _JOB["EXTRACT_FROM_FIGURES"]

EXTRACT_FROM_CHARTS = _JOB["EXTRACT_FROM_CHARTS"]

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

SHEET_THEMES = {
    "Summary":    ("4B2C5E", "4B2C5E"),
    "Database":   ("1F4E78", "1F4E78"),
    "Dictionary": ("2E75B6", "2E75B6"),
    "Screening":  ("3B5998", "3B5998"),
    "Evidence":   ("375623", "375623"),
    "Audit":      ("833C0C", "833C0C"),
    "Review_Flags": ("BF8F00", "BF8F00"),
    "Quality_Report": ("7030A0", "7030A0"),
}

CANONICAL_HEADERS_DATABASE = _JOB["CANONICAL_HEADERS_DATABASE"]

COLUMN_SYNONYM_MAP: Dict[str, str] = {}

# Closed schema (Markdown prompt with a | Key | Excel_header | Type | Allowed | Rule | table).
SCHEMA_MODE = _JOB["SCHEMA_MODE"]

SCHEMA_KEY_TO_HEADER: Dict[str, str] = _JOB["SCHEMA_KEY_TO_HEADER"]

SCHEMA_COLUMN_TYPES: Dict[str, str] = _JOB["SCHEMA_COLUMN_TYPES"]

SCHEMA_ALLOWED_VALUES: Dict[str, List[str]] = _JOB["SCHEMA_ALLOWED_VALUES"]

RECORD_ID_STYLE = _JOB["RECORD_ID_STYLE"]

SCHEMA_REQUIRED_IF: Dict[str, str] = _JOB["SCHEMA_REQUIRED_IF"]

# Records that break the schema (type, allowed value, Required_if, unknown key) are sent back to the
# AI with the list of problems, in groups, before anything still wrong is blanked and flagged.
SCHEMA_REPAIR_MAX_CALLS = 3

SCHEMA_REPAIR_RECORDS_PER_CALL = 8

CUSTOM_VALIDATION_RULES = _JOB["CUSTOM_VALIDATION_RULES"]

EMBEDDED_OPERATIONAL_PROMPT = _JOB["EMBEDDED_OPERATIONAL_PROMPT"]

JSON_SCHEMA_INSTRUCTION = _JOB["JSON_SCHEMA_INSTRUCTION"]

# Second-pass (Evidence) rules written in the prompt, sent with each Evidence request.
EVIDENCE_GUIDE = _JOB["EVIDENCE_GUIDE"]

LOCAL_DICTIONARY_ROWS: List[Dict[str, str]] = _JOB["LOCAL_DICTIONARY_ROWS"]

ARTICLE_LEVEL_COLUMN_KEYS = {
    "article_title", "authors", "year", "doi", "article_summary", "journal", "publication_year",
}
