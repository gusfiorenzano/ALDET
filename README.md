# ALDET — Academic Literature Data Extractor

![Version](https://img.shields.io/badge/Version-v2.1.0-0891B2?style=flat-square)
![Release Stage](https://img.shields.io/badge/Release_Stage-Beta-38BDF8?style=flat-square)
![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat-square)
![GUI](https://img.shields.io/badge/GUI-PySide6--Essentials-41CD52?style=flat-square)
![Built With](https://img.shields.io/badge/Vibe--Coded_With-Gemini_%26_Antigravity-8B5CF6?style=flat-square)
![License](https://img.shields.io/badge/License-MIT-10B981?style=flat-square)

**ALDET** (**Academic Literature Data Extractor**) is a cross-disciplinary desktop application for designing structured literature data extraction protocols across **any academic field** (Humanities, Social Sciences, Medicine, Biological Sciences, Exact Sciences, Engineering, Law, Economics, etc.) and running automated multi-provider AI extraction into an auditable **6-sheet Excel workbook** plus a UTF-8 **`.csv` export**.

> **Development Note:** This project was **vibe-coded using Google Gemini and Antigravity** — designed iteratively through human-in-the-loop research workflows, testing, and prompt/code refinement.

---

## Download & Quick Start (Windows & Linux)

Download the pre-packaged archive for your operating system from the **[GitHub Releases](../../releases)** page:

### Windows
1. Download **`ALDET_v2.1.0_Beta_Windows.zip`** and extract it anywhere (e.g., `Desktop\ALDET`).
2. Double-click **`ALDET.bat`** *(on first run, it creates a local `.venv_win`, installs `PySide6-Essentials` and dependencies, creates an `ALDET` icon shortcut, and opens the graphical app without keeping a console open)*.
3. **Requirement**: [Python 3.10+](https://www.python.org/downloads/) installed with *"Add Python to PATH"* checked.

### Linux
1. Download **`ALDET_v2.1.0_Beta_Linux.tar.gz`** and extract it:
   ```bash
   tar -xzf ALDET_v2.1.0_Beta_Linux.tar.gz
   ```
2. Double-click **`ALDET.desktop`** *(displayed as **`ALDET`** — on first use in XFCE/GNOME/Ubuntu, right-click → **"Allow Launching"** / **"Permitir iniciar"**)*.
3. **Requirement**: Python 3.10+ (`sudo apt install python3-venv` on Debian/Ubuntu if not already installed).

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

---

## Clean Folder Structure

### Root Folder (What You See & Use)
| Item | Purpose |
| :--- | :--- |
| **`ALDET.desktop`** *(Linux)* / **`ALDET.bat`** *(Windows)* | **Application Launcher**: Double-click to open ALDET. |
| **`Articles/`** | **Input**: Drop your article PDFs and supplementary files here (`.pdf`, `.docx`, `.xlsx`, `.csv`, `.txt`, images). |
| **`Prompts/`** | **Protocols**: Your custom extraction prompts (`.docx`, `.txt`, `.config.json`) and the generic starter guide. |
| **`Results/`** | **Outputs**: Finished 6-sheet Excel workbooks (`.xlsx`) and UTF-8 `.csv` exports. |

### Internal System Folder (Managed Automatically)
| Folder | Purpose |
| :--- | :--- |
| **`_internal/`** | Internal engine (`bin/`, `src/`, `state/`, `generated_scripts/`, `logs/`, `assets/`, `requirements.txt` using lightweight `PySide6-Essentials`). |

---

## Guided Workflow

1. **01 · System & Requirements** — Verifies Python, `PySide6-Essentials`, and only the packages needed for your chosen AI provider, with 1-click installation.
2. **02 · AI & API Configuration** — Configure provider, model, Free-Tier Fallback Chain, rate limits (`RPM`/`TPM`/`RPD`), and API key.
3. **03 · Prompt Designer** — 12-step protocol builder with discipline presets and methodological rigor controls.
4. **04 · Prompt Text Editor** — Direct text editor with live quality scoring, section jump, Find/Replace, and external editor launch (LibreOffice / Word).
5. **05 · Run Extraction** — Cleaned & hash-cached PDF reading, regex trimming of trailing References/Bibliography, incremental per-article checkpoints, dynamic RPM limiter, exponential backoff retries, total progress + ETA, collapsible detailed log, and flexible scheduling.
6. **06 · Human Audit & Results** — Pick any `.xlsx` in `Results/`, inspect its summary, and generate a full-row **`Audit`** sheet.
7. **Free API Schedule** — Converts Gemini (`00:00 PT`) and OpenRouter (`00:00 UTC`) daily quota resets to your local clock with a 24-hour off-peak heatmap.

---

## Privacy & Security

- API keys are stored locally in `.env` with owner-only (`0600`) permissions and **never** transmitted anywhere except the chosen AI provider.
- Developer error logs (`_internal/logs/`) automatically redact API keys, bearer tokens, and URL credentials.
- Spreadsheet cells are sanitized against Excel formula injection (`=`, `+`, `-`, `@`), and all file operations validate paths against directory traversal.

---

## License

Released under the [MIT License](LICENSE).
