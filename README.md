# ALDET — Academic Literature Data Extractor

![Version](https://img.shields.io/badge/Version-v2.6.0-0891B2?style=flat-square)
![Release Stage](https://img.shields.io/badge/Release_Stage-Beta-38BDF8?style=flat-square)
![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat-square)
![GUI](https://img.shields.io/badge/GUI-PySide6--Essentials-41CD52?style=flat-square)
![Vibe-Coded](https://img.shields.io/badge/Vibe--Coded-8B5CF6?style=flat-square)
![License](https://img.shields.io/badge/License-MIT-10B981?style=flat-square)

**ALDET** (**Academic Literature Data Extractor**) is a cross-disciplinary desktop application for designing structured literature data extraction protocols across **any academic field** (Humanities, Social Sciences, Medicine, Biological Sciences, Exact Sciences, Engineering, Law, Economics, etc.) and running automated multi-provider AI extraction into an auditable **Excel workbook** (data, evidence, automatic quality checks and human audit) plus a UTF-8 **`.csv` export**.

> **Development Note:** This project was **vibe-coded** — designed iteratively through human-in-the-loop research workflows, testing, and prompt/code refinement.

---

## What's New in v2.6.0 (Beta)

Built around the free Gemini tier: every check below either costs no AI request or spends one only where it is needed.

- **Answers in the exact format** — ALDET sends the providers a JSON Schema built from your protocol's columns (Gemini, Claude, OpenAI/OpenRouter). The provider guarantees the keys, types and allowed values; models or endpoints that refuse the schema fall back to plain JSON automatically. Columns ALDET fills itself (IDs, file names, verification fields) are no longer requested, which saves output tokens.
- **Source check, for free** — every Evidence excerpt and value is looked up in the cited file and page on your computer. The new `Auto_Check` column says whether it was found (`OK`, `OK_OTHER_PAGE`, `VALUE_ON_PAGE`, `EXCERPT_NOT_FOUND`, `NOT_FOUND`, `VALUE_NOT_IN_SOURCE`, `NO_TEXT_LAYER`…).
- **Validation rules, for free** — numbers that are not numbers, pH outside 0–14, percentages outside 0–100, negative sizes or durations, implausible years, malformed DOIs and Yes/No values are flagged.
- **AI review of flagged values** — values that fail a check are sent back to the AI in **one** request per article (only when something failed), which confirms, corrects or clears each one with a new verbatim excerpt (itself checked against the file). Corrected evidence is marked `SUPERSEDED`.
- **Double extraction (optional)** — a second model extracts each article independently, as two human extractors would; every value is compared and disagreements go to the review. On the free Gemini tier each model has its own daily quota, so the second model gets its own rate limiter and never stops the main extraction.
- **New `Quality_Checks` sheet** — every issue found, the values of both extractors, the final value and how it was resolved. Each record gets `QA_Status` (`OK`, `REVIEWED`, `FLAGGED`) and `QA_Flags`; the Summary reports the source-check results, the double-extraction agreement and the issues by resolution.
- **Smarter audit** — recreating the Audit sheet keeps the rows you already reviewed (with your edits) and adds every record left `FLAGGED`, under its own sampling rule, next to the random sample.
- **Learning from your audit** — type the correct value directly in an Audit row marked DIVERGENT: the Summary reports the accuracy per column and per model (random sample and all audited rows), and the next extractions receive those corrections as lessons in the prompt.
- **Fewer uploads** — on Gemini, an article's files are uploaded once and reused by all its requests (completion, second extractor, review), which also keeps requests eligible for implicit caching on paid tiers. On Claude, the article's documents are prompt-cached for the follow-up requests.
- **Claude fixed** — current Claude models reject `temperature`; ALDET no longer sends it, streams the answer and uses the same large output budget as the other providers (falling back automatically when a model accepts less). Refusals are reported clearly.

## What's New in v2.5.0 (Beta)

- **No more missing records** — articles with many formulations/conditions are now extracted completely. The AI first lists every record it identifies; if the answer hits the model's output limit, ALDET keeps the complete records and asks only for the missing ones, a few at a time (articles with few records still take a single request).
- **Honest status** — `Processing_Status` is `PARTIAL` (with a note in `Pending_Issues`) whenever fewer records were extracted than identified, instead of always `COMPLETE`.
- **Fewer tokens per record** — the Dictionary sheet is built locally from your protocol instead of being rewritten by the AI on every request; empty columns are omitted from the AI answer and article-level columns (title, authors, year, DOI) are written once per article.
- **One article per request** with a larger output budget (65,536 tokens, falling back to 32,768 automatically when a model does not accept it). Truncated answers are detected on Gemini, Claude and OpenAI-compatible providers.

## What's New in v2.4.1 (Beta)

- **Linux: opens with a double-click** — the Linux program now comes in a `.tar.gz`. Extract it and double-click `ALDET` inside the `ALDET` folder; no more changing file permissions by hand (browsers drop them on download, which made file managers ask which app to open it with). Your projects live in that same folder, so updating is extracting the newer download in the same place.

## What's New in v2.4.0 (Beta)

- **One-file program** — the Releases page now offers a single `ALDET.exe` for Windows and a single `ALDET` program for Linux, with Python and every component inside: no setup, no Python installation, no extracting archives.
- **Choose your data folder** — on first start ALDET asks where to keep your projects, API keys and settings (suggested: an `ALDET` folder next to the program). Change it later in **Files & Error Logs**, with the option to copy your data over. Updating ALDET is just replacing the program file.
- **Leaner and safer code** — duplicated code removed; API keys are now hidden with the same, stricter rules everywhere (including the extraction logs).
- **Automatic builds** — every change is built and self-tested on Windows and Linux by GitHub Actions; releases are published from version tags.

## What's New in v2.3.0 (Beta)

- **Universal Prompt Designer** — 14 field-neutral questions (what one row is, special cases, look-alike measurements never to mix, derived outcomes, forbidden assumptions, column groups…) produce a structured, AI-optimized extraction prompt for any discipline, with clinical, experimental, social/qualitative and universal starting templates.
- **Guided saving** — Save sits at the top of the Designer and is highlighted on the last question; the page shows whether your work is saved, and leaving the Designer or Prompt Editor with unsaved changes asks whether to save first. After saving, ALDET tells you what to do next.
- **Supplement markers** — add `_supplement` to a file name (or use **Mark as Supplement of...** in Step 04) so ALDET reads the file as supplementary material of the right article; unlinked supplements are highlighted.
- **Smarter Prompt Editor coach** — prioritized tips (critical / important / polish) with why, how to fix, an example and the exact columns concerned.
- **Unfrozen spreadsheets** — the Excel sheets no longer freeze header rows or columns.
- Sidebar toggle now lives inside the sidebar; all generated prompts are written in English.

---

## Download & Quick Start (Windows & Linux)

Download the program for your operating system (a single `.exe` on Windows, a `.tar.gz` holding one program file on Linux) from the **[GitHub Releases](../../releases)** page. Nothing else needs to be installed: Python and every component are bundled inside it.

### Windows
1. Download **`ALDET_v2.6.0_Beta_Windows.exe`** (you can rename it to `ALDET.exe`) and put it anywhere, e.g. your Desktop.
2. Double-click it. The first start of each session takes a few seconds while the program unpacks itself.
   - Windows SmartScreen may warn about an unrecognized app the first time: click **"More info" → "Run anyway"**.
   - Opening it again while it is running brings the existing window forward.
3. Tip: right-click the file → **"Pin to Start"** or **"Send to → Desktop (create shortcut)"**.

### Linux (x86_64)
1. Download **`ALDET_v2.6.0_Beta_Linux_x86_64.tar.gz`** and extract it (right-click → **"Extract Here"**, or `tar -xzf ALDET_v*_Linux_x86_64.tar.gz`). You get an **`ALDET`** folder with the program inside.
2. Open the folder and double-click **`ALDET`** (or run `./ALDET/ALDET` from a terminal). On first start ALDET adds itself, with its icon, to your applications menu.
   - To update, extract the newer download in the same place: the program is replaced and your projects stay.
   - Built on Ubuntu 22.04: works on Ubuntu 22.04+, Debian 12+, Fedora 36+, Mint 21+ and similar. If the window does not open, install the Qt display library: `sudo apt install libxcb-cursor0`.

### Where your data lives
The program file holds no data. On first start ALDET asks where to create its **data folder**, which keeps your projects, API keys (`.env`) and settings; the suggested place is an `ALDET` folder next to the program file, or on Linux the extracted `ALDET` folder itself (you can pick any other with **Browse...**). ALDET remembers the choice, so updating is just replacing the program file with the newer download.
- **Change it later:** **Files & Error Logs** → **Change...** (ALDET offers to copy your projects and settings to the new folder).
- **Coming from ALDET 2.3 or older:** choose your existing ALDET folder (the one with `Projects/`) and ALDET keeps using it as it is.
- Advanced: the `ALDET_HOME` environment variable overrides the chosen folder.

Every download has a matching `.sha256` checksum file on the Releases page.

---

## Running from Source (developers)

The repository holds the source code only; the executables are built by GitHub Actions (`.github/workflows/release.yml`) when a version tag is pushed.

```bash
git clone https://github.com/gusfiorenzano/ALDET.git
```

- **Windows:** double-click `ALDET.bat`. On first run it creates a private Python environment (`.venv_win`) and installs `_internal/requirements.txt` (needs Python 3.10+).
- **Linux:** run `_internal/bin/START_ALDET.sh` from a terminal. On first run it creates a private Python environment (`.venv`) and installs `_internal/requirements.txt` (needs Python 3.10+ and `python3-venv`; set `ALDET_PYTHON` to choose another Python).

From source, your data stays inside the repository folder (`Projects/`, `.env`), which Git ignores.

### Building the executable locally
PyInstaller builds for the system it runs on (Windows → `.exe`, Linux → Linux binary):

```bash
python -m pip install -r _internal/requirements-build.txt
python _internal/bin/build_release.py
```

The result goes to `release/` together with its `.sha256` file, after a self-test (`--aldet-self-test`) confirms every bundled component loads.

### Publishing a release
Work happens on `develop`; `main` only receives merges from `develop`.
1. On `develop`, update `APP_VERSION_NUMBER` / `APP_RELEASE_STAGE` in `_internal/src/launcher.py` and the "What's New" section above.
2. Open a pull request from `develop` into `main` and merge it.
3. GitHub Actions builds the Windows `.exe` and the Linux `.tar.gz` and publishes them as release `v<version>-<stage>` (e.g. `v2.6.0-beta`). If that release already exists, nothing is published, so bump the version to release again.

---

## Supported AI Providers

- **Google Gemini** (native PDF upload + Context Caching + Free-Tier Fallback Chain)
- **Anthropic Claude** (native PDF upload + Prompt Caching)
- **OpenAI ChatGPT**
- **DeepSeek**
- **OpenRouter** (including `:free` models)
- **Local / Custom OpenAI-Compatible Servers** (Ollama, LM Studio, vLLM, Mistral, etc. — no external API key required for localhost)

---

## Output Workbook (Excel + UTF-8 CSV)

| Sheet | Contents |
| :--- | :--- |
| **`Summary`** | PRISMA-style screening overview, inclusion counts, quality-check results, double-extraction agreement, audit accuracy (per model and per column) and per-column completeness (%) |
| **`Database`** | One row per study case, cohort, arm, or experimental condition (`Extraction_Model`, `QA_Status` and `QA_Flags` tracked) |
| **`Dictionary`** | Column definitions, units/scales, methods, allowed values, and original author nomenclatures |
| **`Screening`** | Inventory of all input files, supplements, inclusion/exclusion decisions, duplicate detection and a per-article quality summary |
| **`Evidence`** | Exact provenance (`PDF_Page`, `Section`, `Table_Figure`, verbatim `Short_Excerpt`) for extracted values, with the automatic source check (`Auto_Check`) |
| **`Quality_Checks`** | Every issue found by the automatic checks (source check, validation rules, double extraction), with both extractors' values, the final value and its resolution |
| **`Audit`** | Random sample of full rows plus the records left FLAGGED, with human verification dropdowns; reviewed rows are kept when the sheet is recreated |

Sheets open without frozen rows or columns, so you can scroll, sort and filter freely.

---

## Projects — One Folder per Study

Each study lives in its own **project**, so you can work on several reviews without mixing (or losing) anything:

- **Step 01 · Project** (or the **Project** button in the top bar): create and open projects; **More** (or right-click) duplicates, renames, opens the folder or archives one.
- Each project keeps its own **articles, prompts, results, extraction history (resume checkpoints, failed files, run logs) and AI model settings**. Your API keys are shared by all projects.
- **Duplicate** starts a new study from an existing project's prompts and AI settings (optionally its articles) — without copying results.
- **Archive** hides a finished project from the list; it stays on disk and can be reopened at any time to consult its results and history.
- Upgrading from an older ALDET: on first launch, your existing `Articles/`, `Prompts/`, `Results/` and extraction state are moved into a project automatically (nothing is deleted), and ALDET asks you to name it.

---

## Clean Folder Structure

### Data Folder (What You See & Use)
| Item | Purpose |
| :--- | :--- |
| **`Projects/`** | **Your studies**: one folder per project. Back up or share a study by copying its folder. |
| **`.env`** | Your API keys (never shared, never uploaded). |
| **`_internal/`** | App-wide settings and logs, managed automatically. |

This is the data folder you chose on first start (see **Where your data lives**), or the repository folder when you run from source.

### Inside Each Project (`Projects/<Project Name>/`)
| Item | Purpose |
| :--- | :--- |
| **`Articles/`** | **Input**: The project's articles and supplementary files: `.pdf`, Word (`.doc`, `.docx`), Excel (`.xls`, `.xlsx`), `.csv`, `.txt` and images. Word/Excel files are converted to text with their tables kept row by row, and the figures inside Word files (including EMF/WMF charts, via LibreOffice when installed) are sent to the AI as images, so they work with every AI provider. Files added in **Step 04 · Articles** (button or drag and drop) get safe names automatically; **Clean File Names...** fixes files copied into the folder by hand (line breaks, accents and symbols become `_`) without losing extraction progress. |
| **`Prompts/`** | **Protocols**: The project's extraction prompts (`.docx`, `.txt`, `.config.json`) and the generic starter guide. |
| **`Results/`** | **Outputs**: Finished Excel workbooks (`.xlsx`) and UTF-8 `.csv` exports. |
| **`_internal/`** | Managed automatically: resume checkpoints, failed-file lists, AI settings, generated extractor and run logs. |
| **`project.json`** | Project name, description and dates. |

### Source Code (Repository)
| Item | Purpose |
| :--- | :--- |
| **`_internal/src/`** | Application source code (`aldet_app.py` is the executable's entry point, `gui_app.py` the interface). |
| **`_internal/bin/`** | Linux source launcher (`START_ALDET.sh`), the PyInstaller recipe (`aldet.spec`) and `build_release.py`. |
| **`_internal/assets/`**, **`_internal/templates/`** | Icons and the starter prompt guide (bundled into the executable). |
| **`_internal/requirements.txt`** / **`requirements-build.txt`** | Runtime packages / packages to build the executable. |
| **`ALDET.bat`** | Start ALDET from source on Windows (Linux: `_internal/bin/START_ALDET.sh`). |

---

## Guided Workflow

The **Home** page shows a checklist of the eight steps, marks what is done and opens the next thing to do. The sidebar lists the same steps; its toggle button sits at the top of the sidebar itself, and collapsing it leaves a slim rail with that button (it also folds by itself on narrow windows; **Ctrl+B** toggles it), and **Back / Next** at the bottom walks through them in order.

1. **01 · Project** — Pick, create or duplicate the study you are working on.
2. **02 · System Check** — Verifies only the packages needed for your chosen AI provider, with 1-click installation.
3. **03 · AI & API Key** — Provider, model, free backup models, rate limits (`RPM`/`TPM`/`RPD`) and API key, with a live connection test.
4. **04 · Articles** — Add articles and supplements (button or drag and drop), see the list, and clean unsafe file names. The list shows how each file is read (**Article** or **Supplement of …**). A file is supplementary when its name carries a marker — `_supplement` at the end (recommended, e.g. `Smith2020.pdf` + `Smith2020_supplement.xlsx`), or `SI`, `ESM`, `supplementary`, `supporting information`, `MOESM`, `mmc1`. **Mark as Supplement of...** adds the marker for the selected files and links them to the article you choose; **Unmark** turns a file back into an article.
5. **05 · Prompt Designer** — 14 short questions (topic, goal, screening, what one row is, special cases, columns, measurements never to mix, derived outcomes, forbidden assumptions, units, sources, pitfalls, file names); start from a discipline template, one of your saved prompts, or a blank form. **Previous / Next** only move between questions; **Save** and Preview sit at the top of the page, Save is highlighted on the last question, and a status label shows whether your answers are saved (leaving with unsaved changes asks first). After saving, choose **Run Extraction**, **Open in Prompt Editor** or stay. All extracted text is written in English, and the audit share is set in step 08.
6. **06 · Prompt Editor** *(optional)* — Edit the prompt text with a live quality score and prioritized tips (critical / important / polish), each with why it matters, how to fix it, an example, and the exact columns concerned; section jump and Find/Replace; **Open in Word** edits the `.docx`, and the changes are loaded when you return to ALDET.
7. **07 · Run Extraction** — Hash-cached PDF reading, reference-list trimming, per-article checkpoints (pause and resume any time), rate limiting, retries, progress + ETA and scheduling. **Check the AI's work**: the free source check and validation rules always run; choose whether flagged values go back to the AI for review (at most one request per article), whether a second model extracts every article independently, and whether your audit corrections are added to the prompt.
8. **08 · Audit & Results** — Open the Excel workbook and add an **`Audit`** sheet (random sample + FLAGGED records). Mark rows VERIFIED or DIVERGENT and type the correct value in the row: the Summary then reports the accuracy per column and per model, and later extractions learn from the corrections.

Tools: **Free API Schedule** (daily quota resets and off-peak hours on your local clock) and **Files & Error Logs** (clean up old runs, copy an error report).

---

## Privacy & Security

- API keys are stored locally in `.env` with owner-only (`0600`) permissions and **never** transmitted anywhere except the chosen AI provider.
- Developer error logs (`_internal/logs/`) automatically redact API keys, bearer tokens, and URL credentials.
- Spreadsheet cells are sanitized against Excel formula injection (`=`, `+`, `-`, `@`), and all file operations validate paths against directory traversal.

---

## License

Released under the [MIT License](LICENSE).
