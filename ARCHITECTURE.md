# ALDET architecture

A map of the code, so you can open the one file you need instead of reading everything.
All source code is in `_internal/src/`. One line per module; the module's docstring says more.

## How a run works

```
gui_app.MainWindow ──► launcher.generate_script_from_prompt()
                            │  generate_extractor: reads the prompt (.md/.docx/.txt), parses columns,
                            │  schema and options, writes <project>/_internal/generated_scripts/extract_<prompt>.py
                            ▼
                     generated script (~100 lines: CONFIG = {...} only)
                            │  extractor.job.configure(CONFIG); import extractor.engine; engine.main()
                            ▼
                     extractor.engine.main()  (QProcess child; output read live by gui/page_extraction.py)
                        inputs → documents/uploads → providers (AI) → ai_json → completion
                        → schema → evidence → workbook (Excel + CSV in <project>/Results/)
```

The generated script has no code of its own: to change how extraction works, edit `extractor/`.
Settings that differ per job (provider, model, columns, schema, prompt text) are in `extractor/job.py`
(`DEFAULTS` lists every key).

## Entry points

| File | What |
|---|---|
| `aldet_app.py` | Entry point of the packaged executable; `--aldet-run-script`, `--aldet-self-test` |
| `gui_app.py` | `MainWindow` shell (sidebar, footer, page switching, closing) and app start (`main()`) |
| `ALDET.bat`, `_internal/bin/START_ALDET.sh` | Run from source |
| `_internal/bin/aldet.spec`, `build_release.py` | PyInstaller single-file build (bundles every module under `src/`) |

## Interface (`gui/`)

`gui_app.MainWindow` inherits one class per page; each page's widgets and actions are in its file.

| File | Page / content |
|---|---|
| `gui/theme.py` | Design tokens after Apple's HIG (light and dark sets, following the system appearance; `ALDET_APPEARANCE=light\|dark` forces one), type ramp, Qt stylesheet, palette, app icon |
| `gui/common.py` | Page numbers (`PAGE_*`), step names, cards, error dialog, small widgets, API ping thread |
| `gui/page_projects.py` | Projects: create, open, duplicate, edit, archive |
| `gui/page_home.py` | Home: workflow status and next step |
| `gui/page_requirements.py` | System check: packages, pip install |
| `gui/page_ai_settings.py` | AI & API key: provider, model, plan limits, connection test |
| `gui/page_articles.py` | Articles: add/find files, supplements, PRISMA, file-name cleanup |
| `gui/page_designer.py` | Prompt Designer wizard (topic, columns table, rows, options) |
| `gui/page_editor.py` | Prompt text editor and quality coach |
| `gui/page_extraction.py` | Run Extraction: start/pause the engine process, live log, progress |
| `gui/page_audit.py` | Audit & Results: audit sample, review, column accuracy, prompt improvement |
| `gui/page_hours.py` | Free API Schedule tool |
| `gui/page_manage.py` | Files & Error Logs tool, read cache, diagnostic report |

Dialogs/windows opened from those pages: `location_dialog.py` (data folder), `article_search_dialog.py`
(find articles online), `prisma_dialog.py`, `audit_review.py` + `pdf_viewer.py` (Review Audit; the viewer converts office supplements to PDF with LibreOffice),
`prompt_improve_dialog.py`.

## Back end (no Qt)

