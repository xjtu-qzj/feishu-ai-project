#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo


SKILL_DIR = Path(__file__).resolve().parents[1]
CONFIG_DIR = Path.home() / ".openclaw" / "config" / "lark-meeting-copilot"
CONFIG_PATH = CONFIG_DIR / "meeting_copilot.json"
STATE_DIR = Path.home() / ".openclaw" / "state" / "lark-meeting-copilot"
STATE_PATH = STATE_DIR / "state.json"
DEFAULT_LARK_CLI = Path.home() / ".openclaw" / "tools" / "node" / "bin" / "lark-cli"
DEFAULT_OPENCLAW_CLI = Path.home() / ".openclaw" / "bin" / "openclaw"

URL_RE = re.compile(r"https?://[^\s<>'\")\]}，。；；、]+", re.I)
FEISHU_HOST_RE = re.compile(r"(?:feishu\.cn|larksuite\.(?:com|cn)|larkoffice\.(?:com|cn))", re.I)
DOC_PATH_RE = re.compile(r"/(docx|docs|doc|wiki|sheets|base|mindnotes|minutes|drive/file|drive/folder)/([A-Za-z0-9_-]+)")
TAG_RE = re.compile(r"<[^>]+>")
SPACE_RE = re.compile(r"\s+")
ROUTE_TAG_RE = re.compile(r"#route:([A-Za-z0-9_-]+)")


class CopilotError(RuntimeError):
    pass


def now_in_tz(tz_name: str) -> datetime:
    return datetime.now(ZoneInfo(tz_name))


def iso_now(tz_name: str = "Asia/Shanghai") -> str:
    return now_in_tz(tz_name).isoformat(timespec="seconds")


def json_dumps(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2)


def load_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json_dumps(data) + "\n", encoding="utf-8")


def expand_path(value: str | None) -> str | None:
    if not value:
        return value
    return str(Path(os.path.expandvars(os.path.expanduser(value))))


def load_config(path: str | Path | None = None) -> dict[str, Any]:
    cfg_path = Path(expand_path(str(path)) if path else CONFIG_PATH)
    if not cfg_path.exists():
        raise CopilotError(f"Config not found: {cfg_path}. Run bootstrap.py first.")
    cfg = load_json(cfg_path)
    apply_runtime_defaults(cfg)
    cfg["_config_path"] = str(cfg_path)
    return cfg


def save_config(cfg: dict[str, Any]) -> None:
    cfg_path = Path(cfg.get("_config_path") or CONFIG_PATH)
    data = {k: v for k, v in cfg.items() if not k.startswith("_")}
    data["version"] = 2
    data["updated_at"] = iso_now(data.get("timezone", "Asia/Shanghai"))
    save_json(cfg_path, data)


def apply_runtime_defaults(cfg: dict[str, Any]) -> dict[str, Any]:
    if int(cfg.get("version", 1)) < 2:
        migrate_config_v1_to_v2(cfg)
    cfg["version"] = 2
    trigger = cfg.setdefault("trigger", {})
    trigger.setdefault("mode", "openclaw_cron")
    trigger.setdefault("reminder_minutes", int(cfg.get("pre_meeting_offset_minutes", 30)))
    trigger.setdefault("require_tag", False)
    cfg.setdefault("pre_meeting_offset_minutes", int(trigger.get("reminder_minutes", 30)))
    cfg.setdefault("late_send_grace_minutes", 30)
    cfg.setdefault("prebrief_catchup_delay_seconds", 30)
    cfg.setdefault("scan_window_hours", 72)
    cfg.setdefault("post_meeting_retry_minutes", 5)
    cfg.setdefault("post_meeting_max_wait_minutes", 20)
    cfg.setdefault("trigger_tag", "#需要会前包")
    cfg.setdefault("delivery", {})
    cfg["delivery"].setdefault("fallback_markdown_to_text", True)
    cfg["delivery"].setdefault("identity", "user")
    cfg["delivery"].setdefault("send_group_card", True)
    cfg["delivery"].setdefault("send_personal_cards", True)
    cfg["delivery"].setdefault("fallback_to_group", False)
    cfg.setdefault("fallback", {})
    cfg["fallback"].setdefault("mode", "control_only")
    cfg["fallback"].setdefault("control_chat_id", cfg.get("delivery", {}).get("default_chat_id", ""))
    cfg["delivery"].pop("default_chat_id", None)
    cfg.setdefault("knowledge", {})
    cfg["knowledge"].setdefault("search_enabled", True)
    cfg["knowledge"].setdefault("max_search_results", 5)
    cfg["knowledge"].setdefault("max_doc_chars", 6000)
    cfg["knowledge"].setdefault("allow_global_search", False)
    cfg.setdefault("task", {"enabled": True})
    cfg.setdefault("ledger", {"enabled": False})
    cfg.setdefault("routes", [])
    cfg.setdefault("scheduler", {})
    cfg["scheduler"].clear()
    cfg["scheduler"]["mode"] = "openclaw_cron"
    cfg.setdefault("state_path", str(STATE_PATH))
    for route in cfg["routes"]:
        apply_route_defaults(cfg, route)
    return cfg


def default_config() -> dict[str, Any]:
    return {
        "version": 2,
        "created_at": iso_now(),
        "updated_at": iso_now(),
        "timezone": "Asia/Shanghai",
        "calendar_id": "primary",
        "trigger_tag": "#需要会前包",
        "trigger": {
            "mode": "openclaw_cron",
            "reminder_minutes": 30,
            "catch_up_if_created_inside_offset": True,
            "require_tag": False,
        },
        "scan_window_hours": 72,
        "pre_meeting_offset_minutes": 30,
        "late_send_grace_minutes": 30,
        "lark_cli": str(DEFAULT_LARK_CLI),
        "openclaw_cli": str(DEFAULT_OPENCLAW_CLI),
        "delivery": {
            "identity": "user",
            "send_group_card": True,
            "send_personal_cards": True,
            "fallback_to_group": False,
        },
        "fallback": {
            "mode": "control_only",
            "control_chat_id": "",
        },
        "knowledge": {
            "root_folder_token": "",
            "root_folder_url": "",
            "search_enabled": True,
            "max_search_results": 5,
            "max_doc_chars": 6000,
            "allow_global_search": False,
        },
        "task": {
            "enabled": True,
            "tasklist_guid": "",
        },
        "ledger": {
            "enabled": False,
            "base_token": "",
            "table_id": "",
        },
        "routes": [],
        "scheduler": {
            "mode": "openclaw_cron",
        },
        "state_path": str(STATE_PATH),
        "setup": {},
    }


def route_template(route_id: str, name: str | None = None) -> dict[str, Any]:
    route = {
        "id": route_id,
        "name": name or route_id,
        "enabled": True,
        "priority": 100,
        "match": {
            "title_regex": "",
            "description_regex": "",
            "required_tags": [],
            "organizer_open_ids": [],
            "attendee_chat_ids": [],
        },
        "delivery": {
            "group_chat_id": "",
            "send_group_card": True,
            "send_personal_cards": True,
        },
        "knowledge": {
            "mode": "iwiki",
            "drive_folder_tokens": [],
            "drive_folder_urls": [],
            "wiki_space_ids": [],
            "wiki_home_node_token": "",
            "wiki_home_doc_token": "",
            "wiki_parent_node_token": "",
            "wiki_space_name": "",
            "wiki_meetings_node_token": "",
            "wiki_meetings_doc_token": "",
            "wiki_materials_node_token": "",
            "wiki_materials_doc_token": "",
            "wiki_memory_node_token": "",
            "wiki_memory_doc_token": "",
            "wiki_ledger_node_token": "",
            "wiki_ledger_doc_token": "",
            "max_search_results": 5,
            "max_doc_chars": 6000,
        },
        "task": {
            "enabled": True,
            "tasklist_guid": "",
        },
        "ledger": {
            "enabled": False,
            "base_token": "",
            "table_id": "",
        },
        "memory": {
            "recent_meetings": 3,
        },
        "prebrief_offset_minutes": 30,
        "post_meeting_delay_minutes": 5,
    }
    return route


