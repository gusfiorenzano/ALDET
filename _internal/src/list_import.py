"""
ALDET · Import an article list (no Qt here: the dialog lives in article_search_dialog.py).

The formal searches of a review are run on each database's own site (Scopus, Web of Science,
PubMed...) and the screening is often done in Rayyan. Their exports are read here and turned
into the same Article records the online search gives, so they go through the same open-access
download and CAPES flow.

Formats (detected from the content, not the extension)
  RIS (.ris)                    Scopus, Web of Science, PubMed, Rayyan, Zotero, Mendeley, EndNote
  BibTeX (.bib)                 Scopus, Web of Science, Rayyan, Zotero
  CSV / TSV (.csv, .txt)        Scopus, PubMed, Rayyan, Web of Science 'Tab-delimited'
  MEDLINE / PubMed (.nbib, .txt) PubMed 'Save > PubMed format'
  Web of Science plain text     'Plain text file' export (FN/PT/TI/AU ... ER)

Rayyan decisions (the 'RAYYAN-INCLUSION' note) are read so that only the included articles
can be imported.

After reading, OpenAlex is asked (by DOI or PMID, 50 at a time) which articles have an open
copy or a PubMed Central id, so 'Download Open Access' works on the imported list.
"""

import csv
import datetime
import io
import re
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import requests

import article_finder as af
from article_finder import Article, clean_doi

Progress = Optional[Callable[[str], None]]

DECISION_INCLUDED, DECISION_EXCLUDED, DECISION_MAYBE, DECISION_CONFLICT = "Included", "Excluded", "Maybe", "Conflict"


# ==============================================================================
# HELPERS
# ==============================================================================

