"""YAML configuration loading, template initialization, and env overrides."""

from __future__ import annotations

import os
from importlib.resources import files
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field

from call_callback.core.paths import AppPaths


class RelayConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str = "http://127.0.0.1:18765"
    token: str = ""
    token_file: str = ""
    timeout_seconds: float = Field(default=35.0, gt=0)
    max_retries: int = Field(default=3, ge=0)
    retry_base_seconds: float = Field(default=0.5, gt=0)


class CallbackConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    default_conversation_id: str = "auto"
    max_message_chars: int = Field(default=4000, ge=100)


class AppConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    relay: RelayConfig = Field(default_factory=RelayConfig)
    callback: CallbackConfig = Field(default_factory=CallbackConfig)


def _read_template_text(filename: str) -> str:
    return files("call_callback.core").joinpath("templates", filename).read_text(encoding="utf-8")


def ensure_default_config(paths: AppPaths) -> None:
    """Create default config.yaml from package template if absent."""
    paths.ensure_dirs()
    if not paths.config_file.exists():
        paths.config_file.write_text(_read_template_text("config.example.yaml"), encoding="utf-8")


def _load_yaml_dict(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError(f"Expected YAML mapping in {path}, got {type(raw).__name__}")
    return raw


def _apply_env_overrides(data: dict[str, Any]) -> dict[str, Any]:
    merged: dict[str, Any] = {
        "relay": dict(data.get("relay") or {}) if isinstance(data.get("relay"), dict) else {},
        "callback": (
            dict(data.get("callback") or {}) if isinstance(data.get("callback"), dict) else {}
        ),
    }
    for key, value in data.items():
        if key not in {"relay", "callback"}:
            merged[key] = value

    if relay_url := os.environ.get("CALL_CALLBACK_RELAY_URL", "").strip():
        merged["relay"]["url"] = relay_url
    if relay_token := os.environ.get("CALL_CALLBACK_RELAY_TOKEN", "").strip():
        merged["relay"]["token"] = relay_token
    if relay_token_file := os.environ.get("CALL_CALLBACK_RELAY_TOKEN_FILE", "").strip():
        merged["relay"]["token_file"] = relay_token_file
    if timeout_raw := os.environ.get("CALL_CALLBACK_TIMEOUT_SECONDS", "").strip():
        merged["relay"]["timeout_seconds"] = timeout_raw
    if retries_raw := os.environ.get("CALL_CALLBACK_MAX_RETRIES", "").strip():
        merged["relay"]["max_retries"] = retries_raw
    if retry_base_raw := os.environ.get("CALL_CALLBACK_RETRY_BASE_SECONDS", "").strip():
        merged["relay"]["retry_base_seconds"] = retry_base_raw

    if conv_id := os.environ.get("CALL_CALLBACK_CONVERSATION_ID", "").strip():
        merged["callback"]["default_conversation_id"] = conv_id
    if max_chars_raw := os.environ.get("CALL_CALLBACK_MAX_MESSAGE_CHARS", "").strip():
        merged["callback"]["max_message_chars"] = max_chars_raw

    return merged


def load_config(paths: AppPaths, *, initialize_missing: bool = True) -> AppConfig:
    """Load config.yaml and apply environment overrides."""
    if initialize_missing:
        ensure_default_config(paths)
    data = _load_yaml_dict(paths.config_file)
    return AppConfig.model_validate(_apply_env_overrides(data))
