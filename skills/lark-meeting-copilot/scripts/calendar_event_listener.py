#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from common import add_common_args, lark_args, load_config, print_json


CALENDAR_RE = re.compile(r"calendar", re.I)


def looks_like_calendar_event(line: str) -> bool:
    if CALENDAR_RE.search(line):
        return True
    try:
        payload: Any = json.loads(line)
    except Exception:
        return False
    return CALENDAR_RE.search(json.dumps(payload, ensure_ascii=False)) is not None


def run_sync(config_path: str | None, *, dry_run: bool = False) -> dict[str, Any]:
    script = Path(__file__).resolve().parent / "sync_calendar_reminders.py"
    cmd = ["/usr/bin/python3", str(script)]
    if config_path:
        cmd.extend(["--config", config_path])
    if dry_run:
        cmd.append("--dry-run")
    proc = subprocess.run(cmd, text=True, capture_output=True)
    summary: Any
    try:
        payload = json.loads(proc.stdout)
        summary = {
            "scheduled": len(payload.get("scheduled", [])),
            "skipped": len(payload.get("skipped", [])),
            "cancelled": len(payload.get("cancelled", [])),
            "cleaned_jobs": len(payload.get("cleaned_jobs", [])),
            "scheduled_items": payload.get("scheduled", [])[:5],
            "state_path": payload.get("state_path", ""),
        }
    except Exception:
        summary = proc.stdout.strip()[-1200:]
    return {
        "returncode": proc.returncode,
        "summary": summary,
        "stderr": proc.stderr.strip()[-1200:],
    }


def subscribe_command(cfg: dict[str, Any], event_types: str | None) -> list[str]:
    cmd = lark_args(cfg, "event", "+subscribe", "--as", "bot", "--compact", "--quiet")
    if event_types:
        cmd.extend(["--event-types", event_types])
    return cmd


def main() -> None:
    parser = argparse.ArgumentParser(description="Listen for Feishu calendar events and sync one-shot reminder jobs.")
    add_common_args(parser)
    parser.add_argument("--event-types", help="Optional comma-separated Feishu event types. Omit for catch-all subscribed events.")
    parser.add_argument("--debounce-seconds", type=int, default=20)
    parser.add_argument("--once", action="store_true", help="Run one sync and exit; useful for launchd/manual checks")
    args = parser.parse_args()

    cfg = load_config(args.config)
    config_path = cfg.get("_config_path")
    initial = run_sync(config_path, dry_run=args.dry_run)
    if args.once:
        print_json({"ok": initial["returncode"] == 0, "mode": "once", "sync": initial})
        return

    event_types = args.event_types or cfg.get("trigger", {}).get("event_types", "")
    cmd = subscribe_command(cfg, event_types)
    proc = subprocess.Popen(cmd, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, bufsize=1)
    last_sync = time.monotonic()
    print(json.dumps({"ok": True, "listening": True, "cmd": cmd, "initial_sync": initial}, ensure_ascii=False), flush=True)

    assert proc.stdout is not None
    for line in proc.stdout:
        line = line.strip()
        if not line:
            continue
        if not looks_like_calendar_event(line):
            continue
        now = time.monotonic()
        if now - last_sync < args.debounce_seconds:
            print(json.dumps({"calendar_event": True, "action": "debounced"}, ensure_ascii=False), flush=True)
            continue
        last_sync = now
        result = run_sync(config_path, dry_run=args.dry_run)
        print(json.dumps({"calendar_event": True, "action": "synced", "sync": result}, ensure_ascii=False), flush=True)

    code = proc.wait()
    print(json.dumps({"ok": False, "reason": "event subscription exited", "returncode": code}, ensure_ascii=False), flush=True)
    sys.exit(code)


if __name__ == "__main__":
    main()
