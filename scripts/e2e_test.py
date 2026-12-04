"""End-to-end test: full cycle + continue against the mock router.

Self-contained: starts the mock router and the app itself (with the
PROMPT_FORGE_ENDPOINT / PROMPT_FORGE_API_KEY env overrides pointed at the
mock), runs the checks, stops both processes and restores config.json and
secrets.json.

Usage:  python scripts/e2e_test.py
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
BASE = "http://127.0.0.1:8788"
MOCK_PORT = 9932
APP_PORT = 8788
PASS = 0
FAIL = 0

ORIGINAL_CONFIG = None
ORIGINAL_SECRETS = None


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"  ok   {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name} {detail}")


def req(method: str, path: str, body: dict | None = None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    r = urllib.request.Request(
        BASE + path, data=data, method=method,
        headers={"Content-Type": "application/json"} if data else {},
    )
    try:
        with urllib.request.urlopen(r, timeout=15) as resp:
            raw = resp.read().decode("utf-8")
            try:
                return resp.status, json.loads(raw)
            except json.JSONDecodeError:
                return resp.status, raw
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8")
        try:
            return e.code, json.loads(raw)
        except Exception:
            return e.code, raw


def wait_http(url: str, timeout: float = 20.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            time.sleep(0.3)
    return False


def wait_done(timeout: float = 120.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        _, st = req("GET", "/api/state")
        if st.get("status") in ("done", "error", "stopped"):
            return st
        time.sleep(0.3)
    raise TimeoutError("cycle did not finish in time")


def run_iteration_checks(st: dict) -> None:
    check("stage1 done", st["stage1"]["status"] == "done"
          and "Diagnosis" in st["stage1"]["content"])
    check("stage1 reasoning captured",
          st["stage1"]["reasoning"].startswith("Scanning"))
    check("stage2 done", st["stage2"]["status"] == "done")
    check("parse strict ok", st["parse_status"] == "ok", st["parse_status"])
    check("new prompt parsed", "test planner V2" in st["new_prompt"],
          repr(st["new_prompt"][:80]))
    check("changelog parsed", "Clarified" in st["changelog"])
    check("plan_old done", st["plan_old"]["status"] == "done"
          and "Plan:" in st["plan_old"]["content"])
    check("plan_new done", st["plan_new"]["status"] == "done"
          and "Plan:" in st["plan_new"]["content"])
    check("generator reasoning captured",
          st["plan_old"]["reasoning"].startswith("Thinking about"))
    check("stage3 done", st["stage3"]["status"] == "done"
          and "ВЕРДИКТ" in st["stage3"]["content"])

def main() -> int:
    global ORIGINAL_CONFIG, ORIGINAL_SECRETS
    config_path = ROOT / "config.json"
    secrets_path = ROOT / "secrets.json"
    ORIGINAL_CONFIG = config_path.read_text(encoding="utf-8") \
        if config_path.exists() else ""
    ORIGINAL_SECRETS = secrets_path.read_text(encoding="utf-8") \
        if secrets_path.exists() else None

    env = dict(os.environ)
    env["PROMPT_FORGE_ENDPOINT"] = f"http://127.0.0.1:{MOCK_PORT}"
    env["PROMPT_FORGE_API_KEY"] = "test-key"

    mock = subprocess.Popen(
        [sys.executable, str(ROOT / "scripts" / "mock_router.py"), str(MOCK_PORT)],
        cwd=ROOT, env=env,
    )
    app = subprocess.Popen(
        [sys.executable, str(ROOT / "app.py"), "--port", str(APP_PORT)],
        cwd=ROOT, env=env,
    )
    try:
        if not wait_http(BASE + "/api/state"):
            print("  FAIL app did not start")
            return 1
        # Normalize the runner state: a fresh app starts idle at iteration 1,
        # and the reset also defends against a stale state if the port was
        # somehow reused. (Config is handled below: the test always sets
        # loop/length-limit fields explicitly, so the user's own config.json
        # — loop may be enabled there — cannot leak into the checks.)
        status, _ = req("POST", "/api/cycle/reset")
        check("runner state reset to a clean slate",
              status == 200, str(status))
        _, srv = req("GET", "/api/server")
        deadline = time.time() + 10
        while not srv.get("ok") and time.time() < deadline:
            time.sleep(0.5)
            _, srv = req("GET", "/api/server")
        check("mock router reachable via env override",
              srv.get("ok") and "mock-model" in srv.get("models", []),
              str(srv.get("error", "")))

        # ---- configure for the mock router ----
        # provider + endpoint + api_key are persisted per provider (the
        # openai_compatible block in secrets.json).
        payload = {
            "provider": "openai_compatible",
            "endpoint": f"http://127.0.0.1:{MOCK_PORT}",
            "api_key": "test-key",
            "mode": "OPTIMIZE",
            "seed": "7",
            "test_case": "Plan a dinner for two guests.",
            "comment": "make the output shape clearer",
            "analyze_reasoning": True,
            "response_language": "russian",
            # Explicitly off: the user's config.json may have the loop /
            # length limit enabled, and those settings must not leak into
            # the single-cycle and AUDIT checks below.
            "loop_enabled": False,
            "loop_cycles": 5,
            "rules": "",
            "length_limit_enabled": False,
            "length_limit": 0,
            "improver": {"model": "mock-model", "max_tokens": 1024},
            "writer": {"model": "mock-model", "max_tokens": 1024},
            "generator": {"model": "mock-model", "max_tokens": 512},
            "evaluator": {"model": "mock-model", "max_tokens": 1024},
        }
        status, cfg = req("POST", "/api/config", payload)
        check("config saved", status == 200
              and cfg["improver"]["model"] == "mock-model", str(status))
        check("config exposes editable endpoint/api_key",
              cfg.get("endpoint") == f"http://127.0.0.1:{MOCK_PORT}"
              and cfg.get("api_key") == "test-key",
              str({k: cfg.get(k) for k in ("endpoint", "api_key")}))
        # config.json must never contain secrets
        cfg_raw = config_path.read_text(encoding="utf-8") if config_path.exists() else ""
        cfg_obj = json.loads(cfg_raw) if cfg_raw.strip() else {}
        check("config.json has no secrets",
              "endpoint" not in cfg_obj and "api_key" not in cfg_obj
              and "secrets_by_provider" not in cfg_obj,
              str(sorted(cfg_obj)))

        # ---- per-provider credentials + slots (1.3.0) ----
        # Give the deepseek provider its own endpoint / api_key and a
        # different model slot, then switch back and forth to make sure
        # settings never leak across providers.
        status, cfg_ds = req("POST", "/api/config", {
            "provider": "deepseek",
            "endpoint": "https://api.deepseek.com",
            "api_key": "test-deepseek-key",
            "improver": {"model": "ds-model", "max_tokens": 2048},
        })
        check("provider switch accepted",
              status == 200 and cfg_ds.get("provider") == "deepseek",
              str(status))
        check("deepseek endpoint/key stored per provider",
              cfg_ds.get("endpoint") == "https://api.deepseek.com"
              and cfg_ds.get("api_key") == "test-deepseek-key")
        # Switching back must restore the openai_compatible settings untouched.
        status, cfg_back = req("POST", "/api/config",
                               {"provider": "openai_compatible"})
        check("switch back restores provider settings",
              status == 200
              and cfg_back.get("endpoint") == f"http://127.0.0.1:{MOCK_PORT}"
              and cfg_back.get("api_key") == "test-key"
              and cfg_back["improver"]["model"] == "mock-model",
              str({k: cfg_back.get(k) for k in
                   ("endpoint", "api_key", "improver")}))
        # The deepseek block is intact after switching away...
        status, cfg_ds2 = req("POST", "/api/config", {"provider": "deepseek"})
        check("deepseek slots kept after switching away",
              cfg_ds2.get("provider") == "deepseek"
              and cfg_ds2["improver"]["model"] == "ds-model"
              and cfg_ds2.get("api_key") == "test-deepseek-key")
        # ...and back to the mock provider for the rest of the test.
        status, cfg_final = req("POST", "/api/config",
                                {"provider": "openai_compatible"})
        check("back on the mock provider",
              cfg_final["improver"]["model"] == "mock-model"
              and cfg_final.get("endpoint") == f"http://127.0.0.1:{MOCK_PORT}")
        # No provider's secrets may end up in config.json after the switches.
        cfg_raw = config_path.read_text(encoding="utf-8") if config_path.exists() else ""
        cfg_obj = json.loads(cfg_raw) if cfg_raw.strip() else {}
        check("config.json still has no secrets after switches",
              "endpoint" not in cfg_obj and "api_key" not in cfg_obj
              and "secrets_by_provider" not in cfg_obj,
              str(sorted(cfg_obj)))

        status, srv = req("GET", "/api/server")
        check("model list from router",
              srv.get("ok") and set(["mock-model", "Main", "Gemma4"])
              <= set(srv.get("models", [])), str(srv.get("models", [])))

        # ---- standard reasoning_efforts (static, no router contact) ----
        status, efforts = req("GET", "/api/reasoning_efforts")
        check("standard efforts: values", status == 200
              and "default" in efforts.get("values", [])
              and "xhigh" in efforts.get("values", [])
              and efforts.get("default") == "default", str(efforts))

        # ---- pre-start validation (1.3.1): no target prompt -> 409, fail fast ----
        status, st = req("POST", "/api/cycle/start", {"action": "run"})
        check("start without target prompt rejected (409)",
              status == 409
              and "System prompt not loaded" in str(st.get("detail", "")),
              f"{status} {str(st)[:80]}")
        _, st = req("GET", "/api/state")
        check("state stays idle after rejected start",
              st.get("status") == "idle", str(st.get("status")))

        prompt_file = Path(tempfile.gettempdir()) / "pf_e2e_prompt.txt"
        prompt_file.write_text(
            "You are a test planner. Be vague.", encoding="utf-8")
        status, st = req("POST", "/api/prompt/path", {"path": str(prompt_file)})
        check("prompt loaded", "test planner" in st.get("current_prompt", ""),
              str(status))

        # ---- pre-start validation (1.3.1): empty test case -> 409 ----
        req("POST", "/api/config", {"test_case": ""})
        status, st = req("POST", "/api/cycle/start", {"action": "run"})
        check("start with empty test case rejected (409)",
              status == 409
              and "Test case is empty" in str(st.get("detail", "")),
              f"{status} {str(st)[:80]}")
        status, _ = req("POST", "/api/config",
                        {"test_case": "Plan a dinner for two guests."})
        check("test case restored", status == 200, str(status))

        # ---- iteration 1 ----
        status, st = req("POST", "/api/cycle/start", {"action": "run"})
        check("run accepted", status == 200, str(status))
        check("start response already running (Stop is immediately usable)",
              st.get("status") == "running", str(st.get("status")))
        st = wait_done()
        check("iteration 1 done", st.get("status") == "done", st.get("error", ""))
        run_iteration_checks(st)
        check("iteration is 1", st["iteration"] == 1)

        # ---- artifacts ----
        _, hist = req("GET", "/api/history")
        names = [i["name"] for i in hist["iterations"]]
        check("iteration_001 saved", "iteration_001" in names, str(names))
        item = next(i for i in hist["iterations"] if i["name"] == "iteration_001")
        expected = ["changelog.md", "metadata.json", "new_prompt.txt",
                    "plan_new.txt", "plan_old.txt", "plan_new_reasoning.txt",
                    "plan_old_reasoning.txt", "report.md", "stage1_answer.md",
                    "stage1_reasoning.txt", "stage2_answer.md",
                    "stage1_message.md", "stage2_message.md",
                    "stage3_message.md"]
        for f in expected:
            check(f"artifact {f}", f in item["files"], str(item["files"]))
        _, meta = req("GET", "/api/history/iteration_001/file/metadata.json")
        meta_obj = json.loads(meta["content"])
        check("meta seed = 7", meta_obj.get("seed") == "7")
        check("meta analyze_reasoning",
              meta_obj.get("analyze_reasoning") is True)
        check("meta models", meta_obj["models"]["generator"] == "mock-model")

        # ---- continue -> iteration 2 ----
        status, _ = req("POST", "/api/cycle/start", {"action": "continue"})
        check("continue accepted", status == 200, str(status))
        st = wait_done()
        check("iteration 2 done", st.get("status") == "done", st.get("error", ""))
        check("iteration is 2", st["iteration"] == 2)
        check("new prompt promoted to current",
              "test planner V2" in st["current_prompt"])
        check("report fed back to stage 1", "ВЕРДИКТ" in st["eval_report"])
        check("changelog fed back to stage 1",
              "Clarified" in st["prev_changelog"])
        run_iteration_checks(st)
        _, hist = req("GET", "/api/history")
        names = [i["name"] for i in hist["iterations"]]
        check("iteration_002 saved", "iteration_002" in names, str(names))

        # ---- fresh run after done: previous answers must be cleared ----
        status, st = req("POST", "/api/cycle/start", {"action": "run"})
        check("re-run accepted", status == 200, str(status))
        check("re-run starts clean (previous answers cleared)",
              st.get("status") == "running"
              and st["stage1"]["content"] == ""
              and st["stage1"]["reasoning"] == ""
              and st["new_prompt"] == "",
              str({k: st.get(k) for k in ("status", "new_prompt")}))
        st = wait_done()
        check("re-run finished", st.get("status") == "done",
              st.get("error", ""))
        run_iteration_checks(st)

        # ---- AUDIT mode + continue after audit (1.4.0) ----
        # The Stage 1 user message must carry the audit findings.
        from core.messages import stage1_user_message
        msg = stage1_user_message("OPTIMIZE", "", "P", "", "",
                                  audit_report="FINDINGS XYZ")
        check("stage1 message carries audit findings",
              "FINDINGS XYZ" in msg and "PREVIOUS AUDIT FINDINGS" in msg)
        msg_plain = stage1_user_message("OPTIMIZE", "", "P", "", "")
        check("stage1 message without audit has no findings section",
              "PREVIOUS AUDIT FINDINGS" not in msg_plain)

        status, _ = req("POST", "/api/config", {"mode": "AUDIT"})
        check("mode AUDIT saved", status == 200, str(status))
        status, st = req("POST", "/api/cycle/start", {"action": "run"})
        check("audit run accepted", status == 200, str(status))
        st = wait_done()
        check("audit done", st.get("status") == "done", st.get("error", ""))
        check("audit stage1 done", st["stage1"]["status"] == "done")
        check("audit stages 2-3 skipped",
              all(st[k]["status"] == "skipped"
                  for k in ("stage2", "plan_old", "plan_new", "stage3")),
              str({k: st[k]["status"] for k in ("stage2", "plan_old",
                                                "plan_new", "stage3")}))
        check("audit does not expose a new prompt", st.get("new_prompt") == "")
        check("audit findings kept in audit_report",
              len(st.get("audit_report", "")) > 0)
        check("audit keeps the target prompt",
              "test planner V2" in st.get("current_prompt", ""))

        # Continue while still in AUDIT mode must be rejected.
        status, st = req("POST", "/api/cycle/start", {"action": "continue"})
        check("continue after audit in AUDIT mode rejected (409)",
              status == 409 and "change mode" in str(st.get("detail", "")),
              f"{status} {str(st)[:80]}")

        # Switch to a change mode: the findings are applied, prompt untouched.
        status, _ = req("POST", "/api/config", {"mode": "OPTIMIZE"})
        check("mode OPTIMIZE restored", status == 200, str(status))
        status, st = req("POST", "/api/cycle/start", {"action": "continue"})
        check("continue after audit accepted", status == 200, str(status))
        check("continue response already carries the new mode (no stale AUDIT banner)",
              st.get("mode") == "OPTIMIZE", str(st.get("mode")))
        check("audit-continue keeps the current prompt (not the analysis)",
              "test planner V2" in st.get("current_prompt", ""),
              str(st.get("current_prompt", "")[:60]))
        st = wait_done()
        check("post-audit cycle done", st.get("status") == "done",
              st.get("error", ""))
        check("post-audit full pipeline ran",
              st["stage2"]["status"] == "done"
              and st["stage3"]["status"] == "done"
              and "test planner V2" in st["new_prompt"],
              str({k: st[k]["status"] for k in ("stage2", "stage3")}))
        check("post-audit iteration incremented", st["iteration"] == 3,
              str(st["iteration"]))

        # ---- token exhaustion (1.5.0) ----
        # The mock router truncates the answer (finish_reason "length") when
        # max_tokens <= 4.
        status, _ = req("POST", "/api/config", {"improver": {"max_tokens": 4}})
        check("improver max_tokens=4 saved", status == 200, str(status))
        status, st = req("POST", "/api/cycle/start", {"action": "run"})
        check("truncated run accepted", status == 200, str(status))
        st = wait_done()
        check("truncated stage1 flagged",
              st["stage1"].get("truncated") is True,
              str({k: st["stage1"].get(k) for k in ("status", "truncated")}))
        check("token warning mentions the limit",
              "token limit" in st.get("token_warning", ""),
              str(st.get("token_warning")))
        check("stage1 truncation does not kill the cycle",
              st.get("status") == "done", str(st.get("error", "")))
        status, _ = req("POST", "/api/config",
                        {"improver": {"max_tokens": 1024}})
        check("improver max_tokens restored", status == 200, str(status))

        # A token-truncated Stage 2 (Writer) must hard-fail the cycle
        # instead of promoting a cut-off prompt.
        status, _ = req("POST", "/api/config", {"writer": {"max_tokens": 4}})
        check("writer max_tokens=4 saved", status == 200, str(status))
        status, st = req("POST", "/api/cycle/start", {"action": "run"})
        check("truncated stage2 run accepted", status == 200, str(status))
        st = wait_done()
        check("truncated stage2 fails the cycle",
              st.get("status") == "error"
              and st["stage2"].get("truncated") is True,
              str({k: st.get(k) for k in ("status", "error")}))
        check("truncated stage2 error mentions the token limit",
              "token limit" in st.get("error", ""), str(st.get("error", "")))
        status, _ = req("POST", "/api/config", {"writer": {"max_tokens": 1024}})
        check("writer max_tokens restored", status == 200, str(status))

        # ---- loop mode (1.5.0) ----
        msg_rules = stage1_user_message("OPTIMIZE", "", "P", "", "",
                                        rules="RULE XYZ")
        check("stage1 message carries loop rules",
              "RULE XYZ" in msg_rules and "MANDATORY USER RULES" in msg_rules)
        check("stage1 message without rules has no rules section",
              "MANDATORY USER RULES" not in msg_plain)

        # ---- mandatory rules in stages 2/3 + length budget (1.5.1) ----
        from core.messages import stage2_user_message, stage3_user_message
        msg2 = stage2_user_message("CUR P", "S1 ANSWER",
                                   rules="RULE XYZ", length_limit=40000)
        check("stage2 message carries mandatory rules",
              "RULE XYZ" in msg2 and "MANDATORY USER RULES" in msg2)
        check("stage2 message carries the measured length budget",
              "LENGTH BUDGET" in msg2
              and "Current system prompt length: 5 chars" in msg2
              and "Stage 1 proposal length (candidate + analysis): "
                  "9 chars" in msg2
              and "Length limit set by the user: 40000 chars" in msg2,
              msg2)
        msg2_plain = stage2_user_message("CUR P", "S1 ANSWER")
        check("stage2 message without rules/limit is plain",
              "MANDATORY USER RULES" not in msg2_plain
              and "LENGTH BUDGET" not in msg2_plain)
        msg3 = stage3_user_message("TC", "OLD OUT", "NEW OUT", "CL",
                                   rules="RULE XYZ", length_limit=40000,
                                   new_prompt_length=1234)
        check("stage3 message carries mandatory rules + budget",
              "RULE XYZ" in msg3 and "MANDATORY USER RULES" in msg3
              and "Finalized (new) system prompt length: 1234 chars" in msg3
              and "Length limit set by the user: 40000 chars" in msg3,
              msg3)
        msg3_plain = stage3_user_message("TC", "OLD OUT", "NEW OUT", "CL")
        check("stage3 message without rules/limit is plain",
              "MANDATORY USER RULES" not in msg3_plain
              and "LENGTH BUDGET" not in msg3_plain)

        # The limit is either off or a positive number of characters.
        status, body = req("POST", "/api/config",
                           {"length_limit_enabled": True, "length_limit": 0})
        check("length limit enabled without value rejected (400)",
              status == 400, str(status))
        status, cfg = req("POST", "/api/config",
                          {"length_limit_enabled": True, "length_limit": 40000})
        check("length limit saved",
              status == 200 and cfg.get("length_limit_enabled") is True
              and cfg.get("length_limit") == 40000,
              str({k: cfg.get(k)
                   for k in ("length_limit_enabled", "length_limit")}))

        # Loop + AUDIT must be rejected up front.
        status, _ = req("POST", "/api/config",
                        {"mode": "AUDIT", "loop_enabled": True})
        _, st_before = req("GET", "/api/state")
        status, st = req("POST", "/api/cycle/start", {"action": "run"})
        check("loop in AUDIT mode rejected (409)",
              status == 409 and "AUDIT" in str(st.get("detail", "")),
              f"{status} {str(st)[:80]}")
        _, st = req("GET", "/api/state")
        check("state unchanged after rejected loop start",
              st.get("status") == st_before.get("status")
              and st.get("status") != "running",
              str(st.get("status")))

        status, cfg = req("POST", "/api/config",
                          {"mode": "OPTIMIZE", "loop_enabled": True,
                           "loop_cycles": 2, "rules": "RULE XYZ"})
        check("loop config saved",
              status == 200 and cfg.get("loop_enabled") is True
              and cfg.get("loop_cycles") == 2
              and cfg.get("rules") == "RULE XYZ",
              str({k: cfg.get(k) for k in
                   ("loop_enabled", "loop_cycles", "rules")}))

        status, st = req("POST", "/api/cycle/start", {"action": "run"})
        check("loop start accepted", status == 200, str(status))
        check("loop state initialized",
              st.get("loop_total") == 2 and st.get("loop_done") == 0
              and st.get("rules") == "RULE XYZ",
              str({k: st.get(k) for k in
                   ("loop_total", "loop_done", "rules")}))
        iter_before = st.get("iteration", 0)
        st = wait_done()
        check("loop finished", st.get("status") == "done",
              str(st.get("error", "")))
        check("loop ran all cycles and reset the counters",
              st.get("loop_done") == 2 and st.get("loop_total") == 0,
              str({k: st.get(k) for k in ("loop_total", "loop_done")}))
        check("loop advanced the iteration",
              st.get("iteration") == iter_before + 1,
              str(st.get("iteration")))
        _, hist = req("GET", "/api/history")
        names = [i["name"] for i in hist["iterations"]]
        check("loop saved per-cycle artifacts",
              f"iteration_{iter_before + 1:03d}" in names, str(names))
        _, meta = req(
            "GET",
            f"/api/history/iteration_{iter_before + 1:03d}/file/metadata.json",
        )
        meta_obj = json.loads(meta["content"])
        check("loop meta recorded",
              meta_obj.get("loop", {}).get("total") == 2
              and meta_obj.get("loop", {}).get("done") == 2
              and meta_obj.get("rules") == "RULE XYZ"
              and meta_obj.get("length_limit") == 40000,
              str({k: meta_obj.get(k)
                   for k in ("loop", "rules", "length_limit")}))
        # The saved Stage 1 user message must carry the rules + budget —
        # this is the exact text the specialist received (1.5.1).
        _, sm1 = req(
            "GET",
            f"/api/history/iteration_{iter_before + 1:03d}/file/stage1_message.md",
        )
        sm1_text = sm1.get("content", "")
        check("saved stage1 message carries rules + length budget",
              "MANDATORY USER RULES" in sm1_text
              and "RULE XYZ" in sm1_text
              and "LENGTH BUDGET" in sm1_text
              and "Length limit set by the user: 40000 chars" in sm1_text,
              sm1_text[:200])

        # ---- stop inside a loop ----
        status, cfg = req("POST", "/api/config",
                          {"loop_enabled": True, "loop_cycles": 5})
        check("loop=5 config saved",
              status == 200 and cfg.get("loop_cycles") == 5,
              str(cfg.get("loop_cycles")))
        status, st = req("POST", "/api/cycle/start", {"action": "run"})
        check("loop stop-test start accepted", status == 200, str(status))
        deadline = time.time() + 30
        saw_two = False
        while time.time() < deadline:
            _, st = req("GET", "/api/state")
            if st.get("loop_done", 0) >= 2:
                saw_two = True
                break
            time.sleep(0.1)
        check("loop reached cycle 2", saw_two, str(st.get("loop_done")))
        status, _ = req("POST", "/api/cycle/stop")
        check("stop accepted", status == 200, str(status))
        st = wait_done()
        check("loop stopped on request", st.get("status") == "stopped",
              str(st.get("status")))
        check("loop did not run further cycles", st.get("loop_done") == 2,
              str(st.get("loop_done")))
        check("stopped loop keeps the total", st.get("loop_total") == 5,
              str(st.get("loop_total")))

        status, cfg = req("POST", "/api/config",
                          {"loop_enabled": False, "rules": "",
                           "length_limit_enabled": False})
        check("loop disabled again",
              status == 200 and cfg.get("loop_enabled") is False
              and cfg.get("rules") == ""
              and cfg.get("length_limit_enabled") is False,
              str(cfg.get("loop_enabled")))
    finally:
        app.terminate()
        mock.terminate()
        try:
            app.wait(timeout=10)
        except subprocess.TimeoutExpired:
            app.kill()
        try:
            mock.wait(timeout=5)
        except subprocess.TimeoutExpired:
            mock.kill()
        # restore the user's config + secrets (the test overwrote both)
        if ORIGINAL_CONFIG is not None:
            config_path.write_text(ORIGINAL_CONFIG, encoding="utf-8")
        if ORIGINAL_SECRETS is None:
            if secrets_path.exists():
                secrets_path.unlink()
        else:
            secrets_path.write_text(ORIGINAL_SECRETS, encoding="utf-8")

    print(f"\n{PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())

