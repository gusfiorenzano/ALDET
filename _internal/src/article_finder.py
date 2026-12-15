"""
ALDET · Find Articles Online (no Qt here: the dialog lives in article_search_dialog.py).

Search
  Europe PMC, PubMed and OpenAlex are queried with the same search; the results are merged
  and de-duplicated by DOI (or PMID / title when there is no DOI).

Legal download only
  1. PubMed Central open-access archive (public AWS bucket of the NLM): the PDF and the
     supplementary files of open-access PMC articles.
  2. The open-access PDF link that OpenAlex gives.
  3. Unpaywall (needs the researcher's e-mail, as Unpaywall asks).
  4. Europe PMC supplementary files (.zip) for PMC articles.
  Paywalled articles are left for the CAPES / institutional flow: ALDET opens them in the
  browser (through the institution's proxy when one is set) and moves the file the researcher
  downloads into the project (see DownloadWatcher).

Files get safe names: '<Author><Year>_<Title words>.pdf' and '<same stem>_supplement[_N].<ext>',
so the extraction links every supplement to its article.
"""

import csv
import datetime
import io
import json
import os
import re
import time
import unicodedata
import zipfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple
from urllib.parse import quote

import requests

from aldet_shared import SUPPLEMENT_MARKER
from filenames import normalize_filename, topic_slug
from projects import ARTICLE_EXTENSIONS

USER_AGENT = "ALDET/2.5 (academic literature data extractor)"
TIMEOUT = 40
MAX_FILE_BYTES = 300 * 1024 * 1024
MAX_UNZIPPED_BYTES = 600 * 1024 * 1024
DATABASES = ("Europe PMC", "PubMed", "OpenAlex")
PMC_BUCKET = "https://pmc-oa-opendata.s3.amazonaws.com"
FIGURE_EXTENSIONS = {".jpg", ".jpeg", ".gif", ".png", ".tif", ".tiff", ".bmp", ".svg"}
PARTIAL_DOWNLOAD_SUFFIXES = (".crdownload", ".part", ".partial", ".download", ".tmp")

Progress = Optional[Callable[[str], None]]


@dataclass
class Article:
    title: str = ""
    authors: List[str] = field(default_factory=list)
    year: str = ""
    journal: str = ""
    doi: str = ""
    pmid: str = ""
    pmcid: str = ""
    sources: List[str] = field(default_factory=list)
    is_oa: bool = False
    oa_pdf_url: str = ""
    has_suppl: bool = False

    def key(self) -> str:
        if self.doi:
            return "doi:" + self.doi
        if self.pmid:
            return "pmid:" + self.pmid
        return "title:" + _title_key(self.title)

    def first_author_surname(self) -> str:
        if not self.authors:
            return ""
        a = self.authors[0].strip()
        if "," in a:                      # 'Dolan, Eimear'
            return a.split(",")[0].strip()
        parts = a.split()
        if len(parts) >= 2 and re.fullmatch(r"[A-Z]{1,3}\.?", parts[-1]):  # 'Dolan E' (PubMed style)
            return " ".join(parts[:-1])
        return parts[-1] if parts else ""  # 'Eimear Dolan'

    def citation(self) -> str:
        au = self.first_author_surname() or "Anon."
        if len(self.authors) > 1:
            au += " et al."
        return f"{au} ({self.year or 's.d.'}) {self.title}"

    def doi_url(self) -> str:
        return f"https://doi.org/{self.doi}" if self.doi else ""

    def landing_url(self) -> str:
        if self.doi:
            return self.doi_url()
        if self.pmid:
            return f"https://pubmed.ncbi.nlm.nih.gov/{self.pmid}/"
        return ""


def clean_doi(doi: str) -> str:
    d = (doi or "").strip()
    d = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", d, flags=re.IGNORECASE)
    return d.lower()


def _title_key(title: str) -> str:
    plain = unicodedata.normalize("NFKD", title or "").encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "", plain.lower())[:120]


def _session() -> requests.Session:
    s = requests.Session()
    s.headers["User-Agent"] = USER_AGENT
    return s


# ==============================================================================
# SEARCH
# ==============================================================================

