"""MCP server exposing `list_conversations` and `chat` for Servant agents."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from call_callback.core.config import AppConfig
from call_callback.core.logging import write_audit_log
from call_callback.core.paths import AppPaths
from call_callback.relay.client import (
    RelayClient,
    RelayError,
    format_callback_prompt_with_meta,
)


def create_mcp_server(
    paths: AppPaths,
    config: AppConfig,
    *,
    http_client: httpx.AsyncClient | None = None,
) -> MCPServer:
    """Create the stdio MCPServer exposing `list_conversations` and `chat`."""
    relay = RelayClient(config.relay, http_client=http_client)

    @asynccontextmanager
    async def _lifespan(_: MCPServer) -> AsyncIterator[None]:
        try:
            yield
        finally:
            await relay.aclose()

    mcp = MCPServer(
        name="Call-Callback",
        instructions=(
            "Callback MCP server for Servant agents to inspect recent Master Antigravity "
            "conversations via `list_conversations` and send callbacks back via `chat`."
        ),
        lifespan=_lifespan,
    )

    @mcp.tool()
    async def list_conversations(
        limit: int = 20,
        run_state: str = "",
    ) -> list[dict[str, str]]:
        """List recent Master Antigravity conversations to discover target conversation IDs.

        Args:
            limit: Maximum number of conversations to return (1-100, default 20).
            run_state: Optional state filter such as 'RUN_STATE_RUNNING' or 'RUN_STATE_IDLE'.
        """
        if not 1 <= limit <= 100:
            raise ToolError("`limit` must be between 1 and 100.")
        try:
            return await relay.list_recent_conversations(limit=limit, run_state=run_state)
        except RelayError as exc:
            raise ToolError(str(exc)) from exc

    @mcp.tool()
    async def chat(
        message: str,
        conversation_id: str = "",
        sender: str = "",
        session_id: str = "",
        kind: str = "reply",
    ) -> dict[str, Any]:
        """Send a callback message from a Servant agent to a Master Antigravity conversation.

        Args:
            message: The message, result summary, or question to deliver to the Master session.
            conversation_id: Target Master Antigravity conversation ID, or 'auto' (config default).
            sender: Optional name of the Servant agent (e.g. 'opencode', 'codex', 'claude').
            session_id: Optional session ID of the Servant agent for CLI resume follow-ups.
            kind: Callback category: 'result', 'question', 'progress', or 'reply'.
        """
        if not message.strip():
            raise ToolError("`message` must not be empty.")

        try:
            prompt, truncated = format_callback_prompt_with_meta(
                message=message,
                sender=sender,
                session_id=session_id,
                kind=kind,
                max_message_chars=config.callback.max_message_chars,
            )
        except ValueError as exc:
            raise ToolError(str(exc)) from exc

        requested_conv = conversation_id.strip() or config.callback.default_conversation_id
        try:
            target_conv = await relay.resolve_conversation_id(requested_conv)
        except RelayError as exc:
            log_file = await asyncio.to_thread(
                write_audit_log,
                paths,
                conversation_id=requested_conv,
                sender=sender,
                session_id=session_id,
                kind=kind,
                delivered=False,
                attempts=0,
                message=message,
                error=str(exc),
            )
            raise ToolError(f"{exc} (audit log: {log_file})") from exc

        result = await relay.send_message(conversation_id=target_conv, prompt=prompt)
        log_file = await asyncio.to_thread(
            write_audit_log,
            paths,
            conversation_id=target_conv,
            sender=sender,
            session_id=session_id,
            kind=kind,
            delivered=result.delivered,
            attempts=result.attempts,
            message=message,
            error=result.error,
        )
        if not result.delivered:
            raise ToolError(
                f"Failed to deliver callback to {target_conv} after {result.attempts} "
                f"attempt(s): {result.error} (audit log: {log_file})"
            )

        return {
            "delivered": True,
            "conversation_id": target_conv,
            "attempts": result.attempts,
            "truncated": truncated,
            "log_file": str(log_file),
        }

    return mcp
