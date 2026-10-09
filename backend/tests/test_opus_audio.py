from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.services.artifact_service import ArtifactService, sniff_media_type
from app.services.attachment_service import AttachmentError, AttachmentService, is_ogg_opus
from tests.fakes import FakeTmux
from tests.test_api import (
    PASSWORD,
    SECRET,
    _preview_client,
    login,
    login_admin,
    migrated_database_with_admin,
)

AUDIO = Path(__file__).resolve().parents[2] / "frontend/tests/fixtures/opus-tone.opus"


def test_opus_signature_rejects_other_ogg_and_malformed_headers(tmp_path):
    content = AUDIO.read_bytes()
    assert is_ogg_opus(content[:512])
    for invalid in (b"not audio", content[:40], content.replace(b"OpusHead", b"vorbisXX"),
                    content[:26] + b"\xff" + content[27:40], b"<html>OpusHead</html>"):
        assert not is_ogg_opus(invalid)
        with pytest.raises(AttachmentError):
            AttachmentService.extension_for("audio/ogg", invalid)
    path = tmp_path / "fake.opus"
    path.write_bytes(b"<html>not audio</html>")
    assert sniff_media_type(path) is None


@pytest.mark.parametrize("filename,media_type", [
    ("PTT-20261009-WA0001.opus", "audio/ogg; codecs=opus"),
    ("voice.ogg", "audio/ogg"), ("VOICE.OPUS", "audio/opus"),
    ("voice.opus", "application/octet-stream"), ("voice.ogg", "application/ogg"),
])
def test_upload_opus_and_play_attachment_with_range(tmp_path, filename, media_type):
    settings = Settings(
        login_password=PASSWORD, session_secret=SECRET, cookie_secure=False,
        cors_origins=["http://testserver"], attachments_root=str(tmp_path / "attachments"),
        database_path=migrated_database_with_admin(tmp_path), database_auth_enabled=True,
        push_vapid_key_path=str(tmp_path / "vapid.pem"),
    )
    fake = FakeTmux()
    client = TestClient(create_app(settings, fake))
    csrf = login_admin(client)
    content = AUDIO.read_bytes()
    response = client.post("/api/v1/sessions/1/attachments", params={"filename": filename},
                           headers={"X-CSRF-Token": csrf, "Content-Type": media_type}, content=content)
    assert response.status_code == 201
    attachment = response.json()
    assert attachment["media_type"] == "audio/ogg"
    assert attachment["path"].endswith(".opus")
    url = f'/api/v1/sessions/1/attachments/{attachment["id"]}/preview'
    preview = client.get(url)
    assert preview.status_code == 200
    assert preview.headers["content-type"] == "audio/ogg"
    assert preview.headers["x-content-type-options"] == "nosniff"
    assert preview.content == content
    partial = client.get(url, headers={"Range": "bytes=0-99"})
    assert partial.status_code == 206
    assert partial.content == content[:100]
    assert client.get(url.replace("sessions/1/", "sessions/2/")).status_code == 404
    assert client.post("/api/v1/sessions/1/input", headers={"X-CSRF-Token": csrf},
                       json={"text": "Trascrivi", "attachment_ids": [attachment["id"]]}).status_code == 202
    assert attachment["path"] in fake.texts[-1]
    client.cookies.clear()
    assert client.get(url).status_code == 401


@pytest.mark.parametrize("filename", ["voice.opus", "voice.ogg", "VOICE.OPUS"])
def test_opus_directory_and_artifact_previews(tmp_path, filename):
    content = AUDIO.read_bytes()
    path = tmp_path / filename
    path.write_bytes(content)
    client = _preview_client(tmp_path)
    login(client)
    preview = client.get("/api/v1/sessions/1/file/preview", params={"path": str(path)},
                         headers={"Range": "bytes=0-99"})
    assert preview.status_code == 206
    assert preview.headers["content-type"] == "audio/ogg"
    assert preview.content == content[:100]
    assert client.get("/api/v1/sessions/1/file/download", params={"path": str(path)}).status_code == 200
    metadata = client.get("/api/v1/sessions/1/file/metadata", params={"path": str(path)})
    assert metadata.json()["media_type"] == "audio/ogg"
    artifacts = ArtifactService(str(tmp_path / "artifacts"), "/artifacts", 10000)
    directory = artifacts.ensure_session_dir("1")
    (directory / filename).write_bytes(content)
    assert artifacts.get("1", filename).media_type == "audio/ogg"
