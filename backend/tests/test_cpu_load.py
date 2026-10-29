import importlib.util
import json
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.services.cpu_load_service import CpuLoadService
from app.services.unix_socket_json_client import UnixSocketJsonClient, UnixSocketJsonTimeout
from tests.fakes import FakeTmux


def module(name):
    path = Path(__file__).parents[2] / "deploy" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


def counters(total, idle, cpu_count=4):
    return {"total": total, "idle": idle, "cpu_count": cpu_count}


def payload(**updates):
    result = {"schema_version": 1, "collected_at": datetime.now(UTC).isoformat(),
              "available": True, "cpu_count": 4, "used_percent": 95.0, "alert": True}
    return {**result, **updates}


def test_sustained_saturation_hysteresis_and_recovery():
    collector = module("cpu-load-collector")
    state, cursor = collector.measure(counters(1000, 100), None, 100)
    assert state["available"] is False and state["alert"] is False
    state, cursor = collector.measure(counters(2000, 150), cursor, 130)
    assert state["used_percent"] == 95 and state["alert"] is False
    state, cursor = collector.measure(counters(3000, 200), cursor, 160)
    assert state["alert"] is True
    state, cursor = collector.measure(counters(4000, 350), cursor, 190)
    assert state["used_percent"] == 85 and state["alert"] is True
    state, cursor = collector.measure(counters(5000, 550), cursor, 220)
    assert state["used_percent"] == 80 and state["alert"] is False


def test_transient_spike_and_interrupted_streak_do_not_alert():
    collector = module("cpu-load-collector")
    _, cursor = collector.measure(counters(1000, 100), None, 100)
    _, cursor = collector.measure(counters(2000, 150), cursor, 130)
    state, cursor = collector.measure(counters(3000, 650), cursor, 160)
    assert not state["alert"]
    state, cursor = collector.measure(counters(4000, 700), cursor, 190)
    assert not state["alert"]


@pytest.mark.parametrize("current,at", [
    (counters(4000, 200), 300),  # stale baseline
    (counters(100, 10), 160),  # reboot/reset
    (counters(3000, 200, 8), 160),  # CPU topology changed
    (counters(3000, 200), 129),  # monotonic clock reset
    (counters(3000, 0), 160),  # iowait counter moved backwards
])
def test_invalid_intervals_reset_the_streak(current, at):
    collector = module("cpu-load-collector")
    _, cursor = collector.measure(counters(1000, 100), None, 100)
    _, cursor = collector.measure(counters(2000, 150), cursor, 130)
    state, cursor = collector.measure(current, cursor, at)
    assert not state["available"] and not state["alert"]
    assert cursor["high_seconds"] == 0


def test_proc_counters_exclude_guest_double_count_and_iowait(tmp_path):
    collector = module("cpu-load-collector")
    path = tmp_path / "stat"
    path.write_text("cpu  100 10 20 300 40 5 5 20 70 3\ncpu0 0\ncpu1 0\nintr 0\n")
    assert collector.read_counters(path) == counters(500, 340, 2)


def test_atomic_cursor_and_public_snapshot_are_private_and_valid(tmp_path):
    collector = module("cpu-load-collector")
    output = tmp_path / "cpu-load.json"
    collector.write_atomic(output, payload())
    assert output.stat().st_mode & 0o777 == 0o600
    assert CpuLoadService(str(output), 120).read().alert is True
    assert collector.read_cursor(output) is None
    output.write_text("[]")
    assert collector.read_cursor(output) is None


@pytest.mark.parametrize("updates", [
    {"schema_version": 2}, {"used_percent": 101}, {"used_percent": float("nan")},
    {"available": False}, {"cpu_count": None}, {"extra": "data"},
    {"collected_at": "2026-10-29T10:00:00"},
])
def test_backend_rejects_invalid_or_incoherent_measurements(tmp_path, updates):
    path = tmp_path / "cpu.json"
    path.write_text(json.dumps(payload(**updates)))
    assert CpuLoadService(str(path), 120).read() is None


def test_backend_ignores_missing_oversize_stale_and_future_measurements(tmp_path):
    path = tmp_path / "cpu.json"
    service = CpuLoadService(str(path), 120)
    assert service.read() is None
    for value in ["x" * 8193, json.dumps(payload(collected_at=(datetime.now(UTC) - timedelta(seconds=121)).isoformat())),
                  json.dumps(payload(collected_at=(datetime.now(UTC) + timedelta(seconds=60)).isoformat()))]:
        path.write_text(value)
        assert service.read() is None


