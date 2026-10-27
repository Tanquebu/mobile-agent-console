import argparse
import importlib.util
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

from app.services.claude_history_service import ClaudeHistoryService
from app.services.codex_transcript_normalizer import normalize_transcript
from app.services.tmux_service import TmuxPane
from tests.test_api import client_and_fake, login


def record(role, text, **extra):
    return {"type": "response_item", "timestamp": datetime.now(UTC).isoformat(),
            "payload": {"type": "message", "role": role,
                        "content": [{"type": "input_text" if role == "user" else "output_text", "text": text}], **extra}}


def write_rollout(path, records):
    path.write_text("\n".join(json.dumps(item) for item in records) + "\n")


def test_codex_normalizer_excludes_private_records_and_duplicate_events(tmp_path):
    path = tmp_path / "rollout.jsonl"
    write_rollout(path, [
        record("system", "secret"), record("developer", "secret"),
        record([], "secret"),
        {**record("user", "invalid timestamp"), "timestamp": "invalid"},
        record("user", "# AGENTS.md instructions for /workspace\nsecret"),
        record("user", "<environment_context>secret</environment_context>"),
        record("user", "Domanda"),
        record("assistant", "secret", channel="analysis"),
        record("assistant", "secret", recipient="python"),
        {"type": "response_item", "payload": {"type": "reasoning", "summary": "secret"}},
        {"type": "response_item", "payload": {"type": "function_call_output", "output": "secret"}},
        {"type": "event_msg", "payload": {"type": "agent_message", "message": "Risposta"}},
        record("assistant", "Aggiornamento", phase="commentary"),
        record("assistant", "Risposta", phase="final_answer"),
    ])
    with path.open("a") as handle:
        handle.write('{"partial":')
    result = normalize_transcript(path)
    assert [m["content"] for m in result["messages"]] == ["Domanda", "Aggiornamento", "Risposta"]
    assert not result["truncated"]
    assert normalize_transcript(path)["messages"] == result["messages"]


def test_codex_limits_are_visible_and_keep_latest(tmp_path):
    path = tmp_path / "rollout.jsonl"
    write_rollout(path, [record("user", str(i)) for i in range(501)] + [record("assistant", "x" * 40000)])
    result = normalize_transcript(path)
    assert result["truncated"]
    assert len(result["messages"]) == 500
    assert result["messages"][0]["content"] == "2"
    assert len(result["messages"][-1]["content"]) == 32768


def test_codex_api_auth_flag_provider_pane_and_staleness(tmp_path):
    path = tmp_path / "history.json"
    now = datetime.now(UTC).isoformat()
    payload = {"version": 1, "collected_at": now, "sessions": [
        {"session_id": "1", "pane_id": "10", "provider": "codex", "source_updated_at": now,
         "truncated": False, "messages": [{"id": "u1", "role": "user", "content": "Domanda", "timestamp": now}]}
    ]}
    path.write_text(json.dumps(payload))
    disabled, _ = client_and_fake(codex_history_path=str(path))
    assert disabled.get('/api/v1/sessions/1/codex-history').status_code == 401
    login(disabled)
    assert disabled.get('/api/v1/sessions/1/codex-history').status_code == 404
    enabled, fake = client_and_fake(codex_history_enabled=True, codex_history_path=str(path))
    login(enabled)
    assert enabled.get('/api/v1/config').json()['codex_history_enabled'] is True
    assert enabled.get('/api/v1/sessions/1/codex-history').status_code == 404
    current = fake.sessions['1']
    fake.sessions['1'] = type(current)(current.id, current.name, current.attached, current.windows, 'codex', current.activity_at)
    fake.panes['1'] = [TmuxPane('10', 0, 0, True, 'codex', '', 80, 24)]
    response = enabled.get('/api/v1/sessions/1/codex-history?pane_id=10')
    assert response.status_code == 200
    assert response.json()['messages'][0]['content'] == 'Domanda'
    assert enabled.get('/api/v1/sessions/1/codex-history?pane_id=11').status_code == 404
    assert enabled.get('/api/v1/sessions/1/codex-history?pane_id=x').status_code == 422
    assert enabled.get('/api/v1/sessions/not-an-id/codex-history').status_code == 404
    fake.panes['1'].append(TmuxPane('11', 0, 1, False, 'codex', '', 80, 24))
    assert enabled.get('/api/v1/sessions/1/codex-history').status_code == 404
    assert ClaudeHistoryService(str(path), 30).read('1') is None
    payload['collected_at'] = '2000-01-01T00:00:00Z'
    path.write_text(json.dumps(payload))
    assert enabled.get('/api/v1/sessions/1/codex-history?pane_id=10').status_code == 404
    assert enabled.get('/api/v1/sessions/1/output').status_code == 200


