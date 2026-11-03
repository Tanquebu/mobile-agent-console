import argparse
import importlib.util
import json
import os
import socket
import stat
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

DEPLOY = Path(__file__).parents[1]


def load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, DEPLOY / filename)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


daemon = load("collector_daemon_under_test", "collector-daemon.py")

WARNING, INFO = daemon.WARNING, daemon.INFO


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Logs:
    def __init__(self) -> None:
        self.lines: list[tuple[str, str]] = []

    def __call__(self, level: str, message: str) -> None:
        self.lines.append((level, message))


def make_worker(tmp, name, collect, *, clock=None, logs=None, heartbeat=10.0, writes=None):
    args = argparse.Namespace(output=str(Path(tmp) / f"{name}.json"))

    def write(path, payload):
        if writes is not None:
            writes.append(payload)
        path.write_text(json.dumps(payload))
        os.chmod(path, 0o600)

    return daemon.Worker(
        name, collect, args, write, interval=5, heartbeat=heartbeat,
        clock=clock or FakeClock(), emit=logs or Logs(),
    )


class WorkerTests(unittest.TestCase):
    def test_failing_collector_isolated_and_one_log_per_episode(self):
        with tempfile.TemporaryDirectory() as tmp:
            logs = Logs()
            state = {"fail": True, "n": 0}

            def bad(_args):
                raise RuntimeError("boom")

            def flaky(_args):
                if state["fail"]:
                    raise RuntimeError("boom\nsecond line")
                state["n"] += 1
                return {"collected_at": "t", "sessions": []}

            good = make_worker(tmp, "good", lambda _a: {"collected_at": "t", "sessions": [1]}, logs=logs)
            broken = make_worker(tmp, "broken", flaky, logs=logs)
            for _ in range(5):
                good.run_round()
                broken.run_round()
            self.assertTrue(Path(good.args.output).exists())
            self.assertEqual(len([line for line in logs.lines if "broken" in line[1]]), 1)
            self.assertEqual(logs.lines[0][0], WARNING)
            self.assertNotIn("\n", logs.lines[0][1])
            state["fail"] = False
            broken.run_round()
            broken.run_round()
            msgs = [line for line in logs.lines if "broken" in line[1]]
            self.assertEqual(len(msgs), 2)
            self.assertEqual(msgs[1][0], INFO)
            self.assertIn("ok", msgs[1][1])
            self.assertEqual([l for l in logs.lines if "good" in l[1]], [])

    def test_write_skipped_when_unchanged_and_done_on_change_or_heartbeat(self):
        with tempfile.TemporaryDirectory() as tmp:
            clock = FakeClock()
            writes: list = []
            value = {"v": 1, "stamp": 0}

            def collect(_args):
                value["stamp"] += 1
                return {"collected_at": f"t{value['stamp']}", "data": value["v"]}

            worker = make_worker(tmp, "w", collect, clock=clock, writes=writes)
            worker.run_round()
            self.assertEqual(len(writes), 1)
            clock.now += 5
            worker.run_round()
            self.assertEqual(len(writes), 1)
            value["v"] = 2
            clock.now += 1
            worker.run_round()
            self.assertEqual(len(writes), 2)
            clock.now += 9
            worker.run_round()
            self.assertEqual(len(writes), 2)
            clock.now += 1
            worker.run_round()
            self.assertEqual(len(writes), 3)
            mode = stat.S_IMODE(Path(worker.args.output).stat().st_mode)
            self.assertEqual(mode, 0o600)


