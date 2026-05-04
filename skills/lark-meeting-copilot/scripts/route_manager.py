#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from common import (
    add_common_args,
    add_chat_members,
    add_wiki_members,
    apply_route_defaults,
    chat_member_open_ids,
    chat_members,
    contact_user_name,
    contact_user_open_id,
    create_chat,
    create_tasklist,
    ensure_ledger_schema_for_route,
    ensure_route_ledger_view,
    load_config,
    print_json,
    resolve_route,
    route_by_id,
    route_template,
    save_json,
    search_chats,
    search_tasklists,
    search_user,
)


def config_path(cfg: dict[str, Any]) -> Path:
    return Path(cfg.get("_config_path") or "")


def save_config(cfg: dict[str, Any]) -> None:
    path = config_path(cfg)
    if not path:
        raise ValueError("Config path missing.")
    data = {k: v for k, v in cfg.items() if not k.startswith("_")}
    save_json(path, data)


def user_candidate(user: dict[str, Any]) -> dict[str, Any]:
    return {
        "open_id": contact_user_open_id(user),
        "name": contact_user_name(user),
        "email": user.get("email") or user.get("enterprise_email") or "",
        "raw": user,
    }


def chat_id_from_create_payload(payload: dict[str, Any]) -> str:
    if not isinstance(payload, dict):
        return ""
    data = payload.get("data", {})
    if isinstance(data, dict):
        chat = data.get("chat", {})
        if isinstance(chat, dict) and chat.get("chat_id"):
            return chat["chat_id"]
        if data.get("chat_id"):
            return data["chat_id"]
    return payload.get("chat_id", "")


def resolve_user_queries(cfg: dict[str, Any], queries: list[str] | None) -> dict[str, Any]:
    results = []
    for query in queries or []:
        candidates = [user_candidate(item) for item in search_user(cfg, query, page_size=5)]
        candidates = [item for item in candidates if item.get("open_id")]
        status = "matched" if len(candidates) == 1 else "not_found" if not candidates else "ambiguous"
        results.append({"query": query, "status": status, "candidates": candidates})
    return {
        "ok": all(item["status"] == "matched" for item in results),
        "results": results,
        "open_ids": [item["candidates"][0]["open_id"] for item in results if item["status"] == "matched"],
    }


