"""
Evidence check against the article text (no AI request): is the excerpt really in the article,
do its numbers match the recorded value. ArticleTexts.locate() also finds where a value is printed,
so ALDET writes that Evidence itself instead of asking the AI.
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
        if _as_float(value) is None and not re.search(r"\d", str(value)):
            return "TEXT_FOUND_INTERPRETED", f"Excerpt found ({loc}); '{value}' is a category or wording that sums it up"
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

    # -----------------------------------------------------------------------
    # Locating a value in the text (no AI request): the Evidence of values that
    # are printed in the article is written by ALDET; only the rest goes to the AI.
    # -----------------------------------------------------------------------

    def _blocked(self, name: str) -> List[Tuple[int, int]]:
        """Spans a value must not be taken from: page markers, the reference list and the Introduction."""
        cache = self.__dict__.setdefault("_blocked_cache", {})
        if name not in cache:
            txt, _, _, ref_start, i0, i1 = self.docs[name]
            spans = [(m.start(), m.end()) for m in _PAGE_MARK_RE.finditer(txt)]
            spans.append((ref_start, len(txt) + 1))
            if i0 >= 0:
                spans.append((i0, i1))
            cache[name] = spans
        return cache[name]

    def _number_index(self, name: str) -> Dict[float, List[Tuple[int, str]]]:
        """Every number printed in a file (outside the blocked spans): |value| -> [(position, printed text)]."""
        cache = self.__dict__.setdefault("_num_index_cache", {})
        if name not in cache:
            txt = self.docs[name][0]
            blocked = self._blocked(name)
            index: Dict[float, List[Tuple[int, str]]] = {}
            for m in _NUM_TOKEN_RE.finditer(txt):
                if any(a <= m.start() < b for a, b in blocked):
                    continue
                tok = m.group(0)
                seen: set = set()
                for piece in _token_pieces(tok):
                    off = m.start() + max(0, tok.find(piece))
                    for r in number_readings(piece)[0]:
                        key = round(abs(r), 6)
                        if (key, off) not in seen:
                            seen.add((key, off))
                            index.setdefault(key, []).append((off, piece.strip()))
            cache[name] = index
        return cache[name]

    def _page_at(self, name: str, pos: int) -> Optional[str]:
        page = None
        for pm in _PAGE_MARK_RE.finditer(self.docs[name][0], 0, pos + 1):
            page = pm.group(1)
        return page

    def _excerpt_at(self, name: str, pos: int, length: int) -> Tuple[str, bool]:
        """(excerpt around a match, looks like a table row): its sentence in prose, its line (with the
        lines next to it when short) elsewhere. Taken from the text as it is, so the Evidence check finds it."""
        txt = self.docs[name][0]

        def line_span(p: int) -> Tuple[int, int]:
            s = txt.rfind("\n", 0, p) + 1
            e = txt.find("\n", p)
            return s, (len(txt) if e < 0 else e)

        ls, le = line_span(pos)
        line = txt[ls:le]
        is_row = len(_NUM_TOKEN_RE.findall(line)) >= 3 and len(_plain_words(line)) <= 30
        if le - ls > 320:
            dot = txt.rfind(". ", ls, pos)
            s = max(dot + 2 if dot >= 0 else ls, pos - 220)
            dot = txt.find(". ", pos + length, le)
            e = min(le if dot < 0 else dot + 1, pos + length + 220)
        else:
            s, e = ls, le
            if e - s < 60:
                if s > 1:
                    ps, pe = line_span(s - 2)
                    if txt[ps:pe].strip() and not _PAGE_MARK_RE.search(txt[ps:pe]):
                        s = ps
                if e + 1 < len(txt):
                    ns, ne = line_span(e + 1)
                    if txt[ns:ne].strip() and not _PAGE_MARK_RE.search(txt[ns:ne]):
                        e = ne
        while s < pos and s > 0 and txt[s - 1].isalnum():
            s += 1
        while e > pos + length and e < len(txt) and txt[e].isalnum():
            e -= 1
        return re.sub(r"\s+", " ", txt[s:e]).strip(), is_row

    def _candidates(self, value: Any) -> Tuple[List[Tuple[str, int, int, str]], bool]:
        """([(file, position, length, printed text)], distinctive) of a value in the files.

        A number (or a value led by numbers: "18.9 ± 0.4", "2.37-2.46 mm") is matched by its printed
        number(s), every number of the value within 120 characters; any other value word for word.
        Distinctive values (three or more digits, not a round number; text of six or more characters)
        are unlikely to be in the article by chance."""
        sval = str(value).strip()
        num_tokens = [m.group(0) for m in _NUM_TOKEN_RE.finditer(sval)]
        letters = re.sub(r"[^A-Za-z]", "", _NUM_TOKEN_RE.sub("", sval)).lower()
        target = _as_float(value)
        out: List[Tuple[str, int, int, str]] = []
        if target is not None or (num_tokens and (len(letters) <= 3 or letters in ("to", "and"))):
            readings = [number_readings(t)[0] for t in num_tokens] if target is None else [[target]]
            if not readings or not all(readings):
                return [], False
            first, others = readings[0][0], [r[0] for r in readings[1:]]
            digits = re.sub(r"\D", "", re.sub(r"\.0+$", "", sval))
            distinctive = bool(others) or (len(digits) >= 3 and not (float(first).is_integer() and first % 10 == 0))
            for name in self.docs:
                index = self._number_index(name)
                for pos, printed in index.get(round(abs(first), 6), []):
                    if all(any(abs(p - pos) <= 120 for p, _ in index.get(round(abs(o), 6), [])) for o in others):
                        out.append((name, pos, len(printed), printed))
            return out, distinctive
        if len(sval) < 3 or len(sval) > 60 or sval.lower() in _GENERIC_VALUES:
            return [], False
        pattern = re.compile(r"(?<!\w)" + r"\s+".join(re.escape(w) for w in sval.split()) + r"(?!\w)", re.IGNORECASE)
        for name in self.docs:
            txt = self.docs[name][0]
            blocked = self._blocked(name)
            for m in pattern.finditer(txt):
                if not any(a <= m.start() < b for a, b in blocked):
                    out.append((name, m.start(), m.end() - m.start(), m.group(0)))
        return out, len(sval) >= 6

    def _score_places(self, cands: List[Tuple[str, int, int, str]], column: str, hint_words: set,
                      is_number: bool, check_unit: bool) -> List[Tuple[Any, ...]]:
        """Places a value is printed, best first: (score, label hits, column words within 40 characters,
        unit bonus, file, position, length, printed text). Numbering (Table 5, Eq. 1) and ratios are left
        out; with check_unit, so are places followed by a unit other than the column's."""
        col_words = _column_words(column)
        col_unit = _column_unit(column) if check_unit else ""
        scored = []
        for name, pos, length, printed in cands:
            txt = self.docs[name][0]
            before = txt[max(0, pos - 14): pos]
            if is_number and (_NUMBERING_BEFORE_RE.search(before) or re.search(r"\d\s*[:/]\s*$", before)):
                continue  # "Table 5", "Figure 2", "Eq. (1)", "ref 12", the 1 of "4:1": not a value
            unit_bonus = 0
            if is_number and col_unit:
                after = _unit_after(txt[pos + length: pos + length + 30])
                if after and after != col_unit:
                    continue
                unit_bonus = 3 if after == col_unit else 0
            words = set(_plain_words(txt[max(0, pos - 250): pos + length + 250]))
            near = set(_plain_words(txt[max(0, pos - 40): pos + length + 40]))
            label_hits = len(hint_words & words)
            col_hits = sum(1 for cw in col_words if any(w.startswith(cw) for w in words))
            col_near = sum(1 for cw in col_words if any(w.startswith(cw) for w in near))
            scored.append((label_hits + col_hits + 2 * col_near + unit_bonus, label_hits, col_near, unit_bonus,
                           name, pos, length, printed))
        scored.sort(key=lambda s: -s[0])
        return scored

    def _page_span(self, name: str, page: str) -> Optional[Tuple[int, int]]:
        """(start, end) of a PDF page in a file's text; None if the file has no such page."""
        txt = self.docs[name][0]
        marks = list(_PAGE_MARK_RE.finditer(txt))
        for k, m in enumerate(marks):
            if m.group(1) == page:
                return m.end(), (marks[k + 1].start() if k + 1 < len(marks) else len(txt))
        return None

    def _phrase_places(self, name: str, phrase: str) -> List[Tuple[str, int, int, str]]:
        """Every place a phrase is printed in a file, tolerant to spaces, line breaks, hyphenation and
        symbols (letters and digits only are compared)."""
        _, compact, idx, _, _, _ = self.docs[name]
        cp = _compact_with_index(phrase)[0]
        out: List[Tuple[str, int, int, str]] = []
        if len(cp) < 2:
            return out
        k = compact.find(cp)
        while k >= 0 and len(out) < 60:
            a, b = idx[k], idx[k + len(cp) - 1] + 1
            out.append((name, a, b - a, self.docs[name][0][a:b]))
            k = compact.find(cp, k + 1)
        return out

    def from_hint(self, value: Any, column: str, hint: str, hint_words: set) -> Dict[str, Any]:
        """A whole Evidence entry (without Record_ID) built from the AI's short hint for a value:
        "<text as printed>|p<page>|<table or figure>|<calc, fig, digitized or a note>", every part
        after the first optional and in any order ("supp" or a file name points to a supplement).

        The printed text is looked for on the given page (anywhere in the files when it is not there),
        and the place that best fits the column and the record is taken, with its sentence or table
        row as the excerpt. When it is in none of the files, the entry keeps the printed text as its
        excerpt, so the Evidence check marks it for review. Nothing the AI said is dropped: the printed
        text goes to Original_Value, the table or figure to Table_Figure, a note to Pending_Issue."""
        parts = [p.strip() for p in str(hint).split("|")]
        printed = parts[0] if parts else ""
        page = where = file_hint = section = ""
        source = ""
        notes: List[str] = []
        for part in parts[1:]:
            low = part.lower().strip(" .")
            if not part:
                continue
            m = re.fullmatch(r"(?:p|pg|page)\.?\s*(\d+)", low)
            if m:
                page = m.group(1)
            elif low in ("calc", "calculated", "computed", "derived"):
                source = "CALCULATED"
            elif low in ("fig", "figure", "figure_label", "label"):
                source = source or "FIGURE_LABEL"
            elif low in ("digitized", "digitised", "graph", "plot", "read from graph"):
                source = "DIGITIZED"
            elif low in ("supp", "supplement", "si", "supplementary", "esi"):
                file_hint = file_hint or "supplement"
            elif re.match(r"(?:tab(?:le)?|fig(?:ure)?|scheme|chart|graph)\.?\s*[a-z]?s?\d", low) or re.fullmatch(r"[tfs]\d+[a-z]?", low):
                where = part
            elif re.search(r"\.(?:pdf|docx?|xlsx?|csv|txt)$", low):
                file_hint = part
            elif re.fullmatch(r"(?:\d+(?:\.\d+)*\.?\s*)?(?:abstract|introduction|(?:materials?\s+and\s+)?methods?|materials|"
                              r"experimental(?:\s+section)?|results?(?:\s+and\s+discussion)?|discussion|conclusions?|"
                              r"supporting\s+information|appendix)", low):
                section = part
            else:
                notes.append(part)
        names = list(self.docs)
        if file_hint == "supplement":
            names = names[1:] + names[:1]
        elif file_hint:
            names = self._ordered(file_hint)
        is_number_led = bool(printed) and bool(_NUM_TOKEN_RE.match(printed.strip()))
        best = None
        if printed and not is_missing_val(printed):
            for restrict in ((True, False) if page else (False,)):
                for name in names:
                    span = self._page_span(name, page) if restrict else None
                    if restrict and span is None:
                        continue
                    # Numbers are matched as whole printed numbers (the 0.1 of "0.01" or "10.1016" is not
                    # 0.1 or 10); text, and numbers not found that way, letter for letter.
                    cands = [c for c in self._candidates(printed)[0] if c[0] == name] if is_number_led else []
                    if not cands and not is_number_led:
                        cands = self._phrase_places(name, printed)
                    if span:
                        cands = [c for c in cands if span[0] <= c[1] < span[1]]
                    blocked = self._blocked(name)
                    cands = [c for c in cands if not any(a <= c[1] < b for a, b in blocked)] or cands
                    if cands:
                        scored = self._score_places(cands, column, hint_words, is_number_led, False)
                        if scored:
                            best = scored[0]
                            break
                if best:
                    break
        entry: Dict[str, Any] = {
            "Column_Name": column, "Original_Value": printed if printed else "NaN", "Recorded_Value": value,
            "Table_Figure": where or "NaN", "Section": section or "NaN",
            "Pending_Issue": "; ".join(notes) if notes else "NaN",
        }
        if best:
            _, _, _, _, name, pos, length, _ = best
            excerpt, is_row = self._excerpt_at(name, pos, length)
            found_page = self._page_at(name, pos)
            if where.lower().startswith(("t", "tab")):
                is_row = True
            entry.update({
                "Value_Source": (source or ("TABLE" if is_row else "TEXT")) + " (from AI hint)",
                "Filename": name, "PDF_Page": found_page or page or "NaN", "Short_Excerpt": excerpt,
            })
        else:
            if not source and where.lower().startswith("f"):
                source = "FIGURE_LABEL"
            entry.update({
                "Value_Source": (source or "TEXT") + " (from AI hint)",
                "Filename": names[0] if names else "NaN", "PDF_Page": page or "NaN",
                "Short_Excerpt": printed if printed else "NaN",
            })
        return entry

    def locate(self, value: Any, column: str, hint_words: set) -> Optional[Dict[str, Any]]:
        """An Evidence entry (without Record_ID) for a value printed in the article, or None.

        Each place the value is printed is scored by the record's label words (hint_words) and the
        column name's words within 250 characters (twice for those within 40), and by the unit printed
        after it: a unit that differs from the column's ("60 °C" for a time in s, "1 min" for a value in
        s) rules the place out, the column's own unit counts 3. A place is taken only when it clearly
        wins: a distinctive value printed once, or the place with the highest score (for a common value
        such as 7 or 25, the column's words must be within 40 characters, or its unit printed after it
        with the record's label nearby). The excerpt must then pass the same check as the AI's Evidence."""
        if is_missing_val(value) or not self.docs:
            return None
        if isinstance(value, bool) or str(value).strip() in ("0", "1", "0.0", "1.0"):
            return None  # yes/no flags: a printed 0 or 1 says nothing about them
        cands, distinctive = self._candidates(value)
        if not cands or len(cands) > 60:
            return None
        scored = self._score_places(cands, column, hint_words, _as_float(value) is not None, True)
        if not scored:
            return None
        best = scored[0]
        runner_up = scored[1][0] if len(scored) > 1 else -1
        if distinctive:
            ok = len(scored) == 1 or (best[0] >= 1 and best[0] > runner_up)
        else:  # the column's words right next to it, or its unit and the record's label
            ok = best[0] >= 3 and best[0] > runner_up and (best[2] >= 1 or (best[3] and best[1] >= 1))
        if not ok:
            return None
        _, _, _, _, name, pos, length, printed = best
        excerpt, is_row = self._excerpt_at(name, pos, length)
        page = self._page_at(name, pos)
        entry = {
            "Column_Name": column, "Original_Value": printed, "Recorded_Value": value,
            "Value_Source": ("TABLE" if is_row else "TEXT") + " (located by ALDET)",
            "Filename": name, "PDF_Page": page if page else "NaN", "Short_Excerpt": excerpt,
        }
        verdict, _ = self.check(entry, value)
        return entry if verdict in ("VERIFIED", "VERIFIED_AMBIGUOUS_FORMAT") else None


