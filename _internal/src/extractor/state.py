"""Values that change while a job runs: command-line options set by engine.main(), the pause
flag, and the Gemini SDK (imported only when the job uses Gemini). Read them as state.NAME."""

import datetime
from typing import Optional

genai = None
types = None
APIError = Exception
# What to do with an article that is already in the spreadsheet (same file, DOI or title):
# skip (default) | replace (the old rows are removed) | version (kept as a new article)
ON_DUPLICATE = "skip"
PAUSE_REQUESTED = False
TRIM_PDF_REFERENCES = True
USE_ARTICLE_CACHE = True
# --no-ai-evidence: Evidence only from the AI's answers and from values ALDET locates in the text;
# no extra AI request for the values left.
AI_EVIDENCE = True
# --wait-for-quota: when a model's daily quota runs out, wait for the provider's daily reset and go on
# with the same model (no backup model), so a long extraction spreads over several days on its own.
WAIT_FOR_QUOTA = False
# --no-screening: every article is extracted; the AI does not judge eligibility (Out of scope, Review,
# Pending) and every main article is written as Included.
SKIP_SCREENING = False
# --tables-as-text: the table pages of each PDF are also sent as aligned text (more tokens, same requests).
TABLES_AS_TEXT = False
# The run's own model (--model); Review_Flags marks articles extracted by a weaker backup model.
MAIN_MODEL = ""
RUN_STOP_AT: Optional[datetime.datetime] = None
