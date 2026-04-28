#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from build_prebrief import build_cards, discover_sources
from common import (
    CopilotError,
    add_common_args,
    compact_event,
    event_has_prebrief_reminder,
    event_passes_optional_tag,
    event_start_ts,
    format_ts,
    get_calendar_event,
    iso_now,
    list_calendar_events,
    list_event_attendees,
    load_config,
    load_state,
    mark_event_roles,
    meeting_key,
    normalize_attendees,
    now_in_tz,
    print_json,
    save_state,
    send_markdown,
    stable_hash,
)
from send_prebrief import send_cards


def event_matches(cfg: dict[str, Any], event: dict[str, Any]) -> bool:
    return (
        event.get("status") != "cancelled"
        and event_has_prebrief_reminder(cfg, event)
        and event_passes_optional_tag(cfg, event)
    )


def schedule_entry(cfg: dict[str, Any], event: dict[str, Any], attendees: list[dict[str, Any]]) -> dict[str, Any]:
    start_ts = event_start_ts(event)
    reminder_offset = int(cfg.get("trigger", {}).get("reminder_minutes", cfg.get("pre_meeting_offset_minutes", 5)))
    send_at_ts = start_ts - reminder_offset * 60
    tz = cfg.get("timezone", "Asia/Shanghai")
    content_hash = stable_hash([compact_event(event), attendees])
    return {
        "key": meeting_key(cfg["calendar_id"], event),
        "event": compact_event(event),
        "attendees": attendees,
        "send_at_ts": send_at_ts,
        "send_at": format_ts(send_at_ts, tz),
        "content_hash": content_hash,
        "status": "scheduled",
        "updated_at": iso_now(tz),
    }


def send_entry(cfg: dict[str, Any], entry: dict[str, Any], *, dry_run: bool, force: bool = False) -> dict[str, Any]:
    sources = discover_sources(cfg, entry["event"])
    cards = build_cards(cfg, entry["event"], entry.get("attendees", []), sources)
    result = send_cards(cfg, cards, dry_run=dry_run, key_prefix=entry["key"])
    return {
        "sent_at": iso_now(cfg.get("timezone", "Asia/Shanghai")),
        "dry_run": dry_run,
        "force": force,
        "sources": cards.get("sources", []),
        "result": result,
    }


def run_scan(cfg: dict[str, Any], *, send_due: bool, force_event_id: str | None, dry_run: bool) -> dict[str, Any]:
    tz_name = cfg.get("timezone", "Asia/Shanghai")
    now = now_in_tz(tz_name)
    end = now + timedelta(hours=int(cfg.get("scan_window_hours", 72)))
    state = load_state(cfg)
    state.setdefault("meetings", {})
    events = list_calendar_events(cfg, int(now.timestamp()), int(end.timestamp()))
    seen = []
    actions = []

    for listed_event in events:
        if not listed_event.get("event_id"):
            continue
        try:
            event = get_calendar_event(cfg, listed_event["event_id"])
        except Exception:
            event = listed_event
        if not event_matches(cfg, event) and event.get("event_id") != force_event_id:
            continue
        try:
            attendees_raw = list_event_attendees(cfg, event["event_id"])
        except Exception:
            attendees_raw = event.get("attendees", [])
        attendees = mark_event_roles(normalize_attendees(attendees_raw, cfg), event)
        if not attendees:
            continue
        entry = schedule_entry(cfg, event, attendees)
        key = entry["key"]
        existing = state["meetings"].get(key, {})
        if existing.get("content_hash") == entry["content_hash"] and existing.get("status") == "sent":
            entry = {**existing, **entry, "status": "sent"}
        elif existing.get("status") == "sent" and existing.get("content_hash") != entry["content_hash"]:
            entry["status"] = "rescheduled"
        elif existing:
            entry = {**existing, **entry}
        state["meetings"][key] = entry
        seen.append({"key": key, "summary": event.get("summary"), "send_at": entry["send_at"], "status": entry["status"]})

    now_ts = int(now.timestamp())
    grace = int(cfg.get("late_send_grace_minutes", 30)) * 60
    for key, entry in list(state["meetings"].items()):
        event_id = entry.get("event", {}).get("event_id")
        should_force = force_event_id and event_id == force_event_id
        if entry.get("status") == "sent" and not should_force:
            continue
        if should_force:
            send_result = send_entry(cfg, entry, dry_run=dry_run, force=True)
            entry["status"] = "sent" if not dry_run else "dry_run_sent"
            entry["last_send"] = send_result
            actions.append({"key": key, "action": "force_send", "event_id": event_id})
            continue
        if not send_due:
            continue
        send_at_ts = int(entry.get("send_at_ts", 0))
        if send_at_ts <= now_ts <= send_at_ts + grace:
            send_result = send_entry(cfg, entry, dry_run=dry_run)
            entry["status"] = "sent" if not dry_run else "dry_run_sent"
            entry["last_send"] = send_result
            actions.append({"key": key, "action": "send_due", "event_id": event_id})
        elif now_ts > send_at_ts + grace and entry.get("status") in {"scheduled", "rescheduled"}:
            entry["status"] = "skipped_late"
            entry["skipped_at"] = iso_now(tz_name)
            actions.append({"key": key, "action": "skip_late", "event_id": event_id})

    state["updated_at"] = iso_now(tz_name)
    if not dry_run:
        save_state(cfg, state)
    return {"seen": seen, "actions": actions, "state_path": cfg.get("state_path")}


def main() -> None:
    parser = argparse.ArgumentParser(description="Legacy manual repair scanner. Normal triggers come from Feishu Calendar reminders.")
    add_common_args(parser)
    parser.add_argument("--send-due", action="store_true", help="Send cards whose computed send time is due")
    parser.add_argument("--force-event-id", help="Send a specific matching event immediately, regardless of start time")
    args = parser.parse_args()
    cfg = load_config(args.config)
    print_json(run_scan(cfg, send_due=args.send_due, force_event_id=args.force_event_id, dry_run=args.dry_run))


if __name__ == "__main__":
    main()