_GENERIC_VALUES = {"yes", "no", "true", "false", "none", "other", "others", "not reported", "unknown", "nan",
                   "n/a", "na", "both", "mixed", "high", "low", "medium"}

_HINT_STOP = {"the", "and", "with", "without", "for", "from", "sample", "samples", "record", "records",
              "condition", "conditions", "control", "after", "before", "day", "days", "series", "set", "group"}

_COLUMN_STOP = {"value", "values", "mean", "avg", "average", "type", "total", "the", "and", "per", "with",
                "from", "for", "unit", "units", "reported", "original", "final", "initial", "number", "code",
                "label", "name", "data", "std", "dev", "sd", "se", "of", "in", "to", "at", "on", "by", "id",
                "or", "an", "as", "no", "is", "frac", "fraction"}

# Units a column name may end with (Size_nm, Time_s, Temperature_C) and the same units as printed.
_UNIT_WORDS = {"nm": "nm", "um": "um", "mm": "mm", "s": "s", "sec": "s", "min": "min", "h": "h", "hr": "h",
               "hrs": "h", "hours": "h", "day": "day", "days": "day", "c": "c", "degc": "c", "mv": "mv",
               "deg": "deg", "degrees": "deg", "pct": "pct", "percent": "pct", "rpm": "rpm"}

