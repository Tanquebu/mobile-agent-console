#!/usr/bin/env python3
"""Demone unico dei collector di cronologia e stato dei provider (PERF-COLL-01).

Sostituisce i tre timer oneshot (claude-history, codex-history,
provider-session-states) con un processo persistente: un thread per collector,
cache incrementali dei transcript e riscrittura dei file solo se il contenuto
cambia (o al heartbeat). Il contenuto dei file è quello dei collector oneshot:
il demone chiama le loro funzioni `collect()` e di scrittura.
"""
from __future__ import annotations

import argparse
import faulthandler
import importlib.util
import inspect
import os
import signal
import socket
import sys
import threading
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from types import ModuleType

DEPLOY_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(DEPLOY_DIR.parent / "backend"))

COLLECTOR_NAMES = ("claude-history", "codex-history", "provider-session-states")
OUTPUT_FILES = {
    "claude-history": "claude-history.json",
    "codex-history": "codex-history.json",
    "provider-session-states": "provider-session-states.json",
}
SCRIPTS = {
    "claude-history": "claude-history-collector.py",
    "codex-history": "codex-history-collector.py",
    "provider-session-states": "provider-session-state-collector.py",
}
WARNING = "<4>"
INFO = "<6>"


def log(level: str, message: str) -> None:
    sys.stderr.write(f"{level}{message}\n")
    sys.stderr.flush()


