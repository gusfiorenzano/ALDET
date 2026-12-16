"""
Reading the AI's answer: JSON extraction and repair, and splitting a batch answer per article.
"""

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from extractor.util import sanitize_filename_for_upload
from extractor.console import _log_warn
from extractor.inputs import normalize_text_for_matching


def extract_json_from_response(text: str) -> Dict[str, Any]:
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL | re.IGNORECASE).strip()
    if text.startswith("```json"):
        text = text[7:]
    elif text.startswith("```"):
        text = text[3:]
    if text.endswith("```"):
        text = text[:-3]
    text = text.strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError as e:
        start, end = text.find('{'), text.rfind('}')
        if start != -1 and end != -1 and end > start:
            return json.loads(text[start:end + 1])
        raise e

def _strip_json_wrappers(text: str) -> str:
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.DOTALL | re.IGNORECASE).strip()
    if text.startswith("```json"):
        text = text[7:]
    elif text.startswith("```"):
        text = text[3:]
    if text.endswith("```"):
        text = text[:-3]
    return text.strip()

def salvage_truncated_json(text: str) -> Dict[str, Any]:
    """Recovers every COMPLETE item of each top-level list from a JSON response cut off by the output limit.

    A response that hits the output-token limit ends mid-record, so json.loads fails on all of it.
    Instead of discarding (and paying again for) everything, keep the records that were fully written.
    """
    text = _strip_json_wrappers(text)
    decoder = json.JSONDecoder()
    out: Dict[str, Any] = {}
    for key in ("Screening", "Database", "Evidence", "Evidence_Hints", "Dictionary", "Missing_Records"):
        m = re.search(r'"' + key + r'"\s*:\s*\[', text)
        if not m:
            continue
        pos = m.end()
        items: List[Any] = []
        while True:
            while pos < len(text) and text[pos] in " \t\r\n,":
                pos += 1
            if pos >= len(text) or text[pos] == "]":
                break
            try:
                obj, pos = decoder.raw_decode(text, pos)
            except json.JSONDecodeError:
                break
            items.append(obj)
        out[key] = items
    return out

def parse_model_output(text: str, truncated: bool) -> Optional[Dict[str, Any]]:
    """Parses the model's JSON; on a truncated/broken response keeps the complete records and flags it."""
    if not truncated:
        try:
            parsed = extract_json_from_response(text)
            if isinstance(parsed, dict):
                return parsed
        except (json.JSONDecodeError, ValueError):
            pass
    salvaged = salvage_truncated_json(text)
    if not any(salvaged.get(k) for k in ("Screening", "Database", "Evidence", "Evidence_Hints", "Missing_Records")):
        return None
    salvaged["_truncated"] = True
    n_db = len(salvaged.get("Database", []))
    _log_warn(
        "Response cut by the output-token limit" if truncated else "Malformed JSON response",
        f"Kept {n_db} complete record(s); ALDET will request the missing records separately.",
    )
    return salvaged

def match_item_to_paper(item: Dict[str, Any], batch: List[Tuple[Path, List[Path]]]) -> Optional[str]:
    if len(batch) == 1:
        return batch[0][0].name
    candidates = [str(item.get(k, "")).strip() for k in ("Source_File", "Main_Document", "Filename")]
    for main_p, supps in batch:
        valid_names = {main_p.name, sanitize_filename_for_upload(main_p.name)}
        valid_norms = {normalize_text_for_matching(main_p.stem)}
        for s in supps:
            valid_names.update({s.name, sanitize_filename_for_upload(s.name)})
            valid_norms.add(normalize_text_for_matching(s.stem))
        for cand in candidates:
            if not cand or cand == "NaN":
                continue
            if cand in valid_names:
                return main_p.name
            cn = normalize_text_for_matching(Path(cand).stem)
            if cn and cn in valid_norms:
                return main_p.name
    item_title = normalize_text_for_matching(item.get("Article_Title") or item.get("Title") or "")
    if item_title:
        best_name, best_score = None, 0.0
        words_t = set(item_title.split())
        for main_p, _ in batch:
            words_m = set(normalize_text_for_matching(main_p.stem).split())
            if words_m:
                score = len(words_t.intersection(words_m)) / max(len(words_m), 1)
                if score > best_score:
                    best_score, best_name = score, main_p.name
        if best_name and best_score >= 0.35:
            return best_name
    return None

def split_batch_extraction_by_paper(batch_data: Dict[str, Any], batch: List[Tuple[Path, List[Path]]]) -> Dict[str, Dict[str, Any]]:
    if len(batch) == 1:
        return {batch[0][0].name: batch_data}
    per_paper: Dict[str, Dict[str, Any]] = {
        main_p.name: {"Screening": [], "Database": [], "Dictionary": batch_data.get("Dictionary", []), "Evidence": []}
        for main_p, _ in batch
    }
    art_id_to_paper: Dict[str, str] = {}
    for section in ("Screening", "Database", "Evidence"):
        raw_list = batch_data.get(section, [])
        if isinstance(raw_list, dict):
            raw_list = [raw_list]
        elif not isinstance(raw_list, list):
            raw_list = []
        for item in raw_list:
            if not isinstance(item, dict):
                continue
            matched = match_item_to_paper(item, batch)
            art_id = str(item.get("Article_ID", "")).strip()
            if matched and art_id and art_id != "NaN":
                art_id_to_paper[art_id] = matched
            elif not matched and art_id in art_id_to_paper:
                matched = art_id_to_paper[art_id]
            if matched and matched in per_paper:
                per_paper[matched][section].append(item)
    if batch_data.get("_truncated"):
        for pdata in per_paper.values():
            pdata["_truncated"] = True
    return per_paper
