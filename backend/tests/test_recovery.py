from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.services.tmux_service import TmuxError, TmuxSession
from tests.fakes import FakeTmux
from tests.test_api import (
    PASSWORD,
    SECRET,
    login_admin,
    migrated_database_with_admin,
)


def setup(tmp_path):
    fake = FakeTmux()
    fake.directory = str(tmp_path)
    settings = Settings(
        login_password=PASSWORD, session_secret=SECRET, cookie_secure=False,
        cors_origins=["http://testserver"], allowed_roots=[str(tmp_path)],
        database_path=migrated_database_with_admin(tmp_path), database_auth_enabled=True,
        session_profiles_path=str(tmp_path / "profiles.json"),
        artifacts_root=str(tmp_path / "artifacts"),
        attachments_root=str(tmp_path / "attachments"),
        push_vapid_key_path=str(tmp_path / "vapid.pem"),
    )
    client = TestClient(create_app(settings, fake))
    headers = {"X-CSRF-Token": login_admin(client)}
    return client, fake, headers, settings


def entries(client):
    response = client.get("/api/v1/recovery")
    assert response.status_code == 200, response.text
    return response.json()["sessions"]


def test_service_sessions_are_never_added_to_recovery(tmp_path):
    client, fake, _, _ = setup(tmp_path)
    fake.sessions["2"] = TmuxSession(
        "2", "automated", False, 1, "bash", datetime.now(UTC), service_only=True
    )
    fake.sessions["1"] = TmuxSession("1", "main", False, 1, "bash", datetime.now(UTC))
    assert [item["name"] for item in entries(client)] == ["main"]

    fake.sessions.clear()
    assert [(item["name"], item["alive"]) for item in entries(client)] == [("main", False)]


def test_disappearance_restart_restore_and_dismiss(tmp_path):
    client, fake, headers, settings = setup(tmp_path)
    live = entries(client)[0]
    assert live["alive"]
    fake.sessions.clear()  # OOM kills the only pane.
    dead = entries(client)[0]
    assert not dead["alive"]
    # The registry survives replacement of the stateless backend.
    client = TestClient(create_app(settings, fake))
    headers = {"X-CSRF-Token": login_admin(client)}
    assert entries(client)[0]["id"] == live["id"]
    response = client.post(f'/api/v1/recovery/{dead["id"]}/restore',
                           json={"confirmed": True}, headers=headers)
    assert response.status_code == 201, response.text
    assert response.json() == {"accepted": True, "session_id": next(iter(fake.sessions))}
    assert fake.created[-1] == ("demo", str(tmp_path), "shell", True)
    assert all(item["id"] != dead["id"] for item in entries(client))
    fake.sessions.clear()
    dead = entries(client)[0]
    assert client.request("DELETE", f'/api/v1/recovery/{dead["id"]}',
                          json={"confirmed": True}, headers=headers).status_code == 204
    assert entries(client) == []


@pytest.mark.parametrize("missing_directory", ["", None, "relative/path"])
def test_missing_directory_preserves_last_valid_path_for_restore(tmp_path, missing_directory):
    client, fake, headers, _ = setup(tmp_path)
    live = entries(client)[0]
    # A real cwd change must still be recorded before the terminal exits.
    directory = tmp_path / "working"
    directory.mkdir()
    fake.directory = str(directory)
    assert entries(client)[0]["directory"] == str(directory)
    fake.directory = missing_directory
    observed = entries(client)[0]
    assert observed["id"] == live["id"]
    assert observed["alive"]
    assert observed["directory"] == str(directory)
    fake.sessions.clear()
    dead = entries(client)[0]
    assert not dead["alive"]
    response = client.post(f'/api/v1/recovery/{dead["id"]}/restore',
                           json={"confirmed": True}, headers=headers)
    assert response.status_code == 201, response.text
    assert fake.created[-1] == ("demo", str(directory), "shell", True)


@pytest.mark.parametrize("missing_directory", ["", None, "relative/path"])
def test_first_observation_waits_for_valid_directory(tmp_path, missing_directory):
    client, fake, _, _ = setup(tmp_path)
    fake.directory = missing_directory
    assert entries(client) == []
    fake.directory = str(tmp_path)
    assert entries(client)[0]["directory"] == str(tmp_path)


def test_explicit_closure_and_archive_are_not_recoverable(tmp_path):
    client, fake, headers, _ = setup(tmp_path)
    entries(client)
    assert client.request("DELETE", "/api/v1/sessions/1", headers=headers,
                          json={"confirmed": True}).status_code == 204
    assert entries(client) == []
    fake.sessions["2"] = TmuxSession("2", "other", False, 1, "bash", datetime.now(UTC))
    entries(client)
    assert client.post("/api/v1/sessions/2/archive", headers=headers,
                       json={"confirmed": True}).status_code == 201
    assert entries(client) == []


