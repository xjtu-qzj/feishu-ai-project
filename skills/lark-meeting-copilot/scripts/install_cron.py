#!/usr/bin/env python3
from __future__ import annotations

import argparse
from pathlib import Path

from common import print_json


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Deprecated: minute-level calendar polling is disabled for lark-meeting-copilot."
    )
    parser.add_argument("--config", default=None, help="Accepted for backward compatibility; not used")
    parser.add_argument("--name", default="deprecated-calendar-polling")
    parser.add_argument("--every", default="disabled")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    script_dir = Path(__file__).resolve().parent
    print_json(
        {
            "ok": False,
            "deprecated": True,
            "reason": "This skill now uses Feishu Calendar reminders as the trigger. Recurring minute polling is intentionally not installed.",
            "next_steps": [
                f"Use {script_dir / 'sync_calendar_reminders.py'} after calendar events are created or updated.",
                f"Use {script_dir / 'install_event_listener.py'} to install an event-driven Feishu calendar listener.",
            ],
            "ignored_args": {"config": args.config, "name": args.name, "every": args.every, "dry_run": args.dry_run},
        }
    )


if __name__ == "__main__":
    main()