def search_europepmc(query: str, limit: int, s: requests.Session) -> Tuple[int, List[Article]]:
    out: List[Article] = []
    cursor, total = "*", 0
    while len(out) < limit:
        r = s.get("https://www.ebi.ac.uk/europepmc/webservices/rest/search", timeout=TIMEOUT, params={
            "query": query, "format": "json", "resultType": "lite", "cursorMark": cursor,
            "pageSize": min(1000, limit - len(out)),
        })
        r.raise_for_status()
        d = r.json()
        total = int(d.get("hitCount") or 0)
        rows = (d.get("resultList") or {}).get("result") or []
        for x in rows:
            out.append(Article(
                title=(x.get("title") or "").rstrip("."),
                authors=[a.strip() for a in (x.get("authorString") or "").rstrip(".").split(",") if a.strip()],
                year=str(x.get("pubYear") or ""),
                journal=x.get("journalTitle") or "",
                doi=clean_doi(x.get("doi") or ""),
                pmid=str(x.get("pmid") or ""),
                pmcid=x.get("pmcid") or "",
                sources=["Europe PMC"],
                is_oa=x.get("isOpenAccess") == "Y",
                has_suppl=x.get("hasSuppl") == "Y",
            ))
        nxt = d.get("nextCursorMark")
        if not rows or not nxt or nxt == cursor:
            break
        cursor = nxt
    return total, out[:limit]


def search_pubmed(query: str, limit: int, s: requests.Session) -> Tuple[int, List[Article]]:
    base = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/"
    r = s.get(base + "esearch.fcgi", timeout=TIMEOUT,
              params={"db": "pubmed", "term": query, "retmax": min(limit, 9999), "retmode": "json"})
    r.raise_for_status()
    res = r.json().get("esearchresult") or {}
    total, ids = int(res.get("count") or 0), res.get("idlist") or []
    out: List[Article] = []
    for i in range(0, len(ids), 200):
        if i:
            time.sleep(0.4)  # NCBI: at most 3 requests per second without an API key
        r = s.post(base + "esummary.fcgi", timeout=TIMEOUT,
                   data={"db": "pubmed", "id": ",".join(ids[i:i + 200]), "retmode": "json"})
        r.raise_for_status()
        result = r.json().get("result") or {}
        for uid in result.get("uids") or []:
            x = result.get(uid) or {}
            aid = {a.get("idtype"): a.get("value", "") for a in x.get("articleids") or []}
            pmc = aid.get("pmc", "") or ""
            out.append(Article(
                title=(x.get("title") or "").rstrip("."),
                authors=[a.get("name", "") for a in x.get("authors") or [] if a.get("name")],
                year=(re.search(r"\d{4}", x.get("pubdate") or "") or [""])[0] if x.get("pubdate") else "",
                journal=x.get("fulljournalname") or x.get("source") or "",
                doi=clean_doi(aid.get("doi", "")),
                pmid=str(uid),
                pmcid=pmc if pmc.startswith("PMC") else "",
                sources=["PubMed"],
            ))
    return total, out


def search_openalex(query: str, limit: int, s: requests.Session, api_key: str = "") -> Tuple[int, List[Article]]:
    out: List[Article] = []
    cursor, total = "*", 0
    while len(out) < limit and cursor:
        params = {"search": query, "per-page": min(200, limit - len(out)), "cursor": cursor,
                  "select": "doi,display_name,publication_year,authorships,primary_location,open_access,"
                            "best_oa_location,ids"}
        if api_key:
            params["api_key"] = api_key
        r = s.get("https://api.openalex.org/works", params=params, timeout=TIMEOUT)
        r.raise_for_status()
        d = r.json()
        total = int((d.get("meta") or {}).get("count") or 0)
        rows = d.get("results") or []
        for x in rows:
            ids = x.get("ids") or {}
            best = x.get("best_oa_location") or {}
            src = ((x.get("primary_location") or {}).get("source") or {})
            pmid = (ids.get("pmid") or "").rstrip("/").rsplit("/", 1)[-1]
            pmcid = (ids.get("pmcid") or "").rstrip("/").rsplit("/", 1)[-1]
            out.append(Article(
                title=x.get("display_name") or "",
                authors=[(a.get("author") or {}).get("display_name", "") for a in x.get("authorships") or []],
                year=str(x.get("publication_year") or ""),
                journal=src.get("display_name") or "",
                doi=clean_doi(x.get("doi") or ""),
                pmid=pmid if pmid.isdigit() else "",
                pmcid=pmcid if pmcid.upper().startswith("PMC") else "",
                sources=["OpenAlex"],
                is_oa=bool((x.get("open_access") or {}).get("is_oa")),
                oa_pdf_url=best.get("pdf_url") or "",
            ))
        cursor = (d.get("meta") or {}).get("next_cursor")
        if not rows:
            break
    return total, out[:limit]


