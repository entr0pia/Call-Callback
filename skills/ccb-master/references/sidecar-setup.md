# external-relay Sidecar Setup Reference

`external-relay` runs inside Antigravity App as a global Sidecar HTTP gateway on `127.0.0.1:18765`, holding live `ANTIGRAVITY_LS_ADDRESS` / `ANTIGRAVITY_CSRF_TOKEN` credentials and `agentapi --as-user` capability.

## 1. Create Sidecar Files (`~/.gemini/config/sidecars/external-relay/`)

### `sidecar.json`
Replace `command` with the absolute path to `uv` on this host (find via `which uv` / `Get-Command uv`):

```json
{
  "display_name": "External Agent Relay",
  "description": "Local HTTP relay allowing external agents to send messages to Antigravity conversations via agentapi.",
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
Uses PEP 723 inline dependencies (`uv run`), disables env proxy on loopback calls (`trust_env=False`), and on Windows unwraps `agentapi.BAT` to invoke `language_server.exe agentapi` directly so multi-line prompts are never truncated at `\n` by `cmd.exe`:

```python
# /// script
# requires-python = ">=3.11"
# dependencies = [
#     "fastapi>=0.115.0",
#     "uvicorn>=0.32.0",
#     "httpx>=0.27.0",
# ]
# ///
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import hmac
import os
from pathlib import Path
import re
import secrets
import shutil
import time
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query, status
import httpx
from pydantic import BaseModel, Field
import uvicorn


def _data_dir() -> Path:
    base = os.environ.get("ANTIGRAVITY_EXECUTABLE_DATA_DIR")
    p = Path(base) if base else Path(__file__).resolve().parent / "data"
    p.mkdir(parents=True, exist_ok=True)
    return p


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
    return generated, token_path


RELAY_HOST = os.environ.get("RELAY_HOST", "127.0.0.1")
RELAY_PORT = int(os.environ.get("RELAY_PORT", "18765"))
RELAY_TOKEN, TOKEN_FILE = _load_or_create_token()


class SendMessageRequest(BaseModel):
    conversationId: str = Field(..., min_length=1)
    prompt: str = Field(..., min_length=1)
    asUser: bool = Field(default=False)
    title: str | None = Field(default=None)
    model: str | None = Field(default=None)
    timeoutSeconds: float = Field(default=30.0, ge=1.0, le=300.0)


class NewConversationRequest(BaseModel):
    prompt: str = Field(..., min_length=1)
    title: str | None = Field(default=None)
    model: str | None = Field(default=None)
    timeoutSeconds: float = Field(default=30.0, ge=1.0, le=300.0)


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
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid relay token.")


async def _call_conversation_service(method: str, payload: dict[str, Any]) -> dict[str, Any]:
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
    async with httpx.AsyncClient(timeout=15.0, trust_env=False) as client:
        try:
            resp = await client.post(url, headers=headers, json=payload)
        except httpx.HTTPError as exc:
            raise HTTPException(status_code=502, detail=f"ConversationService error: {exc}") from exc

    if resp.status_code >= 400:
        raise HTTPException(status_code=502, detail=f"HTTP {resp.status_code}: {resp.text}")
    return resp.json()


@asynccontextmanager
async def lifespan(_: FastAPI):
    yield


app = FastAPI(title="Antigravity External Agent Relay", version="0.1.0", lifespan=lifespan)


@app.get("/health")
async def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "listen": f"http://{RELAY_HOST}:{RELAY_PORT}",
        "agentapiPath": shutil.which("agentapi"),
        "agentapiCommand": _resolve_agentapi_prefix(),
        "lsAddressConfigured": bool(os.environ.get("ANTIGRAVITY_LS_ADDRESS")),
        "csrfConfigured": bool(os.environ.get("ANTIGRAVITY_CSRF_TOKEN")),
        "tokenFile": str(TOKEN_FILE) if TOKEN_FILE else None,
        "authRequired": os.environ.get("RELAY_NO_AUTH", "") != "1",
    }


@app.get("/conversations", dependencies=[Depends(_verify_auth)])
async def list_conversations(
    pageSize: int = Query(default=20, ge=1, le=100),
    includeArchived: bool = Query(default=False),
    projectId: str | None = Query(default=None),
) -> dict[str, Any]:
    payload: dict[str, Any] = {"pageSize": pageSize, "includeArchived": includeArchived}
    if projectId:
        payload["projectId"] = projectId
    return await _call_conversation_service("ListConversations", payload)


@app.get("/conversations/{conversation_id}", dependencies=[Depends(_verify_auth)])
async def get_conversation(conversation_id: str) -> dict[str, Any]:
    return await _call_conversation_service("GetConversation", {"conversationId": conversation_id})


@app.post("/send", dependencies=[Depends(_verify_auth)])
async def send_message(body: SendMessageRequest) -> dict[str, Any]:
    if body.model and not body.asUser:
        raise HTTPException(status_code=400, detail="`model` is only supported when `asUser` is true.")
    if body.title and body.asUser:
        raise HTTPException(status_code=400, detail="`title` cannot be used when `asUser` is true.")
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
    return {"conversationId": body.conversationId, **result}


@app.post("/new", dependencies=[Depends(_verify_auth)])
async def new_conversation(body: NewConversationRequest) -> dict[str, Any]:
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

## 2. Enable in `~/.gemini/config/config.json`

Add `"external-relay": {"enabled": true}` under `"sidecars"` without setting `projectId`:

```json
"sidecars": {
  "external-relay": {
    "enabled": true
  }
}
```