def _read_text(path: Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-16"):
        try:
            txt = raw.decode(enc)
            if enc == "utf-16" and "\x00" in txt:
                continue
            return txt
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1")


def _year(text: str) -> str:
    m = re.search(r"\b(1[89]\d{2}|20\d{2})\b", text or "")
    return m.group(1) if m else ""


def _doi_in(text: str) -> str:
    m = re.search(r"10\.\d{4,9}/[^\s\"<>{}\[\]]+", text or "")
    return clean_doi(m.group(0).rstrip(".,;")) if m else ""


def _pmid(text: str) -> str:
    t = (text or "").strip()
    m = re.search(r"(?:PMID[:\s]*)?(\d{5,9})\b", t)
    return m.group(1) if m and (t.isdigit() or "pmid" in t.lower()) else ""


def _clean(text: str) -> str:
    t = re.sub(r"\s+", " ", (text or "").replace("{", "").replace("}", "")).strip()
    return t.rstrip(".") if not t.endswith("..") else t


def _split_authors(text: str) -> List[str]:
    t = (text or "").strip().rstrip(".")
    if not t:
        return []
    if ";" in t:
        parts = t.split(";")
    elif re.search(r"\s+and\s+", t):
        parts = re.split(r"\s+and\s+", t)
    elif t.count(",") == 1 and " " not in t.split(",")[0].strip():
        parts = [t]  # one author written 'Surname, Given'
    else:
        parts = t.split(",")  # 'Silva A, Souza B' (PubMed, older Scopus)
    return [_clean(p) for p in parts if _clean(p)]


def rayyan_decision(notes: str) -> str:
    """'Included' | 'Excluded' | 'Maybe' | 'Conflict' | '' from Rayyan's 'RAYYAN-INCLUSION' note."""
    m = re.search(r"RAYYAN-INCLUSION:\s*\{([^}]*)\}", notes or "")
    if not m:
        return ""
    vals = {v.strip().capitalize() for v in re.findall(r"=>\s*\"([^\"]+)\"", m.group(1))}
    if not vals:
        return ""
    if len(vals) > 1:
        return DECISION_CONFLICT
    v = vals.pop()
    return v if v in (DECISION_INCLUDED, DECISION_EXCLUDED, DECISION_MAYBE) else ""


def _make(title: str, authors: List[str], year: str, journal: str, doi: str, pmid: str, pmcid: str,
          source: str) -> Optional[Article]:
    title = _clean(title)
    if not title and not doi and not pmid:
        return None
    pmc = (pmcid or "").strip().upper()
    return Article(title=title, authors=authors, year=_year(year), journal=_clean(journal), doi=clean_doi(doi),
                   pmid=(pmid or "").strip(), pmcid=pmc if re.fullmatch(r"PMC\d+", pmc) else "", sources=[source])


# ==============================================================================
# READERS: each returns [(Article, rayyan decision)]
# ==============================================================================

Record = Tuple[Article, str]


def _tagged_records(text: str, tag_re: str, end_tag: str, cont_indent: int,
                    list_tags: Tuple[str, ...] = ()) -> List[Dict[str, List[str]]]:
    """Generic reader for 'TAG - value' formats with continuation lines (RIS, MEDLINE, WoS).
    In list_tags (WoS authors) each continuation line is one more value, not more text."""
    recs: List[Dict[str, List[str]]] = []
    cur: Dict[str, List[str]] = {}
    last = ""
    rx = re.compile(tag_re)
    for line in text.splitlines():
        m = rx.match(line)
        if m:
            tag, val = m.group(1).strip(), (m.group(2) or "").strip()
            if tag == end_tag:
                if cur:
                    recs.append(cur)
                cur, last = {}, ""
                continue
            cur.setdefault(tag, []).append(val)
            last = tag
        elif last and line.startswith(" " * cont_indent) and line.strip():
            vals = cur[last]
            if last in list_tags:
                vals.append(line.strip())
            else:
                vals[-1] = (vals[-1] + " " + line.strip()).strip()
        elif not line.strip() and end_tag == "" and cur:   # MEDLINE: blank line ends a record
            recs.append(cur)
            cur, last = {}, ""
    if cur:
        recs.append(cur)
    return recs


def _first(rec: Dict[str, List[str]], *tags: str) -> str:
    for t in tags:
        if rec.get(t):
            return rec[t][0]
    return ""


def read_ris(text: str, source: str) -> List[Record]:
    out: List[Record] = []
    for r in _tagged_records(text, r"^([A-Z][A-Z0-9])  -\s?(.*)$", "ER", 6):
        db = _first(r, "DB", "DP").lower()
        src = "Scopus" if "scopus" in db else ("Web of Science" if "web of science" in db or "clarivate" in db
                                               else ("PubMed" if "pubmed" in db or "nlm" in db else source))
        all_txt = " ".join(v for vals in r.values() for v in vals)
        doi = _first(r, "DO") or _doi_in(" ".join(r.get("UR", []) + r.get("L2", []) + r.get("M3", [])))
        pmid = ""
        for t in ("PM", "AN", "C2"):
            pmid = pmid or _pmid(_first(r, t))
        pmid = pmid or _pmid((re.search(r"PMID:\s*\d+", all_txt) or [""])[0])
        pmc = (re.search(r"\bPMC\d+\b", all_txt) or [""])[0]
        a = _make(_first(r, "TI", "T1", "CT", "BT"), [_clean(x) for x in r.get("AU", []) + r.get("A1", [])],
                  _first(r, "PY", "Y1", "DA", "Y2"), _first(r, "T2", "JO", "JF", "JA", "J2", "SO"), doi, pmid, pmc, src)
        if a:
            out.append((a, rayyan_decision(" ".join(r.get("N1", []) + r.get("N2", [])))))
    return out


def read_medline(text: str, source: str) -> List[Record]:
    out: List[Record] = []
    for r in _tagged_records(text, r"^([A-Z][A-Z0-9 ]{1,3})- (.*)$", "", 6):
        if "PMID" not in r and "TI" not in r:
            continue
        ids = " ".join(r.get("LID", []) + r.get("AID", []))
        doi = next((x.split()[0] for x in r.get("LID", []) + r.get("AID", []) if x.endswith("[doi]")), "") or _doi_in(ids)
        a = _make(_first(r, "TI", "BTI"), [_clean(x) for x in (r.get("AU") or r.get("FAU") or [])],
                  _first(r, "DP", "DEP"), _first(r, "JT", "TA"), doi, _first(r, "PMID"), _first(r, "PMC"), "PubMed")
        if a:
            out.append((a, ""))
    return out


def read_wos_plain(text: str, source: str) -> List[Record]:
    out: List[Record] = []
    for r in _tagged_records(text, r"^([A-Z][A-Z0-9])(?: (.*))?$", "ER", 3, ("AU", "AF", "CR")):
        if "TI" not in r and "DI" not in r:
            continue
        a = _make(_first(r, "TI"), [_clean(x) for x in (r.get("AU") or r.get("AF") or [])], _first(r, "PY", "EA"),
                  _first(r, "SO"), _first(r, "DI"), _first(r, "PM"), "", "Web of Science")
        if a:
            out.append((a, ""))
    return out


def _bib_entries(text: str) -> List[Dict[str, str]]:
    entries: List[Dict[str, str]] = []
    i = 0
    while True:
        m = re.compile(r"@(\w+)\s*\{", re.S).search(text, i)
        if not m:
            break
        if m.group(1).lower() in ("comment", "preamble", "string"):
            i = m.end()
            continue
        depth, j = 1, m.end()
        while j < len(text) and depth:
            depth += {"{": 1, "}": -1}.get(text[j], 0)
            j += 1
        body = text[m.end():j - 1]
        i = j
        fields: Dict[str, str] = {}
        k = body.find(",")
        pos = k + 1 if k >= 0 else len(body)
        fm = re.compile(r"\s*([A-Za-z][\w-]*)\s*=\s*", re.S)
        while pos < len(body):
            mm = fm.match(body, pos)
            if not mm:
                break
            name, p = mm.group(1).lower(), mm.end()
            if p < len(body) and body[p] == "{":
                d, q = 1, p + 1
                while q < len(body) and d:
                    d += {"{": 1, "}": -1}.get(body[q], 0)
                    q += 1
                val, pos = body[p + 1:q - 1], q
            elif p < len(body) and body[p] == '"':
                q = body.find('"', p + 1)
                q = len(body) if q < 0 else q
                val, pos = body[p + 1:q], q + 1
            else:
                q = body.find(",", p)
                q = len(body) if q < 0 else q
                val, pos = body[p:q], q
            fields[name] = val.strip()
            c = body.find(",", pos)
            pos = len(body) if c < 0 else c + 1
        entries.append(fields)
    return entries


def read_bibtex(text: str, source: str) -> List[Record]:
    out: List[Record] = []
    for f in _bib_entries(text):
        src = source
        blob = (f.get("source", "") + " " + f.get("url", "")).lower()
        if "scopus" in blob:
            src = "Scopus"
        elif "web of science" in blob or "webofscience" in blob or f.get("unique-id", "").upper().startswith("WOS:"):
            src = "Web of Science"
        a = _make(f.get("title", ""), [_clean(x) for x in re.split(r"\s+and\s+", f.get("author", "")) if x.strip()],
                  f.get("year", "") or f.get("date", ""), f.get("journal", "") or f.get("booktitle", ""),
                  f.get("doi", "") or _doi_in(f.get("url", "")), _pmid(f.get("pmid", "")) or f.get("pmid", "").strip(),
                  f.get("pmcid", ""), src)
        if a:
            out.append((a, rayyan_decision(f.get("note", "") + " " + f.get("annote", "") + " " + f.get("notes", ""))))
    return out


_CSV_COLS = {
    "title": ("title", "article title", "document title", "ti", "titles"),
    "authors": ("authors", "author", "au", "author full names", "af", "author names"),
    "year": ("year", "publication year", "py", "pubyear", "create date", "date"),
    "journal": ("source title", "journal", "so", "journal/book", "source", "publication title", "journal title"),
    "doi": ("doi", "di"),
    "pmid": ("pmid", "pubmed id", "pm", "pubmed_id"),
    "pmcid": ("pmcid", "pmc id"),
    "notes": ("notes", "note"),
    "eid": ("eid", "ut (unique wos id)", "ut", "link", "url"),
}


def read_csv_like(text: str, source: str) -> List[Record]:
    sample = text[:20000]
    first = sample.splitlines()[0] if sample else ""
    delim = "\t" if first.count("\t") > max(first.count(","), first.count(";")) else (
        ";" if first.count(";") > first.count(",") else ",")
    rows = list(csv.reader(io.StringIO(text), delimiter=delim))
    if not rows:
        return []
    header = [h.strip().strip("﻿").lower() for h in rows[0]]
    col: Dict[str, int] = {}
    for key, names in _CSV_COLS.items():
        for n in names:
            if n in header:
                col[key] = header.index(n)
                break
    if "title" not in col and "doi" not in col:
        return []
    joined = " ".join(header)
    src = ("Scopus" if "source title" in header and "eid" in header else
           "Web of Science" if "ut" in header or "ut (unique wos id)" in header or (header[:2] == ["pt", "au"]) else
           "Rayyan" if "notes" in header and "key" in header else
           "PubMed" if "pmid" in header and "citation" in joined else source)

    def g(row: List[str], key: str) -> str:
        i = col.get(key)
        return row[i].strip() if i is not None and i < len(row) else ""

    out: List[Record] = []
    for row in rows[1:]:
        if not any(c.strip() for c in row):
            continue
        link = g(row, "eid")
        a = _make(g(row, "title"), _split_authors(g(row, "authors")), g(row, "year"), g(row, "journal"),
                  g(row, "doi") or _doi_in(link), _pmid(g(row, "pmid")) or g(row, "pmid"), g(row, "pmcid"), src)
        if a:
            out.append((a, rayyan_decision(g(row, "notes"))))
    return out


def detect_format(text: str, path: Path) -> str:
    head = text.lstrip("﻿")[:4000]
    if re.search(r"(?m)^TY  - ", head):
        return "RIS"
    if re.search(r"(?m)^PMID- ", head):
        return "MEDLINE"
    if re.search(r"(?m)^(FN |PT [A-Z]$)", head) and re.search(r"(?m)^(TI|AU) ", head):
        return "Web of Science text"
    if re.search(r"@\w+\s*\{", head):
        return "BibTeX"
    return "CSV"


READERS = {"RIS": read_ris, "MEDLINE": read_medline, "Web of Science text": read_wos_plain,
           "BibTeX": read_bibtex, "CSV": read_csv_like}


def read_file(path: Path) -> Tuple[str, List[Record]]:
    """(format, records) of one exported file."""
    text = _read_text(path)
    fmt = detect_format(text, path)
    return fmt, READERS[fmt](text, path.name)


# ==============================================================================
# OPEN ACCESS LOOKUP
# ==============================================================================

def enrich_with_openalex(articles: List[Article], api_key: str = "", progress: Progress = None) -> int:
    """Fills PMCID, PMID/DOI, journal and the open-access link from OpenAlex. Returns how many matched."""
    s = af._session()
    by_doi = {a.doi: a for a in articles if a.doi}
    by_pmid = {a.pmid: a for a in articles if a.pmid and not a.doi}
    matched = 0
    jobs: List[Tuple[str, List[str]]] = []
    dois, pmids = list(by_doi), list(by_pmid)
    jobs += [("doi", dois[i:i + 50]) for i in range(0, len(dois), 50)]
    jobs += [("pmid", pmids[i:i + 50]) for i in range(0, len(pmids), 50)]
    for n, (kind, chunk) in enumerate(jobs, 1):
        if progress:
            progress(f"Checking open access in OpenAlex ({n}/{len(jobs)})...")
        params = {"filter": f"{kind}:" + "|".join(chunk), "per-page": 50,
                  "select": "doi,ids,open_access,best_oa_location,primary_location,publication_year"}
        if api_key:
            params["api_key"] = api_key
        try:
            r = s.get("https://api.openalex.org/works", params=params, timeout=af.TIMEOUT)
            r.raise_for_status()
            rows = r.json().get("results") or []
        except (requests.RequestException, ValueError):
            continue
        for x in rows:
            ids = x.get("ids") or {}
            doi = clean_doi(x.get("doi") or "")
            pmid = (ids.get("pmid") or "").rstrip("/").rsplit("/", 1)[-1]
            a = by_doi.get(doi) or by_pmid.get(pmid)
            if not a:
                continue
            matched += 1
            pmcid = (ids.get("pmcid") or "").rstrip("/").rsplit("/", 1)[-1].upper()
            if pmcid.startswith("PMC") and not a.pmcid:
                a.pmcid = pmcid
                a.has_suppl = True  # lets the download also try Europe PMC's supplementary files
            if pmid.isdigit() and not a.pmid:
                a.pmid = pmid
            if doi and not a.doi:
                a.doi = doi
            if not a.year and x.get("publication_year"):
                a.year = str(x["publication_year"])
            if not a.journal:
                a.journal = (((x.get("primary_location") or {}).get("source") or {}).get("display_name") or "")
            a.is_oa = a.is_oa or bool((x.get("open_access") or {}).get("is_oa"))
            a.oa_pdf_url = a.oa_pdf_url or ((x.get("best_oa_location") or {}).get("pdf_url") or "")
    return matched


# ==============================================================================
# IMPORT
# ==============================================================================

def import_files(paths: List[Path], only_included: bool = False, openalex_key: str = "",
                 progress: Progress = None) -> Tuple[List[Article], List[Dict[str, Any]]]:
    """Reads every file, keeps Rayyan's included records when asked, merges duplicates (DOI, PMID,
    title) and checks open access. Returns (articles, per-file summary)."""
    lists: List[List[Article]] = []
    summary: List[Dict[str, Any]] = []
    for p in paths:
        if progress:
            progress(f"Reading {p.name}...")
        try:
            fmt, recs = read_file(p)
        except (OSError, ValueError, csv.Error) as e:
            summary.append({"file": p.name, "format": "?", "source": "", "records": 0, "imported": 0,
                            "decisions": {}, "error": f"{type(e).__name__}: {e}"[:200]})
            continue
        decisions: Dict[str, int] = {}
        for _a, d in recs:
            if d:
                decisions[d] = decisions.get(d, 0) + 1
        kept = [a for a, d in recs if not only_included or not decisions or d == DECISION_INCLUDED]
        srcs = sorted({s for a in kept for s in a.sources})
        summary.append({"file": p.name, "format": fmt, "source": ", ".join(srcs), "records": len(recs),
                        "imported": len(kept), "decisions": decisions, "error": ""})
        lists.append(kept)
    articles = af.merge(lists)
    if articles:
        enrich_with_openalex(articles, openalex_key, progress)
    return articles, summary


def write_import_records(search_dir: Path, summary: List[Dict[str, Any]], articles: List[Article],
                         only_included: bool) -> Path:
    """Appends the import to Search/import_log.csv and writes the merged list (for PRISMA)."""
    search_dir.mkdir(parents=True, exist_ok=True)
    now = datetime.datetime.now()
    log = search_dir / "import_log.csv"
    new = not log.exists()
    with open(log, "a", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["Date", "File", "Format", "Source", "Records_in_file", "Records_imported",
                        "Only_Rayyan_included", "Error", "Unique_after_duplicates_removed"])
        for s in summary:
            w.writerow([now.strftime("%Y-%m-%d %H:%M"), s["file"], s["format"], s["source"], s["records"],
                        s["imported"], "yes" if only_included and s["decisions"] else "", s["error"], len(articles)])
    out = search_dir / f"imported_{now.strftime('%Y%m%d_%H%M%S')}.csv"
    af.write_articles_csv(out, articles, {})
    return out
