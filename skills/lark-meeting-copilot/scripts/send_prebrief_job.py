#!/usr/bin/env python3
from __future__ import annotations

import argparse
from typing import Any

from build_prebrief import build_cards, discover_sources, material_sources, route_ledger_rows
from common import (
    add_common_args,
    control_chat_id,
    get_calendar_event,
    iso_now,
    list_event_attendees,
    load_config,
    load_state,
    mark_event_roles,
    normalize_attendees,
    print_json,
    resolve_route,
    route_by_id,
    save_state,
    send_markdown,
    update_doc,
)
from send_prebrief import send_cards
from sync_meeting_jobs import sync_jobs
from workspace_manager import ensure_meeting_workspace


def prebrief_markdown(cards: dict[str, Any], workspace: dict[str, Any]) -> str:
    sources = cards.get("sources", [])
    source_lines = "\n".join(f"- [{item.get('title') or item.get('url')}]({item.get('url')})" for item in sources if item.get("url")) or "- 暂无来源。"
    return f"""{cards.get("group_card", "")}

---

## 资料来源
{source_lines}

## 会议资料索引
{workspace.get("materials_index_url") or "待生成"}
"""


def notify_control(cfg: dict[str, Any], text: str, *, dry_run: bool) -> dict[str, Any]:
    chat_id = control_chat_id(cfg)
    if not chat_id:
        return {"skipped": True, "reason": "control_chat_id missing"}
    return send_markdown(cfg, text, chat_id=chat_id, dry_run=dry_run)


