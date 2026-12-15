"""Tests for config/temp-log paths, YAML config loading, and daily audit logging."""

from __future__ import annotations

import json
import tempfile
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from call_callback.core.config import load_config
from call_callback.core.logging import write_audit_log
from call_callback.core.paths import resolve_paths


def test_default_log_dir_uses_system_temp() -> None:
    paths = resolve_paths()
    expected_log_dir = (Path(tempfile.gettempdir()) / "call-callback" / "logs").resolve()
    assert paths.log_dir == expected_log_dir


def test_resolve_paths_precedence(monkeypatch, tmp_path: Path) -> None:
    env_cfg = tmp_path / "env_cfg"
    arg_cfg = tmp_path / "arg_cfg"
    env_logs = tmp_path / "env_logs"
    monkeypatch.setenv("CALL_CALLBACK_CONFIG_DIR", str(env_cfg))
    monkeypatch.setenv("CALL_CALLBACK_LOG_DIR", str(env_logs))

    assert resolve_paths().config_dir == env_cfg.resolve()
    assert resolve_paths().log_dir == env_logs.resolve()
    assert resolve_paths(config_dir=arg_cfg).config_dir == arg_cfg.resolve()


def test_load_config_initializes_template_and_env_overrides(monkeypatch, tmp_path: Path) -> None:
    paths = resolve_paths(config_dir=tmp_path / "config", log_dir=tmp_path / "logs")
    monkeypatch.setenv("CALL_CALLBACK_RELAY_URL", "http://127.0.0.1:28765")
    monkeypatch.setenv("CALL_CALLBACK_RELAY_TOKEN", "secret-token")
    monkeypatch.setenv("CALL_CALLBACK_RELAY_TOKEN_FILE", str(tmp_path / "custom-token.txt"))
    monkeypatch.setenv("CALL_CALLBACK_TIMEOUT_SECONDS", "45.5")
    monkeypatch.setenv("CALL_CALLBACK_MAX_RETRIES", "5")
    monkeypatch.setenv("CALL_CALLBACK_RETRY_BASE_SECONDS", "0.25")
    monkeypatch.setenv("CALL_CALLBACK_CONVERSATION_ID", "conv-pinned")
    monkeypatch.setenv("CALL_CALLBACK_MAX_MESSAGE_CHARS", "2000")

    cfg = load_config(paths, initialize_missing=True)

    assert paths.config_file.exists()
    assert cfg.relay.url == "http://127.0.0.1:28765"
    assert cfg.relay.token == "secret-token"
    assert cfg.relay.token_file == str(tmp_path / "custom-token.txt")
    assert cfg.relay.timeout_seconds == 45.5
    assert cfg.relay.max_retries == 5
    assert cfg.relay.retry_base_seconds == 0.25
    assert cfg.callback.default_conversation_id == "conv-pinned"
    assert cfg.callback.max_message_chars == 2000


def test_load_config_default_timeout_exceeds_sidecar_timeout(tmp_path: Path) -> None:
    paths = resolve_paths(config_dir=tmp_path / "config", log_dir=tmp_path / "logs")
    cfg = load_config(paths, initialize_missing=True)
    assert cfg.relay.timeout_seconds == 35.0


def test_load_config_rejects_unknown_keys_and_non_mapping(tmp_path: Path) -> None:
    paths = resolve_paths(config_dir=tmp_path / "config", log_dir=tmp_path / "logs")
    paths.ensure_dirs()
    paths.config_file.write_text("relay:\n  timeout_second: 20\n", encoding="utf-8")
    with pytest.raises(ValidationError):
        load_config(paths, initialize_missing=False)

    paths.config_file.write_text("- not-a-mapping\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Expected YAML mapping"):
        load_config(paths, initialize_missing=False)


def test_write_audit_log_splits_by_date_redacts_and_truncates(tmp_path: Path) -> None:
    paths = resolve_paths(config_dir=tmp_path / "config", log_dir=tmp_path / "logs")
    fixed_dt = datetime(2026, 12, 14, 9, 30, 0, tzinfo=UTC)

    log_file = write_audit_log(
        paths,
        conversation_id="conv-1",
        sender="",
        session_id="sess-99\ninjected",
        kind="result",
        delivered=False,
        attempts=2,
        message="x" * 600,
        error="Auth failed with Bearer super-secret-token and x-relay-token: tok123",
        now=fixed_dt,
    )

    assert log_file.parent == paths.log_dir
    assert log_file.name == f"call-callback-{fixed_dt.astimezone().date().isoformat()}.log"
    lines = log_file.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    record = json.loads(lines[0])
    assert record["sender"] == "servant"
    assert record["session_id"] == "sess-99 injected"
    assert record["delivered"] is False
    assert "super-secret-token" not in record["error"]
    assert "tok123" not in record["error"]
    assert "Bearer [REDACTED]" in record["error"]
    assert record["message_preview"].endswith("...")
    assert len(record["message_preview"]) <= 500
