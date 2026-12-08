# ALDET — Academic Literature Data Extractor

![Version](https://img.shields.io/badge/Version-v2.3.0-0891B2?style=flat-square)
![Release Stage](https://img.shields.io/badge/Release_Stage-Beta-38BDF8?style=flat-square)
![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat-square)
![GUI](https://img.shields.io/badge/GUI-PySide6--Essentials-41CD52?style=flat-square)
![Built With](https://img.shields.io/badge/Vibe--Coded_With-Gemini_%26_Antigravity-8B5CF6?style=flat-square)
![License](https://img.shields.io/badge/License-MIT-10B981?style=flat-square)

**ALDET** (**Academic Literature Data Extractor**) is a cross-disciplinary desktop application for designing structured literature data extraction protocols across **any academic field** (Humanities, Social Sciences, Medicine, Biological Sciences, Exact Sciences, Engineering, Law, Economics, etc.) and running automated multi-provider AI extraction into an auditable **6-sheet Excel workbook** plus a UTF-8 **`.csv` export**.

> **Development Note:** This project was **vibe-coded using Google Gemini and Antigravity** — designed iteratively through human-in-the-loop research workflows, testing, and prompt/code refinement.

---

## What's New in v2.3.0 (Beta)

- **Universal Prompt Designer** — 14 field-neutral questions (what one row is, special cases, look-alike measurements never to mix, derived outcomes, forbidden assumptions, column groups…) produce a structured, AI-optimized extraction prompt for any discipline, with clinical, experimental, social/qualitative and universal starting templates.
- **Guided saving** — Save sits at the top of the Designer and is highlighted on the last question; the page shows whether your work is saved, and leaving the Designer or Prompt Editor with unsaved changes asks whether to save first. After saving, ALDET tells you what to do next.
- **Supplement markers** — add `_supplement` to a file name (or use **Mark as Supplement of...** in Step 04) so ALDET reads the file as supplementary material of the right article; unlinked supplements are highlighted.
- **Smarter Prompt Editor coach** — prioritized tips (critical / important / polish) with why, how to fix, an example and the exact columns concerned.
- **Unfrozen spreadsheets** — the Excel sheets no longer freeze header rows or columns.
- Sidebar toggle now lives inside the sidebar; all generated prompts are written in English.

---

## Download & Quick Start (Windows & Linux)

Download the pre-packaged archive for your operating system from the **[GitHub Releases](../../releases)** page:

### Windows
1. Download **`ALDET_v2.3.0_Beta_Windows.zip`** and extract it anywhere (e.g., `Documents\ALDET`).
2. Double-click **`ALDET.exe`**. A splash screen appears while ALDET opens.
   - **First run:** the same window sets ALDET up automatically (private Python environment in `.venv_win` + components), showing its progress. If Python 3.10+ is not installed, ALDET offers to install it for you (user-only, no administrator rights). This only happens once.
   - **Next runs:** ALDET opens directly. Clicking `ALDET.exe` again while it is open brings the existing window forward.
   - If something breaks, ALDET offers a one-click **Repair**. Setup details are logged in `_internal\logs\launcher.log`.
   - Windows SmartScreen may warn about an unrecognized app the first time: click **"More info" → "Run anyway"**.
3. Tip: right-click `ALDET.exe` → **"Pin to Start"** or **"Send to → Desktop (create shortcut)"**. `ALDET.bat` is kept as a fallback launcher.

### Linux
1. Download **`ALDET_v2.3.0_Beta_Linux.tar.gz`** and extract it:
   ```bash
   tar -xzf ALDET_v2.3.0_Beta_Linux.tar.gz
   ```
2. Double-click **`ALDET.desktop`** *(displayed as **`ALDET`** — on first use in XFCE/GNOME/Ubuntu, right-click → **"Allow Launching"** / **"Permitir iniciar"**)*. A splash screen appears while ALDET opens — no terminal window.
   - **First run:** a setup window creates ALDET's private environment (`.venv`) and installs its components, showing its progress. If your system lacks `python3-venv` (Debian/Ubuntu), ALDET offers to install it (asks for your password). This only happens once.
   - **Next runs:** ALDET opens directly. Opening it again while it is running brings the existing window forward.
   - If something breaks, ALDET offers a one-click **Repair**. Setup details are logged in `_internal/logs/launcher.log`.
3. **Requirement**: Python 3.10+ (pre-installed on current Debian, Ubuntu, Fedora, and Mint).

---

## Supported AI Providers

- **Google Gemini** (native PDF upload + Context Caching + Free-Tier Fallback Chain)
- **Anthropic Claude** (native PDF upload + Prompt Caching)
- **OpenAI ChatGPT**
- **DeepSeek**
- **OpenRouter** (including `:free` models)
- **Local / Custom OpenAI-Compatible Servers** (Ollama, LM Studio, vLLM, Mistral, etc. — no external API key required for localhost)

---

## Output Workbook (6-Sheet Excel + UTF-8 CSV)

| Sheet | Contents |
| :--- | :--- |
| **`Summary`** | PRISMA-style screening overview, inclusion counts, and per-column completeness (%) |
| **`Database`** | One row per study case, cohort, arm, or experimental condition (`Extraction_Model` tracked) |
| **`Dictionary`** | Column definitions, units/scales, methods, allowed values, and original author nomenclatures |
| **`Screening`** | Inventory of all input files, supplements, inclusion/exclusion decisions, and duplicate detection |
| **`Evidence`** | Exact provenance (`PDF_Page`, `Section`, `Table_Figure`, verbatim `Short_Excerpt`) for extracted values |
| **`Audit`** | Random stratified sample of full rows with human verification dropdowns |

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

### Root Folder (What You See & Use)
| Item | Purpose |
| :--- | :--- |
| **`ALDET.desktop`** *(Linux)* / **`ALDET.exe`** *(Windows)* | **Application Launcher**: Double-click to open ALDET. |
| **`Projects/`** | **Your studies**: one folder per project. Back up or share a study by copying its folder. |

### Inside Each Project (`Projects/<Project Name>/`)
| Item | Purpose |
| :--- | :--- |
| **`Articles/`** | **Input**: The project's articles and supplementary files: `.pdf`, Word (`.doc`, `.docx`), Excel (`.xls`, `.xlsx`), `.csv`, `.txt` and images. Word/Excel files are converted to text with their tables kept row by row, and the figures inside Word files (including EMF/WMF charts, via LibreOffice when installed) are sent to the AI as images, so they work with every AI provider. Files added in **Step 04 · Articles** (button or drag and drop) get safe names automatically; **Clean File Names...** fixes files copied into the folder by hand (line breaks, accents and symbols become `_`) without losing extraction progress. |
| **`Prompts/`** | **Protocols**: The project's extraction prompts (`.docx`, `.txt`, `.config.json`) and the generic starter guide. |
| **`Results/`** | **Outputs**: Finished 6-sheet Excel workbooks (`.xlsx`) and UTF-8 `.csv` exports. |
| **`_internal/`** | Managed automatically: resume checkpoints, failed-file lists, AI settings, generated extractor and run logs. |
| **`project.json`** | Project name, description and dates. |

### Internal System Folder (Managed Automatically)
| Folder | Purpose |
| :--- | :--- |
| **`_internal/`** | Internal engine (`bin/`, `src/`, `state/`, `templates/`, `logs/`, `assets/`, `requirements.txt` using lightweight `PySide6-Essentials`). |

---

## Guided Workflow

The **Home** page shows a checklist of the eight steps, marks what is done and opens the next thing to do. The sidebar lists the same steps; its toggle button sits at the top of the sidebar itself, and collapsing it leaves a slim rail with that button (it also folds by itself on narrow windows; **Ctrl+B** toggles it), and **Back / Next** at the bottom walks through them in order.

1. **01 · Project** — Pick, create or duplicate the study you are working on.
2. **02 · System Check** — Verifies only the packages needed for your chosen AI provider, with 1-click installation.
3. **03 · AI & API Key** — Provider, model, free backup models, rate limits (`RPM`/`TPM`/`RPD`) and API key, with a live connection test.
4. **04 · Articles** — Add articles and supplements (button or drag and drop), see the list, and clean unsafe file names. The list shows how each file is read (**Article** or **Supplement of …**). A file is supplementary when its name carries a marker — `_supplement` at the end (recommended, e.g. `Smith2020.pdf` + `Smith2020_supplement.xlsx`), or `SI`, `ESM`, `supplementary`, `supporting information`, `MOESM`, `mmc1`. **Mark as Supplement of...** adds the marker for the selected files and links them to the article you choose; **Unmark** turns a file back into an article.
5. **05 · Prompt Designer** — 14 short questions (topic, goal, screening, what one row is, special cases, columns, measurements never to mix, derived outcomes, forbidden assumptions, units, sources, pitfalls, file names); start from a discipline template, one of your saved prompts, or a blank form. **Previous / Next** only move between questions; **Save** and Preview sit at the top of the page, Save is highlighted on the last question, and a status label shows whether your answers are saved (leaving with unsaved changes asks first). After saving, choose **Run Extraction**, **Open in Prompt Editor** or stay. All extracted text is written in English, and the audit share is set in step 08.
6. **06 · Prompt Editor** *(optional)* — Edit the prompt text with a live quality score and prioritized tips (critical / important / polish), each with why it matters, how to fix it, an example, and the exact columns concerned; section jump and Find/Replace; **Open in Word** edits the `.docx`, and the changes are loaded when you return to ALDET.
7. **07 · Run Extraction** — Hash-cached PDF reading, reference-list trimming, per-article checkpoints (pause and resume any time), rate limiting, retries, progress + ETA and scheduling.
8. **08 · Audit & Results** — Open the Excel workbook and add a random-sample **`Audit`** sheet to check the AI's work.

Tools: **Free API Schedule** (daily quota resets and off-peak hours on your local clock) and **Files & Error Logs** (clean up old runs, copy an error report).

---

## Privacy & Security

- API keys are stored locally in `.env` with owner-only (`0600`) permissions and **never** transmitted anywhere except the chosen AI provider.
- Developer error logs (`_internal/logs/`) automatically redact API keys, bearer tokens, and URL credentials.
- Spreadsheet cells are sanitized against Excel formula injection (`=`, `+`, `-`, `@`), and all file operations validate paths against directory traversal.

---

## License

Released under the [MIT License](LICENSE).
