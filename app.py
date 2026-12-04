"""Prompt Forge — web app for the 3-stage system-prompt improvement
pipeline (OpenAI-compatible routers, DeepSeek, OpenAI, Anthropic).

Run:  python app.py  [or]  python app.py --port 8787

The LLM endpoint / API key come from secrets.json per provider (editable in
the UI; env override: PROMPT_FORGE_ENDPOINT / PROMPT_FORGE_API_KEY); the
provider profile (default: openai_compatible) and the per-provider model
slots come from config.json; the specialist system prompts come from
prompts/*.txt (not editable through the UI).
"""

from __future__ import annotations

import argparse
import asyncio
import json
from dataclasses import fields
from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from core.config import (
    CONFIG_PATH,
    EFFORT_DEFAULT,
    EFFORT_OPTIONS,
    MODES,
    MODE_HINTS,
    THINKING_OPTIONS,
    Config,
    ModelSlot,
    save_secrets,
)
from core.llm_client import LLMError, list_models
from core.pipeline import CycleRunner, list_history, read_history_file
from core.providers import DEFAULT_PROVIDER, PROVIDERS, get_provider

ROOT = Path(__file__).resolve().parent
STATIC_DIR = ROOT / "static"

cfg = Config.load()
runner = CycleRunner(cfg)

app = FastAPI(title="Prompt Forge", version="1.5.1")


# -- pages --------------------------------------------------------------------


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


# -- config -------------------------------------------------------------------


def _sanitize_slot(value: Dict[str, Any], provider: str) -> Dict[str, Any]:
    spec = get_provider(provider)
    valid = {f.name for f in fields(ModelSlot)}
    data = {k: v for k, v in value.items() if k in valid}
    if "thinking" in data and data["thinking"] not in THINKING_OPTIONS:
        data["thinking"] = "default"
    if "reasoning_effort" in data:
        effort = str(data["reasoning_effort"]).strip()
        # Normalize: "model" (legacy), empty, or a value the selected
        # provider does not accept -> "default" (omitted from the request).
        if effort not in spec.efforts:
            effort = EFFORT_DEFAULT
        data["reasoning_effort"] = effort
    for num_field in (
        "temperature", "top_p", "min_p", "repeat_penalty", "presence_penalty",
    ):
        if num_field in data:
            data[num_field] = float(data[num_field])
    for int_field in ("top_k", "max_tokens"):
        if int_field in data:
            data[int_field] = max(1, int(data[int_field]))
    return data


@app.get("/api/config")
async def get_config() -> Dict[str, Any]:
    return cfg.to_dict()


@app.post("/api/config")
async def post_config(request: Request) -> Dict[str, Any]:
    data = await request.json()
    if not isinstance(data, dict):
        raise HTTPException(400, "Expected a JSON object")
    if "mode" in data and data["mode"] not in MODES:
        raise HTTPException(400, f"Invalid mode: {data['mode']}")
    if "mode" in data:
        cfg.mode = data["mode"]
    if "provider" in data:
        new_provider = str(data["provider"]).strip()
        if new_provider not in PROVIDERS:
            raise HTTPException(400, f"Invalid provider: {new_provider}")
        if new_provider != cfg.provider:
            # Switching the provider restores its stored endpoint, API key
            # and model slots (per-provider settings).
            cfg.set_provider(new_provider)
    for key in ("seed", "test_case", "comment", "target_file"):
        if key in data:
            setattr(cfg, key, str(data[key]))
    if "analyze_reasoning" in data:
        cfg.analyze_reasoning = bool(data["analyze_reasoning"])
    if "loop_enabled" in data:
        cfg.loop_enabled = bool(data["loop_enabled"])
    if "loop_cycles" in data:
        try:
            cfg.loop_cycles = max(1, min(50, int(data["loop_cycles"])))
        except (TypeError, ValueError):
            cfg.loop_cycles = 5
    if "rules" in data:
        cfg.rules = str(data["rules"])
    if "length_limit_enabled" in data:
        cfg.length_limit_enabled = bool(data["length_limit_enabled"])
    if "length_limit" in data:
        try:
            cfg.length_limit = max(0, int(data["length_limit"] or 0))
        except (TypeError, ValueError):
            cfg.length_limit = 0
    # The limit is either off or a positive number of characters.
    if cfg.length_limit_enabled and cfg.length_limit <= 0:
        raise HTTPException(
            400,
            "Length limit is enabled but no limit value is set — enter a "
            "positive number of characters (or uncheck 'Limit prompt length').",
        )
    for key in ("improver", "writer", "generator", "evaluator"):
        if isinstance(data.get(key), dict):
            merged = {**getattr(cfg, key).__dict__,
                      **_sanitize_slot(data[key], cfg.provider)}
            cfg.store_slot(key, ModelSlot(**merged))
    if "response_language" in data:
        cfg.response_language = data["response_language"] if data["response_language"] in ("russian", "english") else "russian"
    # endpoint / api_key belong to the ACTIVE provider and persist to the
    # gitignored secrets.json (never to config.json). Stage prompts stay
    # file-managed.
    if "endpoint" in data or "api_key" in data:
        entry = cfg.secrets_by_provider.setdefault(cfg.provider, {})
        if "endpoint" in data:
            entry["endpoint"] = str(data["endpoint"]).strip()
        if "api_key" in data:
            entry["api_key"] = str(data["api_key"]).strip()
        cfg.endpoint = entry.get("endpoint", "").strip() or get_provider(cfg.provider).default_url
        cfg.api_key = entry.get("api_key", "").strip()
        save_secrets(cfg.secrets_by_provider)
    cfg.save()
    return cfg.to_dict()


