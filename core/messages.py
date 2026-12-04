"""Builders for the per-stage user messages.

The structure mirrors the original ComfyUI workflow wiring:
- Stage 1: mode + user comment + current prompt + Stage 3 report + change log
- Stage 2: current prompt + Stage 1 candidate answer
- Generators: system = prompt version, user = test case (plain: the
  generators are the tested object, not specialists — no rules/budget)
- Stage 3: OLD output + NEW output + test case + change log
  (+ optional reasoning traces when the operator enabled the analysis)
Stages 1-3 also receive the optional MANDATORY USER RULES section and the
optional LENGTH BUDGET section (measured prompt lengths + the user limit)
whenever the operator configured them.
"""

from __future__ import annotations

from typing import Optional

# Appended to the Stage 3 system prompt when "Analyze reasoning" is enabled.
REASONING_ANALYSIS_EXTENSION = """

## OPERATOR OVERRIDE: REASONING TRACE ANALYSIS (ENABLED FOR THIS RUN)

The operator explicitly enabled reasoning analysis for this run. The standard
restriction "Do not request or analyze hidden reasoning" is lifted for this run
only. In addition to the standard outputs you receive the full reasoning traces
(thinking content) of BOTH target-system executions:

- ORIGINAL REASONING TRACE — from the execution under the original System Prompt.
- REVISED REASONING TRACE — from the execution under the revised System Prompt.

Analyze these traces as behavioral evidence and add this section to your report
(with the same evidence, citation and uncertainty rules as the rest
of the report):

# 11. REASONING ANALYSIS

For each trace and for the comparison between them, identify:

1. Looping behavior: where the model revisited the same decision, repeated the
   same check, or oscillated between contradictory interpretations. Cite the
   fragments and label them [ORIGINAL REASONING] or [REVISED REASONING].
2. Misread rules: where the model misread, missed, or incorrectly prioritized a
   rule from the System Prompt. Quote the rule and the reasoning fragment.
3. Unproductive vs. productive reasoning: repetition, self-contradiction and
   over-checking — versus planning, verification and decomposition.
4. Diff: which internal confusions the prompt revision removed, kept, or
   introduced.
5. Prompt-level conclusions: which prompt rule most likely caused unproductive
   reasoning (quote the rule). Do not claim causation without evidence.
"""


def mandatory_rules_section(rules: str) -> str:
    """Standing user rules for the whole run ("" when there are none).

    Injected into the user message of EVERY specialist (Stages 1-3) of the
    run: the rules are part of the task definition, not suggestions.
    """
    rules = (rules or "").strip()
    if not rules:
        return ""
    return (
        "=== MANDATORY USER RULES (HARD CONSTRAINTS, PART OF THE TASK) ===\n"
        "These standing rules were set by the user for this entire run. "
        "They are part of the task definition, not suggestions, and they "
        "apply to EVERY iteration of this run.\n"
        "If anything else you receive (the current system prompt, the "
        "Stage 1 candidate, the previous change log, the previous audit "
        "findings) conflicts with a rule, the rule wins.\n"
        "Apply every rule in your analysis and in the prompt you produce."
        f"\n{rules}\n"
        "================================"
    )


def length_budget_section(
    limit: int, measurements: "list[tuple[str, int]]"
) -> str:
    """Measured prompt lengths against the user length limit ("" when off).

    Models cannot count characters themselves, so the exact measured lengths
    are stated explicitly next to the user limit — that lets them reason
    about size constraints in the mandatory rules instead of guessing.
    """
    try:
        limit = int(limit or 0)
    except (TypeError, ValueError):
        limit = 0
    if limit <= 0:
        return ""
    lines = ["=== LENGTH BUDGET (MEASURED) ==="]
    for label, value in measurements:
        lines.append(f"{label}: {value} chars.")
    lines.append(f"Length limit set by the user: {limit} chars.")
    lines.append("================================")
    return "\n".join(lines)


