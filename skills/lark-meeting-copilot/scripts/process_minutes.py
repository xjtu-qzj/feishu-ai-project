#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

from common import (
    add_common_args,
    clean_text,
    create_task,
    fetch_doc,
    load_config,
    load_state,
    print_json,
    route_by_id,
    save_state,
    search_user,
    stable_hash,
    write_ledger_records_for_route,
)


DATE_RE = re.compile(r"(20\d{2}[-/.年]\d{1,2}[-/.月]\d{1,2}日?|\d{1,2}月\d{1,2}日|下周[一二三四五六日天]?)")
OWNER_RE = re.compile(r"(?:Owner|负责人|owner|负责)[:：\s]*([^\s，,；;。]+)")
LEADING_OWNER_RE = re.compile(r"^([\u4e00-\u9fffA-Za-z][\u4e00-\u9fffA-Za-z、和及与]{1,20}?)(?:在|需|需要|负责|将|于)")


def load_minutes(cfg: dict, url: str | None, file_path: str | None) -> tuple[str, str]:
    if url:
        doc = fetch_doc(cfg, url, max_chars=30000)
        return doc["content"], url
    if file_path:
        p = Path(file_path).expanduser()
        return p.read_text(encoding="utf-8"), str(p)
    raise ValueError("Either --minutes-url or --minutes-file is required.")


def extract_items(text: str) -> dict:
    text = clean_text(text)
    decisions = []
    risks = []
    actions = []
    section = ""
    material_sections = {"资料", "会前资料", "会议资料", "材料", "参考资料"}
    for raw in text.splitlines():
        stripped = raw.strip()
        heading = stripped.strip("# ").strip()
        if heading in {"决策", "决定", "待办", "行动项", "Action Items", "风险", *material_sections}:
            section = heading
            continue
        line = stripped.strip("-• 0123456789.、[]x ")
        if len(line) < 6:
            continue
        if section in material_sections:
            continue
        explicit_owner = OWNER_RE.search(line)
        leading_owner = LEADING_OWNER_RE.search(line)
        has_due = DATE_RE.search(line)
        action_signal = (
            section in {"待办", "行动项", "Action Items"}
            or any(word in line for word in ["Action", "行动", "待办", "负责人", "Owner"])
            or bool(section not in {"决策", "决定", "风险"} and has_due and leading_owner)
        )
        if not action_signal and (section in {"决策", "决定"} or any(word in line for word in ["决定", "确认", "结论", "通过", "允许"])):
            decisions.append(line[:220])
        if section == "风险" or any(word in line for word in ["风险", "阻塞", "延期", "争议", "失败", "异常", "兜底"]):
            risks.append(line[:220])
        if action_signal:
            owner_match = explicit_owner
            leading_owner_match = leading_owner
            due_match = has_due
            owner = owner_match.group(1) if owner_match else ""
            if not owner and leading_owner_match:
                owner = leading_owner_match.group(1).strip("、和及与")
            if owner.startswith(("如果", "若", "当")):
                owner = ""
            title = OWNER_RE.sub("", line)
            title = re.sub(r"\s+", " ", title).strip(" ：:-")
            if len(title) < 6:
                title = line[:120]
            actions.append(
                {
                    "title": title[:160],
                    "owner": owner,
                    "due": due_match.group(1) if due_match else "",
                    "source_evidence": line[:220],
                    "needs_confirmation": not bool(owner),
                }
            )
    dedup_actions = []
    seen = set()
    for item in actions:
        key = item["title"]
        if key in seen:
            continue
        seen.add(key)
        dedup_actions.append(item)
    return {"decisions": decisions[:12], "risks": risks[:12], "action_items": dedup_actions[:20]}


def resolve_owner(cfg: dict, owner: str, confirmed_assignee_query: str | None) -> dict:
    query = owner or confirmed_assignee_query or ""
    if not query:
        return {"status": "pending_confirmation"}
    users = search_user(cfg, query, page_size=3)
    if len(users) == 1:
        user = users[0]
        return {"status": "matched", "user": user, "query": query}
    if confirmed_assignee_query:
        users = search_user(cfg, confirmed_assignee_query, page_size=3)
        if users:
            return {"status": "confirmed_override", "user": users[0], "query": confirmed_assignee_query}
    return {"status": "pending_confirmation", "query": query, "candidates": users}


def user_open_id(user: dict) -> str:
    for key in ["open_id", "user_id", "id"]:
        value = user.get(key)
        if isinstance(value, str) and value.startswith("ou_"):
            return value
    user_id = user.get("user_id")
    if isinstance(user_id, dict):
        return user_id.get("open_id", "")
    return ""


