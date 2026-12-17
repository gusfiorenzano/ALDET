"""
Follow-up requests for one article: missing records, record-list check and Evidence collection.
"""

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from extractor import state

from extractor.util import _as_dict_list, _to_int
from extractor.console import _log_ok, _log_step, _log_warn
from extractor.config import (
    ARTICLE_LEVEL_COLUMN_KEYS, EVIDENCE_GUIDE, EVIDENCE_PASS, EVIDENCE_RECORDS_PER_CALL, EVIDENCE_VALUES_PER_CALL,
    MAX_CONTINUATION_CALLS, RECORD_ID_PREFIX, RECORDS_PER_CONTINUATION, VERIFY_RECORD_LIST,
)
from extractor.fields import _record_label, is_missing_val, normalize_evidence_entry
from extractor.control import _stop_new_work
from extractor.schema import header_for, repair_schema_errors
from extractor.evidence import ArticleTexts, record_hint_words


def _main_screening_entry(pdata: Dict[str, Any], main_path: Path) -> Dict[str, Any]:
    entries = _as_dict_list(pdata.get("Screening"))
    for t in entries:
        if t.get("Document_Type") == "Main article" or t.get("Filename") == main_path.name:
            return t
    return entries[0] if entries else {}

PLAN_INSTRUCTION = (
    "\n\n================================================================================\n"
    "FIRST STEP FOR THIS ARTICLE: SCREENING AND RECORD LIST ONLY (values are requested next, a few records at a time).\n"
    "Answer with the JSON object of the output format, with \"Database\": [] and \"Evidence\": [].\n"
    "Read the whole article and every supplementary file (text, tables, figure panels, captions). In the main-article "
    "Screening entry, put in \"Records_List\" one short unique label for EVERY record the protocol asks for (original "
    "sample code plus the condition that distinguishes it), in the order they appear, and set \"Records_Identified\" "
    "to the length of that list. Apply the protocol's inclusion rules to decide what is a record. Fill the other "
    "Screening fields as usual.\n"
)

NO_SCREENING_INSTRUCTION = (
    "\n\n================================================================================\n"
    "SCREENING DISABLED BY THE USER (this overrides the screening and eligibility rules above):\n"
    "The user already selected every article sent to you. Do NOT judge eligibility: set \"Screening_Category\" "
    "to \"Included\" for every main article, never Out of scope, Review, Duplicate or Pending, and extract every "
    "record the article reports for the protocol's columns. Supplementary files are still listed in Screening.\n"
)

def _force_included(scr: Dict[str, Any]) -> None:
    """Screening skipped (--no-screening): the main article is Included whatever the AI decided."""
    old = str(scr.get("Screening_Category") or "").strip()
    scr["Screening_Category"] = "Included"
    if old and old.lower() != "included":
        note = f"Screening skipped by the user (the AI had suggested: {old})."
        prev = str(scr.get("Justification") or "").strip()
        scr["Justification"] = f"{prev.rstrip('.')}. {note}" if prev else note

