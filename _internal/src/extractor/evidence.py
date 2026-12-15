"""
Evidence check against the article text (no AI request): is the excerpt really in the article,
do its numbers match the recorded value.
"""

import re
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from extractor.fields import _as_float, is_missing_val
from extractor.inputs import normalize_text_for_matching
from extractor.documents import _TRAILING_SECTION_RE, extract_text_from_non_pdf, extract_text_from_pdf


# ---------------------------------------------------------------------------
# Evidence check against the article text (no AI request): is the excerpt in the
# file, does the value appear in it, and where in the article is it?
# ---------------------------------------------------------------------------

_NUM_TOKEN_RE = re.compile(r"[-\u2212\u2013]?\d[\d\u2009\u202f\u00a0 .,]*\d|[-\u2212\u2013]?\d")

_INTRO_RE = re.compile(r"(?im)^\s*(?:\d+\.?\s+)?introduction\s*$")

_METHODS_RE = re.compile(r"(?im)^\s*(?:\d+(?:\.\d+)?\.?\s+)?(?:materials?\s+and\s+methods|experimental(?:\s+section)?|methods|materials|methodology)\s*$")

_PAGE_MARK_RE = re.compile(r"---\s*PDF\s+Page\s+(\d+)\s*---", re.IGNORECASE)

UNIT_FACTORS = (1e3, 1e-3, 1e2, 1e-2, 1e4, 1e-4, 1e6, 1e-6, 60.0, 1 / 60.0, 3600.0, 1 / 3600.0, 24.0, 1 / 24.0)

FIGURE_SOURCES = {"FIGURE", "FIGURE_LABEL", "DIGITIZED", "SUPPLEMENT_FIGURE"}

def number_readings(token: str) -> Tuple[List[float], bool]:
    """Every value a printed number can mean, and whether its format is ambiguous.

    "2 000" / "2\u202f000" -> 2000; "2,5" -> 2.5; "1,234.5" -> 1234.5; "2,000" and "2.000" -> 2000 or 2
    (ambiguous: thousands separator in one convention, decimal in the other)."""
    t = token.strip().replace("\u2212", "-").replace("\u2013", "-")
    t = re.sub(r"(?<=\d)[\u2009\u202f\u00a0 ](?=\d{3}(?:\D|$))", "", t)
    t = re.sub(r"\s+", "", t).strip(".,")
    if not t or t == "-":
        return [], False
    try:
        if "," in t and "." in t:
            dec = "," if t.rfind(",") > t.rfind(".") else "."
            other = "." if dec == "," else ","
            return [float(t.replace(other, "").replace(dec, "."))], False
        for sep in (",", "."):
            if sep in t:
                if re.fullmatch(r"-?\d{1,3}(?:" + re.escape(sep) + r"\d{3})+", t):
                    as_thousands = float(t.replace(sep, ""))
                    as_decimal = float(t.replace(sep, ".")) if t.count(sep) == 1 else None
                    return ([as_thousands] + ([as_decimal] if as_decimal is not None else [])), as_decimal is not None
                if t.count(sep) == 1:
                    return [float(t.replace(sep, "."))], False
                return [], False
        return [float(t)], False
    except ValueError:
        return [], False

def _token_pieces(token: str) -> List[str]:
    """A number token and, when it holds plain spaces, each part on its own: in a table row "4.01 128"
    is two numbers, while "2 000" may be one (both readings are kept)."""
    parts = token.split()
    return [token] + (parts if len(parts) > 1 else [])

