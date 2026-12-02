"""Application configuration: model slots, cycle settings.

Connection (endpoint / API key) and the built-in specialist system prompts
are NOT part of config.json — they are loaded at startup from:
  - endpoint + api_key  -> secrets.json (gitignored; editable in the UI)
  - prompts/stage1_specialist.txt
  - prompts/stage2_auditor.txt
  - prompts/stage3_evaluator.txt
Environment variables PROMPT_FORGE_ENDPOINT / PROMPT_FORGE_API_KEY override
secrets.json (used by the test scripts).
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any, Dict, Tuple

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
    "AUDIT": "Analysis and recommendations only — Stage 1 runs, Stages 2-3 are skipped.",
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


def load_secrets(path: Path = SECRETS_PATH) -> Tuple[str, str]:
    """Read (endpoint, api_key) from the gitignored secrets.json (env overrides win)."""
    endpoint, api_key = DEFAULT_ENDPOINT, DEFAULT_API_KEY
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                if data.get("endpoint"):
                    endpoint = str(data["endpoint"]).strip()
                api_key = str(data.get("api_key") or "").strip()
        except (json.JSONDecodeError, OSError) as e:
            print(f"[config] WARNING: could not read {path.name}: {e}")
    endpoint = os.environ.get("PROMPT_FORGE_ENDPOINT", "").strip() or endpoint
    env_key = os.environ.get("PROMPT_FORGE_API_KEY")
    if env_key is not None:
        api_key = env_key.strip()
    return endpoint, api_key


def save_secrets(endpoint: str, api_key: str, path: Path = SECRETS_PATH) -> None:
    """Persist (endpoint, api_key) to the gitignored secrets.json."""
    path.write_text(
        json.dumps({"endpoint": endpoint, "api_key": api_key},
                   ensure_ascii=False, indent=2) + "\n",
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
        """Build the request params accepted by the llama.cpp OpenAI API."""
        params: Dict[str, Any] = {
            "temperature": self.temperature,
            "top_k": self.top_k,
            "top_p": self.top_p,
            "min_p": self.min_p,
            "repeat_penalty": self.repeat_penalty,
            "presence_penalty": self.presence_penalty,
            "max_tokens": self.max_tokens,
            "max_completion_tokens": self.max_tokens,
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

    # Never written to config.json. endpoint / api_key live in the gitignored
    # secrets.json (editable in the UI); the specialist stage prompts live in
    # prompts/*.txt (file-managed, not editable in the UI).
    EXCLUDED_FROM_CONFIG_JSON = (
        "endpoint", "api_key",
        "stage1_system_prompt", "stage2_system_prompt", "stage3_system_prompt",
    )
    # Never sent to the browser (to_dict keeps only editable settings + connection).
    FILE_ONLY_KEYS = (
        "stage1_system_prompt", "stage2_system_prompt", "stage3_system_prompt",
    )

    def to_dict(self) -> Dict[str, Any]:
        """User settings for the browser: config values + editable endpoint/api_key.

        The specialist stage prompts are never included.
        """
        data = asdict(self)
        for key in self.FILE_ONLY_KEYS:
            data.pop(key, None)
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
        cfg = cls.from_dict({})
        endpoint, api_key = load_secrets()
        cfg.endpoint = endpoint
        cfg.api_key = api_key
        for attr, text in load_stage_prompts().items():
            setattr(cfg, attr, text)
        if CONFIG_PATH.exists():
            try:
                data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    raise ValueError("config.json must be an object")
                user = cls.from_dict(data)
                for key in ("improver", "writer", "generator", "evaluator", "mode", "seed",
                            "test_case", "comment", "analyze_reasoning", "target_file",
                            "response_language"):
                    setattr(cfg, key, getattr(user, key))
            except Exception:  # noqa: BLE001 - a broken config must not kill the app
                print("[config] WARNING: config.json is broken — using defaults.")
        return cfg

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Config":
        cfg = cls()
        slot_names = ("improver", "writer", "generator", "evaluator")
        for key, value in data.items():
            if key in slot_names:
                if isinstance(value, dict):
                    valid = {f.name for f in fields(ModelSlot)}
                    setattr(
                        cfg,
                        key,
                        ModelSlot(**{k: v for k, v in value.items() if k in valid}),
                    )
            elif key in cls.EXCLUDED_FROM_CONFIG_JSON:
                continue  # secrets / file-managed: never read from config.json
            elif key == "response_language":
                cfg.response_language = value if value in ("russian", "english") else "russian"
            elif hasattr(cfg, key):
                setattr(cfg, key, value)
        # sanitize enums / types
        if cfg.mode not in MODES:
            cfg.mode = "OPTIMIZE"
        for name in slot_names:
            slot = getattr(cfg, name)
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
