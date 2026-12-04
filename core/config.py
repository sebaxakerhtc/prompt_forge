"""Application configuration: model slots, cycle settings.

Connection (endpoint / API key) and the built-in specialist system prompts
are NOT part of config.json — they are loaded at startup from:
  - endpoint + api_key  -> secrets.json (gitignored; editable in the UI),
      stored PER PROVIDER: {"<provider_id>": {"endpoint": ..., "api_key": ...}}
  - prompts/stage1_specialist.txt
  - prompts/stage2_auditor.txt
  - prompts/stage3_evaluator.txt
Each provider also has its own model slots (per-provider models + params)
in config.json (slots_by_provider); the flat improver/writer/generator/
evaluator keys always mirror the ACTIVE provider's block.
Environment variables PROMPT_FORGE_ENDPOINT / PROMPT_FORGE_API_KEY override
secrets.json for the active provider (used by the test scripts).
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any, Dict, Optional

from core.providers import (
    DEFAULT_PROVIDER,
    PROVIDERS,
    get_provider,
    guess_provider,
)
from core.prompts_builtin import (
    STAGE1_SYSTEM_PROMPT,
    STAGE2_SYSTEM_PROMPT,
    STAGE3_SYSTEM_PROMPT,
)

ROOT_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT_DIR / "config.json"
SECRETS_PATH = ROOT_DIR / "secrets.json"
PROMPTS_DIR = ROOT_DIR / "prompts"
ITERATIONS_DIR = ROOT_DIR / "iterations"

STAGE_PROMPT_FILES = {
    "stage1_system_prompt": "stage1_specialist.txt",
    "stage2_system_prompt": "stage2_auditor.txt",
    "stage3_system_prompt": "stage3_evaluator.txt",
}
STAGE_PROMPT_BUILTINS = {
    "stage1_system_prompt": STAGE1_SYSTEM_PROMPT,
    "stage2_system_prompt": STAGE2_SYSTEM_PROMPT,
    "stage3_system_prompt": STAGE3_SYSTEM_PROMPT,
}

MODES = ["BUG_FIX", "OPTIMIZE", "RESTRUCTURE", "AUDIT", "FULL_REVIEW"]
MODE_HINTS = {
    "BUG_FIX": "Fix a specific broken behavior reported in the user comment.",
    "OPTIMIZE": "Improve quality and reliability while keeping the structure intact.",
    "RESTRUCTURE": "Reorganization allowed, but all working behavior must be preserved.",
    "AUDIT": ("Analysis and recommendations only - Stage 1 runs, Stages 2-3 "
              "are skipped. After it finishes, switch to a change mode (e.g. "
              "OPTIMIZE) and press Continue to apply the findings."),
    "FULL_REVIEW": "Deep analysis with the most thorough revision allowed.",
}
THINKING_OPTIONS = ("default", "off", "on")
# Standard reasoning_effort values (covers OpenAI low/medium/high and
# llama.cpp xhigh). "default" means: do not send the parameter — the
# server/model chooses its own default.
EFFORT_OPTIONS = ("default", "low", "medium", "high", "xhigh", "max")
EFFORT_DEFAULT = "default"

DEFAULT_ENDPOINT = "http://127.0.0.1:9931"
DEFAULT_API_KEY = ""

SLOT_NAMES = ("improver", "writer", "generator", "evaluator")


def load_secrets(path: Path = SECRETS_PATH) -> Dict[str, Dict[str, str]]:
    """Read the per-provider connection map from the gitignored secrets.json.

    Expected format: ``{"<provider_id>": {"endpoint": ..., "api_key": ...}}``.
    The legacy single-pair format (``{"endpoint": ..., "api_key": ...}``) is
    migrated into the block of the provider guessed from the endpoint, and
    the file is rewritten in the new format (one-time).
    """
    result: Dict[str, Dict[str, str]] = {}
    legacy: Optional[Dict[str, str]] = None
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                if "endpoint" in data or "api_key" in data:
                    legacy = {
                        "endpoint": str(data.get("endpoint") or "").strip(),
                        "api_key": str(data.get("api_key") or "").strip(),
                    }
                else:
                    for pid, entry in data.items():
                        if pid in PROVIDERS and isinstance(entry, dict):
                            result[pid] = {
                                "endpoint": str(entry.get("endpoint") or "").strip(),
                                "api_key": str(entry.get("api_key") or "").strip(),
                            }
        except (json.JSONDecodeError, OSError) as e:
            print(f"[config] WARNING: could not read {path.name}: {e}")
    if legacy is not None:
        result[guess_provider(legacy["endpoint"])] = legacy
        save_secrets(result, path)  # one-time migration to the per-provider format
    return result


def save_secrets(connections: Dict[str, Dict[str, str]],
                 path: Path = SECRETS_PATH) -> None:
    """Persist the per-provider connection map to the gitignored secrets.json."""
    path.write_text(
        json.dumps(
            {
                pid: {
                    "endpoint": str(entry.get("endpoint") or ""),
                    "api_key": str(entry.get("api_key") or ""),
                }
                for pid, entry in connections.items()
                if pid in PROVIDERS
            },
            ensure_ascii=False,
            indent=2,
        ) + "\n",
        encoding="utf-8",
    )


def load_stage_prompts() -> Dict[str, str]:
    """Read the specialist system prompts from plain .txt files.

    Missing/empty files fall back to the built-in constants with a console
    warning, so the app always starts.
    """
    prompts: Dict[str, str] = {}
    for attr, filename in STAGE_PROMPT_FILES.items():
        file = PROMPTS_DIR / filename
        text = ""
        if file.exists():
            text = file.read_text(encoding="utf-8").strip()
        if not text:
            print(f"[config] WARNING: {file} is missing or empty — "
                  f"using the built-in {attr} prompt.")
            text = STAGE_PROMPT_BUILTINS[attr]
        prompts[attr] = text
    return prompts



@dataclass
class ModelSlot:
    """Connection + sampling settings for one role (improver / generator / evaluator)."""

    model: str = ""
    temperature: float = 1.0
    top_k: int = 20
    top_p: float = 0.95
    min_p: float = 0.0
    repeat_penalty: float = 1.0
    presence_penalty: float = 0.0
    max_tokens: int = 153600
    thinking: str = "on"             # default | off | on
    reasoning_effort: str = "default"  # "default" = don't send; otherwise a standard value
    chat_template_kwargs: str = "{}"   # raw JSON, merged last (user values win)

    def sampling_params(self) -> Dict[str, Any]:
        """Build the full sampling-params dict for one slot.

        Provider-neutral on purpose: it always carries every ModelSlot value,
        plus the raw ``thinking`` value ("default" / "off" / "on"). The
        per-provider request builders in core/llm_client pick and translate
        only what the selected provider accepts.
        """
        params: Dict[str, Any] = {
            "temperature": self.temperature,
            "top_k": self.top_k,
            "top_p": self.top_p,
            "min_p": self.min_p,
            "repeat_penalty": self.repeat_penalty,
            "presence_penalty": self.presence_penalty,
            "max_tokens": self.max_tokens,
            "max_completion_tokens": self.max_tokens,
            "thinking": self.thinking,
        }
        try:
            kwargs = json.loads(self.chat_template_kwargs or "{}")
            if not isinstance(kwargs, dict):
                kwargs = {}
        except json.JSONDecodeError:
            kwargs = {}
        if self.thinking == "on":
            kwargs.setdefault("enable_thinking", True)
        elif self.thinking == "off":
            kwargs.setdefault("enable_thinking", False)
        if kwargs:
            params["chat_template_kwargs"] = kwargs
        if self.reasoning_effort and self.reasoning_effort != "default":
            params["reasoning_effort"] = self.reasoning_effort
        return params


@dataclass
class Config:
    # File-managed at runtime (NOT persisted to config.json, NOT editable in the UI):
    endpoint: str = DEFAULT_ENDPOINT
    api_key: str = DEFAULT_API_KEY
    stage1_system_prompt: str = STAGE1_SYSTEM_PROMPT
    stage2_system_prompt: str = STAGE2_SYSTEM_PROMPT
    stage3_system_prompt: str = STAGE3_SYSTEM_PROMPT
    # Persisted user settings:
    provider: str = DEFAULT_PROVIDER  # LLM provider (see core/providers.py)
    # Per-provider connection (endpoint / api_key) — persisted to secrets.json,
    # never to config.json and never sent to the browser in full.
    secrets_by_provider: Dict[str, Dict[str, str]] = field(default_factory=dict)
    # Per-provider model slots — persisted to config.json (slots_by_provider);
    # the flat slots below always mirror the ACTIVE provider's block.
    slots_by_provider: Dict[str, Dict[str, ModelSlot]] = field(default_factory=dict)
    improver: ModelSlot = field(
        default_factory=lambda: ModelSlot(model="")
    )
    writer: ModelSlot = field(
        default_factory=lambda: ModelSlot(model="")
    )
    generator: ModelSlot = field(
        default_factory=lambda: ModelSlot(model="", top_k=64)
    )
    evaluator: ModelSlot = field(
        default_factory=lambda: ModelSlot(model="")
    )
    mode: str = "OPTIMIZE"
    seed: str = ""                 # empty -> random (omitted from the request)
    test_case: str = ""
    comment: str = ""
    analyze_reasoning: bool = False
    target_file: str = ""
    response_language: str = "russian"  # "russian" | "english"
    # Loop mode (1.5.0): when enabled, Run/Continue execute N full cycles
    # back-to-back (each auto-continues into the next). `rules` are the
    # standing constraints injected into EVERY specialist message
    # (Stages 1-3) of the run.
    loop_enabled: bool = False
    loop_cycles: int = 5
    rules: str = ""
    # Prompt length limit (1.5.1): when `length_limit_enabled`, the measured
    # prompt lengths and `length_limit` (chars) are injected into every
    # specialist message so the models can see the numbers (they cannot
    # count characters themselves). Works in every mode, loop on or off.
    # 0 / disabled = no limit, no section.
    length_limit_enabled: bool = False
    length_limit: int = 0

    # Never written to config.json. endpoint / api_key (and the full
    # per-provider secrets map) live in the gitignored secrets.json (editable
    # in the UI); the specialist stage prompts live in prompts/*.txt
    # (file-managed, not editable in the UI).
    EXCLUDED_FROM_CONFIG_JSON = (
        "endpoint", "api_key", "secrets_by_provider",
        "stage1_system_prompt", "stage2_system_prompt", "stage3_system_prompt",
    )
    # Never sent to the browser (to_dict keeps only editable settings + connection).
    FILE_ONLY_KEYS = (
        "stage1_system_prompt", "stage2_system_prompt", "stage3_system_prompt",
    )

    def set_provider(self, new_id: str) -> None:
        """Switch the active provider.

        Restores that provider's stored endpoint / api_key (falling back to
        the registry default URL when nothing is stored yet) and its stored
        model slots. A provider without stored slots keeps the current slot
        values, so switching never wipes settings.
        """
        if new_id not in PROVIDERS:
            return
        self.provider = new_id
        entry = self.secrets_by_provider.get(new_id) or {}
        self.endpoint = (
            str(entry.get("endpoint") or "").strip()
            or get_provider(new_id).default_url
        )
        self.api_key = str(entry.get("api_key") or "").strip()
        block = self.slots_by_provider.get(new_id)
        if block:
            for name in SLOT_NAMES:
                slot = block.get(name)
                if slot is not None:
                    setattr(self, name, ModelSlot(**asdict(slot)))

    def store_slot(self, name: str, slot: ModelSlot) -> None:
        """Persist one slot into the active provider's block (and make it active)."""
        if name not in SLOT_NAMES:
            return
        stored = ModelSlot(**asdict(slot))
        self.slots_by_provider.setdefault(self.provider, {})[name] = stored
        setattr(self, name, stored)

    def to_dict(self) -> Dict[str, Any]:
        """User settings for the browser: config values + editable endpoint/api_key.

        The specialist stage prompts are never included, and neither is the
        full per-provider secrets map (only the ACTIVE provider's endpoint /
        api_key are exposed, so other providers' keys never reach the UI).
        """
        data = asdict(self)
        for key in self.FILE_ONLY_KEYS:
            data.pop(key, None)
        data.pop("secrets_by_provider", None)
        return data

    def save(self) -> None:
        """Persist the user settings to config.json (no secrets, no prompts)."""
        data = self.to_dict()
        for key in ("endpoint", "api_key"):
            data.pop(key, None)
        CONFIG_PATH.write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    @classmethod
    def load(cls) -> "Config":
        data: Dict[str, Any] = {}
        have_config = False
        if CONFIG_PATH.exists():
            try:
                data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    raise ValueError("config.json must be an object")
                have_config = True
            except Exception:  # noqa: BLE001 - a broken config must not kill the app
                print("[config] WARNING: config.json is broken — using defaults.")
                data = {}
        # One-time migration flag (checked before data is augmented below).
        migrate = have_config and (
            "provider" not in data or "slots_by_provider" not in data
        )
        secrets = load_secrets()
        if have_config and "provider" not in data:
            # Config saved before the provider feature: infer the provider
            # from the stored endpoint (api.deepseek.com -> deepseek, ...),
            # so the flat slot values land in the right per-provider block.
            entry = next(iter(secrets.values()), None) or {}
            data["provider"] = guess_provider(str(entry.get("endpoint") or ""))
        cfg = cls.from_dict(data)
        cfg.secrets_by_provider = secrets
        cfg.set_provider(cfg.provider)
        # Env overrides (used by the test scripts): applied to the ACTIVE
        # provider and remembered in its secrets block.
        env_endpoint = os.environ.get("PROMPT_FORGE_ENDPOINT", "").strip()
        env_key = os.environ.get("PROMPT_FORGE_API_KEY")
        if env_endpoint or env_key is not None:
            entry = cfg.secrets_by_provider.setdefault(cfg.provider, {})
            if env_endpoint:
                entry["endpoint"] = env_endpoint
                cfg.endpoint = env_endpoint
            if env_key is not None:
                entry["api_key"] = env_key.strip()
                cfg.api_key = env_key.strip()
        for attr, text in load_stage_prompts().items():
            setattr(cfg, attr, text)
        if migrate:
            # Persist the new per-provider layout.
            cfg.save()
        return cfg

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Config":
        cfg = cls()
        valid_slot_fields = {f.name for f in fields(ModelSlot)}

        # 1. Provider first: flat slot values in the file belong to its block.
        if isinstance(data.get("provider"), str) and data["provider"] in PROVIDERS:
            cfg.provider = data["provider"]

        # 2. Per-provider slot blocks (1.3.0+ layout).
        blocks = data.get("slots_by_provider")
        if isinstance(blocks, dict):
            for pid, block in blocks.items():
                if pid not in PROVIDERS or not isinstance(block, dict):
                    continue
                parsed: Dict[str, ModelSlot] = {}
                for name in SLOT_NAMES:
                    slot = block.get(name)
                    if isinstance(slot, dict):
                        parsed[name] = ModelSlot(
                            **{k: v for k, v in slot.items() if k in valid_slot_fields}
                        )
                if parsed:
                    cfg.slots_by_provider[pid] = parsed

        # 3. Flat slots: always the ACTIVE provider's (the legacy pre-1.3.0
        # layout and the back-compat copy of the active block in config.json).
        for name in SLOT_NAMES:
            slot = data.get(name)
            if isinstance(slot, dict):
                cfg.slots_by_provider.setdefault(cfg.provider, {})[name] = ModelSlot(
                    **{k: v for k, v in slot.items() if k in valid_slot_fields}
                )

        # 4. Sync the active slots from the active provider's block.
        active_block = cfg.slots_by_provider.get(cfg.provider, {})
        for name in SLOT_NAMES:
            if name in active_block:
                setattr(cfg, name, active_block[name])

        # 5. Everything else.
        for key, value in data.items():
            if key in SLOT_NAMES or key in cls.EXCLUDED_FROM_CONFIG_JSON \
                    or key == "slots_by_provider":
                continue
            elif key == "response_language":
                cfg.response_language = value if value in ("russian", "english") else "russian"
            elif hasattr(cfg, key):
                setattr(cfg, key, value)

        # sanitize enums / types
        if cfg.mode not in MODES:
            cfg.mode = "OPTIMIZE"
        if cfg.loop_enabled is not None:
            cfg.loop_enabled = bool(cfg.loop_enabled)
        try:
            cfg.loop_cycles = max(1, min(50, int(cfg.loop_cycles or 5)))
        except (TypeError, ValueError):
            cfg.loop_cycles = 5
        cfg.rules = str(cfg.rules or "")
        if cfg.length_limit_enabled is not None:
            cfg.length_limit_enabled = bool(cfg.length_limit_enabled)
        try:
            cfg.length_limit = max(0, int(cfg.length_limit or 0))
        except (TypeError, ValueError):
            cfg.length_limit = 0
        if cfg.provider not in PROVIDERS:
            cfg.provider = DEFAULT_PROVIDER
            active_block = cfg.slots_by_provider.get(cfg.provider, {})
            for name in SLOT_NAMES:
                if name in active_block:
                    setattr(cfg, name, active_block[name])
        for block in cfg.slots_by_provider.values():
            for name in SLOT_NAMES:
                slot = block.get(name)
                if slot is None:
                    continue
                if slot.thinking not in THINKING_OPTIONS:
                    slot.thinking = "default"
                if not isinstance(slot.reasoning_effort, str) or not slot.reasoning_effort:
                    slot.reasoning_effort = EFFORT_DEFAULT
                # Normalize old "model" or unknown values to "default"
                if slot.reasoning_effort not in EFFORT_OPTIONS:
                    slot.reasoning_effort = EFFORT_DEFAULT
                slot.max_tokens = max(1, int(slot.max_tokens or 65536))
                slot.top_k = max(1, int(slot.top_k or 20))
        return cfg
