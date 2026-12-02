# Prompt Forge

[Русская версия →](README.md)

A local web app for the **3-stage system-prompt improvement pipeline**. It
talks only to your own LLM router (llama.cpp, OpenAI-compatible API) — fully
offline, no cloud.

Author: **sebaxakerhtc** ([GitHub](https://github.com/sebaxakerhtc)).

## Idea

Prompt Forge takes a current system prompt, runs it through three LLM
"specialists", and returns an improved version together with a change log and
an evaluation report. Everything runs on local models; in the author's setup
**Qwen3.8 27B** is used for the expert stages and a local model (e.g.
**Gemma4**) for generation (both selectable in the UI).

## How the pipeline works

| Stage | Role | What it does |
|-------|------|--------------|
| 1 | Specialist | diagnoses the current prompt and produces a full revised draft |
| 2 | Auditor | final audit; outputs the FINAL prompt and a CHANGE LOG, each under its own sentinel line |
| 3 | Evaluator | runs OLD vs NEW generator on the same test case (same seed) and writes a report with a verdict |

Modes: `BUG_FIX`, `OPTIMIZE`, `RESTRUCTURE`, `AUDIT` (Stage 1 only),
`FULL_REVIEW`.

- Reasoning traces (`reasoning_content`) are separated from the answer in every
  stage and shown in collapsible "Thinking" panels; every stage and plan has a
  token counter.
- **Continue →** starts the next iteration: the new prompt becomes current and
  the report and change log are fed back into Stage 1.
- **User comment** is one-shot: it is consumed at cycle start in Stage 1, then
  cleared from the config and the UI field so it is never auto-sent again on
  "Continue".
- **Reasoning effort** is a fixed list — `default`, `low`, `medium`, `high`,
  `xhigh`, `max`; `default` lets the model decide, and unsupported values are
  simply ignored by the router.

## Installation

```powershell
git clone https://github.com/sebaxakerhtc/prompt_forge
cd prompt_forge
pip install -r requirements.txt
```

The router endpoint and API key are set in the UI (the **Connection** card) and
saved to `secrets.json` — or create that file yourself (template:
`secrets.example.json`):

```json
{
  "endpoint": "http://127.0.0.1:9931",
  "api_key": "your-key"
}
```

`secrets.json`, `config.json` and `iterations/` are gitignored (`.gitignore`)
and are never committed.

## Quick start

```powershell
python app.py            # -> http://127.0.0.1:8787
```

1. In the **Connection** card, set the endpoint (and key, if needed) — it is
   saved to `secrets.json`. Press **Refresh models**: the model dropdowns fill
   from `/v1/models` (auto-refreshed every 20 s; a temporarily offline router
   keeps the saved values).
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

## Answer language

**Response language** (Cycle card) sets the language of all LLM answers and
reports: `Русский` (default) or `English`. The app UI itself is in English.

## Configuration files

| File | What is stored |
|------|----------------|
| `secrets.json` | endpoint + api_key (gitignored; editable in the UI) |
| `config.json` | model slots, params, mode, seed, test case, … (gitignored) |
| `prompts/stage1_specialist.txt` | Stage 1 system prompt |
| `prompts/stage2_auditor.txt` | Stage 2 system prompt |
| `prompts/stage3_evaluator.txt` | Stage 3 system prompt |

- The specialist prompts are edited directly in the `.txt` files (then restart
  the app). A missing file falls back to the built-in copy in
  `core/prompts_builtin.py` (with a console warning).
- Environment variables (used by the test scripts): `PROMPT_FORGE_ENDPOINT`,
  `PROMPT_FORGE_API_KEY` — they override `secrets.json`.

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
secrets.json            endpoint + api_key (gitignored; see secrets.example.json)
config.json             persisted settings (gitignored)
prompts/
  stage1_specialist.txt Stage 1 system prompt
  stage2_auditor.txt    Stage 2 system prompt
  stage3_evaluator.txt  Stage 3 system prompt
core/
  config.py             dataclass config + secrets/prompt loading
  llm_client.py         httpx SSE client, reasoning_content extraction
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

