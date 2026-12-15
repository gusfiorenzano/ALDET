"""
Follow-up requests for one article: missing records, record-list check and Evidence collection.
"""

import json
from pathlib import Path
from typing import Any, Dict, List

from extractor.util import _as_dict_list, _to_int
from extractor.console import _log_ok, _log_step, _log_warn
from extractor.config import (
    ARTICLE_LEVEL_COLUMN_KEYS, EVIDENCE_GUIDE, EVIDENCE_PASS, EVIDENCE_RECORDS_PER_CALL, HEADERS_EVIDENCE,
    MAX_CONTINUATION_CALLS, RECORD_ID_PREFIX, RECORDS_PER_CONTINUATION, VERIFY_RECORD_LIST,
)
from extractor.fields import _record_label, is_missing_val, normalize_evidence_entry
from extractor.control import _stop_new_work
from extractor.schema import repair_schema_errors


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

def complete_missing_records(pdata: Dict[str, Any], main_path: Path, call_ai: Any, plan_ai: Any = None) -> Dict[str, Any]:
    """Requests, in small groups, the records the AI identified but did not return (output limit).

    Articles with few records finish in the first call and cost nothing extra; only articles whose
    Records_List is longer than what came back trigger follow-up calls, each asking for at most
    RECORDS_PER_CONTINUATION specific records.
    """
    db = _as_dict_list(pdata.get("Database"))
    pdata["Database"] = db
    evidence = _as_dict_list(pdata.get("Evidence"))
    pdata["Evidence"] = evidence
    scr = _main_screening_entry(pdata, main_path)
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
        pdata = collect_evidence(pdata, call_ai)
    return pdata

def verify_record_list(scr: Dict[str, Any], labels: List[str], db: List[Dict[str, Any]], call_ai: Any) -> List[str]:
    """Asks the AI once to re-read the article and name tested formulations missing from its list.

    The missing ones are appended to Records_List (and Records_Identified), so the continuation
    requests below extract them. On any failure the list is kept as it was."""
    known = list(labels) or [_record_label(r) or str(r.get("Original_Code") or r.get("Record_ID") or "") for r in db]
    known = [k for k in known if k]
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

def collect_evidence(pdata: Dict[str, Any], call_ai: Any) -> Dict[str, Any]:
    """Requests the Evidence of the extracted records, EVIDENCE_RECORDS_PER_CALL records per request.

    Records first get unique Record_IDs, so each Evidence entry links to its record when the
    workbook is written. Evidence a request returns replaces whatever the first answer gave for the
    same records; records whose request fails keep the first answer's Evidence."""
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

    guide = ("\nEvidence rules from the protocol:\n" + EVIDENCE_GUIDE + "\n") if EVIDENCE_GUIDE else ""
    new_evidence: List[Dict[str, Any]] = []
    covered: set = set()
    calls = 0

    def ask(group: List[Dict[str, Any]]) -> None:
        nonlocal calls
        if not group or _stop_new_work():
            return
        views = [_evidence_view(r) for r in group]
        instruction = (
            "\n\n================================================================================\n"
            "EVIDENCE REQUEST FOR THIS ARTICLE (records and Screening are already done):\n"
            "These are records you extracted from this article:\n"
            + json.dumps(views, ensure_ascii=False)
            + "\n\nFor EACH of these records, write one Evidence entry for every value shown (Column_Name = the key exactly "
            "as written, Record_ID = the record's Record_ID exactly as given), and one entry with Missing_Reason for each "
            "value of the protocol you left null because of a conflict, range, inequality or censored value. Locate every "
            "value in the files (filename, page, section, table or figure) and copy a short excerpt. Never change the "
            "record values here: if the article does not support a value, say so in Pending_Issue.\n"
            + guide
            + "Answer ONLY with a JSON object {\"Evidence\": [...]}: no Screening, no Database, no other records. "
            "Each Evidence entry uses EXACTLY these field names (they replace any other names given above): "
            + ", ".join(h for h in HEADERS_EVIDENCE if h not in ("Evidence_ID", "Article_ID", "Reviewer", "Verification_Status"))
            + ". Column_Name is always filled with the record key.\n"
        )
        calls += 1
        _log_step("Collecting evidence", f"{len(covered) + len(group)}/{len(db)} record(s) · request {calls}")
        res = call_ai(instruction)
        if not isinstance(res, dict):
            return
        if res.get("_truncated") and len(group) > 1:
            half = (len(group) + 1) // 2
            ask(group[:half])
            ask(group[half:])
            return
        ids = {str(r["Record_ID"]) for r in group}
        by_label = {_record_label(r): str(r["Record_ID"]) for r in group if _record_label(r)}
        got = []
        for e in map(normalize_evidence_entry, _as_dict_list(res.get("Evidence"))):
            rid = str(e.get("Record_ID", "")).strip()
            if rid not in ids and rid in by_label:
                e["Record_ID"] = rid = by_label[rid]
            if rid in ids:
                got.append(e)
        if not got and len(group) == 1:
            got = [dict(normalize_evidence_entry(e), Record_ID=group[0]["Record_ID"]) for e in _as_dict_list(res.get("Evidence"))]
        if got:
            new_evidence.extend(got)
            covered.update(str(e.get("Record_ID", "")).strip() for e in got)

    for start in range(0, len(db), EVIDENCE_RECORDS_PER_CALL):
        ask(db[start:start + EVIDENCE_RECORDS_PER_CALL])

    old = [e for e in _as_dict_list(pdata.get("Evidence")) if str(e.get("Record_ID", "")).strip() not in covered]
    pdata["Evidence"] = old + new_evidence
    if calls:
        msg = f"Evidence: {len(new_evidence)} entr(ies) for {len(covered)}/{len(db)} record(s) in {calls} request(s)"
        if len(covered) < len(db):
            _log_warn(msg, "Records without Evidence keep what the first answer gave, if anything.")
        else:
            _log_ok(msg)
    return pdata
