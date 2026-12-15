---
name: ccb-servant
description: Guide a Servant agent (OpenCode, Claude Code, Codex, or a secondary Antigravity instance) to install/configure the call-callback stdio MCP server and decide when and how to call list_conversations and chat to communicate back to an Antigravity Master session. Make sure to use this skill whenever configuring call-callback MCP in OpenCode, Claude Code, Codex, or Antigravity, or whenever a Servant agent needs to report results, send progress updates, or ask clarifying questions back to Master.
---

# Call-Callback Servant Guide (`ccb-servant`)

You are acting as a **Servant**（从智能体）executing work delegated by an Antigravity **Master**（主智能体）conversation. Because Master may have ended its turn to wait asynchronously, the `call-callback` MCP server lets you query Master Antigravity conversations (`list_conversations`) and wake Master back up (`chat`) without handling internal Antigravity credentials yourself.

## 1. Configure `call-callback` MCP (If Not Already Loaded)

First check if `list_conversations` and `chat` are already available in your MCP tools. If they are, skip straight to Section 2.

Otherwise, configure a local `stdio` MCP server launched via `uvx Call-Callback` (no auth token configuration needed—`Call-Callback` automatically discovers and refreshes the local `external-relay` token from `http://127.0.0.1:18765/health`):

- **OpenCode** (`~/.config/opencode/opencode.json` or project `opencode.json`):
  ```json
  {
    "mcp": {
      "call-callback": {
        "type": "local",
        "command": ["uvx", "Call-Callback"],
        "enabled": true,
        "environment": { "PYTHONUTF8": "1" }
      }
    }
  }
  ```
- **Standard `mcpServers` clients** (Antigravity `~/.gemini/config/mcp_config.json`, Claude Code, etc.):
  ```json
  {
    "mcpServers": {
      "call-callback": {
        "command": "uvx",
        "args": ["Call-Callback"],
        "env": { "PYTHONUTF8": "1" }
      }
    }
  }
  ```
  If configuring on a Servant Antigravity App instance itself, remind the user to restart Antigravity App for the new MCP server to load.

Verify setup by calling `list_conversations(limit=5)`. If it fails with connection refused on `18765`, inform the user to enable **External Agent Relay** in Antigravity's **Automations** panel.

## 2. When to Communicate with Master

Call `chat` deliberately so Master's context stays clean and actionable:

| Situation | `kind` | Behavior |
|---|---|---|
| **Blocked / Ambiguous requirement** (missing spec, destructive action, conflicting design choice, missing access) | `"question"` | Ask immediately rather than guessing. State the specific decision needed and options, then stop your turn and wait for Master to resume your Servant session. |
| **Long task milestone** (multi-minute build, large migration checkpoint) | `"progress"` | Send at most at major phase boundaries so Master knows work is alive—never spam step-by-step chatter. |
| **Task completed or halted with findings** | `"result"` | Deliver a concise summary: core outcome, changed file paths, exact test/check results, and any remaining caveats or log paths. |

**Important**: Do not use `chat` to message your own active conversation if you are already the Master session.

## 3. How to Call `list_conversations` and `chat`

1. **Resolve the target Master `conversation_id`**:
   - Always prefer the explicit `conversation_id` given in Master's dispatch prompt.
   - If none was given or you are unsure, call `list_conversations(limit=10)` first and inspect `title`, `run_state`, and `update_time` to pick the right Master session. Why: leaving `conversation_id` empty defaults to `"auto"`, which only succeeds when *exactly one* Antigravity session has `RUN_STATE_RUNNING` (a waiting Master session is often `RUN_STATE_IDLE`).
2. **Identify yourself for follow-up turns (`sender` & `session_id`)**:
   - Always pass `sender` (e.g., `"opencode"`, `"codex"`, `"claude"`) and your own active `session_id` / thread ID if your runtime exposes one (`[A-Za-z0-9._:/@-]{1,128}`). Master relies on `session_id` to append follow-up instructions to this exact Servant conversation via CLI `resume`.
3. **Keep `message` focused**:
   - Summarize changes and verification results concisely (default limit is 4000 chars; if `chat` returns `"truncated": true`, follow up or point to a file/log path). Point to modified files or log paths rather than pasting raw multi-hundred-line terminal dumps.

### Example Calls

Asking a clarifying question:
```json
{
  "conversation_id": "053a3554-57dd-45bd-81ea-add5a469c082",
  "sender": "opencode",
  "session_id": "ses_abc123",
  "kind": "question",
  "message": "Found two auth middlewares (`jwt.py` and `session.py`). Which one should `/api/export` enforce?"
}
```

Delivering final results:
```json
{
  "conversation_id": "053a3554-57dd-45bd-81ea-add5a469c082",
  "sender": "opencode",
  "session_id": "ses_abc123",
  "kind": "result",
  "message": "Implemented `/api/export` using `jwt.py`.\n- Changed: `src/routes/export.py`, `tests/test_export.py`\n- Tests: `uv run pytest tests/test_export.py -v` -> 4 passed."
}
```
