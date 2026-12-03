"""Async LLM client with explicit provider support.

Providers (see core/providers.py):
- openai_compatible — the native backend: any local OpenAI-compatible server
  (llama.cpp router), full extension parameter set;
- deepseek / openai — OpenAI chat-completions API, per-provider parameter
  subset, max_tokens clamped to the provider limit;
- anthropic — the native Messages API (/v1/messages) with its own SSE
  protocol (thinking_delta / text_delta events).

Key points:
- streams /v1/chat/completions and accumulates `content` and
  `reasoning_content` (thinking) separately;
- transport/HTTP failures are translated into friendly LLMError messages
  that carry the server's error detail.
"""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

import httpx

from core.providers import ProviderSpec, get_provider

CONNECT_TIMEOUT = 10.0
READ_TIMEOUT = 900.0   # slow local CPU inference: long token gaps are normal
WRITE_TIMEOUT = 60.0
ANTHROPIC_VERSION = "2026-10-21"


class LLMError(Exception):
    """User-friendly error from the LLM server."""

    def __init__(
        self,
        message: str,
        status_code: Optional[int] = None,
        detail: str = "",
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.detail = detail


class StopRequested(Exception):
    """Raised when the user pressed Stop during a generation."""


@dataclass
class ChatResult:
    content: str = ""
    reasoning: str = ""
    finish_reason: str = ""
    usage: Optional[Dict[str, int]] = None  # {prompt_tokens, completion_tokens, total_tokens}


# callback signature: async def on_chunk(kind: "content"|"reasoning", text: str)
ChunkCallback = Callable[[str, str], Awaitable[None]]

# fallback: some servers embed thinking into content with tags
_THINK_TAG_RE = re.compile(
    r"(?is)^\s*(?:<\|think\|>|<think>|```think)\s*(.*?)\s*(?:</think>|```)?\s*$"
)


async def list_models(
    endpoint: str,
    api_key: str = "",
    provider: str = "openai_compatible",
    timeout: float = 8.0,
) -> List[str]:
    """GET /v1/models — used for the server status indicator and model lists.

    Both API formats return the same shape ({"data": [{"id": ...}]}); only
    the auth headers differ.
    """
    spec = get_provider(provider)
    url = endpoint.rstrip("/") + "/v1/models"
    if spec.api_format == "anthropic":
        headers = {"anthropic-version": ANTHROPIC_VERSION}
        if api_key:
            headers["x-api-key"] = api_key
    else:
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.get(url, headers=headers)
    except httpx.ConnectError as exc:
        raise LLMError(
            f"Cannot connect to the LLM server at {endpoint}. Is it running?"
        ) from exc
    except httpx.TimeoutException as exc:
        raise LLMError(f"Timeout while checking {endpoint}.") from exc
    if resp.status_code != 200:
        raise LLMError(
            f"Server returned HTTP {resp.status_code}", resp.status_code, resp.text[:500]
        )
    data = resp.json()
    return [m.get("id", "") for m in data.get("data", []) if m.get("id")]


def _describe_http_error(status: int, body: str) -> LLMError:
    low = body.lower()
    if status == 413 or ("context" in low and ("overflow" in low or "exceed" in low)):
        msg = (
            "Context overflow: the request does not fit the model context. "
            "Reduce max_tokens / prompt size or use a larger-context model."
        )
    elif status == 404:
        msg = "Model or endpoint not found (HTTP 404). Check the model name and endpoint."
    elif status in (401, 403):
        msg = "Unauthorized (HTTP 401/403). Check the API key."
    elif status == 400:
        msg = "Bad request (HTTP 400): the provider rejected the request — see detail."
    else:
        msg = f"Server error (HTTP {status})"
    return LLMError(msg, status, body[:2000])


# -- request builders ----------------------------------------------------------


Request = Tuple[str, Dict[str, str], Dict[str, Any]]  # (url, headers, body)


def _clamp_max_tokens(params: Dict[str, Any], cap: Optional[int]) -> Optional[int]:
    """max_tokens from the params dict, clamped to the provider cap."""
    raw = params.get("max_tokens")
    try:
        value = int(raw) if raw is not None else 0
    except (TypeError, ValueError):
        value = 0
    if value <= 0:
        return None
    return min(value, cap) if cap else value


def _effort_value(spec: ProviderSpec, params: Dict[str, Any]) -> Optional[str]:
    """reasoning_effort if it is a value the provider accepts (else None)."""
    effort = params.get("reasoning_effort")
    if effort and effort != "default" and effort in spec.efforts:
        return str(effort)
    return None


def _build_openai_request(
    spec: ProviderSpec,
    endpoint: str,
    api_key: str,
    model: str,
    messages: List[Dict[str, str]],
    params: Dict[str, Any],
) -> Request:
    """Build a /v1/chat/completions request for an OpenAI-format provider."""
    url = endpoint.rstrip("/") + "/v1/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    body: Dict[str, Any] = {"model": model, "messages": messages, "stream": True}
    body["stream_options"] = {"include_usage": True}

    if spec.id == "openai_compatible":
        # Native backend: pass the full parameter set through (the
        # provider-neutral "thinking" key is not part of the wire format;
        # thinking is carried in chat_template_kwargs by sampling_params()).
        for key, value in params.items():
            if key != "thinking":
                body[key] = value
        return url, headers, body

    # Remote OpenAI-format providers: only the parameters they accept.
    for key in ("temperature", "top_p", "presence_penalty"):
        if key in spec.visible_fields and key in params:
            body[key] = params[key]
    max_tokens = _clamp_max_tokens(params, spec.max_output)
    if max_tokens:
        if spec.id == "openai":
            body["max_completion_tokens"] = max_tokens
        else:
            body["max_tokens"] = max_tokens

    if spec.id == "deepseek":
        # DeepSeek's native thinking toggle (thinking is on by default,
        # "default" sends nothing and leaves the model's default in place).
        thinking = params.get("thinking")
        if thinking == "on":
            body["thinking"] = {"type": "enabled"}
        elif thinking == "off":
            body["thinking"] = {"type": "disabled"}
        effort = _effort_value(spec, params)
        if effort:
            body["reasoning_effort"] = effort
        seed = params.get("seed")
        if seed is not None:
            body["seed"] = seed
    elif spec.id == "openai":
        model_low = str(model).lower()
        if model_low.startswith(("o1", "o3", "o4", "gpt-5")):
            # Reasoning models think automatically and reject temperature /
            # top_p / penalties / seed; reasoning_effort is only valid for
            # them, so it is skipped for regular models (they would 400).
            for key in ("temperature", "top_p", "presence_penalty"):
                body.pop(key, None)
            effort = _effort_value(spec, params)
            if effort:
                body["reasoning_effort"] = effort
        else:
            seed = params.get("seed")
            if seed is not None:
                body["seed"] = seed
    return url, headers, body


def _build_anthropic_request(
    spec: ProviderSpec,
    endpoint: str,
    api_key: str,
    model: str,
    messages: List[Dict[str, str]],
    params: Dict[str, Any],
) -> Request:
    """Build a native /v1/messages request for Anthropic (Claude)."""
    url = endpoint.rstrip("/") + "/v1/messages"
    headers = {
        "anthropic-version": ANTHROPIC_VERSION,
        "content-type": "application/json",
    }
    if api_key:
        headers["x-api-key"] = api_key

    # System prompts are a top-level field, not message roles.
    system_parts: List[str] = []
    chat_messages: List[Dict[str, str]] = []
    for message in messages:
        if message.get("role") == "system":
            system_parts.append(str(message.get("content") or ""))
        elif message.get("role") in ("user", "assistant"):
            chat_messages.append(
                {"role": message["role"], "content": str(message.get("content") or "")}
            )

    body: Dict[str, Any] = {
        "model": model,
        "messages": chat_messages,
        "stream": True,
    }
    if system_parts:
        body["system"] = "\n".join(system_parts)
    # max_tokens is REQUIRED by the Messages API.
    body["max_tokens"] = _clamp_max_tokens(params, spec.max_output) or spec.max_output
    for key in ("temperature", "top_p", "top_k"):
        if key in params:
            body[key] = params[key]
    temperature = body.get("temperature")
    if temperature is not None:
        body["temperature"] = min(max(float(temperature), 0.0), 1.0)
    # Thinking is on by default on current Claude models; only the explicit
    # "off" is translated into a request parameter.
    if params.get("thinking") == "off":
        body["thinking"] = {"type": "disabled"}
    effort = _effort_value(spec, params)
    if effort:
        body["output_config"] = {"effort": effort}
    return url, headers, body


def build_request(
    provider: str,
    endpoint: str,
    api_key: str,
    model: str,
    messages: List[Dict[str, str]],
    params: Dict[str, Any],
) -> Request:
    """Provider-aware request builder: (url, headers, body)."""
    spec = get_provider(provider)
    if spec.api_format == "anthropic":
        return _build_anthropic_request(spec, endpoint, api_key, model, messages, params)
    return _build_openai_request(spec, endpoint, api_key, model, messages, params)


async def chat_stream(
    endpoint: str,
    api_key: str,
    provider: str,
    model: str,
    messages: List[Dict[str, str]],
    params: Dict[str, Any],
    on_chunk: ChunkCallback,
    stop_event: Optional[Any],
) -> ChatResult:
    """Run one streaming chat completion for the selected provider.

    The request is built by the provider's builder (see build_request) and
    the response stream is parsed per API format (OpenAI-style chunks or
    Anthropic typed events). Returns the accumulated final `content` and
    `reasoning` (thinking) text. Raises LLMError on transport/HTTP problems
    and StopRequested on Stop.
    """
    if not model:
        raise LLMError("Model is not set for this slot. Choose a model in Settings.")

    spec = get_provider(provider)
    url, headers, body = build_request(
        provider, endpoint, api_key, model, messages, params
    )

    timeout = httpx.Timeout(
        connect=CONNECT_TIMEOUT, read=READ_TIMEOUT, write=WRITE_TIMEOUT, pool=10.0
    )
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            async with client.stream("POST", url, json=body, headers=headers) as resp:
                if resp.status_code != 200:
                    raw = (await resp.aread()).decode("utf-8", errors="replace")
                    raise _describe_http_error(resp.status_code, raw)

                consume = (
                    _consume_anthropic_stream
                    if spec.api_format == "anthropic"
                    else _consume_openai_stream
                )
                if stop_event is None:
                    return await consume(resp, on_chunk, stop_event)
                # Race the stream against the stop event so Stop works even
                # before the first token arrives (long prefill): the in-flight
                # HTTP request is cancelled immediately. The per-line checks
                # inside the consumers cover the mid-stream case.
                stream_task = asyncio.create_task(consume(resp, on_chunk, stop_event))
                stop_task = asyncio.create_task(stop_event.wait())
                try:
                    await asyncio.wait(
                        {stream_task, stop_task},
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    if stop_task.done() and not stream_task.done():
                        stream_task.cancel()
                        raise StopRequested()
                    return stream_task.result()
                finally:
                    stop_task.cancel()
    except httpx.ConnectError as exc:
        raise LLMError(
            f"Cannot connect to the LLM server at {endpoint}. Is it running?"
        ) from exc
    except httpx.ReadTimeout as exc:
        raise LLMError(
            "Read timeout: no tokens arrived for a long time. The server may be stuck."
        ) from exc
    except httpx.TimeoutException as exc:
        raise LLMError(f"Timeout while talking to {endpoint}.") from exc

async def _consume_openai_stream(
    resp: "httpx.Response",
    on_chunk: ChunkCallback,
    stop_event: Optional[Any],
) -> ChatResult:
    """Parse an OpenAI-format SSE stream (chat.completion.chunk data lines).

    Works for local llama.cpp routers, DeepSeek and OpenAI alike.
    """
    content_parts: List[str] = []
    reasoning_parts: List[str] = []
    finish_reason = ""
    usage: Optional[Dict[str, int]] = None
    async for line in resp.aiter_lines():
        if stop_event is not None and stop_event.is_set():
            raise StopRequested()
        line = line.strip()
        if not line or not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if payload == "[DONE]":
            break
        try:
            obj = json.loads(payload)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and obj.get("error"):
            raise LLMError(str(obj["error"]))
        # Usage arrives on the final chunk. Some providers (DeepSeek)
        # carry `"usage": null` on every chunk, so only act when the
        # value is actually present -- and do NOT skip the chunk, since
        # that same final chunk also carries finish_reason.
        if obj.get("usage"):
            usage = obj["usage"]
        choices = obj.get("choices") or []
        if not choices:
            continue
        choice = choices[0]
        if choice.get("finish_reason"):
            finish_reason = str(choice["finish_reason"])
        delta = choice.get("delta") or {}
        reasoning_piece = delta.get("reasoning_content") or ""
        content_piece = delta.get("content") or ""
        if reasoning_piece:
            reasoning_parts.append(reasoning_piece)
            await on_chunk("reasoning", reasoning_piece)
        if content_piece:
            content_parts.append(content_piece)
            await on_chunk("content", content_piece)

    content = "".join(content_parts)
    reasoning = "".join(reasoning_parts)

    # fallback for servers that do not separate reasoning_content
    if not reasoning and content:
        match = _THINK_TAG_RE.match(content)
        if match:
            reasoning = match.group(1).strip()
            content = content[match.end():].strip()

    return ChatResult(
        content=content, reasoning=reasoning,
        finish_reason=finish_reason, usage=usage,
    )


async def _consume_anthropic_stream(
    resp: "httpx.Response",
    on_chunk: ChunkCallback,
    stop_event: Optional[Any],
) -> ChatResult:
    """Parse the Anthropic Messages SSE stream (typed events).

    Events used: message_start (input tokens), content_block_delta
    (thinking_delta / text_delta pieces), message_delta (output tokens and
    stop_reason). `error` events are translated into LLMError.
    """
    content_parts: List[str] = []
    reasoning_parts: List[str] = []
    finish_reason = ""
    usage: Optional[Dict[str, int]] = None
    event_name = ""
    async for line in resp.aiter_lines():
        if stop_event is not None and stop_event.is_set():
            raise StopRequested()
        line = line.strip()
        if not line:
            continue
        if line.startswith("event:"):
            event_name = line[6:].strip()
            continue
        if not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        try:
            obj = json.loads(payload)
        except json.JSONDecodeError:
            continue
        etype = obj.get("type") or event_name
        if etype == "error":
            err = obj.get("error") or {}
            message = (
                err.get("message", str(err)) if isinstance(err, dict) else str(err)
            )
            raise LLMError(
                f"Anthropic stream error: {message}",
                detail=json.dumps(err, ensure_ascii=False)[:2000]
                if isinstance(err, dict)
                else message,
            )
        elif etype == "message_start":
            message = obj.get("message") or {}
            block_usage = message.get("usage") or {}
            usage = {
                "prompt_tokens": int(block_usage.get("input_tokens") or 0),
                "completion_tokens": 0,
            }
        elif etype == "content_block_delta":
            delta = obj.get("delta") or {}
            delta_type = delta.get("type")
            if delta_type == "thinking_delta":
                piece = delta.get("thinking") or ""
                if piece:
                    reasoning_parts.append(piece)
                    await on_chunk("reasoning", piece)
            elif delta_type == "text_delta":
                piece = delta.get("text") or ""
                if piece:
                    content_parts.append(piece)
                    await on_chunk("content", piece)
        elif etype == "message_delta":
            delta = obj.get("delta") or {}
            if delta.get("stop_reason"):
                finish_reason = str(delta["stop_reason"])
            block_usage = obj.get("usage") or {}
            if usage is not None and block_usage.get("output_tokens") is not None:
                usage["completion_tokens"] = int(block_usage["output_tokens"])
        # ping / content_block_start / content_block_stop / message_stop: idle

    if usage is not None:
        usage["total_tokens"] = (
            usage.get("prompt_tokens", 0) + usage.get("completion_tokens", 0)
        )
    return ChatResult(
        content="".join(content_parts),
        reasoning="".join(reasoning_parts),
        finish_reason=finish_reason,
        usage=usage,
    )

