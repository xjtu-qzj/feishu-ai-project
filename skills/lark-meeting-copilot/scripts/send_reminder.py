#!/usr/bin/env python3
from __future__ import annotations

import argparse
import os
import subprocess
from pathlib import Path

from build_prebrief import build_cards, discover_sources
from common import add_common_args, iso_now, load_config, load_state, print_json, save_state
from send_prebrief import send_cards


def remove_launchd_job(label: str | None, plist_path: str | None) -> dict:
    if not label and not plist_path:
        return {"skipped": True}
    domain = f"gui/{os.getuid()}"
    results = []
    if plist_path:
        results.append(
            subprocess.run(["launchctl", "bootout", domain, plist_path], text=True, capture_output=True)
        )
        try:
            Path(plist_path).unlink()
        except FileNotFoundError:
            pass
    elif label:
        results.append(
            subprocess.run(["launchctl", "bootout", f"{domain}/{label}"], text=True, capture_output=True)
        )
    return {
        "removed": True,
        "results": [
            {"returncode": r.returncode, "stdout": r.stdout.strip(), "stderr": r.stderr.strip()}
            for r in results
        ],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Send one meeting prebrief at the Feishu calendar reminder time.")
    add_common_args(parser)
    parser.add_argument("--key", required=True, help="State meeting key scheduled by sync_calendar_reminders.py")
    parser.add_argument("--launchd-label", help="LaunchAgent label to remove after run")
    parser.add_argument("--plist-path", help="LaunchAgent plist path to remove after run")
    args = parser.parse_args()

    cfg = load_config(args.config)
    state = load_state(cfg)
    entry = state.get("meetings", {}).get(args.key)
    if not entry:
        print_json({"ok": False, "reason": "meeting key not found", "key": args.key})
        remove_launchd_job(args.launchd_label, args.plist_path)
        return
    if entry.get("status") == "sent" and not args.dry_run:
        print_json({"ok": True, "skipped": True, "reason": "already sent", "key": args.key})
        remove_launchd_job(args.launchd_label, args.plist_path)
        return

    sources = discover_sources(cfg, entry["event"])
    cards = build_cards(cfg, entry["event"], entry.get("attendees", []), sources)
    result = send_cards(cfg, cards, dry_run=args.dry_run, key_prefix=args.key)
    if not args.dry_run:
        entry["status"] = "sent"
        entry["sent_at"] = iso_now(cfg.get("timezone", "Asia/Shanghai"))
        entry["last_send"] = {"sources": cards.get("sources", []), "result": result}
        save_state(cfg, state)
    cleanup = remove_launchd_job(args.launchd_label, args.plist_path)
    print_json({"ok": True, "key": args.key, "result": result, "cleanup": cleanup})


if __name__ == "__main__":
    main()

