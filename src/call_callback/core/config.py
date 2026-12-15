"""YAML configuration loading, template initialization, and env overrides."""

from __future__ import annotations

import os
from importlib.resources import files
from pathlib import Path

import yaml
from pydantic import BaseModel, Field

from call_callback.core.paths import AppPaths


class RelayConfig(BaseModel):
    url: str = "http://127.0.0.1:18765"
    token: str = ""
    token_file: str = ""
    timeout_seconds: float = Field(default=10.0, gt=0)
    max_retries: int = Field(default=3, ge=0)
    retry_base_seconds: float = Field(default=0.5, gt=0)


class CallbackConfig(BaseModel):
    default_conversation_id: str = "auto"
    max_message_chars: int = Field(default=4000, ge=100)


class AppConfig(BaseModel):
    relay: RelayConfig = Field(default_factory=RelayConfig)
    callback: CallbackConfig = Field(default_factory=CallbackConfig)


def _read_template_text(filename: str) -> str:
    return files("call_callback.core").joinpath("templates", filename).read_text(encoding="utf-8")


def ensure_default_config(paths: AppPaths) -> None:
    """Create default config.yaml from package template if absent."""
    paths.ensure_dirs()
    if not paths.config_file.exists():
        paths.config_file.write_text(_read_template_text("config.example.yaml"), encoding="utf-8")


def _load_yaml_dict(path: Path) -> dict:
    if not path.exists():
        return {}
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError(f"Expected YAML mapping in {path}, got {type(raw).__name__}")
    return raw


def _apply_env_overrides(config: AppConfig) -> AppConfig:
    if relay_url := os.environ.get("CALL_CALLBACK_RELAY_URL", "").strip():
        config.relay.url = relay_url
    if relay_token := os.environ.get("CALL_CALLBACK_RELAY_TOKEN", "").strip():
        config.relay.token = relay_token
    if relay_token_file := os.environ.get("CALL_CALLBACK_RELAY_TOKEN_FILE", "").strip():
        config.relay.token_file = relay_token_file
    if conv_id := os.environ.get("CALL_CALLBACK_CONVERSATION_ID", "").strip():
        config.callback.default_conversation_id = conv_id
    return config


def load_config(paths: AppPaths, *, initialize_missing: bool = True) -> AppConfig:
    """Load config.yaml and apply environment overrides."""
    if initialize_missing:
        ensure_default_config(paths)
    data = _load_yaml_dict(paths.config_file)
    config = AppConfig.model_validate(data)
    return _apply_env_overrides(config)
