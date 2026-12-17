# ALDET — Academic Literature Data Extractor

![Version](https://img.shields.io/badge/Version-v2.13.2-0891B2?style=flat-square)
![Release Stage](https://img.shields.io/badge/Release_Stage-Beta-38BDF8?style=flat-square)
![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat-square)
![GUI](https://img.shields.io/badge/GUI-PySide6--Essentials-41CD52?style=flat-square)
![Vibe-Coded](https://img.shields.io/badge/Vibe--Coded-8B5CF6?style=flat-square)
![License](https://img.shields.io/badge/License-MIT-10B981?style=flat-square)

**ALDET** (**Academic Literature Data Extractor**) is a cross-disciplinary desktop application for designing structured literature data extraction protocols across **any academic field** (Humanities, Social Sciences, Medicine, Biological Sciences, Exact Sciences, Engineering, Law, Economics, etc.) and running automated multi-provider AI extraction into an auditable **6-sheet Excel workbook** plus a UTF-8 **`.csv` export**.

> **Development Note:** This project was **vibe-coded** — designed iteratively through human-in-the-loop research workflows, testing, and prompt/code refinement.

---

## What's New in v2.13.2 (Beta)

- **Pause stops sooner** — after the first Pause, an article in progress that hits an error (server busy, timeout) is no longer retried or sent to a backup model: the wait before the retry ends at once and the extraction stops. The article is not counted as failed and is extracted again when you resume. A request already sent still finishes, and an article that completes is saved as before.

## What's New in v2.13.1 (Beta)

- **Used-up models skipped at the start** — a model whose daily quota the provider already refused today is no longer sent a request at the start of each run: the extraction goes straight to the next backup model (or waits for the reset, if set to), and the run header lists the skipped models with the reset time.
- **No wait after a quota refusal** — a request the provider refuses for daily quota no longer counts toward the requests-per-minute spacing or the day's request count, so the backup model starts at once and the badge stays exact.

## What's New in v2.13.0 (Beta)

- **Requests left today, not requests used** — the top-right badge shows how many requests the current model has left before the provider's daily reset and when that is (midnight Pacific Time for Gemini, midnight UTC for OpenRouter, local midnight otherwise). Each provider, model and API key has its own count, so switching model or provider shows that model's own use. When the provider answers that the daily quota is used up, the badge says so until the reset, and the daily limit the provider names (Gemini) replaces the RPD set in AI & API Key while that RPD stays the same. It is an estimate: use of the same key outside ALDET is not seen until the provider reports the quota used up.
- **No model and cost window** — Start Extraction starts right away with the model chosen in AI & API Key.

## What's New in v2.12.1 (Beta)

- **Source file and supplements filled by ALDET, not the AI** — `Source_file` and `Supplements_consulted` are written by ALDET on every record (the main file and the supplements sent with it) and are no longer asked of the AI, which saves output tokens on every record. A Markdown prompt can leave them out of its COLUMNS table: the spreadsheet still gets both columns.
- **The prompt decides what happens to values without a column** — ALDET no longer adds its own "a value without a key goes into Notes" to Markdown prompts; the prompt's own rule applies.
- **Quality coach** — the prompt-length check no longer counts the spaces that align a Markdown table.

## What's New in v2.12.0 (Beta)

- **Tables sent as text too (optional)** — *Also send the table pages of each PDF as text* (Run Extraction): the pages of each PDF that carry a table caption are also sent as text with the columns kept apart (` | `), next to the PDF itself, for every provider. Models misread PDF tables more than any other part of an article; this gives them an easier second view. Requests get bigger (more tokens, slower on plans with a tokens-per-minute limit) but their number does not change. Tables that are pictures get no text. Articles read without it are read again instead of coming from the article cache.
- **Prompts that do more of the work for the AI** — prompts made by the Prompt Designer now carry a *Units and conversions* section written from the units in the column names (e.g. µm: 1 µm = 1000 nm, 850 nm → 0.85), a rule that a value stated once for a series belongs to every record of it, and an optional *Where to find each value* section (new box in step 5: one line per group of columns).
- **Quality coach reads Markdown prompts** — the prompt checks now understand the `| Key | Excel_header | Type | Allowed | Rule |` tables, `null` for missing values and Markdown prompts without start/end markers (they were reported as failing before), ignore `<!-- -->` notes, and add two checks: unit conversions spelled out, and where to find each value.

## What's New in v2.11.2 (Beta)

- **Stronger backup models first** — **Fill Free Fallback Chain** (AI & API Key) now lists Gemini models from strongest to weakest, so when the main model's daily quota runs out the next articles go to the best model that still has quota (before, the weakest Flash-Lite came first). Articles extracted by a model weaker than the run's model are flagged `WEAKER_MODEL` in Review_Flags and the log says so.
- **Changing model extracts again what a weaker model read** — the article cache is reused only when its reading came from the same model or a stronger one; readings by a weaker (or another) model are extracted again with the run's model, and the log counts them.
- **Gemini reasons more** — extraction requests ask Gemini for a medium thinking level and keep the model's default temperature (Gemini 3+ models are tuned for it; 0 could make them repeat themselves or reason worse). Thinking takes more time and output tokens but no extra requests; a model that rejects the thinking level is asked again with its default once per run.

## What's New in v2.11.1 (Beta)

- **Faster saving during extraction** — writing each article to Excel & CSV no longer gets slower as the workbook grows: only the new rows are formatted (before, every cell of every sheet was formatted again after each article). On a workbook of 60 articles, saving one article went from about 6.5 minutes to under 20 seconds; the formatting is unchanged.

## What's New in v2.11.0 (Beta)

- **Better article search, reported as PRISMA-S asks** — in Find Articles Online the query is written once (AND, OR, NOT, quotes, parentheses, truncation `*`) and translated for Europe PMC, PubMed and OpenAlex, in title, abstract and keywords by default (before, Europe PMC and OpenAlex also searched full texts and brought many off-topic records). Optional limits: years, languages (none by default, as the Cochrane Handbook advises) and excluding reviews, preprints or editorials. **Query per Database** shows and lets you adjust the exact query each database runs. Select an article to read its abstract with the search words marked; retracted articles are flagged in red and are not ticked by Tick All; **Filter the list** narrows the rows shown. Each search writes `Search/search_strategy_<date>.txt` with every PRISMA-S item (database and interface, full strategy as run — PubMed's own translation included —, limits, date, records found and retrieved, duplicates removed), and `search_log.csv` gains the query as run, the fields and the limits.

## What's New in v2.10.0 (Beta)

- **Skip screening** — new Run Extraction option *Skip screening: extract data from every article* (`--no-screening`) for when you have already chosen the articles: the AI no longer judges eligibility, every main article is extracted and written as Included, and when the AI would have classified it otherwise (Out of scope, Review...) its opinion is kept in the Screening sheet's Justification.
- **Times in the extraction log** — every line of the live log and of the saved log file starts with the time; the run shows when it started, when each batch started and how long each article took, when a retry wait ends, and at the end the start and finish times and the average time per article.

## What's New in v2.9.1 (Beta)

- **No more failed runs from unreadable characters** — some PDFs give invisible control characters in place of symbols such as the minus sign, and an extracted value or excerpt that contained one made Excel refuse the whole workbook (`IllegalCharacterError`). Such characters are now written as `�`, so the run completes and the reviewer can see where a symbol was lost.

## What's New in v2.9.0 (Beta)

- **Short Evidence answers from the AI** — for the values ALDET cannot locate by itself, the AI no longer writes whole Evidence entries (about 15 fields each). It answers each value with a short hint: the text as printed in the article (the number with its original unit, or the phrase that supports a category), the PDF page, and, when needed, the table or figure and a note (`calc`, `digitized`, `fig`, `supp` or a short remark), e.g. `"1 min|p3"` or `"3.4 µm|p7|Table 2"`. ALDET finds that text on that page, picks the place that fits the column and the record, and writes the whole entry: file, page, sentence or table row as the excerpt, the printed text in `Original_Value`, the table or figure, the section and the note (`Pending_Issue`). The extracted values are not changed. A hint ALDET cannot find in the files is kept with the printed text as its excerpt, so the check marks it for review. On 28 articles, rebuilding the AI's previous Evidence this way gave more entries confirmed in the article text (1,410 of 1,855 instead of 1,251), with answers many times shorter; each request now carries up to 400 values.
- **Categories checked against the article** — an Evidence excerpt found in the article for a category or summarized value (one that is not written word for word, such as `Primary stabilizer`) is now `TEXT_FOUND_INTERPRETED` (amber) instead of `VALUE_NOT_IN_EXCERPT`, and is not counted as unverified.

## What's New in v2.8.0 (Beta)

- **Evidence with far fewer AI requests** — the Evidence of the extracted values is now gathered in three steps. Evidence the AI already gave with the records is kept when the article text confirms it. Values printed in the article are located by ALDET itself, with no AI request: it looks for the number (or text) and picks the place where the column's words, its unit and the record's label are nearby, rejecting places where another unit follows (`60 °C` for a time in s), table/figure numbering and ratios; the entry is marked `(located by ALDET)` in `Value_Source` and must pass the same `Auto_Check` as the AI's. A value repeated in several records of the article (same column, same value: the solvent, the oil, a shared condition) gets one Evidence for all of them. Only the values left (read from figures, calculated, reworded, or printed in many places) go to the AI, up to 200 values per request instead of 5 whole records. On a set of 28 articles this took the Evidence requests from 62 to 28, each with a much shorter answer. Constructed identifiers (keys ending in `_ID`, values such as `ART-001_G01`) no longer get Evidence.
- **Optional AI Evidence requests** — *Ask the AI for Evidence ALDET cannot find in the text* (Run Extraction, on by default). Unchecked, no extra request is made: the values left keep whatever Evidence the first answers gave and appear in Review_Flags when it is missing.

## What's New in v2.7.1 (Beta)

- **Longer waits when the AI server is busy** — after a busy-server error (5xx) ALDET now waits about 15s, 30s and 60s before trying again (it was 4–20s), so fewer requests fail after the last attempt while the provider is overloaded.
- **One article at a time on small plans** — *Articles at a time: Auto* now extracts one article at a time below 10 requests/min. Parallel articles only split such a small quota and kept waiting on each other's requests; the speed is the same with fewer retries. Larger plans work as before.

## What's New in v2.7.0 (Beta)

- **Review Audit: where each value came from** — a *Found in* column shows, from the Evidence sheet, whether the AI read the value in the article or in a supplement, with the page and table (the excerpt is in its tooltip). Selecting a value opens that file at that page with the excerpt highlighted.
- **Review Audit: selectable PDF text** — drag over the text to select it, double-click a word, Ctrl+C or right-click to copy it, search for it, or use it as the value of the selected column.
- **Review Audit: supplements with their layout** — Word, Excel, PowerPoint and OpenDocument supplements are converted once to PDF with LibreOffice (if installed) and shown like the article, with tables and formatting; without LibreOffice, Word and Excel files are shown as formatted text and tables.
- **Review Audit: smoother viewer** — pages render one at a time between scroll and zoom steps, so the window no longer freezes; Ctrl+mouse wheel (or a touchpad pinch) zooms around the pointer, Ctrl+0 fits the width.
- **Review Audit: cleaner window** — one toolbar for the viewer, a short progress line (instructions in its tooltip), and **Hide Article** (F4) to give the values the whole window.
- **Fix** — pressing Enter in the viewer's search box (or Esc) no longer closes the Review Audit window.

## What's New in v2.6.2 (Beta)

- **Real request count for the day** — when the provider answers that the daily quota is used up, ALDET stops as before but no longer marks the day's count as full (it showed e.g. 450/450 after a single request). Starting a new spreadsheet keeps the requests already sent today in the count, instead of starting again from zero.

## What's New in v2.6.1 (Beta)

- **Clearer daily quota message** — when a model reaches its daily limit, the log shows the quota the provider names (e.g. its limit per day) and says what happens next: the backup model it moves to, or, with no backup model, that the run stops and how to have it wait for the reset.
- **Cleaner extraction log** — the repeated *fontTools is required…* lines from the PDF reader no longer fill the log (the text is read the same way).

## What's New in v2.6.0 (Beta)

- **Record list first** — for each article the AI first returns only the screening and the list of every record (one label each), then a completeness check asks it to re-read the article for records it missed, and the records come a few at a time (8 per request). The Evidence of the extracted records is requested afterwards, 5 records per request, with the prompt's Evidence rules (a Markdown prompt's `PASS 2` section) and whatever field names the AI uses. Works with any prompt; articles cached before this change are extracted again once.
- **Model and cost before each run** — Start Extraction shows how many articles go to the AI, the requests and input tokens it will take (from this project's average records per article), and for every model of your provider the daily quota, the days needed and the minimum time. Pick another model for this run only.
- **Articles already in the spreadsheet** — *Already in spreadsheet* on the Run Extraction page: **Skip** (default, no AI request), **Replace** the rows written before, or **Keep both** (written as a new article noted as a new version). When you resume a spreadsheet that already has some of the articles to extract, ALDET asks first.
- **Review_Flags sheet** — the values to look at, one row each: numeric values without Evidence (`NO_EVIDENCE`), values 100x away from the column median (`POSSIBLE_UNIT`), values removed for being outside the allowed vocabulary or type (`SCHEMA_REMOVED`), Evidence that reports a conflict (`EVIDENCE_ISSUE`), Evidence not confirmed in the article text (`UNVERIFIED`), values read from figures (`FIGURE_REVIEW`, with figure, page and file) incomplete articles (`INCOMPLETE`) and articles extracted by a weaker backup model (`WEAKER_MODEL`). `Reviewer_Decision` is kept when the sheet is rebuilt. The Summary counts them.
- **Evidence checked in the article text** — with no AI request, every Evidence excerpt is searched in the article and its supplements (tolerant to spaces, line breaks and hyphenation) and the value is looked for in the excerpt: `2 000`, `2,000`, `2.000` and `2,5` are read in every convention (ambiguous formats are marked), and simple unit conversions (×10³, ×10⁴, ×100, min↔s↔h) count. The result goes to `Auto_Check` / `Auto_Check_Detail` in Evidence; excerpts found in the reference list or the Introduction are marked as probably another study's. An excerpt that is not word for word (a table header joined to a cell, a slightly reworded sentence) still counts when its words and every one of its numbers are on one page (`VERIFIED_NOT_VERBATIM`); the detail gives the page where it was found when the Evidence names another, and, for an excerpt not found, the numbers that appear nowhere in the files. Numbers side by side in a table row are read one by one.
- **Quality_Report sheet** — one row per article: status, records identified and extracted with the labels of the missing ones, filled cells (%), columns empty in every record, numeric values with Evidence, values verified in the text / not verified / from figures, review flags, AI requests and tokens, and the model.
- **Stronger model only for the record list** — in the model and cost window, *Record list and completeness check with* lets a stronger model list each article's records and check that none is missing (2 requests per article, from its own daily quota) while the model picked below fills the values and the Evidence. The table shows the days needed with both quotas.
- **Reference pages left out of PDFs sent whole** — *Skip reference and acknowledgment pages* (Run Extraction) now also applies to PDFs uploaded to the AI (Gemini, Claude, OpenAI): they go without the pages after the reference list starts, keeping any later page with a figure, table or appendix (about 10% fewer pages on a set of 40 articles). Headings written as `■ REFERENCES` (ACS journals) are now recognized, also for PDFs read as text. Page numbers do not change and the Evidence check still reads the whole PDF.
- **Article kept in Gemini's context cache** — where the plan allows explicit caching for the model, the article (prompt + PDF + supplements) is cached once and every follow-up request about it (record list, check, record groups, Evidence groups) sends only its short instruction. Where it does not (e.g. Flash-Lite on the free plan), requests go as before and Gemini's automatic caching still applies. The log shows the cached tokens.
- **Continue day after day** — *When: Start NOW and continue day after day* waits for each daily quota reset (midnight Pacific Time for Gemini) and goes on with the same model instead of switching to a backup model; an article in progress waits and is finished, not saved as PARTIAL.
- **Re-extract only weak articles** — *Scope: Re-extract ONLY incomplete or poorly verified articles* reads the spreadsheet's Quality_Report and extracts again only the articles marked PARTIAL, with many Evidence values not found in the article text, or with few numeric values backed by Evidence; their rows are replaced and the rest stays.
- **Find Articles Online** — in step 04 Articles, search **Europe PMC**, **PubMed** and **OpenAlex** at once (duplicates removed by DOI). Write the query once (AND, OR, NOT, quotes, parentheses, truncation `*`): ALDET translates it for each database, in title, abstract and keywords by default, with optional limits (years, languages, excluding reviews, preprints or editorials); **Query per Database** shows the exact query each one runs. Select an article to read its abstract with your search words marked; retracted articles are flagged in red, and **Filter the list** narrows the rows shown. Every search saves `search_strategy_<date>.txt` in the `Search` folder, reported as PRISMA-S asks (each database and interface, the full strategy as run, limits, date, records found and retrieved, duplicates removed), ready for the methods and appendix. Tick the articles and **Download Open Access**: ALDET fetches the free PDFs legally (PubMed Central open-access archive, the publisher's open-access link, Unpaywall when you give your e-mail) and the supplementary files of PubMed Central articles, named `<Author><Year>_<Title>.pdf` and `..._supplement.<ext>` so they link to their article. Paywalled articles go to **Get the Rest via CAPES**: log in on the CAPES portal with CAFe (or be on the campus network), and ALDET opens each article in your browser — through your institution's proxy link if you set one — and moves the PDF you download from your Downloads folder into the project, then the next files as its supplements; with **Open the next article automatically** on, the next article opens by itself a few seconds after the PDF is downloaded (a download still running is waited for). **Import List** brings in the searches you ran on the databases' own sites or the articles you included in Rayyan: RIS, BibTeX, CSV (Scopus, PubMed, Rayyan, Web of Science tab-delimited), PubMed/MEDLINE and Web of Science text; several files are merged and de-duplicated, Rayyan's decisions let only the included articles in, and OpenAlex tells which ones have an open copy. Each search is logged in the project's `Search` folder (`search_log.csv` and the full result list) (imports in `import_log.csv`) for the PRISMA flow diagram, and **PRISMA Records** (in the Articles step and in Find Articles Online) shows the records per source and the full texts retrieved, with Copy/Save Summary; **Export List** saves every article with its status.
- **Review Audit inside ALDET** — in step 08, **Review Audit** lists the Audit rows; click one to see its values beside its article. The built-in PDF viewer (PDFium, via `pypdfium2`) has search with every hit highlighted, zoom and page jump, and switches between the main article and its supplements (Word files as text). Correct wrong values, add a note to any column (saved as an Excel comment on that Audit cell) or an observation on the whole row, then **Mark Audited & Next** (VERIFIED if nothing changed, DIVERGENT otherwise; dated and saved into the workbook as soon as you pause, and always when you close the window). Column notes and row observations go into the AI's request in **Improve Prompt with AI**. Existing installs: click *Install* in the Requirements step to add `pypdfium2`; without it, PDFs open in the system viewer.
- **Improve Prompt with AI** — in **Column Accuracy**, this button sends the weakest columns, their current rules, the error examples and your review notes to the AI set in the *AI & API Key* step. Each proposed rule is shown beside the current one, editable and with a checkbox; **Apply Selected Rules** writes the ones you keep into the prompt that produced the workbook (its Prompt Designer answers), bumps its version (V1.0 → V1.1), rebuilds the prompt file and the extraction script, and selects it on the Run Extraction page. A rule shared by several columns is split so only the corrected column changes. It replaces *Copy Report for an AI Chat* (the report can still be copied when the workbook has no Prompt Designer prompt).
- **Leaner Audit sheet** — the sampled rows come in random order (not extraction order) and copy every Database column; the review columns are `Audit_ID`, `Database_Row`, `Audit_Status`, `Audit_Date` and `Observations` (formerly *Discrepancies_Found*). *Sampling_Rule*, *Reviewer_Name* and *Corrected_Values_or_Notes* were removed.
- **Blank Prompt Designer** — no ready-made templates: every box starts empty with a short grey example, and empty optional boxes keep a general default. The Columns table starts empty, and **Save Prompt** needs at least one column. The Excel and prompt file names follow the topic of step 1 until you type your own. *Import Columns from a Prompt* was removed.
- **Articles read once per project** — with Gemini, uploaded articles are recorded in `_internal/state/article_uploads.json` and reused by every prompt of the project while Gemini keeps them (48 h), instead of being sent again. The Extraction page shows how many are ready; **Clear Article Read Cache** (Project Files) forgets them.
- **New prompt selected for extraction** — a prompt just saved in the Designer or the Editor is selected on the Run Extraction page.
- **Simpler Prompt Designer** — plain-language questions with examples on every step; only steps 1 (Topic) and 2 (Columns) are needed, the others are marked optional. The Columns table shows just *Column name* and *What the AI should write here*; type, allowed values and conditions are under **Show advanced settings**. Expert rules and options fold away, **Save Prompt** sits on the last step, *Save Answers* is now **Save Draft**, and **How does it work?** explains the page.
- **Data folder on first start** — clearer choice between creating a new folder and using an existing one; ALDET asks again when the remembered folder no longer exists.
- **Show/Hide Steps** — the step-list button now sits at the left of the top bar, with a label, and never moves.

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

- **Universal Prompt Designer** — six short steps built around one table: the **Columns** table is the closed schema the AI must fill (Group, Column (unit), Key, Type, Allowed values, Rule, Required if). The other steps cover the topic and goal, what one record is, screening, the rules of the field (forbidden assumptions, measurements never to mix, multi-step domain rules, pitfalls, derived columns, a worked example) and options. They produce a short, schema-first Markdown prompt for any discipline. Types, allowed values and *Required if* conditions (e.g. `Design = RCT`) are checked in code, not left to the AI, so the prompt stays short enough for small and free models.
- **Guided saving** — Save sits at the top of the Designer and is highlighted on the last question; the page shows whether your work is saved, and leaving the Designer or Prompt Editor with unsaved changes asks whether to save first. After saving, ALDET tells you what to do next.
- **Supplement markers** — add `_supplement` to a file name (or use **Mark as Supplement of...** in Step 04) so ALDET reads the file as supplementary material of the right article; unlinked supplements are highlighted.
- **Smarter Prompt Editor coach** — prioritized tips (critical / important / polish) with why, how to fix, an example and the exact columns concerned.
- **Unfrozen spreadsheets** — the Excel sheets no longer freeze header rows or columns.
- Sidebar toggle now lives inside the sidebar; all generated prompts are written in English.

---

## Download & Quick Start (Windows & Linux)

Download the program for your operating system (a single `.exe` on Windows, a `.tar.gz` holding one program file on Linux) from the **[GitHub Releases](../../releases)** page. Nothing else needs to be installed: Python and every component are bundled inside it.

### Windows
Works on Windows 10 (version 1809 or newer) and Windows 11. ALDET stays on Qt 6.12, the last Qt release that supports Windows 10.

1. Download **`ALDET_v2.13.2_Beta_Windows.exe`** (you can rename it to `ALDET.exe`) and put it anywhere, e.g. your Desktop.
2. Double-click it. The first start of each session takes a few seconds while the program unpacks itself.
   - Windows SmartScreen may warn about an unrecognized app the first time: click **"More info" → "Run anyway"**.
   - Opening it again while it is running brings the existing window forward.
3. Tip: right-click the file → **"Pin to Start"** or **"Send to → Desktop (create shortcut)"**.

### Linux (x86_64)
1. Download **`ALDET_v2.13.2_Beta_Linux_x86_64.tar.gz`** and extract it (right-click → **"Extract Here"**, or `tar -xzf ALDET_v*_Linux_x86_64.tar.gz`). You get an **`ALDET`** folder with the program inside.
2. Open the folder and double-click **`ALDET`** (or run `./ALDET/ALDET` from a terminal). On first start ALDET adds itself, with its icon, to your applications menu.
   - To update, extract the newer download in the same place: the program is replaced and your projects stay.
   - Built on Ubuntu 22.04: works on Ubuntu 22.04+, Debian 12+, Fedora 36+, Mint 21+ and similar. If the window does not open, install the Qt display library: `sudo apt install libxcb-cursor0`.

### Where your data lives
The program file holds no data. On first start ALDET asks where to create its **data folder**, which keeps your projects, API keys (`.env`) and settings; the suggested place is an `ALDET` folder next to the program file, or on Linux the extracted `ALDET` folder itself (you can pick any other with **Browse...**). ALDET remembers the choice, so updating is just replacing the program file with the newer download. The first-start window offers two choices: **Create a new ALDET folder**, or **Use a folder I already have** (one with a `Projects` folder inside). If the remembered folder was deleted or moved (or is on a drive that is not connected), ALDET asks again instead of recreating it empty.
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
- **Linux:** run `_internal/bin/START_ALDET.sh` from a terminal. On first run it creates a private Python environment (`.venv`) and installs `_internal/requirements.txt` (needs Python 3.10+ and `python3-venv`; set `ALDET_PYTHON` to choose another Python). It prefers the system Python over a conda/Anaconda one, because a `.venv` built from conda's Python loads conda's graphics libraries into Qt 6 and the window crashes with *Segmentation fault*; a `.venv` built that way by an older version is rebuilt automatically.

From source, your data stays inside the repository folder (`Projects/`, `.env`), which Git ignores.

### Building the executable locally
PyInstaller builds for the system it runs on (Windows → `.exe`, Linux → Linux binary):

```bash
python _internal/bin/build_release.py
```

Any Python 3.9+ works, conda included: the script builds inside its own clean environment (`build/venv-<platform>`, created and filled from `_internal/requirements-build.txt` on the first run), so packages from your main environment never end up in the executable. The result goes to `release/` together with its `.sha256` file, after a self-test (`--aldet-self-test`) confirms every bundled component loads.

### Pre-commit check
Turn it on once per clone:

```bash
git config core.hooksPath .githooks
```

Before each commit that touches Python, `.githooks/pre-commit` compiles the staged files and runs the self-test from source (about 2 seconds); it also refuses a staged `.env` file or `Projects/` data. `git commit --no-verify` skips it once.

### Branch workflow
- `main` holds released code only. It changes only through a pull request from `develop`, and each merge publishes a release (see below).
- `develop` is the everyday base. Small changes can go straight to it.
- Bigger or experimental work goes on a short-lived branch created from `develop` (e.g. `fix/...`, `feature/...`), merged back into `develop` through a pull request, and then deleted.

### Publishing a release
Work happens on `develop`; `main` only receives merges from `develop`.
1. On `develop`, update `APP_VERSION_NUMBER` / `APP_RELEASE_STAGE` in `_internal/src/launcher.py` and rename `## Unreleased` above to `## What's New in v<version> (<Stage>)`. `python _internal/bin/changelog.py draft` lists the commits since the last release as bullets to start from.
2. Open a pull request from `develop` into `main` and merge it.
3. GitHub Actions builds the Windows `.exe` and the Linux `.tar.gz` and publishes them as release `v<version>-<stage>` (e.g. `v2.5.0-beta`), with that README section as the release text (`changelog.py notes`). If that release already exists, nothing is published, so bump the version to release again.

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
| **`Quality_Report`** | One row per article: completeness (records identified vs extracted, missing labels), filled cells, Evidence coverage and how much of it was confirmed in the article text, review flags, AI requests and tokens |
| **`Review_Flags`** | Values a person should check (no Evidence, possible unit error, removed by the schema, not found in the text, read from a figure), with a `Reviewer_Decision` column |
| **`Audit`** | Random sample of full Database rows (every column), in random order, plus `Audit_ID`, `Database_Row`, `Audit_Status` (PENDING / VERIFIED / DIVERGENT), `Audit_Date` and `Observations` |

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
| **`Prompts/`** | **Protocols**: The project's extraction prompts (`.docx`, `.txt`, `.md`, `.config.json`) and the generic starter guide. A Markdown prompt with a column table `\| Key \| Excel_header \| Type \| Allowed \| Rule \|` is a **closed schema**: the AI can only use those keys, values outside `Type`/`Allowed` and empty columns whose optional `Required_if` condition holds are first sent back to the AI once with the exact problems (in groups of 8 records, up to 3 extra calls per article, only for articles with problems), then anything still wrong is blanked and noted in `Pending_issues`; no column is ever created automatically. The Prompt Designer saves this format. `<!-- -->` comments are notes for humans and are not sent to the AI. |
| **`Results/`** | **Outputs**: Finished 6-sheet Excel workbooks (`.xlsx`) and UTF-8 `.csv` exports. |
| **`_internal/`** | Managed automatically: resume checkpoints, failed-file lists, AI settings, generated extractor and run logs. |
| **`project.json`** | Project name, description and dates. |

### Source Code (Repository)
| Item | Purpose |
| :--- | :--- |
| **`_internal/src/`** | Application source code: `aldet_app.py` (entry point), `gui_app.py` + `gui/` (interface), `extractor/` (extraction engine). Map: [ARCHITECTURE.md](ARCHITECTURE.md). |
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
5. **05 · Prompt Designer** — six steps: **1 Topic and goal**, **2 Columns**, **3 Records** (one row, new-row rules, special cases), **4 Screening**, **5 Rules** and **6 Options and save**. **Columns** is a typed schema table. The **Key** is filled from the column name (grey) unless you type your own. Every box starts empty with a grey example; empty optional boxes keep a general default. Start from a blank form or one of your saved prompts (it opens on the Columns step). The file names in step 6 follow your topic until you type your own. **Previous / Next** only move between steps. **Save Prompt** and **Preview** sit at the top of the page, Save is highlighted on the last step, and a status label shows whether your answers are saved (leaving with unsaved changes asks first). The prompt is saved as Markdown (`.md`). After saving, choose **Run Extraction**, **Open in Prompt Editor** or stay. All extracted text is written in English, and the audit share is set in step 08.
6. **06 · Prompt Editor** *(optional)* — Edit the prompt text with a live quality score and prioritized tips (critical / important / polish), each with why it matters, how to fix it, an example, and the exact columns concerned; section jump and Find/Replace; **Open in Word** edits the `.docx`, and the changes are loaded when you return to ALDET. Markdown (`.md`) prompts are edited as plain text, here or in any text editor, and saved as they are.
7. **07 · Run Extraction** — Hash-cached PDF reading (Gemini uploads reused by every prompt of the project for up to 48 h), reference-page trimming (also for PDFs sent whole), Evidence located in the article text without AI requests (optionally completed by the AI), per-article checkpoints (pause and resume any time), rate limiting, retries, progress + ETA and scheduling.
8. **08 · Audit & Results** — Open the Excel workbook and add a random-sample **`Audit`** sheet to check the AI's work. **Review in ALDET:** **Review Audit** shows each sampled row beside its article and supplements (where each value was found, selectable text, search, zoom, page jump); correct values, add column notes or a row observation, and **Mark Audited & Next**. **Or in Excel:** in the Audit sheet, correct each wrong cell directly in the row (or clear it when the article does not report the value), set `Audit_Status` to VERIFIED or DIVERGENT, save and close Excel, and click **Column Accuracy**. ALDET compares every reviewed row with the AI's original and reports, per column, the accuracy and the counts of wrong, missed and invented values, with error examples. The table is saved as a `Column_Accuracy` sheet. **Improve Prompt with AI** asks your AI for better rules for the weakest columns, from the errors and your review notes; you pick the ones to keep, and ALDET writes them into the prompt and rebuilds it. Then run a new pilot. Creating a new Audit sheet over reviewed rows asks first, because the reviews would be lost.

Tools: **Free API Schedule** (daily quota resets and off-peak hours on your local clock) and **Files & Error Logs** (clean up old runs, copy an error report).

---

## Privacy & Security

- API keys are stored locally in `.env` with owner-only (`0600`) permissions and **never** transmitted anywhere except the chosen AI provider.
- Developer error logs (`_internal/logs/`) automatically redact API keys, bearer tokens, and URL credentials.
- Spreadsheet cells are sanitized against Excel formula injection (`=`, `+`, `-`, `@`), and all file operations validate paths against directory traversal.

---

## License

Released under the [MIT License](LICENSE).
