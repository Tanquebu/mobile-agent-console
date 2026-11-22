from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import inspect

from app.config import Settings
from app.database import Database
from app.main import create_app
from app.services.user_service import UserService
from tests.fakes import FakeTmux


def _bootstrapped_client(tmp_path: Path) -> tuple[TestClient, FakeTmux, dict[str, str]]:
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
    )
    fake = FakeTmux()
    client = TestClient(create_app(settings, fake))
    database = Database(settings.database_path)
    database.migrate("/app/alembic.ini")
    users = UserService(database.engine)
    users.bootstrap_admin("admin", "a-secure-bootstrap-password")
    database.dispose()
    logged_in = client.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": "a-secure-bootstrap-password"},
    )
    assert logged_in.status_code == 200
    headers = {"X-CSRF-Token": logged_in.json()["csrf_token"]}
    return client, fake, headers


def test_database_migrates_to_head_and_is_reentrant(tmp_path: Path) -> None:
    database_path = tmp_path / "private" / "app.db"
    database = Database(str(database_path))
    database.migrate("/app/alembic.ini")
    database.migrate("/app/alembic.ini")
    database.check()

    assert database_path.is_file()
    assert database_path.stat().st_mode & 0o777 == 0o600
    assert database_path.parent.stat().st_mode & 0o777 == 0o700
    tables = set(inspect(database.engine).get_table_names())
    assert tables == {
        "alembic_version",
        "app_metadata",
        "archived_sessions",
        "attachments",
        "audit_events",
        "favorites",
        "hidden_sessions",
        "recoverable_sessions",
        "push_subscriptions",
        "users",
    }
    database.dispose()


