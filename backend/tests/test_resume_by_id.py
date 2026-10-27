import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.database import Database
from app.main import create_app
from app.services.claude_history_service import ClaudeHistoryService
from app.services.tmux_service import TmuxService
from app.services.user_service import UserService
from tests.fakes import FakeTmux
from tests.test_tmux_service import Recorder

ADMIN_PASSWORD = "a-secure-admin-password-value"
UUID_A = "0199abcd-1234-4abc-8def-0123456789ab"
UUID_B = "0199abcd-1234-4abc-8def-0123456789ac"


def _history(path: Path, entries: list[dict], age: timedelta = timedelta()) -> None:
    now = datetime.now(UTC)
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "collected_at": (now - age).isoformat(),
                "sessions": [
                    {
                        "session_id": "1",
                        "source_updated_at": now.isoformat(),
                        "truncated": False,
                        "messages": [],
                        **entry,
                    }
                    for entry in entries
                ],
            }
        )
    )


def test_service_returns_strict_uuid_only(tmp_path) -> None:
    path = tmp_path / "h.json"
    service = ClaudeHistoryService(str(path), 600, "codex")
    _history(path, [{"provider": "codex", "pane_id": "10", "provider_session_id": UUID_A}])
    assert service.provider_session_id("1") == UUID_A
    assert service.provider_session_id("2") is None
    _history(path, [{"provider": "codex", "provider_session_id": UUID_A.upper()}])
    assert service.provider_session_id("1") is None
    _history(path, [{"provider": "codex", "provider_session_id": 'x"; rm -rf ~'}])
    assert service.provider_session_id("1") is None
    _history(path, [{"provider": "codex"}])
    assert service.provider_session_id("1") is None
    _history(path, [{"provider": "claude", "provider_session_id": UUID_A}])
    assert service.provider_session_id("1") is None


def test_service_stale_file_and_ambiguous_panes_yield_none(tmp_path) -> None:
    path = tmp_path / "h.json"
    service = ClaudeHistoryService(str(path), 600, "codex")
    _history(
        path,
        [{"provider": "codex", "provider_session_id": UUID_A}],
        age=timedelta(seconds=3600),
    )
    assert service.provider_session_id("1") is None
    _history(
        path,
        [
            {"provider": "codex", "pane_id": "10", "provider_session_id": UUID_A},
            {"provider": "codex", "pane_id": "11", "provider_session_id": UUID_A},
        ],
    )
    assert service.provider_session_id("1") == UUID_A
    _history(
        path,
        [
            {"provider": "codex", "pane_id": "10", "provider_session_id": UUID_A},
            {"provider": "codex", "pane_id": "11", "provider_session_id": UUID_B},
        ],
    )
    assert service.provider_session_id("1") is None


@pytest.mark.parametrize(
    ("profile", "expected"),
    [
        ("claude", ("bash", "-l", "-c", 'exec claude --resume "$1"', "bash", UUID_A)),
        ("codex", ("bash", "-l", "-c", 'exec codex resume "$1"', "bash", UUID_A)),
    ],
)
def test_resume_with_id_passes_it_as_positional_argument(monkeypatch, profile, expected) -> None:
    recorder = Recorder(monkeypatch)
    asyncio.run(
        TmuxService("test").create_session(
            "demo", "/workspace", profile, resume=True, resume_id=UUID_A
        )
    )
    assert recorder.calls[0][-len(expected) :] == expected


def test_resume_without_id_or_without_resume_keeps_previous_behaviour(monkeypatch) -> None:
    recorder = Recorder(monkeypatch)
    service = TmuxService("test")
    asyncio.run(service.create_session("demo", "/workspace", "claude", resume=True))
    assert recorder.calls[0][-4:] == ("bash", "-l", "-c", "exec claude --resume")
    asyncio.run(
        service.create_session("demo", "/workspace", "claude", resume=False, resume_id=UUID_A)
    )
    assert recorder.calls[1][-4:] == ("bash", "-l", "-c", "exec claude")
    # Profilo senza resume per id: l'id viene ignorato.
    asyncio.run(
        service.create_session("demo", "/workspace", "antigravity", resume=True, resume_id=UUID_A)
    )
    assert UUID_A not in recorder.calls[2]


@pytest.mark.parametrize("bad", ['x"; rm -rf ~', UUID_A.upper(), "", UUID_A + "\n", "../x"])
def test_resume_rejects_invalid_id(monkeypatch, bad) -> None:
    recorder = Recorder(monkeypatch)
    with pytest.raises(ValueError):
        asyncio.run(
            TmuxService("test").create_session(
                "demo", "/workspace", "claude", resume=True, resume_id=bad
            )
        )
    assert recorder.calls == []


