import json
from datetime import UTC, datetime, timedelta

from app.services.storage_inventory_service import StorageInventoryService


def payload():
    return {"schema_version":1,"collected_at":datetime.now(UTC).isoformat(),
            "total_bytes":100,"free_bytes":10,"projects":[{"name":"project-a",
            "bytes":10,"dependency_bytes":5,"activity":"needs_review"}],"jobs":[]}


def test_inventory_contract_and_staleness(tmp_path):
    path=tmp_path/"snapshot.json";path.write_text(json.dumps(payload()))
    service=StorageInventoryService(path)
    assert service.read() is not None
    assert service.read(now=datetime.now(UTC)+timedelta(days=3)).stale
    data=payload();data["projects"][0]["path"]="/private/path"
    path.write_text(json.dumps(data));assert service.read() is None


def test_invalid_size_future_and_credentials_rejected(tmp_path):
    path=tmp_path/"snapshot.json";service=StorageInventoryService(path)
    assert service.read() is None
    data=payload();data["collected_at"]=(datetime.now(UTC)+timedelta(days=1)).isoformat()
    path.write_text(json.dumps(data));assert service.read() is None
    data=payload();data["jobs"]=[{"label":"Archive","state":"ok","url":"https://user:secret@example.invalid"}]
    path.write_text(json.dumps(data));assert service.read() is None
    path.write_bytes(b" "*1048577);assert service.read() is None


def test_endpoint_requires_admin_and_does_not_accept_paths(tmp_path):
    from fastapi.testclient import TestClient

    from app.config import Settings
    from app.main import create_app
    from tests.fakes import FakeTmux
    settings=Settings(login_password="a-long-test-password",session_secret="a-long-test-session-secret",
                      disk_space_path=str(tmp_path/"disk-space.json"),cookie_secure=False)
    client=TestClient(create_app(settings,FakeTmux()))
    assert client.get("/api/v1/storage-inventory").status_code==401
    assert client.post("/api/v1/auth/login",json={"password":"a-long-test-password"}).status_code==200
    path=tmp_path/"storage-inventory.json";path.write_text(json.dumps(payload()))
    response=client.get("/api/v1/storage-inventory?path=/etc/passwd")
    assert response.status_code==200
    assert response.json()["projects"][0]["name"]=="project-a"


def test_viewer_cannot_read_project_inventory(tmp_path):
    from fastapi.testclient import TestClient

    from app.config import Settings
    from app.main import create_app
    from tests.fakes import FakeTmux
    from tests.test_api import ADMIN_PASSWORD, login_admin, migrated_database_with_admin
    settings=Settings(login_password=ADMIN_PASSWORD,session_secret="a-long-test-session-secret",
                      cookie_secure=False,database_auth_enabled=True,
                      database_path=migrated_database_with_admin(tmp_path),
                      push_vapid_key_path=str(tmp_path/"vapid.pem"))
    client=TestClient(create_app(settings,FakeTmux()))
    token=login_admin(client)
    result=client.post("/api/v1/users",json={"username":"readonly","password":"a-long-viewer-password","role":"viewer"},
                       headers={"X-CSRF-Token":token})
    assert result.status_code==201
    client.cookies.clear()
    assert client.post("/api/v1/auth/login",json={"username":"readonly","password":"a-long-viewer-password"}).status_code==200
    assert client.get("/api/v1/storage-inventory").status_code==403