_UNIT_AFTER_RE = re.compile(
    r"^\s*(?:(?:±|\+/-|\+/−)\s*[\d.,]+\s*)?"
    r"(°\s*C|◦\s*C|º\s*C|wt\s*%|vol\s*%|%|nm|µm|μm|um|mm|mV|min(?:utes?)?\b|h\b|hr?s?\b|hours?\b|s\b|sec\b|"
    r"days?\b|°|º|rpm\b|(?:k?g|mg|µg|μg|m?L|ml|k?Da|g/mol|k?W|kV|m?M|mol|wt|vol|ppm|cm|nm|Pa|kPa|MPa|mN|J)\b)")

_NUMBERING_BEFORE_RE = re.compile(
    r"(?:\b(?:tables?|fig(?:ure)?s?|eqs?|equations?|schemes?|sections?|refs?|references?|entry|entries|step|"
    r"chapter|vol|no|page|pp?)\.?|\bS)\s*\(?\s*$", re.IGNORECASE)

def _unit_after(text: str) -> str:
    """The unit printed right after a number (after any ± part), normalized; '' if none."""
    if re.match(r"\s*[:/]\s*\d", text):
        return "other"  # a ratio: "4:1", "1/3"
    m = _UNIT_AFTER_RE.match(text)
    if not m:
        return ""
    u = re.sub(r"\s+", "", m.group(1)).lower().replace("µ", "u").replace("μ", "u")
    if u in ("°c", "◦c", "ºc"):
        return "c"
    if u in ("°", "º"):
        return "deg"
    if u.endswith("%"):
        return "pct"
    if u.startswith("min"):
        return "min"
    if u.startswith("hour") or u in ("h", "hr", "hrs"):
        return "h"
    if u.startswith("day"):
        return "day"
    if u == "sec":
        return "s"
    return u if u in _UNIT_WORDS.values() else "other"