# -- server status ------------------------------------------------------------


@app.get("/api/providers")
async def providers_list() -> Dict[str, Any]:
    """The provider registry (for the settings UI)."""
    return {
        "default": DEFAULT_PROVIDER,
        "current": cfg.provider,
        "providers": [PROVIDERS[p].to_dict() for p in PROVIDERS],
    }


@app.get("/api/server")
async def server_status() -> Dict[str, Any]:
    try:
        models = await list_models(cfg.endpoint, cfg.api_key, cfg.provider)
        return {"ok": True, "endpoint": cfg.endpoint, "models": models,
                "error": ""}
    except LLMError as exc:
        return {"ok": False, "endpoint": cfg.endpoint, "models": [],
                "error": exc.message}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "endpoint": cfg.endpoint, "models": [],
                "error": str(exc)}


@app.get("/api/reasoning_efforts")
async def reasoning_efforts() -> Dict[str, Any]:
    """Standard reasoning_effort values.

    No model parameter, no router contact. The values are a fixed standard
    list (OpenAI low/medium/high + llama.cpp xhigh). "default" means the
    server/model chooses its own default.
    """
    return {"values": list(EFFORT_OPTIONS), "default": EFFORT_DEFAULT}


# -- target prompt ------------------------------------------------------------


@app.post("/api/prompt/path")
async def load_prompt_by_path(request: Request) -> Dict[str, Any]:
    data = await request.json()
    raw = str((data or {}).get("path", "")).strip()
    if not raw:
        raise HTTPException(400, "Path is empty")
    path = Path(raw).expanduser()
    if not path.is_file():
        raise HTTPException(400, f"File not found: {path}")
    try:
        content = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        content = path.read_text(encoding="cp1252", errors="replace")
    if not content.strip():
        raise HTTPException(400, "File is empty")
    runner.set_target(content, path.name, str(path))
    return runner.snapshot()


@app.post("/api/prompt/content")
async def load_prompt_content(request: Request) -> Dict[str, Any]:
    data = await request.json() or {}
    content = str(data.get("content", ""))
    name = str(data.get("name", "prompt.txt"))
    if not content.strip():
        raise HTTPException(400, "Prompt content is empty")
    runner.set_target(content, name, "")
    return runner.snapshot()


@app.post("/api/prompt/save_new")
async def save_new_prompt() -> Dict[str, Any]:
    """Write the NEW prompt over the target file (with a .bak backup)."""
    st = runner.state
    if not st.new_prompt:
        raise HTTPException(400, "No new prompt yet")
    if not st.target_file:
        raise HTTPException(
            400, "Target file path is unknown — use Download instead."
        )
    target = Path(st.target_file).expanduser()
    if not target.is_file():
        raise HTTPException(400, f"Target file no longer exists: {target}")
    backup = target.with_name(target.name + ".bak")
    if not backup.exists():
        backup.write_text(target.read_text(encoding="utf-8"), encoding="utf-8")
    target.write_text(st.new_prompt, encoding="utf-8")
    st.current_prompt = st.new_prompt
    return {"saved_to": str(target), "backup": str(backup)}


# -- pipeline state / control ---------------------------------------------------


