"""Structured paragraph tagging for generated cover letters.

Draft/continue/regenerate calls ask the LLM for a JSON list of paragraphs where each
paragraph carries its letter ``stage``, the ``companies`` mentioned and the key
``competences`` addressed. The web composer uses these tags to align paragraphs into
section rows and to warn when a company or a key competence is covered twice.

``KNOWN_COMPANY_NAMES`` are the applicant's past employers (from the CV); mentioning one
is fine, mentioning the same one twice in a letter is worth a warning.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

# Canonical letter stages, in the order a cover letter is built.
LETTER_STAGES: Tuple[str, ...] = (
    "INTRO",
    "YOU_ARE_GREAT",
    "I_AM_GREAT",
    "WE_ARE_GREAT_TOGETHER",
    "CALL_TO_ACTION",
    "OUTRO",
)

# Past employers named in the applicant's CV (matched case-insensitively).
KNOWN_COMPANY_NAMES: Tuple[str, ...] = (
    "Randstad",
    "Hoshii",
    "DeepImpact",
    "DoubleCloud",
    "Firebolt",
    "F-Trust",
    "Google",
    "Ascent",
    "Rulex",
)

_STAGE_ALIASES: Dict[str, str] = {
    "intro": "INTRO",
    "introduction": "INTRO",
    "opening": "INTRO",
    "you are great": "YOU_ARE_GREAT",
    "you_are_great": "YOU_ARE_GREAT",
    "youaregreat": "YOU_ARE_GREAT",
    "your company": "YOU_ARE_GREAT",
    "i am great": "I_AM_GREAT",
    "i_am_great": "I_AM_GREAT",
    "iamgreat": "I_AM_GREAT",
    "my strengths": "I_AM_GREAT",
    "we are great together": "WE_ARE_GREAT_TOGETHER",
    "we_are_great_together": "WE_ARE_GREAT_TOGETHER",
    "wearegreattogether": "WE_ARE_GREAT_TOGETHER",
    "fit": "WE_ARE_GREAT_TOGETHER",
    "call to action": "CALL_TO_ACTION",
    "call_to_action": "CALL_TO_ACTION",
    "calltoaction": "CALL_TO_ACTION",
    "cta": "CALL_TO_ACTION",
    "next steps": "CALL_TO_ACTION",
    "outro": "OUTRO",
    "closing": "OUTRO",
    "sign off": "OUTRO",
    "sign-off": "OUTRO",
    "outro/sign-off": "OUTRO",
}

_WS = re.compile(r"\s+")


def _squash(value: Any) -> str:
    return _WS.sub(" ", str(value or "").strip())


def normalize_stage(value: Any) -> Optional[str]:
    """Map a free-form stage label to a canonical ``LETTER_STAGES`` entry (or None)."""
    key = _squash(value).lower().replace("-", " ").replace("_", " ")
    key = _WS.sub(" ", key).strip()
    if not key:
        return None
    if key.upper() in LETTER_STAGES:
        return key.upper()
    return _STAGE_ALIASES.get(key)


def normalize_string_list(items: Any) -> List[str]:
    """Dedup a model-returned string list, preserving order and original spelling."""
    out: List[str] = []
    seen: set = set()
    if not isinstance(items, (list, tuple)):
        return out
    for it in items:
        text = _squash(it)
        if not text:
            continue
        key = text.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(text)
    return out


def normalize_company_list(items: Any) -> List[str]:
    """Like ``normalize_string_list`` but snaps known names to their canonical spelling."""
    known_by_lower = {name.lower(): name for name in KNOWN_COMPANY_NAMES}
    out: List[str] = []
    seen: set = set()
    if not isinstance(items, (list, tuple)):
        return out
    for it in items:
        text = _squash(it)
        if not text:
            continue
        key = text.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(known_by_lower.get(key, text))
    return out


def normalize_paragraph_entry(entry: Any) -> Optional[Dict[str, Any]]:
    """One raw LLM paragraph object -> {stage, text, companies, competences} (None if no text)."""
    if not isinstance(entry, dict):
        text = _squash(entry)
        return {"stage": None, "text": text, "companies": [], "competences": []} if text else None
    text = _squash(entry.get("text") if entry.get("text") is not None else entry.get("paragraph"))
    if not text:
        return None
    return {
        "stage": normalize_stage(entry.get("stage")),
        "text": text,
        "companies": normalize_company_list(entry.get("companies")),
        "competences": normalize_string_list(entry.get("competences")),
    }


def normalize_paragraph_entries(data: Any) -> List[Dict[str, Any]]:
    """A raw ``paragraphs`` array (or a single object) -> normalized paragraph list."""
    raw: Any = data
    if isinstance(data, dict) and "paragraphs" in data:
        raw = data.get("paragraphs")
    if isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, (list, tuple)):
        return []
    out: List[Dict[str, Any]] = []
    for entry in raw:
        normalized = normalize_paragraph_entry(entry)
        if normalized is not None:
            out.append(normalized)
    return out


def stage_index(stage: Optional[str]) -> int:
    """Canonical position of a stage for sorting; unknown stages go last."""
    if stage in LETTER_STAGES:
        return LETTER_STAGES.index(stage)
    return len(LETTER_STAGES)
