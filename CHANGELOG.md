# Changelog

All notable changes to Prompt Forge. The format follows
[Keep a Changelog](https://keepachangelog.com/) and the project uses
[semantic versioning](https://semver.org/).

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