def complete_missing_records(pdata: Dict[str, Any], main_path: Path, call_ai: Any, plan_ai: Any = None,
                             supplement_paths: Optional[List[Path]] = None) -> Dict[str, Any]:
    """Requests, in small groups, the records the AI identified but did not return (output limit).

    Articles with few records finish in the first call and cost nothing extra; only articles whose
    Records_List is longer than what came back trigger follow-up calls, each asking for at most
    RECORDS_PER_CONTINUATION specific records.
    """
    db = _as_dict_list(pdata.get("Database"))
    pdata["Database"] = db
    evidence = _as_dict_list(pdata.get("Evidence"))
    pdata["Evidence"] = evidence
    if state.SKIP_SCREENING and not _as_dict_list(pdata.get("Screening")):
        pdata["Screening"] = [{"Filename": main_path.name, "Document_Type": "Main article"}]
    else:
        pdata["Screening"] = _as_dict_list(pdata.get("Screening"))
    scr = _main_screening_entry(pdata, main_path)
    if state.SKIP_SCREENING:
        _force_included(scr)
    if str(scr.get("Screening_Category") or "Included").strip().lower() in ("out of scope", "review", "duplicate"):
        return pdata
    labels: List[str] = []
    raw_list = scr.get("Records_List")
    if isinstance(raw_list, list):
        for x in raw_list:
            lx = str(x).strip()
            if lx and lx not in labels:
                labels.append(lx)
    if VERIFY_RECORD_LIST and not _stop_new_work():
        labels = verify_record_list(scr, labels, db, plan_ai or call_ai)
    if not db and not labels and not _stop_new_work():
        # Nothing listed (e.g. the AI ignored the record-list step): one full extraction, as before.
        _log_step("Extracting", "no record list came back · asking for the full extraction")
        full = call_ai("")
        if isinstance(full, dict):
            db.extend(_as_dict_list(full.get("Database")))
            evidence.extend(_as_dict_list(full.get("Evidence")))
            if full.get("_truncated"):
                pdata["_truncated"] = True
            fscr = next((e for e in _as_dict_list(full.get("Screening")) if e.get("Records_List")), None)
            if fscr:
                for x in fscr.get("Records_List") or []:
                    lx = str(x).strip()
                    if lx and lx not in labels:
                        labels.append(lx)
                scr["Records_List"] = labels
                scr["Records_Identified"] = max(_to_int(fscr.get("Records_Identified")), len(labels))
    identified = max(_to_int(scr.get("Records_Identified")), len(labels))
    pdata["_identified"] = identified

    calls = 0
    while len(db) < identified and calls < MAX_CONTINUATION_CALLS and not _stop_new_work():
        done = {_record_label(r) for r in db if _record_label(r)}
        if labels:
            missing = [lb for lb in labels if lb not in done]
            if not done and db:
                missing = labels[len(db):]
            if not missing:
                break
            target = missing[:RECORDS_PER_CONTINUATION]
            wanted = "Return exactly these records (use each label verbatim as its \"Record_Label\"):\n" + "\n".join(f"- {lb}" for lb in target)
        else:
            already = [_record_label(r) or str(r.get("Original_Code") or r.get("Record_ID") or "") for r in db]
            target = []
            wanted = (
                f"Return the next {min(RECORDS_PER_CONTINUATION, identified - len(db))} record(s) that are NOT among these already extracted ones:\n"
                + "\n".join(f"- {a}" for a in already if a)
            )
        instruction = (
            "\n\n================================================================================\n"
            "RECORD REQUEST FOR THIS ARTICLE:\n"
            f"Screening is already done: {identified} records identified, {len(db)} already extracted.\n"
            "Answer ONLY with a JSON object {\"Database\": [...], \"Evidence\": [...]}: no Screening, no Dictionary, no other records.\n"
            f"{wanted}\n"
            f"Number \"Record_ID\" continuing from {RECORD_ID_PREFIX}-{len(db) + 1:03d}. Apply the OUTPUT SIZE RULES "
            + ("(omit NaN columns; write the article-level columns in the first record of this answer).\n" if not db
               else "(omit NaN columns; article-level columns are not needed in these records).\n")
        )
        calls += 1
        _log_step("Completing records", f"{len(db)}/{identified} extracted · requesting {len(target) or 'next'} more (call {calls})")
        res = call_ai(instruction)
        if not res:
            break
        added = 0
        for rec in _as_dict_list(res.get("Database")):
            lb = _record_label(rec)
            if lb and lb in done:
                continue
            db.append(rec)
            if lb:
                done.add(lb)
            added += 1
        evidence.extend(_as_dict_list(res.get("Evidence")))
        if added == 0:
            break
    if calls:
        if len(db) >= identified:
            _log_ok(f"Record completion: {len(db)}/{identified} record(s) after {calls} follow-up call(s)")
        else:
            _log_warn(f"Record completion: {len(db)}/{identified} record(s)", f"Stopped after {calls} follow-up call(s); the article is marked PARTIAL.")
    pdata = repair_schema_errors(pdata, call_ai)
    if EVIDENCE_PASS:
        pdata = collect_evidence(pdata, call_ai, main_path, supplement_paths)
    return pdata

