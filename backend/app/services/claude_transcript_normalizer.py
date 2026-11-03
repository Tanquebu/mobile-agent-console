import json
import os
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

MAX_SOURCE_BYTES = 16 * 1024 * 1024
MAX_MESSAGES = 500
MAX_MESSAGE_CHARS = 32 * 1024

# AskUserQuestion is a structured Q&A menu: its tool_use input (question,
# options) and matching tool_result (the answer) are already plain
# conversational text, unlike generic tool I/O (Bash/Edit/Read/...), which
# ADR 007 deliberately keeps out of the history to avoid leaking file or
# command content. Without this carve-out, both the question and the answer
# vanish from the history (no "text" content block on either side), leaving
# a confusing gap right where the reader most needs continuity.
#
# SendUserFile shares the same rationale: its input contains a list of file
# paths and an optional caption that are explicitly addressed to the user
# (the tool's whole purpose is delivery, not internal processing).  Like
# AskUserQuestion, including this information does not reopen the generic
# tool I/O boundary of ADR 007 point 3 — it is user-facing content, not
# command or file body content.
ASK_USER_QUESTION_TOOL = "AskUserQuestion"
SEND_USER_FILE_TOOL = "SendUserFile"


def utc_timestamp(value: float | None = None) -> str:
    instant = datetime.fromtimestamp(value, UTC) if value is not None else datetime.now(UTC)
    return instant.isoformat()


def read_tail(path: Path) -> tuple[list[str], bool]:
    size = path.stat().st_size
    start = max(0, size - MAX_SOURCE_BYTES)
    with path.open("rb") as handle:
        handle.seek(start)
        raw = handle.read(MAX_SOURCE_BYTES)
    if start:
        separator = raw.find(b"\n")
        raw = raw[separator + 1 :] if separator >= 0 else b""
    return raw.decode("utf-8", errors="ignore").splitlines(), start > 0


def _record_ask_user_question_ids(record: dict[str, object]) -> tuple[str, ...]:
    if record.get("type") != "assistant":
        return ()
    message = record.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, list):
        return ()
    ids: list[str] = []
    for item in content:
        if (
            isinstance(item, dict)
            and item.get("type") == "tool_use"
            and item.get("name") == ASK_USER_QUESTION_TOOL
            and isinstance(item.get("id"), str)
        ):
            ids.append(item["id"])
    return tuple(ids)


def _ask_user_question_text(item: dict[str, object]) -> str | None:
    tool_input = item.get("input")
    questions = tool_input.get("questions") if isinstance(tool_input, dict) else None
    if not isinstance(questions, list):
        return None
    blocks = []
    for question in questions:
        if not isinstance(question, dict):
            continue
        text = question.get("question")
        if not isinstance(text, str) or not text.strip():
            continue
        header = question.get("header")
        lines = [f"{header}: {text}" if isinstance(header, str) and header else text]
        options = question.get("options")
        if isinstance(options, list):
            lines.extend(
                f"- {option['label']}"
                for option in options
                if isinstance(option, dict) and isinstance(option.get("label"), str)
            )
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks) if blocks else None


def _send_user_file_text(item: dict[str, object]) -> str | None:
    tool_input = item.get("input")
    if not isinstance(tool_input, dict):
        return None
    files = tool_input.get("files")
    caption = tool_input.get("caption")
    file_paths = [f for f in (files or []) if isinstance(f, str) and f.strip()]
    if not file_paths:
        return None
    parts: list[str] = []
    if isinstance(caption, str) and caption.strip():
        parts.append(caption.strip())
    # Each path on its own paragraph so the frontend renders a separate card.
    for path in file_paths:
        parts.append(f"[file] {path.strip()}")
    return "\n\n".join(parts)

def _tool_names(record: dict[str, object]) -> str | None:
    if (
        record.get("type") != "assistant"
        or record.get("isSidechain") is True
        or record.get("isMeta") is True
    ):
        return None
    message = record.get("message")
    if not isinstance(message, dict) or message.get("role") != "assistant":
        return None
    content = message.get("content")
    if not isinstance(content, list):
        return None
    names = [
        item["name"]
        for item in content
        if isinstance(item, dict)
        and item.get("type") == "tool_use"
        and isinstance(item.get("name"), str)
        and item["name"]
    ]
    return ", ".join(dict.fromkeys(names)) if names else None


def text_content(record: dict[str, object], ask_ids: frozenset[str] = frozenset()) -> tuple[str, str] | None:
    record_type = record.get("type")
    if (
        record_type not in {"user", "assistant"}
        or record.get("isSidechain") is True
        or record.get("isMeta") is True
    ):
        return None
    message = record.get("message")
    if not isinstance(message, dict):
        return None
    role = message.get("role")
    if role not in {"user", "assistant"} or role != record_type:
        return None
    content = message.get("content")
    if isinstance(content, str):
        parts = [content]
    elif isinstance(content, list):
        parts = [
            item["text"]
            for item in content
            if isinstance(item, dict)
            and item.get("type") == "text"
            and isinstance(item.get("text"), str)
        ]
        if not parts and role == "assistant":
            for item in content:
                if (
                    isinstance(item, dict)
                    and item.get("type") == "tool_use"
                    and item.get("name") == ASK_USER_QUESTION_TOOL
                ):
                    synthesized = _ask_user_question_text(item)
                    if synthesized:
                        parts.append(synthesized)
                elif (
                    isinstance(item, dict)
                    and item.get("type") == "tool_use"
                    and item.get("name") == SEND_USER_FILE_TOOL
                ):
                    synthesized = _send_user_file_text(item)
                    if synthesized:
                        parts.append(synthesized)
        elif not parts and role == "user":
            for item in content:
                if (
                    isinstance(item, dict)
                    and item.get("type") == "tool_result"
                    and item.get("tool_use_id") in ask_ids
                    and isinstance(item.get("content"), str)
                ):
                    parts.append(item["content"])
    else:
        return None
    text = "\n".join(part for part in parts if part.strip()).strip()
    return (role, text) if text else None