def task_identity(payload: dict) -> tuple[str, str]:
    data = payload.get("data", {}) if isinstance(payload, dict) else {}
    task = data.get("task") if isinstance(data, dict) else {}
    if not isinstance(task, dict):
        task = {}
    guid = task.get("guid") or task.get("task_guid") or data.get("guid") or data.get("task_guid") or ""
    url = task.get("url") or task.get("app_link") or data.get("url") or data.get("app_link") or ""
    return guid, url


def main() -> None:
    parser = argparse.ArgumentParser(description="Extract post-meeting actions and optionally create Feishu tasks.")
    add_common_args(parser)
    parser.add_argument("--minutes-url", help="Feishu doc URL/token containing meeting minutes")
    parser.add_argument("--minutes-file", help="Local minutes file for fallback testing")
    parser.add_argument("--meeting-key", help="Attach results to an existing meeting state entry")
    parser.add_argument("--route-id", help="Route id for tasklist/ledger memory")
    parser.add_argument("--create-tasks", action="store_true", help="Create Feishu tasks for resolvable action items")
    parser.add_argument("--confirmed-assignee-query", help="Explicit assignee query to use after human confirmation")
    parser.add_argument("--max-actions", type=int, default=0, help="Limit action items to process when creating tasks; 0 means no limit")
    args = parser.parse_args()

    cfg = load_config(args.config)
    state = load_state(cfg)
    route_id = args.route_id
    if args.meeting_key and not route_id:
        route_id = state.get("meetings", {}).get(args.meeting_key, {}).get("route_id")
    route = route_by_id(cfg, route_id)
    meeting_title = ""
    if args.meeting_key:
        meeting_title = state.get("meetings", {}).get(args.meeting_key, {}).get("event", {}).get("summary", "")
    text, source = load_minutes(cfg, args.minutes_url, args.minutes_file)
    extracted = extract_items(text)
    created = []
    pending = []
    ledger_rows = []

    if args.create_tasks:
        items_to_process = extracted["action_items"]
        if args.max_actions > 0:
            items_to_process = items_to_process[: args.max_actions]
        for item in items_to_process:
            resolved = resolve_owner(cfg, item.get("owner", ""), args.confirmed_assignee_query)
            open_id = user_open_id(resolved.get("user", {}))
            if not open_id:
                item["resolution"] = resolved
                item["needs_confirmation"] = True
                pending.append(item)
                continue
            idem = stable_hash(["minutes-task", source, item["title"], open_id])[:64]
            description = f"来源：{source}\n\n证据：{item.get('source_evidence','')}"
            payload = create_task(
                cfg,
                summary=item["title"],
                description=description,
                assignee_open_id=open_id,
                due=item.get("due") or None,
                idempotency_key=idem,
                route=route,
                dry_run=args.dry_run,
            )
            task_guid, task_url = task_identity(payload)
            created.append({"item": item, "assignee_open_id": open_id, "payload": payload})
            ledger_rows.append(
                {
                    "record_type": "action",
                    "route_id": route_id or "",
                    "meeting_key": args.meeting_key or "",
                    "title": item["title"],
                    "owner": resolved.get("user", {}).get("name") or item.get("owner") or open_id,
                    "original_owner": item.get("owner", ""),
                    "due_date": item.get("due", ""),
                    "status": "open",
                    "priority": "P1",
                    "assignee_open_id": open_id,
                    "feishu_task_guid": task_guid,
                    "feishu_task_url": task_url,
                    "source_path": source,
                    "source_url": source,
                    "meeting_title": meeting_title,
                    "project_id": route_id or "",
                    "source_meeting": meeting_title,
                    "project": route_id or "",
                }
            )

    ledger_result = None
    if ledger_rows:
        ledger_result = write_ledger_records_for_route(cfg, ledger_rows, route=route, dry_run=args.dry_run)

    if args.meeting_key:
        meeting = state.setdefault("meetings", {}).setdefault(args.meeting_key, {})
        meeting["post_meeting"] = {
            "source": source,
            "route_id": route_id or "",
            "extracted": extracted,
            "created_tasks": created,
            "pending_confirmation": pending,
            "ledger": ledger_result,
        }
        state.setdefault("route_memory_sync", {})[args.meeting_key] = {
            "route_id": route_id or "",
            "source": source,
            "decisions": len(extracted.get("decisions", [])),
            "risks": len(extracted.get("risks", [])),
            "action_items": len(extracted.get("action_items", [])),
        }
        if not args.dry_run:
            save_state(cfg, state)

    print_json(
        {
            "source": source,
            "route_id": route_id or "",
            "meeting_key": args.meeting_key or "",
            "extracted": extracted,
            "created_tasks": created,
            "pending_confirmation": pending,
            "ledger": ledger_result,
        }
    )


if __name__ == "__main__":
    main()