def verify_record_list(scr: Dict[str, Any], labels: List[str], db: List[Dict[str, Any]], call_ai: Any) -> List[str]:
    """Asks the AI once to re-read the article and name tested formulations missing from its list.

    The missing ones are appended to Records_List (and Records_Identified), so the continuation
    requests below extract them. On any failure the list is kept as it was."""
    known = list(labels) or [_record_label(r) or str(r.get("Original_Code") or r.get("Record_ID") or "") for r in db]
    known = [k for k in known if k]
    if not known:
        # Nothing to check against: asking "what is missing from an empty list" spends a request and
        # tells nothing. The full extraction that follows lists the records itself.
        return labels
    instruction = (
        "\n\n================================================================================\n"
        "COMPLETENESS CHECK FOR THIS ARTICLE (do not extract values now):\n"
        f"Your previous answer identified {len(known)} record(s):\n"
        + "\n".join(f"- {k}" for k in known)
        + "\n\nRe-read the WHOLE article and every supplementary file: all tables, figure panels, figure captions and "
        "methods. Following the record rules of the protocol (every change in composition, concentration, pH, oil, phase "
        "ratio, particle/modification or processing is a separate record), list every tested record that is NOT in the list "
        "above. Do not repeat records already listed, and do not split a listed record into parts.\n"
        "Answer ONLY with a JSON object {\"Missing_Records\": [\"short unique label\", ...]} "
        "(an empty list if nothing is missing): no Screening, no Database, no Evidence.\n"
    )
    _log_step("Checking records", f"{len(known)} identified · asking the AI for any it missed")
    res = call_ai(instruction)
    if not isinstance(res, dict):
        return labels
    raw = res.get("Missing_Records")
    if not isinstance(raw, list):
        return labels
    seen = {k.strip().lower() for k in known}
    extra: List[str] = []
    for x in raw:
        lx = str(x.get("Record_Label") or x.get("label") or "") if isinstance(x, dict) else str(x)
        lx = lx.strip()
        if lx and lx.lower() not in seen:
            seen.add(lx.lower())
            extra.append(lx)
    if not extra:
        _log_ok(f"Record check: no missing records ({len(known)} identified)")
        return labels
    new_labels = known + extra
    scr["Records_List"] = new_labels
    scr["Records_Identified"] = len(new_labels)
    _log_ok(f"Record check: {len(extra)} more record(s) found · {len(new_labels)} identified")
    return new_labels

EVIDENCE_SKIP_KEYS = {"record_label", "record_id", "article_id", "notes", "pending_issues", "formulation_description",
                      "verification_status", "source_file", "supplements_consulted", "extraction_model"}

def _evidence_view(rec: Dict[str, Any]) -> Dict[str, Any]:
    """The record as shown in an Evidence request: its id and the values that need a source."""
    out = {"Record_ID": rec.get("Record_ID")}
    for k, v in rec.items():
        if str(k).lower() in EVIDENCE_SKIP_KEYS or str(k).lower() in ARTICLE_LEVEL_COLUMN_KEYS or is_missing_val(v):
            continue
        out[k] = v
    label = _record_label(rec)
    if label:
        out["Record_Label"] = label
    return out

# Auto_Check results that keep an Evidence entry the AI already gave: the excerpt is in the article
# (or cannot be checked: figure values, files without text) and supports the value.
GOOD_AUTO_CHECKS = {
    "VERIFIED", "VERIFIED_AMBIGUOUS_FORMAT", "VERIFIED_UNIT_CONVERSION", "VERIFIED_NOT_VERBATIM",
    "TEXT_FOUND_CALCULATED", "TEXT_FOUND", "TEXT_NOT_VERBATIM", "FIGURE_REVIEW", "NOT_CHECKED",
    "TEXT_FOUND_INTERPRETED",
}

