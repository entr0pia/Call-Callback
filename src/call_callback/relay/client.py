"""HTTP client for the Antigravity external-relay sidecar."""

from __future__ import annotations

import asyncio
import random
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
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
TRUSTED_ANTIGRAVITY_ROOT = Path.home() / ".gemini" / "antigravity"
ALLOWED_CALLBACK_KINDS = frozenset({"result", "question", "progress", "reply"})

_CONVERSATION_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9._:/@-]{1,128}$")
_BEARER_RE = re.compile(r"(?i)(bearer\s+)\S+")


class RelayError(RuntimeError):
    """Raised when external-relay cannot resolve or deliver a callback."""


@dataclass(frozen=True, slots=True)
class RelayDeliveryResult:
    delivered: bool
    attempts: int
    error: str = ""


def _redact_error(text: str) -> str:
    return _BEARER_RE.sub(r"\1[REDACTED]", text)


def sanitize_header_field(value: str, *, max_len: int = 128) -> str:
    """Strip control characters and collapse newlines/whitespace for single-line headers."""
    cleaned = "".join(ch if ord(ch) >= 32 and ord(ch) != 127 else " " for ch in value)
    collapsed = " ".join(cleaned.split())
    return collapsed[:max_len]


def validate_conversation_id(conversation_id: str) -> str:
    """Validate an explicit Antigravity conversation ID."""
    cleaned = conversation_id.strip()
    if not cleaned or not _CONVERSATION_ID_RE.fullmatch(cleaned):
        raise RelayError(
            "Invalid `conversation_id`: must be 1-128 characters from [A-Za-z0-9._:-]."
        )
    return cleaned


def validate_session_id(session_id: str) -> str:
    """Validate an optional Servant session ID against control/shell metacharacters."""
    cleaned = session_id.strip()
    if not cleaned:
        return ""
    if not _SESSION_ID_RE.fullmatch(cleaned):
        raise ValueError(
            "Invalid `session_id`: must be 1-128 characters from [A-Za-z0-9._:/@-]."
        )
    return cleaned


def validate_callback_kind(kind: str) -> str:
    """Validate callback `kind` against the documented allowlist."""
    normalized = kind.strip().lower() or "reply"
    if normalized not in ALLOWED_CALLBACK_KINDS:
        allowed = ", ".join(sorted(ALLOWED_CALLBACK_KINDS))
        raise ValueError(f"Invalid `kind` '{kind}': expected one of {allowed}.")
    return normalized


def format_callback_prompt_with_meta(
    *,
    message: str,
    sender: str = "",
    session_id: str = "",
    kind: str = "reply",
    max_message_chars: int = 4000,
) -> tuple[str, bool]:
    """Build a structured Servant callback prompt and report whether body was truncated."""
    body = message.replace("\x00", "").strip()
    truncated = len(body) > max_message_chars
    if truncated:
        body = body[: max_message_chars - 3].rstrip() + "..."

    sender_label = sanitize_header_field(sender) or "servant"
    session_label = validate_session_id(session_id) or "(未提供)"
    kind_label = validate_callback_kind(kind)

    prompt = (
        "[Servant Callback]\n"
        f"- sender: {sender_label}\n"
        f"- session_id: {session_label}\n"
        f"- kind: {kind_label}\n\n"
        f"{body}"
    )
    return prompt, truncated


def format_callback_prompt(
    *,
    message: str,
    sender: str = "",
    session_id: str = "",
    kind: str = "reply",
    max_message_chars: int = 4000,
) -> str:
    """Build a concise structured callback message for the Master Antigravity session."""
    prompt, _ = format_callback_prompt_with_meta(
        message=message,
        sender=sender,
        session_id=session_id,
        kind=kind,
        max_message_chars=max_message_chars,
    )
    return prompt


def _parse_timestamp(value: str) -> datetime:
    cleaned = value.strip()
    if not cleaned:
        return datetime.min.replace(tzinfo=UTC)
    if cleaned.endswith("Z"):
        cleaned = f"{cleaned[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(cleaned)
    except ValueError:
        return datetime.min.replace(tzinfo=UTC)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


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
        if not path.is_file() or path.stat().st_size > 4096:
            return ""
        content = path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return ""
    if not content or "\n" in content or "\r" in content:
        return ""
    return content


