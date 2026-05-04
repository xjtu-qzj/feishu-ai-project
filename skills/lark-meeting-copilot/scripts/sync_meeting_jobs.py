#!/usr/bin/env python3
from __future__ import annotations

import argparse
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from common import CopilotError, add_common_args, event_start_ts, load_config, load_state, now_in_tz, openclaw, print_json, save_state


def send_at_iso(cfg: dict[str, Any], entry: dict[str, Any]) -> str:
    event = entry.get("event", {})
    try:
        start_ts = event_start_ts(event)
    except Exception:
        start_ts = 0
    now = now_in_tz(cfg.get("timezone", "Asia/Shanghai"))
    now_ts = int(now.timestamp())
    grace = int(cfg.get("late_send_grace_minutes", 30)) * 60
    delay = int(cfg.get("prebrief_catchup_delay_seconds", 30))
    raw_send_at_ts = int(entry.get("send_at_ts") or 0)
    if start_ts and raw_send_at_ts and raw_send_at_ts <= now_ts <= start_ts + grace:
        if entry.get("status") not in {"sent", "cancelled", "skipped_late"}:
            effective = now_ts + delay
            entry["send_at_ts"] = effective
            entry["send_at"] = datetime.fromtimestamp(effective, ZoneInfo(cfg.get("timezone", "Asia/Shanghai"))).isoformat(timespec="seconds")
            entry["prebrief_schedule"] = {
                **entry.get("prebrief_schedule", {}),
                "status": "catchup_before_start" if now_ts <= start_ts else "catchup_after_start",
                "reason": "sync_catchup_for_past_prebrief_time",
                "send_at_ts": effective,
                "send_at": entry["send_at"],
            }
            return entry["send_at"]
    if start_ts and raw_send_at_ts and now_ts > start_ts + grace:
        raise CopilotError("prebrief window expired")
    if entry.get("send_at"):
        return entry["send_at"]
    send_at_ts = entry.get("send_at_ts")
    if send_at_ts:
        return datetime.fromtimestamp(int(send_at_ts), ZoneInfo(cfg.get("timezone", "Asia/Shanghai"))).isoformat(timespec="seconds")
    raise ValueError("meeting entry has no send_at/send_at_ts")


def post_at_iso(cfg: dict[str, Any], entry: dict[str, Any]) -> str:
    post = entry.get("post_meeting", {})
    if post.get("status") == "waiting_for_minutes" and post.get("next_retry_at"):
        return post["next_retry_at"]
    if entry.get("post_at"):
        return entry["post_at"]
    event = entry.get("event", {})
    end_ts = event.get("end_time", {}).get("timestamp")
    if not end_ts:
        raise ValueError("meeting entry has no end_time for post-meeting job")
    delay = int(entry.get("post_meeting_delay_minutes", 5))
    return datetime.fromtimestamp(int(end_ts) + delay * 60, ZoneInfo(cfg.get("timezone", "Asia/Shanghai"))).isoformat(timespec="seconds")


def add_openclaw_cron(cfg: dict[str, Any], meeting_key: str, entry: dict[str, Any], *, dry_run: bool) -> dict[str, Any]:
    route_id = entry.get("route_id", "unrouted")
    name = f"lark-meeting-copilot:{route_id}:{meeting_key}"
    script_message = (
        "Run lark-meeting-copilot prebrief for "
        f"meeting_key={meeting_key}. Immediately execute this exact shell command and then summarize JSON status only: "
        f"python3 ~/.openclaw/workspace/skills/lark-meeting-copilot/scripts/send_prebrief_job.py --meeting-key {meeting_key}. "
        "Do not read skill files or ask the user unless the command fails."
    )
    return openclaw(
        cfg,
        "cron",
        "add",
        "--name",
        name,
        "--at",
        send_at_iso(cfg, entry),
        "--delete-after-run",
        "--session-key",
        f"lark-meeting-copilot:{route_id}",
        "--message",
        script_message,
        "--light-context",
        "--tools",
        "exec",
        "--best-effort-deliver",
        "--timeout-seconds",
        "120",
        "--json",
        dry_run=dry_run,
    )


def add_openclaw_post_cron(cfg: dict[str, Any], meeting_key: str, entry: dict[str, Any], *, dry_run: bool) -> dict[str, Any]:
    route_id = entry.get("route_id", "unrouted")
    name = f"lark-meeting-copilot:post:{route_id}:{meeting_key}"
    script_message = (
        "Run lark-meeting-copilot post-meeting flow for "
        f"meeting_key={meeting_key}. Immediately execute this exact shell command and then summarize JSON status only: "
        f"python3 ~/.openclaw/workspace/skills/lark-meeting-copilot/scripts/post_meeting_job.py --meeting-key {meeting_key}. "
        "Do not read skill files. Do not generate simulated minutes. The script handles Feishu minutes discovery and retry state."
    )
    return openclaw(
        cfg,
        "cron",
        "add",
        "--name",
        name,
        "--at",
        post_at_iso(cfg, entry),
        "--delete-after-run",
        "--session-key",
        f"lark-meeting-copilot:{route_id}",
        "--message",
        script_message,
        "--light-context",
        "--tools",
        "exec",
        "--best-effort-deliver",
        "--timeout-seconds",
        "300",
        "--json",
        dry_run=dry_run,
    )


def remove_openclaw_cron(cfg: dict[str, Any], job_id: str, *, dry_run: bool) -> dict[str, Any]:
    if not job_id:
        return {"skipped": True, "reason": "cron job id missing"}
    return openclaw(cfg, "cron", "rm", job_id, "--json", dry_run=dry_run)