def merge(lists: Iterable[List[Article]]) -> List[Article]:
    """One Article per paper: fills gaps of the first record with the others' data."""
    merged: Dict[str, Article] = {}
    alias: Dict[str, str] = {}  # pmid / title keys -> main key
    for arts in lists:
        for a in arts:
            keys = [k for k in (("doi:" + a.doi) if a.doi else "", ("pmid:" + a.pmid) if a.pmid else "",
                                "title:" + _title_key(a.title) if len(_title_key(a.title)) > 20 else "") if k]
            main = next((alias[k] for k in keys if k in alias), None)
            if main is None:
                main = a.key()
                merged[main] = a
            else:
                m = merged[main]
                for f in ("title", "year", "journal", "doi", "pmid", "pmcid", "oa_pdf_url"):
                    if not getattr(m, f) and getattr(a, f):
                        setattr(m, f, getattr(a, f))
                if not m.authors and a.authors:
                    m.authors = a.authors
                m.is_oa = m.is_oa or a.is_oa
                m.has_suppl = m.has_suppl or a.has_suppl
                m.sources += [x for x in a.sources if x not in m.sources]
            for k in keys:
                alias.setdefault(k, main)
    return list(merged.values())


def search(query: str, databases: List[str], limit_per_db: int, openalex_key: str = "",
           progress: Progress = None) -> Tuple[List[Article], Dict[str, Dict[str, Any]]]:
    """Returns (merged articles, per-database summary {db: {total, retrieved, error}})."""
    s = _session()
    lists: List[List[Article]] = []
    summary: Dict[str, Dict[str, Any]] = {}
    for db in databases:
        if progress:
            progress(f"Searching {db}...")
        try:
            if db == "Europe PMC":
                total, arts = search_europepmc(query, limit_per_db, s)
            elif db == "PubMed":
                total, arts = search_pubmed(query, limit_per_db, s)
            elif db == "OpenAlex":
                total, arts = search_openalex(query, limit_per_db, s, openalex_key)
            else:
                continue
            summary[db] = {"total": total, "retrieved": len(arts), "error": ""}
            lists.append(arts)
        except Exception as e:  # one database down must not stop the others
            summary[db] = {"total": 0, "retrieved": 0, "error": _short_error(e)}
    return merge(lists), summary


def _short_error(e: Exception) -> str:
    if isinstance(e, requests.HTTPError) and e.response is not None:
        return f"HTTP {e.response.status_code}"
    return f"{type(e).__name__}: {e}"[:200]


# ==============================================================================
# FILE NAMES
# ==============================================================================

def article_stem(a: Article) -> str:
    """'Dolan2019_Muscular_Atrophy_Sarcopenia_Elderly' (ASCII, no supplement marker words)."""
    sur = normalize_filename(a.first_author_surname().replace(" ", "")) or "Article"
    stem = f"{sur[:30]}{a.year or ''}"
    words = topic_slug(re.sub(r"(?i)\bsupp\w*|\bsi\b|\besm\b", " ", a.title), max_words=5, max_chars=45)
    return normalize_filename(f"{stem}_{words}" if words else stem)


def unique_name(folder: Path, stem: str, ext: str, taken: Optional[Set[str]] = None) -> str:
    taken = taken if taken is not None else set()
    existing = {p.name.lower() for p in folder.iterdir()} if folder.is_dir() else set()
    n = 1
    while True:
        name = f"{stem}{ext}" if n == 1 else f"{stem}_{n}{ext}"
        if name.lower() not in existing and name.lower() not in taken:
            taken.add(name.lower())
            return name
        n += 1


def supplement_name(folder: Path, main_stem: str, ext: str) -> str:
    existing = {p.name.lower() for p in folder.iterdir()} if folder.is_dir() else set()
    n = 1
    while True:
        suffix = SUPPLEMENT_MARKER if n == 1 else f"{SUPPLEMENT_MARKER}_{n}"
        name = f"{main_stem}{suffix}{ext.lower()}"
        if name.lower() not in existing:
            return name
        n += 1


