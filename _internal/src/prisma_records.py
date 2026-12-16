"""
ALDET · PRISMA records of a project (no Qt here: the window is in prisma_dialog.py).

Everything comes from files ALDET already writes:
  Search/search_log.csv        one row per database per online search (Find Articles Online),
                               with the strategy as run and its limits (PRISMA-S)
  Search/search_strategy_*.txt the full report of each online search (PRISMA-S)
  Search/import_log.csv        one row per imported file (Import List)
  Search/results_*.csv,
  Search/imported_*.csv        the full list of each search / import
  _internal/state/found_articles.json   what happened to each article (downloaded, CAPES, skipped)

ALDET only covers identification and retrieval of full texts. Screening of titles and abstracts
(Rayyan, Covidence...) and the eligibility decisions are the researcher's: the summary says so.
"""

import csv
import datetime
from pathlib import Path
from typing import Any, Dict, List

import article_finder as af


def search_dir(project_dir: Path) -> Path:
    return project_dir / "Search"


def _read_csv(path: Path) -> List[Dict[str, str]]:
    try:
        with open(path, newline="", encoding="utf-8-sig") as f:
            return list(csv.DictReader(f))
    except (OSError, csv.Error):
        return []


def _int(v: Any) -> int:
    try:
        return int(float(str(v).replace(",", "").strip()))
    except (TypeError, ValueError):
        return 0


def collect(project_dir: Path, state_dir: Path) -> Dict[str, Any]:
    sd = search_dir(project_dir)
    searches = [{
        "date": r.get("Date", ""), "kind": "Online search", "source": r.get("Database", ""),
        "detail": (r.get("Query_as_run") or r.get("Query", ""))
                  + (f"  [limits: {r['Limits']}]" if r.get("Limits") and r.get("Limits") != "none" else ""),
        "records": _int(r.get("Records_retrieved")),
        "in_database": _int(r.get("Records_in_database")), "error": r.get("Error", ""),
        "unique": _int(r.get("Unique_after_duplicates_removed")),
    } for r in _read_csv(sd / "search_log.csv")]
    imports = [{
        "date": r.get("Date", ""), "kind": "Imported file", "source": r.get("Source", "") or r.get("Format", ""),
        "detail": r.get("File", "") + (" (Rayyan included only)" if r.get("Only_Rayyan_included") else ""),
        "records": _int(r.get("Records_imported")), "in_database": _int(r.get("Records_in_file")),
        "error": r.get("Error", ""), "unique": _int(r.get("Unique_after_duplicates_removed")),
    } for r in _read_csv(sd / "import_log.csv")]
    entries = sorted(searches + imports, key=lambda e: e["date"])

    reg = af.load_registry(state_dir)
    retrieval = {"open_access": 0, "capes": 0, "not_retrieved": 0, "skipped": 0}
    for e in reg.values():
        st = (e or {}).get("status")
        if st == "downloaded":
            retrieval["open_access"] += 1
        elif st == "capes":
            retrieval["capes"] += 1
        elif st == "not_open_access":
            retrieval["not_retrieved"] += 1
        elif st == "skipped":
            retrieval["skipped"] += 1
    retrieval["sought"] = sum(retrieval.values())
    retrieval["retrieved"] = retrieval["open_access"] + retrieval["capes"]
    retrieval["not_retrieved_total"] = retrieval["not_retrieved"] + retrieval["skipped"]

    found = list(sd.glob("*.csv")) + list(sd.glob("prisma_summary_*.txt")) + list(sd.glob("search_strategy_*.txt"))
    files = sorted([p for p in found if p.is_file()],
                   key=lambda p: p.stat().st_mtime, reverse=True) if sd.is_dir() else []
    return {"entries": entries, "retrieval": retrieval, "files": files, "folder": sd}


def summary_text(data: Dict[str, Any], project_name: str = "") -> str:
    """Plain-text summary to paste in the thesis notes or next to the PRISMA diagram."""
    lines = [f"ALDET · PRISMA records{(' · ' + project_name) if project_name else ''}",
             f"Generated {datetime.datetime.now().strftime('%Y-%m-%d %H:%M')}", "",
             "IDENTIFICATION (records per source)"]
    if not data["entries"]:
        lines.append("  No search or import logged yet.")
    for e in data["entries"]:
        err = f"  [ERROR: {e['error']}]" if e["error"] else ""
        total = f" of {e['in_database']:,}" if e["in_database"] > e["records"] else ""
        lines.append(f"  {e['date']}  {e['kind']:<13}  {e['source'] or '-':<22}  {e['records']:>6}{total} records"
                     f"  ·  {e['detail']}{err}")
    if data["entries"]:
        last = data["entries"][-1]
        lines.append(f"  Unique after duplicates were removed (last search/import): {last['unique']}")
    r = data["retrieval"]
    lines += ["", "RETRIEVAL OF FULL TEXTS (articles ALDET tried to get)",
              f"  Reports sought for retrieval: {r['sought']}",
              f"  Retrieved: {r['retrieved']} (open access: {r['open_access']} · via CAPES / institution: {r['capes']})",
              f"  Not retrieved: {r['not_retrieved_total']} (no open copy, not tried via CAPES yet: "
              f"{r['not_retrieved']} · skipped in the CAPES flow: {r['skipped']})",
              "",
              "Title/abstract screening and eligibility are not recorded by ALDET: take them from your screening tool "
              "(e.g. Rayyan) and from the Screening sheet of the extraction spreadsheet.",
              f"Files: {data['folder']}"]
    return "\n".join(lines)


def save_summary(data: Dict[str, Any], project_name: str = "") -> Path:
    sd = data["folder"]
    sd.mkdir(parents=True, exist_ok=True)
    out = sd / f"prisma_summary_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}.txt"
    out.write_text(summary_text(data, project_name), encoding="utf-8")
    return out
