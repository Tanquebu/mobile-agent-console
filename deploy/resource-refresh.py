#!/usr/bin/env python3
"""Bridge socket one-shot: solo due misure host ad argv fissi (ADR 018)."""

import argparse
import json
import subprocess
import sys
from pathlib import Path


def refresh(resource: str, workspace: Path) -> bool:
    commands = {
        "cpu": [sys.executable, str(Path(__file__).with_name("cpu-load-collector.py")),
                "--output", str(workspace / ".mobile-agent-console/cpu-load.json"), "--force"],
        "disk": [sys.executable, str(Path(__file__).with_name("disk-space-collector.py")),
                 "--output", str(workspace / ".mobile-agent-console/disk-space.json")],
    }
    if resource not in commands:
        return False
    try:
        result = subprocess.run(commands[resource], shell=False, timeout=5, check=False,
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--workspace", required=True, type=Path)
    args = parser.parse_args()
    try:
        request = json.loads(sys.stdin.buffer.readline(257))
        valid = (isinstance(request, dict) and set(request) == {"resource"}
                 and isinstance(request["resource"], str))
        ok = valid and refresh(request["resource"], args.workspace)
    except (ValueError, TypeError):
        ok = False
    print(json.dumps({"ok": bool(ok)}), flush=True)


if __name__ == "__main__":
    main()
