from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.services.attachment_service import AttachmentError, AttachmentService, is_m4a
from tests.fakes import FakeTmux
from tests.test_api import PASSWORD, SECRET, login_admin, migrated_database_with_admin

FIXTURES = Path(__file__).resolve().parents[2] / "frontend/tests/fixtures"
IOS = FIXTURES / "m4a-tone.m4a"
ANDROID = FIXTURES / "m4a-tone-android.m4a"


def test_m4a_signature_rejects_non_iso_bmff_content():
    for fixture in (IOS, ANDROID):
        assert is_m4a(fixture.read_bytes()[:512])
    content = IOS.read_bytes()
    for invalid in (b"not audio", content[:8], content.replace(b"ftypM4A ", b"ftypqt  ", 1),
                    b"<html>ftypM4A </html>"):
        assert not is_m4a(invalid)
        with pytest.raises(AttachmentError):
            AttachmentService.extension_for("audio/mp4", invalid)


@pytest.mark.parametrize("fixture,filename,media_type", [
    (IOS, "Memo vocale.m4a", "audio/x-m4a"),
    (IOS, "memo.m4a", "audio/mp4"),
    (ANDROID, "Voice 001.m4a", "audio/m4a"),
    (ANDROID, "voice.m4a", "application/octet-stream"),
])
def test_upload_m4a_and_play_attachment_with_range(tmp_path, fixture, filename, media_type):
    settings = Settings(
        login_password=PASSWORD, session_secret=SECRET, cookie_secure=False,
        cors_origins=["http://testserver"], attachments_root=str(tmp_path / "attachments"),
        database_path=migrated_database_with_admin(tmp_path), database_auth_enabled=True,
        push_vapid_key_path=str(tmp_path / "vapid.pem"),
    )
    fake = FakeTmux()
    client = TestClient(create_app(settings, fake))
    csrf = login_admin(client)
    content = fixture.read_bytes()
    response = client.post("/api/v1/sessions/1/attachments", params={"filename": filename},
                           headers={"X-CSRF-Token": csrf, "Content-Type": media_type}, content=content)
    assert response.status_code == 201
    attachment = response.json()
    assert attachment["media_type"] == "audio/mp4"
    assert attachment["path"].endswith(".m4a")
    url = f'/api/v1/sessions/1/attachments/{attachment["id"]}/preview'
    preview = client.get(url)
    assert preview.status_code == 200
    assert preview.headers["content-type"] == "audio/mp4"
    assert preview.headers["x-content-type-options"] == "nosniff"
    assert preview.content == content
    partial = client.get(url, headers={"Range": "bytes=0-99"})
    assert partial.status_code == 206
    assert partial.content == content[:100]
    assert client.get(url.replace("sessions/1/", "sessions/2/")).status_code == 404


def test_m4a_dichiarato_ma_video_mov_rifiutato(tmp_path):
    finto = b"\x00\x00\x00\x14ftypqt  \x00\x00\x00\x00qt  " + b"\x00" * 64
    with pytest.raises(AttachmentError):
        AttachmentService.extension_for("audio/x-m4a", finto)