def value_in_text(value: Any, text: str) -> str:
    """'' if the number is not in the text, else VERIFIED / VERIFIED_AMBIGUOUS_FORMAT / VERIFIED_UNIT_CONVERSION."""
    target = _as_float(value)
    if target is None:
        sval = str(value or "").strip()
        if not sval:
            return ""
        compact_val = _compact_with_index(sval)[0]
        if sval.lower() in text.lower() or (len(compact_val) >= 2 and compact_val in _compact_with_index(text)[0]):
            return "VERIFIED"
        # "18.9 ± 0.4", "2.37 to 2.46 mm": every number of the value must be in the text
        nums = [r[0] for r in (number_readings(m.group(0))[0] for m in _NUM_TOKEN_RE.finditer(sval)) if r]
        found = [value_in_text(n, text) for n in nums]
        if nums and all(found):
            return "VERIFIED" if all(f == "VERIFIED" for f in found) else next(f for f in found if f != "VERIFIED")
        return ""
    best = ""
    for piece in (p for m in _NUM_TOKEN_RE.finditer(text) for p in _token_pieces(m.group(0))):
        readings, ambiguous = number_readings(piece)
        for r in readings:
            for cand in (r, -r):
                if abs(cand - target) <= 0.005 * max(abs(target), 1e-12):
                    if not ambiguous:
                        return "VERIFIED"
                    best = "VERIFIED_AMBIGUOUS_FORMAT"
                elif not best and target and any(abs(cand * f - target) <= 0.005 * abs(target) for f in UNIT_FACTORS):
                    best = "VERIFIED_UNIT_CONVERSION"
    return best

def _compact_with_index(text: str) -> Tuple[str, List[int]]:
    """Lower-case letters and digits only (line-break hyphens joined), with each char's original position."""
    text = re.sub(r"(?<=[a-z])-\s*\n\s*(?=[a-z])", lambda m: " " * len(m.group(0)), text)
    chars, idx = [], []
    for i, ch in enumerate(text.lower()):
        if ch.isalnum():
            chars.append(ch)
            idx.append(i)
    return "".join(chars), idx

CLOSE_MATCH_MIN = 0.8        # share of the excerpt's 3-word sequences on one page: a close match

NOT_VERBATIM_MIN_WORDS = 0.85  # share of its words on one page (with every number): not word for word

def _plain_words(text: str) -> List[str]:
    return re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", text).lower())

def _number_set(text: str) -> set:
    out = set()
    for m in _NUM_TOKEN_RE.finditer(text):
        for piece in _token_pieces(m.group(0)):
            out.update(round(abs(r), 6) for r in number_readings(piece)[0])
    return out

def _numbers_missing(excerpt: str, numbers: set) -> List[str]:
    """Numbers printed in the excerpt that are not in the set (a token counts if read whole or part by part)."""
    def present(tok: str) -> bool:
        readings = number_readings(tok)[0]
        return not readings or any(round(abs(r), 6) in numbers for r in readings)
    missing: List[str] = []
    for m in _NUM_TOKEN_RE.finditer(excerpt):
        pieces = _token_pieces(m.group(0))
        if present(pieces[0]) or (len(pieces) > 1 and all(present(p) for p in pieces[1:])):
            continue
        missing += [p for p in (pieces[1:] or pieces) if not present(p)]
    return missing

def _numbers_all_in(excerpt: str, numbers: set) -> bool:
    """True when every number printed in the excerpt (in any of its readings) is in the set."""
    return not _numbers_missing(excerpt, numbers)