@app.get("/api/state")
async def get_state() -> Dict[str, Any]:
    return runner.snapshot()


@app.post("/api/cycle/start")
async def start_cycle(request: Request) -> Dict[str, Any]:
    data = await request.json() or {}
    action = str(data.get("action", "run"))
    if action not in ("run", "continue"):
        raise HTTPException(400, "action must be 'run' or 'continue'")
    try:
        runner.start(action)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc))
    return runner.snapshot()


@app.post("/api/cycle/stop")
async def stop_cycle() -> Dict[str, Any]:
    runner.request_stop()
    return {"ok": True}


@app.post("/api/cycle/reset")
async def reset_cycle() -> Dict[str, Any]:
    if runner.state.status == "running":
        raise HTTPException(409, "Stop the running cycle first.")
    cfg.comment = ""
    cfg.save()
    runner.reset()
    return runner.snapshot()


# -- live events (SSE) -----------------------------------------------------------
#
# Implemented as a raw ASGI app (not StreamingResponse): starlette's
# StreamingResponse spawns an extra disconnect-listener task that survives
# a forced shutdown and produces scary "CancelledError" tracebacks on
# Ctrl+C, while uvicorn waits forever for the always-open SSE connection
# unless timeout_graceful_shutdown is set. A raw ASGI loop interleaves
# queue.get() and receive() in a single task and exits silently on both
# client disconnect and server shutdown.


class EventsEndpoint:
    """Server-Sent Events endpoint for runner events (one queue per client)."""

    def __init__(self, runner: CycleRunner) -> None:
        self.runner = runner

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            return
        queue = self.runner.subscribe()
        get_task: Optional[asyncio.Task] = None
        recv_task: Optional[asyncio.Task] = None
        try:
            await send({
                "type": "http.response.start",
                "status": 200,
                "headers": [
                    (b"content-type", b"text/event-stream; charset=utf-8"),
                    (b"cache-control", b"no-cache"),
                    (b"x-accel-buffering", b"no"),
                    (b"connection", b"keep-alive"),
                ],
            })
            await send({
                "type": "http.response.body",
                "body": b": connected\n\n",
                "more_body": True,
            })
            get_task = asyncio.create_task(queue.get())
            recv_task = asyncio.create_task(receive())
            while True:
                done, _ = await asyncio.wait(
                    {get_task, recv_task}, return_when=asyncio.FIRST_COMPLETED
                )
                if get_task in done:
                    event = get_task.result()
                    body = (
                        "data: " + json.dumps(event, ensure_ascii=False) + "\n\n"
                    ).encode("utf-8")
                    await send({
                        "type": "http.response.body",
                        "body": body,
                        "more_body": True,
                    })
                    get_task = asyncio.create_task(queue.get())
                if recv_task in done:
                    message = recv_task.result()
                    if message.get("type") == "http.disconnect":
                        break
                    # No other message type is expected on an established
                    # request — re-arm and keep waiting.
                    recv_task = asyncio.create_task(receive())
        except asyncio.CancelledError:
            # Server shutdown: finish silently (no ASGI error noise).
            pass
        finally:
            for task in (get_task, recv_task):
                if task is not None and not task.done():
                    task.cancel()
            self.runner.unsubscribe(queue)


app.mount("/api/events", EventsEndpoint(runner))


# -- iteration history -------------------------------------------------------------


@app.get("/api/history")
async def history() -> Dict[str, Any]:
    return {"iterations": list_history()}


@app.get("/api/history/{name}/file/{file_name}")
async def history_file(name: str, file_name: str) -> Dict[str, Any]:
    try:
        return {"name": file_name, "content": read_history_file(name, file_name)}
    except ValueError:
        raise HTTPException(400, "File not found")


# -- static -----------------------------------------------------------------------

app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


def main() -> None:
    parser = argparse.ArgumentParser(description="Prompt Forge")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8787)
    args = parser.parse_args()
    import uvicorn

    print(f"Prompt Forge: http://{args.host}:{args.port}")
    print(f"Config: {CONFIG_PATH}")
    print(f"LLM endpoint: {cfg.endpoint} (secrets.json)")
    # Graceful shutdown: after the first Ctrl+C the server stops accepting
    # connections and force-closes the always-open SSE stream after 3 s
    # instead of waiting for it forever.
    uvicorn.run(
        app, host=args.host, port=args.port, log_level="warning",
        timeout_graceful_shutdown=3,
    )


if __name__ == "__main__":
    main()
