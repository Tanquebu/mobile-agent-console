#!/usr/bin/env python3
"""Collector opt-in Codex: solo transcript aperti dai processi dei pane tmux."""
import argparse
import importlib.util
import json
import re
import sqlite3
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from app.services.claude_transcript_normalizer import atomic_json_write, utc_timestamp
from app.services.codex_transcript_normalizer import normalize_transcript

spec = importlib.util.spec_from_file_location(
    "provider_states", Path(__file__).with_name("provider-session-state-collector.py")
)
provider_states = importlib.util.module_from_spec(spec)
spec.loader.exec_module(provider_states)
MAX_OUTPUT_BYTES = 1536 * 1024
ROLLOUT_UUID = re.compile(
    r"-([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})$"
)


def open_transcript(pid: str, root: Path, proc_root: Path = Path("/proc")) -> Path | None:
    # Solo il processo del pane: un discendente potrebbe essere un subagent.
    if not pid.isdigit():
        return None
    try:
        paths = {
            descriptor.resolve() for descriptor in (proc_root / pid / "fd").iterdir()
            if descriptor.resolve().suffix == ".jsonl"
            and descriptor.resolve().is_relative_to(root.resolve())
        }
    except OSError:
        return None
    return next(iter(paths)) if len(paths) == 1 else None


def visible_transcript(pane: dict[str, str], root: Path, socket_file: str) -> Path | None:
    """Fallback TUI con daemon: corrispondenza testuale unica, mai ultimo per cwd.

    Nessun binding persistente: a ogni giro si ricontrolla lo schermo corrente,
    così /new e /resume invalidano naturalmente l'associazione precedente.
    """
    if not pane["pane_id"].isdigit():
        return None
    result = subprocess.run(
        ["tmux", "-S", socket_file, "capture-pane", "-p", "-J", "-t", "%" + pane["pane_id"]],
        capture_output=True, text=True, timeout=5, check=False,
    )
    if result.returncode:
        return None
    # Usa solo righe lunghe: footer, prompt vuoto e chrome non identificano chat.
    lines = [re.sub(r"\s+", " ", line.strip(" •›❯─│ ").removesuffix("…")) for line in result.stdout.splitlines()]
    lines = [line for line in lines if len(line) >= 60]
    if not lines:
        return None
    try:
        with sqlite3.connect((root.parent / "state_5.sqlite").as_uri() + "?mode=ro", uri=True, timeout=0.5) as db:
            rows = db.execute(
                "SELECT rollout_path FROM threads WHERE cwd = ? AND source IN ('cli', 'vscode', 'exec')",
                (pane["cwd"],),
            ).fetchmany(257)
    except sqlite3.Error:
        return None
    if len(rows) > 256:
        return None
    matches = []
    for (filename,) in rows:
        path = Path(filename).resolve()
        if not path.is_relative_to(root.resolve()) or path.suffix != ".jsonl":
            continue
        try:
            normalized = normalize_transcript(path)
        except FileNotFoundError:
            # Lo store conserva riferimenti a rollout eliminati o migrati.
            continue
        except OSError:
            # Un candidato illeggibile impedisce di dimostrare l'unicità.
            return None
        texts = [re.sub(r"\s+", " ", item["content"]) for item in normalized["messages"]]
        if any(line in text for line in lines for text in texts):
            matches.append(path)
            if len(matches) > 1:
                return None
    return matches[0] if len(matches) == 1 else None


def collect(args: argparse.Namespace) -> dict[str, object]:
    sessions = []
    for pane in provider_states.run_tmux(args.tmux_socket_file):
        if "codex" not in pane["command"]:
            continue
        path = open_transcript(pane["pid"], Path(args.codex_sessions_root))
        if path is None:
            path = visible_transcript(pane, Path(args.codex_sessions_root), args.tmux_socket_file)
        if path is None:
            continue
        try:
            normalized = normalize_transcript(path)
        except OSError:
            continue
        entry = {
            "session_id": pane["session_id"], "pane_id": pane["pane_id"],
            "provider": "codex", **normalized,
        }
        # UUID del thread = suffisso del nome del rollout; se non combacia
        # il campo viene omesso (niente dato piuttosto che dato sbagliato).
        match = ROLLOUT_UUID.search(path.stem)
        if match:
            entry["provider_session_id"] = match.group(1).lower()
        sessions.append(entry)
    payload = {"version": 1, "collected_at": utc_timestamp(), "sessions": sessions}
    while len(json.dumps(payload, ensure_ascii=False).encode()) > MAX_OUTPUT_BYTES:
        candidates = [item for item in sessions if item["messages"]]
        if not candidates:
            break
        largest = max(candidates, key=lambda item: len(item["messages"]))
        largest["messages"].pop(0)
        largest["truncated"] = True
    return payload


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True)
    parser.add_argument("--tmux-socket-file", required=True)
    parser.add_argument("--codex-sessions-root", required=True)
    args = parser.parse_args()
    atomic_json_write(Path(args.output), collect(args))


if __name__ == "__main__":
    main()
