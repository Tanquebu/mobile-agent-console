import asyncio
import importlib.util
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.services.dictation_client import MAX_AUDIO_BYTES, DictationClient, DictationError
from tests.fakes import FakeTmux
from tests.test_api import PASSWORD, SECRET, login


class FakeDictation:
    calls = None
    error = None

    async def transcribe(self, content, language):
        self.calls = (content, language)
        if self.error:
            raise self.error
        return "Apri il progetto e verifica i test."


def client_for(tmp_path, enabled=True):
    worker = FakeDictation()
    tmux = FakeTmux()
    settings = Settings(
        login_password=PASSWORD, session_secret=SECRET, cookie_secure=False,
        cors_origins=["http://testserver"], database_path=str(tmp_path / "app.db"),
        dictation_enabled=enabled, push_vapid_key_path=str(tmp_path / "vapid.pem"),
    )
    return TestClient(create_app(settings, tmux, dictation_client=worker)), worker, tmux


def test_dictation_auth_csrf_and_draft_only(tmp_path):
    client, worker, tmux = client_for(tmp_path)
    assert client.post("/api/v1/dictation", content=b"audio").status_code == 401
    csrf = login(client)
    assert client.get("/api/v1/config").json()["dictation_enabled"] is True
    assert client.post("/api/v1/dictation", content=b"audio").status_code == 403
    response = client.post("/api/v1/dictation?language=it", content=b"audio",
                           headers={"X-CSRF-Token": csrf, "Content-Type": "audio/webm;codecs=opus"})
    assert response.status_code == 200
    assert response.json() == {"text": "Apri il progetto e verifica i test."}
    assert worker.calls == (b"audio", "it")
    assert not tmux.texts
    assert not tmux.keys


@pytest.mark.parametrize("content,media,language,status", [
    (b"x", "text/plain", "it", 415), (b"", "audio/ogg", "it", 422),
    (b"x" * (MAX_AUDIO_BYTES + 1), "audio/wav", "it", 413),
    (b"x", "audio/mp4", "../../foo", 422),
])
def test_dictation_rejects_invalid_requests(tmp_path, content, media, language, status):
    client, worker, _ = client_for(tmp_path)
    csrf = login(client)
    response = client.post("/api/v1/dictation", params={"language": language}, content=content,
                           headers={"X-CSRF-Token": csrf, "Content-Type": media})
    assert response.status_code == status
    assert worker.calls is None


def test_dictation_disabled_and_worker_error(tmp_path):
    client, worker, _ = client_for(tmp_path, enabled=False)
    csrf = login(client)
    assert client.get("/api/v1/config").json()["dictation_enabled"] is False
    assert client.post("/api/v1/dictation", headers={"X-CSRF-Token": csrf}).status_code == 404
    client, worker, _ = client_for(tmp_path)
    csrf = login(client)
    worker.error = DictationError(503, "Servizio non disponibile")
    assert client.post("/api/v1/dictation", content=b"audio",
                       headers={"X-CSRF-Token": csrf, "Content-Type": "audio/ogg"}).status_code == 503


async def test_socket_protocol_limits_and_timeout(tmp_path):
    path = str(tmp_path / "worker.sock")
    response = {"text": "Prova trascrizione"}
    got = []

    async def handle(reader, writer):
        header = json.loads(await reader.readline())
        got.append((header, await reader.readexactly(header["size"])))
        payload = json.dumps(response).encode()
        writer.write(len(payload).to_bytes(4, "big") + payload)
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    async with await asyncio.start_unix_server(handle, path=path):
        client = DictationClient(path)
        assert await client.transcribe(b"audio", "it") == "Prova trascrizione"
        assert got == [({"size": 5, "language": "it"}, b"audio")]
        for response in ({"error": "no_speech"}, {"text": "x" * 140000}, {"text": 42}):
            with pytest.raises(DictationError):
                await client.transcribe(b"a", "it")
    with pytest.raises(DictationError) as error:
        await DictationClient(str(tmp_path / "missing")).transcribe(b"a", "it")
    assert error.value.status == 503


def load_worker():
    path = Path(__file__).resolve().parents[2] / "deploy/dictation/worker.py"
    spec = importlib.util.spec_from_file_location("dictation_worker", path)
    worker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(worker)
    return worker


async def test_worker_serializes_and_cancels_on_disconnect(tmp_path, monkeypatch):
    worker = load_worker()
    started, cancelled = asyncio.Event(), asyncio.Event()

    async def slow(audio, language):
        started.set()
        try:
            await asyncio.sleep(30)
        finally:
            cancelled.set()

    monkeypatch.setattr(worker, "transcribe", slow)
    lock = asyncio.Lock()
    path = str(tmp_path / "worker.sock")
    async with await asyncio.start_unix_server(lambda r, w: worker.serve(r, w, lock), path=path):
        _reader, writer = await asyncio.open_unix_connection(path)
        writer.write(b'{"size":1,"language":"it"}\nx')
        await writer.drain()
        await asyncio.wait_for(started.wait(), 1)
        r2, w2 = await asyncio.open_unix_connection(path)
        size = int.from_bytes(await r2.readexactly(4), "big")
        assert json.loads(await r2.readexactly(size)) == {"error": "busy"}
        w2.close()
        await w2.wait_closed()
        writer.close()
        await writer.wait_closed()
        await asyncio.wait_for(cancelled.wait(), 1)
        # Lascia terminare la pulizia del lock.
        for _ in range(10):
            if not lock.locked():
                break
            await asyncio.sleep(.01)
        assert not lock.locked()


