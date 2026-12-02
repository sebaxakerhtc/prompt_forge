"""Tolerant parser for the Stage 2 sentinel-delimited output.

The Stage 2 specialist must return exactly:

    <preamble>
    # NEW SYSTEM PROMPT
    <full prompt text>
    # CHANGE LOG
    <changelog text>

Parsing is done in three passes:
  ok       - exact sentinel lines (outside code fences)
  loose    - sentinels with markdown decoration / different case
  fallback - no sentinels: the whole output is treated as the new prompt
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import List, Optional

NEW_PROMPT_SENTINEL = "# NEW SYSTEM PROMPT"
CHANGELOG_SENTINEL = "# CHANGE LOG"

STRICT = "ok"
LOOSE = "loose"
FALLBACK = "fallback"


@dataclass
class ParseResult:
    status: str                      # ok | loose | fallback
    new_prompt: str
    changelog: str
    warnings: List[str] = field(default_factory=list)


def _fence_mask(lines: List[str]) -> List[bool]:
    """True for lines that are inside a ``` / ~~~ code fence."""
    mask: List[bool] = []
    in_fence = False
    for line in lines:
        stripped = line.lstrip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            mask.append(in_fence)
            in_fence = not in_fence
        else:
            mask.append(in_fence)
    return mask


def _clean_sentinel(text: str) -> str:
    """Normalize a line or sentinel for loose comparison."""
    s = re.sub(r"^[>#*`\s]+", "", text.strip())
    return re.sub(r"[>#*`\s:]+", "", s).upper()


def _line_matches(line: str, sentinel: str, loose: bool) -> bool:
    if not loose:
        return line.strip() == sentinel
    return _clean_sentinel(line) == _clean_sentinel(sentinel)


def _strip_separators(text: str) -> str:
    """Drop lines that are pure ===== / ----- separators."""
    out: List[str] = []
    for line in text.split("\n"):
        if re.fullmatch(r"={3,}|-{3,}", line.strip()):
            continue
        out.append(line)
    return "\n".join(out).strip()


def parse_stage2_output(raw: str) -> ParseResult:
    text = (raw or "").replace("\r\n", "\n")
    lines = text.split("\n")
    mask = _fence_mask(lines)
    warnings: List[str] = []

    def find(sentinel: str, loose: bool, start: int = 0) -> Optional[int]:
        for i in range(start, len(lines)):
            if mask[i]:
                continue
            if _line_matches(lines[i], sentinel, loose):
                return i
        return None

    new_idx = find(NEW_PROMPT_SENTINEL, loose=False)
    cl_idx = (
        find(CHANGELOG_SENTINEL, loose=False, start=new_idx + 1)
        if new_idx is not None
        else None
    )
    if new_idx is not None and cl_idx is not None:
        status = STRICT
    else:
        new_idx = find(NEW_PROMPT_SENTINEL, loose=True)
        cl_idx = find(
            CHANGELOG_SENTINEL,
            loose=True,
            start=(new_idx + 1) if new_idx is not None else 0,
        )
        if new_idx is not None and cl_idx is not None:
            status = LOOSE
            warnings.append("Sentinels found in loose form (extra decoration).")
        elif new_idx is not None:
            status = FALLBACK
            warnings.append(
                "CHANGE LOG sentinel not found; everything after the prompt "
                "sentinel is treated as the prompt."
            )
        else:
            status = FALLBACK
            warnings.append(
                "No NEW SYSTEM PROMPT sentinel found; the full Stage 2 output "
                "is used as the new prompt."
            )

    if status in (STRICT, LOOSE):
        new_prompt = "\n".join(lines[new_idx + 1 : cl_idx])
        changelog = "\n".join(lines[cl_idx + 1 :])
    elif new_idx is not None:
        new_prompt = "\n".join(lines[new_idx + 1 :])
        changelog = ""
    else:
        new_prompt = text
        changelog = ""

    new_prompt = _strip_separators(new_prompt)
    changelog = _strip_separators(changelog)

    if not new_prompt:
        warnings.append("Parsed new prompt is empty.")

    return ParseResult(
        status=status, new_prompt=new_prompt, changelog=changelog, warnings=warnings
    )