def is_pdf_bytes(head: bytes) -> bool:
    return b"%PDF" in head[:1024]


# ==============================================================================
# DOWNLOAD (open access only)
# ==============================================================================

def _fetch(s: requests.Session, url: str, want_pdf: bool = False) -> Optional[bytes]:
    """Body of url (None when not found, too big or — with want_pdf — not a PDF)."""
    try:
        with s.get(url, timeout=TIMEOUT, stream=True, allow_redirects=True) as r:
            if r.status_code != 200:
                return None
            buf = io.BytesIO()
            for chunk in r.iter_content(256 * 1024):
                buf.write(chunk)
                if buf.tell() > MAX_FILE_BYTES:
                    return None
                if want_pdf and buf.tell() >= 1024 and not is_pdf_bytes(buf.getvalue()[:1024]):
                    return None  # an HTML landing page or a bot check, not the PDF
            data = buf.getvalue()
            if want_pdf and not is_pdf_bytes(data[:1024]):
                return None
            return data
    except requests.RequestException:
        return None


def _pmc_record(s: requests.Session, pmcid: str) -> Optional[Dict[str, Any]]:
    """Metadata JSON of the latest version of an open-access PMC article in the NLM bucket."""
    pmcid = pmcid.upper()
    try:
        r = s.get(PMC_BUCKET + "/", params={"list-type": "2", "prefix": f"{pmcid}."}, timeout=TIMEOUT)
        if r.status_code != 200:
            return None
        versions = sorted({int(v) for v in re.findall(rf"<Key>{pmcid}\.(\d+)/", r.text)})
        if not versions:
            return None
        v = versions[-1]
        r = s.get(f"{PMC_BUCKET}/{pmcid}.{v}/{pmcid}.{v}.json", timeout=TIMEOUT)
        return r.json() if r.status_code == 200 else None
    except (requests.RequestException, ValueError):
        return None


def _s3_to_https(url: str) -> str:
    return re.sub(r"^s3://pmc-oa-opendata/", PMC_BUCKET + "/", url.split("?", 1)[0])


def _is_pmc_supplement(fname: str) -> bool:
    """PMC media: figures are '-g001.jpg', inline graphics '-i001', supplements '-s001.<ext>'."""
    low = fname.lower()
    ext = os.path.splitext(low)[1]
    return bool(re.search(r"[-_.]s\d+\.[a-z0-9]+$", low)) or (ext not in FIGURE_EXTENSIONS and ext != ".xml")


def _save_supplement_bytes(folder: Path, main_stem: str, fname: str, data: bytes) -> List[str]:
    """Saves one supplement (a .zip is unpacked: each supported file becomes a supplement)."""
    ext = os.path.splitext(fname)[1].lower()
    saved: List[str] = []
    if ext == ".zip":
        try:
            zf = zipfile.ZipFile(io.BytesIO(data))
        except zipfile.BadZipFile:
            return saved
        total = 0
        for info in zf.infolist():
            base = os.path.basename(info.filename)
            m_ext = os.path.splitext(base)[1].lower()
            if info.is_dir() or not base or base.startswith(".") or "__MACOSX" in info.filename:
                continue
            if m_ext not in ARTICLE_EXTENSIONS or m_ext in FIGURE_EXTENSIONS:
                continue
            total += info.file_size
            if total > MAX_UNZIPPED_BYTES:
                break
            name = supplement_name(folder, main_stem, m_ext)
            (folder / name).write_bytes(zf.read(info))
            saved.append(name)
        return saved
    if ext not in ARTICLE_EXTENSIONS:
        return saved
    name = supplement_name(folder, main_stem, ext)
    (folder / name).write_bytes(data)
    saved.append(name)
    return saved


def _unpaywall_pdf_urls(s: requests.Session, doi: str, email: str) -> List[str]:
    try:
        r = s.get(f"https://api.unpaywall.org/v2/{quote(doi, safe='/')}", params={"email": email}, timeout=TIMEOUT)
        if r.status_code != 200:
            return []
        d = r.json()
    except (requests.RequestException, ValueError):
        return []
    locs = [d.get("best_oa_location") or {}] + list(d.get("oa_locations") or [])
    urls: List[str] = []
    for loc in locs:
        for k in ("url_for_pdf",):
            u = (loc or {}).get(k) or ""
            if u and u not in urls:
                urls.append(u)
    return urls


