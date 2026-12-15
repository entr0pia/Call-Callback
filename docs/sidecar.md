# `external-relay` Sidecar Setup

`external-relay` runs inside Antigravity Desktop as a global Sidecar HTTP gateway (listening on `127.0.0.1:18765` by default). It holds live Antigravity runtime environment variables so Servant agents can list conversations and wake Master Antigravity sessions via `agentapi --as-user` through the `Call-Callback` MCP server.

> Canonical source is maintained in [relay.py](../src/call_callback/core/templates/relay.py) (automatically verified against this document by `pytest`).

## 1. Create the Sidecar Directory and Files

Create the following two files under `~/.gemini/config/sidecars/external-relay/`:

### `sidecar.json`
Replace `command` with the absolute path to your local `uv` executable (on Windows typically `C:\Users\<YOUR_USER>\scoop\shims\uv.exe`; on macOS/Linux check with `which uv`):

```json
{
  "display_name": "External Agent Relay",
  "description": "Local HTTP relay allowing Servant agents to send messages to Master Antigravity conversations via agentapi.",
  "command": "C:\\Users\\<YOUR_USER>\\scoop\\shims\\uv.exe",
  "args": ["run", "relay.py"],
  "restart_policy": "on-failure",
  "env": {
    "PYTHONUTF8": "1",
    "RELAY_HOST": "127.0.0.1",
    "RELAY_PORT": "18765"
  }
}
```

### `relay.py`
Uses PEP 723 inline script metadata managed automatically by `uv run`. Key features: pooled `httpx.AsyncClient` reuse, `idempotencyKey` deduplication on retries, `trust_env=False` to bypass system proxies on loopback, `0o600` token file permissions on POSIX, null-byte and Windows command-line length checks, and automatic unwrapping of `agentapi.BAT` on Windows to invoke `language_server.exe agentapi` directly so multi-line messages are not truncated at `\n` by `cmd.exe`:

