"""HTTP client for the Antigravity external-relay sidecar."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from call_callback.core.config import RelayConfig

DEFAULT_SIDECAR_TOKEN_PATH = (
    Path.home()
    / ".gemini"
    / "antigravity"
    / "sidecar_data"
    / "external-relay"
    / "data"
    / "relay-token.txt"
)


class RelayError(RuntimeError):
    """Raised when external-relay cannot resolve or deliver a callback."""


@dataclass(frozen=True, slots=True)
class RelayDeliveryResult:
    delivered: bool
    attempts: int
    error: str = ""


def format_callback_prompt(
    *,
    message: str,
    sender: str = "",
    session_id: str = "",
    kind: str = "reply",
    max_message_chars: int = 4000,
) -> str:
    """Build a concise structured callback message for the Antigravity session."""
    body = message.strip()
    if len(body) > max_message_chars:
        body = body[: max_message_chars - 3].rstrip() + "..."

    sender_label = sender.strip() or "external-agent"
    session_label = session_id.strip() or "(未提供)"
    kind_label = kind.strip() or "reply"

    return (
        "[External Agent Callback]\n"
        f"- sender: {sender_label}\n"
        f"- session_id: {session_label}\n"
        f"- kind: {kind_label}\n\n"
        f"{body}"
    )


def normalize_conversation(item: dict[str, Any]) -> dict[str, str]:
    """Normalize flat relay items or nested Antigravity Conversation objects."""
    state_obj = item.get("state") if isinstance(item.get("state"), dict) else {}
    annotations = item.get("annotations") if isinstance(item.get("annotations"), dict) else {}
    metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}

    conv_id = item.get("conversationId") or item.get("id") or item.get("conversation_id") or ""
    run_state = (
        item.get("runState")
        or state_obj.get("runState")
        or (item.get("state") if isinstance(item.get("state"), str) else "")
        or item.get("status")
        or ""
    )
    title = (
        item.get("title")
        or annotations.get("title")
        or state_obj.get("summary")
        or item.get("summary")
        or ""
    )
    update_time = (
        item.get("updateTime")
        or item.get("updatedAt")
        or item.get("updated_at")
        or state_obj.get("updateTime")
        or metadata.get("createTime")
        or ""
    )
    project_id = item.get("projectId") or metadata.get("projectId") or ""

    return {
        "conversation_id": str(conv_id),
        "title": str(title),
        "run_state": str(run_state),
        "update_time": str(update_time),
        "project_id": str(project_id),
    }


def _read_token_file(path_str: str | Path | None) -> str:
    if not path_str:
        return ""
    path = Path(path_str).expanduser()
    try:
        if path.is_file():
            return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    return ""


class RelayClient:
    """Async client wrapping external-relay with automatic token discovery and refresh."""

    def __init__(
        self,
        config: RelayConfig,
        http_client: httpx.AsyncClient | None = None,
        *,
        default_token_path: Path = DEFAULT_SIDECAR_TOKEN_PATH,
    ) -> None:
        self.config = config
        self._external_client = http_client
        self._default_token_path = default_token_path
        self._dynamic_token: str = ""
        self._discovered_token_file: str = ""
        self._token_lock = asyncio.Lock()

    def _is_loopback(self) -> bool:
        hostname = (urlparse(self.config.url).hostname or "").lower()
        return hostname in {"127.0.0.1", "localhost", "::1"}

    def _base_url(self) -> str:
        return self.config.url.rstrip("/")

    def _headers(self, token: str) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    async def _raw_request(
        self,
        method: str,
        path: str,
        *,
        json: dict | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        url = f"{self._base_url()}{path}"
        req_headers = headers if headers is not None else {"Content-Type": "application/json"}
        if self._external_client is not None:
            return await self._external_client.request(
                method,
                url,
                json=json,
                headers=req_headers,
                timeout=self.config.timeout_seconds,
            )
        async with httpx.AsyncClient(
            timeout=self.config.timeout_seconds,
            trust_env=not self._is_loopback(),
        ) as client:
            return await client.request(method, url, json=json, headers=req_headers)

    async def _refresh_token(self, *, force: bool = False) -> str:
        if self.config.token.strip():
            return self.config.token.strip()

        async with self._token_lock:
            if self._dynamic_token and not force:
                return self._dynamic_token

            if configured := _read_token_file(self.config.token_file):
                self._dynamic_token = configured
                return configured

            try:
                resp = await self._raw_request("GET", "/health")
                if resp.status_code == 200:
                    health = resp.json()
                    if health.get("authRequired") is False:
                        self._dynamic_token = ""
                        return ""
                    if token_file := health.get("tokenFile"):
                        self._discovered_token_file = str(token_file)
                        if from_health := _read_token_file(self._discovered_token_file):
                            self._dynamic_token = from_health
                            return from_health
            except Exception:
                pass

            for candidate in (self._discovered_token_file, self._default_token_path):
                if loaded := _read_token_file(candidate):
                    self._dynamic_token = loaded
                    return loaded

            self._dynamic_token = ""
            return ""

    async def _request(self, method: str, path: str, *, json: dict | None = None) -> httpx.Response:
        static_token = self.config.token.strip()
        token = static_token or await self._refresh_token(force=False)
        resp = await self._raw_request(method, path, json=json, headers=self._headers(token))

        if resp.status_code == 401 and not static_token:
            refreshed = await self._refresh_token(force=True)
            if refreshed and refreshed != token:
                resp = await self._raw_request(
                    method,
                    path,
                    json=json,
                    headers=self._headers(refreshed),
                )
        return resp

    async def list_conversations(self) -> list[dict]:
        """Fetch conversation list from external-relay."""
        try:
            resp = await self._request("GET", "/conversations")
            resp.raise_for_status()
            payload = resp.json()
        except Exception as exc:
            raise RelayError(f"Failed to query external-relay /conversations: {exc}") from exc

        if isinstance(payload, list):
            return payload
        if isinstance(payload, dict):
            items = payload.get("conversations") or payload.get("items") or []
            if isinstance(items, list):
                return items
        raise RelayError("Unexpected /conversations response structure from external-relay.")

    async def list_recent_conversations(
        self,
        *,
        limit: int = 20,
        run_state: str = "",
    ) -> list[dict[str, str]]:
        """List normalized recent conversations sorted newest-first when timestamps exist."""
        raw_items = await self.list_conversations()
        normalized = [normalize_conversation(item) for item in raw_items]
        if state_filter := run_state.strip():
            normalized = [item for item in normalized if item["run_state"] == state_filter]
        if any(item["update_time"] for item in normalized):
            normalized.sort(key=lambda item: item["update_time"], reverse=True)
        return normalized[:limit]

    async def resolve_conversation_id(self, requested_id: str | None) -> str:
        """Use explicit ID or fall back to the sole RUN_STATE_RUNNING conversation."""
        cleaned = (requested_id or "").strip()
        if cleaned and cleaned.lower() != "auto":
            return cleaned

        normalized = [normalize_conversation(item) for item in await self.list_conversations()]
        running = [item for item in normalized if item["run_state"] == "RUN_STATE_RUNNING"]
        if len(running) == 1 and running[0]["conversation_id"]:
            return running[0]["conversation_id"]

        candidates = [
            {
                "id": item["conversation_id"],
                "title": item["title"],
                "state": item["run_state"],
            }
            for item in normalized[:10]
        ]
        if not running:
            raise RelayError(
                "No RUN_STATE_RUNNING Antigravity conversation found; "
                f"pass conversation_id explicitly. Available: {candidates}"
            )
        raise RelayError(
            f"Found {len(running)} running Antigravity conversations; "
            f"pass conversation_id explicitly. Available: {candidates}"
        )

    async def send_message(
        self,
        *,
        conversation_id: str,
        prompt: str,
        as_user: bool = True,
    ) -> RelayDeliveryResult:
        """Deliver a prompt to external-relay /send with exponential backoff retries."""
        payload = {
            "conversationId": conversation_id,
            "prompt": prompt,
            "asUser": as_user,
        }
        max_attempts = self.config.max_retries + 1
        last_error = ""

        for attempt in range(1, max_attempts + 1):
            try:
                resp = await self._request("POST", "/send", json=payload)
                if 200 <= resp.status_code < 300:
                    return RelayDeliveryResult(delivered=True, attempts=attempt)
                last_error = f"HTTP {resp.status_code}: {resp.text[:300]}"
                if 400 <= resp.status_code < 500 and resp.status_code != 429:
                    return RelayDeliveryResult(delivered=False, attempts=attempt, error=last_error)
            except Exception as exc:
                last_error = str(exc)

            if attempt < max_attempts:
                delay = self.config.retry_base_seconds * (2 ** (attempt - 1))
                await asyncio.sleep(delay)

        return RelayDeliveryResult(delivered=False, attempts=max_attempts, error=last_error)