def test_database_auth_bootstrap_and_login(tmp_path: Path) -> None:
    database_path = tmp_path / "auth" / "app.db"
    database = Database(str(database_path))
    database.migrate("/app/alembic.ini")
    users = UserService(database.engine)
    assert users.bootstrap_admin("admin", "a-secure-bootstrap-password")
    assert not users.bootstrap_admin("other", "another-secure-password")
    assert users.authenticate("admin", "wrong") is None
    assert users.authenticate("missing", "a-secure-bootstrap-password") is None
    assert users.authenticate("admin", "a-secure-bootstrap-password") is not None
    database.dispose()

    settings = Settings(
        login_password="legacy-password-not-used",
        session_secret="test-session-secret-at-least-16",
        cookie_secure=False,
        cors_origins=["http://testserver"],
        database_path=str(database_path),
        database_auth_enabled=True,
        backups_root=str(tmp_path / "backups"),
        snapshots_root=str(tmp_path / "snapshots"),
        push_vapid_key_path=str(tmp_path / "vapid.pem"),
    )
    fake = FakeTmux()
    client = TestClient(create_app(settings, fake))
    logged_in = client.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": "a-secure-bootstrap-password"},
    )
    assert logged_in.status_code == 200
    assert logged_in.json()["role"] == "admin"
    csrf = logged_in.json()["csrf_token"]
    headers = {"X-CSRF-Token": csrf}
    assert client.get("/api/v1/backups").json() == {"backups": []}
    created_backup = client.post("/api/v1/backups", headers=headers)
    assert created_backup.status_code == 201
    backup = created_backup.json()
    assert len(backup["sha256"]) == 64
    assert backup["files"] == 1
    assert client.get("/api/v1/backups").json()["backups"][0]["id"] == backup["id"]
    downloaded = client.get(f"/api/v1/backups/{backup['id']}/download")
    assert downloaded.status_code == 200
    assert downloaded.headers["content-type"] == "application/zip"
    for username, role in (("operator", "operator"), ("viewer", "viewer")):
        created = client.post(
            "/api/v1/users",
            headers=headers,
            json={
                "username": username,
                "password": f"a-secure-{username}-password",
                "role": role,
            },
        )
        assert created.status_code == 201
    assert len(client.get("/api/v1/users").json()["users"]) == 3

    viewer = TestClient(create_app(settings, FakeTmux()))
    viewer_login = viewer.post(
        "/api/v1/auth/login",
        json={"username": "viewer", "password": "a-secure-viewer-password"},
    )
    viewer_headers = {"X-CSRF-Token": viewer_login.json()["csrf_token"]}
    assert viewer.get("/api/v1/sessions").status_code == 200
    assert viewer.get("/api/v1/users").status_code == 403
    assert viewer.get("/api/v1/backups").status_code == 403
    assert viewer.post(
        "/api/v1/sessions/1/keys", headers=viewer_headers, json={"key": "Enter"}
    ).status_code == 403

    operator = TestClient(create_app(settings, FakeTmux()))
    operator_login = operator.post(
        "/api/v1/auth/login",
        json={"username": "operator", "password": "a-secure-operator-password"},
    )
    operator_headers = {"X-CSRF-Token": operator_login.json()["csrf_token"]}
    assert operator.post(
        "/api/v1/sessions/1/keys", headers=operator_headers, json={"key": "Enter"}
    ).status_code == 202
    assert operator.get("/api/v1/users").status_code == 403
    assert operator.post("/api/v1/backups", headers=operator_headers).status_code == 403
    assert client.request(
        "DELETE",
        f"/api/v1/backups/{backup['id']}",
        headers=headers,
        json={"confirmed": True},
    ).status_code == 204
    assert client.get("/api/v1/backups").json() == {"backups": []}

    archived = client.post(
        "/api/v1/sessions/1/archive",
        headers=headers,
        json={
            "confirmed": True,
            "agent_session_name": "Autenticazione mobile",
            "summary": "Correzione del redirect dopo il login.",
        },
    )
    assert archived.status_code == 201
    archive = archived.json()
    assert archive["name"] == "demo"
    assert archive["profile"] == "shell"
    assert archive["agent_session_name"] == "Autenticazione mobile"
    assert archive["summary"] == "Correzione del redirect dopo il login."
    assert archive["archived_by"] == "admin"
    assert "1" not in fake.sessions
    assert client.get("/api/v1/archives").json()["archives"][0]["id"] == archive["id"]
    assert client.get("/api/v1/archives").json()["archives"][0]["summary"] == archive["summary"]
    assert viewer.get("/api/v1/archives").status_code == 200
    restored = client.post(
        f"/api/v1/archives/{archive['id']}/restore",
        headers=headers,
        json={"confirmed": True},
    )
    assert restored.status_code == 201
    assert restored.json() == {"accepted": True, "session_id": next(iter(fake.sessions))}
    assert fake.created[-1] == ("demo", "/workspace", "shell", True)
    assert client.get("/api/v1/archives").json() == {"archives": []}

    visible_session_id = next(iter(fake.sessions))
    hidden = client.post(
        f"/api/v1/sessions/{visible_session_id}/visibility", headers=headers, json={"hidden": True}
    )
    assert hidden.status_code == 200
    assert client.get("/api/v1/sessions").json()["sessions"][0]["hidden"] is True
    assert viewer.post(
        f"/api/v1/sessions/{visible_session_id}/visibility", headers=viewer_headers, json={"hidden": False}
    ).status_code == 403
    restored_visibility = client.post(
        f"/api/v1/sessions/{visible_session_id}/visibility", headers=headers, json={"hidden": False}
    )
    assert restored_visibility.status_code == 200
    assert client.get("/api/v1/sessions").json()["sessions"][0]["hidden"] is False
    assert any(item.name == "demo" for item in fake.sessions.values())

    live_id = next(item.id for item in fake.sessions.values() if item.name == "demo")
    archived_again = client.post(
        f"/api/v1/sessions/{live_id}/archive",
        headers=headers,
        json={"confirmed": True},
    ).json()
    assert client.request(
        "DELETE",
        f"/api/v1/archives/{archived_again['id']}",
        headers=headers,
        json={"confirmed": True},
    ).status_code == 204
    assert client.get("/api/v1/archives").json() == {"archives": []}

    assert client.post(
        "/api/v1/users/viewer/status",
        headers=headers,
        json={"active": False},
    ).status_code == 200
    assert viewer.get("/api/v1/sessions").status_code == 401
    assert client.post(
        "/api/v1/users/admin/status",
        headers=headers,
        json={"active": False},
    ).status_code == 409
    assert client.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": "legacy-password-not-used"},
    ).status_code == 401
    assert viewer.get("/api/v1/audit").status_code in {401, 403}
    audit_response = client.get("/api/v1/audit")
    assert audit_response.status_code == 200
    events = audit_response.json()["events"]
    assert any(
        event["actor"] == "admin"
        and event["action"] == "POST /api/v1/sessions/{session_id}/archive"
        and event["outcome"] == 201
        for event in events
    )
    assert any(
        event["actor"] == "admin"
        and event["action"] == "LOGIN"
        and event["outcome"] == 401
        for event in events
    )
    assert all("password" not in str(event).lower() for event in events)