def stage1_user_message(
    mode: str,
    comment: str,
    current_prompt: str,
    eval_report: str,
    prev_changelog: str,
    audit_report: str = "",
    rules: str = "",
    length_limit: int = 0,
) -> str:
    parts = [f"MODE: {mode}", ""]
    parts.append("USER COMMENT:")
    parts.append((comment or "").strip() or "(none)")
    parts.append("")
    parts.append("=== CURRENT SYSTEM PROMPT ===")
    parts.append((current_prompt or "").strip())
    parts.append("================================")
    parts.append("")
    parts.append("=== STAGE 3 EVALUATION REPORT ===")
    parts.append(
        (eval_report or "").strip()
        or "No report yet. This is the first iteration. Start with a fresh "
        "analysis of the CURRENT SYSTEM PROMPT."
    )
    parts.append("================================")
    parts.append("")
    parts.append("=== PREVIOUS CHANGE LOG ===")
    parts.append(
        (prev_changelog or "").strip()
        or "No change log yet. This is the first iteration."
    )
    parts.append("================================")
    if (audit_report or "").strip():
        parts += [
            "",
            "=== PREVIOUS AUDIT FINDINGS (AUDIT MODE, STAGE 1) ===",
            "The findings below were produced by a previous AUDIT-mode run "
            "over the CURRENT SYSTEM PROMPT. This iteration continues from "
            "that audit: apply its recommendations (together with any user "
            "comment above).",
            (audit_report or "").strip(),
            "================================",
        ]
    rules_section = mandatory_rules_section(rules)
    if rules_section:
        parts += ["", rules_section]
    budget = length_budget_section(
        length_limit,
        [("Current system prompt length", len((current_prompt or "").strip()))],
    )
    if budget:
        parts += ["", budget]
    return "\n".join(parts)


def stage2_user_message(
    current_prompt: str,
    stage1_answer: str,
    rules: str = "",
    length_limit: int = 0,
) -> str:
    base = (
        "=== CURRENT SYSTEM PROMPT ===\n"
        f"{(current_prompt or '').strip()}\n"
        "================================\n"
        "\n"
        "=== CANDIDATE SYSTEM PROMPT ===\n"
        f"{(stage1_answer or '').strip()}\n"
        "================================"
    )
    extras = [
        s
        for s in (
            mandatory_rules_section(rules),
            length_budget_section(
                length_limit,
                [
                    ("Current system prompt length",
                     len((current_prompt or "").strip())),
                    ("Stage 1 proposal length (candidate + analysis)",
                     len((stage1_answer or "").strip())),
                ],
            ),
        )
        if s
    ]
    if not extras:
        return base
    return base + "\n\n" + "\n\n".join(extras)


def stage3_user_message(
    test_case: str,
    old_output: str,
    new_output: str,
    changelog: str,
    old_reasoning: Optional[str] = None,
    new_reasoning: Optional[str] = None,
    rules: str = "",
    length_limit: int = 0,
    new_prompt_length: int = 0,
) -> str:
    parts = [
        "Original Target System Output:",
        (old_output or "").strip(),
        "",
        "Revised Target System Output:",
        (new_output or "").strip(),
        "",
        "===========================",
        "",
        "User input:",
        (test_case or "").strip(),
        "",
        "=== CHANGE LOG ===",
        (changelog or "(none)").strip(),
        "================================",
    ]
    if old_reasoning is not None or new_reasoning is not None:
        parts += [
            "",
            "=== ORIGINAL REASONING TRACE ===",
            (old_reasoning or "(not available)").strip(),
            "================================",
            "",
            "=== REVISED REASONING TRACE ===",
            (new_reasoning or "(not available)").strip(),
            "================================",
        ]
    rules_section = mandatory_rules_section(rules)
    if rules_section:
        parts += ["", rules_section]
    budget = length_budget_section(
        length_limit,
        [("Finalized (new) system prompt length", int(new_prompt_length or 0))],
    )
    if budget:
        parts += ["", budget]
    return "\n".join(parts)


def parse_seed(value: str) -> Optional[int]:
    """Empty string means random: the seed is omitted from the request."""
    value = (value or "").strip()
    if not value:
        return None
    try:
        return int(value)
    except ValueError:
        return None
