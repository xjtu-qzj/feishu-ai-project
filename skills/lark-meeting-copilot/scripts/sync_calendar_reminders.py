#!/usr/bin/env python3
from __future__ import annotations

import argparse
import os
import plistlib
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from common import (
    add_common_args,
    compact_event,
    event_has_prebrief_reminder,
    event_passes_optional_tag,
    event_start_ts,
    get_calendar_event,
    list_calendar_events,
    list_event_attendees,
    load_config,
    load_state,
    mark_event_roles,
    meeting_key,
    normalize_attendees,
    now_in_tz,
    print_json,
    reminder_minutes,
    save_state,
    stable_hash,
)


LABEL_PREFIX = "ai.openclaw.lark-meeting-copilot.reminder"


def schedule_time(event: dict[str, Any], minutes: int) -> int:
    return event_start_ts(event) - minutes * 60


def launchd_calendar_dict(dt: datetime) -> dict[str, int]:
    return {"Month": dt.month, "Day": dt.day, "Hour": dt.hour, "Minute": dt.minute}


def write_one_shot_launchd(cfg: dict[str, Any], key: str, send_at_ts: int, *, dry_run: bool = False) -> dict[str, Any]:
    tz = ZoneInfo(cfg.get("timezone", "Asia/Shanghai"))
    send_at = datetime.fromtimestamp(send_at_ts, tz)
    label = f"{LABEL_PREFIX}.{key}"
    plist_path = Path.home() / "Library" / "LaunchAgents" / f"{label}.plist"
    send_script = Path(__file__).resolve().parent / "send_reminder.py"
    logs = Path.home() / ".openclaw" / "logs"
    plist = {
        "Label": label,
        "ProgramArguments": [
            "/usr/bin/python3",
            str(send_script),
            "--key",
            key,
            "--launchd-label",
            label,
            "--plist-path",
            str(plist_path),
        ],
        "StartCalendarInterval": launchd_calendar_dict(send_at),
        "RunAtLoad": False,
        "WorkingDirectory": str(send_script.parent),
        "StandardOutPath": str(logs / "lark-meeting-copilot-reminder.out.log"),
        "StandardErrorPath": str(logs / "lark-meeting-copilot-reminder.err.log"),
        "EnvironmentVariables": {
            "HOME": str(Path.home()),
            "PATH": f"{Path.home()}/.openclaw/tools/node/bin:/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin",
        },
    }
    if dry_run:
        return {"label": label, "plist_path": str(plist_path), "send_at": send_at.isoformat(), "plist": plist}
    logs.mkdir(parents=True, exist_ok=True)
    plist_path.parent.mkdir(parents=True, exist_ok=True)
    with plist_path.open("wb") as f:
        plistlib.dump(plist, f)

    domain = f"gui/{os.getuid()}"
    subprocess.run(["launchctl", "bootout", domain, str(plist_path)], text=True, capture_output=True)
    bootstrap = subprocess.run(["launchctl", "bootstrap", domain, str(plist_path)], text=True, capture_output=True)
    enable = subprocess.run(["launchctl", "enable", f"{domain}/{label}"], text=True, capture_output=True)
    return {
        "label": label,
        "plist_path": str(plist_path),
        "send_at": send_at.isoformat(),
        "bootstrap": {"returncode": bootstrap.returncode, "stderr": bootstrap.stderr.strip()},
        "enable": {"returncode": enable.returncode, "stderr": enable.stderr.strip()},
    }


def remove_launchd_job(job: dict[str, Any], *, dry_run: bool = False) -> dict[str, Any]:
    plist_path = job.get("plist_path")
    label = job.get("label")
    result = {"label": label, "plist_path": plist_path}
    if not plist_path:
        result["skipped"] = True
        return result
    path = Path(plist_path)
    if dry_run:
        result["dry_run"] = True
        result["exists"] = path.exists()
        return result
    subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}", str(path)], text=True, capture_output=True)
    try:
        path.unlink()
        result["removed"] = True
    except FileNotFoundError:
        result["removed"] = False
        result["missing"] = True
    except Exception as exc:
        result["removed"] = False
        result["error"] = str(exc)
    return result


def cleanup_finished_jobs(state: dict[str, Any], *, dry_run: bool = False) -> list[dict[str, Any]]:
    cleaned = []
    for key, entry in state.get("meetings", {}).items():
        if entry.get("status") != "sent":
            continue
        job = entry.get("reminder_job") or {}
        if not job.get("plist_path") or not Path(job["plist_path"]).exists():
            continue
        result = {"key": key, **remove_launchd_job(job, dry_run=dry_run)}
        cleaned.append(result)
    return cleaned


def cancel_pending_entry(
    state: dict[str, Any],
    key: str,
    *,
    reason: str,
    tz_name: str,
    dry_run: bool = False,
) -> dict[str, Any] | None:
    entry = state.get("meetings", {}).get(key)
    if not entry or entry.get("status") == "sent":
        return None
    cleanup = remove_launchd_job(entry.get("reminder_job") or {}, dry_run=dry_run)
    if not dry_run:
        entry["status"] = "cancelled"
        entry["cancelled_at"] = now_in_tz(tz_name).isoformat(timespec="seconds")
        entry["cancel_reason"] = reason
    return {"key": key, "reason": reason, "cleanup": cleanup}


