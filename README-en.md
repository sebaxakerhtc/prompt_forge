# Prompt Forge

[Русская версия →](README.md)

A web app for the **3-stage system-prompt improvement pipeline**. Works with
a local LLM router (llama.cpp, OpenAI-compatible API — the default profile)
and with cloud providers (DeepSeek, OpenAI, Anthropic/Claude). The author's
setup is fully offline, no cloud.

Author: **sebaxakerhtc** ([GitHub](https://github.com/sebaxakerhtc)).

## Idea

Prompt Forge takes a current system prompt, runs it through three LLM
"specialists", and returns an improved version together with a change log and
an evaluation report. In the author's setup everything runs on local models:
**Qwen3.8 27B** for the expert stages and a local model (e.g. **Gemma4**) for
generation (both selectable in the UI).

## How the pipeline works

| Stage | Role | What it does |
|-------|------|--------------|
| 1 | Specialist | diagnoses the current prompt and produces a full revised draft |
| 2 | Auditor | final audit; outputs the FINAL prompt and a CHANGE LOG, each under its own sentinel line |
| 3 | Evaluator | runs OLD vs NEW generator on the same test case (same seed) and writes a report with a verdict |

Modes: `BUG_FIX`, `OPTIMIZE`, `RESTRUCTURE`, `AUDIT` (Stage 1 only: analysis
and recommendations), `FULL_REVIEW`. After an audit finishes, switch to a
change mode (e.g. `OPTIMIZE`) and press **Continue →**: the audit findings are
fed into Stage 1 of the next cycle; the target prompt stays unchanged until
you save it.

- Reasoning traces (`reasoning_content`) are separated from the answer in every
  stage and shown in collapsible "Thinking" panels; every stage and plan has a
  token counter.
- **Continue →** starts the next iteration: the new prompt becomes current and
  the report and change log are fed back into Stage 1.
- **User comment** is one-shot: it is consumed at cycle start in Stage 1, then
  cleared from the config and the UI field so it is never auto-sent again on
  "Continue".
- **Loop** (Settings → Cycle → "Run loop automatically"): N back-to-back
  cycles — after each cycle the app continues into the next one on its own
  (the new prompt becomes current, report + change log are fed back). The
  optional **Loop rules** field is injected into the Stage 1, 2 and 3
  messages of EVERY cycle as `MANDATORY USER RULES` — hard task constraints
  (size limits, bans, invariants) that all three specialists see and must
  comply with. The loop badge in the top bar shows
  progress (`Loop 2/5`); Stop works both during a cycle and between cycles
  (a Stop between cycles finishes cleanly without starting the next one).
  Loop is not available in AUDIT mode.
- **Limit prompt length** (Settings → Cycle → "Limit prompt length" +
  "Limit (chars)"): an optional user limit in characters. When enabled, every
  specialist (Stages 1–3) receives a `LENGTH BUDGET (MEASURED)` section with
  the exact prompt lengths and the limit — the models cannot count
  characters, so the numbers are measured and stated. Works in every mode,
  loop on or off.
- **Token-limit truncation**: if an answer hits the output token limit
  (`finish_reason: length` or `completion_tokens >= max_tokens`) the stage is
  flagged "truncated" (chip tooltip + warning banner + toast). A truncated
  Stage 1 / generator run / Stage 3 report is kept with a visible warning; a
  truncated Stage 2 (Writer) answer is a hard cycle error — a cut-off prompt
  is never promoted to "new prompt". The warning tells you what to change:
  lower the reasoning effort or switch thinking off for the affected slot.
- **Reasoning effort** — the list depends on the provider. llama.cpp
  (`openai_compatible`): `default`, `low`, `medium`, `high`, `xhigh`, `max`;
  OpenAI and Anthropic: `default`, `low`, `medium`, `high`. `default` lets the
  model decide, and unsupported values are simply ignored by the router.

## LLM providers

The provider profile is chosen in the **Connection** card (**Provider** field)
and stored in `config.json`. The provider determines how the request is built,
which slot parameters are shown in the UI, and which `reasoning effort` values
are available.

Each provider has **its own** settings: the endpoint and API key are stored
per provider in `secrets.json`, and the model slots/parameters are stored per
provider in `config.json`. Switching the provider restores its saved settings;
a provider without saved slots keeps the current values (nothing is reset).

| Provider | API | Default endpoint | Status |
|----------|-----|------------------|--------|
| `openai_compatible` (default) | OpenAI Chat Completions (`/v1/chat/completions`) | `http://127.0.0.1:9931` | **tested** (llama.cpp) |
| `deepseek` | OpenAI-compatible | `https://api.deepseek.com` | **tested** |
| `openai` | OpenAI Chat Completions | `https://api.openai.com` | implemented, not live-verified |
| `anthropic` | Claude Messages API (`/v1/messages`) | `https://api.anthropic.com` | implemented, not live-verified |

> This project was originally built exclusively for local inference. The
> debugged, tested paths are **llama.cpp** (`openai_compatible`) and
> **DeepSeek**. The `openai` and `anthropic` support is written from their API
> documentation (including native thinking control and reasoning fields) and
> covered by request-building unit checks, but it was **never run against the
> live APIs** — if you hit an incompatibility, that is an expected state, not a
> bug.

Provider specifics:

- **openai_compatible / deepseek** — one OpenAI wire format; thinking is
  sent via `chat_template_kwargs` (llama.cpp) or a native parameter
  (DeepSeek `R1`).
- **openai** — `top_p`/`top_k`/`min_p` and the penalty fields are not
  supported by reasoning models (`o1`, `o3`, `o4`, `gpt-5…`) and are
  automatically not sent; thinking models reason on their own, there is no
  toggle.
- **anthropic** — uses the native `/v1/messages` (the system prompt is moved
  into a separate field, `max_tokens` is mandatory); the thinking parameters
  (`thinking.type`, `thinking_budget`) are derived from the slot settings and
  are hidden in the UI — Claude does not accept arbitrary values there.

## Installation

```powershell
git clone https://github.com/sebaxakerhtc/prompt_forge
cd prompt_forge
pip install -r requirements.txt
```

The endpoint, API key, and provider are set in the UI (the **Connection**
card) and saved **per provider**: endpoint/key in the provider's block of
`secrets.json`, the provider and the model slots in `config.json` — or create
`secrets.json` yourself (template: `secrets.example.json`):

```json
{
  "openai_compatible": {
    "endpoint": "http://127.0.0.1:9931",
    "api_key": ""
  },
  "deepseek": {
    "endpoint": "https://api.deepseek.com",
    "api_key": "your-key"
  }
}
```

`secrets.json`, `config.json` and `iterations/` are gitignored (`.gitignore`)
and are never committed.

## Quick start

```powershell
python app.py            # -> http://127.0.0.1:8787
```

1. In the **Connection** card, pick the **Provider** (default:
   `openai_compatible` — your local llama.cpp) and set the endpoint (and key,
   if needed) — they are saved to the provider's block in `secrets.json`, the
   provider and the model slots to `config.json`. Press **Refresh models**:
   the model dropdowns fill from `/v1/models` (auto-refreshed every 20 s; a
   temporarily offline router keeps the saved values).
2. Pick a model for each slot: **Improver** (Stages 1–2), **Generator** (the
   target system, OLD/NEW runs), **Evaluator** (Stage 3). The remaining
   parameters (temperature, top_k, max_tokens, thinking, reasoning effort) are
   under "Advanced parameters".
3. Load the target system prompt: by **path** (a `.txt` file) or via
   **Browse** (file upload).
4. Write a **Test case** — the same text and seed are fed to both the OLD and
   NEW prompts, so the comparison is fair.
5. **Run**. Stages stream live (the "Thinking" blocks are collapsible).
   **Continue →** starts the next iteration; **Reset** clears the pipeline
   state.

All settings are auto-saved to `config.json`. The target file is never modified
automatically — use **Save new prompt to target file** (it makes a `.bak`
backup first) or **Download new prompt**.

If the target system prompt is not loaded (or, in non-AUDIT modes, the test
case is empty), **Run**/**Continue** is blocked with an explicit error —
`System prompt not loaded — load a prompt file first` / `Test case is empty —
...` — instead of appearing to run.

## Answer language

**Response language** (Cycle card) sets the language of all LLM answers and
reports: `Русский` (default) or `English`. The app UI itself is in English.

## Configuration files

| File | What is stored |
|------|----------------|
| `secrets.json` | endpoint + api_key **per provider** (gitignored; editable in the UI) |
| `config.json` | provider, model slots **per provider**, params, mode, seed, test case, … (gitignored) |
| `prompts/stage1_specialist.txt` | Stage 1 system prompt |
| `prompts/stage2_auditor.txt` | Stage 2 system prompt |
| `prompts/stage3_evaluator.txt` | Stage 3 system prompt |

- The specialist prompts are edited directly in the `.txt` files (then restart
  the app). A missing file falls back to the built-in copy in
  `core/prompts_builtin.py` (with a console warning).
- Environment variables (used by the test scripts): `PROMPT_FORGE_ENDPOINT`,
  `PROMPT_FORGE_API_KEY` — they override the active provider's connection.

## Artifacts

Each finished cycle is saved to `iterations/iteration_NNN/` (all stage answers,
reasoning, the new prompt, the change log, OLD/NEW plans, the report, and
`metadata.json`) and listed in the history panel. The folder is gitignored.

## Tests

```powershell
python test_parsing.py           # sentinel-parser unit tests
python scripts\e2e_test.py       # full e2e with the mock router (self-contained)
python scripts\test_shutdown.py  # graceful Ctrl+C shutdown (in-process)
```

## Structure

```
app.py                  FastAPI: config/state/cycle/history APIs + SSE
secrets.json            per-provider endpoint + api_key (gitignored; see secrets.example.json)
config.json             persisted settings (gitignored)
prompts/
  stage1_specialist.txt Stage 1 system prompt
  stage2_auditor.txt    Stage 2 system prompt
  stage3_evaluator.txt  Stage 3 system prompt
core/
  config.py             dataclass config + secrets/prompt loading
  providers.py          LLM provider registry (API format, defaults, UI fields)
  llm_client.py         httpx SSE client (OpenAI + Anthropic), reasoning extraction
  messages.py           stage user-message templates (EN, universal)
  parsing.py            Stage-2 sentinel parser (strict / loose / fallback)
  pipeline.py           CycleRunner state machine + artifacts + history
  prompts_builtin.py    the built-in specialist prompts (fallback)
static/                 index.html / style.css / app.js (dark theme)
scripts/
  mock_router.py        fake llama.cpp router for e2e
  e2e_test.py           full-pipeline e2e (self-contained)
  test_shutdown.py      graceful Ctrl+C / SIGINT shutdown
iterations/iteration_NNN/  saved artifacts per cycle (gitignored)
```

## Changelog

See [CHANGELOG.md](CHANGELOG.md).

---

## Acknowledgements

- **Qwen** — for the models (Qwen3.8 27B) that handle the expert stages so well.
- **llama.cpp** — local OpenAI-compatible inference.
- **VS Code** and **Cline** — where this was built.

