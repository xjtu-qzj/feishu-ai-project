#!/usr/bin/env python3
from __future__ import annotations

import argparse
import os
import plistlib
import subprocess
from pathlib import Path

from common import CONFIG_PATH, print_json


LABEL = "ai.openclaw.lark-meeting-copilot.events"


def plist_path(label: str = LABEL) -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{label}.plist"


def bootout(label: str, path: Path) -> dict:
    domain = f"gui/{os.getuid()}"
    results = []
    results.append(subprocess.run(["launchctl", "bootout", domain, str(path)], text=True, capture_output=True))
    results.append(subprocess.run(["launchctl", "bootout", f"{domain}/{label}"], text=True, capture_output=True))
    return {
        "domain": domain,
        "results": [
            {"returncode": item.returncode, "stdout": item.stdout.strip(), "stderr": item.stderr.strip()}
            for item in results
        ],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Install an event-driven Feishu Calendar listener for lark-meeting-copilot.")
    parser.add_argument("--config", default=str(CONFIG_PATH))
    parser.add_argument("--label", default=LABEL)
    parser.add_argument("--event-types", help="Optional comma-separated Feishu event types. Omit for catch-all subscribed events.")
    parser.add_argument("--uninstall", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    path = plist_path(args.label)
    if args.uninstall:
        result = bootout(args.label, path)
        if not args.dry_run:
            try:
                path.unlink()
            except FileNotFoundError:
                pass
        print_json({"ok": True, "action": "uninstall", "plist_path": str(path), "result": result})
        return

    script = Path(__file__).resolve().parent / "calendar_event_listener.py"
    logs = Path.home() / ".openclaw" / "logs"
    program_args = ["/usr/bin/python3", str(script), "--config", str(Path(args.config).expanduser())]
    if args.event_types:
        program_args.extend(["--event-types", args.event_types])
    plist = {
        "Label": args.label,
        "ProgramArguments": program_args,
        "RunAtLoad": True,
        "KeepAlive": True,
        "WorkingDirectory": str(script.parent),
        "StandardOutPath": str(logs / "lark-meeting-copilot-events.out.log"),
        "StandardErrorPath": str(logs / "lark-meeting-copilot-events.err.log"),
        "EnvironmentVariables": {
            "HOME": str(Path.home()),
            "PATH": f"{Path.home()}/.openclaw/tools/node/bin:/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin",
        },
    }
    if args.dry_run:
        print_json({"ok": True, "dry_run": True, "plist_path": str(path), "plist": plist})
        return

    logs.mkdir(parents=True, exist_ok=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as f:
        plistlib.dump(plist, f)
    previous = bootout(args.label, path)
    domain = f"gui/{os.getuid()}"
    bootstrap = subprocess.run(["launchctl", "bootstrap", domain, str(path)], text=True, capture_output=True)
    enable = subprocess.run(["launchctl", "enable", f"{domain}/{args.label}"], text=True, capture_output=True)
    print_json(
        {
            "ok": bootstrap.returncode == 0,
            "plist_path": str(path),
            "previous": previous,
            "bootstrap": {"returncode": bootstrap.returncode, "stdout": bootstrap.stdout.strip(), "stderr": bootstrap.stderr.strip()},
            "enable": {"returncode": enable.returncode, "stdout": enable.stdout.strip(), "stderr": enable.stderr.strip()},
            "logs": {
                "stdout": str(logs / "lark-meeting-copilot-events.out.log"),
                "stderr": str(logs / "lark-meeting-copilot-events.err.log"),
            },
        }
    )


if __name__ == "__main__":
    main()
