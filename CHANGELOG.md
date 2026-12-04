# Changelog

All notable changes to Prompt Forge. The format follows
[Keep a Changelog](https://keepachangelog.com/) and the project uses
[semantic versioning](https://semver.org/).

## [1.5.1] — 2026-12-04

Loop rules now reach every specialist (Stages 1–3) as mandatory task
constraints, and the models can see the measured prompt lengths via the new
optional length-limit setting.

### Added
- **Prompt length limit** (Settings → Cycle → "Limit prompt length" +
  "Limit (chars)"): when enabled (a positive value is required, otherwise the
  server rejects the config with 400), every specialist user message
  (Stages 1–3) carries a `LENGTH BUDGET (MEASURED)` section with the exact
  prompt lengths and the user limit — Stage 1 sees the current prompt length,
  Stage 2 sees the current prompt + Stage 1 proposal lengths, Stage 3 sees
  the finalized prompt length. Models cannot count characters themselves, so
  the numbers are measured and stated explicitly. Works in every mode, loop
  on or off. No truncation, no cycle stop on violation. Config fields:
  `length_limit_enabled`, `length_limit`; the effective limit is recorded in
  `metadata.json` (`length_limit`).
- **Saved specialist messages**: each iteration now also stores the exact
  user messages sent to the LLM — `stage1_message.md`, `stage2_message.md`,
  `stage3_message.md` — so the rules / length budget / audit findings the
  specialists actually received are verifiable after the run.
- The specialist system prompts (`prompts/*.txt`) document the new optional
  inputs: MANDATORY USER RULES and LENGTH BUDGET.

### Changed
- **Loop rules now reach every specialist**: the rules section (renamed
  `LOOP RULES` → `MANDATORY USER RULES (HARD CONSTRAINTS, PART OF THE TASK)`,
  reworded as generic mandatory task constraints) is injected into the Stage
  1, Stage 2 and Stage 3 user messages of every cycle. Previously only Stage
  1 saw the rules — the Writer (Stage 2), which produces the final prompt,
  finalized it without knowing about them, and the Evaluator (Stage 3) could
  not verify rule compliance.
- The Stage 1 start log line now also prints the effective `length_limit`.

### Fixed
- A finalized prompt could silently violate the user's loop rules (observed
  in a 10-cycle run: the prompt grew from ~30k to ~58k chars against a "keep
  prompt under 40k chars" rule) because the rules never reached Stage 2
  (Writer) and Stage 3 (Evaluator). All three specialists now receive the
  rules, and the length budget gives them the exact measured numbers.

e2e: +10 checks (rules + length budget in Stage 2/3 messages, plain messages
without them, 400 on limit enabled without value, limit saved, `length_limit`
in metadata, saved `stage1_message.md` carries rules + budget, three new
artifacts in the expected file list). App version bumped to `1.5.1`; UI cache
bumped to `app.js?v=9`.

## [1.5.0] — 2026-12-03

Automatic N-cycle looping with shared loop rules, visible audit-to-Stage-1
hand-off, and explicit token-limit truncation handling.

### Added
- **Loop mode** (Settings → Cycle → "Run loop automatically" + cycles 1–50):
  Run/Continue now execute N full cycles back-to-back — after each cycle the
  app auto-continues (new prompt becomes current, report + change log fed
  back into Stage 1). Config fields: `loop_enabled`, `loop_cycles`, `rules`.
- **Loop rules**: a standing-constraints field injected into the Stage 1 user
  message of EVERY cycle as a `LOOP RULES` section (size limits, bans,
  invariants). Shown only while the loop is enabled; fixed for the whole run.
- Loop UI: top-bar progress badge (`Loop 2/5`), loop controls in the Cycle
  card, and a note in the Continue dialog when the loop is on.
- **Token-limit truncation detection**: a stage is flagged `truncated` when
  the answer hits the output limit (`finish_reason: length`/`max_tokens` or
  `completion_tokens >= the slot's max_tokens`). Per-cycle `token_warning`
  aggregate drives a warning banner + toast + chip tooltips, with guidance to
  lower the reasoning effort or switch thinking off for the affected slot.
- Visible **Stage 1 context indicator**: the Stage 1 card header shows what
  extra material this cycle's message actually carries — `context: audit
  findings (N chars) + loop rules (N chars)` — so the AUDIT→Stage-1 and
  loop-rules hand-offs are confirmed in the UI; the server also logs the same
  context on every Stage 1 start.
- Per-cycle artifacts in loop mode: each loop cycle saves its own
  `iterations/iteration_NNN/` folder; `metadata.json` now records the loop
  counters (`loop.total`/`loop.done`), the `rules` text and the `token_warning`.
- e2e: mode-in-start-response check after an audit Continue; loop rules
  message checks; truncated Stage 1 (`truncated=true` + warning, cycle still
  finishes); truncated Stage 2 (hard cycle error mentioning the token limit);
  2-cycle loop (counters, iteration advance, per-cycle artifacts, meta);
  loop+AUDIT 409; Stop inside a 5-cycle loop (stops after cycle 2).

### Fixed
- **Stale AUDIT banner after Continue**: `st.mode` was still set inside the
  run task, so the `/api/cycle/start` response and the first "running"
  snapshot of a continue-after-audit still carried `mode: "AUDIT"` and the UI
  showed the AUDIT note on the new OPTIMIZE cycle. The new cycle's mode is now
  set before any snapshot is published.
- **Truncated Stage 2 as a prompt**: the Stage 2 fallback could treat a
  token-truncated writer answer as the new prompt (the sentinel lines were
  missing, so the whole cut-off text became `new_prompt`). A truncated Stage 2
  answer now fails the cycle with an explicit error instead.
- Artifacts of a cleanly finished loop cycle are no longer overwritten when
  the run is Stopped between cycles (per-iteration save guard).

### Changed
- `mock_router.py` simulates truncation: with `max_tokens <= 4` it sends the
  first content chunk only and ends the stream with
  `finish_reason: "length"` (used by the e2e truncation tests).
- App version bumped to `1.5.0`; UI cache bumped to `app.js?v=8`.

## [1.4.0] — 2026-12-03

Continue after an AUDIT: the audit now leads into a change cycle instead of
dead-ending.

### Added
- "Continue after audit": when the last cycle was an AUDIT, **Continue →**
  starts the next cycle in the selected change mode (e.g. OPTIMIZE) and feeds
  the audit findings into Stage 1 of that cycle (new "PREVIOUS AUDIT FINDINGS"
  section in the Stage 1 user message). The target prompt stays unchanged
  until you save it.
- `CycleState.audit_report` holds the findings of the last AUDIT cycle.
- UI: the Continue dialog explains the audit hand-off; the AUDIT note banner
  and the mode hint (backend `MODE_HINTS` + UI dropdown) describe how to apply
  the findings; the Stage 2 "new prompt" tab shows a placeholder after an
  audit instead of an empty pane.

### Fixed
- Continue after an AUDIT used to promote the Stage 1 analysis text to
  `current_prompt` (the audit answer was stored in `new_prompt`), destroying
  the loaded prompt for the next cycle.
- The AUDIT answer is no longer exposed as a "new prompt": `new_prompt` stays
  empty after an audit, so the analysis is not shown in Stage 2 nor enabled
  for Download / Save-to-target.
- Continuing while the mode is still AUDIT is rejected with a clear 409
  ("Continue after an audit needs a change mode…") on the backend and a
  pre-flight toast in the UI.
- e2e: new AUDIT scenario (Stages 2-3 skipped, no new prompt exposed, 409 on
  AUDIT-mode continue, change-mode continue keeps the prompt and runs the full
  pipeline) + unit checks that the Stage 1 message carries (or omits) the
  audit findings.

### Changed
- App version bumped to `1.4.0`; UI cache bumped to `app.js?v=7`.

## [1.3.1] — 2026-12-03

Explicit validation and error notification when the target system prompt is
not loaded: Start no longer appears to run while the pipeline cannot proceed.

### Added
- Pre-start validation on the backend: `CycleRunner.start()` now rejects the
  cycle **before** marking it `running` — HTTP 409 with a clear message if the
  target system prompt is not loaded, or (in non-AUDIT modes) if the test case
  is empty. The Start/Continue response is the failure itself, so the UI can
  no longer be left in a `running` state with no feedback.
- Client-side pre-flight checks: clicking Run/Continue without a loaded
  target prompt (or with an empty test case in non-AUDIT modes) shows an
  explicit toast (`System prompt not loaded — ...` / `Test case is empty —
  ...`) before any request is sent.
- SSE resync on (re)connect: `EventSource.onopen` now fetches
  `GET /api/state` and applies it, so a terminal state (`error`/`stopped`/
  `done`) published during a disconnect window is never lost — the UI can no
  longer stay stuck on a stale `running`.
- The target prompt indicator is highlighted in red (`no prompt loaded`)
  while the target system prompt is missing.
- e2e: start without a target prompt and start with an empty test case now
  expect HTTP 409 with the matching message and an `idle` state afterwards.

### Changed
- App version bumped to `1.3.1`; UI cache bumped to `app.js?v=6`.

## [1.3.0] — 2026-12-03

Per-provider credentials and model profiles, plus Stop-button and
restart-from-clean fixes.

### Added
- Per-provider connection settings: `secrets.json` now stores endpoint and
  API key **per provider**
  (`{"<provider_id>": {"endpoint": ..., "api_key": ...}}`). The legacy
  single-pair format is migrated automatically into the block of the provider
  guessed from the endpoint (one-time rewrite).
- Per-provider model slots: `config.json` gained `slots_by_provider`; the
  flat `improver`/`writer`/`generator`/`evaluator` keys remain and always
  mirror the active provider's block (back-compat). Legacy flat slots are
  migrated into the active provider's block on load.
- `Config.set_provider()` — switching the provider restores its stored
  endpoint, API key, and model slots. A provider without stored slots keeps
  the current values instead of resetting to defaults.
- `POST /api/config` accepts a `{provider: X}` switch payload and now stores
  endpoint / API key into the active provider's secrets block; the response
  carries only the active provider's connection (other providers' keys never
  reach the browser).
- Front-end: changing the Provider dropdown sends only the switch (pending
  debounced saves are cancelled), then refills the whole settings form from
  the server response and refreshes the model lists. On failure the selector
  rolls back to the server's provider.
- `secrets.example.json` updated to the per-provider format.
- e2e: provider A → B → A round-trip checks (no cross-provider leakage, no
  secrets in `config.json` after switches), `config.json`/`secrets.json`
  backup + restore around the run, "start response already `running`" and
  "re-run starts clean" checks.

### Changed
- `Config.load()` applies the `PROMPT_FORGE_ENDPOINT` / `PROMPT_FORGE_API_KEY`
  env overrides to the **active provider** and remembers them in its secrets
  block (test scripts keep working).
- The Connection card hint explains that endpoint/key are stored per provider
  in `secrets.json` and models/parameters per provider in `config.json`.
- App version bumped to `1.3.0`; UI cache bumped to `app.js?v=5`.

### Fixed
- **Stop button** was disabled for the whole Stage 1: `POST /api/cycle/start`
  returned a snapshot taken *before* the run task set `status` to `running`,
  so the browser could apply a stale snapshot over the SSE `running` event.
  The runner now sets `status = "running"` and publishes state synchronously
  in `start()` before `asyncio.create_task`, and the UI additionally forces
  the button state on Start click — Stop is immediately usable.
- **Stop during prefill**: `chat_stream` raced the stream task against the
  stop event (`asyncio.wait`), so Stop now cancels the in-flight HTTP request
  even before the first token arrives (long prefill on local models); the
  Stop toast wording was updated to match.
- **Restart after Stop/error/done appended to old output**: `start("run")`
  now calls `reset_stages()` first, so a fresh run clears stage content,
  reasoning, new prompt, change log, parse status, and the error banner
  instead of continuing the previous run's text.

## [1.2.0] — 2026-12-03

Explicit LLM provider support. `openai_compatible` (local llama.cpp) remains
the default. Note: this project was originally built for local inference —
**llama.cpp** and **DeepSeek** are the tested paths; `openai` and `anthropic`
are implemented from their API documentation and covered by request-building
unit checks, but have not been live-verified.

### Added
- `core/providers.py` — the single provider registry: `openai_compatible`,
  `deepseek`, `openai`, `anthropic`. Each entry defines the API format
  (OpenAI Chat Completions vs Anthropic Messages), the default endpoint,
  max-output cap, the slot fields visible in the UI, the allowed
  `reasoning_effort` values, endpoint hints, and provider notes.
- `GET /api/providers` endpoint — serves the registry (UI-facing subset) to
  the front-end.
- `Config.provider` (default `openai_compatible`), persisted to
  `config.json`. Legacy configs without the field are migrated automatically
  by guessing the provider from the endpoint hostname (e.g.
  `api.deepseek.com` → `deepseek`), and the result is persisted back.
- Provider-aware request builders and separate SSE stream consumers in
  `llm_client.py`:
  - OpenAI-format: thinking sent as `chat_template_kwargs`
    (`openai_compatible`) or a native parameter (`deepseek`);
    reasoning-model families (`o1/o3/o4/gpt-5…`) get sampling params that
    they reject stripped automatically.
  - Anthropic: native `/v1/messages` (system extracted into its own field,
    mandatory `max_tokens`, `thinking.type`/`thinking_budget` derived from the
    slot settings), with a typed SSE event parser
    (`message_start` / `content_block_start|delta` / `message_delta` …).
- Provider field in the Connection card with endpoint hint, auto-fill of the
  default endpoint on provider switch (only when the endpoint is empty or
  still the previous provider's default), and provider-specific notes.
- `provider` recorded in every iteration's `metadata.json`.
- `POST /api/config` now validates the provider and sanitizes
  `reasoning_effort` against the selected provider's allowed values.

### Changed
- Reasoning-effort list is per-provider: llama.cpp keeps
  `default/low/medium/high/xhigh/max`; OpenAI and Anthropic get
  `default/low/medium/high`. The slot dropdown is rebuilt on provider switch;
  stored values outside the new list fall back to `default`.
- `ModelSlot.sampling_params()` is provider-neutral; the raw `thinking`
  (`default`/`off`/`on`) setting is translated per provider instead of leaking
  unsupported values into the wire format.
- `analyze_reasoning` is provider-aware: llama.cpp enables
  `chat_template_kwargs.enable_thinking`, DeepSeek/Anthropic use native
  thinking control, OpenAI reasoning models think automatically.
- `llm_client.list_models()` sends provider-specific auth headers
  (Anthropic: `x-api-key` + `anthropic-version`, no `Bearer`).
- HTTP error mapping for 400/401/403/404/413 now includes actionable hints.
- The app is no longer "local only" in the docs: `README.md` / `README-en.md`
  gained an "LLM providers" section with a status table and a note that only
  `llama.cpp` and `DeepSeek` are tested.
- App version bumped to `1.2.0`; UI cache bumped to `app.js?v=4`.

### Removed
- The old endpoint-heuristic provider guessing from `llm_client.py` (replaced
  by the explicit registry). The static `/api/reasoning_efforts` endpoint is
  kept for backward compatibility (the e2e suite still tests it), but the
  settings UI now takes per-provider effort lists from `/api/providers`
  instead.

## [1.1.0] — 2026-12-02

First public release.

### Added
- One-shot user comment: captured when a cycle starts, cleared from the config
  immediately, and removed from the UI field after start — so it is never
  auto-sent again on "Continue".
- Editable LLM connection: the endpoint and API key are now shown and editable
  in the Connection card. They are stored only in the gitignored
  `secrets.json` (never in `config.json` or in committed files).
- Extended reasoning-effort list: `default`, `low`, `medium`, `high`, `xhigh`,
  `max`. Unsupported values are simply ignored by the router.
- `secrets.example.json` template, `LICENSE` (MIT), `.gitignore`, and a Russian
  primary `README.md` with an English `README-en.md`.

### Changed
- Reasoning effort is a fixed standard list (no per-model router probing).
  `default` omits the parameter; unsupported values are ignored server-side.
- Specialist stage prompts are file-managed (`prompts/*.txt`) and not editable
  in the UI; a missing file falls back to `core/prompts_builtin.py` with a
  console warning.
- Reasoning traces (`reasoning_content`) are separated from the answer in every
  stage and shown in collapsible "Thinking" panels; token counters are shown
  per stage and per plan.

### Removed
- `scripts/extract_builtin_prompts.py` and `scripts/update_readme.py`
  (dev-only one-shot scripts).
- `secrets.txt` (replaced by `secrets.json`).
- Hard-coded default model names — the model slots now start empty and are
  filled from the router's `/v1/models`.

### Fixed
- Graceful shutdown (Ctrl+C) completes within ~3–4 s even with the SSE event
  stream still open (`timeout_graceful_shutdown=3`).