def load_collector():
    script = Path(__file__).resolve().parents[2] / 'deploy' / 'codex-history-collector.py'
    spec = importlib.util.spec_from_file_location('codex_history_collector_test', script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_daemon_matching_is_unique_and_handles_ellipsis_and_missing_rollouts(tmp_path, monkeypatch):
    collector = load_collector()
    root = tmp_path / 'sessions'
    root.mkdir()
    text = 'Questa domanda identifica la conversazione corrente senza usare la data del file o la directory da sola.'
    first = root / 'first.jsonl'
    second = root / 'second.jsonl'
    write_rollout(first, [record('user', text), record('assistant', 'Risposta')])
    write_rollout(second, [record('user', 'Una conversazione differente')])
    with sqlite3.connect(tmp_path / 'state_5.sqlite') as db:
        db.execute('CREATE TABLE threads (rollout_path TEXT, cwd TEXT, source TEXT)')
        db.executemany('INSERT INTO threads VALUES (?, ?, ?)', [(str(p), '/workspace', 'vscode') for p in [root / 'missing.jsonl', first, second]])
    pane = {'session_id': '1', 'pane_id': '10', 'pid': '100', 'command': 'codex', 'cwd': '/workspace'}
    def capture(argv, **kwargs):
        assert argv[-1] == '%10'
        return SimpleNamespace(returncode=0, stdout='› ' + text[:70] + '…\n› Ask Codex to do anything')
    monkeypatch.setattr(collector.subprocess, 'run', capture)
    assert collector.visible_transcript(pane, root, '/socket') == first
    write_rollout(second, [record('user', text)])
    assert collector.visible_transcript(pane, root, '/socket') is None
    monkeypatch.setattr(collector.subprocess, 'run', lambda *a, **k: SimpleNamespace(returncode=0, stdout='› Ask Codex to do anything'))
    assert collector.visible_transcript(pane, root, '/socket') is None


def test_collector_isolates_panes_and_limits_output(tmp_path, monkeypatch):
    collector = load_collector()
    path = tmp_path / 'rollout.jsonl'
    write_rollout(path, [record('user', 'Domanda'), record('assistant', 'Risposta')])
    panes = [{'session_id': '1', 'pane_id': '10', 'pid': '100', 'command': 'codex'}, {'session_id': '2', 'pane_id': '20', 'pid': '200', 'command': 'bash'}]
    monkeypatch.setattr(collector.provider_states, 'run_tmux', lambda _: panes)
    monkeypatch.setattr(collector, 'open_transcript', lambda *a: path)
    args = argparse.Namespace(tmux_socket_file='/socket', codex_sessions_root=str(tmp_path))
    result = collector.collect(args)
    assert len(result['sessions']) == 1
    assert result['sessions'][0]['pane_id'] == '10'
    # Nome senza suffisso UUID: il campo viene omesso.
    assert 'provider_session_id' not in result['sessions'][0]
    uuid = '0199ABCD-1234-4abc-8def-0123456789AB'
    named = tmp_path / f'rollout-2026-10-25T10-00-00-{uuid}.jsonl'
    write_rollout(named, [record('user', 'Domanda'), record('assistant', 'Risposta')])
    monkeypatch.setattr(collector, 'open_transcript', lambda *a: named)
    result = collector.collect(args)
    assert result['sessions'][0]['provider_session_id'] == uuid.lower()
    monkeypatch.setattr(collector, 'open_transcript', lambda *a: path)
    monkeypatch.setattr(collector, 'MAX_OUTPUT_BYTES', 500)
    result = collector.collect(args)
    assert result['sessions'][0]['truncated']
    assert len(json.dumps(result, ensure_ascii=False).encode()) <= 500


def test_open_transcript_rejects_external_paths_and_ambiguity(tmp_path):
    collector = load_collector()
    root = tmp_path / 'sessions'
    root.mkdir()
    fds = tmp_path / 'proc' / '100' / 'fd'
    fds.mkdir(parents=True)
    (fds / '1').symlink_to(tmp_path / 'private.jsonl')
    assert collector.open_transcript('100', root, tmp_path / 'proc') is None
    (fds / '2').symlink_to(root / 'one.jsonl')
    assert collector.open_transcript('100', root, tmp_path / 'proc') == root / 'one.jsonl'
    (fds / '3').symlink_to(root / 'two.jsonl')
    assert collector.open_transcript('100', root, tmp_path / 'proc') is None
