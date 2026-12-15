"""Tests for external-relay client retry, conversation resolution, and formatting."""

from __future__ import annotations

import httpx
import pytest

from call_callback.core.config import RelayConfig
from call_callback.relay.client import RelayClient, RelayError, format_callback_prompt


async def test_resolve_auto_conversation_single_running() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=[
                {"conversationId": "conv-idle", "runState": "RUN_STATE_IDLE"},
                {"conversationId": "conv-active", "runState": "RUN_STATE_RUNNING"},
            ],
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = RelayClient(RelayConfig(url="http://relay.local"), http_client=http)
        assert await client.resolve_conversation_id("auto") == "conv-active"


async def test_resolve_auto_conversation_ambiguous_lists_candidates() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=[
                {"conversationId": "conv-1", "title": "Task A", "runState": "RUN_STATE_RUNNING"},
                {"conversationId": "conv-2", "title": "Task B", "runState": "RUN_STATE_RUNNING"},
            ],
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = RelayClient(RelayConfig(url="http://relay.local"), http_client=http)
        with pytest.raises(RelayError, match="Found 2 running"):
            await client.resolve_conversation_id("auto")


async def test_send_message_retries_503_then_succeeds() -> None:
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            return httpx.Response(503, text="busy")
        return httpx.Response(200, json={"ok": True})

    cfg = RelayConfig(
        url="http://relay.local",
        token="test-token",
        max_retries=3,
        retry_base_seconds=0.01,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = RelayClient(cfg, http_client=http)
        res = await client.send_message(conversation_id="conv-1", prompt="hi")

    assert res.delivered is True
    assert res.attempts == 3


async def test_send_message_no_retry_on_400() -> None:
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(400, text="bad payload")

    cfg = RelayConfig(
        url="http://relay.local",
        token="test-token",
        max_retries=3,
        retry_base_seconds=0.01,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = RelayClient(cfg, http_client=http)
        res = await client.send_message(conversation_id="conv-1", prompt="hi")

    assert res.delivered is False
    assert res.attempts == 1


def test_format_callback_prompt_includes_metadata_and_truncates() -> None:
    prompt = format_callback_prompt(
        message="a" * 200,
        sender="claude",
        session_id="sess-42",
        kind="question",
        max_message_chars=100,
    )
    assert "- sender: claude" in prompt
    assert "- session_id: sess-42" in prompt
    assert "- kind: question" in prompt
    assert "..." in prompt


async def test_list_recent_conversations_normalizes_sorts_and_filters() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "conversations": [
                    {
                        "id": "conv-old",
                        "annotations": {"title": "Older"},
                        "state": {
                            "runState": "RUN_STATE_IDLE",
                            "updateTime": "2026-12-14T08:00:00Z",
                        },
                    },
                    {
                        "conversationId": "conv-new",
                        "title": "Newer",
                        "runState": "RUN_STATE_RUNNING",
                        "updateTime": "2026-12-14T09:30:00Z",
                    },
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = RelayClient(RelayConfig(url="http://relay.local"), http_client=http)
        all_recent = await client.list_recent_conversations(limit=10)
        assert [c["conversation_id"] for c in all_recent] == ["conv-new", "conv-old"]
        assert all_recent[1]["title"] == "Older"

        idle_only = await client.list_recent_conversations(limit=10, run_state="RUN_STATE_IDLE")
        assert [c["conversation_id"] for c in idle_only] == ["conv-old"]


async def test_auto_token_discovery_and_refresh_on_401(tmp_path) -> None:
    token_file = tmp_path / "relay-token.txt"
    token_file.write_text("token-v1\n", encoding="utf-8")
    active_token = "token-v1"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "ok", "tokenFile": str(token_file)})
        auth = request.headers.get("Authorization", "")
        if auth != f"Bearer {active_token}":
            return httpx.Response(401, json={"detail": "invalid token"})
        if request.url.path == "/conversations":
            return httpx.Response(
                200,
                json=[{"conversationId": "conv-1", "runState": "RUN_STATE_RUNNING"}],
            )
        if request.url.path == "/send":
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = RelayClient(
            RelayConfig(url="http://127.0.0.1:18765"),
            http_client=http,
            default_token_path=tmp_path / "nonexistent.txt",
        )
        # Auto-discovers token-v1 via /health -> tokenFile
        convs = await client.list_recent_conversations()
        assert [c["conversation_id"] for c in convs] == ["conv-1"]

        # Simulate sidecar token rotation on disk and 401 -> automatic refresh & replay
        active_token = "token-v2"
        token_file.write_text("token-v2\n", encoding="utf-8")
        res = await client.send_message(conversation_id="conv-1", prompt="hello")
        assert res.delivered is True
        assert res.attempts == 1
