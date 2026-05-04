#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from typing import Any

from common import (
    add_common_args,
    base_delete_record,
    base_record_rows,
    ensure_route_ledger_view,
    iso_now,
    load_config,
    print_json,
    route_by_id,
)
from workspace_manager import create_wiki_page, ensure_route_iwiki


LEDGER_FIELDS = [
    "scenario_id",
    "route_id",
    "project_id",
    "meeting_key",
    "record_type",
    "title",
    "owner",
    "status",
    "source_path",
    "source_url",
    "meeting_title",
    "source_meeting",
    "project",
    "feishu_task_guid",
]


def value_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        return ",".join(value_text(item) for item in value)
    return str(value)


def route_key(row: dict[str, Any]) -> str:
    return value_text(row.get("route_id") or row.get("project_id"))


def is_blank_row(row: dict[str, Any]) -> bool:
    return not any(value_text(row.get(field)) for field in LEDGER_FIELDS if field != "id")


def is_demo_row(row: dict[str, Any]) -> bool:
    scenario = value_text(row.get("scenario_id"))
    source = value_text(row.get("source_path"))
    project = value_text(row.get("project"))
    return scenario.startswith("SCN-") or "test-data/meetings/" in source or project in {
        "会员权益二期",
        "AI 工单分流",
        "跨境支付对账",
        "optDfRGoxN",
    }


def is_unscoped_route_row(row: dict[str, Any], route_id: str) -> bool:
    scenario = value_text(row.get("scenario_id"))
    return not route_key(row) and bool(route_id) and scenario.startswith(f"{route_id}:")


def is_unscoped_row(row: dict[str, Any]) -> bool:
    return not route_key(row) and not value_text(row.get("meeting_key"))


def ledger_tokens(route: dict[str, Any]) -> tuple[str, str]:
    ledger = route.get("ledger", {})
    return ledger.get("base_token", ""), ledger.get("table_id", "")


def list_rows(cfg: dict[str, Any], route: dict[str, Any], *, limit: int = 500) -> dict[str, Any]:
    base_token, table_id = ledger_tokens(route)
    if not base_token or not table_id:
        return {"ok": False, "reason": "ledger base_token/table_id missing"}
    rows = base_record_rows(cfg, base_token=base_token, table_id=table_id, field_names=LEDGER_FIELDS, limit=limit)
    route_id = route.get("id", "")
    route_rows = [
        row
        for row in rows
        if route_key(row) == route_id or value_text(row.get("scenario_id")).startswith(f"{route_id}:")
    ]
    return {
        "ok": True,
        "route_id": route_id,
        "total_rows_seen": len(rows),
        "route_rows": route_rows,
        "route_row_count": len(route_rows),
    }


def cleanup_rows(
    cfg: dict[str, Any],
    route: dict[str, Any],
    *,
    delete_demo: bool = False,
    delete_blank: bool = False,
    delete_unscoped_route: bool = False,
    delete_unscoped: bool = False,
    yes: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    base_token, table_id = ledger_tokens(route)
    if not base_token or not table_id:
        return {"ok": False, "reason": "ledger base_token/table_id missing"}
    rows = base_record_rows(cfg, base_token=base_token, table_id=table_id, field_names=LEDGER_FIELDS, limit=500)
    route_id = route.get("id", "")
    targets: list[dict[str, Any]] = []
    for row in rows:
        reasons = []
        if delete_blank and is_blank_row(row):
            reasons.append("blank")
        if delete_demo and is_demo_row(row):
            reasons.append("demo")
        if delete_unscoped_route and is_unscoped_route_row(row, route_id):
            reasons.append("unscoped_route")
        if delete_unscoped and is_unscoped_row(row):
            reasons.append("unscoped")
        if reasons:
            item = dict(row)
            item["cleanup_reasons"] = reasons
            targets.append(item)
    backup_page: dict[str, Any] = {}
    if targets and not dry_run:
        wiki = ensure_route_iwiki(cfg, route, dry_run=False)
        parent = route.get("knowledge", {}).get("wiki_ledger_node_token") or wiki.get("ledger_node_token") or route.get("knowledge", {}).get("wiki_memory_node_token")
        if parent and wiki.get("space_id"):
            backup_page = create_wiki_page(
                cfg,
                route,
                space_id=wiki["space_id"],
                parent_node_token=parent,
                title=f"台账清理备份 {iso_now()}",
                markdown=(
                    "## 清理范围\n"
                    f"- Route：`{route_id}`\n"
                    f"- 记录数：{len(targets)}\n\n"
                    "## 记录备份\n"
                    "```json\n"
                    f"{json.dumps(targets, ensure_ascii=False, indent=2)}\n"
                    "```\n"
                ),
                dry_run=False,
            )
    deleted = []
    if targets and yes:
        for row in targets:
            payload = base_delete_record(cfg, base_token=base_token, table_id=table_id, record_id=row["id"], dry_run=dry_run)
            deleted.append({"id": row["id"], "reasons": row["cleanup_reasons"], "payload": payload})
    return {
        "ok": True,
        "route_id": route_id,
        "target_count": len(targets),
        "targets": targets,
        "deleted_count": len(deleted),
        "deleted": deleted,
        "backup": backup_page,
        "dry_run": dry_run,
        "requires_yes": bool(targets and not yes),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Route-scoped Base ledger inspection and cleanup.")
    add_common_args(parser)
    sub = parser.add_subparsers(dest="action", required=True)

    for name in ["list", "ensure-view", "cleanup"]:
        cmd = sub.add_parser(name)
        cmd.add_argument("--route-id", required=True)
    cleanup = sub.choices["cleanup"]
    cleanup.add_argument("--delete-demo", action="store_true")
    cleanup.add_argument("--delete-blank", action="store_true")
    cleanup.add_argument("--delete-unscoped-route", action="store_true")
    cleanup.add_argument("--delete-unscoped", action="store_true")
    cleanup.add_argument("--yes", action="store_true")

    args = parser.parse_args()
    cfg = load_config(args.config)
    route = route_by_id(cfg, args.route_id)
    if not route:
        raise SystemExit(f"Route not found: {args.route_id}")
    if args.action == "list":
        print_json(list_rows(cfg, route))
    elif args.action == "ensure-view":
        print_json(ensure_route_ledger_view(cfg, route, dry_run=args.dry_run))
    elif args.action == "cleanup":
        print_json(
            cleanup_rows(
                cfg,
                route,
                delete_demo=args.delete_demo,
                delete_blank=args.delete_blank,
                delete_unscoped_route=args.delete_unscoped_route,
                delete_unscoped=args.delete_unscoped,
                yes=args.yes,
                dry_run=args.dry_run,
            )
        )


if __name__ == "__main__":
    main()