| File | What |
|---|---|
| `app_paths.py` | Folder layout (source vs packaged), data folder |
| `projects.py` | One folder per study: `Projects/<name>/` layout, create/copy/archive |
| `launcher.py` | Settings, API keys, providers/models list, prompt discovery, usage summary, script generation call, `ask_ai()` |
| `diagnostics.py` | Error log (`_internal/logs/aldet_error.log`), requirement checks, diagnostic report |
| `prompt_builder.py` | Builds the prompt (.md, or legacy .docx + .txt) from the Designer answers; prompt quality checks |
| `generate_extractor.py` | Prompt parsing → the generated job script |
| `prompt_improver.py` | Proposes better column rules from audit results |
| `api_usage.py` | Daily API use per provider, model and key (`_internal/state/api_usage.json`), daily limit learned from quota errors, reset times (top-right badge) |
| `aldet_shared.py` | Rules shared by the interface and the engine (audit sheet, supplement names, secret redaction, URL checks) |
| `audit_session.py` | Data behind the Review Audit screen (the workbook stays the source of truth) |
| `article_finder.py`, `list_import.py` | Online search (query translated per database, limits, abstracts, PRISMA-S strategy report) and importing article lists |
| `prisma_records.py` | PRISMA counts from the project's search logs |
| `filenames.py` | Safe file names for the Articles folder |

## Extraction engine (`extractor/`)

Imports go only downward in this list (no cycles).

| File | What |
|---|---|
| `job.py` | The job's settings (`CONFIG`), filled by the generated script |
| `state.py` | Values that change during a run: command-line options, pause flag, Gemini SDK. Read as `state.NAME` |
| `util.py` | File hashes, upload-safe names, small helpers |
| `console.py` | Thread-safe `print` (overrides the builtin in every engine module), colours, step logs |
| `config.py` | Engine constants and the job settings as module constants; sheet headers |
| `fields.py` | Missing values, numbers, record labels, Evidence field names |
| `control.py` | API error text, retry decisions, model fallback, Ctrl+C / pause file, scheduled start |
| `ratelimit.py` | Token estimates, back-off, RPM/TPM/RPD `RateLimiter` |
| `inputs.py` | Article inventory (main files vs supplements) and batching |
| `ai_json.py` | Parsing/repairing the AI's JSON; splitting a batch answer per article |
| `documents.py` | PDF text (cleaned, references trimmed), table pages as aligned text, Word/Excel/legacy files, figures, LibreOffice; cached in `_internal/state/.pdf_cache` |
| `article_cache.py` | Complete AI extractions cached per article + prompt |
| `uploads.py` | Gemini Files API uploads, reused across runs |
| `providers.py` | Requests to Gemini / Claude / OpenAI-compatible APIs, context caches, daily-quota wait; `process_batch()` |
| `schema.py` | Schema checks of records (types, allowed values, required-if) and AI repair |
| `evidence.py` | Evidence check against the article text, and locating values in it for Evidence (no AI) |
| `workbook.py` | `ExcelManager`: sheets, styling, summary, Review_Flags, Quality_Report, CSV |
| `progress.py` | Failed-article log, ETA, progress bar |
| `completion.py` | Follow-up requests: missing records, record-list check; Evidence (AI answers kept, values located locally, the rest asked) |
| `engine.py` | `main()`: command line, the run loop, parallel workers, pause/resume, final report |

## Where to change what

- A new AI provider or request option → `extractor/providers.py` (+ `launcher.PROVIDERS` for the interface).
- A new column type or schema rule → `generate_extractor.py` (parsing) and `extractor/schema.py` (checking).
- A new sheet or column in the workbook → `extractor/workbook.py` (headers in `extractor/config.py`).
- A new engine setting per job → add the key to `extractor/job.py` `DEFAULTS`, to `render_extractor_script()` in
  `generate_extractor.py`, and read it in `extractor/config.py`.
- A command-line option of the engine → `extractor/engine.py` `main()`; if other modules read it, keep it in `extractor/state.py`.
- A page of the interface → the `gui/page_*.py` file in the table above.

## Not source code (skip when reading)

`Projects/` (user studies, ignored by git), `<project>/_internal/generated_scripts/` (generated, settings only),
`_internal/state/`, `_internal/logs/`, `_internal/templates/` (starter prompt), `_internal/assets/` (icons),
`__pycache__/`. `README.md` is the user guide; `CHANGELOG.md` holds the release notes.

## Checks

- `QT_QPA_PLATFORM=offscreen python3 _internal/src/aldet_app.py --aldet-self-test` imports every component
  (run by `.githooks/pre-commit`; enable once with `git config core.hooksPath .githooks`).