def test_bridge_allowlist_and_bounded_argv(monkeypatch, tmp_path):
    bridge = module("resource-refresh")
    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(bridge.subprocess, "run", run)
    assert not bridge.refresh("cpu; touch bad", tmp_path)
    assert calls == []
    assert bridge.refresh("cpu", tmp_path)
    assert calls[0][0][-1] == "--force"
    assert calls[0][1]["shell"] is False and calls[0][1]["timeout"] == 5
    assert bridge.refresh("disk", tmp_path)
    assert calls[1][0][-1] == str(tmp_path / ".mobile-agent-console/disk-space.json")


def client_for(path, enabled=True):
    settings = Settings(login_password="secure-test-password", session_secret="secure-test-session-secret",
                        cpu_load_path=str(path), disk_space_path=str(path.with_name("disk.json")),
                        resource_refresh_enabled=enabled,
                        cookie_secure=False, cors_origins=["http://testserver"])
    return TestClient(create_app(settings, FakeTmux()))


def authenticate(client):
    return client.post("/api/v1/auth/login", json={"password": "secure-test-password"}).json()["csrf_token"]


def test_authenticated_read_csrf_refresh_and_rate_limit(tmp_path, monkeypatch):
    path = tmp_path / "cpu.json"
    path.write_text(json.dumps(payload(used_percent=95.0)))
    calls = []

    async def fetch(self, request):
        calls.append(request)
        path.write_text(json.dumps(payload(used_percent=30.0, alert=False)))
        return {"ok": True}

    monkeypatch.setattr(UnixSocketJsonClient, "fetch", fetch)
    client = client_for(path)
    assert client.get("/api/v1/cpu-load").status_code == 401
    csrf = authenticate(client)
    assert client.get("/api/v1/cpu-load").json()["alert"] is True
    assert client.post("/api/v1/cpu-load/refresh").status_code == 403
    assert calls == []
    for _ in range(6):
        response = client.post("/api/v1/cpu-load/refresh", headers={"X-CSRF-Token": csrf})
        assert response.status_code == 200 and response.json()["alert"] is False
    assert calls == [{"resource": "cpu"}] * 6
    assert client.post("/api/v1/disk-space/refresh", headers={"X-CSRF-Token": csrf}).status_code == 429


def test_refresh_disabled_or_host_unavailable_is_explicit(tmp_path, monkeypatch):
    client = client_for(tmp_path / "cpu.json", enabled=False)
    csrf = authenticate(client)
    assert client.post("/api/v1/cpu-load/refresh", headers={"X-CSRF-Token": csrf}).status_code == 404
    client = client_for(tmp_path / "cpu.json")
    csrf = authenticate(client)

    async def fetch(self, request):
        raise UnixSocketJsonTimeout("private details")

    monkeypatch.setattr(UnixSocketJsonClient, "fetch", fetch)
    response = client.post("/api/v1/disk-space/refresh", headers={"X-CSRF-Token": csrf})
    assert response.status_code == 504 and "private details" not in response.text


def test_disk_refresh_reads_new_measurement_and_rejects_invalid_host_reply(tmp_path, monkeypatch):
    path = tmp_path / "cpu.json"
    calls = []

    async def fetch(self, request):
        calls.append(request)
        data = {"schema_version": 1, "collected_at": datetime.now(UTC).isoformat(),
                "min_free_bytes": 100, "filesystems": [{"label": "Sistema", "available": True,
                "free_bytes": 200, "total_bytes": 1000, "used_percent": 80.0, "alert": False}]}
        path.with_name("disk.json").write_text(json.dumps(data))
        return {"ok": True} if len(calls) == 1 else {"ok": 1}

    monkeypatch.setattr(UnixSocketJsonClient, "fetch", fetch)
    client = client_for(path)
    csrf = authenticate(client)
    response = client.post("/api/v1/disk-space/refresh", headers={"X-CSRF-Token": csrf})
    assert response.status_code == 200
    assert response.json()["filesystems"][0]["free_bytes"] == 200
    assert calls == [{"resource": "disk"}]
    assert client.post("/api/v1/disk-space/refresh", headers={"X-CSRF-Token": csrf}).status_code == 503
