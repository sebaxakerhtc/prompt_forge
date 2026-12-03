"""Provider registry — the single source of truth for per-provider behavior.

Prompt Forge talks to LLM backends through four provider profiles:

- ``openai_compatible`` — the app's native backend: any OpenAI-compatible
  server (llama.cpp router and the like), full extension parameter set
  (top_k / min_p / repeat_penalty / chat_template_kwargs / xhigh efforts);
- ``deepseek``   — DeepSeek OpenAI-compatible API (thinking mode is native);
- ``openai``     — OpenAI chat completions API;
- ``anthropic``  — Anthropic (Claude) native Messages API (/v1/messages).

Each profile defines its official default base URL, the request API format,
the max-output cap used to clamp ``max_tokens``, the slot fields shown in
the UI, and the allowed ``reasoning_effort`` values. Both the request
builders in :mod:`core.llm_client` and the settings UI read this registry,
so provider behavior lives in exactly one place.

Compatibility note: Prompt Forge was developed for local llama.cpp routers.
The ``openai_compatible`` and ``deepseek`` paths are tested; ``openai`` and
``anthropic`` are implemented strictly from the official documentation but
were not verified against the live APIs.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Optional, Tuple

# Slot fields in UI order. A field listed in a provider's ``visible_fields``
# is shown in the settings UI and sent in the request; anything not listed
# is hidden and never sent for that provider.
SLOT_FIELDS = (
    "temperature",
    "top_k",
    "top_p",
    "min_p",
    "repeat_penalty",
    "presence_penalty",
    "max_tokens",
    "thinking",
    "reasoning_effort",
    "chat_template_kwargs",
)


@dataclass(frozen=True)
class ProviderSpec:
    id: str
    label: str
    default_url: str
    api_format: str            # "openai" (chat completions) | "anthropic" (messages)
    max_output: Optional[int]  # clamp for max_tokens; None = no hard cap
    visible_fields: Tuple[str, ...]
    efforts: Tuple[str, ...]   # allowed reasoning_effort values (with "default")
    hints: Dict[str, str] = field(default_factory=dict)  # per-field UI hints
    notes: str = ""            # extra UI note about the provider

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "default_url": self.default_url,
            "api_format": self.api_format,
            "max_output": self.max_output,
            "visible_fields": list(self.visible_fields),
            "efforts": list(self.efforts),
            "hints": dict(self.hints),
            "notes": self.notes,
        }


PROVIDERS: Dict[str, ProviderSpec] = {
    "openai_compatible": ProviderSpec(
        id="openai_compatible",
        label="OpenAI-compatible (llama.cpp)",
        default_url="http://127.0.0.1:9931",
        api_format="openai",
        max_output=None,
        visible_fields=SLOT_FIELDS,
        efforts=("default", "low", "medium", "high", "xhigh", "max"),
        hints={},
        notes="Native backend: the full llama.cpp parameter set is used. "
              "Any OpenAI-compatible server works.",
    ),
    "deepseek": ProviderSpec(
        id="deepseek",
        label="DeepSeek",
        default_url="https://api.deepseek.com",
        api_format="openai",
        max_output=393216,  # 384K max output (deepseek-flash / deepseek-v4-pro)
        visible_fields=(
            "temperature", "top_p", "max_tokens", "thinking", "reasoning_effort",
        ),
        efforts=("default", "low", "medium", "high", "xhigh", "max"),
        hints={
            "temperature": "ignored by DeepSeek while thinking is on",
            "top_p": "flash: 0.95-1.0 in thinking mode; v4-pro: ignored in thinking mode",
            "max_tokens": "max 384K (values above are clamped)",
            "thinking": "on by default on DeepSeek models (default effort: high)",
        },
        notes="Thinking mode is on by default; top_k / min_p / repeat_penalty / "
              "presence_penalty / chat_template_kwargs are not supported.",
    ),
    "openai": ProviderSpec(
        id="openai",
        label="OpenAI",
        default_url="https://api.openai.com",
        api_format="openai",
        max_output=None,  # depends on the model; the API reports the real limit
        visible_fields=(
            "temperature", "top_p", "presence_penalty", "max_tokens",
            "reasoning_effort",
        ),
        efforts=("default", "low", "medium", "high"),
        hints={
            "max_tokens": "sent as max_completion_tokens; the limit depends on the model",
            "reasoning_effort": "only sent for reasoning models (o-series, gpt-5)",
        },
        notes="Reasoning models think automatically — there is no thinking "
              "toggle. top_k / min_p / repeat_penalty / chat_template_kwargs "
              "are not supported.",
    ),
    "anthropic": ProviderSpec(
        id="anthropic",
        label="Anthropic (Claude)",
        default_url="https://api.anthropic.com",
        api_format="anthropic",
        max_output=64000,
        visible_fields=(
            "temperature", "top_k", "top_p", "max_tokens", "thinking",
            "reasoning_effort",
        ),
        efforts=("default", "low", "medium", "high"),
        hints={
            "max_tokens": "required by the API; max 64K (values above are clamped)",
            "thinking": "on by default on current Claude models; "
                        "off sends thinking: {type: disabled}",
            "reasoning_effort": "sent as output_config.effort",
        },
        notes="Uses the native /v1/messages API. min_p / repeat_penalty / "
              "presence_penalty / chat_template_kwargs are not supported.",
    ),
}

DEFAULT_PROVIDER = "openai_compatible"


def get_provider(provider_id: Optional[str]) -> ProviderSpec:
    """Provider by id; unknown/empty ids fall back to openai_compatible."""
    return PROVIDERS.get(provider_id or "", PROVIDERS[DEFAULT_PROVIDER])


def guess_provider(endpoint: str) -> str:
    """Infer the provider from an endpoint URL (migration of pre-provider
    configs that had no explicit provider)."""
    host = (endpoint or "").lower()
    if "deepseek.com" in host:
        return "deepseek"
    if "anthropic.com" in host:
        return "anthropic"
    if "openai.com" in host:
        return "openai"
    return DEFAULT_PROVIDER