class SupervisorTests(unittest.TestCase):
    def test_stuck_logged_once_and_fatal_requests_exit(self):
        with tempfile.TemporaryDirectory() as tmp:
            clock = FakeClock()
            logs = Logs()
            worker = make_worker(tmp, "slow", lambda _a: {}, clock=clock, logs=logs)
            sup = daemon.Daemon(
                [worker], interval=5, stuck_after=60, fatal_after=300,
                clock=clock, emit=logs, notify=lambda _m: None,
            )
            worker.round_started = clock.now
            clock.now += 30
            self.assertFalse(sup.check())
            clock.now += 31
            self.assertFalse(sup.check())
            self.assertFalse(sup.check())
            self.assertEqual(len(logs.lines), 1)
            clock.now += 300
            self.assertTrue(sup.check())
            self.assertEqual(logs.lines[-1][0], WARNING)
            worker.round_started = None
            self.assertFalse(sup.check())

    def test_run_exits_with_code_1_when_round_stuck(self):
        with tempfile.TemporaryDirectory() as tmp:
            release = threading.Event()
            logs = Logs()
            worker = daemon.Worker(
                "hang", lambda _a: release.wait(10) or {}, argparse.Namespace(output=str(Path(tmp) / "x")),
                lambda *_: None, interval=0.05, heartbeat=1, emit=logs,
            )
            sup = daemon.Daemon(
                [worker], interval=0.05, stuck_after=0.1, fatal_after=0.3,
                emit=logs, notify=lambda _m: None,
            )
            with patch.object(sup, "tick"):
                result = sup.run()
            release.set()
            self.assertEqual(result, 1)
            self.assertEqual(len([l for l in logs.lines if "oltre 0.1s" in l[1]]), 1)

    def test_status_and_ready(self):
        with tempfile.TemporaryDirectory() as tmp:
            sent: list[str] = []
            ok = make_worker(tmp, "a", lambda _a: {"x": 1})
            bad = make_worker(tmp, "b", lambda _a: 1 / 0)
            sup = daemon.Daemon([ok, bad], interval=5, stuck_after=60, fatal_after=300, notify=sent.append)
            sup.tick()
            self.assertFalse(any("READY=1" == m for m in sent))
            ok.run_round()
            bad.run_round()
            sup.tick()
            sup.tick()
            self.assertEqual(sent.count("READY=1"), 1)
            self.assertIn("b: errore da", sent[-1])
            self.assertTrue(sent[-1].startswith("WATCHDOG=1\nSTATUS="))
            bad.collect = lambda _a: {"x": 1}
            bad.run_round()
            self.assertEqual(sup.status(), "2/2 ok")


class NotifyTests(unittest.TestCase):
    def test_noop_without_socket(self):
        daemon.sd_notify("READY=1", {})

    def test_sends_datagrams(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "notify.sock")
            server = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
            server.bind(path)
            server.settimeout(2)
            try:
                env = {"NOTIFY_SOCKET": path}
                daemon.sd_notify("READY=1", env)
                daemon.sd_notify("WATCHDOG=1", env)
                self.assertEqual(server.recv(100), b"READY=1")
                self.assertEqual(server.recv(100), b"WATCHDOG=1")
            finally:
                server.close()

    def test_abstract_socket(self):
        server = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        name = f"mac-test-{os.getpid()}"
        server.bind("\0" + name)
        server.settimeout(2)
        try:
            daemon.sd_notify("READY=1", {"NOTIFY_SOCKET": "@" + name})
            self.assertEqual(server.recv(100), b"READY=1")
        finally:
            server.close()


