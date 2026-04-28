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
from dataclasses import dataclass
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
FEISHU_HOST_RE = re.compile(r"(?:feishu|larksuite|larkoffice)\.cn", re.I)
DOC_PATH_RE = re.compile(r"/(docx|docs|doc|wiki|sheets|base|mindnotes|minutes|drive/file|drive/folder)/([A-Za-z0-9_-]+)")
TAG_RE = re.compile(r"<[^>]+>")
SPACE_RE = re.compile(r"\s+")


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
        raise CopilotError(f"Config not found: {cfg_path}. Run setup.py first.")
    cfg = load_json(cfg_path)
    apply_runtime_defaults(cfg)
    cfg["_config_path"] = str(cfg_path)
    return cfg


def apply_runtime_defaults(cfg: dict[str, Any]) -> dict[str, Any]:
    trigger = cfg.setdefault("trigger", {})
    trigger.setdefault("mode", "calendar_reminder")
    trigger.setdefault("reminder_minutes", int(cfg.get("pre_meeting_offset_minutes", 5)))
    trigger.setdefault("require_tag", False)
    cfg.setdefault("pre_meeting_offset_minutes", int(trigger.get("reminder_minutes", 5)))
    cfg.setdefault("late_send_grace_minutes", 30)
    cfg.setdefault("scan_window_hours", 72)
    cfg.setdefault("trigger_tag", "#需要会前包")
    cfg.setdefault("delivery", {})
    cfg["delivery"].setdefault("fallback_markdown_to_text", True)
    cfg.setdefault("knowledge", {})
    cfg["knowledge"].setdefault("search_enabled", True)
    cfg["knowledge"].setdefault("max_search_results", 5)
    cfg["knowledge"].setdefault("max_doc_chars", 6000)
    return cfg


def default_config() -> dict[str, Any]:
    return {
        "version": 1,
        "created_at": iso_now(),
        "updated_at": iso_now(),
        "timezone": "Asia/Shanghai",
        "calendar_id": "primary",
        "trigger_tag": "#需要会前包",
        "trigger": {
            "mode": "calendar_reminder",
            "reminder_minutes": 5,
            "require_tag": False,
        },
        "scan_window_hours": 72,
        "pre_meeting_offset_minutes": 5,
        "late_send_grace_minutes": 30,
        "lark_cli": str(DEFAULT_LARK_CLI),
        "openclaw_cli": str(DEFAULT_OPENCLAW_CLI),
        "delivery": {
            "identity": "user",
            "default_chat_id": "",
            "send_group_card": True,
            "send_personal_cards": True,
            "fallback_to_group": True,
        },
        "knowledge": {
            "root_folder_token": "",
            "root_folder_url": "",
            "search_enabled": True,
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
        "state_path": str(STATE_PATH),
        "setup": {},
    }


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
    tasklist = cfg.get("task", {}).get("tasklist_guid")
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
    ledger = cfg.get("ledger", {})
    if not ledger.get("enabled") or not records:
        return {"ok": False, "skipped": True, "reason": "ledger disabled or no records"}
    base_token = ledger.get("base_token")
    table_id = ledger.get("table_id")
    if not base_token or not table_id:
        return {"ok": False, "skipped": True, "reason": "ledger base_token/table_id missing"}

    fields = list_base_fields(cfg, base_token, table_id)
    by_name = {field.get("name"): field for field in fields}
    preferred = [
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
        "source_path",
    ]
    selected_fields = []
    rows = []
    for name in preferred:
        if name in by_name:
            selected_fields.append(name)
    for record in records:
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
    return {"ok": True, "fields": selected_fields, "rows": len(rows), "payload": payload}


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


def docs_search(cfg: dict[str, Any], query: str, page_size: int) -> list[dict[str, str]]:
    if not query.strip() or page_size <= 0:
        return []
    query = query.strip()[:30]
    payload = lark(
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
    results = []
    for item in payload.get("data", {}).get("results", []):
        meta = item.get("result_meta", {})
        url = meta.get("url", "")
        if not url:
            continue
        title = clean_text(item.get("title_highlighted", "")) or clean_text(item.get("summary_highlighted", ""))
        results.append(
            {
                "url": url,
                "kind": (meta.get("doc_types") or item.get("entity_type") or "doc").lower(),
                "token": meta.get("token", ""),
                "title": title,
                "source": "docs_search",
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


def load_state(cfg: dict[str, Any]) -> dict[str, Any]:
    path = Path(expand_path(cfg.get("state_path") or str(STATE_PATH)))
    return load_json(path, {"version": 1, "meetings": {}})


def save_state(cfg: dict[str, Any], state: dict[str, Any]) -> None:
    path = Path(expand_path(cfg.get("state_path") or str(STATE_PATH)))
    save_json(path, state)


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


def normalize_attendees(raw: list[dict[str, Any]], cfg: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw:
        if item.get("type") == "chat" and item.get("chat_id"):
            try:
                members = chat_members(cfg, item["chat_id"])
            except Exception:
                members = []
            for member in members:
                user_id = member.get("member_id")
                if user_id and user_id not in seen:
                    seen.add(user_id)
                    out.append(
                        {
                            "type": "user",
                            "user_id": user_id,
                            "display_name": member.get("name", user_id),
                            "is_organizer": False,
                            "source": "chat_attendee",
                        }
                    )
            continue
        if item.get("type") != "user" or not item.get("user_id"):
            continue
        user_id = item["user_id"]
        if user_id in seen:
            continue
        seen.add(user_id)
        out.append(
            {
                "type": "user",
                "user_id": user_id,
                "display_name": item.get("display_name", user_id),
                "is_organizer": bool(item.get("is_organizer")),
                "rsvp_status": item.get("rsvp_status", ""),
                "source": "event_attendee",
            }
        )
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
