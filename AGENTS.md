# AGENTS.md

## Project Overview

`Call-Callback` is a lightweight `stdio` Model Context Protocol (MCP) callback bridge built with Python 3.11+ and managed by `uv`.

Its sole responsibility is to let Servant agents (OpenCode, Claude Code, Codex, or a secondary Antigravity instance) query recent Master Antigravity conversations (`list_conversations`) and deliver asynchronous callback messages (`chat`) back to a Master Antigravity conversation through the local `external-relay` Sidecar HTTP service (`http://127.0.0.1:18765`).

### Architecture & Module Layout

All package code lives under `src/call_callback/` grouped by functional domain:

- `src/call_callback/core/`
  - `paths.py`: Resolves cross-platform `config_dir` (`platformdirs.user_config_path("Call-Callback", appauthor=False)`) and daily temp `log_dir` (`Path(tempfile.gettempdir()) / "call-callback" / "logs"`), with CLI/env overrides (`CALL_CALLBACK_CONFIG_DIR`, `CALL_CALLBACK_LOG_DIR`) and `0o700` POSIX permissions.
  - `config.py` & `templates/config.example.yaml`: Loads strict YAML config (`config.yaml`, `extra="forbid"`), initializes defaults from package templates on first run, and applies `CALL_CALLBACK_*` env overrides before Pydantic validation.
  - `templates/relay.py`: Canonical `external-relay` Sidecar FastAPI script (synced with `docs/sidecar.md` and `skills/ccb-master/references/sidecar-setup.md`).
  - `logging.py`: Appends structured JSONL audit entries directly to date-named files (`call-callback-YYYY-MM-DD.log`) with Bearer token redaction and `0o600` POSIX permissions.
- `src/call_callback/relay/`
  - `client.py`: `RelayClient` wrapping `external-relay` (`/health`, `/conversations`, `/send`) with pooled `httpx.AsyncClient` lifecycle management, loopback-restricted `tokenFile` discovery, automatic `401` token refresh + replay, jittered exponential backoff retries (`Retry-After` aware) with `idempotencyKey`, and prompt/header sanitization (`[Servant Callback]`).
- `src/call_callback/server/`
  - `mcp_tools.py`: `create_mcp_server()` registering `list_conversations` and `chat` on `mcp.server.mcpserver.MCPServer` with `lifespan` cleanup and non-blocking audit log writes.
  - `cli.py`: `argparse` entrypoint supporting default `stdio` transport, `paths` (`--no-init`), `doctor`, and `--version`.
- `src/call_callback/__init__.py` & `__main__.py`: Re-export `main` for `call-callback` script and `python -m call_callback`.

## Setup Commands

- Install/sync project environment (requires `uv` and Python >= 3.11):
  ```powershell
  uv sync
  ```
- On Windows PowerShell, always set UTF-8 output before running Python commands:
  ```powershell
  $env:PYTHONUTF8=1
  ```
- Never use raw `python` or `pip`; always invoke tools via `uv run` (or `uv run --no-sync` when a local MCP process locks `.venv\Scripts\call-callback.exe`) or `uvx`.

## Development Workflow

- Run the `stdio` MCP server:
  ```powershell
  uv run call-callback
  ```
- Inspect resolved config file, temp log directory, and relay URL:
  ```powershell
  uv run call-callback paths
  ```
- Diagnose `external-relay` health, auth, and connectivity:
  ```powershell
  uv run call-callback doctor
  ```
- Interactive MCP inspection via MCP Inspector:
  ```powershell
  npx @modelcontextprotocol/inspector uv --directory . run call-callback
  ```

### Critical `stdio` Invariant

- **NEVER write logs, banners, or print statements to `stdout`** when running in `stdio` mode—`stdout` is exclusively reserved for MCP JSON-RPC frames. Audit records must only be written via `write_audit_log()`.

## Testing Instructions

- Run the full test suite (`pytest` with `asyncio_mode = "auto"` configured in `pyproject.toml`):
  ```powershell
  $env:PYTHONUTF8=1; uv run --no-sync pytest -v
  ```
- Run a specific test file:
  ```powershell
  $env:PYTHONUTF8=1; uv run --no-sync pytest tests/test_relay_client.py -v
  ```
- Test files and conventions:
  - `tests/test_paths_config_logging.py`: Path precedence, template initialization, strict config validation, env overrides, date-split JSONL audit logging with secret redaction.
  - `tests/test_relay_client.py`: Conversation normalization, `pageSize` forwarding, ISO timestamp sorting, `auto` resolution, backoff/429 retries, `401` token discovery/refresh, `tokenFile` trust boundaries, prompt sanitization.
  - `tests/test_mcp_chat.py`: `MCPServer` tool registration/execution, validation errors, `paths` / `doctor` CLI commands, and Sidecar doc/template sync verification.
  - Always inject `httpx.MockTransport` via `http_client` in unit tests, and pass an isolated `default_token_path` or explicit `token` in `RelayConfig` so tests never touch the developer's local `relay-token.txt`.

## Code Style Guidelines

- Python 3.11+ features are expected: `StrEnum`, `datetime.UTC`, `X | Y` type unions, `from __future__ import annotations`.
- **MCP SDK (`mcp>=2.3.0`)**:
  - Use `from mcp.server.mcpserver import MCPServer` (not legacy `FastMCP`).
  - Raise `from mcp.server.mcpserver.exceptions import ToolError` for user-facing validation or delivery failures so MCP clients receive the full error text instead of a generic `UnexpectedToolError`.
  - In tests calling `mcp.call_tool(...)`, inspect `CallToolResult.structured_content` (snake_case).
- Lint before finishing any change:
  ```powershell
  uv run --no-sync ruff check src tests
  ```
  (Configured in `pyproject.toml`: `line-length = 100`, `target-version = "py311"`, rules `E`, `F`, `I`, `UP`, `B`.)

## Build and Packaging

- Build source distribution and wheel for PyPI (`uv_build` backend):
  ```powershell
  uv build
  ```
- Verify bundled package templates (`call_callback/core/templates/config.example.yaml`, `relay.py`) are included inside the wheel:
  ```powershell
  uv run python -m zipfile -l dist\call_callback-0.1.0-py3-none-any.whl
  ```

## Project-Specific Gotchas

- **Loopback Proxy Bypass**: In `RelayClient`, `httpx.AsyncClient` must set `trust_env=False` when targeting loopback hosts (`127.0.0.1`, `localhost`, `::1`); otherwise Windows system proxies intercept loopback requests and fail with `502 Bad Gateway`.
- **Timeout Alignment**: `RelayConfig.timeout_seconds` defaults to `35.0` so it exceeds Sidecar's `30.0s` `agentapi` subprocess timeout and avoids premature client retries.
- **Windows Concurrent Temp Logs**: `core/logging.py` opens `call-callback-YYYY-MM-DD.log` directly in append mode rather than using `TimedRotatingFileHandler`, preventing file-rename lock errors when multiple `uvx` processes run concurrently on Windows.
- **Git Safety**: Never run `git add`, `git commit`, or `git push` automatically without explicit user approval.
