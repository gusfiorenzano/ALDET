"""Settings of the extraction job being run.

Each project's generated script (<project>/_internal/generated_scripts/extract_<prompt>.py) holds
only these values. It calls configure() and then imports extractor.engine, which reads CONFIG while
it loads, so module-level values and default arguments derived from the settings are right.

DEFAULTS are used when the engine is imported without a job (self-test, tools, tests).
"""

from typing import Any, Dict

DEFAULTS: Dict[str, Any] = {
    # AI provider, model and plan limits
    "DEFAULT_PROVIDER": "gemini",
    "DEFAULT_MODEL": "gemini-4-neon",
    "DEFAULT_FALLBACK_MODELS": [],
    "DEFAULT_BASE_URL": "",
    "FREE_TIER_RPM": 6,
    "FREE_TIER_TPM": 180000,
    "FREE_TIER_DAILY_LIMIT": 450,
    # Output and records
    "EXCEL_OUTPUT": "Results/Extracted_Research_Database.xlsx",
    "RECORD_ID_PREFIX": "REC",
    "RECORD_ID_STYLE": "prefix",
    "AUDIT_SAMPLE_PERCENT": 10,
    "AUTO_CREATE_NEW_COLUMNS": False,
    "EXTRACT_FROM_FIGURES": False,
    "EXTRACT_FROM_CHARTS": False,
    # Columns and schema parsed from the prompt
    "CANONICAL_HEADERS_DATABASE": [],
    "SCHEMA_MODE": False,
    "SCHEMA_KEY_TO_HEADER": {},
    "SCHEMA_COLUMN_TYPES": {},
    "SCHEMA_ALLOWED_VALUES": {},
    "SCHEMA_REQUIRED_IF": {},
    "CUSTOM_VALIDATION_RULES": [],
    # Prompt text sent to the AI
    "EMBEDDED_OPERATIONAL_PROMPT": "",
    "JSON_SCHEMA_INSTRUCTION": "",
    "EVIDENCE_GUIDE": "",
    "LOCAL_DICTIONARY_ROWS": [],
}

CONFIG: Dict[str, Any] = dict(DEFAULTS)


def configure(values: Dict[str, Any]) -> None:
    """Sets the job's settings. Call before the first import of extractor.engine."""
    unknown = sorted(set(values) - set(DEFAULTS))
    if unknown:
        raise KeyError(f"unknown extraction setting(s): {', '.join(unknown)}")
    CONFIG.update(values)