class NamespaceAndContractTests(unittest.TestCase):
    OPTIONS = [
        "--output-dir", "/out", "--tmux-socket-file", "/tmux.sock",
        "--claude-projects-root", "/c/projects", "--claude-context-cache", "/c/ctx",
        "--codex-sessions-root", "/x/sessions", "--antigravity-context-cache", "/a/ctx",
        "--opencode-db", "/o/db", "--opencode-models-cache", "/o/models.json",
    ]
    ONESHOT = {
        "claude-history": ("claude-history-collector.py", "atomic_json_write", [
            "--output", "/out/claude-history.json", "--tmux-socket-file", "/tmux.sock",
            "--claude-projects-root", "/c/projects", "--claude-context-cache", "/c/ctx"]),
        "codex-history": ("codex-history-collector.py", "atomic_json_write", [
            "--output", "/out/codex-history.json", "--tmux-socket-file", "/tmux.sock",
            "--codex-sessions-root", "/x/sessions"]),
        "provider-session-states": ("provider-session-state-collector.py", "write_output", [
            "--output", "/out/provider-session-states.json", "--tmux-socket-file", "/tmux.sock",
            "--codex-sessions-root", "/x/sessions", "--claude-projects-root", "/c/projects",
            "--claude-context-cache", "/c/ctx", "--antigravity-context-cache", "/a/ctx",
            "--opencode-db", "/o/db", "--opencode-models-cache", "/o/models.json"]),
    }

    def test_namespaces_match_oneshot_main(self):
        options = daemon.parse_options(self.OPTIONS)
        for name, (filename, writer, argv) in self.ONESHOT.items():
            module = load("oneshot_" + name.replace("-", "_"), filename)
            captured = {}

            def fake_collect(args):
                captured["args"] = args
                return {}

            with patch.object(module, "collect", fake_collect), \
                    patch.object(module, writer, lambda *_: None), \
                    patch.object(sys, "argv", [filename, *argv]):
                module.main()
            self.assertEqual(vars(daemon.build_namespace(name, options)), vars(captured["args"]), name)

    def test_provider_namespace_defaults_optionals_to_none(self):
        options = daemon.parse_options([
            "--output-dir", "/out", "--tmux-socket-file", "/t", "--collectors", "provider-session-states",
            "--codex-sessions-root", "/x", "--claude-projects-root", "/c",
        ])
        namespace = daemon.build_namespace("provider-session-states", options)
        self.assertIsNone(namespace.opencode_db)
        self.assertIsNone(namespace.claude_context_cache)

    def test_provider_write_output_format_and_contract(self):
        module = load("provider_for_contract", "provider-session-state-collector.py")
        payload = {"collected_at": "t", "sessions": [{"a": 1}]}
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "sub" / "p.json"
            module.write_output(out, payload)
            self.assertEqual(json.loads(out.read_text()), payload)
            self.assertEqual(out.read_text(), json.dumps(payload, indent=2))
            self.assertEqual(stat.S_IMODE(out.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(out.parent.stat().st_mode), 0o700)

    def test_daemon_output_equals_oneshot_for_same_collect(self):
        module = load("claude_for_contract", "claude-history-collector.py")
        payload = {"version": 1, "collected_at": "t", "sessions": []}
        with tempfile.TemporaryDirectory() as tmp:
            direct = Path(tmp) / "direct.json"
            module.atomic_json_write(direct.resolve(), payload)
            via = Path(tmp) / "via.json"
            worker = daemon.Worker(
                "claude-history", lambda _a: dict(payload), argparse.Namespace(output=str(via)),
                daemon.writer_for("claude-history", module), interval=5, heartbeat=10,
            )
            worker.run_round()
            self.assertEqual(via.read_bytes(), direct.read_bytes())
            self.assertEqual(stat.S_IMODE(via.stat().st_mode), 0o600)

    def test_invalid_collector_rejected(self):
        with self.assertRaises(SystemExit), patch("sys.stderr"):
            daemon.parse_options(["--output-dir", "/o", "--tmux-socket-file", "/t", "--collectors", "x"])


    def test_run_exits_with_code_1_when_worker_thread_dies(self):
        # BaseException non catturata da run_round: il thread muore e il
        # watchdog (thread principale) non se ne accorgerebbe.
        def collect(_args):
            raise SystemExit("worker ucciso")

        logs = Logs()
        worker = daemon.Worker(
            "dead", collect, argparse.Namespace(output="/nonexistent/x"),
            lambda *_: None, interval=0.05, heartbeat=1, emit=logs,
        )
        sup = daemon.Daemon(
            [worker], interval=0.05, stuck_after=5, fatal_after=10,
            emit=logs, notify=lambda _m: None,
        )
        # La morte del thread è voluta: niente traceback del threading nel test.
        with patch.object(threading, "excepthook", lambda _args: None):
            self.assertEqual(sup.run(), 1)
        self.assertEqual(len([line for line in logs.lines if "worker terminato" in line[1]]), 1)


class InstallCachesTests(unittest.TestCase):
    def test_caches_installed_per_collector(self):
        class FakeIncremental:
            def __init__(self, normalizer):
                self.normalizer = normalizer

            def normalize(self, path):
                return ("inc", self.normalizer, path)

        class FakeStat:
            def __init__(self, loader, **options):
                self.loader = loader
                self.options = options
                self.calls = 0

            def get(self, path):
                self.calls += 1
                if str(path) == "missing":
                    raise FileNotFoundError(path)
                return self.loader(path)

        modules = {
            "claude-history": load("c_inst", "claude-history-collector.py"),
            "codex-history": load("x_inst", "codex-history-collector.py"),
            "provider-session-states": load("p_inst", "provider-session-state-collector.py"),
        }
        original_records = modules["provider-session-states"].recent_json_records
        deps = {"incremental": FakeIncremental, "stat": FakeStat,
                "claude_normalizer": "CL", "codex_normalizer": "CX"}
        daemon.install_caches(modules, deps)
        self.assertEqual(modules["claude-history"].normalize_transcript(Path("p"))[:2], ("inc", "CL"))
        self.assertEqual(modules["codex-history"].normalize_transcript(Path("p"))[:2], ("inc", "CX"))
        provider = modules["provider-session-states"]
        self.assertEqual(provider.recent_json_records(Path("missing")), [])
        self.assertIsNot(provider.recent_json_records, original_records)
        self.assertIsNot(modules["claude-history"]._read_json_file, provider._read_json_file)
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "a.jsonl"
            f.write_text('{"a": 1}\n')
            self.assertEqual(provider.recent_json_records(f), [{"a": 1}])


if __name__ == "__main__":
    unittest.main()
