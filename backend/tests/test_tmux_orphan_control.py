import importlib.util
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.services.unix_socket_json_client import UnixSocketJsonClient, UnixSocketJsonTimeout
from tests.fakes import FakeTmux
from tests.test_host_observability_api import database_settings

UNIT = "tmux-spawn-11111111-1111-1111-1111-111111111111.scope"
GROUP = "/user.slice/" + UNIT


def control_module():
    path = Path(__file__).parents[2] / "deploy" / "tmux-orphan-control.py"
    spec = importlib.util.spec_from_file_location("test_orphan_control", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def scope(*, entered=1_000_000, pid=202, active="active", group=GROUP, unit=UNIT):
    return (f"Id={unit}\nDescription=tmux child pane {pid} launched by process 9\n"
            f"ActiveEnterTimestampMonotonic={entered}\nActiveState={active}\nControlGroup={group}\n")


def setup_host(module, monkeypatch, tmp_path, *, blocks=None, panes="101\t9", latest=None):
    calls = []
    for pid in [101, 9, os.getpid()]:
        directory = tmp_path / str(pid)
        directory.mkdir(exist_ok=True)
        (directory / "cgroup").write_text("0::/other.slice/safe.scope\n")

    def run(argv):
        calls.append(argv)
        if "list-panes" in argv:
            return panes
        if "stop" in argv:
            return ""
        if UNIT in argv:
            return scope() if latest is None else latest
        return scope() if blocks is None else blocks

    monkeypatch.setattr(module.monitor, "run_command", run)
    return calls


def test_stops_exact_scope_after_fresh_identity_and_live_pane_checks(monkeypatch, tmp_path):
    module = control_module()
    calls = setup_host(module, monkeypatch, tmp_path)
    token = module.monitor.scope_fingerprint(UNIT, 1_000_000)
    assert module.request_stop(202, token, proc_root=tmp_path, now=1000) == "requested"
    assert calls[-1] == ["/usr/bin/systemctl", "--user", "--no-block", "stop", "--", UNIT]
    assert not any(str(202) in call or "kill" in call for call in calls)


@pytest.mark.parametrize("kind", ["wrong_identity", "reused_pid", "live_pane", "pane_in_group",
                                  "server_in_group", "unreadable_proc", "empty_tmux", "bad_tmux",
                                  "identity_changed", "inactive", "too_young", "bad_group",
                                  "duplicate", "wrong_unit"])
def test_unsafe_or_unverifiable_targets_never_stop(kind, monkeypatch, tmp_path):
    module = control_module()
    options = {}
    if kind == "reused_pid":
        options["blocks"] = scope(entered=2_000_000)
    if kind == "live_pane":
        options["panes"] = "202\t9"
    if kind == "empty_tmux":
        options["panes"] = ""
    if kind == "bad_tmux":
        options["panes"] = "101\tinvalid"
    if kind == "identity_changed":
        options["latest"] = scope(entered=2_000_000)
    if kind == "inactive":
        options["blocks"] = scope(active="inactive")
    if kind == "too_young":
        options["blocks"] = scope(entered=900_000_000)
    if kind == "bad_group":
        options["blocks"] = scope(group="/")
    if kind == "duplicate":
        options["blocks"] = scope() + "\n" + scope()
    if kind == "wrong_unit":
        options["blocks"] = scope(unit="critical.service")
    calls = setup_host(module, monkeypatch, tmp_path, **options)
    if kind in {"pane_in_group", "server_in_group"}:
        (tmp_path / ("101" if kind == "pane_in_group" else "9") / "cgroup").write_text("0::" + GROUP + "/nested\n")
    if kind == "unreadable_proc":
        (tmp_path / "101" / "cgroup").unlink()
    entered = 900_000_000 if kind == "too_young" else 1_000_000
    token = "0" * 64 if kind == "wrong_identity" else module.monitor.scope_fingerprint(UNIT, entered)
    assert module.request_stop(202, token, proc_root=tmp_path, now=1000) in {"conflict", "unavailable"}
    assert not any("stop" in call for call in calls)


@pytest.mark.parametrize("pid,token", [(True, "a" * 64), (0, "a" * 64), (2**31, "a" * 64),
                                       (202, "unit.scope"), (202, "x" * 64)])
def test_invalid_target_is_rejected_before_host_queries(pid, token, monkeypatch):
    module = control_module()
    monkeypatch.setattr(module.monitor, "run_command", lambda _: pytest.fail("must not query"))
    assert module.request_stop(pid, token) == "conflict"


def legacy_client(**overrides):
    settings = Settings(login_password="secure-test-password", session_secret="secure-test-session-secret",
                        cookie_secure=False, cors_origins=["http://testserver"],
                        host_observability_enabled=True, **overrides)
    return TestClient(create_app(settings, FakeTmux()))


def login(client, user=None, password="secure-test-password"):
    return client.post("/api/v1/auth/login", json={"username": user or "admin", "password": password}).json()["csrf_token"]


def test_api_requires_auth_csrf_confirmation_identity_and_limits_calls(monkeypatch):
    calls = []

    async def fetch(self, request):
        calls.append(request)
        return {"status": "requested"}

    monkeypatch.setattr(UnixSocketJsonClient, "fetch", fetch)
    client = legacy_client(orphan_control_enabled=True)
    url = "/api/v1/host-observability/tmux-orphans/202/terminate"
    body = {"control_id": "a" * 64, "confirmed": True}
    assert client.post(url, json=body).status_code == 401
    csrf = login(client)
    assert client.post(url, json=body).status_code == 403
    headers = {"X-CSRF-Token": csrf}
    assert client.post(url, json={**body, "confirmed": False}, headers=headers).status_code == 400
    assert client.post(url, json={**body, "control_id": "unit.scope"}, headers=headers).status_code == 422
    assert client.post(url.replace("202", "0"), json=body, headers=headers).status_code == 400
    assert calls == []
    for _ in range(3):
        assert client.post(url, json=body, headers=headers).status_code == 200
    assert calls == [{"pane_pid": 202, "control_id": "a" * 64, "confirmed": True}] * 3
    assert client.post(url, json=body, headers=headers).status_code == 429


@pytest.mark.parametrize("role", ["operator", "viewer"])
def test_non_admin_cannot_stop_even_with_valid_csrf(tmp_path, monkeypatch, role):
    settings = database_settings(tmp_path).model_copy(update={"host_observability_enabled": True,
                                                            "orphan_control_enabled": True})
    client = TestClient(create_app(settings, FakeTmux()))
    csrf = login(client, role, f"a-secure-{role}-password")

    async def fetch(self, request):
        pytest.fail("non-admin must never reach host socket")

    monkeypatch.setattr(UnixSocketJsonClient, "fetch", fetch)
    response = client.post("/api/v1/host-observability/tmux-orphans/202/terminate",
                           json={"control_id": "a" * 64, "confirmed": True},
                           headers={"X-CSRF-Token": csrf})
    assert response.status_code == 403
    assert client.get("/api/v1/config").json()["orphan_control_enabled"] is False


def test_disabled_conflict_and_timeout_are_explicit_without_host_details(monkeypatch):
    url = "/api/v1/host-observability/tmux-orphans/202/terminate"
    body = {"control_id": "a" * 64, "confirmed": True}
    client = legacy_client()
    csrf = login(client)
    assert client.post(url, json=body, headers={"X-CSRF-Token": csrf}).status_code == 404
    client = legacy_client(orphan_control_enabled=True)
    csrf = login(client)

    async def conflict(self, request):
        return {"status": "conflict"}

    monkeypatch.setattr(UnixSocketJsonClient, "fetch", conflict)
    assert client.post(url, json=body, headers={"X-CSRF-Token": csrf}).status_code == 409

    async def timeout(self, request):
        raise UnixSocketJsonTimeout("private unit name")

    monkeypatch.setattr(UnixSocketJsonClient, "fetch", timeout)
    response = client.post(url, json=body, headers={"X-CSRF-Token": csrf})
    assert response.status_code == 504 and "private unit" not in response.text


def test_monitor_identity_is_opaque_opt_in_and_only_for_active_scope(monkeypatch):
    module = control_module()
    monitor = module.monitor
    monkeypatch.setattr(monitor, "run_command", lambda argv: "101\n" if "list-panes" in argv else scope())
    monkeypatch.setenv("MAC_ORPHAN_CONTROL_ENABLED", "true")
    state = monitor.collect_state(monotonic_seconds=1000)
    assert state["orphans"][0]["control_id"] == monitor.scope_fingerprint(UNIT, 1_000_000)
    assert UNIT not in str(state)
    monkeypatch.setenv("MAC_ORPHAN_CONTROL_ENABLED", "false")
    assert monitor.collect_state(monotonic_seconds=1000)["orphans"][0]["control_id"] is None