def test_list_sessions_exposes_pane_path_and_legacy_formats(monkeypatch) -> None:
    lines = (
        b"$3\t1\t2\tnode\t1700000000\t1699999000\t/home/u/my dir\tnome\tcon tab\n"
        b"$4\t0\t1\tbash\t1700000000\t1699999000\t\tsenza path\n"
        b"$5\t0\t1\tbash\t1700000000\t1699999000\tvecchio formato\n"
    )
    Recorder(monkeypatch, stdout=lines)
    sessions = asyncio.run(TmuxService("test").list_sessions())
    assert [(s.id, s.name, s.path) for s in sessions[:2]] == [
        ("3", "nome\tcon tab", "/home/u/my dir"),
        ("4", "senza path", None),
    ]
    assert sessions[2].name == "vecchio formato" and sessions[2].path is None


def _client(tmp_path: Path, **overrides) -> tuple[TestClient, FakeTmux, dict[str, str]]:
    settings = Settings(
        login_password="legacy-password-not-used",
        session_secret="test-session-secret-at-least-16",
        cookie_secure=False,
        cors_origins=["http://testserver"],
        database_path=str(tmp_path / "app.db"),
        database_auth_enabled=True,
        backups_root=str(tmp_path / "backups"),
        snapshots_root=str(tmp_path / "snapshots"),
        artifacts_root=str(tmp_path / "artifacts"),
        push_vapid_key_path=str(tmp_path / "vapid.pem"),
        session_profiles_path=str(tmp_path / "session-profiles.json"),
        **overrides,
    )
    fake = FakeTmux()
    client = TestClient(create_app(settings, fake))
    database = Database(settings.database_path)
    database.migrate("/app/alembic.ini")
    UserService(database.engine).bootstrap_admin("admin", ADMIN_PASSWORD)
    database.dispose()
    login = client.post(
        "/api/v1/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD}
    )
    assert login.status_code == 200
    return client, fake, {"X-CSRF-Token": login.json()["csrf_token"]}


def _make_agent(fake: FakeTmux, command: str) -> None:
    current = fake.sessions["1"]
    fake.sessions["1"] = type(current)(
        current.id, current.name, current.attached, current.windows, command,
        current.activity_at, path="/workspace/demo",
    )


def _archive_and_restore(client, fake, headers) -> dict:
    archived = client.post(
        "/api/v1/sessions/1/archive", headers=headers, json={"confirmed": True}
    )
    assert archived.status_code == 201
    restored = client.post(
        f"/api/v1/archives/{archived.json()['id']}/restore",
        headers=headers,
        json={"confirmed": True},
    )
    assert restored.status_code == 201
    return archived.json()


@pytest.mark.parametrize(
    ("command", "profile", "flag"),
    [("claude", "claude", "claude"), ("codex", "codex", "codex")],
)
def test_archive_saves_fresh_id_and_restore_passes_it(tmp_path, command, profile, flag) -> None:
    path = tmp_path / "history.json"
    _history(path, [{"provider": profile, "pane_id": "10", "provider_session_id": UUID_A}])
    overrides = {f"{flag}_history_enabled": True, f"{flag}_history_path": str(path)}
    client, fake, headers = _client(tmp_path, **overrides)
    _make_agent(fake, command)
    assert client.get("/api/v1/sessions").json()["sessions"][0]["path"] == "/workspace/demo"
    archive = _archive_and_restore(client, fake, headers)
    assert archive["provider_session_id"] == UUID_A
    assert fake.resume_ids[-1] == UUID_A
    assert fake.created[-1][2:] == (profile, True)


def test_archive_with_stale_history_has_no_id_and_restore_falls_back(tmp_path) -> None:
    path = tmp_path / "history.json"
    _history(
        path,
        [{"provider": "claude", "provider_session_id": UUID_A}],
        age=timedelta(hours=5),
    )
    client, fake, headers = _client(
        tmp_path, claude_history_enabled=True, claude_history_path=str(path)
    )
    _make_agent(fake, "claude")
    archive = _archive_and_restore(client, fake, headers)
    assert archive["provider_session_id"] is None
    assert fake.resume_ids[-1] is None


def test_archive_ignores_history_when_disabled(tmp_path) -> None:
    path = tmp_path / "history.json"
    _history(path, [{"provider": "claude", "provider_session_id": UUID_A}])
    client, fake, headers = _client(tmp_path, claude_history_path=str(path))
    _make_agent(fake, "claude")
    assert _archive_and_restore(client, fake, headers)["provider_session_id"] is None
