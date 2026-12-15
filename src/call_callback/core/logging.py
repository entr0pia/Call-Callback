"""Date-split audit logging into the system temporary directory."""

from __future__ import annotations

import json
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from call_callback.core.paths import AppPaths

_BEARER_RE = re.compile(r"(?i)(bearer\s+)\S+")
_HEADER_KEY_RE = re.compile(r"(?i)(x-relay-token\s*[:=]\s*)\S+")


def _redact_secrets(text: str) -> str:
    if not text:
        return ""
    masked = _BEARER_RE.sub(r"\1[REDACTED]", text)
    return _HEADER_KEY_RE.sub(r"\1[REDACTED]", masked)


def _clean_field(value: str, fallback: str = "") -> str:
    cleaned = " ".join(value.replace("\r", " ").replace("\n", " ").split())
    return cleaned or fallback


def write_audit_log(
    paths: AppPaths,
    *,
    conversation_id: str,
    sender: str,
    session_id: str,
    kind: str,
    delivered: bool,
    attempts: int,
    message: str,
    error: str = "",
    now: datetime | None = None,
) -> Path:
    """Append a structured JSONL callback audit record to today's temp log file.

    Writing directly to a date-named file avoids cross-process rename lock errors
    on Windows when multiple uvx stdio servers run concurrently, and never touches stdout.
    """
    timestamp = now or datetime.now(UTC)
    paths.ensure_dirs()
    log_file = paths.log_file_for(timestamp.astimezone().date())

    preview = message.strip().replace("\r\n", "\n")
    if len(preview) > 500:
        preview = preview[:497].rstrip() + "..."

    record: dict[str, Any] = {
        "ts": timestamp.isoformat(),
        "conversation_id": _clean_field(conversation_id),
        "sender": _clean_field(sender, "servant"),
        "session_id": _clean_field(session_id),
        "kind": _clean_field(kind, "reply"),
        "delivered": delivered,
        "attempts": attempts,
        "error": _redact_secrets(error),
        "message_preview": preview,
    }
    with log_file.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    if os.name != "nt":
        try:
            os.chmod(log_file, 0o600)
        except OSError:
            pass
    return log_file