def upsert_route(cfg: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    route = route_by_id(cfg, args.route_id)
    created = False
    if not route:
        route = route_template(args.route_id, args.name or args.route_id)
        cfg.setdefault("routes", []).append(route)
        created = True
    if args.name:
        route["name"] = args.name
    if args.priority is not None:
        route["priority"] = args.priority
    if args.title_regex:
        route["match"]["title_regex"] = args.title_regex
    if args.description_regex:
        route["match"]["description_regex"] = args.description_regex
    if args.tag:
        tags = set(route["match"].get("required_tags") or [])
        tags.add(args.tag)
        route["match"]["required_tags"] = sorted(tags)
    if args.organizer_open_id:
        ids = set(route["match"].get("organizer_open_ids") or [])
        ids.update(args.organizer_open_id)
        route["match"]["organizer_open_ids"] = sorted(ids)
    if args.attendee_chat_id:
        ids = set(route["match"].get("attendee_chat_ids") or [])
        ids.update(args.attendee_chat_id)
        route["match"]["attendee_chat_ids"] = sorted(ids)

    chat_user_resolution = resolve_user_queries(cfg, args.chat_user_query)
    add_user_resolution = resolve_user_queries(cfg, args.add_chat_user_query)
    if not chat_user_resolution["ok"] or not add_user_resolution["ok"]:
        return {
            "ok": False,
            "reason": "user resolution needs confirmation",
            "chat_user_resolution": chat_user_resolution,
            "add_user_resolution": add_user_resolution,
            "next": "Ask the user to choose the intended Feishu user, then rerun with --chat-user-id or --add-chat-user-id.",
        }

    chat_result = None
    membership_result = None
    if args.chat_id:
        route["delivery"]["group_chat_id"] = args.chat_id
        route["match"]["attendee_chat_ids"] = sorted(set(route["match"].get("attendee_chat_ids") or []) | {args.chat_id})
    elif args.chat_query:
        chats = search_chats(cfg, args.chat_query, page_size=5)
        if chats:
            chat = chats[0]
            route["delivery"]["group_chat_id"] = chat.get("chat_id", "")
            route["match"]["attendee_chat_ids"] = sorted(set(route["match"].get("attendee_chat_ids") or []) | {chat.get("chat_id", "")})
            chat_result = {"source": "search", "selected": {"chat_id": chat.get("chat_id"), "name": chat.get("name")}, "candidates": chats[:5]}
    elif args.create_chat:
        create_users = sorted(
            set((args.chat_user_id or []) + chat_user_resolution["open_ids"] + (args.add_chat_user_id or []) + add_user_resolution["open_ids"])
        )
        chat_result = create_chat(cfg, name=args.create_chat, user_ids=create_users, dry_run=args.dry_run)
        chat_id = chat_id_from_create_payload(chat_result)
        if chat_id:
            route["delivery"]["group_chat_id"] = chat_id
            route["match"]["attendee_chat_ids"] = sorted(set(route["match"].get("attendee_chat_ids") or []) | {chat_id})

    chat_user_ids = sorted(set((args.chat_user_id or []) + chat_user_resolution["open_ids"] + (args.add_chat_user_id or []) + add_user_resolution["open_ids"]))
    group_chat_id = route.get("delivery", {}).get("group_chat_id", "")
    if group_chat_id and chat_user_ids and not args.create_chat:
        existing = set()
        if not args.dry_run:
            existing = chat_member_open_ids(chat_members(cfg, group_chat_id))
        outside = [user_id for user_id in chat_user_ids if user_id not in existing]
        membership_result = {
            "chat_id": group_chat_id,
            "requested_user_ids": chat_user_ids,
            "already_in_chat": sorted(existing & set(chat_user_ids)),
            "outside_user_ids": outside,
        }
        if outside:
            membership_result["invite"] = add_chat_members(cfg, chat_id=group_chat_id, user_ids=outside, dry_run=args.dry_run)

    if args.knowledge_folder_token:
        route["knowledge"]["drive_folder_tokens"] = sorted(set(route["knowledge"].get("drive_folder_tokens") or []) | {args.knowledge_folder_token})
    if args.knowledge_folder_url:
        route["knowledge"]["drive_folder_urls"] = sorted(set(route["knowledge"].get("drive_folder_urls") or []) | {args.knowledge_folder_url})
    if args.wiki_space_id:
        route["knowledge"]["wiki_space_ids"] = sorted(set(route["knowledge"].get("wiki_space_ids") or []) | {args.wiki_space_id})
    if args.wiki_space_name:
        route["knowledge"]["wiki_space_name"] = args.wiki_space_name
    if args.wiki_parent_node_token:
        route["knowledge"]["wiki_parent_node_token"] = args.wiki_parent_node_token
    if args.prebrief_offset_minutes:
        route["prebrief_offset_minutes"] = args.prebrief_offset_minutes
    if args.post_meeting_delay_minutes:
        route["post_meeting_delay_minutes"] = args.post_meeting_delay_minutes

    task_result = None
    if args.tasklist_guid:
        route["task"]["tasklist_guid"] = args.tasklist_guid
    elif args.tasklist_query:
        tasklists = search_tasklists(cfg, args.tasklist_query)
        if tasklists:
            tasklist = tasklists[0]
            route["task"]["tasklist_guid"] = tasklist.get("guid", "")
            task_result = {"source": "search", "selected": tasklist, "candidates": tasklists[:5]}
    elif args.create_tasklist:
        task_result = create_tasklist(cfg, args.create_tasklist)
        if task_result.get("guid"):
            route["task"]["tasklist_guid"] = task_result["guid"]

    if args.ledger_base_token:
        route["ledger"]["enabled"] = True
        route["ledger"]["base_token"] = args.ledger_base_token
    if args.ledger_table_id:
        route["ledger"]["table_id"] = args.ledger_table_id

    apply_route_defaults(cfg, route)
    ledger_schema = None
    if args.ensure_ledger:
        ledger_schema = ensure_ledger_schema_for_route(cfg, route, dry_run=args.dry_run)
        ledger_schema["route_view"] = ensure_route_ledger_view(cfg, route, dry_run=args.dry_run)
    iwiki = None
    if args.ensure_iwiki:
        from workspace_manager import ensure_route_iwiki

        iwiki = ensure_route_iwiki(cfg, route, dry_run=args.dry_run)
    wiki_membership = None
    if iwiki and iwiki.get("space_id"):
        wiki_membership = add_wiki_members(
            cfg,
            space_id=iwiki["space_id"],
            user_ids=chat_user_ids,
            chat_id=route.get("delivery", {}).get("group_chat_id", ""),
            dry_run=args.dry_run,
        )
    if not args.dry_run:
        save_config(cfg)
    return {
        "ok": True,
        "created": created,
        "route": route,
        "chat": chat_result,
        "membership": membership_result,
        "wiki_membership": wiki_membership,
        "tasklist": task_result,
        "iwiki": iwiki,
        "ledger_schema": ledger_schema,
        "chat_user_resolution": chat_user_resolution,
        "add_user_resolution": add_user_resolution,
    }


def delete_route(cfg: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    routes = cfg.setdefault("routes", [])
    kept = [route for route in routes if route.get("id") != args.route_id]
    removed = [route for route in routes if route.get("id") == args.route_id]
    if not removed:
        return {"ok": True, "deleted": False, "route_id": args.route_id, "reason": "route not found"}
    cfg["routes"] = kept
    if not args.dry_run:
        save_config(cfg)
    return {"ok": True, "deleted": True, "route_id": args.route_id, "removed": removed}


def main() -> None:
    parser = argparse.ArgumentParser(description="Create, update, list, or match lark-meeting-copilot routes.")
    add_common_args(parser)
    sub = parser.add_subparsers(dest="action", required=True)

    sub.add_parser("list")

    delete = sub.add_parser("delete")
    delete.add_argument("--route-id", required=True)

    resolve_users = sub.add_parser("resolve-users")
    resolve_users.add_argument("--query", action="append", required=True)

    match_parser = sub.add_parser("match")
    match_parser.add_argument("--event-json", required=True)
    match_parser.add_argument("--attendees-json")

    upsert = sub.add_parser("upsert")
    upsert.add_argument("--route-id", required=True)
    upsert.add_argument("--name")
    upsert.add_argument("--priority", type=int)
    upsert.add_argument("--title-regex")
    upsert.add_argument("--description-regex")
    upsert.add_argument("--tag")
    upsert.add_argument("--organizer-open-id", action="append")
    upsert.add_argument("--attendee-chat-id", action="append")
    upsert.add_argument("--chat-id")
    upsert.add_argument("--chat-query")
    upsert.add_argument("--create-chat")
    upsert.add_argument("--chat-user-id", action="append")
    upsert.add_argument("--chat-user-query", action="append")
    upsert.add_argument("--add-chat-user-id", action="append")
    upsert.add_argument("--add-chat-user-query", action="append")
    upsert.add_argument("--knowledge-folder-token")
    upsert.add_argument("--knowledge-folder-url")
    upsert.add_argument("--wiki-space-id")
    upsert.add_argument("--wiki-space-name")
    upsert.add_argument("--wiki-parent-node-token")
    upsert.add_argument("--tasklist-guid")
    upsert.add_argument("--tasklist-query")
    upsert.add_argument("--create-tasklist")
    upsert.add_argument("--ledger-base-token")
    upsert.add_argument("--ledger-table-id")
    upsert.add_argument("--ensure-iwiki", action="store_true")
    upsert.add_argument("--ensure-ledger", action="store_true")
    upsert.add_argument("--prebrief-offset-minutes", type=int)
    upsert.add_argument("--post-meeting-delay-minutes", type=int)

    args = parser.parse_args()
    cfg = load_config(args.config)
    if args.action == "list":
        print_json({"routes": cfg.get("routes", [])})
    elif args.action == "match":
        event = json.loads(Path(args.event_json).read_text(encoding="utf-8"))
        attendees = json.loads(Path(args.attendees_json).read_text(encoding="utf-8")) if args.attendees_json else []
        print_json(resolve_route(cfg, event, attendees))
    elif args.action == "upsert":
        print_json(upsert_route(cfg, args))
    elif args.action == "delete":
        print_json(delete_route(cfg, args))
    elif args.action == "resolve-users":
        print_json(resolve_user_queries(cfg, args.query))


if __name__ == "__main__":
    main()