@dataclass(frozen=True, slots=True)
class TranscriptEntry:
    """Contributo compatto di una singola riga del transcript.

    `content`/`role`/`kind` sono il candidato messaggio calcolato con ask_ids
    vuoti (gia' troncato a MAX_MESSAGE_CHARS, `cut` indica che lo era).
    `results` contiene i tool_result stringa di un record user senza testo, da
    risolvere in `assemble` contro gli ask_ids dell'intera finestra.
    """

    ask_ids: tuple[str, ...]
    ident: str | None
    timestamp: str | None
    role: str | None
    content: str | None
    kind: str
    cut: bool
    results: tuple[tuple[str, str], ...]
    chars: int


def _pending_tool_results(record: dict[str, object]) -> tuple[tuple[str, str], ...]:
    # Replica le condizioni con cui text_content considera i tool_result di un
    # record user: nessun blocco "text" nel contenuto.
    if (
        record.get("type") != "user"
        or record.get("isSidechain") is True
        or record.get("isMeta") is True
    ):
        return ()
    message = record.get("message")
    if not isinstance(message, dict) or message.get("role") != "user":
        return ()
    content = message.get("content")
    if not isinstance(content, list):
        return ()
    if any(
        isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str)
        for item in content
    ):
        return ()
    return tuple(
        (item["tool_use_id"], item["content"])
        for item in content
        if isinstance(item, dict)
        and item.get("type") == "tool_result"
        and isinstance(item.get("tool_use_id"), str)
        and isinstance(item.get("content"), str)
    )


def parse_line(text: str) -> TranscriptEntry | None:
    """Analizza una sola riga; dipende solo dal suo testo. None se irrilevante."""
    try:
        record = json.loads(text)
    except json.JSONDecodeError:
        return None
    if not isinstance(record, dict):
        return None
    ask_ids = _record_ask_user_question_ids(record)
    identifier = record.get("uuid")
    timestamp = record.get("timestamp")
    valid = isinstance(identifier, str) and bool(identifier) and isinstance(timestamp, str)
    role: str | None = None
    content: str | None = None
    kind = "message"
    cut = False
    results: tuple[tuple[str, str], ...] = ()
    if valid:
        normalized = text_content(record)
        if normalized is None:
            names = _tool_names(record)
            if names is not None:
                role, content, kind = "assistant", names, "activity"
            else:
                results = _pending_tool_results(record)
        else:
            role, content = normalized
        if content is not None and len(content) > MAX_MESSAGE_CHARS:
            content = content[:MAX_MESSAGE_CHARS]
            cut = True
    if not ask_ids and content is None and not results:
        return None
    chars = (len(content) if content is not None else 0) + sum(len(c) for _, c in results)
    return TranscriptEntry(
        ask_ids=ask_ids,
        ident=identifier if valid else None,
        timestamp=timestamp if valid else None,
        role=role,
        content=content,
        kind=kind,
        cut=cut,
        results=results,
        chars=chars,
    )


def assemble(entries: list[TranscriptEntry], truncated: bool, mtime: float) -> dict[str, object]:
    """Applica la logica dipendente dall'insieme delle righe della finestra."""
    ask_ids: set[str] = set()
    for entry in entries:
        ask_ids.update(entry.ask_ids)
    candidates: list[tuple[TranscriptEntry, str, str, str]] = []
    for entry in entries:
        if entry.content is not None:
            assert entry.role is not None
            candidates.append((entry, entry.role, entry.content, entry.kind))
            truncated = truncated or entry.cut
        elif entry.results:
            parts = [content for tool_id, content in entry.results if tool_id in ask_ids]
            text = "\n".join(part for part in parts if part.strip()).strip()
            if not text:
                continue
            if len(text) > MAX_MESSAGE_CHARS:
                text = text[:MAX_MESSAGE_CHARS]
                truncated = True
            candidates.append((entry, "user", text, "message"))
    if len(candidates) > MAX_MESSAGES:
        candidates = candidates[-MAX_MESSAGES:]
        truncated = True
    messages = [
        {
            "id": entry.ident,
            "role": role,
            "content": content,
            "timestamp": entry.timestamp,
            "kind": kind,
            # Nessun blocco "text" dopo l'ultima attivita': il tool e' ancora
            # in corso o in attesa di conferma. Segnale di solo stato (nessun
            # contenuto aggiuntivo), coerente col confine ADR 007.
            "pending": False,
        }
        for entry, role, content, kind in candidates
    ]
    if messages and messages[-1]["kind"] == "activity":
        messages[-1]["pending"] = True
    return {
        "source_updated_at": utc_timestamp(mtime),
        "truncated": truncated,
        "messages": messages,
    }


def normalize_transcript(path: Path) -> dict[str, object]:
    lines, truncated = read_tail(path)
    entries = [entry for line in lines if (entry := parse_line(line)) is not None]
    return assemble(entries, truncated, path.stat().st_mtime)


def atomic_json_write(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".claude-history-", dir=path.parent)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, separators=(",", ":"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
