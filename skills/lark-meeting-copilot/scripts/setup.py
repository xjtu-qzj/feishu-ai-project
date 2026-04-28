#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import re
import subprocess
from pathlib import Path

from common import (
    CONFIG_PATH,
    STATE_PATH,
    auth_status,
    create_tasklist,
    default_config,
    primary_calendar,
    save_json,
    search_chats,
    search_tasklists,
    print_json,
)


def token_from_url(url: str) -> str:
    match = re.search(r"/(?:drive/folder|folder)/([A-Za-z0-9_-]+)", url or "")
    return match.group(1) if match else ""


def load_manifest(path: str | None) -> dict:
    if not path:
        return {}
    p = Path(path).expanduser()
    if not p.exists():
        raise FileNotFoundError(path)
    return json.loads(p.read_text(encoding="utf-8"))


def gateway_running(openclaw_cli: str) -> bool:
    try:
        proc = subprocess.run([openclaw_cli, "health"], text=True, capture_output=True, timeout=8)
        return proc.returncode == 0
    except Exception:
        return False


def pick_chat(cfg: dict, query: str | None, explicit_chat_id: str | None) -> dict:
    if explicit_chat_id:
        return {"chat_id": explicit_chat_id, "source": "explicit"}
    if not query:
        return {}
    chats = search_chats(cfg, query, page_size=10)
    if not chats:
        return {"query": query, "error": "no chat found"}
    chat = chats[0]
    return {
        "chat_id": chat.get("chat_id", ""),
        "name": chat.get("name", ""),
        "source": "chat_search",
        "candidates": [{"chat_id": c.get("chat_id"), "name": c.get("name")} for c in chats[:5]],
    }


def pick_tasklist(cfg: dict, query: str | None, create_name: str | None) -> dict:
    if query:
        items = search_tasklists(cfg, query)
        if items:
            item = items[0]
            return {
                "tasklist_guid": item.get("guid", ""),
                "name": item.get("name", ""),
                "url": item.get("url", ""),
                "source": "tasklist_search",
                "candidates": [{"guid": i.get("guid"), "name": i.get("name")} for i in items[:5]],
            }
    if create_name:
        tasklist = create_tasklist(cfg, create_name)
        return {
            "tasklist_guid": tasklist.get("guid", ""),
            "name": tasklist.get("name", create_name),
            "url": tasklist.get("url", ""),
            "source": "created",
        }
    return {}


def main() -> None:
    parser = argparse.ArgumentParser(description="Initialize portable config for lark-meeting-copilot.")
    parser.add_argument("--output", default=str(CONFIG_PATH), help="Config output path")
    parser.add_argument("--chat-query", help="Query used to find the default fallback group chat")
    parser.add_argument("--default-chat-id", help="Explicit default fallback group chat id")
    parser.add_argument("--knowledge-root-url", help="Feishu folder/wiki URL for knowledge search scope documentation")
    parser.add_argument("--knowledge-root-token", help="Feishu folder token for the knowledge root")
    parser.add_argument("--tasklist-query", help="Find an existing tasklist")
    parser.add_argument("--create-tasklist", help="Create this tasklist when no tasklist query matches")
    parser.add_argument("--ledger-base-token", help="Existing Bitable/Base token for action ledger")
    parser.add_argument("--ledger-table-id", help="Existing ledger table id")
    parser.add_argument("--from-import-manifest", help="Optional local import manifest to prefill knowledge root")
    parser.add_argument("--scan-window-hours", type=int, default=72)
    parser.add_argument("--trigger-tag", default="#需要会前包")
    parser.add_argument("--pre-meeting-offset-minutes", type=int, default=5)
    args = parser.parse_args()

    cfg = default_config()
    cfg["trigger_tag"] = args.trigger_tag
    cfg["trigger"] = {
        "mode": "calendar_reminder",
        "reminder_minutes": args.pre_meeting_offset_minutes,
        "require_tag": False,
    }
    cfg["scan_window_hours"] = args.scan_window_hours
    cfg["pre_meeting_offset_minutes"] = args.pre_meeting_offset_minutes
    cfg["state_path"] = str(STATE_PATH)

    auth = auth_status(cfg)
    calendar_id, calendar_payload = primary_calendar(cfg)
    cfg["calendar_id"] = calendar_id

    manifest = load_manifest(args.from_import_manifest)
    root = manifest.get("root_folder", {}) if manifest else {}
    root_url = args.knowledge_root_url or root.get("url", "")
    root_token = args.knowledge_root_token or root.get("folder_token", "") or token_from_url(root_url)
    cfg["knowledge"]["root_folder_url"] = root_url
    cfg["knowledge"]["root_folder_token"] = root_token

    chat = pick_chat(cfg, args.chat_query, args.default_chat_id)
    if chat.get("chat_id"):
        cfg["delivery"]["default_chat_id"] = chat["chat_id"]

    tasklist = pick_tasklist(cfg, args.tasklist_query, args.create_tasklist)
    if tasklist.get("tasklist_guid"):
        cfg["task"]["tasklist_guid"] = tasklist["tasklist_guid"]

    if args.ledger_base_token:
        cfg["ledger"]["enabled"] = True
        cfg["ledger"]["base_token"] = args.ledger_base_token
        cfg["ledger"]["table_id"] = args.ledger_table_id or ""

    cfg["setup"] = {
        "auth_user_name": auth.get("userName", ""),
        "auth_user_open_id": auth.get("userOpenId", ""),
        "token_status": auth.get("tokenStatus", ""),
        "calendar": calendar_payload,
        "default_chat": chat,
        "tasklist": tasklist,
        "openclaw_gateway_running": gateway_running(cfg["openclaw_cli"]),
    }

    output = Path(args.output).expanduser()
    save_json(output, cfg)
    print_json({"ok": True, "config": str(output), "summary": cfg["setup"]})


if __name__ == "__main__":
    main()