@pytest.mark.parametrize("role,expected", [("viewer", 403), ("operator", 200), ("admin", 200)])
def test_dictation_roles(tmp_path, role, expected):
    from app.database import Database
    from app.services.user_service import UserService

    path = str(tmp_path / "roles.db")
    database = Database(path)
    database.migrate("/app/alembic.ini")
    users = UserService(database.engine)
    users.bootstrap_admin("admin", PASSWORD)
    if role != "admin":
        users.create(role, PASSWORD, role)
    database.dispose()
    settings = Settings(
        login_password=PASSWORD, session_secret=SECRET, cookie_secure=False,
        cors_origins=["http://testserver"], database_path=path,
        database_auth_enabled=True, dictation_enabled=True,
        push_vapid_key_path=str(tmp_path / "vapid.pem"),
    )
    fake = FakeDictation()
    client = TestClient(create_app(settings, FakeTmux(), dictation_client=fake))
    token = client.post("/api/v1/auth/login", json={"username": role, "password": PASSWORD}).json()["csrf_token"]
    assert client.get("/api/v1/config").json()["dictation_enabled"] is (role != "viewer")
    result = client.post("/api/v1/dictation", content=b"audio",
                         headers={"X-CSRF-Token": token, "Content-Type": "audio/webm"})
    assert result.status_code == expected
    if expected == 200:
        assert result.headers["cache-control"] == "no-store"
    else:
        assert fake.calls is None


def test_dictation_rate_limit(tmp_path):
    client, _, _ = client_for(tmp_path)
    token = login(client)
    for _ in range(6):
        assert client.post("/api/v1/dictation", content=b"audio", headers={
            "X-CSRF-Token": token, "Content-Type": "audio/mp4",
        }).status_code == 200
    result = client.post("/api/v1/dictation", content=b"audio", headers={
        "X-CSRF-Token": token, "Content-Type": "audio/mp4",
    })
    assert result.status_code == 429
    assert int(result.headers["retry-after"]) > 0


@pytest.mark.parametrize("fail", [False, True])
def test_streaming_progress_and_terminal_error(tmp_path, fail):
    client, worker, tmux = client_for(tmp_path)

    async def events(content, language):
        assert content == b"audio"
        yield {"phase": "preparing", "percent": None}
        yield {"phase": "transcribing", "percent": 25}
        if fail:
            raise DictationError(422, "Nessuna voce riconosciuta")
        yield {"text": "Messaggio dettato"}

    worker.events = events
    token = login(client)
    for _ in range(2):  # Il lock deve essere liberato anche dopo un errore nello stream.
        result = client.post("/api/v1/dictation?stream=true", content=b"audio", headers={
            "X-CSRF-Token": token, "Content-Type": "audio/webm",
        })
        assert result.status_code == 200
        assert result.headers["content-type"].startswith("application/x-ndjson")
        assert result.headers["cache-control"] == "no-store"
        assert result.headers["x-accel-buffering"] == "no"
        messages = [json.loads(line) for line in result.text.splitlines()]
        assert messages[:2] == [{"phase": "preparing", "percent": None}, {"phase": "transcribing", "percent": 25}]
        assert messages[-1] == ({"error": "Nessuna voce riconosciuta", "status": 422} if fail else {"text": "Messaggio dettato"})
    assert not tmux.texts and not tmux.keys


async def test_socket_stream_validates_progress_and_incomplete_responses(tmp_path):
    path = str(tmp_path / "progress.sock")
    messages = [{"phase": "transcribing", "percent": 40}, {"text": "Caffè"}]

    async def handle(reader, writer):
        header = json.loads(await reader.readline())
        assert header["progress"] is True
        await reader.readexactly(header["size"])
        for message in messages:
            payload = json.dumps(message).encode()
            writer.write(len(payload).to_bytes(4, "big") + payload)
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    async with await asyncio.start_unix_server(handle, path=path):
        client = DictationClient(path)
        assert [event async for event in client.events(b"x", "it")] == messages
        for messages in ([{"phase": "transcribing", "percent": 101}],
                         [{"phase": "transcribing", "percent": True}],
                         [{"phase": "secret log"}], [{"phase": "preparing"}]):
            with pytest.raises(DictationError):
                [event async for event in client.events(b"x", "it")]


async def test_worker_forwards_only_monotonic_whisper_percentages():
    import sys

    worker = load_worker()
    events = []

    async def progress(event):
        events.append(event)

    source = "import sys; sys.stderr.write('private log\\nwhisper_print_progress_callback: progress =  20%\\nwhisper_print_progress_callback: progress =  10%\\nwhisper_print_progress_callback: progress = 101%\\nwhisper_print_progress_callback: progress = 100%\\n')"
    await worker.run(sys.executable, "-c", source, timeout=2, progress=progress)
    assert events == [{"phase": "transcribing", "percent": 20}, {"phase": "transcribing", "percent": 100}]