def sd_notify(message: str, environ: dict[str, str] | None = None) -> None:
    """Notifica systemd; no-op se NOTIFY_SOCKET manca o l'invio fallisce."""
    address = (os.environ if environ is None else environ).get("NOTIFY_SOCKET")
    if not address:
        return
    if address.startswith("@"):
        address = "\0" + address[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.sendto(message.encode(), address)
    except OSError:
        pass


def load_script(name: str) -> ModuleType:
    path = DEPLOY_DIR / SCRIPTS[name]
    spec = importlib.util.spec_from_file_location(
        "daemon_" + SCRIPTS[name].removesuffix(".py").replace("-", "_"), path
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def short_error(exc: BaseException) -> str:
    text = " ".join(str(exc).split())[:120]
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__


# --- Namespace identici a quelli delle unit oneshot -------------------------

def build_namespace(name: str, options: argparse.Namespace) -> argparse.Namespace:
    output = str(Path(options.output_dir) / OUTPUT_FILES[name])
    common = {"output": output, "tmux_socket_file": options.tmux_socket_file}
    if name == "claude-history":
        return argparse.Namespace(
            **common,
            claude_projects_root=options.claude_projects_root,
            claude_context_cache=options.claude_context_cache,
        )
    if name == "codex-history":
        return argparse.Namespace(**common, codex_sessions_root=options.codex_sessions_root)
    return argparse.Namespace(
        **common,
        codex_sessions_root=options.codex_sessions_root,
        claude_projects_root=options.claude_projects_root,
        claude_context_cache=options.claude_context_cache,
        antigravity_context_cache=options.antigravity_context_cache,
        opencode_db=options.opencode_db,
        opencode_models_cache=options.opencode_models_cache,
    )


def writer_for(name: str, module: ModuleType) -> Callable[[Path, dict[str, object]], None]:
    if name == "provider-session-states":
        return lambda path, payload: module.write_output(path.resolve(), payload)
    if name == "claude-history":
        return lambda path, payload: module.atomic_json_write(path.resolve(), payload)
    return lambda path, payload: module.atomic_json_write(path, payload)


# --- Cache -----------------------------------------------------------------

def default_cache_deps() -> dict[str, object]:
    # Import lazy: l'interfaccia vive in backend/app/services/transcript_cache.py.
    from app.services import claude_transcript_normalizer, codex_transcript_normalizer
    from app.services.transcript_cache import IncrementalTranscriptCache, StatCache

    return {
        "incremental": IncrementalTranscriptCache,
        "stat": StatCache,
        "claude_normalizer": claude_transcript_normalizer,
        "codex_normalizer": codex_transcript_normalizer,
    }


def install_caches(modules: dict[str, ModuleType], deps: dict[str, object] | None = None) -> None:
    """Sostituisce i nomi di modulo dei collector con versioni in cache.

    Ogni collector riceve istanze proprie: nessuna cache è condivisa fra thread.
    """
    deps = default_cache_deps() if deps is None else deps
    incremental, stat = deps["incremental"], deps["stat"]
    if "claude-history" in modules:
        module = modules["claude-history"]
        module.normalize_transcript = incremental(deps["claude_normalizer"]).normalize
        module._read_json_file = stat(module._read_json_file).get
    if "codex-history" in modules:
        module = modules["codex-history"]
        module.normalize_transcript = incremental(deps["codex_normalizer"]).normalize
    if "provider-session-states" in modules:
        module = modules["provider-session-states"]
        original = module.recent_json_records
        default_max = inspect.signature(original).parameters["max_bytes"].default
        # Ogni valore è una lista di record già decodificati (in media oltre
        # 1 MiB): tetto stretto, i transcript attivi sono pochi.
        records = stat(original, max_entries=32)

        def recent_json_records(path: Path, max_bytes: int = default_max):
            if max_bytes != default_max:
                return original(path, max_bytes)
            try:
                return records.get(path)
            except OSError:
                return []

        module.recent_json_records = recent_json_records
        module._read_json_file = stat(module._read_json_file).get


# --- Worker ----------------------------------------------------------------

class Worker:
    def __init__(
        self,
        name: str,
        collect: Callable[[argparse.Namespace], dict[str, object]],
        args: argparse.Namespace,
        write: Callable[[Path, dict[str, object]], None],
        *,
        interval: float,
        heartbeat: float,
        clock: Callable[[], float] = time.monotonic,
        emit: Callable[[str, str], None] = log,
    ) -> None:
        self.name = name
        self.collect = collect
        self.args = args
        self.write = write
        self.interval = interval
        self.heartbeat = heartbeat
        self.clock = clock
        self.emit = emit
        self.output = Path(args.output)
        self.healthy: bool | None = None
        self.error_since: float | None = None  # orologio a muro
        self.round_started: float | None = None
        self.stuck_logged = False
        self.first_round_done = threading.Event()
        self._last_key: dict[str, object] | None = None
        self._last_write: float | None = None

    def _write_if_needed(self, payload: dict[str, object]) -> None:
        # Confronto diretto fra dict (in C, senza serializzare): il payload è
        # costruito da zero a ogni giro, quindi tenerne il riferimento è sicuro.
        key = {name: value for name, value in payload.items() if name != "collected_at"}
        now = self.clock()
        due = self._last_write is None or now - self._last_write >= self.heartbeat
        if key == self._last_key and not due:
            return
        self.write(self.output, payload)
        self._last_key = key
        self._last_write = now

    def run_round(self) -> None:
        self.round_started = self.clock()
        try:
            self._write_if_needed(self.collect(self.args))
        except Exception as exc:  # noqa: BLE001 - un giro fallito non ferma il worker
            if self.healthy is not False:
                self.error_since = time.time()
                self.emit(WARNING, f"{self.name}: errore ({short_error(exc)})")
            self.healthy = False
        else:
            if self.healthy is False:
                self.emit(INFO, f"{self.name}: di nuovo ok")
            self.healthy = True
            self.error_since = None
        finally:
            self.round_started = None
            self.stuck_logged = False
            self.first_round_done.set()

    def loop(self, stop: threading.Event) -> None:
        while not stop.is_set():
            started = self.clock()
            self.run_round()
            stop.wait(max(0.0, self.interval - (self.clock() - started)))


class Daemon:
    def __init__(
        self,
        workers: list[Worker],
        *,
        interval: float,
        stuck_after: float,
        fatal_after: float,
        clock: Callable[[], float] = time.monotonic,
        emit: Callable[[str, str], None] = log,
        notify: Callable[[str], None] = sd_notify,
    ) -> None:
        self.workers = workers
        self.interval = interval
        self.stuck_after = stuck_after
        self.fatal_after = fatal_after
        self.clock = clock
        self.emit = emit
        self.notify = notify
        self.stop = threading.Event()
        self.exit_code = 0
        self.ready_sent = False

    def check(self) -> bool:
        """Controlla giri bloccati; True se serve uscire con errore."""
        now = self.clock()
        for worker in self.workers:
            started = worker.round_started
            if started is None:
                continue
            elapsed = now - started
            if elapsed > self.fatal_after:
                self.emit(WARNING, f"{worker.name}: giro bloccato da oltre {self.fatal_after:g}s, uscita")
                return True
            if elapsed > self.stuck_after and not worker.stuck_logged:
                worker.stuck_logged = True
                self.emit(WARNING, f"{worker.name}: giro in corso da oltre {self.stuck_after:g}s")
        return False

    def status(self) -> str:
        bad = [worker for worker in self.workers if worker.healthy is False]
        if bad:
            since = bad[0].error_since
            when = datetime.fromtimestamp(since).strftime("%H:%M:%S") if since else "?"
            return f"{bad[0].name}: errore da {when}"
        ok = sum(1 for worker in self.workers if worker.healthy)
        return f"{ok}/{len(self.workers)} ok"

    def tick(self) -> None:
        if not self.ready_sent and all(w.first_round_done.is_set() for w in self.workers):
            self.ready_sent = True
            self.notify("READY=1")
        self.notify(f"WATCHDOG=1\nSTATUS={self.status()}")

    def run(self) -> int:
        threads = [
            threading.Thread(target=worker.loop, args=(self.stop,), name=worker.name, daemon=True)
            for worker in self.workers
        ]
        for thread in threads:
            thread.start()
        last_tick = None
        while not self.stop.is_set():
            dead = [thread.name for thread in threads if not thread.is_alive()]
            if dead and not self.stop.is_set():
                # Un worker morto non verrebbe più rilevato dal watchdog, che
                # parte dal thread principale: meglio uscire e far riavviare.
                self.emit(WARNING, f"{','.join(dead)}: worker terminato, uscita")
                self.exit_code = 1
                self.stop.set()
                break
            if self.check():
                self.exit_code = 1
                self.stop.set()
                break
            now = self.clock()
            if last_tick is None or now - last_tick >= self.interval or (
                not self.ready_sent and all(w.first_round_done.is_set() for w in self.workers)
            ):
                last_tick = now
                self.tick()
            # Controlli al più ogni secondo: READY=1 tempestivo e rilevazione
            # dei giri bloccati; le notifiche watchdog restano ogni `interval`.
            self.stop.wait(min(self.interval, 1.0))
        for thread in threads:
            if self.exit_code == 0:
                thread.join(timeout=5)
        return self.exit_code


def parse_options(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--tmux-socket-file", required=True)
    parser.add_argument("--claude-projects-root")
    parser.add_argument("--claude-context-cache")
    parser.add_argument("--codex-sessions-root")
    parser.add_argument("--antigravity-context-cache")
    parser.add_argument("--opencode-db")
    parser.add_argument("--opencode-models-cache")
    parser.add_argument("--collectors", default=",".join(COLLECTOR_NAMES))
    parser.add_argument("--interval", type=float, default=5)
    parser.add_argument("--heartbeat", type=float, default=10)
    parser.add_argument("--stuck-after", type=float, default=60)
    parser.add_argument("--fatal-after", type=float, default=300)
    options = parser.parse_args(argv)
    names = [item.strip() for item in options.collectors.split(",") if item.strip()]
    unknown = [item for item in names if item not in COLLECTOR_NAMES]
    if unknown or not names:
        parser.error(f"collector non validi: {','.join(unknown) or '(nessuno)'}")
    options.collector_names = names
    required = {
        "claude-history": ["claude_projects_root", "claude_context_cache"],
        "codex-history": ["codex_sessions_root"],
        "provider-session-states": ["codex_sessions_root", "claude_projects_root"],
    }
    for name in names:
        for attr in required[name]:
            if getattr(options, attr) is None:
                parser.error(f"--{attr.replace('_', '-')} richiesto da {name}")
    return options


def main(argv: list[str] | None = None) -> int:
    faulthandler.enable()
    options = parse_options(argv)
    modules = {name: load_script(name) for name in options.collector_names}
    install_caches(modules)
    workers = []
    for name in options.collector_names:
        module = modules[name]
        workers.append(
            Worker(
                name, module.collect, build_namespace(name, options), writer_for(name, module),
                interval=options.interval, heartbeat=options.heartbeat,
            )
        )
    daemon = Daemon(
        workers, interval=options.interval, stuck_after=options.stuck_after,
        fatal_after=options.fatal_after,
    )
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda *_: daemon.stop.set())
    log(INFO, f"collector-daemon avviato: {','.join(options.collector_names)} ogni {options.interval:g}s")
    code = daemon.run()
    log(INFO if code == 0 else WARNING, f"collector-daemon in uscita (codice {code})")
    return code


if __name__ == "__main__":
    sys.exit(main())
