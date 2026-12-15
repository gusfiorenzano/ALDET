# ALDET

Desktop app (Python 3.10+, PySide6) that extracts data from academic articles with AI into Excel.
Code: `_internal/src/`. **Read `ARCHITECTURE.md` first**: it maps every module, so open only the file you need.

- Interface: `gui_app.py` (window shell) + `gui/page_*.py` (one file per page).
- Extraction: `extractor/` (`engine.main()` runs a job; settings in `extractor/job.py`). The generated
  scripts in projects hold settings only: never edit them, edit `extractor/`.
- Don't read `Projects/`, `_internal/state/`, `_internal/logs/` or generated scripts: user data, not code.
- Check before committing: `QT_QPA_PLATFORM=offscreen python3 _internal/src/aldet_app.py --aldet-self-test`.
- Code, comments and UI text are in English. Version: `APP_VERSION_NUMBER` in `launcher.py`.
