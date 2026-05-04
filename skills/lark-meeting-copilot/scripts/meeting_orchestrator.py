#!/usr/bin/env python3
from __future__ import annotations

import argparse
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from common import (
    add_common_args,
    add_chat_members,
    add_wiki_members,
    calendar_payload_has_video_meeting,
    chat_member_open_ids,
    chat_members,
    create_calendar_event,
    event_start_ts,
    get_calendar_event,
    load_config,
    load_state,
    now_in_tz,
    print_json,
    resolve_route,
    route_by_id,
    save_state,
    stable_hash,
)
from sync_meeting_jobs import add_openclaw_cron, add_openclaw_post_cron, sync_jobs, sync_post_jobs
from workspace_manager import ensure_meeting_workspace


def parse_dt(value: str, tz_name: str) -> datetime:
    if not value:
        raise ValueError("datetime value is required")
    text = value.strip().replace(" ", "T")
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ZoneInfo(tz_name))
    return dt


def planned_meeting_key(route_id: str, title: str, start: str, end: str) -> str:
    return stable_hash(["planned-meeting", route_id, title, start, end])[:24]


def suggested_route_id(title: str, goal: str = "") -> str:
    return f"project-{stable_hash(['route', title, goal])[:12]}"


def event_id_from_payload(payload: dict[str, Any]) -> str:
    if payload.get("dry_run"):
        return stable_hash(["dry-run-event", payload.get("args", [])])[:24]
    data = payload.get("data", {}) if isinstance(payload, dict) else {}
    event = data.get("event", {}) if isinstance(data, dict) else {}
    return event.get("event_id") or data.get("event_id") or payload.get("event_id", "")


def event_link_from_payload(payload: dict[str, Any]) -> str:
    data = payload.get("data", {}) if isinstance(payload, dict) else {}
    event = data.get("event", {}) if isinstance(data, dict) else {}
    return event.get("app_link") or data.get("app_link") or payload.get("app_link", "")


def build_event_description(route: dict[str, Any], goal: str, workspace: dict[str, Any], materials: list[dict[str, Any]] | None = None, extra: str = "") -> str:
    lines = [
        f"#route:{route.get('id')}",
        "",
        "会议目标：",
        goal or "待补充",
        "",
        f"资料索引：{workspace.get('materials_index_url') or '待生成'}",
        f"会前包：{workspace.get('prebrief_doc_url') or '待生成'}",
    ]
    material_links = [item.get("url") for item in (materials or []) if item.get("url")]
    if material_links:
        lines.extend(["", "原始会议资料：", *[f"- {url}" for url in material_links]])
    if extra:
        lines.extend(["", "补充说明：", extra])
    return "\n".join(lines)


def user_attendee_ids(attendee_ids: list[str] | None) -> list[str]:
    return [item for item in dict.fromkeys(attendee_ids or []) if item.startswith("ou_")]


def resolve_times(cfg: dict[str, Any], args: argparse.Namespace) -> tuple[datetime | None, datetime | None, str]:
    tz_name = cfg.get("timezone", "Asia/Shanghai")
    if not args.start:
        return None, None, "start_required"
    try:
        start = parse_dt(args.start, tz_name)
    except Exception as exc:
        return None, None, f"invalid_start: {exc}"
    if args.end:
        try:
            end = parse_dt(args.end, tz_name)
        except Exception as exc:
            return start, None, f"invalid_end: {exc}"
    elif args.duration_minutes:
        if int(args.duration_minutes) <= 0:
            return start, None, "duration_minutes_must_be_positive"
        end = start + timedelta(minutes=int(args.duration_minutes))
    else:
        return start, None, "end_or_duration_required"
    if end <= start:
        return start, end, "end_must_be_after_start"
    return start, end, ""


def prebrief_schedule(
    cfg: dict[str, Any],
    route: dict[str, Any],
    *,
    start: datetime,
    now: datetime | None = None,
) -> dict[str, Any]:
    tz_name = cfg.get("timezone", "Asia/Shanghai")
    offset_minutes = int(route.get("prebrief_offset_minutes", cfg.get("pre_meeting_offset_minutes", 30)))
    grace_minutes = int(cfg.get("late_send_grace_minutes", 30))
    catchup_delay = int(cfg.get("prebrief_catchup_delay_seconds", 30))
    now = now or now_in_tz(tz_name)
    requested_ts = int(start.timestamp()) - offset_minutes * 60
    now_ts = int(now.timestamp())
    start_ts = int(start.timestamp())
    send_at_ts = requested_ts
    status = "scheduled"
    reason = "before_offset_window"
    if requested_ts <= now_ts <= start_ts:
        send_at_ts = now_ts + catchup_delay
        status = "catchup_before_start"
        reason = "meeting_created_inside_prebrief_offset"
    elif start_ts < now_ts <= start_ts + grace_minutes * 60:
        send_at_ts = now_ts + catchup_delay
        status = "catchup_after_start"
        reason = "meeting_started_inside_late_grace"
    elif now_ts > start_ts + grace_minutes * 60:
        status = "expired"
        reason = "prebrief_window_expired"
    return {
        "status": status,
        "reason": reason,
        "offset_minutes": offset_minutes,
        "requested_send_at_ts": requested_ts,
        "send_at_ts": send_at_ts,
        "send_at": datetime.fromtimestamp(send_at_ts, ZoneInfo(tz_name)).isoformat(timespec="seconds"),
        "start_ts": start_ts,
    }