EVIDENCE_HINT_INSTRUCTION = (
    "Answer ONLY with a JSON object {\"Evidence_Hints\": [...]}: one object per record, with \"Record_ID\" exactly as "
    "given and, for EVERY value shown, the same key with a short hint string instead of the value:\n"
    "  \"<text as printed>|p<PDF page>|<table or figure>|<note>\"\n"
    "- <text as printed>: copied WORD FOR WORD from the file, at most 12 words: the number with its unit as printed "
    "(\"1 min\", \"3.4 ± 0.2 µm\", \"70:30 v/v\") or, for a category or a summarized value, the shortest phrase of the "
    "article that supports it (\"used as stabilizers for emulsions\"). Never the converted or normalized value.\n"
    "- p<PDF page>: the page of the PDF file (1 = first page of the file), always.\n"
    "- <table or figure>: only when the value is in one (\"Table 2\", \"Fig 3b\", \"Table S1\").\n"
    "- <note>: only when needed: calc (calculated from printed numbers), digitized (read from a graph), fig (printed "
    "in a figure), supp (in a supplementary file) or a very short remark on a conflict or doubt.\n"
    "For a value read from a graph with no printed text, start with an empty text: \"|p5|Fig 3b|digitized\".\n"
    "Values you left null because of a conflict, range, inequality or censored value: add them as "
    "\"_missing\": {\"<key>\": \"<reason>\"} in the record's object.\n"
    "Example: {\"Evidence_Hints\": [{\"Record_ID\": \"R003\", \"Time_s\": \"1 min|p3\", \"Size_um\": \"3.4 µm|p7|Table 2\"}]}\n"
    "No Screening, no Database, no Evidence list, no other records.\n"
)

def _norm_key(name: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(name).lower())

# Identifiers the prompt builds (ART-001_LIG-001, ART-001_G01): nothing in the article to point to.
_BUILT_ID_RE = re.compile(r"^[A-Z]{2,6}-\d{2,}(?:_[A-Z]{1,8}-?\d+)*$")

def _value_keys(rec: Dict[str, Any]) -> List[str]:
    """The record's keys whose values need Evidence."""
    return [k for k, v in _evidence_view(rec).items()
            if k not in ("Record_ID", "Record_Label") and not str(k).lower().endswith("_id")
            and not _BUILT_ID_RE.match(str(v).strip())]