```python
# /// script
# requires-python = ">=3.11"
# dependencies = [
#     "fastapi>=0.115.0",
#     "uvicorn>=0.32.0",
#     "httpx>=0.27.0",
# ]
# ///
"""Antigravity Sidecar HTTP relay for Servant agents."""

from __future__ import annotations

import asyncio
import hmac
import os
import re
import secrets
import shutil
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import uvicorn
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, status
from pydantic import BaseModel, Field


def _data_dir() -> Path:
    base = os.environ.get("ANTIGRAVITY_EXECUTABLE_DATA_DIR")
    path = Path(base) if base else Path(__file__).resolve().parent / "data"
    path.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass
    return path


def _load_or_create_token() -> tuple[str, Path | None]:
    env_token = os.environ.get("RELAY_TOKEN", "").strip()
    if env_token:
        return env_token, None
    token_path = _data_dir() / "relay-token.txt"
    if token_path.exists():
        existing = token_path.read_text(encoding="utf-8").strip()
        if existing:
            return existing, token_path
    generated = secrets.token_urlsafe(24)
    token_path.write_text(generated + "\n", encoding="utf-8")
    if os.name != "nt":
        try:
            os.chmod(token_path, 0o600)
        except OSError:
            pass
    return generated, token_path


RELAY_HOST = os.environ.get("RELAY_HOST", "127.0.0.1")
RELAY_PORT = int(os.environ.get("RELAY_PORT", "18765"))
RELAY_TOKEN, TOKEN_FILE = _load_or_create_token()

_CONVERSATION_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_IDEMPOTENCY_TTL_SECONDS = 300.0
_IDEMPOTENCY_MAX_ENTRIES = 512
_idempotency_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_idempotency_lock = asyncio.Lock()


class SendMessageRequest(BaseModel):
    conversationId: str = Field(..., min_length=1)
    prompt: str = Field(..., min_length=1)
    asUser: bool = Field(default=False)
    title: str | None = Field(default=None)
    model: str | None = Field(default=None)
    timeoutSeconds: float = Field(default=30.0, ge=1.0, le=300.0)
    idempotencyKey: str | None = Field(default=None, max_length=128)


class NewConversationRequest(BaseModel):
    prompt: str = Field(..., min_length=1)
    title: str | None = Field(default=None)
    model: str | None = Field(default=None)
    timeoutSeconds: float = Field(default=30.0, ge=1.0, le=300.0)


def _validate_cli_text(value: str, field_name: str) -> None:
    if "\x00" in value:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"`{field_name}` must not contain null bytes.",
        )
    if os.name == "nt" and len(value) > 30000:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"`{field_name}` exceeds Windows command-line length limit (30000 chars).",
        )


def _resolve_agentapi_prefix() -> list[str] | None:
    exe = shutil.which("agentapi")
    if not exe:
        return None
    if exe.lower().endswith((".bat", ".cmd")):
        try:
            content = Path(exe).read_text(encoding="utf-8", errors="ignore")
            match = re.search(r'"([^"]+\.exe)"\s+agentapi\b', content, flags=re.IGNORECASE)
            if match and Path(match.group(1)).is_file():
                return [match.group(1), "agentapi"]
        except OSError:
            pass
    return [exe]


async def _run_agentapi(args: list[str], timeout_seconds: float) -> dict[str, Any]:
    prefix = _resolve_agentapi_prefix()
    if not prefix:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="`agentapi` executable was not found in PATH.",
        )

    started = time.monotonic()
    proc = await asyncio.create_subprocess_exec(
        *prefix,
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout_bytes, stderr_bytes = await asyncio.wait_for(
            proc.communicate(),
            timeout=timeout_seconds,
        )
    except TimeoutError as exc:
        proc.kill()
        await proc.wait()
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail=f"agentapi timed out after {timeout_seconds}s",
        ) from exc

    return {
        "ok": proc.returncode == 0,
        "returncode": proc.returncode,
        "elapsedMs": round((time.monotonic() - started) * 1000, 1),
        "stdout": stdout_bytes.decode("utf-8", errors="replace").strip(),
        "stderr": stderr_bytes.decode("utf-8", errors="replace").strip(),
    }


def _verify_auth(
    authorization: str | None = Header(default=None),
    x_relay_token: str | None = Header(default=None),
) -> None:
    if os.environ.get("RELAY_NO_AUTH", "") == "1":
        return
    candidate = ""
    if authorization and authorization.lower().startswith("bearer "):
        candidate = authorization[7:].strip()
    elif x_relay_token:
        candidate = x_relay_token.strip()
    if not candidate or not hmac.compare_digest(candidate, RELAY_TOKEN):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid relay token.",
        )


async def _call_conversation_service(
    client: httpx.AsyncClient,
    method: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    ls_address = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
    csrf_token = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
    if not ls_address or not csrf_token:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="ANTIGRAVITY_LS_ADDRESS or ANTIGRAVITY_CSRF_TOKEN is not set.",
        )

    url = f"http://{ls_address}/product.v1.ConversationService/{method}"
    headers = {
        "Content-Type": "application/json",
        "Connect-Protocol-Version": "1",
        "x-antigravity-csrf-token": csrf_token,
    }
    try:
        resp = await client.post(url, headers=headers, json=payload)
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to reach ConversationService: {exc}",
        ) from exc

    if resp.status_code >= 400:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"ConversationService/{method} returned HTTP {resp.status_code}: {resp.text}",
        )
    return resp.json()


@asynccontextmanager
async def lifespan(application: FastAPI):
    async with httpx.AsyncClient(timeout=15.0, trust_env=False) as client:
        application.state.http_client = client
        yield


app = FastAPI(title="Antigravity External Relay", version="0.2.0", lifespan=lifespan)


@app.get("/health")
async def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "listen": f"http://{RELAY_HOST}:{RELAY_PORT}",
        "agentapiAvailable": shutil.which("agentapi") is not None,
        "lsAddressConfigured": bool(os.environ.get("ANTIGRAVITY_LS_ADDRESS")),
        "csrfConfigured": bool(os.environ.get("ANTIGRAVITY_CSRF_TOKEN")),
        "tokenFile": str(TOKEN_FILE) if TOKEN_FILE else None,
        "authRequired": os.environ.get("RELAY_NO_AUTH", "") != "1",
    }


@app.get("/conversations", dependencies=[Depends(_verify_auth)])
async def list_conversations(
    request: Request,
    pageSize: int = Query(default=20, ge=1, le=100),
    includeArchived: bool = Query(default=False),
    projectId: str | None = Query(default=None),
) -> dict[str, Any]:
    payload: dict[str, Any] = {"pageSize": pageSize, "includeArchived": includeArchived}
    if projectId:
        payload["projectId"] = projectId
    return await _call_conversation_service(
        request.app.state.http_client,
        "ListConversations",
        payload,
    )


@app.get("/conversations/{conversation_id}", dependencies=[Depends(_verify_auth)])
async def get_conversation(conversation_id: str, request: Request) -> dict[str, Any]:
    if not _CONVERSATION_ID_RE.fullmatch(conversation_id):
        raise HTTPException(status_code=400, detail="Invalid conversation_id format.")
    return await _call_conversation_service(
        request.app.state.http_client,
        "GetConversation",
        {"conversationId": conversation_id},
    )


@app.post("/send", dependencies=[Depends(_verify_auth)])
async def send_message(body: SendMessageRequest) -> dict[str, Any]:
    if not _CONVERSATION_ID_RE.fullmatch(body.conversationId):
        raise HTTPException(status_code=400, detail="Invalid conversationId format.")
    _validate_cli_text(body.prompt, "prompt")
    if body.title:
        _validate_cli_text(body.title, "title")
    if body.model and not body.asUser:
        raise HTTPException(
            status_code=400,
            detail="`model` is only supported when `asUser` is true.",
        )
    if body.title and body.asUser:
        raise HTTPException(status_code=400, detail="`title` cannot be used when `asUser` is true.")

    now = time.monotonic()
    if body.idempotencyKey:
        async with _idempotency_lock:
            expired = [
                k for k, (ts, _) in _idempotency_cache.items()
                if now - ts > _IDEMPOTENCY_TTL_SECONDS
            ]
            for k in expired:
                _idempotency_cache.pop(k, None)
            if cached := _idempotency_cache.get(body.idempotencyKey):
                return cached[1]

    args = ["send-message"]
    if body.title:
        args.append(f"--title={body.title}")
    if body.asUser:
        args.append("--as-user")
        if body.model:
            args.append(f"--model={body.model}")
    args.extend(["--", body.conversationId, body.prompt])
    result = await _run_agentapi(args, timeout_seconds=body.timeoutSeconds)
    if not result["ok"]:
        raise HTTPException(status_code=502, detail=result)

    response_payload = {"conversationId": body.conversationId, **result}
    if body.idempotencyKey:
        async with _idempotency_lock:
            if len(_idempotency_cache) >= _IDEMPOTENCY_MAX_ENTRIES:
                oldest_key = min(_idempotency_cache, key=lambda k: _idempotency_cache[k][0])
                _idempotency_cache.pop(oldest_key, None)
            _idempotency_cache[body.idempotencyKey] = (time.monotonic(), response_payload)
    return response_payload


@app.post("/new", dependencies=[Depends(_verify_auth)])
async def new_conversation(body: NewConversationRequest) -> dict[str, Any]:
    _validate_cli_text(body.prompt, "prompt")
    if body.title:
        _validate_cli_text(body.title, "title")
    args = ["new-conversation"]
    if body.title:
        args.append(f"--title={body.title}")
    if body.model:
        args.append(f"--model={body.model}")
    args.extend(["--", body.prompt])
    result = await _run_agentapi(args, timeout_seconds=body.timeoutSeconds)
    if not result["ok"]:
        raise HTTPException(status_code=502, detail=result)
    return result


if __name__ == "__main__":
    uvicorn.run(app, host=RELAY_HOST, port=RELAY_PORT, log_level="info")
```

## 2. Enable in `config.json`

Edit `~/.gemini/config/config.json` and add `"external-relay": {"enabled": true}` under `"sidecars"` (preserving any existing entries). **Leave `projectId` unset** so Antigravity Desktop automatically creates and tracks a dedicated global project record for the Sidecar, preventing `/new` conversations from being routed into an unrelated project while `/send` and `/conversations` work across all projects. Verify `http://127.0.0.1:18765/health` returns `200`; if it does not hot-load within a few seconds, restart Antigravity App and confirm the **External Agent Relay** toggle is enabled in the **Automations** panel.
