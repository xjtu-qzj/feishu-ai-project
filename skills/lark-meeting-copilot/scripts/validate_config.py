#!/usr/bin/env python3
from __future__ import annotations

import argparse
from typing import Any

from common import add_common_args, chat_members, list_base_fields, load_config, print_json, route_knowledge


def check_route(cfg: dict[str, Any], route: dict[str, Any]) -> dict[str, Any]:
    checks = []
    chat_id = route.get("delivery", {}).get("group_chat_id")
    if chat_id:
        try:
            members = chat_members(cfg, chat_id)
            checks.append({"name": "group_chat", "ok": True, "chat_id": chat_id, "members_seen": len(members)})
        except Exception as exc:
            checks.append({"name": "group_chat", "ok": False, "chat_id": chat_id, "error": str(exc)})
    else:
        checks.append({"name": "group_chat", "ok": False, "reason": "missing group_chat_id"})

    knowledge = route_knowledge(cfg, route)
    has_wiki = bool(knowledge.get("wiki_space_ids") or knowledge.get("wiki_space_name"))
    checks.append(
        {
            "name": "iwiki_scope",
            "ok": has_wiki,
            "mode": knowledge.get("mode", "iwiki"),
            "wiki_space_ids": len(knowledge.get("wiki_space_ids", [])),
            "wiki_space_name": knowledge.get("wiki_space_name", ""),
            "wiki_parent_node_token": knowledge.get("wiki_parent_node_token", ""),
        }
    )

    ledger = route.get("ledger", {})
    if ledger.get("enabled") and ledger.get("base_token") and ledger.get("table_id"):
        try:
            fields = list_base_fields(cfg, ledger["base_token"], ledger["table_id"])
            checks.append({"name": "ledger", "ok": True, "fields": len(fields)})
        except Exception as exc:
            checks.append({"name": "ledger", "ok": False, "error": str(exc)})
    elif ledger.get("enabled"):
        checks.append({"name": "ledger", "ok": False, "reason": "enabled but base_token/table_id missing"})
    else:
        checks.append({"name": "ledger", "ok": True, "skipped": True, "reason": "disabled"})

    return {"route_id": route.get("id"), "ok": all(item.get("ok") for item in checks), "checks": checks}


def main() -> None:
    parser = argparse.ArgumentParser(description="Validate lark-meeting-copilot account and route configuration.")
    add_common_args(parser)
    args = parser.parse_args()
    cfg = load_config(args.config)
    route_results = [check_route(cfg, route) for route in cfg.get("routes", [])]
    print_json(
        {
            "ok": all(item["ok"] for item in route_results) if route_results else False,
            "version": cfg.get("version"),
            "routes": route_results,
            "fallback": cfg.get("fallback", {}),
            "state_path": cfg.get("state_path"),
        }
    )


if __name__ == "__main__":
    main()