def download_open_access(a: Article, folder: Path, email: str = "", progress: Progress = None,
                         taken: Optional[Set[str]] = None) -> Dict[str, Any]:
    """Tries every legal open-access source. Returns {status, file, supplements, source}.
    status: 'downloaded' | 'not_open_access'."""
    folder.mkdir(parents=True, exist_ok=True)
    s = _session()
    stem = os.path.splitext(unique_name(folder, article_stem(a), ".pdf", taken))[0]
    result: Dict[str, Any] = {"status": "not_open_access", "file": "", "supplements": [], "source": ""}

    def say(msg: str) -> None:
        if progress:
            progress(msg)

    pdf: Optional[bytes] = None
    supp_files: List[Tuple[str, bytes]] = []
    if a.pmcid:
        say("PubMed Central open-access archive...")
        rec = _pmc_record(s, a.pmcid)
        if rec:
            if rec.get("pdf_url"):
                pdf = _fetch(s, _s3_to_https(rec["pdf_url"]), want_pdf=True)
                if pdf:
                    result["source"] = "PubMed Central"
            for m in rec.get("media_urls") or []:
                url = _s3_to_https(m)
                fname = url.rsplit("/", 1)[-1]
                if _is_pmc_supplement(fname):
                    data = _fetch(s, url)
                    if data:
                        supp_files.append((fname, data))
    if pdf is None and a.oa_pdf_url:
        say("Open-access link from OpenAlex...")
        pdf = _fetch(s, a.oa_pdf_url, want_pdf=True)
        if pdf:
            result["source"] = "OpenAlex OA link"
    if pdf is None and a.doi and email:
        say("Unpaywall...")
        for u in _unpaywall_pdf_urls(s, a.doi, email):
            pdf = _fetch(s, u, want_pdf=True)
            if pdf:
                result["source"] = "Unpaywall"
                break
    if pdf is None:
        if taken is not None:
            taken.discard(f"{stem}.pdf".lower())
        return result
    (folder / f"{stem}.pdf").write_bytes(pdf)
    result.update(status="downloaded", file=f"{stem}.pdf")
    if a.pmcid and not supp_files and a.has_suppl:
        say("Europe PMC supplementary files...")
        z = _fetch(s, f"https://www.ebi.ac.uk/europepmc/webservices/rest/{a.pmcid}/supplementaryFiles")
        if z and z[:2] == b"PK":
            supp_files.append(("supplementary.zip", z))
    for fname, data in supp_files:
        result["supplements"] += _save_supplement_bytes(folder, stem, fname, data)
    return result


# ==============================================================================
# CAPES / INSTITUTIONAL ACCESS
# ==============================================================================

CAPES_PORTAL = "https://www.periodicos.capes.gov.br/"


def institutional_url(a: Article, proxy_prefix: str) -> str:
    """Article link opened through the institution's proxy (EZproxy style '...login?url=')
    or directly (works on the campus network, where access is by IP)."""
    target = a.landing_url()
    if not target:
        return ""
    p = (proxy_prefix or "").strip()
    if not p:
        return target
    if "{url}" in p:
        return p.replace("{url}", target)
    if "{doi}" in p and a.doi:
        return p.replace("{doi}", a.doi)
    return p + target


