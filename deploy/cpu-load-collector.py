#!/usr/bin/env python3
"""Campiona la CPU host senza processi, cmdline o socket (ADR 018)."""

import argparse
import fcntl
import json
import math
import os
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path


def read_counters(path: Path = Path("/proc/stat")) -> dict:
    lines = path.read_text(encoding="ascii").splitlines()
    values = [int(value) for value in lines[0].split()[1:9]]
    cores = sum(line.startswith("cpu") and line[3:4].isdigit() for line in lines)
    if not lines[0].startswith("cpu ") or len(values) != 8 or min(values) < 0 or cores < 1:
        raise ValueError("invalid CPU counters")
    # guest e guest_nice sono già compresi in user/nice; iowait non è CPU occupata.
    return {"total": sum(values), "idle": values[3] + values[4], "cpu_count": cores}


def read_cursor(path: Path) -> dict | None:
    try:
        with path.open(encoding="utf-8") as stream:
            value = json.loads(stream.read(8193))
        if not isinstance(value, dict):
            return None
        if any(type(value[key]) is not int or value[key] < 0
               for key in ("total", "idle", "cpu_count")):
            return None
        if any(type(value[key]) not in (int, float) or not math.isfinite(value[key])
               or value[key] < 0 for key in ("at", "high_seconds")):
            return None
        if type(value["alert"]) is not bool:
            return None
        return value
    except (OSError, ValueError, KeyError):
        return None


def measure(current: dict, previous: dict | None, at: float,
            critical_percent: float = 90, recovery_percent: float = 80,
            critical_seconds: float = 60) -> tuple[dict, dict]:
    cursor = {**current, "at": at, "high_seconds": 0.0, "alert": False}
    result = {"schema_version": 1, "collected_at": datetime.now(UTC).isoformat(),
              "available": False, "cpu_count": current["cpu_count"],
              "used_percent": None, "alert": False}
    if previous is None:
        return result, cursor
    elapsed = at - previous["at"]
    total = current["total"] - previous["total"]
    idle = current["idle"] - previous["idle"]
    if (not 1 <= elapsed <= 90 or previous["cpu_count"] != current["cpu_count"]
            or total <= 0 or not 0 <= idle <= total):
        return result, cursor
    percent = 100 * (total - idle) / total
    high_seconds = previous["high_seconds"] + elapsed if percent >= critical_percent else 0.0
    alert = percent > recovery_percent and (previous["alert"] or high_seconds >= critical_seconds)
    cursor.update(high_seconds=min(high_seconds, critical_seconds), alert=alert)
    result.update(available=True, used_percent=round(percent, 1), alert=alert)
    return result, cursor


def write_atomic(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=f".{path.name}.", delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(payload, stream)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def collect(output: Path, force: bool = False) -> None:
    output.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with output.with_name(".cpu-load.lock").open("a") as lock:
        os.chmod(lock.name, 0o600)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        collect_locked(output, force)


def collect_locked(output: Path, force: bool) -> None:
    critical = float(os.environ.get("MAC_CPU_LOAD_CRITICAL_PERCENT", "90"))
    recovery = float(os.environ.get("MAC_CPU_LOAD_RECOVERY_PERCENT", "80"))
    duration = float(os.environ.get("MAC_CPU_LOAD_CRITICAL_SECONDS", "60"))
    if not (0 <= recovery < critical <= 100 and 30 <= duration <= 600):
        raise SystemExit("soglie CPU non valide")
    cursor_path = output.with_name(".cpu-load-cursor.json")
    try:
        current = read_counters()
        previous = read_cursor(cursor_path)
        at = time.monotonic()
        if force and previous is not None and 0 <= at - previous["at"] < 1:
            time.sleep(1 - (at - previous["at"]))
            current, at = read_counters(), time.monotonic()
        payload, cursor = measure(current, previous, at, critical, recovery, duration)
        if force and not payload["available"]:
            time.sleep(1)
            payload, cursor = measure(read_counters(), cursor, time.monotonic(),
                                      critical, recovery, duration)
    except (OSError, ValueError, IndexError):
        payload = {"schema_version": 1, "collected_at": datetime.now(UTC).isoformat(),
                   "available": False, "cpu_count": None, "used_percent": None, "alert": False}
        cursor = {}
    # Il cursore non è pubblicato dall'API e non contiene dati dei processi.
    write_atomic(cursor_path, cursor)
    write_atomic(output, payload)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    collect(args.output, args.force)


if __name__ == "__main__":
    main()
