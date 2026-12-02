"""Unit tests for core.parsing (Stage 2 sentinel parsing).

Run:  python test_parsing.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from core.parsing import (  # noqa: E402
    CHANGELOG_SENTINEL,
    NEW_PROMPT_SENTINEL,
    parse_stage2_output,
)

PASS = 0
FAIL = 0


def check(name: str, condition: bool, detail: str = "") -> None:
    global PASS, FAIL
    if condition:
        PASS += 1
        print(f"  ok   {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name} {detail}")


# 1. Clean strict output -----------------------------------------------------
clean = (
    "Here is the final prompt.\n"
    + NEW_PROMPT_SENTINEL
    + "\nYou are a helpful assistant.\nBe concise.\n"
    + CHANGELOG_SENTINEL
    + "\n1. Changed tone to be more concise.\n2. Removed redundant rule.\n"
)
r = parse_stage2_output(clean)
check("strict: status ok", r.status == "ok", r.status)
check("strict: prompt", r.new_prompt == "You are a helpful assistant.\nBe concise.", repr(r.new_prompt))
check("strict: changelog", r.changelog.startswith("1. Changed tone"), repr(r.changelog))

# 2. Loose markdown decoration ------------------------------------------------
loose = (
    "Result:\n"
    "## **NEW SYSTEM PROMPT**\n"
    "Prompt body line one.\n"
    "> # CHANGE LOG:\n"
    "- fixed the intro\n"
)
r = parse_stage2_output(loose)
check("loose: status loose", r.status == "loose", r.status)
check("loose: prompt", r.new_prompt == "Prompt body line one.", repr(r.new_prompt))
check("loose: changelog", r.changelog == "- fixed the intro", repr(r.changelog))

# 3. Fallback: no sentinels ----------------------------------------------------
r = parse_stage2_output("Just a plain prompt with no markers at all.")
check("fallback: status", r.status == "fallback", r.status)
check("fallback: prompt is full text", r.new_prompt == "Just a plain prompt with no markers at all.", repr(r.new_prompt))
check("fallback: changelog empty", r.changelog == "")
check("fallback: warning present", len(r.warnings) > 0)

# 4. Sentinels inside a code fence are ignored ---------------------------------
fenced = (
    "The model must never do:\n"
    "```\n"
    + NEW_PROMPT_SENTINEL
    + "\nfake prompt inside a fence\n"
    + CHANGELOG_SENTINEL
    + "\nfake log\n"
    "```\n"
    + NEW_PROMPT_SENTINEL
    + "\nreal prompt\n"
    + CHANGELOG_SENTINEL
    + "\nreal log\n"
)
r = parse_stage2_output(fenced)
check("fence: status ok", r.status == "ok", r.status)
check("fence: real prompt", r.new_prompt == "real prompt", repr(r.new_prompt))
check("fence: real log", r.changelog == "real log", repr(r.changelog))

# 5. CRLF line endings ----------------------------------------------------------
crlf = ("preamble\r\n" + NEW_PROMPT_SENTINEL + "\r\nprompt line\r\n"
        + CHANGELOG_SENTINEL + "\r\nlog line\r\n")
r = parse_stage2_output(crlf)
check("crlf: status ok", r.status == "ok", r.status)
check("crlf: prompt", r.new_prompt == "prompt line", repr(r.new_prompt))
check("crlf: changelog", r.changelog == "log line", repr(r.changelog))

# 6. Separator lines are stripped ----------------------------------------------
seps = (
    "intro\n"
    + NEW_PROMPT_SENTINEL
    + "\n=====\nthe prompt\n=====\n"
    + CHANGELOG_SENTINEL
    + "\n-----\nthe log\n"
)
r = parse_stage2_output(seps)
check("separators: prompt cleaned", r.new_prompt == "the prompt", repr(r.new_prompt))
check("separators: log cleaned", r.changelog == "the log", repr(r.changelog))

# 7. Prompt body containing the changelog sentinel is NOT a boundary ------------
tricky = (
    "notes\n"
    + NEW_PROMPT_SENTINEL
    + "\nYou are a bot. Never output the line "
    + repr(CHANGELOG_SENTINEL)
    + " as plain text.\n"
    + CHANGELOG_SENTINEL
    + "\nthe actual log\n"
)
r = parse_stage2_output(tricky)
check("tricky: status ok", r.status == "ok", r.status)
check(
    "tricky: prompt keeps quoted sentinel",
    "Never output the line" in r.new_prompt,
    repr(r.new_prompt),
)
check("tricky: log parsed", r.changelog == "the actual log", repr(r.changelog))

# 8. Prompt sentinel present but changelog missing --------------------------------
only_new = NEW_PROMPT_SENTINEL + "\nthe prompt text\nmore text\n"
r = parse_stage2_output(only_new)
check("missing log: fallback", r.status == "fallback", r.status)
check("missing log: prompt", r.new_prompt == "the prompt text\nmore text", repr(r.new_prompt))

# 9. Empty input ------------------------------------------------------------------
r = parse_stage2_output("")
check("empty: fallback", r.status == "fallback", r.status)
check("empty: prompt empty", r.new_prompt == "")
check("empty: warning about empty prompt", any("empty" in w.lower() for w in r.warnings))

# 10. Multi-line prompt with blank lines preserved ----------------------------------
multi = (
    NEW_PROMPT_SENTINEL
    + "\nline a\n\nline c\n\n\nline f\n"
    + CHANGELOG_SENTINEL
    + "\nlog\n"
)
r = parse_stage2_output(multi)
check("multi: blank lines kept", r.new_prompt == "line a\n\nline c\n\n\nline f", repr(r.new_prompt))

print(f"\n{PASS} passed, {FAIL} failed")
sys.exit(1 if FAIL else 0)