def run_sync(cfg: dict[str, Any], *, dry_run: bool = False, send_overdue: bool = False) -> dict[str, Any]:
    tz_name = cfg.get("timezone", "Asia/Shanghai")
    now = now_in_tz(tz_name)
    end = now + timedelta(hours=int(cfg.get("scan_window_hours", 72)))
    required_minutes = int(cfg.get("trigger", {}).get("reminder_minutes", cfg.get("pre_meeting_offset_minutes", 5)))
    state = load_state(cfg)
    state.setdefault("meetings", {})
    cleaned_jobs = cleanup_finished_jobs(state, dry_run=dry_run)
    events = list_calendar_events(cfg, int(now.timestamp()), int(end.timestamp()))
    scheduled = []
    skipped = []
    cancelled = []

    for listed_event in events:
        event_id = listed_event.get("event_id")
        if not event_id:
            skipped.append({"reason": "missing event_id", "event": listed_event})
            continue
        try:
            event = get_calendar_event(cfg, event_id)
        except Exception as exc:
            skipped.append({"event_id": event_id, "summary": listed_event.get("summary"), "reason": "event detail fetch failed", "error": str(exc)})
            continue
        key = meeting_key(cfg["calendar_id"], event)
        if event.get("status") == "cancelled":
            cancelled_item = cancel_pending_entry(state, key, reason="calendar event cancelled", tz_name=tz_name, dry_run=dry_run)
            if cancelled_item:
                cancelled.append(cancelled_item)
            skipped.append({"event_id": event.get("event_id"), "reason": "cancelled"})
            continue
        if not event_has_prebrief_reminder(cfg, event):
            cancelled_item = cancel_pending_entry(state, key, reason="matching calendar reminder removed", tz_name=tz_name, dry_run=dry_run)
            if cancelled_item:
                cancelled.append(cancelled_item)
            skipped.append({"event_id": event.get("event_id"), "summary": event.get("summary"), "reason": "no matching calendar reminder", "reminders": reminder_minutes(event)})
            continue
        if not event_passes_optional_tag(cfg, event):
            cancelled_item = cancel_pending_entry(state, key, reason="optional tag filter not matched", tz_name=tz_name, dry_run=dry_run)
            if cancelled_item:
                cancelled.append(cancelled_item)
            skipped.append({"event_id": event.get("event_id"), "summary": event.get("summary"), "reason": "optional tag filter not matched"})
            continue
        try:
            attendees_raw = list_event_attendees(cfg, event["event_id"])
        except Exception as exc:
            attendees_raw = event.get("attendees", [])
            if not attendees_raw:
                skipped.append(
                    {
                        "event_id": event.get("event_id"),
                        "summary": event.get("summary"),
                        "reason": "attendees unavailable",
                        "error": str(exc),
                    }
                )
                continue
        attendees = mark_event_roles(normalize_attendees(attendees_raw, cfg), event)
        if not attendees:
            skipped.append({"event_id": event.get("event_id"), "summary": event.get("summary"), "reason": "no resolvable attendees"})
            continue
        send_at_ts = schedule_time(event, required_minutes)
        entry = {
            "key": key,
            "event": compact_event(event),
            "attendees": attendees,
            "reminder_minutes": required_minutes,
            "send_at_ts": send_at_ts,
            "status": state["meetings"].get(key, {}).get("status", "scheduled"),
            "content_hash": stable_hash([compact_event(event), attendees, required_minutes]),
        }
        state["meetings"][key] = {**state["meetings"].get(key, {}), **entry}
        if entry["status"] == "sent":
            skipped.append({"key": key, "summary": event.get("summary"), "reason": "already sent"})
            continue
        if send_at_ts <= int(now.timestamp()):
            if send_overdue:
                scheduled.append({"key": key, "summary": event.get("summary"), "reason": "overdue; run send_reminder.py --key manually"})
            else:
                skipped.append({"key": key, "summary": event.get("summary"), "reason": "reminder time already passed"})
            continue
        job = write_one_shot_launchd(cfg, key, send_at_ts, dry_run=dry_run)
        state["meetings"][key]["reminder_job"] = job
        scheduled.append({"key": key, "summary": event.get("summary"), "job": job})

    if not dry_run:
        save_state(cfg, state)
    return {"scheduled": scheduled, "skipped": skipped, "cancelled": cancelled, "cleaned_jobs": cleaned_jobs, "state_path": cfg.get("state_path")}


def main() -> None:
    parser = argparse.ArgumentParser(description="Sync Feishu calendar reminders into one-shot local reminder jobs.")
    add_common_args(parser)
    parser.add_argument("--send-overdue", action="store_true", help="Do not schedule past reminders; report them for manual send")
    args = parser.parse_args()
    cfg = load_config(args.config)
    print_json(run_sync(cfg, dry_run=args.dry_run, send_overdue=args.send_overdue))


if __name__ == "__main__":
    main()
