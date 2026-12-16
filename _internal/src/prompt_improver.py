"""
ALDET · Improve a prompt with AI from the audit (no Qt here).

After a pilot extraction is audited, Column Accuracy knows which columns the AI got wrong,
with error examples and the reviewer's notes. This module:
  1. finds the prompt that produced the workbook (its excel_filename);
  2. asks the configured AI provider for better column rules (JSON answer);
  3. applies the rules the researcher accepts to the prompt's answers (.config.json), then
     rebuilds the prompt file, so the next extraction uses them.
"""

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import aldet_shared
import launcher
import prompt_builder

# A prompt edited by hand in the Prompt Editor after its answers were saved: rebuilding it from
# the answers would undo those edits.
_EDITED_AFTER_S = 5.0


def prompts_for_workbook(workbook: Path) -> List[Path]:
    """Prompts (built by the Prompt Designer, so with answers) whose output is this workbook, newest first."""
    target = workbook.name.lower()
    found: List[Tuple[float, Path]] = []
    for p, _origin, _edited in launcher.find_existing_prompts():
        if not p.with_suffix(".config.json").exists():
            continue
        try:
            if launcher.get_expected_output_filenames(p)[0].lower() == target:
                found.append((p.stat().st_mtime, p))
        except OSError:
            continue
    return [p for _, p in sorted(found, key=lambda x: -x[0])]


def load_config(prompt_path: Path) -> Dict[str, Any]:
    return json.loads(prompt_path.with_suffix(".config.json").read_text(encoding="utf-8"))


def edited_by_hand(prompt_path: Path) -> bool:
    """True when the prompt text was saved well after its answers (Prompt Editor changes)."""
    try:
        cfg_t = prompt_path.with_suffix(".config.json").stat().st_mtime
        return prompt_path.stat().st_mtime - cfg_t > _EDITED_AFTER_S
    except OSError:
        return False


def build_request(overview: Dict[str, Any], rows: List[Dict[str, Any]], rules: Dict[str, str],
                  notes: Optional[Dict[str, Any]], cfg: Dict[str, Any]) -> str:
    """The message for the AI: the audit report plus the record (row) rules and the answer format."""
    report = aldet_shared.accuracy_report_text(overview, rows, rules, notes)
    row_rules = [
        f"- A new row starts when: {cfg.get('new_row_triggers') or '(not set)'}",
        f"- Not a new row: {cfg.get('not_new_row') or '(not set)'}",
    ] + [f"- Special case: {c}" for c in (cfg.get("special_cases") or []) if str(c).strip()]
    return (
        report
        + "\n## Current rules for records (rows)\n" + "\n".join(row_rules) + "\n\n"
        + "## Answer format\n"
        "Answer with one JSON object only, no other text:\n"
        '{"columns": {"<column name exactly as above>": {"rule": "<new rule>", "why": "<short reason>"}}, '
        '"row_rules": [{"rule": "<new rule for records>", "why": "<short reason>"}]}\n'
        "Only include columns whose rule should change; use the exact column names shown above. "
        "Keep each rule self-contained (it replaces the old one), specific about units, formats and "
        "where in the article to look, and keep the existing allowed values. "
        "Leave row_rules empty unless the reviewer's notes show a problem with how records are split or found.\n"
    )


def _json_object(text: str) -> Dict[str, Any]:
    t = text.strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", t, re.S)
    if m:
        t = m.group(1).strip()
    i, j = t.find("{"), t.rfind("}")
    if i < 0 or j <= i:
        raise ValueError("The AI did not answer with JSON.")
    return json.loads(t[i:j + 1])


def parse_answer(text: str, known_columns: List[str]) -> Dict[str, Any]:
    """{'columns': [{'column', 'rule', 'why'}], 'row_rules': [{'rule', 'why'}]} from the AI's answer.
    Column names are matched case-insensitively; unknown columns are dropped."""
    data = _json_object(text)
    by_low = {c.lower(): c for c in known_columns}
    cols: List[Dict[str, str]] = []
    raw_cols = data.get("columns") or {}
    if isinstance(raw_cols, list):  # [{"column": ..., "rule": ...}] also accepted
        raw_cols = {str(d.get("column", "")): d for d in raw_cols if isinstance(d, dict)}
    for name, v in raw_cols.items():
        col = by_low.get(str(name).strip().lower())
        rule, why = (v.get("rule", ""), v.get("why", "")) if isinstance(v, dict) else (v, "")
        rule = str(rule or "").strip()
        if col and rule:
            cols.append({"column": col, "rule": rule, "why": str(why or "").strip()})
    rows: List[Dict[str, str]] = []
    for v in data.get("row_rules") or []:
        rule, why = (v.get("rule", ""), v.get("why", "")) if isinstance(v, dict) else (v, "")
        if str(rule or "").strip():
            rows.append({"rule": str(rule).strip(), "why": str(why or "").strip()})
    return {"columns": cols, "row_rules": rows}


def suggest(settings: Dict[str, Any], request: str, known_columns: List[str]) -> Dict[str, Any]:
    """Asks the configured AI for better rules (network; run it outside the GUI thread)."""
    return parse_answer(launcher.ask_ai(settings, request, timeout=240), known_columns)


def apply(prompt_path: Path, column_rules: Dict[str, str], row_rules: List[str]) -> Path:
    """Writes the accepted rules into the prompt's answers and rebuilds the prompt file
    (the version is bumped). Returns the prompt path. The caller rebuilds the extraction script."""
    cfg = load_config(prompt_path)
    missing = [c for c, r in column_rules.items() if not prompt_builder.set_column_rule(cfg, c, r)]
    if missing:
        raise ValueError("Column(s) not found in the prompt: " + ", ".join(missing))
    if row_rules:
        cases = [str(c) for c in (cfg.get("special_cases") or [])]
        cfg["special_cases"] = cases + [r for r in row_rules if r not in cases]
    cfg["version"] = _next_version(str(cfg.get("version") or ""))
    saved, _, _ = prompt_builder.save_prompt_artifacts(cfg, prompt_path)
    return saved


def _next_version(v: str) -> str:
    """V1.0 -> V1.1; anything else gets ' (revised)' once."""
    m = re.fullmatch(r"(\D*)(\d+)\.(\d+)", v.strip())
    if m:
        return f"{m.group(1)}{m.group(2)}.{int(m.group(3)) + 1}"
    return v if v.endswith("(revised)") else (f"{v} (revised)".strip() if v else "V1.1")
