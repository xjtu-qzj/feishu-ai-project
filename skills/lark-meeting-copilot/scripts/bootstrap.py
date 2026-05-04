#!/usr/bin/env python3
from __future__ import annotations

import argparse
import subprocess
from pathlib import Path
from typing import Any

from common import (
    CONFIG_PATH,
    auth_status,
    default_config,
    load_config,
    primary_calendar,
    print_json,
    save_json,
)
from sync_meeting_jobs import sync_jobs
from validate_config import check_route


def command_ok(args: list[str]) -> dict[str, Any]:
    try:
        proc = subprocess.run(args, text=True, capture_output=True, timeout=8)
        return {"ok": proc.returncode == 0, "returncode": proc.returncode, "stdout": proc.stdout.strip()[-500:], "stderr": proc.stderr.strip()[-500:]}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def load_or_create_config(path: Path, *, dry_run: bool) -> tuple[dict[str, Any], bool]:
    if path.exists():
        cfg = load_config(path)
        return cfg, False
    cfg = default_config()
    cfg["_config_path"] = str(path)
    if not dry_run:
        save_json(path, cfg)
    return cfg, True


def bootstrap(config_path: str, *, dry_run: bool = False, sync_cron: bool = True) -> dict[str, Any]:
    path = Path(config_path).expanduser()
    cfg, created = load_or_create_config(path, dry_run=dry_run)
    cfg["_config_path"] = str(path)
    checks: dict[str, Any] = {
        "config_created": created,
        "lark_cli": command_ok([cfg.get("lark_cli"), "--help"]) if cfg.get("lark_cli") else {"ok": False, "reason": "missing lark_cli"},
        "openclaw_cli": command_ok([cfg.get("openclaw_cli"), "--help"]) if cfg.get("openclaw_cli") else {"ok": False, "reason": "missing openclaw_cli"},
    }
    try:
        auth = auth_status(cfg)
        checks["feishu_auth"] = {"ok": True, "user": auth.get("userName", ""), "token_status": auth.get("tokenStatus", "")}
    except Exception as exc:
        checks["feishu_auth"] = {"ok": False, "error": str(exc)}
    try:
        calendar_id, calendar = primary_calendar(cfg)
        cfg["calendar_id"] = calendar_id
        checks["primary_calendar"] = {"ok": True, "calendar_id": calendar_id, "calendar": calendar}
    except Exception as exc:
        checks["primary_calendar"] = {"ok": False, "error": str(exc)}

    route_results = [check_route(cfg, route) for route in cfg.get("routes", [])]
    checks["routes"] = route_results
    cron_result = None
    if sync_cron:
        try:
            cron_result = sync_jobs(cfg, dry_run=dry_run)
        except Exception as exc:
            cron_result = {"ok": False, "error": str(exc)}
    if not dry_run:
        data = {k: v for k, v in cfg.items() if not k.startswith("_")}
        save_json(path, data)
    return {"ok": checks["lark_cli"].get("ok") and checks["openclaw_cli"].get("ok"), "config": str(path), "checks": checks, "cron": cron_result}


def main() -> None:
    parser = argparse.ArgumentParser(description="Bootstrap lark-meeting-copilot for the current OpenClaw + Feishu account.")
    parser.add_argument("--config", default=str(CONFIG_PATH))
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--no-sync-cron", action="store_true")
    args = parser.parse_args()
    print_json(bootstrap(args.config, dry_run=args.dry_run, sync_cron=not args.no_sync_cron))


if __name__ == "__main__":
    main()