def remove_openclaw_cron_best_effort(cfg: dict[str, Any], job_id: str, *, dry_run: bool) -> dict[str, Any]:
    try:
        return remove_openclaw_cron(cfg, job_id, dry_run=dry_run)
    except Exception as exc:
        return {"ok": False, "warning": str(exc), "job_id": job_id}


def sync_jobs(cfg: dict[str, Any], *, meeting_key: str | None = None, dry_run: bool = False) -> dict[str, Any]:
    state = load_state(cfg)
    results = []
    meetings = state.get("meetings", {})
    sent_by_event_id = {
        entry.get("event", {}).get("event_id"): key
        for key, entry in meetings.items()
        if entry.get("status") == "sent" and entry.get("event", {}).get("event_id")
    }
    for key, entry in meetings.items():
        if meeting_key and key != meeting_key:
            continue
        status = entry.get("status", "scheduled")
        existing = state.setdefault("cron_jobs", {}).get(key, {})
        event_id = entry.get("event", {}).get("event_id")
        duplicate_of = sent_by_event_id.get(event_id)
        if status in {"scheduled", "rescheduled", "needs_cron"} and duplicate_of and duplicate_of != key:
            if existing.get("job_id"):
                payload = remove_openclaw_cron_best_effort(cfg, existing["job_id"], dry_run=dry_run)
                results.append({"meeting_key": key, "action": "remove_duplicate", "duplicate_of": duplicate_of, "payload": payload})
            else:
                results.append({"meeting_key": key, "action": "mark_duplicate", "duplicate_of": duplicate_of})
            if not dry_run:
                entry["status"] = "duplicate"
                entry["duplicate_of"] = duplicate_of
                state["cron_jobs"].pop(key, None)
            continue
        if status in {"cancelled", "sent", "skipped_late"}:
            if existing.get("job_id"):
                payload = remove_openclaw_cron_best_effort(cfg, existing["job_id"], dry_run=dry_run)
                results.append({"meeting_key": key, "action": "remove", "payload": payload})
                if not dry_run:
                    state["cron_jobs"].pop(key, None)
            continue
        if status not in {"scheduled", "rescheduled", "needs_cron"}:
            results.append({"meeting_key": key, "action": "skip", "reason": f"status={status}"})
            continue
        try:
            desired_at = send_at_iso(cfg, entry)
        except Exception as exc:
            results.append({"meeting_key": key, "action": "skip", "reason": str(exc)})
            if not dry_run and str(exc) == "prebrief window expired":
                entry["status"] = "skipped_late"
            continue
        if existing.get("send_at") == desired_at and existing.get("job_id"):
            results.append({"meeting_key": key, "action": "unchanged", "job": existing})
            continue
        if existing.get("job_id"):
            remove_openclaw_cron_best_effort(cfg, existing["job_id"], dry_run=dry_run)
        payload = add_openclaw_cron(cfg, key, entry, dry_run=dry_run)
        job_id = payload.get("id") or payload.get("job", {}).get("id") or payload.get("data", {}).get("id") if isinstance(payload, dict) else ""
        job = {"job_id": job_id, "send_at": desired_at, "route_id": entry.get("route_id", ""), "payload": payload}
        results.append({"meeting_key": key, "action": "upsert", "job": job})
        if not dry_run:
            state.setdefault("cron_jobs", {})[key] = job
    if not dry_run:
        save_state(cfg, state)
    return {"ok": True, "results": results}


def sync_post_jobs(cfg: dict[str, Any], *, meeting_key: str | None = None, dry_run: bool = False) -> dict[str, Any]:
    state = load_state(cfg)
    results = []
    for key, entry in state.get("meetings", {}).items():
        if meeting_key and key != meeting_key:
            continue
        existing = state.setdefault("post_cron_jobs", {}).get(key, {})
        post_status = entry.get("post_meeting", {}).get("status", "")
        if post_status in {"completed", "distributed", "skipped"}:
            if existing.get("job_id"):
                payload = remove_openclaw_cron_best_effort(cfg, existing["job_id"], dry_run=dry_run)
                results.append({"meeting_key": key, "action": "remove", "payload": payload})
                if not dry_run:
                    state["post_cron_jobs"].pop(key, None)
            continue
        if entry.get("status") in {"cancelled", "duplicate"}:
            continue
        try:
            desired_at = post_at_iso(cfg, entry)
        except Exception as exc:
            results.append({"meeting_key": key, "action": "skip", "reason": str(exc)})
            continue
        if existing.get("post_at") == desired_at and existing.get("job_id"):
            results.append({"meeting_key": key, "action": "unchanged", "job": existing})
            continue
        if existing.get("job_id"):
            remove_openclaw_cron_best_effort(cfg, existing["job_id"], dry_run=dry_run)
        payload = add_openclaw_post_cron(cfg, key, entry, dry_run=dry_run)
        job_id = payload.get("id") or payload.get("job", {}).get("id") or payload.get("data", {}).get("id") if isinstance(payload, dict) else ""
        job = {"job_id": job_id, "post_at": desired_at, "route_id": entry.get("route_id", ""), "payload": payload}
        results.append({"meeting_key": key, "action": "upsert", "job": job})
        if not dry_run:
            state.setdefault("post_cron_jobs", {})[key] = job
            entry["post_at"] = desired_at
    if not dry_run:
        save_state(cfg, state)
    return {"ok": True, "results": results}


def main() -> None:
    parser = argparse.ArgumentParser(description="Sync scheduled meeting prebriefs into OpenClaw one-shot cron jobs.")
    add_common_args(parser)
    parser.add_argument("--meeting-key")
    args = parser.parse_args()
    cfg = load_config(args.config)
    print_json(sync_jobs(cfg, meeting_key=args.meeting_key, dry_run=args.dry_run))


if __name__ == "__main__":
    main()