def route_group_plan(
    cfg: dict[str, Any],
    route: dict[str, Any] | None,
    attendee_ids: list[str] | None,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    users = user_attendee_ids(attendee_ids)
    if not route:
        return {
            "status": "new_project_route_required",
            "default_action": "create_route_group_and_iwiki_with_attendees",
            "question": "",
            "attendee_user_ids": users,
        }
    chat_id = route.get("delivery", {}).get("group_chat_id", "")
    if not chat_id:
        return {
            "status": "route_without_group",
            "route_id": route.get("id", ""),
            "question": "这个主题还没有项目群。是否为本次会议新建项目群？",
            "attendee_user_ids": users,
        }
    members = []
    member_ids: set[str] = set()
    error = ""
    if not dry_run:
        try:
            members = chat_members(cfg, chat_id)
            member_ids = chat_member_open_ids(members)
        except Exception as exc:
            error = str(exc)
    outside = [user_id for user_id in users if user_id not in member_ids]
    question = ""
    if outside:
        question = "已找到可复用项目群，但存在群外参会人。是否把这些人拉入项目群？"
    return {
        "status": "reuse_group_with_external_attendees" if outside else "reuse_group",
        "route_id": route.get("id", ""),
        "group_chat_id": chat_id,
        "attendee_user_ids": users,
        "outside_user_ids": outside,
        "members_seen": len(members),
        "membership_error": error,
        "question": question,
    }


def material_plan(state: dict[str, Any], *, meeting_key: str | None) -> dict[str, Any]:
    if not meeting_key:
        return {
            "status": "waiting_for_meeting_key",
            "question": "请先确认会议主题、时间和 route，然后我再收集会前资料。",
        }
    session = state.get("materials_sessions", {}).get(meeting_key, {})
    materials = session.get("materials") or []
    if session.get("status") == "completed":
        if session.get("no_materials"):
            return {
                "status": "completed_no_materials",
                "meeting_key": meeting_key,
                "materials_count": 0,
            }
        return {
            "status": "completed",
            "meeting_key": meeting_key,
            "materials_count": len(materials),
        }
    return {
        "status": "needs_confirmation",
        "meeting_key": meeting_key,
        "materials_count": len(materials),
        "question": "是否需要为本次会议上传或提供新的会前资料？如果需要，请直接发飞书链接或文件；如果没有资料，请说“没有会议资料”。",
        "next": "如果用户提供资料，调用 materials_ingest.py；如果用户明确没有资料，创建会议时带 --no-materials。",
    }


def group_plan_allows_create(group_plan: dict[str, Any], args: argparse.Namespace) -> tuple[bool, str, str]:
    status = group_plan.get("status")
    if status in {"new_topic_needs_route", "new_project_route_required"}:
        return False, "route_required", "这是新项目/新主题。请先用 route_manager.py upsert 直接创建 route、项目群和 iWiki，并把参会人加入项目群与知识库。"
    if status == "route_without_group" and not args.allow_no_route_group:
        return False, "route_group_required", "这个 route 还没有项目群。请先询问是否建群；若用户明确不要群，再带 --allow-no-route-group 创建会议。"
    if status == "reuse_group_with_external_attendees" and not args.group_decision:
        return False, "group_external_attendees_need_decision", "已有项目群但有群外参会人。请先询问是否拉入群；同意用 --group-decision invite，不同意用 --group-decision skip。"
    return True, "", ""


def draft_meeting(cfg: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    event = {"summary": args.title or "", "description": f"{args.goal or ''}\n{args.description or ''}", "event_organizer": {"user_id": args.organizer_open_id or ""}}
    route = route_by_id(cfg, args.route_id) if args.route_id else None
    if route:
        resolution = {"status": "matched", "route": route, "route_id": route.get("id"), "reason": "route_id"}
    elif args.new_topic:
        resolution = {"status": "unmatched", "route": None, "route_id": "", "confidence": 0.0, "reason": "user_declared_new_topic"}
    else:
        resolution = resolve_route(cfg, event, [])
    if not route:
        route = resolution.get("route")
    missing = []
    for field in ["title", "start"]:
        if not getattr(args, field):
            missing.append(field)
    start, end, time_error = resolve_times(cfg, args) if args.start else (None, None, "")
    if time_error == "end_or_duration_required":
        missing.append("end_or_duration_minutes")
    elif time_error:
        missing.append(time_error)
    if not args.attendee_id:
        missing.append("attendees")
    if not resolution.get("route"):
        missing.append("route")
    meeting_key = ""
    if route and args.title and start and end and not time_error:
        meeting_key = args.meeting_key or planned_meeting_key(route["id"], args.title, start.isoformat(), end.isoformat())
    state = load_state(cfg)
    group_plan = route_group_plan(cfg, route, args.attendee_id, dry_run=args.dry_run)
    materials = material_plan(state, meeting_key=meeting_key)
    questions = [group_plan.get("question"), materials.get("question")]
    questions = [item for item in questions if item]
    preconditions_ready = materials.get("status") in {"completed", "completed_no_materials"} and group_plan.get("status") in {"reuse_group"}
    if missing:
        status = "needs_more_input"
    elif questions or not preconditions_ready:
        status = "needs_preconditions"
    else:
        status = "ready_for_confirmation"
    return {
        "ok": not missing and preconditions_ready,
        "status": status,
        "ready_for_create": not missing and preconditions_ready,
        "missing": missing,
        "meeting_key": meeting_key,
        "route_resolution": {k: v for k, v in resolution.items() if k != "route"},
        "route_setup_plan": {
            "action": "create_route_group_and_iwiki_with_attendees",
            "route_id": suggested_route_id(args.title or "meeting", args.goal or ""),
            "route_name": args.title or "新项目",
            "chat_name": f"{args.title or '新项目'} 项目群",
            "wiki_space_name": f"{args.title or '新项目'} 知识库",
            "attendee_user_ids": user_attendee_ids(args.attendee_id),
            "ask_user": False,
        } if not route else None,
        "group_plan": group_plan,
        "materials_plan": materials,
        "questions": questions,
        "next": "Ask the user every question in questions before running create." if questions else "Run create with the same values after the user confirms.",
    }


def create_meeting(cfg: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    tz_name = cfg.get("timezone", "Asia/Shanghai")
    route = route_by_id(cfg, args.route_id) if args.route_id else None
    event_stub = {"summary": args.title, "description": f"{args.goal or ''}\n{args.description or ''}", "event_organizer": {"user_id": args.organizer_open_id or ""}}
    if not route:
        resolution = {"status": "unmatched", "route": None, "route_id": "", "confidence": 0.0, "reason": "user_declared_new_topic"} if args.new_topic else resolve_route(cfg, event_stub, [])
        route = resolution.get("route")
    if not route:
        return {"ok": False, "reason": "route unresolved", "route_resolution": {k: v for k, v in resolution.items() if k != "route"}, "next": "Create or choose a route before creating the meeting."}

    start, end, time_error = resolve_times(cfg, args)
    if time_error or not start or not end:
        return {
            "ok": False,
            "reason": "invalid_time",
            "time_error": time_error,
            "next": "请让用户明确提供开始时间，以及结束时间或明确会议时长；不要自动猜测会议时长。",
        }
    attendee_ids = list(dict.fromkeys(args.attendee_id or []))
    if route.get("delivery", {}).get("group_chat_id") and route["delivery"]["group_chat_id"] not in attendee_ids:
        attendee_ids.append(route["delivery"]["group_chat_id"])
    meeting_key = args.meeting_key or planned_meeting_key(route["id"], args.title, start.isoformat(), end.isoformat())
    state = load_state(cfg)
    group_plan = route_group_plan(cfg, route, args.attendee_id, dry_run=args.dry_run)
    group_ok, group_reason, group_next = group_plan_allows_create(group_plan, args)
    if not group_ok:
        return {
            "ok": False,
            "reason": group_reason,
            "group_plan": group_plan,
            "next": group_next,
        }
    group_membership = None
    should_invite = args.add_attendees_to_route_chat or args.group_decision == "invite"
    if should_invite and group_plan.get("group_chat_id"):
        outside = group_plan.get("outside_user_ids") or []
        group_membership = {
            "chat_id": group_plan["group_chat_id"],
            "outside_user_ids": outside,
            "requested": bool(outside),
        }
        if outside:
            group_membership["invite"] = add_chat_members(
                cfg,
                chat_id=group_plan["group_chat_id"],
                user_ids=outside,
                dry_run=args.dry_run,
            )

    session = state.get("materials_sessions", {}).get(meeting_key, {})
    if args.no_materials:
        session = state.setdefault("materials_sessions", {}).setdefault(
            meeting_key,
            {"meeting_key": meeting_key, "route_id": route.get("id"), "materials": [], "status": "completed"},
        )
        session["status"] = "completed"
        session["no_materials"] = True
    materials_confirmed = args.materials_confirmed or args.no_materials or session.get("status") == "completed"
    if not materials_confirmed:
        return {
            "ok": False,
            "reason": "materials_need_confirmation",
            "meeting_key": meeting_key,
            "materials_plan": material_plan(state, meeting_key=meeting_key),
            "next": "请先询问用户是否有会前资料。用户提供资料后调用 materials_ingest.py；用户明确没有资料时用 --no-materials 创建会议。",
        }
    existing_materials = session.get("materials") or state.get("meetings", {}).get(meeting_key, {}).get("materials", [])
    existing_entry = state.setdefault("meetings", {}).setdefault(meeting_key, {})
    existing_event_id = existing_entry.get("event", {}).get("event_id", "")
    if existing_event_id and not args.force_recreate:
        cron = sync_jobs(cfg, meeting_key=meeting_key, dry_run=args.dry_run)
        post_cron = sync_post_jobs(cfg, meeting_key=meeting_key, dry_run=args.dry_run)
        return {
            "ok": True,
            "idempotent": True,
            "meeting_key": meeting_key,
            "route_id": route["id"],
            "event": existing_entry.get("event", {}),
            "workspace": existing_entry.get("workspace", {}),
            "cron": cron,
            "post_cron": post_cron,
            "next": "Meeting already exists; synced cron jobs without creating a duplicate calendar event.",
        }
    workspace_result = ensure_meeting_workspace(
        cfg,
        route=route,
        meeting_key=meeting_key,
        title=args.title,
        start_ts=int(start.timestamp()),
        goal=args.goal or "",
        materials=existing_materials,
        dry_run=args.dry_run,
    )
    workspace = workspace_result.get("workspace", {})
    description = build_event_description(route, args.goal or "", workspace, existing_materials, args.description or "")
    payload = create_calendar_event(
        cfg,
        summary=args.title,
        start=start.isoformat(timespec="seconds"),
        end=end.isoformat(timespec="seconds"),
        description=description,
        attendee_ids=attendee_ids,
        dry_run=args.dry_run,
    )
    event_id = event_id_from_payload(payload)
    confirmed_event = None
    if event_id and not args.dry_run:
        try:
            confirmed_event = get_calendar_event(cfg, event_id)
        except Exception:
            confirmed_event = None
    has_video_meeting = calendar_payload_has_video_meeting(payload, confirmed_event)
    if not event_id:
        return {
            "ok": False,
            "reason": "calendar_event_not_created",
            "payload": payload,
            "next": "未拿到 Feishu event_id，不能把日程误判为已预约会议。请检查 calendar +create 返回值或权限后重试。",
        }
    if not has_video_meeting:
        return {
            "ok": False,
            "reason": "video_meeting_not_reserved",
            "payload": payload,
            "event_id": event_id,
            "next": "日程已创建但未确认存在飞书视频会议资源；请启用 vchat/vc 后重试或人工补充会议链接。",
        }
    event = {
        "event_id": event_id,
        "summary": args.title,
        "description": description,
        "status": "confirmed",
        "start_time": {"timestamp": str(int(start.timestamp()))},
        "end_time": {"timestamp": str(int(end.timestamp()))},
        "app_link": event_link_from_payload(payload),
        "reminders": [{"minutes": int(route.get("prebrief_offset_minutes", cfg.get("pre_meeting_offset_minutes", 30)))}],
    }
    if confirmed_event:
        event.update({k: confirmed_event.get(k, event.get(k)) for k in ["vchat", "schemas", "event_organizer"]})
    schedule = prebrief_schedule(cfg, route, start=start)
    send_at_ts = schedule["send_at_ts"]
    wiki_membership = None
    space_id = (route.get("knowledge", {}).get("wiki_space_ids") or [""])[0]
    if space_id:
        wiki_user_ids = group_plan.get("outside_user_ids", []) if should_invite else []
        wiki_membership = add_wiki_members(
            cfg,
            space_id=space_id,
            user_ids=wiki_user_ids,
            chat_id=route.get("delivery", {}).get("group_chat_id", ""),
            dry_run=args.dry_run,
        )
    entry = existing_entry
    entry.update(
        {
            "key": meeting_key,
            "route_id": route["id"],
            "goal": args.goal or "",
            "event": event,
            "attendees": [{"type": "user" if item.startswith("ou_") else "chat", "user_id": item if item.startswith("ou_") else "", "chat_id": item if item.startswith("oc_") else ""} for item in attendee_ids],
            "workspace": workspace,
            "materials": existing_materials,
            "status": "scheduled",
            "send_at_ts": send_at_ts,
            "send_at": schedule["send_at"],
            "prebrief_schedule": schedule,
            "post_meeting_delay_minutes": int(route.get("post_meeting_delay_minutes", 5)),
            "calendar_create_payload": payload,
            "meeting_reservation": {"ok": True, "event_id": event_id, "has_video_meeting": has_video_meeting},
            "group_plan": group_plan,
            "group_membership": group_membership,
            "wiki_membership": wiki_membership,
        }
    )
    if not args.dry_run:
        save_state(cfg, state)
    prebrief_dispatch = None
    is_catchup_prebrief = schedule.get("status") in {"catchup_before_start", "catchup_after_start"}
    if args.dry_run:
        cron = {"ok": True, "results": [{"meeting_key": meeting_key, "action": "upsert", "job": {"payload": add_openclaw_cron(cfg, meeting_key, entry, dry_run=True)}}]}
        post_cron = {"ok": True, "results": [{"meeting_key": meeting_key, "action": "upsert", "job": {"payload": add_openclaw_post_cron(cfg, meeting_key, entry, dry_run=True)}}]}
    elif is_catchup_prebrief:
        from send_prebrief_job import run_job as run_prebrief_job

        prebrief_dispatch = run_prebrief_job(cfg, meeting_key, dry_run=False, force=True)
        cron = {
            "ok": bool(prebrief_dispatch.get("ok")),
            "results": [
                {
                    "meeting_key": meeting_key,
                    "action": "direct_catchup_send",
                    "reason": schedule.get("reason"),
                    "result": prebrief_dispatch,
                }
            ],
        }
        post_cron = sync_post_jobs(cfg, meeting_key=meeting_key, dry_run=False)
    else:
        cron = sync_jobs(cfg, meeting_key=meeting_key, dry_run=False)
        post_cron = sync_post_jobs(cfg, meeting_key=meeting_key, dry_run=False)
    return {
        "ok": True,
        "meeting_key": meeting_key,
        "route_id": route["id"],
        "event": event,
        "workspace": workspace,
        "group_plan": group_plan,
        "group_membership": group_membership,
        "wiki_membership": wiki_membership,
        "prebrief_schedule": schedule,
        "meeting_reservation": entry["meeting_reservation"],
        "cron": cron,
        "post_cron": post_cron,
        "prebrief_dispatch": prebrief_dispatch,
        "payload": payload,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="OpenClaw-facing meeting planning and calendar creation orchestrator.")
    add_common_args(parser)
    parser.add_argument("action", choices=["draft", "create"])
    parser.add_argument("--meeting-key")
    parser.add_argument("--route-id")
    parser.add_argument("--new-topic", action="store_true", help="The user explicitly says this is a new topic; do not auto-bind weak route matches.")
    parser.add_argument("--title")
    parser.add_argument("--goal", default="")
    parser.add_argument("--description", default="")
    parser.add_argument("--start")
    parser.add_argument("--end")
    parser.add_argument("--duration-minutes", type=int)
    parser.add_argument("--attendee-id", action="append", default=[], help="ou_ user, oc_ chat, omm_ room, or email attendee id")
    parser.add_argument("--organizer-open-id")
    parser.add_argument("--add-attendees-to-route-chat", action="store_true", help="Invite user attendees that are not already in the route group chat.")
    parser.add_argument("--group-decision", choices=["invite", "skip"], help="User decision for group-external attendees.")
    parser.add_argument("--allow-no-route-group", action="store_true", help="Create the meeting after the user explicitly declines creating or binding a route group.")
    parser.add_argument("--materials-confirmed", action="store_true", help="User has confirmed material collection is complete.")
    parser.add_argument("--no-materials", action="store_true", help="User explicitly confirmed there are no new meeting materials.")
    parser.add_argument("--force-recreate", action="store_true", help="Create a new calendar event even if this meeting_key already has one.")
    args = parser.parse_args()

    cfg = load_config(args.config)
    if args.action == "draft":
        print_json(draft_meeting(cfg, args))
    else:
        print_json(create_meeting(cfg, args))


if __name__ == "__main__":
    main()