def test_guards_failure_and_reused_numeric_id(tmp_path):
    client, fake, headers, _ = setup(tmp_path)
    item = entries(client)[0]
    url = f'/api/v1/recovery/{item["id"]}'
    assert client.post(url + "/restore", json={"confirmed": True}).status_code == 403
    assert client.post(url + "/restore", headers=headers,
                       json={"confirmed": False}).status_code == 400
    assert client.post(url + "/restore", headers=headers,
                       json={"confirmed": True}).status_code == 409
    assert client.request("DELETE", url, headers=headers,
                          json={"confirmed": True}).status_code == 409
    fake.sessions["1"] = TmuxSession("1", "replacement", False, 1, "bash",
                                     datetime.now(UTC), created_at=datetime.now(UTC) + timedelta(seconds=20))
    rows = entries(client)
    assert len(rows) == 2
    assert not next(row for row in rows if row["id"] == item["id"])["alive"]
    fake.duplicate_name = True
    assert client.post(url + "/restore", headers=headers,
                       json={"confirmed": True}).status_code == 409
    assert len(entries(client)) == 2
    async def unavailable():
        raise TmuxError("unavailable")
    fake.list_sessions = unavailable
    assert client.get("/api/v1/recovery").status_code == 503


def test_provider_resume_id_retained_and_yolo_not_restored(tmp_path):
    import json

    from app.services.session_profile_service import SessionProfileService

    client, fake, _, settings = setup(tmp_path)
    history = tmp_path / "codex.json"
    settings.codex_history_enabled = True
    settings.codex_history_path = str(history)
    provider_id = "12345678-1234-1234-1234-123456789abc"
    history.write_text(json.dumps({"version": 1, "collected_at": datetime.now(UTC).isoformat(),
        "sessions": [{"session_id": "1", "provider": "codex", "provider_session_id": provider_id}]}))
    SessionProfileService(settings.session_profiles_path).set("1", "codex")
    client = TestClient(create_app(settings, fake))
    headers = {"X-CSRF-Token": login_admin(client)}
    assert entries(client)[0]["provider_session_id"] == provider_id
    history.unlink()
    assert entries(client)[0]["provider_session_id"] == provider_id
    fake.sessions.clear()
    dead = entries(client)[0]
    assert client.post(f'/api/v1/recovery/{dead["id"]}/restore', headers=headers,
                       json={"confirmed": True}).status_code == 201
    assert fake.resume_ids[-1] == provider_id
    SessionProfileService(settings.session_profiles_path).set("1", "opencode_yolo")
    assert entries(client)[0]["profile"] == "opencode"


def test_directory_revalidated_and_viewer_cannot_mutate(tmp_path):
    from app.database import Database
    from app.services.user_service import UserService

    client, fake, headers, settings = setup(tmp_path)
    entries(client)
    fake.sessions.clear()
    dead = entries(client)[0]
    (tmp_path / "restricted").mkdir()
    settings.allowed_roots = [str(tmp_path / "restricted")]
    client = TestClient(create_app(settings, fake))
    headers = {"X-CSRF-Token": login_admin(client)}
    url = f'/api/v1/recovery/{dead["id"]}/restore'
    assert client.post(url, headers=headers, json={"confirmed": True}).status_code == 400
    assert len(entries(client)) == 1
    db = Database(settings.database_path)
    UserService(db.engine).create("reader", "reader-long-password", "viewer")
    db.dispose()
    result = client.post("/api/v1/auth/login", json={"username": "reader", "password": "reader-long-password"})
    assert result.status_code == 200
    assert client.post(url, headers={"X-CSRF-Token": result.json()["csrf_token"]},
                       json={"confirmed": True}).status_code == 403


def test_background_observation_without_open_browser(tmp_path, monkeypatch):
    import threading

    from app.services.recovery_service import RecoveryService

    _, fake, _, settings = setup(tmp_path)
    observed = threading.Event()
    original = RecoveryService.observe

    def observe(self, keys, values):
        original(self, keys, values)
        observed.set()

    monkeypatch.setattr(RecoveryService, "observe", observe)
    with TestClient(create_app(settings, fake)):
        assert observed.wait(timeout=10)
    client = TestClient(create_app(settings, fake))
    login_admin(client)
    fake.sessions.clear()
    assert entries(client)[0]["alive"] is False