def _column_unit(column: str) -> str:
    """The unit a column name ends with (or holds: Conc_pct_w_per_v), normalized; '' if none."""
    parts = [p for p in re.split(r"[_\s]+", str(column).lower()) if p]
    for p in reversed(parts[1:]):
        if p in _UNIT_WORDS:
            return _UNIT_WORDS[p]
    if any(p in ("frac", "fraction", "dimensionless", "ph") for p in parts):
        return "none"  # a plain number: "0.5 wt %" is another quantity
    return ""

def _column_words(column: str) -> List[str]:
    """Words of a column name to look for near a value ("Droplet_Size_D50_um" -> dropl, size), cut
    to their first 5 letters so plurals and endings still match. Units are left to _column_unit."""
    spaced = re.sub(r"([a-z])([A-Z])", r"\1 \2", str(column))
    words = [w for w in _plain_words(spaced.replace("_", " "))
             if len(w) >= 2 and w.isalpha() and w not in _COLUMN_STOP and w not in _UNIT_WORDS]
    return list(dict.fromkeys(w[:5] for w in words))

def record_hint_words(record: Dict[str, Any]) -> set:
    """Words that identify a record in the article: its label and its short code / sample / name values."""
    texts = [str(record.get("Record_Label") or "")]
    for k, v in record.items():
        nk = str(k).lower()
        if any(t in nk for t in ("code", "sample", "label", "name", "formulation_id")) and not is_missing_val(v) and len(str(v)) <= 40:
            texts.append(str(v))
    out = set()
    for t in texts:
        for w in _plain_words(t):
            if w in _HINT_STOP:
                continue
            if len(w) >= 3 or (any(c.isdigit() for c in w) and any(c.isalpha() for c in w)):
                out.add(w)
    return out