def apply_route_defaults(cfg: dict[str, Any], route: dict[str, Any]) -> dict[str, Any]:
    base = route_template(route.get("id") or "default", route.get("name"))
    for key, value in base.items():
        if isinstance(value, dict):
            route.setdefault(key, {})
            for sub_key, sub_value in value.items():
                route[key].setdefault(sub_key, sub_value)
        else:
            route.setdefault(key, value)
    legacy_knowledge = cfg.get("knowledge", {})
    if not route["knowledge"].get("drive_folder_tokens") and legacy_knowledge.get("root_folder_token"):
        route["knowledge"]["drive_folder_tokens"] = [legacy_knowledge["root_folder_token"]]
    if not route["knowledge"].get("drive_folder_urls") and legacy_knowledge.get("root_folder_url"):
        route["knowledge"]["drive_folder_urls"] = [legacy_knowledge["root_folder_url"]]
    legacy_task = cfg.get("task", {})
    if not route["task"].get("tasklist_guid") and legacy_task.get("tasklist_guid"):
        route["task"]["tasklist_guid"] = legacy_task["tasklist_guid"]
    legacy_ledger = cfg.get("ledger", {})
    if not route["ledger"].get("base_token") and legacy_ledger.get("base_token"):
        route["ledger"]["enabled"] = bool(legacy_ledger.get("enabled"))
        route["ledger"]["base_token"] = legacy_ledger.get("base_token", "")
        route["ledger"]["table_id"] = legacy_ledger.get("table_id", "")
    return route


def migrate_config_v1_to_v2(cfg: dict[str, Any]) -> dict[str, Any]:
    delivery = cfg.setdefault("delivery", {})
    control_chat_id = delivery.get("default_chat_id", "")
    cfg["fallback"] = {
        "mode": "control_only",
        "control_chat_id": control_chat_id,
    }
    route = route_template("legacy-default", "Legacy default route")
    route["delivery"]["group_chat_id"] = ""
    route["delivery"]["send_group_card"] = bool(delivery.get("send_group_card", True))
    route["delivery"]["send_personal_cards"] = bool(delivery.get("send_personal_cards", True))
    route["knowledge"]["drive_folder_tokens"] = [cfg.get("knowledge", {}).get("root_folder_token", "")] if cfg.get("knowledge", {}).get("root_folder_token") else []
    route["knowledge"]["drive_folder_urls"] = [cfg.get("knowledge", {}).get("root_folder_url", "")] if cfg.get("knowledge", {}).get("root_folder_url") else []
    route["knowledge"]["max_search_results"] = int(cfg.get("knowledge", {}).get("max_search_results", 5) or 0)
    route["knowledge"]["max_doc_chars"] = int(cfg.get("knowledge", {}).get("max_doc_chars", 6000) or 6000)
    route["task"] = dict(cfg.get("task", {"enabled": True, "tasklist_guid": ""}))
    route["ledger"] = dict(cfg.get("ledger", {"enabled": False, "base_token": "", "table_id": ""}))
    if route["knowledge"]["drive_folder_tokens"] or route["task"].get("tasklist_guid") or route["ledger"].get("base_token"):
        cfg["routes"] = [route]
    else:
        cfg["routes"] = []
    delivery["fallback_to_group"] = False
    cfg["version"] = 2
    cfg["migrated_from_version"] = 1
    return cfg


def parse_json_output(text: str) -> Any:
    text = text.strip()
    if not text:
        return {}
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    starts = [i for i in [text.find("{"), text.find("[")] if i >= 0]
    if not starts:
        raise CopilotError(f"Command did not return JSON: {text[:500]}")
    start = min(starts)
    return json.loads(text[start:])


def run_cmd(args: list[str], *, input_text: str | None = None, dry_run: bool = False) -> Any:
    if dry_run:
        return {"dry_run": True, "args": args, "input": input_text}
    proc = subprocess.run(args, input=input_text, text=True, capture_output=True)
    if proc.returncode != 0:
        raise CopilotError(
            "Command failed:\n"
            + " ".join(args)
            + f"\nstdout:\n{proc.stdout.strip()}\nstderr:\n{proc.stderr.strip()}"
        )
    return parse_json_output(proc.stdout)


def lark_args(cfg: dict[str, Any], *parts: str) -> list[str]:
    cli = cfg.get("lark_cli") or str(DEFAULT_LARK_CLI)
    return [cli, *parts]


def lark(cfg: dict[str, Any], *parts: str, input_text: str | None = None, dry_run: bool = False) -> Any:
    return run_cmd(lark_args(cfg, *parts), input_text=input_text, dry_run=dry_run)


def openclaw_args(cfg: dict[str, Any], *parts: str) -> list[str]:
    cli = cfg.get("openclaw_cli") or str(DEFAULT_OPENCLAW_CLI)
    return [cli, *parts]


def openclaw(cfg: dict[str, Any], *parts: str, input_text: str | None = None, dry_run: bool = False) -> Any:
    return run_cmd(openclaw_args(cfg, *parts), input_text=input_text, dry_run=dry_run)


def auth_status(cfg: dict[str, Any]) -> dict[str, Any]:
    return lark(cfg, "auth", "status")