def test_archive_and_restore_opencode_session(tmp_path: Path) -> None:
    # L'unione chiusa dei profili include "opencode" (IMP-OC-01): l'archivio
    # deve accettarlo, riconoscerlo dal comando osservato e ripristinarlo
    # senza `--continue` (lo store delle conversazioni e' globale per utente,
    # vedi IMP-OC-00).
    client, fake, headers = _bootstrapped_client(tmp_path)
    created = client.post(
        "/api/v1/sessions",
        headers=headers,
        json={"name": "OpenCode Agent", "directory": "/workspace", "profile": "opencode"},
    )
    assert created.status_code == 201
    session_id = next(
        item.id for item in fake.sessions.values() if item.name == "OpenCode Agent"
    )

    archived = client.post(
        f"/api/v1/sessions/{session_id}/archive",
        headers=headers,
        json={"confirmed": True},
    )
    assert archived.status_code == 201
    archive = archived.json()
    assert archive["profile"] == "opencode"
    assert session_id not in fake.sessions

    restored = client.post(
        f"/api/v1/archives/{archive['id']}/restore",
        headers=headers,
        json={"confirmed": True},
    )
    assert restored.status_code == 201
    assert fake.created[-1] == ("OpenCode Agent", "/workspace", "opencode", True)
    assert any(
        item.name == "OpenCode Agent" and item.current_command == "opencode"
        for item in fake.sessions.values()
    )


def test_favorites_crud_cycle_and_idempotent_create(tmp_path: Path) -> None:
    client, _fake, headers = _bootstrapped_client(tmp_path)

    assert client.get("/api/v1/favorites").json() == {"favorites": []}

    first = client.post(
        "/api/v1/favorites",
        headers=headers,
        json={"path": "/workspace/README.md", "label": "Readme"},
    )
    assert first.status_code == 201
    favorite = first.json()
    assert favorite["path"] == "/workspace/README.md"
    assert favorite["label"] == "Readme"
    assert favorite["added_by"] == "admin"
    assert favorite["id"]
    assert favorite["added_at"]
    assert favorite["kind"] == "file"

    # Stesso path, stesso utente: la creazione deve essere idempotente, non
    # un duplicato (la stella in PreviewModal e' un toggle).
    second = client.post(
        "/api/v1/favorites",
        headers=headers,
        json={"path": "/workspace/README.md", "label": "Etichetta diversa"},
    )
    assert second.status_code == 201
    assert second.json()["id"] == favorite["id"]

    listed = client.get("/api/v1/favorites").json()["favorites"]
    assert len(listed) == 1
    assert listed[0]["id"] == favorite["id"]

    deleted = client.request(
        "DELETE", f"/api/v1/favorites/{favorite['id']}", headers=headers
    )
    assert deleted.status_code == 200
    assert deleted.json() == {"accepted": True}

    assert client.get("/api/v1/favorites").json() == {"favorites": []}

    missing = client.request(
        "DELETE", f"/api/v1/favorites/{favorite['id']}", headers=headers
    )
    assert missing.status_code == 404
    not_found = client.request(
        "DELETE", "/api/v1/favorites/does-not-exist", headers=headers
    )
    assert not_found.status_code == 404


