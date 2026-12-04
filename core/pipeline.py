"""Pipeline orchestration: Stage 1 -> Stage 2 -> OLD/NEW test runs -> Stage 3.

Features:
- live event stream (SSE) for the UI;
- Stop / Continue / Reset;
- per-iteration artifacts saved to iterations/iteration_NNN/;
- the same seed for the OLD and NEW generator runs;
- AUDIT mode stops after Stage 1.
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.config import Config, ITERATIONS_DIR
from core.llm_client import LLMError, StopRequested, chat_stream
from core.messages import (
    REASONING_ANALYSIS_EXTENSION,
    parse_seed,
    stage1_user_message,
    stage2_user_message,
    stage3_user_message,
)
from core.parsing import parse_stage2_output

STAGES = ("stage1", "stage2", "plan_old", "plan_new", "stage3")

# Rough chars->token estimate used ONLY for live UI counters and the early
# "prompt tokens" preview. Exact numbers always come from the usage event.
# Calibrated against the real endpoint: ~4.4 chars per token.
CHARS_PER_TOKEN = 4.4

LANG_DIRECTIVES = {
    "russian": (
        "\n\n## RESPONSE LANGUAGE (OPERATOR OVERRIDE)\n"
        "Write your ENTIRE response in Russian. This includes all section "
        "headings, all explanations, all analysis, all conclusions, and all "
        "changelog entries. This instruction overrides any previous language "
        "requirement in the system prompt."
    ),
    "english": (
        "\n\n## RESPONSE LANGUAGE (OPERATOR OVERRIDE)\n"
        "Write your ENTIRE response in English. This includes all section "
        "headings, all explanations, all analysis, all conclusions, and all "
        "changelog entries. This instruction overrides any previous language "
        "requirement in the system prompt."
    ),
}


@dataclass
class StageRecord:
    status: str = "idle"  # idle | running | done | error | stopped | skipped
    content: str = ""
    reasoning: str = ""
    error: str = ""
    usage: Optional[Dict[str, int]] = None  # {prompt_tokens, completion_tokens, total_tokens}
    # True when the answer hit the output token limit (finish_reason
    # "length"/"max_tokens" or completion_tokens >= the slot's max_tokens):
    # the text is cut off mid-answer.
    truncated: bool = False

    def reset(self) -> None:
        self.status, self.content, self.reasoning, self.error = "idle", "", "", ""
        self.usage = None
        self.truncated = False


@dataclass
class CycleState:
    iteration: int = 1
    mode: str = "OPTIMIZE"
    current_prompt: str = ""
    target_file: str = ""
    target_name: str = ""
    eval_report: str = ""
    prev_changelog: str = ""
    # Findings of the last AUDIT cycle; fed to Stage 1 on "Continue".
    audit_report: str = ""
    analyze_reasoning: bool = False
    seed: str = ""
    stage1: StageRecord = field(default_factory=StageRecord)
    stage2: StageRecord = field(default_factory=StageRecord)
    plan_old: StageRecord = field(default_factory=StageRecord)
    plan_new: StageRecord = field(default_factory=StageRecord)
    stage3: StageRecord = field(default_factory=StageRecord)
    new_prompt: str = ""
    changelog: str = ""
    parse_status: str = ""
    parse_warnings: List[str] = field(default_factory=list)
    # Token-exhaustion notice for the current cycle (cleared per cycle):
    # which stage(s) were cut off by the output limit and what to do.
    token_warning: str = ""
    # Loop mode (1.5.0): total cycles planned for this run and how many
    # already finished. loop_total == 0 means "no loop" (single cycle).
    loop_total: int = 0
    loop_done: int = 0
    # Standing rules injected into every specialist message of this run
    # (Stages 1-3; 1.5.1 — previously Stage 1 only).
    rules: str = ""
    # Effective prompt length limit for this run in chars (0 = none, 1.5.1).
    length_limit: int = 0
    status: str = "idle"  # idle | running | done | error | stopped
    error: str = ""
    last_run_at: str = ""

    def reset_stages(self) -> None:
        for name in STAGES:
            getattr(self, name).reset()
        self.new_prompt = ""
        self.changelog = ""
        self.parse_status = ""
        self.parse_warnings = []
        self.audit_report = ""
        self.token_warning = ""
        self.error = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class CycleRunner:
    """Holds the pipeline state and executes cycles with live event streaming."""

    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self.state = CycleState()
        self._active_comment: str = ""
        # Exact user messages sent to the LLM this cycle (saved as
        # stageN_message.md artifacts, 1.5.1) — what the specialists
        # actually received (rules, length budget, audit findings).
        self._stage_messages: Dict[str, str] = {}
        self.stop_event = asyncio.Event()
        self._subscribers: set = set()
        self._task: Optional[asyncio.Task] = None
        # Iteration number whose artifacts were already written (so a
        # terminal "stopped between loop cycles" state does not re-save and
        # overwrite the clean metadata of a finished cycle).
        self._saved_iteration: Optional[int] = None

    # -- state helpers -----------------------------------------------------

    def snapshot(self) -> Dict[str, Any]:
        snap = self.state.to_dict()
        snap["running"] = self.state.status == "running"
        return snap

    def subscribe(self) -> "asyncio.Queue[Dict[str, Any]]":
        """Register a live event consumer (one queue per SSE client)."""
        queue: asyncio.Queue = asyncio.Queue()
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: "asyncio.Queue") -> None:
        self._subscribers.discard(queue)

    def publish(self, event: Dict[str, Any]) -> None:
        for queue in list(self._subscribers):
            queue.put_nowait(event)

    def request_stop(self) -> None:
        self.stop_event.set()

    def reset(self) -> None:
        st = self.state
        st.reset_stages()
        st.eval_report = ""
        st.prev_changelog = ""
        st.iteration = 1
        st.status = "idle"
        st.loop_total = 0
        st.loop_done = 0
        st.rules = ""
        self._saved_iteration = None
        self.publish({"event": "state", "data": self.snapshot()})

    def set_target(self, content: str, filename: str = "", path: str = "") -> None:
        st = self.state
        st.current_prompt = content
        st.target_name = filename or (Path(path).name if path else "")
        if path:
            st.target_file = path
        self.publish({"event": "state", "data": self.snapshot()})

    # -- execution -----------------------------------------------------------

    def start(self, action: str = "run") -> None:
        st = self.state
        if st.status == "running":
            raise RuntimeError("A cycle is already running.")
        # Pre-start validation: fail fast with a clear message (the
        # /api/cycle/start endpoint maps RuntimeError to HTTP 409, which the
        # UI toasts) instead of flipping the state to "running" and erroring
        # out a fraction of a second later — in that case the only UI
        # feedback was a SSE state event that could be lost during a
        # reconnect, leaving the button stuck on "running".
        if not st.current_prompt.strip():
            raise RuntimeError(
                "System prompt not loaded. Load a prompt file first "
                "(Settings -> Target prompt)."
            )
        if self.cfg.mode != "AUDIT" and not self.cfg.test_case.strip():
            raise RuntimeError(
                "Test case is empty. Stages 2-3 need it - fill it in Settings "
                "or switch the mode to AUDIT."
            )
        if self.cfg.loop_enabled and self.cfg.mode == "AUDIT":
            raise RuntimeError(
                "Loop is not supported in AUDIT mode: an audit produces "
                "findings, not a prompt to iterate on. Uncheck the loop or "
                "use a change mode."
            )
        if action == "continue":
            self._prepare_continue()
        else:
            # Fresh run: clear the previous run's answers/reasoning so the new
            # cycle starts from a clean slate (after Stop/error, the old text
            # would otherwise be kept and the new answer appended to it).
            st.reset_stages()
        # Fix for the stale mode banner: the mode of the NEW cycle is set
        # before any snapshot is published, so the /api/cycle/start response
        # and the "running" state already carry the correct mode (the UI
        # would otherwise show the previous cycle's AUDIT note on a
        # continue-after-audit).
        st.mode = self.cfg.mode
        # The user comment is one-shot: capture it for this cycle, then clear it
        # from config (and persist) so it is never auto-sent on the next
        # "Continue". It stays in self._active_comment for this run.
        self._active_comment = self.cfg.comment
        self.cfg.comment = ""
        self.cfg.save()
        # Loop plan for this run (1.5.0): N back-to-back cycles, or a single
        # cycle when the loop is off. The rules are fixed for the whole run
        # and injected into every Stage 1 message of it.
        st.loop_done = 0
        st.loop_total = max(1, self.cfg.loop_cycles) if self.cfg.loop_enabled else 0
        st.rules = self.cfg.rules if self.cfg.loop_enabled else ""
        # Length limit (1.5.1): effective limit for this run (0 = off). It is
        # independent of the loop — it works in every mode.
        st.length_limit = (
            self.cfg.length_limit if self.cfg.length_limit_enabled else 0
        )
        self._stage_messages = {}
        self._saved_iteration = None
        # Mark the cycle as running (and broadcast it) BEFORE the task starts:
        # the /api/cycle/start HTTP response must already carry status=running,
        # otherwise the UI applies a stale snapshot and the Stop button stays
        # disabled until the next stage event (the whole of Stage 1).
        st.status = "running"
        self.publish({"event": "state", "data": self.snapshot()})
        self._task = asyncio.create_task(self._guarded_run())

    def _prepare_continue(self) -> None:
        st = self.state
        if st.status != "done":
            raise RuntimeError(
                "Nothing to continue: the last cycle did not finish successfully."
            )
        if st.mode == "AUDIT" and st.parse_status == "audit":
            # Continue after an audit: the audit produced findings, not a new
            # prompt. Start the next (change) cycle with the findings fed to
            # Stage 1; the target prompt is untouched, and the carried-over
            # report/change log keep their meaning.
            if self.cfg.mode == "AUDIT":
                raise RuntimeError(
                    "Continue after an audit needs a change mode: switch the "
                    "mode (e.g. OPTIMIZE or FULL_REVIEW) and press Continue again."
                )
            findings = st.stage1.content
            st.iteration += 1
            st.reset_stages()
            st.audit_report = findings
            return
        if not st.new_prompt:
            raise RuntimeError(
                "Nothing to continue: the last cycle produced no new prompt."
            )
        st.current_prompt = st.new_prompt
        st.eval_report = st.stage3.content
        st.prev_changelog = st.changelog
        st.iteration += 1
        st.reset_stages()

    def _chunk_cb(self, stage: str):
        async def cb(kind: str, text: str) -> None:
            rec = getattr(self.state, stage)
            if kind == "reasoning":
                rec.reasoning += text
            else:
                rec.content += text
            self.publish({"event": "chunk", "stage": stage, "kind": kind, "text": text})

        return cb

    async def _guarded_run(self) -> None:
        self.stop_event.clear()
        st = self.state
        st.status = "running"
        st.mode = self.cfg.mode
        st.analyze_reasoning = self.cfg.analyze_reasoning
        st.seed = self.cfg.seed
        st.target_file = self.cfg.target_file or st.target_file
        self.publish({"event": "state", "data": self.snapshot()})
        # completed_last: the last cycle finished cleanly and its artifacts +
        # cycle_end were already published per-cycle (loop mode, 1.5.0) — in
        # that case the finally block must not publish a duplicate cycle_end.
        completed_last = False
        try:
            while True:
                await self._run_cycle()
                st.status = "done"
                st.last_run_at = time.strftime("%Y-%m-%d %H:%M:%S")
                st.loop_done += 1
                self._save_artifacts()
                self.publish({"event": "state", "data": self.snapshot()})
                self.publish({"event": "cycle_end", "data": self.snapshot()})
                if not st.loop_total or st.loop_done >= st.loop_total:
                    st.loop_total = 0
                    completed_last = True
                    break
                # Between cycles: honor a Stop requested while the previous
                # cycle was finishing — the run stops here, cleanly, without
                # starting the next cycle.
                if self.stop_event.is_set():
                    st.status = "stopped"
                    break
                self._prepare_continue()
                st.status = "running"
                self.publish({"event": "state", "data": self.snapshot()})
        except StopRequested:
            st.status = "stopped"
            self._mark_running_stages(st)
        except LLMError as exc:
            st.status = "error"
            st.error = (
                exc.message
                if not exc.detail
                else f"{exc.message}; detail: {exc.detail}"
            )
            self._mark_running_stages(st, st.error)
        except ExceptionGroup as eg:  # noqa: BLE001
            raise _unwrap_group(eg) from None
        except RuntimeError as exc:
            st.status = "error"
            st.error = str(exc)
        except Exception as exc:  # noqa: BLE001
            st.status = "error"
            st.error = f"Unexpected error: {exc}"
        finally:
            self._save_artifacts()
            self.publish({"event": "state", "data": self.snapshot()})
            if not completed_last:
                self.publish({"event": "cycle_end", "data": self.snapshot()})

    @staticmethod
    def _mark_running_stages(st: CycleState, error: str = "") -> None:
        for name in STAGES:
            rec = getattr(st, name)
            if rec.status == "running":
                rec.status = "error" if error else "stopped"
                if error:
                    rec.error = error

    @staticmethod
    def _est_prompt_tokens(messages) -> int:
        chars = sum(len(m.get("content") or "") for m in messages)
        return int(round(chars / CHARS_PER_TOKEN))

    async def _chat(self, slot_name: str, messages, params, stage: str):
        slot = getattr(self.cfg, slot_name)
        rec = getattr(self.state, stage)
        rec.status = "running"
        self.publish({"event": "state", "data": self.snapshot()})
        self.publish({
            "event": "prompt_tokens",
            "stage": stage,
            "data": {"prompt_tokens": self._est_prompt_tokens(messages)},
        })
        result = await chat_stream(
            self.cfg.endpoint,
            self.cfg.api_key,
            self.cfg.provider,
            slot.model,
            messages,
            params,
            self._chunk_cb(stage),
            self.stop_event,
        )
        rec.usage = result.usage
        rec.truncated = _is_truncated(result, slot.max_tokens)
        if result.usage:
            self.publish({"event": "usage", "stage": stage, "data": result.usage})
        return result

    async def _run_cycle(self) -> None:
        st = self.state
        cfg = self.cfg
        if not st.current_prompt.strip():
            raise RuntimeError(
                "No target system prompt loaded. Load a prompt file in Settings first."
            )
        if cfg.mode != "AUDIT" and not cfg.test_case.strip():
            raise RuntimeError(
                "No test case provided. Stages 2-3 need a test case to compare OLD and NEW."
            )

        # Visible hand-off context: what is actually being fed into Stage 1
        # this cycle (audit findings / loop rules included).
        print(
            f"[stage1] mode={cfg.mode} comment={len(self._active_comment)} "
            f"prompt={len(st.current_prompt)} report={len(st.eval_report)} "
            f"changelog={len(st.prev_changelog)} audit={len(st.audit_report)} "
            f"rules={len(st.rules)} length_limit={st.length_limit}"
        )

        def add_token_warning(text: str) -> None:
            # Aggregate per-stage truncation notices into one cycle warning.
            st.token_warning = (
                f"{st.token_warning}; {text}" if st.token_warning else text
            )
            self.publish({"event": "state", "data": self.snapshot()})

        # ---- Stage 1: specialist analysis + full revised prompt ----
        lang = LANG_DIRECTIVES.get(cfg.response_language, LANG_DIRECTIVES["russian"])
        s1_user = stage1_user_message(
            cfg.mode,
            self._active_comment,
            st.current_prompt,
            st.eval_report,
            st.prev_changelog,
            st.audit_report,
            st.rules,
            st.length_limit,
        )
        self._stage_messages["stage1"] = s1_user
        s1_messages = [
            {"role": "system", "content": cfg.stage1_system_prompt + lang},
            {"role": "user", "content": s1_user},
        ]
        s1 = await self._chat("improver", s1_messages, cfg.improver.sampling_params(), "stage1")
        st.stage1.content = s1.content
        st.stage1.reasoning = s1.reasoning
        st.stage1.status = "done"
        if st.stage1.truncated:
            add_token_warning(
                "Stage 1 (Improver) answer was cut off by the output token "
                "limit (finish_reason=length) — the analysis may be incomplete. "
                "Lower the reasoning effort or switch thinking off for the "
                "Improver slot (Settings -> Model slots)."
            )
        self.publish({"event": "state", "data": self.snapshot()})

        if cfg.mode == "AUDIT":
            for name in ("stage2", "plan_old", "plan_new", "stage3"):
                getattr(st, name).status = "skipped"
            # The audit produces findings, not a new prompt: keep them in
            # audit_report (fed to Stage 1 on "Continue") and leave
            # new_prompt empty so the analysis is never shown, saved or
            # downloaded as if it were a prompt.
            st.audit_report = s1.content
            st.new_prompt = ""
            st.parse_status = "audit"
            return

        # ---- Stage 2: audit & finalization ----
        # Stage 2 sees the mandatory user rules and the measured length
        # budget too (1.5.1): the Writer finalizes the prompt, so it must
        # comply with the run's constraints, not only Stage 1's.
        s2_user = stage2_user_message(
            st.current_prompt, s1.content, st.rules, st.length_limit
        )
        self._stage_messages["stage2"] = s2_user
        s2_messages = [
            {"role": "system", "content": cfg.stage2_system_prompt + lang},
            {"role": "user", "content": s2_user},
        ]
        s2 = await self._chat("writer", s2_messages, cfg.writer.sampling_params(), "stage2")
        st.stage2.content = s2.content
        st.stage2.reasoning = s2.reasoning
        st.stage2.status = "done"

        parsed = parse_stage2_output(s2.content)
        st.new_prompt = parsed.new_prompt
        st.changelog = parsed.changelog
        st.parse_status = parsed.status
        st.parse_warnings = parsed.warnings
        self.publish(
            {
                "event": "parse",
                "status": parsed.status,
                "warnings": parsed.warnings,
                "data": self.snapshot(),
            }
        )
        if st.stage2.truncated:
            # A token-truncated writer answer must never become the new
            # prompt: fail the cycle loudly instead of promoting a cut-off
            # prompt (the UI shows the warning banner with what to change).
            raise RuntimeError(
                "Stage 2 (Writer) answer was cut off by the output token "
                "limit (finish_reason=length) — the new prompt would be "
                "incomplete. Lower the reasoning effort or switch thinking "
                "off for the Writer slot (Settings -> Model slots), then run "
                "the cycle again."
            )
        if not st.new_prompt:
            raise RuntimeError(
                "Stage 2 produced an empty new prompt. Check the raw Stage 2 answer."
            )



        # ---- Test runs: OLD and NEW generator, same seed ----
        seed = parse_seed(cfg.seed)

        def gen_params() -> Dict[str, Any]:
            p = cfg.generator.sampling_params()
            if cfg.analyze_reasoning:
                if cfg.provider == "openai_compatible":
                    # llama.cpp: thinking is a chat template flag.
                    p.setdefault("chat_template_kwargs", {})["enable_thinking"] = True
                elif cfg.provider in ("deepseek", "anthropic"):
                    # Native thinking toggle (both providers: on by default).
                    p["thinking"] = "on"
                # openai: reasoning models think automatically, nothing to set
            if seed is not None:
                p["seed"] = seed
            return p

        gen_old = [
            {"role": "system", "content": st.current_prompt},
            {"role": "user", "content": cfg.test_case},
        ]
        gen_new = [
            {"role": "system", "content": st.new_prompt},
            {"role": "user", "content": cfg.test_case},
        ]
        st.plan_old.status = "running"
        st.plan_new.status = "running"
        self.publish({"event": "state", "data": self.snapshot()})
        self.publish({
            "event": "prompt_tokens", "stage": "plan_old",
            "data": {"prompt_tokens": self._est_prompt_tokens(gen_old)},
        })
        self.publish({
            "event": "prompt_tokens", "stage": "plan_new",
            "data": {"prompt_tokens": self._est_prompt_tokens(gen_new)},
        })
        try:
            async with asyncio.TaskGroup() as tg:
                t_old = tg.create_task(
                    chat_stream(
                        cfg.endpoint,
                        cfg.api_key,
                        cfg.provider,
                        cfg.generator.model,
                        gen_old,
                        gen_params(),
                        self._chunk_cb("plan_old"),
                        self.stop_event,
                    )
                )
                t_new = tg.create_task(
                    chat_stream(
                        cfg.endpoint,
                        cfg.api_key,
                        cfg.provider,
                        cfg.generator.model,
                        gen_new,
                        gen_params(),
                        self._chunk_cb("plan_new"),
                        self.stop_event,
                    )
                )
        except* StopRequested:
            raise StopRequested()
        except* LLMError as lls:
            first = lls.exceptions[0]
            raise LLMError(first.message, first.status_code, first.detail)
        except* Exception as others:  # noqa: BLE001
            raise others.exceptions[0]
        old_res = t_old.result()
        new_res = t_new.result()
        st.plan_old.content = old_res.content
        st.plan_old.reasoning = old_res.reasoning
        st.plan_old.usage = old_res.usage
        st.plan_new.content = new_res.content
        st.plan_new.reasoning = new_res.reasoning
        st.plan_new.usage = new_res.usage
        st.plan_old.status = "done"
        st.plan_new.status = "done"
        for label, res in (("OLD", old_res), ("NEW", new_res)):
            rec = st.plan_old if label == "OLD" else st.plan_new
            rec.truncated = _is_truncated(res, cfg.generator.max_tokens)
        truncated_gen = [
            label
            for label, rec in (("OLD", st.plan_old), ("NEW", st.plan_new))
            if rec.truncated
        ]
        if truncated_gen:
            add_token_warning(
                f"Generator {', '.join(truncated_gen)} run answer(s) were cut off "
                "by the output token limit — the Stage 3 comparison may be "
                "skewed. Lower the reasoning effort or switch thinking off for "
                "the Generator slot (Settings -> Model slots)."
            )
        if old_res.usage:
            self.publish({"event": "usage", "stage": "plan_old", "data": old_res.usage})
        if new_res.usage:
            self.publish({"event": "usage", "stage": "plan_new", "data": new_res.usage})
        self.publish({"event": "state", "data": self.snapshot()})

        # ---- Stage 3: evaluation ----
        s3_sys = cfg.stage3_system_prompt + lang
        if cfg.analyze_reasoning:
            s3_sys = s3_sys + REASONING_ANALYSIS_EXTENSION
        # The evaluator also sees the rules and the measured length of the
        # finalized prompt (1.5.1), so it can verify rule compliance.
        s3_user = stage3_user_message(
            cfg.test_case,
            old_res.content,
            new_res.content,
            st.changelog,
            old_res.reasoning if cfg.analyze_reasoning else None,
            new_res.reasoning if cfg.analyze_reasoning else None,
            st.rules,
            st.length_limit,
            len(st.new_prompt),
        )
        self._stage_messages["stage3"] = s3_user
        s3_messages = [
            {"role": "system", "content": s3_sys},
            {"role": "user", "content": s3_user},
        ]
        s3 = await self._chat(
            "evaluator", s3_messages, cfg.evaluator.sampling_params(), "stage3"
        )
        st.stage3.content = s3.content
        st.stage3.reasoning = s3.reasoning
        st.stage3.usage = s3.usage
        st.stage3.status = "done"
        if st.stage3.truncated:
            add_token_warning(
                "Stage 3 (Evaluator) answer was cut off by the output token "
                "limit — the report is incomplete. Lower the reasoning effort "
                "or switch thinking off for the Evaluator slot "
                "(Settings -> Model slots)."
            )
            self.publish({"event": "state", "data": self.snapshot()})

    # -- artifacts -------------------------------------------------------------

    def _save_artifacts(self) -> None:
        st = self.state
        if st.status == "running":
            return
        if st.iteration == self._saved_iteration:
            return
        if not (st.stage1.content or st.stage2.content or st.stage3.content):
            return
        directory = ITERATIONS_DIR / f"iteration_{st.iteration:03d}"
        directory.mkdir(parents=True, exist_ok=True)

        def write(name: str, text: str) -> None:
            (directory / name).write_text(text or "", encoding="utf-8")

        write("stage1_answer.md", st.stage1.content)
        write("stage1_reasoning.txt", st.stage1.reasoning)
        write("stage2_answer.md", st.stage2.content)
        write("stage2_reasoning.txt", st.stage2.reasoning)
        write("new_prompt.txt", st.new_prompt)
        write("changelog.md", st.changelog)
        write("plan_old.txt", st.plan_old.content)
        write("plan_old_reasoning.txt", st.plan_old.reasoning)
        write("plan_new.txt", st.plan_new.content)
        write("plan_new_reasoning.txt", st.plan_new.reasoning)
        write("report.md", st.stage3.content)
        write("report_reasoning.txt", st.stage3.reasoning)
        # The exact user messages the specialists received (1.5.1) — the
        # rules / length budget / audit findings are verifiable after the run.
        write("stage1_message.md", self._stage_messages.get("stage1", ""))
        write("stage2_message.md", self._stage_messages.get("stage2", ""))
        write("stage3_message.md", self._stage_messages.get("stage3", ""))
        meta = {
            "iteration": st.iteration,
            "mode": st.mode,
            "status": st.status,
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
            "provider": self.cfg.provider,
            "endpoint": self.cfg.endpoint,
            "models": {
                "improver": self.cfg.improver.model,
                "writer": self.cfg.writer.model,
                "generator": self.cfg.generator.model,
                "evaluator": self.cfg.evaluator.model,
            },
            "response_language": self.cfg.response_language,
            "seed": st.seed or "random",
            "analyze_reasoning": st.analyze_reasoning,
            "parse_status": st.parse_status,
            "target_file": st.target_file,
            "comment": self._active_comment,
            "loop": {"total": st.loop_total, "done": st.loop_done},
            "rules": st.rules,
            "length_limit": st.length_limit,
            "token_warning": st.token_warning,
            "char_counts": {
                "current_prompt": len(st.current_prompt),
                "new_prompt": len(st.new_prompt),
                "stage1": len(st.stage1.content),
                "stage2": len(st.stage2.content),
                "plan_old": len(st.plan_old.content),
                "plan_new": len(st.plan_new.content),
                "report": len(st.stage3.content),
            },
        }
        (directory / "metadata.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        self._saved_iteration = st.iteration


# -- module helpers -------------------------------------------------------------


def _is_truncated(result: Any, max_tokens: int) -> bool:
    """Detect an answer cut off by the output token limit.

    Two signals (either is enough): the server said so explicitly
    (finish_reason "length" / "max_tokens"), or the reported completion
    tokens reached the requested limit.
    """
    if result.finish_reason in ("length", "max_tokens"):
        return True
    usage = result.usage or {}
    try:
        completion = int(usage.get("completion_tokens") or 0)
        limit = int(max_tokens or 0)
    except (TypeError, ValueError):
        return False
    return limit > 0 and completion >= limit


def _unwrap_group(eg: ExceptionGroup) -> Exception:
    for exc in eg.exceptions:
        if isinstance(exc, (StopRequested, LLMError, RuntimeError)):
            return exc
    return eg.exceptions[0]


def list_history() -> List[Dict[str, Any]]:
    """Saved iterations, newest first."""
    if not ITERATIONS_DIR.exists():
        return []
    items: List[Dict[str, Any]] = []
    for entry in sorted(ITERATIONS_DIR.iterdir(), reverse=True):
        if not entry.is_dir() or not entry.name.startswith("iteration_"):
            continue
        meta: Dict[str, Any] = {}
        meta_path = entry / "metadata.json"
        if meta_path.exists():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                meta = {}
        files = sorted(p.name for p in entry.iterdir() if p.is_file())
        items.append({"name": entry.name, "files": files, "meta": meta})
    return items


def read_history_file(name: str, file_name: str) -> str:
    base = ITERATIONS_DIR / name
    path = (base / file_name).resolve()
    if not base.is_dir() or ITERATIONS_DIR.resolve() not in path.parents:
        raise ValueError("Invalid path")
    if not path.is_file():
        raise ValueError("File not found")
    return path.read_text(encoding="utf-8", errors="replace")