def primary_calendar(cfg: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    payload = lark(cfg, "calendar", "calendars", "primary", "--format", "json")
    calendars = payload.get("data", {}).get("calendars", [])
    if not calendars:
        raise CopilotError("No primary calendar returned by Feishu.")
    calendar = calendars[0].get("calendar", {})
    calendar_id = calendar.get("calendar_id")
    if not calendar_id:
        raise CopilotError("Primary calendar response has no calendar_id.")
    return calendar_id, calendars[0]


def search_chats(cfg: dict[str, Any], query: str, page_size: int = 10) -> list[dict[str, Any]]:
    payload = lark(
        cfg,
        "im",
        "+chat-search",
        "--as",
        "user",
        "--query",
        query,
        "--page-size",
        str(page_size),
        "--format",
        "json",
    )
    return payload.get("data", {}).get("chats", [])


def chat_members(cfg: dict[str, Any], chat_id: str) -> list[dict[str, Any]]:
    payload = lark(
        cfg,
        "im",
        "chat.members",
        "get",
        "--as",
        "user",
        "--params",
        json.dumps({"chat_id": chat_id, "member_id_type": "open_id", "page_size": 100}, ensure_ascii=False),
    )
    return payload.get("data", {}).get("items", [])


def member_open_id(member: dict[str, Any]) -> str:
    for key in ["open_id", "member_id", "user_id", "id"]:
        value = member.get(key)
        if isinstance(value, str) and value.startswith("ou_"):
            return value
    user = member.get("user") or member.get("member") or {}
    if isinstance(user, dict):
        for key in ["open_id", "member_id", "user_id", "id"]:
            value = user.get(key)
            if isinstance(value, str) and value.startswith("ou_"):
                return value
    return ""


def chat_member_open_ids(members: list[dict[str, Any]]) -> set[str]:
    return {value for value in (member_open_id(item) for item in members) if value}


def add_chat_members(
    cfg: dict[str, Any],
    *,
    chat_id: str,
    user_ids: list[str],
    dry_run: bool = False,
) -> dict[str, Any]:
    users = sorted({item for item in user_ids if item and item.startswith("ou_")})
    if not chat_id or not users:
        return {"ok": True, "skipped": True, "reason": "chat_id or user_ids missing", "chat_id": chat_id, "user_ids": users}
    return lark(
        cfg,
        "im",
        "chat.members",
        "create",
        "--as",
        "user",
        "--params",
        json.dumps({"chat_id": chat_id, "member_id_type": "open_id", "succeed_type": 1}, ensure_ascii=False),
        "--data",
        json.dumps({"id_list": users}, ensure_ascii=False),
        "--format",
        "json",
        dry_run=dry_run,
    )


def add_wiki_members(
    cfg: dict[str, Any],
    *,
    space_id: str,
    user_ids: list[str] | None = None,
    chat_id: str = "",
    member_role: str = "member",
    need_notification: bool = True,
    dry_run: bool = False,
) -> dict[str, Any]:
    if not space_id:
        return {"ok": True, "skipped": True, "reason": "space_id missing", "members": []}
    requested: list[tuple[str, str]] = []
    for user_id in sorted({item for item in (user_ids or []) if item and item.startswith("ou_")}):
        requested.append(("openid", user_id))
    if chat_id and chat_id.startswith("oc_"):
        requested.append(("openchat", chat_id))
    results = []
    for member_type, member_id in requested:
        try:
            payload = lark(
                cfg,
                "wiki",
                "members",
                "create",
                "--as",
                "user",
                "--params",
                json.dumps({"space_id": space_id, "need_notification": need_notification}, ensure_ascii=False),
                "--data",
                json.dumps(
                    {"member_type": member_type, "member_id": member_id, "member_role": member_role},
                    ensure_ascii=False,
                ),
                "--format",
                "json",
                dry_run=dry_run,
            )
            results.append({"member_type": member_type, "member_id": member_id, "ok": True, "payload": payload})
        except Exception as exc:
            error = str(exc)
            if "already exist" in error or "[131008]" in error:
                results.append({"member_type": member_type, "member_id": member_id, "ok": True, "already_exists": True})
            else:
                results.append({"member_type": member_type, "member_id": member_id, "ok": False, "error": error})
    return {"ok": all(item.get("ok") for item in results), "space_id": space_id, "members": results}


def search_tasklists(cfg: dict[str, Any], query: str) -> list[dict[str, Any]]:
    payload = lark(cfg, "task", "+tasklist-search", "--query", query, "--format", "json")
    return payload.get("data", {}).get("items", [])


def create_tasklist(cfg: dict[str, Any], name: str) -> dict[str, Any]:
    payload = lark(cfg, "task", "+tasklist-create", "--name", name, "--format", "json")
    return payload.get("data", {}).get("tasklist") or payload.get("data", {})


def search_user(cfg: dict[str, Any], query: str, page_size: int = 5) -> list[dict[str, Any]]:
    payload = lark(
        cfg,
        "contact",
        "+search-user",
        "--query",
        query,
        "--page-size",
        str(page_size),
        "--format",
        "json",
    )
    data = payload.get("data", {})
    return data.get("users") or data.get("items") or []


def contact_user_open_id(user: dict[str, Any]) -> str:
    for key in ["open_id", "user_id", "id"]:
        value = user.get(key)
        if isinstance(value, str) and value.startswith("ou_"):
            return value
    nested = user.get("user") or user.get("user_info") or {}
    if isinstance(nested, dict):
        for key in ["open_id", "user_id", "id"]:
            value = nested.get(key)
            if isinstance(value, str) and value.startswith("ou_"):
                return value
    return ""


def contact_user_name(user: dict[str, Any]) -> str:
    for key in ["name", "en_name", "localized_name", "display_name"]:
        value = user.get(key)
        if isinstance(value, str) and value:
            return value
    nested = user.get("user") or user.get("user_info") or {}
    if isinstance(nested, dict):
        for key in ["name", "en_name", "localized_name", "display_name"]:
            value = nested.get(key)
            if isinstance(value, str) and value:
                return value
    return ""


def create_chat(
    cfg: dict[str, Any],
    *,
    name: str,
    user_ids: list[str] | None = None,
    description: str = "",
    dry_run: bool = False,
) -> dict[str, Any]:
    args = [
        *lark_args(cfg, "im", "+chat-create"),
        "--as",
        "user",
        "--type",
        "private",
        "--name",
        name,
        "--format",
        "json",
    ]
    if user_ids:
        args.extend(["--users", ",".join(user_ids)])
    if description:
        args.extend(["--description", description[:100]])
    return run_cmd(args, dry_run=dry_run)


def create_calendar_event(
    cfg: dict[str, Any],
    *,
    summary: str,
    start: str,
    end: str,
    description: str,
    attendee_ids: list[str] | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    args = [
        *lark_args(cfg, "calendar", "+create"),
        "--as",
        "user",
        "--calendar-id",
        cfg.get("calendar_id", "primary"),
        "--summary",
        summary,
        "--start",
        start,
        "--end",
        end,
        "--description",
        description,
    ]
    if attendee_ids:
        args.extend(["--attendee-ids", ",".join(attendee_ids)])
    return run_cmd(args, dry_run=dry_run)


def nested_values(payload: Any, key: str) -> list[Any]:
    values: list[Any] = []
    if isinstance(payload, dict):
        for item_key, value in payload.items():
            if item_key == key:
                values.append(value)
            values.extend(nested_values(value, key))
    elif isinstance(payload, list):
        for item in payload:
            values.extend(nested_values(item, key))
    return values


def calendar_payload_has_video_meeting(payload: dict[str, Any], event: dict[str, Any] | None = None) -> bool:
    if payload.get("dry_run") and "calendar" in payload.get("args", []) and "+create" in payload.get("args", []):
        return True
    candidates: list[Any] = []
    if event:
        candidates.extend(nested_values(event, "vchat"))
    candidates.extend(nested_values(payload, "vchat"))
    for value in candidates:
        if not isinstance(value, dict):
            continue
        vc_type = value.get("vc_type")
        if vc_type and vc_type not in {"no_meeting", "unknown"}:
            return True
        if value.get("meeting_url") or value.get("vc_info") or value.get("meeting_settings"):
            return True
    return False


def create_doc(
    cfg: dict[str, Any],
    *,
    title: str,
    markdown: str,
    folder_token: str | None = None,
    wiki_node: str | None = None,
    wiki_space: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    content = markdown
    if title and not markdown.lstrip().startswith("#"):
        content = f"# {title}\n\n{markdown.lstrip()}"
    args = [
        *lark_args(cfg, "docs", "+create"),
        "--api-version",
        "v2",
        "--as",
        "user",
        "--title",
        title,
        "--content",
        content,
        "--doc-format",
        "markdown",
    ]
    if wiki_node:
        args.extend(["--parent-token", wiki_node])
    elif wiki_space:
        args.extend(["--parent-position", wiki_space])
    elif folder_token:
        args.extend(["--parent-token", folder_token])
    return run_cmd(args, dry_run=dry_run)


def update_doc(
    cfg: dict[str, Any],
    *,
    doc: str,
    markdown: str,
    mode: str = "overwrite",
    new_title: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    command = mode if mode in {"overwrite", "append"} else mode
    content = f"# {new_title}\n\n{markdown.lstrip()}" if new_title else markdown
    args = [
        *lark_args(cfg, "docs", "+update"),
        "--api-version",
        "v2",
        "--as",
        "user",
        "--doc",
        doc,
        "--command",
        command,
        "--content",
        content,
        "--doc-format",
        "markdown",
    ]
    return run_cmd(args, dry_run=dry_run)


def create_drive_folder(
    cfg: dict[str, Any],
    *,
    name: str,
    parent_folder_token: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    args = [
        *lark_args(cfg, "drive", "+create-folder"),
        "--as",
        "user",
        "--name",
        name,
    ]
    if parent_folder_token:
        args.extend(["--folder-token", parent_folder_token])
    return run_cmd(args, dry_run=dry_run)


def move_drive_file(
    cfg: dict[str, Any],
    *,
    file_token: str,
    file_type: str,
    folder_token: str,
    dry_run: bool = False,
) -> dict[str, Any]:
    return run_cmd(
        [
            *lark_args(cfg, "drive", "+move"),
            "--as",
            "user",
            "--file-token",
            file_token,
            "--type",
            file_type,
            "--folder-token",
            folder_token,
        ],
        dry_run=dry_run,
    )


def create_drive_shortcut(
    cfg: dict[str, Any],
    *,
    file_token: str,
    file_type: str,
    folder_token: str,
    dry_run: bool = False,
) -> dict[str, Any]:
    return run_cmd(
        [
            *lark_args(cfg, "drive", "+create-shortcut"),
            "--as",
            "user",
            "--file-token",
            file_token,
            "--type",
            file_type,
            "--folder-token",
            folder_token,
        ],
        dry_run=dry_run,
    )


def list_wiki_spaces(cfg: dict[str, Any], *, dry_run: bool = False) -> dict[str, Any]:
    return run_cmd(
        [
            *lark_args(cfg, "wiki", "spaces", "list"),
            "--as",
            "user",
            "--format",
            "json",
            "--params",
            json.dumps({"page_size": 50}, ensure_ascii=False),
        ],
        dry_run=dry_run,
    )


def list_wiki_nodes(
    cfg: dict[str, Any],
    *,
    space_id: str,
    parent_node_token: str = "",
    dry_run: bool = False,
) -> list[dict[str, Any]]:
    if not space_id:
        return []
    params: dict[str, Any] = {"space_id": space_id, "page_size": 50}
    if parent_node_token:
        params["parent_node_token"] = parent_node_token
    payload = lark(
        cfg,
        "wiki",
        "nodes",
        "list",
        "--as",
        "user",
        "--format",
        "json",
        "--params",
        json.dumps(params, ensure_ascii=False),
        "--page-all",
        dry_run=dry_run,
    )
    if dry_run:
        return []
    return payload.get("data", {}).get("items", [])


def create_wiki_space(
    cfg: dict[str, Any],
    *,
    name: str,
    description: str = "",
    dry_run: bool = False,
) -> dict[str, Any]:
    return run_cmd(
        [
            *lark_args(cfg, "wiki", "spaces", "create"),
            "--as",
            "user",
            "--format",
            "json",
            "--data",
            json.dumps({"name": name, "description": description, "open_sharing": "closed"}, ensure_ascii=False),
        ],
        dry_run=dry_run,
    )


def create_wiki_node(
    cfg: dict[str, Any],
    *,
    space_id: str,
    title: str,
    obj_type: str = "docx",
    node_type: str = "origin",
    parent_node_token: str = "",
    origin_node_token: str = "",
    dry_run: bool = False,
) -> dict[str, Any]:
    args = [
        *lark_args(cfg, "wiki", "+node-create"),
        "--as",
        "user",
        "--space-id",
        space_id,
        "--title",
        title,
        "--node-type",
        node_type,
        "--obj-type",
        obj_type,
    ]
    if parent_node_token:
        args.extend(["--parent-node-token", parent_node_token])
    if origin_node_token:
        args.extend(["--origin-node-token", origin_node_token])
    return run_cmd(args, dry_run=dry_run)


def move_doc_to_wiki(
    cfg: dict[str, Any],
    *,
    obj_token: str,
    obj_type: str,
    target_space_id: str,
    target_parent_token: str = "",
    dry_run: bool = False,
) -> dict[str, Any]:
    args = [
        *lark_args(cfg, "wiki", "+move"),
        "--as",
        "user",
        "--obj-token",
        obj_token,
        "--obj-type",
        obj_type,
        "--target-space-id",
        target_space_id,
    ]
    if target_parent_token:
        args.extend(["--target-parent-token", target_parent_token])
    return run_cmd(args, dry_run=dry_run)


def import_drive_file(
    cfg: dict[str, Any],
    *,
    file_path: str,
    import_type: str,
    name: str,
    folder_token: str,
    dry_run: bool = False,
) -> dict[str, Any]:
    args = [
        *lark_args(cfg, "drive", "+import"),
        "--as",
        "user",
        "--type",
        import_type,
        "--folder-token",
        folder_token,
        "--file",
        file_path,
        "--name",
        name,
    ]
    return run_cmd(args, dry_run=dry_run)


def list_calendar_events(cfg: dict[str, Any], start_ts: int, end_ts: int) -> list[dict[str, Any]]:
    params = {
        "calendar_id": cfg["calendar_id"],
        "start_time": str(start_ts),
        "end_time": str(end_ts),
        "user_id_type": "open_id",
    }
    payload = lark(
        cfg,
        "calendar",
        "events",
        "instance_view",
        "--as",
        "user",
        "--params",
        json.dumps(params, ensure_ascii=False),
        "--page-all",
    )
    return payload.get("data", {}).get("items", [])


def get_calendar_event(cfg: dict[str, Any], event_id: str) -> dict[str, Any]:
    params = {
        "calendar_id": cfg["calendar_id"],
        "event_id": event_id,
        "user_id_type": "open_id",
        "need_attendee": False,
    }
    payload = lark(
        cfg,
        "calendar",
        "events",
        "get",
        "--as",
        "user",
        "--params",
        json.dumps(params, ensure_ascii=False),
    )
    event = payload.get("data", {}).get("event", {})
    if not event:
        raise CopilotError(f"No calendar event returned for event_id={event_id}")
    return event


def list_event_attendees(cfg: dict[str, Any], event_id: str) -> list[dict[str, Any]]:
    params = {
        "calendar_id": cfg["calendar_id"],
        "event_id": event_id,
        "user_id_type": "open_id",
        "page_size": 100,
    }
    payload = lark(
        cfg,
        "calendar",
        "event.attendees",
        "list",
        "--as",
        "user",
        "--params",
        json.dumps(params, ensure_ascii=False),
        "--page-all",
    )
    return payload.get("data", {}).get("items", [])


def send_markdown(
    cfg: dict[str, Any],
    markdown: str,
    *,
    chat_id: str | None = None,
    user_id: str | None = None,
    idempotency_key: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    if bool(chat_id) == bool(user_id):
        raise ValueError("Exactly one of chat_id or user_id is required.")
    target_args: list[str] = []
    if chat_id:
        target_args.extend(["--chat-id", chat_id])
    if user_id:
        target_args.extend(["--user-id", user_id])
    idem_args = ["--idempotency-key", idempotency_key[:50]] if idempotency_key else []

    args = [
        *lark_args(cfg, "im", "+messages-send"),
        "--as",
        cfg.get("delivery", {}).get("identity", "user"),
        "--markdown",
        markdown,
        *target_args,
        *idem_args,
    ]
    try:
        return run_cmd(args, dry_run=dry_run)
    except CopilotError as exc:
        if not cfg.get("delivery", {}).get("fallback_markdown_to_text", True):
            raise
        text_args = [
            *lark_args(cfg, "im", "+messages-send"),
            "--as",
            cfg.get("delivery", {}).get("identity", "user"),
            "--text",
            markdown,
            *target_args,
            *idem_args,
        ]
        payload = run_cmd(text_args, dry_run=dry_run)
        if isinstance(payload, dict):
            payload["markdown_fallback_to_text"] = True
            payload["markdown_error"] = str(exc).splitlines()[-1][:300]
        return payload


def create_task(
    cfg: dict[str, Any],
    *,
    summary: str,
    description: str,
    assignee_open_id: str,
    due: str | None = None,
    idempotency_key: str | None = None,
    route: dict[str, Any] | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    args = [
        *lark_args(cfg, "task", "+create"),
        "--summary",
        summary,
        "--description",
        description,
        "--assignee",
        assignee_open_id,
        "--format",
        "json",
    ]
    tasklist = (route or {}).get("task", {}).get("tasklist_guid") or cfg.get("task", {}).get("tasklist_guid")
    if tasklist:
        args.extend(["--tasklist-id", tasklist])
    if due:
        args.extend(["--due", due])
    if idempotency_key:
        args.extend(["--idempotency-key", idempotency_key[:50]])
    return run_cmd(args, dry_run=dry_run)


def list_base_fields(cfg: dict[str, Any], base_token: str, table_id: str) -> list[dict[str, Any]]:
    payload = lark(
        cfg,
        "base",
        "+field-list",
        "--base-token",
        base_token,
        "--table-id",
        table_id,
    )
    return payload.get("data", {}).get("fields", [])


def list_base_views(cfg: dict[str, Any], base_token: str, table_id: str) -> list[dict[str, Any]]:
    payload = lark(
        cfg,
        "base",
        "+view-list",
        "--as",
        "user",
        "--base-token",
        base_token,
        "--table-id",
        table_id,
    )
    return payload.get("data", {}).get("views", [])


def create_base_view(
    cfg: dict[str, Any],
    *,
    base_token: str,
    table_id: str,
    name: str,
    dry_run: bool = False,
) -> dict[str, Any]:
    return lark(
        cfg,
        "base",
        "+view-create",
        "--as",
        "user",
        "--base-token",
        base_token,
        "--table-id",
        table_id,
        "--json",
        json.dumps({"name": name, "type": "grid"}, ensure_ascii=False),
        dry_run=dry_run,
    )


def set_base_view_filter(
    cfg: dict[str, Any],
    *,
    base_token: str,
    table_id: str,
    view_id: str,
    field_id: str,
    value: str,
    dry_run: bool = False,
) -> dict[str, Any]:
    return lark(
        cfg,
        "base",
        "+view-set-filter",
        "--as",
        "user",
        "--base-token",
        base_token,
        "--table-id",
        table_id,
        "--view-id",
        view_id,
        "--json",
        json.dumps({"logic": "and", "conditions": [[field_id, "==", value]]}, ensure_ascii=False),
        dry_run=dry_run,
    )


def first_base_view_id(payload: dict[str, Any]) -> str:
    if not isinstance(payload, dict):
        return ""
    data = payload.get("data", {})
    if isinstance(data, dict):
        view = data.get("view") or data.get("created_view") or {}
        if isinstance(view, dict) and view.get("id"):
            return view["id"]
        if data.get("view_id"):
            return data["view_id"]
        views = data.get("views")
        if isinstance(views, list) and views and isinstance(views[0], dict):
            return views[0].get("id", "")
    return payload.get("view_id", "")


def create_base_field(
    cfg: dict[str, Any],
    *,
    base_token: str,
    table_id: str,
    name: str,
    field_type: str = "text",
    dry_run: bool = False,
) -> dict[str, Any]:
    return lark(
        cfg,
        "base",
        "+field-create",
        "--as",
        "user",
        "--base-token",
        base_token,
        "--table-id",
        table_id,
        "--json",
        json.dumps({"name": name, "type": field_type}, ensure_ascii=False),
        dry_run=dry_run,
    )


def ensure_ledger_schema_for_route(
    cfg: dict[str, Any],
    route: dict[str, Any] | None,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    ledger = (route or {}).get("ledger") or cfg.get("ledger", {})
    if not ledger.get("enabled"):
        return {"ok": True, "skipped": True, "reason": "ledger disabled"}
    base_token = ledger.get("base_token")
    table_id = ledger.get("table_id")
    if not base_token or not table_id:
        return {"ok": False, "skipped": True, "reason": "ledger base_token/table_id missing"}
    required_text_fields = ["route_id", "meeting_key", "source_url", "meeting_title", "project_id"]
    fields = list_base_fields(cfg, base_token, table_id)
    existing = {field.get("name") for field in fields}
    created = []
    for name in required_text_fields:
        if name in existing:
            continue
        payload = create_base_field(
            cfg,
            base_token=base_token,
            table_id=table_id,
            name=name,
            field_type="text",
            dry_run=dry_run,
        )
        created.append({"name": name, "payload": payload})
    return {"ok": True, "created": created, "required_text_fields": required_text_fields}


def ensure_route_ledger_view(
    cfg: dict[str, Any],
    route: dict[str, Any] | None,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    ledger = (route or {}).setdefault("ledger", {}) if route is not None else cfg.get("ledger", {})
    if not ledger.get("enabled"):
        return {"ok": True, "skipped": True, "reason": "ledger disabled"}
    base_token = ledger.get("base_token")
    table_id = ledger.get("table_id")
    route_id = (route or {}).get("id", "")
    if not base_token or not table_id or not route_id:
        return {"ok": False, "skipped": True, "reason": "ledger base_token/table_id/route_id missing"}
    ensure_ledger_schema_for_route(cfg, route, dry_run=dry_run)
    fields = list_base_fields(cfg, base_token, table_id)
    route_field = next((field for field in fields if field.get("name") == "route_id"), None)
    if not route_field:
        return {"ok": False, "reason": "route_id field missing"}
    view_name = ledger.get("view_name") or f"Route - {route_id}"
    existing = next((view for view in list_base_views(cfg, base_token, table_id) if view.get("name") == view_name), None)
    view_payload: dict[str, Any] = {}
    view_id = existing.get("id", "") if existing else ""
    if not view_id:
        view_payload = create_base_view(cfg, base_token=base_token, table_id=table_id, name=view_name, dry_run=dry_run)
        view_id = first_base_view_id(view_payload)
    if dry_run and not view_id:
        view_id = "dry_run_route_view"
    filter_payload = {}
    if view_id:
        filter_payload = set_base_view_filter(
            cfg,
            base_token=base_token,
            table_id=table_id,
            view_id=view_id,
            field_id=route_field.get("id", ""),
            value=route_id,
            dry_run=dry_run,
        )
        if route is not None and not dry_run:
            ledger["view_id"] = view_id
            ledger["view_name"] = view_name
    return {
        "ok": True,
        "view_id": view_id,
        "view_name": view_name,
        "route_id": route_id,
        "view_payload": view_payload,
        "filter_payload": filter_payload,
    }


def base_record_rows(
    cfg: dict[str, Any],
    *,
    base_token: str,
    table_id: str,
    field_names: list[str] | None = None,
    limit: int = 500,
    dry_run: bool = False,
) -> list[dict[str, Any]]:
    args = [
        *lark_args(cfg, "base", "+record-list"),
        "--as",
        "user",
        "--base-token",
        base_token,
        "--table-id",
        table_id,
        "--limit",
        str(limit),
    ]
    for name in field_names or []:
        args.extend(["--field-id", name])
    payload = run_cmd(args, dry_run=dry_run)
    if dry_run:
        return []
    data = payload.get("data", {})
    fields = data.get("fields", [])
    rows = data.get("data", [])
    ids = data.get("record_id_list", [])
    result = []
    for idx, row in enumerate(rows):
        item = {"id": ids[idx] if idx < len(ids) else ""}
        for j, field in enumerate(fields):
            item[field] = row[j] if j < len(row) else None
        result.append(item)
    return result


def base_delete_record(
    cfg: dict[str, Any],
    *,
    base_token: str,
    table_id: str,
    record_id: str,
    dry_run: bool = False,
) -> dict[str, Any]:
    return lark(
        cfg,
        "base",
        "+record-delete",
        "--as",
        "user",
        "--base-token",
        base_token,
        "--table-id",
        table_id,
        "--record-id",
        record_id,
        "--yes",
        dry_run=dry_run,
    )


def ledger_record_key(record: dict[str, Any]) -> tuple[str, str, str, str]:
    return (
        str(record.get("route_id") or record.get("project_id") or ""),
        str(record.get("meeting_key") or ""),
        str(record.get("record_type") or ""),
        str(record.get("title") or ""),
    )


def date_to_millis(date_text: str, tz_name: str) -> int | None:
    if not date_text:
        return None
    text = date_text.strip().replace("年", "-").replace("月", "-").replace("日", "").replace("/", "-").replace(".", "-")
    match = re.match(r"^(20\d{2})-(\d{1,2})-(\d{1,2})$", text)
    if not match:
        return None
    year, month, day = map(int, match.groups())
    dt = datetime(year, month, day, tzinfo=ZoneInfo(tz_name))
    return int(dt.timestamp() * 1000)


def field_value_for_base(field: dict[str, Any], value: Any, cfg: dict[str, Any]) -> Any | None:
    if value in (None, ""):
        return None
    field_type = field.get("type")
    if field_type == "datetime":
        if isinstance(value, int):
            return value
        return date_to_millis(str(value), cfg.get("timezone", "Asia/Shanghai"))
    if field_type == "select":
        options = {opt.get("name") for opt in field.get("options", [])}
        return value if value in options else None
    return value


def write_ledger_records(cfg: dict[str, Any], records: list[dict[str, Any]], *, dry_run: bool = False) -> dict[str, Any]:
    return write_ledger_records_for_route(cfg, records, route=None, dry_run=dry_run)


def write_ledger_records_for_route(
    cfg: dict[str, Any],
    records: list[dict[str, Any]],
    *,
    route: dict[str, Any] | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    ledger = (route or {}).get("ledger") or cfg.get("ledger", {})
    if not ledger.get("enabled") or not records:
        return {"ok": False, "skipped": True, "reason": "ledger disabled or no records"}
    base_token = ledger.get("base_token")
    table_id = ledger.get("table_id")
    if not base_token or not table_id:
        return {"ok": False, "skipped": True, "reason": "ledger base_token/table_id missing"}

    schema_result = ensure_ledger_schema_for_route(cfg, route, dry_run=dry_run)
    view_result = ensure_route_ledger_view(cfg, route, dry_run=dry_run) if route else {"ok": True, "skipped": True}
    fields = list_base_fields(cfg, base_token, table_id)
    by_name = {field.get("name"): field for field in fields}
    preferred = [
        "scenario_id",
        "route_id",
        "meeting_key",
        "record_type",
        "title",
        "owner",
        "original_owner",
        "due_date",
        "status",
        "priority",
        "assignee_open_id",
        "feishu_task_guid",
        "feishu_task_url",
        "source_url",
        "meeting_title",
        "project_id",
        "source_path",
        "source_meeting",
        "project",
    ]
    selected_fields = []
    rows = []
    for name in preferred:
        if name in by_name:
            selected_fields.append(name)
    route_id = (route or {}).get("id", "")
    normalized_records = []
    seen_keys = set()
    for record in records:
        normalized = dict(record)
        if route_id:
            normalized.setdefault("route_id", route_id)
            normalized.setdefault("project_id", route_id)
        if normalized.get("meeting_key"):
            normalized.setdefault("scenario_id", f"{normalized.get('route_id', route_id)}:{normalized['meeting_key']}")
        key = ledger_record_key(normalized)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        normalized_records.append(normalized)

    delete_results = []
    meeting_keys = sorted({item.get("meeting_key") for item in normalized_records if item.get("meeting_key")})
    if route_id and meeting_keys and not dry_run:
        existing_rows = base_record_rows(
            cfg,
            base_token=base_token,
            table_id=table_id,
            field_names=["route_id", "project_id", "meeting_key", "scenario_id", "title", "record_type"],
        )
        for row in existing_rows:
            row_route = row.get("route_id") or row.get("project_id") or ""
            row_meeting = row.get("meeting_key") or ""
            scenario = row.get("scenario_id") or ""
            if row_route == route_id and row_meeting in meeting_keys:
                delete_results.append(base_delete_record(cfg, base_token=base_token, table_id=table_id, record_id=row["id"]))
            elif not row_route and any(scenario == f"{route_id}:{meeting_key}" for meeting_key in meeting_keys):
                delete_results.append(base_delete_record(cfg, base_token=base_token, table_id=table_id, record_id=row["id"]))

    for record in normalized_records:
        row = []
        has_value = False
        for name in selected_fields:
            value = field_value_for_base(by_name[name], record.get(name), cfg)
            row.append(value)
            has_value = has_value or value not in (None, "")
        if has_value:
            rows.append(row)
    if not rows:
        return {"ok": False, "skipped": True, "reason": "no compatible ledger fields"}
    body = {"fields": selected_fields, "rows": rows}
    payload = lark(
        cfg,
        "base",
        "+record-batch-create",
        "--base-token",
        base_token,
        "--table-id",
        table_id,
        "--json",
        json.dumps(body, ensure_ascii=False),
        dry_run=dry_run,
    )
    return {
        "ok": True,
        "fields": selected_fields,
        "rows": len(rows),
        "deleted_existing": len(delete_results),
        "payload": payload,
        "schema": schema_result,
        "route_view": view_result,
    }


def extract_feishu_links(text: str) -> list[dict[str, str]]:
    links: list[dict[str, str]] = []
    seen: set[str] = set()
    for raw in URL_RE.findall(text or ""):
        url = raw.rstrip(".,;，。；)")
        if not FEISHU_HOST_RE.search(url):
            continue
        if url in seen:
            continue
        seen.add(url)
        match = DOC_PATH_RE.search(url)
        links.append(
            {
                "url": url,
                "kind": match.group(1) if match else "url",
                "token": match.group(2) if match else "",
                "source": "event_description",
            }
        )
    return links


def route_tag_from_text(text: str) -> str:
    match = ROUTE_TAG_RE.search(text or "")
    return match.group(1) if match else ""


def event_text(event: dict[str, Any]) -> str:
    return f"{event.get('summary', '')}\n{clean_text(event.get('description', ''))}"


def route_by_id(cfg: dict[str, Any], route_id: str | None) -> dict[str, Any] | None:
    if not route_id:
        return None
    for route in cfg.get("routes", []):
        if route.get("id") == route_id:
            apply_route_defaults(cfg, route)
            return route
    return None


def attendee_chat_ids(attendees: list[dict[str, Any]] | None) -> set[str]:
    ids: set[str] = set()
    for item in attendees or []:
        if item.get("type") == "chat":
            chat_id = item.get("chat_id") or item.get("id") or item.get("attendee_id")
            if chat_id:
                ids.add(chat_id)
        source_chat = item.get("source_chat_id")
        if source_chat:
            ids.add(source_chat)
    return ids


def route_match_score(route: dict[str, Any], event: dict[str, Any], attendees: list[dict[str, Any]] | None = None) -> tuple[int, list[str]]:
    match = route.get("match", {})
    text = event_text(event)
    score = 0
    reasons: list[str] = []
    tags = match.get("required_tags") or []
    if tags and all(tag in text for tag in tags):
        score += 40
        reasons.append("required_tags")
    title_regex = match.get("title_regex")
    if title_regex and re.search(title_regex, event.get("summary", ""), re.I):
        score += 30
        reasons.append("title_regex")
    description_regex = match.get("description_regex")
    if description_regex and re.search(description_regex, clean_text(event.get("description", "")), re.I):
        score += 20
        reasons.append("description_regex")
    organizer_id = (event.get("event_organizer") or {}).get("user_id")
    if organizer_id and organizer_id in set(match.get("organizer_open_ids") or []):
        score += 20
        reasons.append("organizer")
    route_chat_ids = set(match.get("attendee_chat_ids") or [])
    if route_chat_ids and route_chat_ids & attendee_chat_ids(attendees):
        score += 35
        reasons.append("attendee_chat")
    return score, reasons


def resolve_route(
    cfg: dict[str, Any],
    event: dict[str, Any],
    attendees: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    text = event_text(event)
    explicit = route_tag_from_text(text)
    if explicit:
        route = route_by_id(cfg, explicit)
        if route:
            return {"status": "matched", "route": route, "route_id": explicit, "confidence": 1.0, "reason": "explicit_route_tag"}
        return {"status": "unmatched", "route": None, "route_id": explicit, "confidence": 0.0, "reason": "explicit_route_missing"}

    candidates = []
    for route in cfg.get("routes", []):
        if not route.get("enabled", True):
            continue
        apply_route_defaults(cfg, route)
        score, reasons = route_match_score(route, event, attendees)
        if score > 0:
            candidates.append({"route": route, "score": score, "reasons": reasons})

    if not candidates:
        return {"status": "unmatched", "route": None, "route_id": "", "confidence": 0.0, "reason": "no_route_match"}
    candidates.sort(key=lambda item: (-item["score"], int(item["route"].get("priority", 100)), item["route"].get("id", "")))
    candidate_summaries = [
        {"route_id": item["route"].get("id"), "score": item["score"], "reasons": item["reasons"]}
        for item in candidates[:5]
    ]
    if len(candidates) > 1 and candidates[0]["score"] == candidates[1]["score"]:
        return {
            "status": "ambiguous",
            "route": None,
            "route_id": "",
            "confidence": 0.0,
            "reason": "multiple_routes_tied",
            "candidates": candidate_summaries,
        }
    best = candidates[0]
    strong_reasons = {"required_tags", "attendee_chat"}
    if best["score"] < 50 and not (strong_reasons & set(best["reasons"])):
        return {
            "status": "needs_confirmation",
            "route": None,
            "route_id": best["route"].get("id", ""),
            "confidence": min(0.95, best["score"] / 100),
            "reason": "weak_route_match_requires_confirmation",
            "candidates": candidate_summaries,
        }
    return {
        "status": "matched",
        "route": best["route"],
        "route_id": best["route"].get("id", ""),
        "confidence": min(0.95, best["score"] / 100),
        "reason": ",".join(best["reasons"]) or "route_match",
    }


def route_delivery(cfg: dict[str, Any], route: dict[str, Any] | None) -> dict[str, Any]:
    delivery = dict(cfg.get("delivery", {}))
    if route:
        delivery.update(route.get("delivery", {}))
    return delivery


def route_knowledge(cfg: dict[str, Any], route: dict[str, Any] | None) -> dict[str, Any]:
    knowledge = dict(cfg.get("knowledge", {}))
    if route:
        knowledge.update(route.get("knowledge", {}))
    if not knowledge.get("drive_folder_tokens") and knowledge.get("root_folder_token"):
        knowledge["drive_folder_tokens"] = [knowledge["root_folder_token"]]
    if not knowledge.get("drive_folder_urls") and knowledge.get("root_folder_url"):
        knowledge["drive_folder_urls"] = [knowledge["root_folder_url"]]
    knowledge.setdefault("wiki_space_ids", [])
    knowledge.setdefault("max_search_results", cfg.get("knowledge", {}).get("max_search_results", 5))
    knowledge.setdefault("max_doc_chars", cfg.get("knowledge", {}).get("max_doc_chars", 6000))
    return knowledge


def control_chat_id(cfg: dict[str, Any]) -> str:
    return cfg.get("fallback", {}).get("control_chat_id", "")


def load_state(cfg: dict[str, Any]) -> dict[str, Any]:
    path = Path(expand_path(cfg.get("state_path") or str(STATE_PATH)))
    state = load_json(path, {"version": 2})
    return apply_state_defaults(state)


def apply_state_defaults(state: dict[str, Any]) -> dict[str, Any]:
    state.setdefault("version", 2)
    state.setdefault("meetings", {})
    state.setdefault("materials_sessions", {})
    state.setdefault("cron_jobs", {})
    state.setdefault("post_cron_jobs", {})
    state.setdefault("route_memory_sync", {})
    state.setdefault("updated_at", "")
    return state


def save_state(cfg: dict[str, Any], state: dict[str, Any]) -> None:
    state["version"] = 2
    state["updated_at"] = iso_now(cfg.get("timezone", "Asia/Shanghai"))
    path = Path(expand_path(cfg.get("state_path") or str(STATE_PATH)))
    save_json(path, state)


def clean_text(value: str) -> str:
    if not value:
        return ""
    text = html.unescape(value)
    text = re.sub(r"</(p|h\d|li|tr|table|ol|ul)>", "\n", text)
    text = re.sub(r"<br\s*/?>", "\n", text)
    text = TAG_RE.sub("", text)
    lines = [SPACE_RE.sub(" ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def fetch_doc(cfg: dict[str, Any], url_or_token: str, max_chars: int | None = None) -> dict[str, str]:
    payload = lark(
        cfg,
        "docs",
        "+fetch",
        "--api-version",
        "v2",
        "--doc",
        url_or_token,
        "--as",
        "user",
        "--format",
        "json",
    )
    doc = payload.get("data", {}).get("document", {})
    content = clean_text(doc.get("content", ""))
    if max_chars:
        content = content[:max_chars]
    return {
        "title": first_nonempty_line(content) or doc.get("document_id", url_or_token),
        "content": content,
        "url": url_or_token,
        "token": doc.get("document_id", ""),
    }


def docs_search(
    cfg: dict[str, Any],
    query: str,
    page_size: int,
    *,
    route: dict[str, Any] | None = None,
    allow_global: bool | None = None,
) -> list[dict[str, str]]:
    if not query.strip() or page_size <= 0:
        return []
    query = query.strip()[:30]
    knowledge = route_knowledge(cfg, route)
    folder_tokens = [token for token in knowledge.get("drive_folder_tokens", []) if token]
    space_ids = [space for space in knowledge.get("wiki_space_ids", []) if space]
    if knowledge.get("mode") == "iwiki":
        folder_tokens = []
    if allow_global is None:
        allow_global = bool(knowledge.get("allow_global_search", False))
    scoped_payloads: list[dict[str, Any]] = []
    if folder_tokens:
        scoped_payloads.append(
            lark(
                cfg,
                "drive",
                "+search",
                "--query",
                query,
                "--folder-tokens",
                ",".join(folder_tokens),
                "--page-size",
                str(page_size),
                "--format",
                "json",
            )
        )
    if space_ids:
        scoped_payloads.append(
            lark(
                cfg,
                "drive",
                "+search",
                "--query",
                query,
                "--space-ids",
                ",".join(space_ids),
                "--page-size",
                str(page_size),
                "--format",
                "json",
            )
        )
    if not scoped_payloads and allow_global:
        scoped_payloads.append(
            lark(
                cfg,
                "docs",
                "+search",
                "--query",
                query,
                "--page-size",
                str(page_size),
                "--format",
                "json",
            )
        )
    if not scoped_payloads:
        return []
    results = []
    seen: set[str] = set()
    for payload in scoped_payloads:
        for item in payload.get("data", {}).get("results", []):
            meta = item.get("result_meta", {})
            url = meta.get("url", "")
            if not url or url in seen:
                continue
            seen.add(url)
            title = clean_text(item.get("title_highlighted", "")) or clean_text(item.get("summary_highlighted", ""))
            results.append(
                {
                    "url": url,
                    "kind": (meta.get("doc_types") or item.get("entity_type") or "doc").lower(),
                    "token": meta.get("token", ""),
                    "title": title,
                    "source": "route_scoped_search" if (folder_tokens or space_ids) else "docs_search",
                }
            )
    return results


def first_nonempty_line(text: str) -> str:
    for line in (text or "").splitlines():
        line = line.strip("# ").strip()
        if line:
            return line[:120]
    return ""


def top_keywords(text: str, limit: int = 8) -> list[str]:
    text = URL_RE.sub(" ", text or "")
    words = re.findall(r"[\u4e00-\u9fff]{2,8}|[A-Za-z][A-Za-z0-9_-]{2,}", text or "")
    stop = {
        "需要会前包",
        "会议",
        "评审",
        "讨论",
        "确认",
        "the",
        "and",
        "for",
        "with",
        "http",
        "https",
        "feishu",
        "larksuite",
        "larkoffice",
        "docx",
        "docs",
        "base",
        "wiki",
        "cn",
    }
    scored: dict[str, int] = {}
    for word in words:
        if word in stop:
            continue
        if re.fullmatch(r"SCN-\d+", word, re.I):
            continue
        if len(word) > 16:
            continue
        if re.search(r"[A-Za-z]", word) and re.search(r"\d", word):
            continue
        scored[word] = scored.get(word, 0) + 1
    return [w for w, _ in sorted(scored.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]]


def event_start_ts(event: dict[str, Any]) -> int:
    raw = event.get("start_time", {}).get("timestamp")
    if not raw:
        raise CopilotError(f"Event has no timestamp start_time: {event.get('event_id')}")
    return int(raw)


def event_end_ts(event: dict[str, Any]) -> int:
    raw = event.get("end_time", {}).get("timestamp")
    return int(raw) if raw else event_start_ts(event)


def format_ts(ts: int, tz_name: str) -> str:
    return datetime.fromtimestamp(ts, ZoneInfo(tz_name)).strftime("%Y-%m-%d %H:%M")


def meeting_key(calendar_id: str, event: dict[str, Any]) -> str:
    value = f"{calendar_id}|{event.get('event_id')}|{event_start_ts(event)}"
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:24]


def stable_hash(data: Any) -> str:
    raw = json.dumps(data, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def compact_event(event: dict[str, Any]) -> dict[str, Any]:
    return {
        "event_id": event.get("event_id", ""),
        "summary": event.get("summary", ""),
        "description": event.get("description", ""),
        "status": event.get("status", ""),
        "start_time": event.get("start_time", {}),
        "end_time": event.get("end_time", {}),
        "reminders": event.get("reminders", []),
        "event_organizer": event.get("event_organizer", {}),
        "app_link": event.get("app_link", ""),
    }


def reminder_minutes(event: dict[str, Any]) -> list[int]:
    values = []
    for item in event.get("reminders", []) or []:
        try:
            values.append(int(item.get("minutes")))
        except Exception:
            continue
    return values


def event_has_prebrief_reminder(cfg: dict[str, Any], event: dict[str, Any]) -> bool:
    trigger = cfg.get("trigger", {})
    required = int(trigger.get("reminder_minutes", cfg.get("pre_meeting_offset_minutes", 5)))
    return required in reminder_minutes(event)


def event_passes_optional_tag(cfg: dict[str, Any], event: dict[str, Any]) -> bool:
    trigger = cfg.get("trigger", {})
    if not trigger.get("require_tag", False):
        return True
    tag = cfg.get("trigger_tag") or "#需要会前包"
    text = f"{event.get('summary', '')}\n{event.get('description', '')}"
    return tag in text


def attendee_open_id(item: dict[str, Any]) -> str:
    for key in ["user_id", "open_id", "member_id", "id"]:
        value = item.get(key)
        if isinstance(value, str) and value.startswith("ou_"):
            return value
    for nested_key in ["user", "member", "attendee"]:
        nested = item.get(nested_key) or {}
        if isinstance(nested, dict):
            for key in ["user_id", "open_id", "member_id", "id"]:
                value = nested.get(key)
                if isinstance(value, str) and value.startswith("ou_"):
                    return value
    return ""


def attendee_display_name(item: dict[str, Any], fallback: str) -> str:
    for key in ["display_name", "name", "localized_name", "email"]:
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    for nested_key in ["user", "member", "attendee"]:
        nested = item.get(nested_key) or {}
        if isinstance(nested, dict):
            for key in ["display_name", "name", "localized_name", "email"]:
                value = nested.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()
    return fallback


def normalize_attendees(raw: list[dict[str, Any]], cfg: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    indexed: dict[str, dict[str, Any]] = {}

    def add_user(user_id: str, display_name: str, *, source: str, is_organizer: bool = False, rsvp_status: str = "") -> None:
        if not user_id or not user_id.startswith("ou_"):
            return
        existing = indexed.get(user_id)
        if existing:
            if display_name and existing.get("display_name") in {"", user_id}:
                existing["display_name"] = display_name
            if is_organizer:
                existing["is_organizer"] = True
            if rsvp_status and not existing.get("rsvp_status"):
                existing["rsvp_status"] = rsvp_status
            sources = set(str(existing.get("source", "")).split(","))
            sources.add(source)
            existing["source"] = ",".join(item for item in sorted(sources) if item)
            return
        record = {
            "type": "user",
            "user_id": user_id,
            "display_name": display_name or user_id,
            "is_organizer": bool(is_organizer),
            "rsvp_status": rsvp_status,
            "source": source,
        }
        indexed[user_id] = record
        out.append(record)

    for item in raw:
        if item.get("type") != "user":
            continue
        user_id = attendee_open_id(item)
        add_user(
            user_id,
            attendee_display_name(item, user_id),
            source="event_attendee",
            is_organizer=bool(item.get("is_organizer")),
            rsvp_status=item.get("rsvp_status", ""),
        )

    for item in raw:
        if item.get("type") == "chat" and item.get("chat_id"):
            try:
                members = chat_members(cfg, item["chat_id"])
            except Exception:
                members = []
            for member in members:
                user_id = member_open_id(member)
                add_user(user_id, attendee_display_name(member, user_id), source="chat_attendee")
    return out


def mark_event_roles(attendees: list[dict[str, Any]], event: dict[str, Any]) -> list[dict[str, Any]]:
    organizer_id = (event.get("event_organizer") or {}).get("user_id")
    if not organizer_id:
        return attendees
    for attendee in attendees:
        if attendee.get("user_id") == organizer_id:
            attendee["is_organizer"] = True
            attendee["source"] = f"{attendee.get('source', 'event_attendee')},event_organizer"
    return attendees


def print_json(data: Any) -> None:
    print(json_dumps(data))


def add_common_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--config", default=str(CONFIG_PATH), help="Path to meeting_copilot.json")
    parser.add_argument("--dry-run", action="store_true", help="Print intended actions without writing to Feishu")