class DownloadWatcher:
    """Finds files that finish downloading in a folder (the browser's Downloads folder)."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self._known: Set[str] = set(self._names())
        self._sizes: Dict[str, int] = {}

    def _names(self) -> List[str]:
        try:
            return [p.name for p in self.folder.iterdir() if p.is_file()]
        except OSError:
            return []

    def poll(self) -> List[Path]:
        """New files whose size did not change since the previous poll (download finished)."""
        ready: List[Path] = []
        for name in self._names():
            if name in self._known:
                continue
            low = name.lower()
            if name.startswith(".") or low.endswith(PARTIAL_DOWNLOAD_SUFFIXES):
                continue
            try:
                size = (self.folder / name).stat().st_size
            except OSError:
                continue
            if size > 0 and self._sizes.get(name) == size:
                self._known.add(name)
                self._sizes.pop(name, None)
                ready.append(self.folder / name)
            else:
                self._sizes[name] = size
        return ready

    def busy(self) -> bool:
        """True while a new file is still downloading or not handed over yet (a browser temp file,
        or a finished file that poll() has not returned)."""
        return any(n not in self._known and not n.startswith(".") for n in self._names())


def file_kind(path: Path) -> str:
    """'pdf' | 'supplement' | 'unsupported'."""
    ext = path.suffix.lower()
    if ext == ".pdf":
        try:
            with open(path, "rb") as f:
                return "pdf" if is_pdf_bytes(f.read(1024)) else "unsupported"
        except OSError:
            return "unsupported"
    if ext == ".zip" or ext in ARTICLE_EXTENSIONS:
        return "supplement"
    return "unsupported"


def move_in_main(src: Path, folder: Path, a: Article) -> str:
    name = unique_name(folder, article_stem(a), ".pdf")
    _move(src, folder / name)
    return name


def move_in_supplement(src: Path, folder: Path, main_file: str) -> List[str]:
    stem = os.path.splitext(main_file)[0]
    if src.suffix.lower() == ".zip":
        saved = _save_supplement_bytes(folder, stem, src.name, src.read_bytes())
        src.unlink(missing_ok=True)
        return saved
    name = supplement_name(folder, stem, src.suffix)
    _move(src, folder / name)
    return [name]


def _move(src: Path, dst: Path) -> None:
    import shutil
    shutil.move(str(src), str(dst))


# ==============================================================================
# PROJECT RECORDS (search log for PRISMA, list of found articles)
# ==============================================================================

def registry_path(state_dir: Path) -> Path:
    return state_dir / "found_articles.json"


def load_registry(state_dir: Path) -> Dict[str, Any]:
    try:
        d = json.loads(registry_path(state_dir).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_registry(state_dir: Path, reg: Dict[str, Any]) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    tmp = registry_path(state_dir).with_suffix(".tmp")
    tmp.write_text(json.dumps(reg, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, registry_path(state_dir))


def registry_entry(a: Article, status: str, file: str = "", supplements: Optional[List[str]] = None,
                   source: str = "") -> Dict[str, Any]:
    return {"article": asdict(a), "status": status, "file": file, "supplements": supplements or [],
            "source": source, "date": datetime.date.today().isoformat()}


CSV_FIELDS = ["Title", "Authors", "Year", "Journal", "DOI", "PMID", "PMCID", "Found_in", "Open_Access",
              "Status", "File", "Supplements"]


def _csv_row(a: Article, entry: Optional[Dict[str, Any]]) -> List[str]:
    e = entry or {}
    return [a.title, "; ".join(a.authors), a.year, a.journal, a.doi, a.pmid, a.pmcid, ", ".join(a.sources),
            "yes" if a.is_oa else "", e.get("status", ""), e.get("file", ""), "; ".join(e.get("supplements") or [])]


def write_search_records(search_dir: Path, query: str, summary: Dict[str, Dict[str, Any]],
                         articles: List[Article]) -> Path:
    """Appends the search to search_log.csv and writes the full result list (for PRISMA)."""
    search_dir.mkdir(parents=True, exist_ok=True)
    now = datetime.datetime.now()
    log = search_dir / "search_log.csv"
    new = not log.exists()
    with open(log, "a", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["Date", "Database", "Query", "Records_in_database", "Records_retrieved", "Error",
                        "Unique_after_duplicates_removed"])
        for db, s in summary.items():
            w.writerow([now.strftime("%Y-%m-%d %H:%M"), db, query, s["total"], s["retrieved"], s["error"],
                        len(articles)])
    out = search_dir / f"results_{now.strftime('%Y%m%d_%H%M%S')}.csv"
    write_articles_csv(out, articles, {})
    return out


def write_articles_csv(path: Path, articles: List[Article], registry: Dict[str, Any]) -> None:
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(CSV_FIELDS)
        for a in articles:
            w.writerow(_csv_row(a, registry.get(a.key())))


def article_from_dict(d: Dict[str, Any]) -> Article:
    known = set(Article.__dataclass_fields__)
    return Article(**{k: v for k, v in (d or {}).items() if k in known})
