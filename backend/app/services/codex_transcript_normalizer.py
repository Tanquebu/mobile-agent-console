"""Vista testuale dei rollout Codex; nessun ragionamento o contenuto tool."""

import hashlib
import json
from datetime import datetime
from pathlib import Path

from .claude_transcript_normalizer import (
    MAX_MESSAGE_CHARS,
    MAX_MESSAGES,
    read_tail,
    utc_timestamp,
)


def normalize_transcript(path: Path) -> dict[str, object]:
    lines, truncated = read_tail(path)
    messages = []
    for line in lines:
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(record, dict) or record.get("type") != "response_item":
            continue
        payload = record.get("payload")
        timestamp = record.get("timestamp")
        if not isinstance(payload, dict) or not isinstance(timestamp, str):
            continue
        try:
            if datetime.fromisoformat(timestamp).tzinfo is None:
                continue
        except ValueError:
            continue
        if payload.get("type") != "message" or payload.get("role") not in ("user", "assistant"):
            continue
        # Le notifiche duplicate event_msg e i record compaction non sono messaggi.
        # I canali analysis e i messaggi indirizzati ai tool restano esclusi.
        if payload.get("channel") not in (None, "final", "commentary"):
            continue
        if payload.get("recipient") not in (None, "all"):
            continue
        content = payload.get("content")
        if not isinstance(content, list):
            continue
        parts = []
        for part in content:
            if not isinstance(part, dict) or part.get("type") not in ("input_text", "output_text"):
                continue
            text = part.get("text")
            if not isinstance(text, str) or not text.strip():
                continue
            if payload["role"] == "user" and text.lstrip().startswith((
                "# AGENTS.md instructions", "<environment_context>",
                "<turn_aborted>", "<subagent_notification>",
            )):
                continue
            parts.append(text)
        text = "\n\n".join(parts).strip()
        if not text:
            continue
        if len(text) > MAX_MESSAGE_CHARS:
            text = text[:MAX_MESSAGE_CHARS]
            truncated = True
        messages.append({
            "id": hashlib.sha256(line.encode()).hexdigest(),
            "role": payload["role"], "content": text, "timestamp": timestamp,
            "kind": "message", "pending": False,
        })
    if len(messages) > MAX_MESSAGES:
        messages = messages[-MAX_MESSAGES:]
        truncated = True
    return {
        "source_updated_at": utc_timestamp(path.stat().st_mtime),
        "truncated": truncated,
        "messages": messages,
    }
