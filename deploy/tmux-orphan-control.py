#!/usr/bin/env python3
"""Arresta un solo scope tmux verificato orfano, senza accettare nomi unit client."""

import argparse
import importlib.util
import json
import os
import re
import sys
import time
from pathlib import Path, PurePosixPath


def load_monitor():
    spec = importlib.util.spec_from_file_location(
        "orphan_control_monitor", Path(__file__).with_name("tmux-orphan-state-collector.py")
    )
    monitor = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(monitor)
    monitor.TIMEOUT_SECONDS = 2
    return monitor


monitor = load_monitor()
PROPERTIES = monitor.PROPERTIES + ",ControlGroup"


def fingerprint_matches(block: dict, pane_pid: int, control_id: str, grace_seconds: int,
                        now: float) -> bool:
    unit = block.get("Id", "")
    description = monitor.DESCRIPTION_PATTERN.fullmatch(block.get("Description", ""))
    entered = monitor.optional_integer(block.get("ActiveEnterTimestampMonotonic", ""))
    return bool(monitor.UNIT_PATTERN.fullmatch(unit) and description
                and int(description.group(1)) == pane_pid and entered and entered > 0
                and block.get("ActiveState") == "active"
                and now - entered / 1_000_000 >= grace_seconds
                and monitor.scope_fingerprint(unit, entered) == control_id)


def cgroup_for_pid(proc_root: Path, pid: int) -> str | None:
    try:
        for line in (proc_root / str(pid) / "cgroup").read_text(encoding="ascii").splitlines():
            if line.startswith("0::/"):
                return line[3:]
    except (OSError, UnicodeError):
        pass
    return None


def request_stop(pane_pid: int, control_id: str, *, grace_seconds: int = 300,
                 proc_root: Path = Path("/proc"), now: float | None = None) -> str:
    if (type(pane_pid) is not int or not 1 <= pane_pid <= 2**31 - 1
            or not isinstance(control_id, str) or not re.fullmatch(r"[0-9a-f]{64}", control_id)):
        return "conflict"
    clock = time.monotonic() if now is None else now
    scopes = monitor.run_command([monitor.SYSTEMCTL_BINARY, "--user", "show",
                                  "tmux-spawn-*.scope", "--property", PROPERTIES])
    if scopes is None:
        return "unavailable"
    matches = [block for block in monitor.parse_blocks(scopes)
               if fingerprint_matches(block, pane_pid, control_id, grace_seconds, clock)]
    if len(matches) != 1:
        return "conflict"
    unit = matches[0]["Id"]
    group = matches[0].get("ControlGroup", "")
    if (not group.startswith("/") or ".." in PurePosixPath(group).parts
            or not group.endswith("/" + unit)):
        return "conflict"
    # Il PID originario non è un target di kill. Vanno protetti anche altri
    # pane e il server tmux eventualmente entrati nel medesimo cgroup.
    pane_output = monitor.run_command([monitor.TMUX_BINARY, "list-panes", "-a", "-F",
                                       "#{pane_pid}\t#{pid}"])
    if not pane_output:
        return "unavailable"
    protected = {os.getpid()}
    for line in pane_output.splitlines():
        fields = line.split("\t")
        if len(fields) != 2 or any(not re.fullmatch(r"[1-9][0-9]{0,9}", v) for v in fields):
            return "unavailable"
        protected.update(int(v) for v in fields)
    if pane_pid in protected:
        return "conflict"
    for pid in protected:
        current = cgroup_for_pid(proc_root, pid)
        if current is None:
            return "unavailable"
        if current == group or current.startswith(group + "/"):
            return "conflict"
    # Rivalida l'identità subito prima di inviare l'operazione systemd.
    latest = monitor.run_command([monitor.SYSTEMCTL_BINARY, "--user", "show", unit,
                                  "--property", PROPERTIES])
    if latest is None:
        return "unavailable"
    blocks = monitor.parse_blocks(latest)
    if (len(blocks) != 1 or blocks[0].get("ControlGroup") != group
            or not fingerprint_matches(blocks[0], pane_pid, control_id, grace_seconds,
                                       time.monotonic() if now is None else now)):
        return "conflict"
    stopped = monitor.run_command([monitor.SYSTEMCTL_BINARY, "--user", "--no-block", "stop", "--", unit])
    return "requested" if stopped is not None else "unavailable"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--state-output", required=True, type=Path)
    args = parser.parse_args()
    try:
        request = json.loads(sys.stdin.buffer.readline(1025))
        if (not isinstance(request, dict) or set(request) != {"pane_pid", "control_id", "confirmed"}
                or request["confirmed"] is not True):
            result = "conflict"
        else:
            result = request_stop(request["pane_pid"], request["control_id"])
    except (ValueError, TypeError):
        result = "conflict"
    if result == "requested":
        # Aggiorna il derivato osservativo; un arresto in corso può ancora
        # comparire e non viene annunciato come già completato.
        try:
            monitor.write_state(args.state_output, monitor.collect_state())
        except OSError:
            pass
    print(json.dumps({"status": result}), flush=True)


if __name__ == "__main__":
    main()