def merge_sources(*groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    seen: set[str] = set()
    for group in groups:
        for item in group:
            key = item.get("url") or item.get("token") or item.get("path") or item.get("title", "")
            if key and key in seen:
                continue
            if key:
                seen.add(key)
            merged.append(item)
    return merged


def filter_current_meeting_generated_sources(sources: list[dict[str, Any]], workspace: dict[str, Any]) -> list[dict[str, Any]]:
    def base_url(url: str | None) -> str:
        return (url or "").split("#", 1)[0]

    generated_urls = {
        base_url(workspace.get("prebrief_doc_url")),
        base_url(workspace.get("minutes_doc_url")),
        base_url(workspace.get("summary_doc_url")),
        base_url(workspace.get("decisions_doc_url")),
        base_url(workspace.get("wiki_meeting_url")),
    }
    generated_urls = {url for url in generated_urls if url}
    if not generated_urls:
        return sources
    return [item for item in sources if base_url(item.get("url")) not in generated_urls]


def resolve_send_attendees(
    cfg: dict[str, Any],
    event: dict[str, Any],
    entry: dict[str, Any],
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    raw = entry.get("attendees", []) or []
    source = "state"
    warnings: list[dict[str, str]] = []
    if event.get("event_id") and not dry_run:
        try:
            raw = list_event_attendees(cfg, event["event_id"])
            source = "calendar"
        except Exception as exc:
            warnings.append({"stage": "attendee_refresh", "error": str(exc)})

    attendees = mark_event_roles(normalize_attendees(raw, cfg), event)
    if not attendees and raw is not entry.get("attendees"):
        attendees = mark_event_roles(normalize_attendees(entry.get("attendees", []) or [], cfg), event)
        source = "state_fallback"
    return {
        "source": source,
        "raw_count": len(raw),
        "user_count": len(attendees),
        "attendees": attendees,
        "warnings": warnings,
    }


def run_job(cfg: dict[str, Any], meeting_key: str, *, dry_run: bool = False, force: bool = False) -> dict[str, Any]:
    state = load_state(cfg)
    entry = state.get("meetings", {}).get(meeting_key)
    if not entry:
        return {"ok": False, "reason": "meeting key not found", "meeting_key": meeting_key}
    if entry.get("status") == "sent" and not force:
        return {"ok": True, "skipped": True, "reason": "already sent", "meeting_key": meeting_key}

    event = entry.get("event") or {}
    if event.get("event_id") and not dry_run:
        try:
            event = get_calendar_event(cfg, event["event_id"])
            entry["event"] = event
        except Exception as exc:
            entry.setdefault("warnings", []).append({"stage": "event_refresh", "error": str(exc)})
    if event.get("status") == "cancelled":
        entry["status"] = "cancelled"
        if not dry_run:
            save_state(cfg, state)
        return {"ok": True, "skipped": True, "reason": "event cancelled", "meeting_key": meeting_key}

    attendee_resolution = resolve_send_attendees(cfg, event, entry, dry_run=dry_run)
    entry["attendees"] = attendee_resolution["attendees"]
    for warning in attendee_resolution["warnings"]:
        entry.setdefault("warnings", []).append(warning)

    route = route_by_id(cfg, entry.get("route_id"))
    resolution = None
    if not route:
        resolution = resolve_route(cfg, event, attendee_resolution["attendees"])
        route = resolution.get("route")
    if not route:
        entry["status"] = "needs_route_confirmation"
        entry["route_resolution"] = resolution or {"status": "unmatched"}
        notice = notify_control(
            cfg,
            f"**会议助手需要确认 route**\n\n- Meeting key：`{meeting_key}`\n- 会议：{event.get('summary', '')}\n- 原因：{entry['route_resolution'].get('reason', 'route missing')}\n\n未发送会前资料。",
            dry_run=dry_run,
        )
        if not dry_run:
            save_state(cfg, state)
        return {"ok": False, "reason": "route unresolved", "notice": notice, "meeting_key": meeting_key}

    workspace_result = ensure_meeting_workspace(
        cfg,
        route=route,
        meeting_key=meeting_key,
        title=event.get("summary", "未命名会议"),
        start_ts=int(entry.get("send_at_ts", 0)) + int(route.get("prebrief_offset_minutes", cfg.get("pre_meeting_offset_minutes", 5))) * 60 if entry.get("send_at_ts") else None,
        goal=entry.get("goal", ""),
        materials=entry.get("materials", []),
        dry_run=dry_run,
    )
    workspace = workspace_result.get("workspace", {})
    sources = merge_sources(
        material_sources(cfg, entry.get("materials", []), route=route),
        discover_sources(cfg, event, route=route),
    )
    sources = filter_current_meeting_generated_sources(sources, workspace)
    ledger_rows: list[dict[str, Any]] = []
    ledger_warning = None
    try:
        ledger_rows = route_ledger_rows(cfg, route)
    except Exception as exc:
        ledger_warning = {"stage": "route_ledger_rows", "error": str(exc)}
        entry.setdefault("warnings", []).append(ledger_warning)
    cards = build_cards(cfg, event, attendee_resolution["attendees"], sources, route=route, ledger_rows=ledger_rows)
    if workspace.get("prebrief_doc_url") or workspace.get("prebrief_doc_token"):
        update_doc(
            cfg,
            doc=workspace.get("prebrief_doc_token") or workspace.get("prebrief_doc_url"),
            markdown=prebrief_markdown(cards, workspace),
            mode="overwrite",
            new_title=f"{event.get('summary', '会议')} - 会前包",
            dry_run=dry_run,
        )
        cards["group_card"] += f"\n\n**完整会前包**：{workspace.get('prebrief_doc_url') or workspace.get('prebrief_doc_token')}\n"
    result = send_cards(cfg, cards, dry_run=dry_run, key_prefix=meeting_key, route=route)
    cron_cleanup = None
    if not dry_run:
        entry["status"] = "sent"
        entry["sent_at"] = iso_now(cfg.get("timezone", "Asia/Shanghai"))
        entry["route_id"] = route.get("id")
        entry["last_send"] = {
            "sources": cards.get("sources", []),
            "attendee_resolution": {k: v for k, v in attendee_resolution.items() if k != "attendees"},
            "attendees": attendee_resolution["attendees"],
            "ledger_rows": len(ledger_rows),
            "ledger_warning": ledger_warning,
            "personalization": [
                {
                    "user_id": card.get("user_id"),
                    "display_name": card.get("display_name"),
                    **(card.get("personalization") or {}),
                }
                for card in cards.get("personal_cards", [])
            ],
            "result": result,
            "workspace": workspace,
        }
        save_state(cfg, state)
        try:
            cron_cleanup = sync_jobs(cfg, meeting_key=meeting_key, dry_run=False)
        except Exception as exc:
            cron_cleanup = {"ok": False, "warning": str(exc)}
    return {"ok": True, "meeting_key": meeting_key, "route_id": route.get("id"), "workspace": workspace, "result": result, "cron_cleanup": cron_cleanup}


def main() -> None:
    parser = argparse.ArgumentParser(description="Idempotently build and send a route-scoped prebrief for one meeting.")
    add_common_args(parser)
    parser.add_argument("--meeting-key", "--key", dest="meeting_key", required=True)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    cfg = load_config(args.config)
    print_json(run_job(cfg, args.meeting_key, dry_run=args.dry_run, force=args.force))


if __name__ == "__main__":
    main()
