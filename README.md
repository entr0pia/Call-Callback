# Call and Callback

[![PyPI version](https://img.shields.io/pypi/v/Call-Callback.svg)](https://pypi.org/project/Call-Callback/)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://pypi.org/project/Call-Callback/)
[![License: GPL-3.0-or-later](https://img.shields.io/badge/license-GPL--3.0--or--later-green.svg)](https://github.com/entr0pia/Call-Callback/blob/main/LICENSE)

**English** | [简体中文](https://github.com/entr0pia/Call-Callback/blob/main/README.zh-CN.md)

A lightweight `stdio` MCP callback bridge enabling Servant agents to query recent Antigravity sessions and deliver asynchronous callbacks back to wake the Master Antigravity session.

## How It Works

![How Call-Callback Works](https://raw.githubusercontent.com/entr0pia/Call-Callback/main/docs/architecture.png)

1. **Antigravity Sidecar (`external-relay`)**: Managed directly by Antigravity Desktop as a global Sidecar (defaulting to `http://127.0.0.1:18765`), it inherits Antigravity's live runtime credentials (`ANTIGRAVITY_LS_ADDRESS` and `ANTIGRAVITY_CSRF_TOKEN`) and exposes authenticated local HTTP endpoints (`/health`, `/conversations`, `/send`). External Servant agents only talk to the `Call-Callback` `stdio` MCP server, which bypasses system proxies on loopback and automatically reads/refreshes the Sidecar Bearer token from `/health`—keeping internal Antigravity credentials isolated.
2. **Conversation Query & `agentapi` Wakeup**: When a Servant calls `list_conversations`, `external-relay` queries Antigravity's `ConversationService/ListConversations` via `ANTIGRAVITY_LS_ADDRESS`. When a Servant calls `chat`, `external-relay` invokes Antigravity's built-in `agentapi send-message --as-user -- <conversation_id> <prompt>` (unwrapping `agentapi.BAT` directly to `language_server.exe agentapi` on Windows so multi-line messages are preserved) to inject the `[Servant Callback]` payload and wake the Master session asynchronously.

## Prerequisites

- [`uv`](https://docs.astral.sh/uv/) installed (Python 3.11+ required)
- Antigravity Desktop installed and running

## Quick Start

### 1. Install Companion Skills

Install the companion skills for both the Master and Servant agents:

```bash
npx skills add https://github.com/entr0pia/Call-Callback
```

Alternatively, manually copy `skills/ccb-master` and `skills/ccb-servant` to your agent's global skills directory (e.g., `~/.agents/skills/`):

| Skill | Target Agent | Purpose |
|---|---|---|
| [`ccb-master`](https://github.com/entr0pia/Call-Callback/blob/main/skills/ccb-master/SKILL.md) | Master (Antigravity) | Deploy/verify the `external-relay` Sidecar, attach callback context when dispatching tasks, and resume Servant sessions on callback |
| [`ccb-servant`](https://github.com/entr0pia/Call-Callback/blob/main/skills/ccb-servant/SKILL.md) | Servant (OpenCode, Codex, etc.) | Configure `call-callback` MCP and guide when and how to send callbacks back to Master |

### 2. Prompt for the Master Agent (Antigravity)

```text
Please install and enable the external-relay Sidecar locally, and verify the local callback service is running properly.
```

> For manual Sidecar installation details, see [docs/sidecar.md](https://github.com/entr0pia/Call-Callback/blob/main/docs/sidecar.md).

### 3. Prompt for the Servant Agent

Send this to the Servant agent you want to connect (OpenCode, Claude Code, Codex, or another Antigravity instance):

```text
Please install and configure the call-callback local stdio MCP server launched via `uvx Call-Callback` (or `uvx --from git+https://github.com/entr0pia/Call-Callback Call-Callback` to install from GitHub), then call `list_conversations` to verify connectivity.
```

> If configuring on a secondary Antigravity instance, restart Antigravity App after updating the MCP config for it to take effect.

## MCP Tools

- `list_conversations(limit=20, run_state="")`: Lists recent Antigravity conversations sorted by update time descending, with optional filtering by `RUN_STATE_RUNNING` or `RUN_STATE_IDLE` (forwards `pageSize` to the Sidecar so conversations beyond 20 entries are not missed).
- `chat(message, conversation_id="", sender="", session_id="", kind="reply")`: Delivers a message to the target Master conversation and wakes it up. Leaving `conversation_id` empty binds the sole running conversation; `kind` accepts `result`, `question`, `progress`, or `reply`; passing `sender` and `session_id` allows Master to resume the same Servant session on follow-up turns; returns `truncated` to indicate if the body exceeded the max length.

## Configuration & Logs

### 1. Inspect Paths & Diagnostics

```powershell
uvx Call-Callback paths
uvx Call-Callback doctor
```

- **Configuration File**: Generated automatically from the built-in template on first run in your platform's standard user config directory (use `paths --no-init` to inspect read-only):
  - Windows: `%LOCALAPPDATA%\Call-Callback\config.yaml`
  - macOS: `~/Library/Application Support/Call-Callback/config.yaml`
  - Linux: `~/.config/Call-Callback/config.yaml`
- **Audit Logs**: Appended daily as JSONL files under the system temp directory at `call-callback/logs/call-callback-YYYY-MM-DD.log`, with Bearer tokens automatically redacted and automatic cleanup via OS temp rules.

### 2. `config.yaml` Reference

```yaml
relay:
  url: "http://127.0.0.1:18765"
  # Leave empty to auto-read from /health tokenFile or default Sidecar path and refresh on 401
  token: ""
  token_file: ""
  timeout_seconds: 35.0
  max_retries: 3
  retry_base_seconds: 0.5

callback:
  default_conversation_id: "auto"
  max_message_chars: 4000
```

| Key | Type | Default | Description |
|---|---|---|---|
| `relay.url` | `string` | `"http://127.0.0.1:18765"` | HTTP URL of the `external-relay` Sidecar; loopback hosts bypass system proxies by default |
| `relay.token` | `string` | `""` | Static Bearer token; leave empty to auto-discover and refresh automatically on `401` |
| `relay.token_file` | `string` | `""` | Custom token file path; when empty, discovered via `/health` (trusted local loopback paths only) or falls back to `~/.gemini/antigravity/sidecar_data/external-relay/data/relay-token.txt` |
| `relay.timeout_seconds` | `float` | `35.0` | Per-request HTTP timeout in seconds (> 0; defaults above Sidecar's 30s subprocess timeout to avoid premature retries) |
| `relay.max_retries` | `int` | `3` | Maximum retry attempts on network errors, `429`, or `5xx` responses (with jittered backoff and `idempotencyKey` deduplication) |
| `relay.retry_base_seconds` | `float` | `0.5` | Base delay in seconds for exponential backoff retries (> 0) |
| `callback.default_conversation_id` | `string` | `"auto"` | Default target when `chat` omits `conversation_id`; `"auto"` binds the sole `RUN_STATE_RUNNING` session |
| `callback.max_message_chars` | `int` | `4000` | Maximum callback body characters (minimum 100); longer messages are truncated with `truncated: true` |

### 3. Environment Variable Overrides

Environment variables take precedence over `config.yaml`, and CLI flags take highest precedence:

- `CALL_CALLBACK_RELAY_URL`: Overrides `relay.url`
- `CALL_CALLBACK_RELAY_TOKEN`: Overrides `relay.token`
- `CALL_CALLBACK_RELAY_TOKEN_FILE`: Overrides `relay.token_file`
- `CALL_CALLBACK_TIMEOUT_SECONDS`: Overrides `relay.timeout_seconds`
- `CALL_CALLBACK_MAX_RETRIES`: Overrides `relay.max_retries`
- `CALL_CALLBACK_RETRY_BASE_SECONDS`: Overrides `relay.retry_base_seconds`
- `CALL_CALLBACK_CONVERSATION_ID`: Overrides `callback.default_conversation_id`
- `CALL_CALLBACK_MAX_MESSAGE_CHARS`: Overrides `callback.max_message_chars`
- `CALL_CALLBACK_CONFIG_DIR`: Overrides the config directory
- `CALL_CALLBACK_LOG_DIR`: Overrides the temp log directory
