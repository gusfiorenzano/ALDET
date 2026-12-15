"""
Article inventory: which files are main articles or supplements, and how they are batched.
"""

import re
import unicodedata
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Tuple

from aldet_shared import is_supplement_name, read_docx_xml_safely
from extractor.config import (
    DEFAULT_BATCH_SIZE, MAX_BATCH_EST_TOKENS, MAX_BATCH_SIZE_MB, MAX_FILES_PER_BATCH, SUPPORTED_EXTENSIONS,
)
from extractor.ratelimit import estimate_file_tokens


def normalize_text_for_matching(text: str) -> str:
    if not text:
        return ""
    s = unicodedata.normalize('NFKD', str(text)).encode('ascii', 'ignore').decode('ascii').lower()
    s = re.sub(r'[^a-z0-9]', ' ', s)
    return ' '.join(s.split())

def normalize_doi(doi: Any) -> str:
    if not doi or str(doi).strip() in ("", "NaN", "None", "null"):
        return ""
    s = str(doi).strip().lower()
    s = re.sub(r'^https?://(dx\.)?doi\.org/', '', s)
    s = re.sub(r'^doi:\s*', '', s)
    return s.strip()

def extract_docx_snippet(path: Path) -> str:
    try:
        xml_content = read_docx_xml_safely(path)
        tree = ET.fromstring(xml_content)
        ns = {'w': 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'}
        texts = [t.text for t in tree.findall('.//w:t', ns) if t.text]
        return ' '.join(texts[:60])
    except Exception:
        return ''

def is_supplementary_file(path: Path) -> bool:
    return is_supplement_name(path.name)

def catalog_input_files(input_dir: Path) -> Tuple[List[Path], Dict[str, List[Path]]]:
    all_files = [
        f for f in input_dir.iterdir()
        if f.is_file()
        and not f.name.startswith(".")
        and not f.name.startswith("~$")
        and f.suffix.lower() in SUPPORTED_EXTENSIONS
    ]
    supp_files = [f for f in all_files if is_supplementary_file(f)]
    main_papers = sorted([f for f in all_files if not is_supplementary_file(f)], key=lambda x: x.name)
    main_to_supps: Dict[str, List[Path]] = {m.name: [] for m in main_papers}

    marker_suffix = re.compile(
        r"[_\-. ]+(?:supplementary|supplement|suppl|supp|si|esm)"
        r"(?:[_\-. ]*(?:materials?|data|info|information|file))?(?:[_\-. ]*\d+)?$",
        re.IGNORECASE,
    )
    for s in supp_files:
        # Explicit marker ('<article name>_supplement', '_supplement_2', ...): exact link.
        base = marker_suffix.sub("", s.stem).lower()
        exact = [m for m in main_papers if m.stem.lower() == base]
        if exact:
            main_to_supps[exact[0].name].append(s)
            continue
        s_stem_norm = normalize_text_for_matching(s.stem)
        s_snippet_norm = normalize_text_for_matching(extract_docx_snippet(s) if s.suffix.lower() == '.docx' else "")
        best_main, best_score = None, 0.0
        for m in main_papers:
            words_m = set(normalize_text_for_matching(m.stem).split())
            words_s = set(s_stem_norm.split())
            words_snip = set(s_snippet_norm.split()) if s_snippet_norm else set()
            overlap_stem = len(words_m.intersection(words_s)) / max(len(words_m), 1)
            overlap_snip = len(words_m.intersection(words_snip)) / max(len(words_m), 1) if words_snip else 0.0
            score = max(overlap_stem, overlap_snip)
            if score > best_score:
                best_score, best_main = score, m
        if best_main and best_score >= 0.40:
            main_to_supps[best_main.name].append(s)
    return main_papers, main_to_supps

def build_smart_batches(
    pending_papers: List[Path],
    main_to_supps: Dict[str, List[Path]],
    prompt_len_chars: int = 30000,
    target_batch_size: int = DEFAULT_BATCH_SIZE,
    max_batch_mb: float = MAX_BATCH_SIZE_MB,
    max_batch_tokens: int = MAX_BATCH_EST_TOKENS,
    max_files_per_batch: int = MAX_FILES_PER_BATCH
) -> List[List[Tuple[Path, List[Path]]]]:
    base_prompt_tokens = (prompt_len_chars // 4) + 2500
    batches: List[List[Tuple[Path, List[Path]]]] = []
    current_batch: List[Tuple[Path, List[Path]]] = []
    current_mb, current_doc_tokens, current_file_count = 0.0, 0, 0

    for main_p in pending_papers:
        supps = main_to_supps.get(main_p.name, [])
        all_bundle = [main_p] + supps
        bundle_mb = sum((f.stat().st_size / (1024.0 * 1024.0)) for f in all_bundle if f.exists())
        bundle_tokens = sum(estimate_file_tokens(f) for f in all_bundle if f.exists())
        bundle_count = len(all_bundle)

        if current_batch and (
            len(current_batch) >= target_batch_size
            or (current_mb + bundle_mb > max_batch_mb)
            or (base_prompt_tokens + current_doc_tokens + bundle_tokens > max_batch_tokens)
            or (current_file_count + bundle_count > max_files_per_batch)
        ):
            batches.append(current_batch)
            current_batch, current_mb, current_doc_tokens, current_file_count = [], 0.0, 0, 0

        current_batch.append((main_p, supps))
        current_mb += bundle_mb
        current_doc_tokens += bundle_tokens
        current_file_count += bundle_count

    if current_batch:
        batches.append(current_batch)
    return batches