def _retry_after_seconds(resp: httpx.Response) -> float | None:
    raw = resp.headers.get("Retry-After", "").strip()
    if not raw:
        return None
    try:
        seconds = float(raw)
    except ValueError:
        return None
    if seconds < 0:
        return None
    return min(seconds, 30.0)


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
        self._owned_client: httpx.AsyncClient | None = None
        self._default_token_path = default_token_path
        self._dynamic_token: str = ""
        self._discovered_token_file: str = ""
        self._auth_not_required: bool = False
        self._token_lock = asyncio.Lock()

    async def __aenter__(self) -> RelayClient:
        return self

    async def __aexit__(self, *_: Any) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        if self._owned_client is not None:
            await self._owned_client.aclose()
            self._owned_client = None

    def _is_loopback(self) -> bool:
        hostname = (urlparse(self.config.url).hostname or "").lower()
        return hostname in {"127.0.0.1", "localhost", "::1"}

    def _is_trusted_token_file(self, candidate: str | Path) -> bool:
        try:
            resolved = Path(candidate).expanduser().resolve()
        except OSError:
            return False
        if resolved.name != "relay-token.txt":
            return False
        trusted_roots = (
            TRUSTED_ANTIGRAVITY_ROOT.expanduser().resolve(),
            self._default_token_path.expanduser().resolve().parent,
        )
        return any(resolved.is_relative_to(root) for root in trusted_roots)

    def _base_url(self) -> str:
        return self.config.url.rstrip("/")

    def _headers(self, token: str) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    def _get_client(self) -> httpx.AsyncClient:
        if self._external_client is not None:
            return self._external_client
        if self._owned_client is None:
            self._owned_client = httpx.AsyncClient(
                timeout=self.config.timeout_seconds,
                trust_env=not self._is_loopback(),
            )
        return self._owned_client

    async def _raw_request(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        url = f"{self._base_url()}{path}"
        req_headers = headers if headers is not None else {"Content-Type": "application/json"}
        client = self._get_client()
        return await client.request(
            method,
            url,
            json=json,
            params=params,
            headers=req_headers,
            timeout=self.config.timeout_seconds,
        )

    async def _refresh_token(self, *, force: bool = False) -> str:
        if self.config.token.strip():
            return self.config.token.strip()

        async with self._token_lock:
            if not force:
                if self._auth_not_required:
                    return ""
                if self._dynamic_token:
                    return self._dynamic_token
            else:
                self._auth_not_required = False

            if configured := _read_token_file(self.config.token_file):
                self._dynamic_token = configured
                return configured

            try:
                resp = await self._raw_request("GET", "/health")
                if resp.status_code == 200:
                    health = resp.json()
                    if isinstance(health, dict) and health.get("authRequired") is False:
                        self._dynamic_token = ""
                        self._auth_not_required = True
                        return ""
                    token_file = health.get("tokenFile") if isinstance(health, dict) else None
                    if (
                        token_file
                        and self._is_loopback()
                        and self._is_trusted_token_file(str(token_file))
                    ):
                        self._discovered_token_file = str(token_file)
                        if from_health := _read_token_file(self._discovered_token_file):
                            self._dynamic_token = from_health
                            return from_health
            except (httpx.HTTPError, ValueError):
                pass

            for candidate in (self._discovered_token_file, self._default_token_path):
                if loaded := _read_token_file(candidate):
                    self._dynamic_token = loaded
                    return loaded

            self._dynamic_token = ""
            return ""

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> httpx.Response:
        static_token = self.config.token.strip()
        token = static_token or await self._refresh_token(force=False)
        resp = await self._raw_request(
            method,
            path,
            json=json,
            params=params,
            headers=self._headers(token),
        )

        if resp.status_code == 401 and not static_token:
            refreshed = await self._refresh_token(force=True)
            if refreshed and refreshed != token:
                resp = await self._raw_request(
                    method,
                    path,
                    json=json,
                    params=params,
                    headers=self._headers(refreshed),
                )
        return resp

    async def _request_with_retry(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> tuple[httpx.Response | None, int, str]:
        max_attempts = self.config.max_retries + 1
        last_error = ""

        for attempt in range(1, max_attempts + 1):
            retry_delay: float | None = None
            try:
                resp = await self._request(method, path, json=json, params=params)
                if 200 <= resp.status_code < 300:
                    return resp, attempt, ""
                last_error = _redact_error(f"HTTP {resp.status_code}: {resp.text[:300]}")
                if 400 <= resp.status_code < 500 and resp.status_code != 429:
                    return resp, attempt, last_error
                if resp.status_code == 429:
                    retry_delay = _retry_after_seconds(resp)
            except httpx.HTTPError as exc:
                last_error = _redact_error(str(exc))

            if attempt < max_attempts:
                if retry_delay is None:
                    base = self.config.retry_base_seconds * (2 ** (attempt - 1))
                    retry_delay = base * random.uniform(0.8, 1.2)
                await asyncio.sleep(retry_delay)

        return None, max_attempts, last_error

    async def list_conversations(self, *, page_size: int = 20) -> list[dict[str, Any]]:
        """Fetch conversation list from external-relay with retries."""
        clamped_size = max(1, min(page_size, 100))
        resp, _, error = await self._request_with_retry(
            "GET",
            "/conversations",
            params={"pageSize": clamped_size},
        )
        if resp is None:
            raise RelayError(f"Failed to query external-relay /conversations: {error}")
        if not 200 <= resp.status_code < 300:
            raise RelayError(f"Failed to query external-relay /conversations: {error}")
        try:
            payload = resp.json()
        except ValueError as exc:
            raise RelayError(f"Invalid JSON from external-relay /conversations: {exc}") from exc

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
        state_filter = run_state.strip()
        page_size = 100 if state_filter else max(limit, 20)
        raw_items = await self.list_conversations(page_size=page_size)
        normalized = [normalize_conversation(item) for item in raw_items]
        if state_filter:
            normalized = [item for item in normalized if item["run_state"] == state_filter]
        if any(item["update_time"] for item in normalized):
            normalized.sort(key=lambda item: _parse_timestamp(item["update_time"]), reverse=True)
        return normalized[:limit]

    async def resolve_conversation_id(self, requested_id: str | None) -> str:
        """Use explicit ID or fall back to the sole RUN_STATE_RUNNING conversation."""
        cleaned = (requested_id or "").strip()
        if cleaned and cleaned.lower() != "auto":
            return validate_conversation_id(cleaned)

        normalized = [
            normalize_conversation(item)
            for item in await self.list_conversations(page_size=100)
        ]
        running = [item for item in normalized if item["run_state"] == "RUN_STATE_RUNNING"]
        if len(running) == 1 and running[0]["conversation_id"]:
            return validate_conversation_id(running[0]["conversation_id"])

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
                "No RUN_STATE_RUNNING Antigravity Master conversation found; "
                f"pass conversation_id explicitly. Available: {candidates}"
            )
        raise RelayError(
            f"Found {len(running)} running Antigravity Master conversations; "
            f"pass conversation_id explicitly. Available: {candidates}"
        )

    async def send_message(
        self,
        *,
        conversation_id: str,
        prompt: str,
        as_user: bool = True,
    ) -> RelayDeliveryResult:
        """Deliver a prompt to external-relay /send with idempotency key and backoff retries."""
        validated_conv = validate_conversation_id(conversation_id)
        payload = {
            "conversationId": validated_conv,
            "prompt": prompt,
            "asUser": as_user,
            "idempotencyKey": str(uuid.uuid4()),
        }
        resp, attempts, error = await self._request_with_retry("POST", "/send", json=payload)
        if resp is not None and 200 <= resp.status_code < 300:
            return RelayDeliveryResult(delivered=True, attempts=attempts)
        return RelayDeliveryResult(delivered=False, attempts=attempts, error=error)
