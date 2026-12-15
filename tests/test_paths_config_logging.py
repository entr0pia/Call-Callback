"""Tests for config/temp-log paths, YAML config loading, and daily audit logging."""

from __future__ import annotations

import json
import tempfile
from datetime import UTC, datetime
from pathlib import Path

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
    monkeypatch.setenv("CALL_CALLBACK_CONFIG_DIR", str(env_cfg))

    assert resolve_paths().config_dir == env_cfg.resolve()
    assert resolve_paths(config_dir=arg_cfg).config_dir == arg_cfg.resolve()


def test_load_config_initializes_template_and_env_overrides(monkeypatch, tmp_path: Path) -> None:
    paths = resolve_paths(config_dir=tmp_path / "config", log_dir=tmp_path / "logs")
    monkeypatch.setenv("CALL_CALLBACK_RELAY_URL", "http://127.0.0.1:28765")
    monkeypatch.setenv("CALL_CALLBACK_RELAY_TOKEN", "secret-token")
    monkeypatch.setenv("CALL_CALLBACK_CONVERSATION_ID", "conv-pinned")

    cfg = load_config(paths, initialize_missing=True)

    assert paths.config_file.exists()
    assert cfg.relay.url == "http://127.0.0.1:28765"
    assert cfg.relay.token == "secret-token"
    assert cfg.callback.default_conversation_id == "conv-pinned"


def test_write_audit_log_splits_by_date(tmp_path: Path) -> None:
    paths = resolve_paths(config_dir=tmp_path / "config", log_dir=tmp_path / "logs")
    fixed_dt = datetime(2026, 12, 14, 9, 30, 0, tzinfo=UTC)

    log_file = write_audit_log(
        paths,
        conversation_id="conv-1",
        sender="codex",
        session_id="sess-99",
        kind="result",
        delivered=True,
        attempts=1,
        message="All unit tests passed.",
        now=fixed_dt,
    )

    assert log_file.parent == paths.log_dir
    assert log_file.name == f"call-callback-{fixed_dt.astimezone().date().isoformat()}.log"
    lines = log_file.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    record = json.loads(lines[0])
    assert record["sender"] == "codex"
    assert record["session_id"] == "sess-99"
    assert record["delivered"] is True
