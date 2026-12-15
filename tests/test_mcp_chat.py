"""Tests for MCP tools (`list_conversations`, `chat`), CLI commands, and sidecar doc sync."""

from __future__ import annotations

import json
import re
from pathlib import Path

import httpx
import pytest
from mcp.server.mcpserver.exceptions import ToolError

from call_callback.core.config import load_config
from call_callback.core.paths import resolve_paths
from call_callback.server.cli import main
from call_callback.server.mcp_tools import create_mcp_server


async def test_mcp_exposes_chat_and_list_conversations(tmp_path: Path) -> None:
    sent_payloads: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == "/conversations":
            return httpx.Response(
                200,
                json=[
                    {
                        "conversationId": "conv-main",
                        "title": "Main Session",
                        "runState": "RUN_STATE_RUNNING",
                        "updateTime": "2026-12-14T09:40:00Z",
                    },
                    {
                        "conversationId": "conv-idle",
                        "title": "Old Session",
                        "runState": "RUN_STATE_IDLE",
                        "updateTime": "2026-12-14T08:00:00Z",
                    },
                ],
            )
        if request.method == "POST" and request.url.path == "/send":
            sent_payloads.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(404)

    paths = resolve_paths(config_dir=tmp_path / "config", log_dir=tmp_path / "logs")
    config = load_config(paths, initialize_missing=True)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        mcp = create_mcp_server(paths, config, http_client=http)
        tools = await mcp.list_tools()
        assert {t.name for t in tools} == {"chat", "list_conversations"}

        list_result = await mcp.call_tool("list_conversations", {"limit": 1})
        recent = list_result.structured_content["result"]
        assert len(recent) == 1
        assert recent[0]["conversation_id"] == "conv-main"

        call_result = await mcp.call_tool(
            "chat",
            {
                "message": "Implemented feature X and all tests pass.",
                "sender": "codex",
                "session_id": "thread-123",
                "kind": "result",
            },
        )
        result = call_result.structured_content or json.loads(call_result.content[0].text)

    assert result["delivered"] is True
    assert result["conversation_id"] == "conv-main"
    assert result["truncated"] is False
    assert len(sent_payloads) == 1
    assert sent_payloads[0]["conversationId"] == "conv-main"
    assert sent_payloads[0]["asUser"] is True
    assert sent_payloads[0]["idempotencyKey"]
    assert "[Servant Callback]" in sent_payloads[0]["prompt"]
    assert "thread-123" in sent_payloads[0]["prompt"]

    log_file = Path(result["log_file"])
    assert log_file.exists()
    record = json.loads(log_file.read_text(encoding="utf-8").strip())
    assert record["delivered"] is True
    assert record["session_id"] == "thread-123"


async def test_mcp_validation_and_error_logging(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/conversations":
            return httpx.Response(200, json=[])
        return httpx.Response(500, text="relay down")

    paths = resolve_paths(config_dir=tmp_path / "config", log_dir=tmp_path / "logs")
    config = load_config(paths, initialize_missing=True)
    config.relay.max_retries = 0

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        mcp = create_mcp_server(paths, config, http_client=http)

        with pytest.raises(ToolError, match="between 1 and 100"):
            await mcp.call_tool("list_conversations", {"limit": 0})
        with pytest.raises(ToolError, match="between 1 and 100"):
            await mcp.call_tool("list_conversations", {"limit": 101})

        with pytest.raises(ToolError, match="must not be empty"):
            await mcp.call_tool("chat", {"message": "   "})
        with pytest.raises(ToolError, match="Invalid `kind`"):
            await mcp.call_tool("chat", {"message": "hi", "kind": "unknown"})
        with pytest.raises(ToolError, match="Invalid `session_id`"):
            await mcp.call_tool("chat", {"message": "hi", "session_id": "bad;cmd"})

        with pytest.raises(ToolError, match="No RUN_STATE_RUNNING"):
            await mcp.call_tool("chat", {"message": "hello", "conversation_id": "auto"})

        with pytest.raises(ToolError, match="Failed to deliver callback"):
            await mcp.call_tool(
                "chat",
                {
                    "message": "Need clarification on API schema",
                    "conversation_id": "conv-explicit",
                    "kind": "question",
                },
            )

    log_file = paths.log_file_for()
    assert log_file.exists()
    records = [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines()]
    assert len(records) == 2
    assert records[0]["delivered"] is False and records[0]["attempts"] == 0
    assert records[1]["delivered"] is False and records[1]["conversation_id"] == "conv-explicit"


def test_cli_paths_no_init_version_and_doctor(capsys, tmp_path: Path, monkeypatch) -> None:
    cfg_dir = tmp_path / "cfg"
    log_dir = tmp_path / "logs"

    main(["--config-dir", str(cfg_dir), "--log-dir", str(log_dir), "paths", "--no-init"])
    out_no_init = json.loads(capsys.readouterr().out)
    assert out_no_init["config_exists"] is False
    assert not Path(out_no_init["config_file"]).exists()

    main(["--config-dir", str(cfg_dir), "--log-dir", str(log_dir), "paths"])
    out = json.loads(capsys.readouterr().out)
    assert Path(out["config_dir"]) == cfg_dir.resolve()
    assert Path(out["log_dir"]) == log_dir.resolve()
    assert Path(out["config_file"]).exists()
    assert out["config_exists"] is True

    with pytest.raises(SystemExit) as ver_exit:
        main(["--version"])
    assert ver_exit.value.code == 0
    assert "call-callback" in capsys.readouterr().out

    # Doctor exits 1 cleanly when relay is unreachable
    monkeypatch.setenv("CALL_CALLBACK_RELAY_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("CALL_CALLBACK_TIMEOUT_SECONDS", "0.5")
    monkeypatch.setenv("CALL_CALLBACK_MAX_RETRIES", "0")
    with pytest.raises(SystemExit) as doc_exit:
        main(["--config-dir", str(cfg_dir), "--log-dir", str(log_dir), "doctor"])
    assert doc_exit.value.code == 1
    doc_out = json.loads(capsys.readouterr().out)
    assert doc_out["health_ok"] is False


def test_sidecar_docs_match_canonical_relay_template() -> None:
    repo_root = Path(__file__).resolve().parent.parent
    canonical = (
        repo_root / "src" / "call_callback" / "core" / "templates" / "relay.py"
    ).read_text(encoding="utf-8")

    for doc_rel in (
        Path("docs/sidecar.md"),
        Path("skills/ccb-master/references/sidecar-setup.md"),
    ):
        text = (repo_root / doc_rel).read_text(encoding="utf-8")
        match = re.search(r"```python\n(.*?)\n```", text, flags=re.DOTALL)
        assert match is not None, f"Missing python code block in {doc_rel}"
        assert match.group(1).strip() == canonical.strip(), f"Sidecar code drifted in {doc_rel}"