def test_favorites_directory_kind(tmp_path: Path) -> None:
    """Una directory può essere aggiunta ai preferiti con kind='dir'."""
    client, _fake, headers = _bootstrapped_client(tmp_path)

    res = client.post(
        "/api/v1/favorites",
        headers=headers,
        json={"path": "/workspace/src", "label": "Sorgenti", "kind": "dir"},
    )
    assert res.status_code == 201
    fav = res.json()
    assert fav["kind"] == "dir"
    assert fav["path"] == "/workspace/src"

    # kind non valido deve essere rifiutato
    bad = client.post(
        "/api/v1/favorites",
        headers=headers,
        json={"path": "/workspace/other", "kind": "symlink"},
    )
    assert bad.status_code == 422


def test_favorites_are_isolated_per_user(tmp_path: Path) -> None:
    client, _fake, headers = _bootstrapped_client(tmp_path)
    created_user = client.post(
        "/api/v1/users",
        headers=headers,
        json={
            "username": "second-admin",
            "password": "a-secure-second-admin-password",
            "role": "operator",
        },
    )
    assert created_user.status_code == 201

    other = TestClient(client.app)
    other_login = other.post(
        "/api/v1/auth/login",
        json={"username": "second-admin", "password": "a-secure-second-admin-password"},
    )
    assert other_login.status_code == 200
    other_headers = {"X-CSRF-Token": other_login.json()["csrf_token"]}

    own = client.post(
        "/api/v1/favorites",
        headers=headers,
        json={"path": "/workspace/admin-only.md"},
    )
    assert own.status_code == 201

    other_created = other.post(
        "/api/v1/favorites",
        headers=other_headers,
        json={"path": "/workspace/other-only.md"},
    )
    assert other_created.status_code == 201

    admin_list = client.get("/api/v1/favorites").json()["favorites"]
    other_list = other.get("/api/v1/favorites").json()["favorites"]
    assert [item["path"] for item in admin_list] == ["/workspace/admin-only.md"]
    assert [item["path"] for item in other_list] == ["/workspace/other-only.md"]

    # Un utente non puo' cancellare il preferito di un altro: il delete
    # risponde 404, come per un id davvero inesistente.
    cross_delete = other.request(
        "DELETE", f"/api/v1/favorites/{own.json()['id']}", headers=other_headers
    )
    assert cross_delete.status_code == 404
    assert client.get("/api/v1/favorites").json()["favorites"]


def test_favorites_require_csrf_and_active_session(tmp_path: Path) -> None:
    client, _fake, headers = _bootstrapped_client(tmp_path)

    # GET funziona con la sola sessione attiva, senza CSRF.
    assert client.get("/api/v1/favorites").status_code == 200

    # Nessun cookie di sessione: sia la lettura sia le mutazioni sono negate.
    anonymous = TestClient(client.app)
    assert anonymous.get("/api/v1/favorites").status_code == 401
    assert (
        anonymous.post(
            "/api/v1/favorites", json={"path": "/workspace/nope.md"}
        ).status_code
        == 401
    )

    # Sessione attiva ma senza header CSRF: le mutazioni sono rifiutate.
    no_csrf_post = client.post("/api/v1/favorites", json={"path": "/workspace/nope.md"})
    assert no_csrf_post.status_code == 403
    assert client.get("/api/v1/favorites").json() == {"favorites": []}

    created = client.post(
        "/api/v1/favorites", headers=headers, json={"path": "/workspace/nope.md"}
    )
    assert created.status_code == 201
    no_csrf_delete = client.request(
        "DELETE", f"/api/v1/favorites/{created.json()['id']}"
    )
    assert no_csrf_delete.status_code == 403
