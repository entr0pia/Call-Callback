"""Date-split audit logging into the system temporary directory."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from call_callback.core.paths import AppPaths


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
        "conversation_id": conversation_id,
        "sender": sender or "external-agent",
        "session_id": session_id,
        "kind": kind,
        "delivered": delivered,
        "attempts": attempts,
        "error": error,
        "message_preview": preview,
    }
    with log_file.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    return log_file