class ArticleTexts:
    """Full text (references included) of an article's files, for the Evidence check."""

    def __init__(self, main_path: Path, supplement_paths: List[Path]):
        self.docs: Dict[str, Tuple[str, str, List[int], int, int, int]] = {}
        for i, p in enumerate([main_path] + list(supplement_paths)):
            try:
                if p.suffix.lower() == ".pdf":
                    txt = extract_text_from_pdf(p, max_chars=10 ** 8, trim_references=False)
                else:
                    txt = extract_text_from_non_pdf(p, max_chars=10 ** 8)
            except Exception:
                continue
            if not txt or txt.startswith("[Could not") or txt.startswith("[Image file"):
                continue
            compact, idx = _compact_with_index(txt)
            ref_start = len(txt) + 1
            if i == 0:
                min_pos = int(len(txt) * 0.45)
                ref_start = next((m.start() for m in _TRAILING_SECTION_RE.finditer(txt) if m.start() >= min_pos), ref_start)
            intro = _INTRO_RE.search(txt) if i == 0 else None
            meth = _METHODS_RE.search(txt, intro.end()) if intro else None
            intro_span = (intro.end(), meth.start()) if (intro and meth) else (-1, -1)
            self.docs[p.name] = (txt, compact, idx, ref_start, intro_span[0], intro_span[1])

    def _ordered(self, filename: Any) -> List[str]:
        names = list(self.docs)
        fn = normalize_text_for_matching(str(filename or ""))
        if fn:
            hit = [n for n in names if normalize_text_for_matching(n) == fn or fn in normalize_text_for_matching(n)
                   or normalize_text_for_matching(Path(n).stem) in fn]
            return hit + [n for n in names if n not in hit]
        return names

    def _pages(self, name: str) -> List[Dict[str, Any]]:
        """Per page of a file (built on first use): its span in the text, 3-word sequences, words and numbers.
        Each page also appears joined to the next, for an excerpt that runs over a page break."""
        cache = self.__dict__.setdefault("_page_cache", {})
        if name not in cache:
            txt = self.docs[name][0]
            marks = list(_PAGE_MARK_RE.finditer(txt))
            spans = [(int(m.group(1)), m.end(), marks[k + 1].start() if k + 1 < len(marks) else len(txt))
                     for k, m in enumerate(marks)] or [(0, 0, len(txt))]
            pages = []
            for no, a, b in spans:
                w = _plain_words(txt[a:b])
                pages.append({"page": no, "span": (a, b), "words": set(w), "numbers": _number_set(txt[a:b]),
                              "grams": {tuple(w[i:i + 3]) for i in range(len(w) - 2)}})
            joined = [{"page": x["page"], "span": (x["span"][0], y["span"][1]), "words": x["words"] | y["words"],
                       "numbers": x["numbers"] | y["numbers"], "grams": x["grams"] | y["grams"]}
                      for x, y in zip(pages, pages[1:])]
            cache[name] = pages + joined
        return cache[name]

    def _near_match(self, name: str, excerpt: str) -> Tuple[Optional[int], float, bool]:
        """(position in the text, share matched, word for word?) of an excerpt that is not found as written:
        a close match (most of its 3-word sequences on one page), or its words and every number on one page."""
        import bisect
        _, compact, idx, _, _, _ = self.docs[name]

        def where(pg: Dict[str, Any], pieces: List[str]) -> int:
            """Position in the text of the first piece found inside the page (the page start otherwise)."""
            a, b = bisect.bisect_left(idx, pg["span"][0]), bisect.bisect_left(idx, pg["span"][1])
            for piece in pieces:
                k = compact.find(_compact_with_index(piece)[0], a, b)
                if k >= 0:
                    return idx[k]
            return pg["span"][0]

        words = _plain_words(excerpt)
        grams = [tuple(words[i:i + 3]) for i in range(len(words) - 2)]
        best_pg, best = None, 0.0
        if len(grams) >= 2:
            for pg in self._pages(name):
                cov = sum(g in pg["grams"] for g in grams) / len(grams)
                if cov >= CLOSE_MATCH_MIN and cov > best:
                    best_pg, best = pg, cov
            if best_pg is not None:
                return where(best_pg, ["".join(g) for g in grams if g in best_pg["grams"]][:5]), best, True
        bag = set(words)
        if len(bag) >= 2:
            for pg in self._pages(name):
                cov = len(bag & pg["words"]) / len(bag)
                if cov >= NOT_VERBATIM_MIN_WORDS and _numbers_all_in(excerpt, pg["numbers"]):
                    return where(pg, sorted((w for w in bag & pg["words"] if len(w) >= 4), key=len, reverse=True)[:5]), cov, False
        return None, 0.0, False

    def _verdict(self, ev: Dict[str, Any], value: Any, name: str, orig: int, note: str, verbatim: bool) -> Tuple[str, str]:
        txt, _, _, ref_start, i0, i1 = self.docs[name]
        page = None
        for pm in _PAGE_MARK_RE.finditer(txt, 0, orig + 1):
            page = pm.group(1)
        loc = f"{name}" + (f", PDF page {page}" if page else "")
        stated = re.search(r"\d+", str(ev.get("PDF_Page") or ""))
        if page and stated and stated.group(0) != page:
            loc += f" - Evidence says page {stated.group(0)}"
        if note:
            loc += f"; {note}"
        if orig >= ref_start:
            return "FROM_REFERENCES", f"Excerpt found in the reference list ({loc}): probably another study"
        if i0 <= orig < i1:
            return "FROM_INTRODUCTION", f"Excerpt found in the Introduction ({loc}): check it is this study's value"
        if is_missing_val(value):
            return ("TEXT_FOUND" if verbatim else "TEXT_NOT_VERBATIM"), loc
        res = value_in_text(value, str(ev.get("Short_Excerpt") or ""))
        if res:
            return (res if verbatim else "VERIFIED_NOT_VERBATIM"), loc
        if str(ev.get("Value_Source") or "").upper().split(" ")[0] == "CALCULATED":
            return "TEXT_FOUND_CALCULATED", f"Excerpt found ({loc}); value is a calculation"
        return "VALUE_NOT_IN_EXCERPT", f"Excerpt found ({loc}) but {value} is not in it"

    def check(self, ev: Dict[str, Any], value: Any) -> Tuple[str, str]:
        """(Auto_Check, detail) for one Evidence entry and the value recorded in the Database."""
        excerpt = str(ev.get("Short_Excerpt") or "")
        source = str(ev.get("Value_Source") or "").upper().split(" ")[0]
        fig = str(ev.get("Table_Figure") or "")
        is_fig = source in FIGURE_SOURCES or fig.strip().lower().startswith(("fig", "scheme", "graph"))
        where = f"{fig if not is_missing_val(fig) else 'figure'}, page {ev.get('PDF_Page') or '?'}, {ev.get('Filename') or ''}".strip(", ")
        if is_missing_val(excerpt) or len(re.sub(r"\W", "", excerpt)) < 4:
            if is_fig:
                return "FIGURE_REVIEW", where
            return "NO_EXCERPT", "Evidence has no excerpt to look for"
        if not self.docs:
            return "NOT_CHECKED", "Article text not available"
        ex_compact, _ = _compact_with_index(excerpt)
        names = self._ordered(ev.get("Filename"))
        for name in names:
            _, compact, idx, _, _, _ = self.docs[name]
            pos = compact.find(ex_compact)
            if pos < 0 and len(ex_compact) >= 40:
                chunks = [ex_compact[k:k + 20] for k in range(0, len(ex_compact) - 19, 20)]
                hits = [compact.find(c) for c in chunks]
                found = [h for h in hits if h >= 0]
                if chunks and len(found) / len(chunks) >= 0.6:
                    pos = found[0]
            if pos >= 0:
                return self._verdict(ev, value, name, idx[pos], "", True)
        # not found as written: a close match, or a table header joined to a cell / a reworded sentence
        for name in names:
            orig, cov, verbatim = self._near_match(name, excerpt)
            if orig is not None:
                note = f"close match ({cov:.0%})" if verbatim else f"not word for word: {cov:.0%} of its words and every number on this page"
                return self._verdict(ev, value, name, orig, note, verbatim)
        if is_fig:
            return "FIGURE_REVIEW", where
        everywhere: set = set()
        for name in names:
            for pg in self._pages(name):
                everywhere |= pg["numbers"]
        absent = _numbers_missing(excerpt, everywhere)
        detail = "Excerpt not found in the article or its supplements"
        if absent:
            detail += "; these numbers appear nowhere in the files: " + ", ".join(dict.fromkeys(absent[:6]))
        return "NOT_FOUND", detail
