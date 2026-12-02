"""Async client for the local llama.cpp OpenAI-compatible server.

Key points:
- streams /v1/chat/completions and accumulates `content` and
  `reasoning_content` (thinking) separately;
- supports standard sampling params plus llama.cpp extensions
  `reasoning_effort` and `chat_template_kwargs`;
- translates transport/HTTP failures into friendly LLMError messages.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, List, Optional

import httpx

CONNECT_TIMEOUT = 10.0
READ_TIMEOUT = 900.0   # slow local CPU inference: long token gaps are normal
WRITE_TIMEOUT = 60.0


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


async def list_models(endpoint: str, api_key: str = "", timeout: float = 8.0) -> List[str]:
    """GET /v1/models — used for the server status indicator and model lists."""
    url = endpoint.rstrip("/") + "/v1/models"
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
            "Increase the router ctx-size or reduce max_tokens / prompt size."
        )
    elif status == 404:
        msg = "Model or endpoint not found (HTTP 404). Check the model name and router."
    elif status == 401:
        msg = "Unauthorized (HTTP 401). Check the API key."
    else:
        msg = f"Server error (HTTP {status})"
    return LLMError(msg, status, body[:2000])


async def chat_stream(
    endpoint: str,
    api_key: str,
    model: str,
    messages: List[Dict[str, str]],
    params: Dict[str, Any],
    on_chunk: ChunkCallback,
    stop_event: Optional[Any],
) -> ChatResult:
    """Run one streaming chat completion.

    Returns the accumulated final `content` and `reasoning` (thinking) text.
    Raises LLMError on transport/HTTP problems and StopRequested on Stop.
    """
    if not model:
        raise LLMError("Model is not set for this slot. Choose a model in Settings.")

    url = endpoint.rstrip("/") + "/v1/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    body: Dict[str, Any] = {"model": model, "messages": messages, "stream": True}
    body["stream_options"] = {"include_usage": True}
    body.update(params)

    timeout = httpx.Timeout(
        connect=CONNECT_TIMEOUT, read=READ_TIMEOUT, write=WRITE_TIMEOUT, pool=10.0
    )
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            async with client.stream("POST", url, json=body, headers=headers) as resp:
                if resp.status_code != 200:
                    raw = (await resp.aread()).decode("utf-8", errors="replace")
                    raise _describe_http_error(resp.status_code, raw)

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
                    # Usage chunk: choices is empty, usage is present
                    if "usage" in obj:
                        usage = obj["usage"]
                        continue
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