def collect_evidence(pdata: Dict[str, Any], call_ai: Any, main_path: Optional[Path] = None,
                     supplement_paths: Optional[List[Path]] = None) -> Dict[str, Any]:
    """Evidence of every extracted value, with as few AI requests as possible.

    1. Evidence the AI already gave with the records is kept when the Evidence check confirms it.
    2. Values printed in the article are located by ALDET (no AI request): page and excerpt. A value
       repeated in several records of the article (same column, same value) gets one Evidence for all.
    3. Only the values left (figures, calculations, reworded text, numbers printed in many places)
       are sent to the AI, EVIDENCE_VALUES_PER_CALL values at most per request; with --no-ai-evidence
       they keep whatever the first answers gave. The AI answers each value with a short hint (text as
       printed, page, table or figure, note) and ALDET builds the whole entry from the article text
       (ArticleTexts.from_hint); an answer with whole Evidence entries is still accepted.

    Records first get unique Record_IDs, so each Evidence entry links to its record when the
    workbook is written."""
    db = _as_dict_list(pdata.get("Database"))
    if not db:
        return pdata
    used: set = set()
    for i, rec in enumerate(db, 1):
        rid = str(rec.get("Record_ID") or "").strip()
        if not rid or rid in used or is_missing_val(rid):
            rid = f"R{i:03d}"
            while rid in used:
                rid += "b"
            rec["Record_ID"] = rid
        used.add(rid)

    texts: Optional[ArticleTexts] = None
    if main_path is not None:
        try:
            texts = ArticleTexts(main_path, list(supplement_paths or []))
        except Exception:
            texts = None

    by_id = {str(r["Record_ID"]): r for r in db}
    by_label = {_record_label(r): str(r["Record_ID"]) for r in db if _record_label(r)}
    keys_of: Dict[str, Dict[str, str]] = {}
    for rid, rec in by_id.items():
        km: Dict[str, str] = {}
        for k in _value_keys(rec):
            km[_norm_key(k)] = k
            km.setdefault(_norm_key(header_for(k)), k)
        keys_of[rid] = km

    def pair_of(ev: Dict[str, Any]) -> Optional[Tuple[str, str]]:
        """(Record_ID, record key) an Evidence entry is about, if it names a value of a record."""
        rid = str(ev.get("Record_ID", "")).strip()
        if rid not in by_id and rid in by_label:
            rid = ev["Record_ID"] = by_label[rid]
        key = keys_of.get(rid, {}).get(_norm_key(ev.get("Column_Name")))
        return (rid, key) if key else None

    # 1. Evidence from the AI's answers
    old = [normalize_evidence_entry(e) for e in _as_dict_list(pdata.get("Evidence"))]
    good: set = set()
    weak: set = set()
    # Same column, same value in another record of the article (shared conditions such as the solvent
    # or the oil): one Evidence entry serves them all.
    shared: Dict[Tuple[str, str], Dict[str, Any]] = {}

    def value_key(rid: str, k: str) -> Tuple[str, str]:
        return (k, json.dumps(by_id[rid].get(k), ensure_ascii=False, sort_keys=True, default=str))

    def copy_for(ev: Dict[str, Any], rid: str, k: str) -> Dict[str, Any]:
        return dict(ev, Record_ID=rid, Column_Name=k)

    for ev in old:
        pr = pair_of(ev)
        if pr is None or pr in good:
            continue
        verdict = "NOT_CHECKED"
        if texts is not None:
            try:
                verdict = texts.check(ev, by_id[pr[0]].get(pr[1]))[0]
            except Exception:
                pass
        if verdict in GOOD_AUTO_CHECKS:
            good.add(pr)
            weak.discard(pr)
            shared.setdefault(value_key(*pr), ev)
        else:
            weak.add(pr)
    n_confirmed = len(good)

    # 2. Values located in the text, or given the Evidence of the same value in another record
    local: List[Dict[str, Any]] = []
    pending: Dict[str, List[str]] = {}
    followers: Dict[Tuple[str, str], List[str]] = {}
    total = n_located = n_followers = 0
    for rid, rec in by_id.items():
        hints = record_hint_words(rec)
        for k in _value_keys(rec):
            total += 1
            if (rid, k) in good:
                continue
            vk = value_key(rid, k)
            if vk in shared:
                local.append(copy_for(shared[vk], rid, k))
                good.add((rid, k))
                continue
            if vk in followers:
                followers[vk].append(rid)
                n_followers += 1
                continue
            found = None
            if texts is not None:
                try:
                    found = texts.locate(rec.get(k), k, hints)
                except Exception:
                    found = None
            if found:
                found["Record_ID"] = rid
                local.append(found)
                good.add((rid, k))
                shared[vk] = found
                n_located += 1
            else:
                pending.setdefault(rid, []).append(k)
                followers[vk] = []
    n_pending = sum(len(v) for v in pending.values())
    n_reused = len(local) - n_located
    _log_step("Evidence", f"{total} value(s): {n_confirmed} confirmed from the AI's answers, {n_located} located in "
                          f"the text by ALDET, {n_reused} shared with another record, {n_pending + n_followers} left "
                          f"({n_pending} different)")

    def hint_entries(res: Dict[str, Any], ids: set) -> List[Dict[str, Any]]:
        """Whole Evidence entries built by ALDET from the AI's short hints."""
        out: List[Dict[str, Any]] = []
        for obj in _as_dict_list(res.get("Evidence_Hints")):
            rid = str(obj.get("Record_ID", "")).strip()
            if rid not in by_id and rid in by_label:
                rid = by_label[rid]
            if rid not in ids or rid not in by_id:
                continue
            rec = by_id[rid]
            words = record_hint_words(rec)
            for k, hint in obj.items():
                if k in ("Record_ID", "Record_Label"):
                    continue
                if k == "_missing" and isinstance(hint, dict):
                    for mk, reason in hint.items():
                        out.append({"Record_ID": rid, "Column_Name": mk, "Missing_Reason": str(reason)})
                    continue
                key = keys_of[rid].get(_norm_key(k))
                if not key or not isinstance(hint, (str, int, float)):
                    continue
                if texts is not None:
                    try:
                        e = texts.from_hint(rec.get(key), key, str(hint), words)
                    except Exception:
                        e = None
                else:
                    e = None
                if e is None:
                    parts = str(hint).split("|")
                    e = {"Column_Name": key, "Original_Value": parts[0], "Recorded_Value": rec.get(key),
                         "Short_Excerpt": parts[0], "Value_Source": "TEXT (from AI hint)",
                         "PDF_Page": next((re.sub(r"\D", "", p) for p in parts[1:] if re.fullmatch(r"\s*p\.?\s*\d+\s*", p, re.I)), "NaN")}
                e["Record_ID"] = rid
                out.append(e)
        return out

    # 3. The rest from the AI
    guide = ("\nEvidence rules from the protocol (what to look for; the answer format below replaces any format "
             "they give):\n" + EVIDENCE_GUIDE + "\n") if EVIDENCE_GUIDE else ""
    new_evidence: List[Dict[str, Any]] = []
    answered: set = set()
    calls = 0

    def ask(group: List[Dict[str, Any]]) -> None:
        nonlocal calls
        if not group or _stop_new_work():
            return
        instruction = (
            "\n\n================================================================================\n"
            "EVIDENCE REQUEST FOR THIS ARTICLE (records and Screening are already done):\n"
            "These are values you extracted from this article (the others already have their Evidence):\n"
            + json.dumps(group, ensure_ascii=False)
            + "\n\nFor EACH of these values, say where it is in the files, so ALDET can find the excerpt. Never change "
            "the record values here: if the article does not support a value, say so in the note.\n"
            + guide
            + EVIDENCE_HINT_INSTRUCTION
        )
        calls += 1
        n_vals = sum(len(v) - 2 for v in group)
        _log_step("Collecting evidence", f"{n_vals} value(s) of {len(group)} record(s) · request {calls}")
        res = call_ai(instruction)
        if not isinstance(res, dict):
            return
        if res.get("_truncated") and len(group) > 1:
            half = (len(group) + 1) // 2
            ask(group[:half])
            ask(group[half:])
            return
        ids = {str(v["Record_ID"]) for v in group}
        got = []
        for e in hint_entries(res, ids):
            pr = pair_of(e)
            if pr is not None and pr[0] in ids:
                got.append(e)
                answered.add(pr)
            elif pr is None and not is_missing_val(e.get("Missing_Reason")):
                got.append(e)
        # An answer in the old form (whole Evidence entries) is used as it is.
        for e in map(normalize_evidence_entry, _as_dict_list(res.get("Evidence"))):
            pr = pair_of(e)
            if pr is None and len(group) == 1:
                e["Record_ID"] = group[0]["Record_ID"]
                pr = pair_of(e)
            if pr is not None and pr[0] in ids:
                got.append(e)
                answered.add(pr)
            elif pr is None and str(e.get("Record_ID", "")).strip() in ids:
                got.append(e)  # Missing_Reason of a value left null
        new_evidence.extend(got)

    if pending and state.AI_EVIDENCE:
        group: List[Dict[str, Any]] = []
        size = 0
        for rid, keys in pending.items():
            rec = by_id[rid]
            view: Dict[str, Any] = {"Record_ID": rid}
            if _record_label(rec):
                view["Record_Label"] = _record_label(rec)
            for k in keys:
                view[k] = rec.get(k)
            if group and (size + len(keys) > EVIDENCE_VALUES_PER_CALL or len(group) >= EVIDENCE_RECORDS_PER_CALL):
                ask(group)
                group, size = [], 0
            group.append(view if "Record_Label" in view else dict(view, Record_Label=""))
            size += len(keys)
        ask(group)

    # The AI's Evidence of a value also serves the other records with the same value.
    for e in list(new_evidence):
        pr = pair_of(e)
        for rid in followers.pop(value_key(*pr), []) if pr else []:
            new_evidence.append(copy_for(e, rid, pr[1]))
            answered.add((rid, pr[1]))

    # Old entries are dropped where a better one replaces them: a located value, or an AI answer
    # for a value whose first Evidence was not confirmed.
    replaced = {pr for pr in weak if pr in good or pr in answered}
    kept = [e for e in old if pair_of(e) not in replaced]
    pdata["Evidence"] = kept + local + new_evidence
    if calls:
        msg = (f"Evidence: {len(local)} value(s) located or shared by ALDET, {len(answered)}/{n_pending + n_followers} "
               f"from the AI in {calls} request(s)")
        if len(answered) < n_pending + n_followers:
            _log_warn(msg, "Values the AI gave no Evidence for keep what the first answers gave, if anything.")
        else:
            _log_ok(msg)
    elif pending and not state.AI_EVIDENCE:
        _log_ok(f"Evidence: {len(local)} value(s) located or shared by ALDET; {n_pending + n_followers} without a confirmed excerpt "
                "(AI Evidence requests are off for this run)")
    else:
        _log_ok(f"Evidence: {len(local)} value(s) located or shared by ALDET, no AI request needed")
    return pdata
