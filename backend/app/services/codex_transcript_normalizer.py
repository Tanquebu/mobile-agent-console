"""Vista testuale dei rollout Codex; nessun ragionamento o contenuto tool."""

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .claude_transcript_normalizer import (
    MAX_MESSAGE_CHARS,
    MAX_MESSAGES,
    read_tail,
    utc_timestamp,
)


@dataclass(frozen=True, slots=True)
class CodexEntry:
    """Messaggio estratto da una riga (gia' troncato a MAX_MESSAGE_CHARS)."""

    ident: str
    role: str
    content: str
    timestamp: str
    cut: bool
    chars: int


def parse_line(line: str) -> CodexEntry | None:
    """Analizza una sola riga del rollout; None se non e' un messaggio."""
    try:
        record = json.loads(line)
    except json.JSONDecodeError:
        return None
    if not isinstance(record, dict) or record.get("type") != "response_item":
        return None
    payload = record.get("payload")
    timestamp = record.get("timestamp")
    if not isinstance(payload, dict) or not isinstance(timestamp, str):
        return None
    try:
        if datetime.fromisoformat(timestamp).tzinfo is None:
            return None
    except ValueError:
        return None
    if payload.get("type") != "message" or payload.get("role") not in ("user", "assistant"):
        return None
    # Le notifiche duplicate event_msg e i record compaction non sono messaggi.
    # I canali analysis e i messaggi indirizzati ai tool restano esclusi.
    if payload.get("channel") not in (None, "final", "commentary"):
        return None
    if payload.get("recipient") not in (None, "all"):
        return None
    content = payload.get("content")
    if not isinstance(content, list):
        return None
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
        return None
    cut = len(text) > MAX_MESSAGE_CHARS
    if cut:
        text = text[:MAX_MESSAGE_CHARS]
    return CodexEntry(
        ident=hashlib.sha256(line.encode()).hexdigest(),
        role=payload["role"],
        content=text,
        timestamp=timestamp,
        cut=cut,
        chars=len(text),
    )


def assemble(entries: list[CodexEntry], truncated: bool, mtime: float) -> dict[str, object]:
    """Applica MAX_MESSAGES e costruisce il risultato (dizionari nuovi a ogni chiamata)."""
    if any(entry.cut for entry in entries):
        truncated = True
    if len(entries) > MAX_MESSAGES:
        entries = entries[-MAX_MESSAGES:]
        truncated = True
    messages = [
        {
            "id": entry.ident,
            "role": entry.role, "content": entry.content, "timestamp": entry.timestamp,
            "kind": "message", "pending": False,
        }
        for entry in entries
    ]
    return {
        "source_updated_at": utc_timestamp(mtime),
        "truncated": truncated,
        "messages": messages,
    }


def normalize_transcript(path: Path) -> dict[str, object]:
    lines, truncated = read_tail(path)
    entries = [entry for line in lines if (entry := parse_line(line)) is not None]
    return assemble(entries, truncated, path.stat().st_mtime)
