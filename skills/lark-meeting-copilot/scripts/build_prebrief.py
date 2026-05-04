#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

from common import (
    add_common_args,
    base_record_rows,
    clean_text,
    docs_search,
    event_end_ts,
    event_start_ts,
    extract_feishu_links,
    fetch_doc,
    first_nonempty_line,
    format_ts,
    load_config,
    print_json,
    resolve_route,
    route_knowledge,
    top_keywords,
)


SIGNAL_WORDS = {
    "goal": ["目标", "范围", "本期包含", "待评审", "问题", "议程"],
    "decision": ["决定", "确认", "结论", "允许", "不包含", "必须", "通过"],
    "risk": ["风险", "阻断", "回滚", "失败", "异常", "争议", "超过", "兜底"],
    "action": ["待办", "行动", "Action", "Owner", "负责人", "需要", "截止"],
}

LEDGER_FIELDS = [
    "scenario_id",
    "route_id",
    "project_id",
    "meeting_key",
    "record_type",
    "title",
    "owner",
    "original_owner",
    "status",
    "priority",
    "source_url",
    "meeting_title",
    "source_meeting",
    "project",
    "feishu_task_guid",
]

RESPONSIBILITY_WORDS = ["负责", "负责人", "Owner", "owner", "推进", "跟进", "牵头", "对接", "确认", "需要", "待办", "Action"]
OPEN_STATUS_WORDS = {"open", "todo", "doing", "blocked", "待办", "进行中", "未完成"}


def discover_sources(cfg: dict[str, Any], event: dict[str, Any], route: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    description = event.get("description", "")
    links = extract_feishu_links(description)
    sources: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    knowledge = route_knowledge(cfg, route)
    max_doc_chars = knowledge.get("max_doc_chars", cfg.get("knowledge", {}).get("max_doc_chars", 6000))

    for link in links:
        url = link["url"]
        if url in seen_urls:
            continue
        seen_urls.add(url)
        item = dict(link)
        item["source"] = "explicit_link"
        if link.get("kind") in {"docx", "docs", "doc", "wiki"}:
            try:
                doc = fetch_doc(cfg, url, max_chars=max_doc_chars)
                item.update({"title": doc["title"], "content": doc["content"], "fetch_ok": True})
            except Exception as exc:
                item.update({"title": url, "content": "", "fetch_ok": False, "error": str(exc)})
        else:
            item.update({"title": url, "content": "", "fetch_ok": False})
        sources.append(item)

    if knowledge.get("search_enabled", True):
        query = " ".join(top_keywords(f"{event.get('summary','')} {clean_text(description)}", limit=6))
        for found in docs_search(cfg, query, int(knowledge.get("max_search_results", 5) or 0), route=route):
            url = found["url"]
            if url in seen_urls:
                continue
            seen_urls.add(url)
            item = dict(found)
            if found.get("kind") in {"docx", "doc", "docs", "docx".lower()} or "/docx/" in url or "/docs/" in url:
                try:
                    doc = fetch_doc(cfg, url, max_chars=max_doc_chars)
                    item.update({"title": item.get("title") or doc["title"], "content": doc["content"], "fetch_ok": True})
                except Exception as exc:
                    item.update({"content": "", "fetch_ok": False, "error": str(exc)})
            sources.append(item)
    return sources


def material_sources(cfg: dict[str, Any], materials: list[dict[str, Any]], route: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    knowledge = route_knowledge(cfg, route)
    max_doc_chars = knowledge.get("max_doc_chars", cfg.get("knowledge", {}).get("max_doc_chars", 6000))
    sources: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    for material in materials:
        item = dict(material)
        url = item.get("url", "")
        if url and url in seen_urls:
            continue
        if url:
            seen_urls.add(url)
        item["source"] = item.get("source") or "meeting_material"
        if url and item.get("kind") in {"docx", "docs", "doc", "wiki", "link"}:
            try:
                doc = fetch_doc(cfg, url, max_chars=max_doc_chars)
                item.update({"title": item.get("title") or doc["title"], "content": doc["content"], "fetch_ok": True})
            except Exception as exc:
                item.update({"content": "", "fetch_ok": False, "error": str(exc)})
        sources.append(item)
    return sources


def value_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        return " ".join(value_text(item) for item in value if item is not None)
    return str(value)


def route_key(row: dict[str, Any]) -> str:
    return value_text(row.get("route_id") or row.get("project_id"))


def route_ledger_rows(cfg: dict[str, Any], route: dict[str, Any] | None, *, limit: int = 200) -> list[dict[str, Any]]:
    if not route:
        return []
    ledger = route.get("ledger", {})
    base_token = ledger.get("base_token", "")
    table_id = ledger.get("table_id", "")
    route_id = route.get("id", "")
    if not ledger.get("enabled") or not base_token or not table_id or not route_id:
        return []
    rows = base_record_rows(cfg, base_token=base_token, table_id=table_id, field_names=LEDGER_FIELDS, limit=limit)
    return [
        row
        for row in rows
        if route_key(row) == route_id or value_text(row.get("scenario_id")).startswith(f"{route_id}:")
    ]


def split_signal_lines(text: str, kinds: list[str], limit: int = 8) -> list[str]:
    words = [w for kind in kinds for w in SIGNAL_WORDS[kind]]
    lines: list[str] = []
    for raw in re.split(r"[\n。；;]", clean_text(text)):
        line = raw.strip("-• 0123456789.、")
        if len(line) < 8:
            continue
        if any(word in line for word in words):
            lines.append(line[:180])
        if len(lines) >= limit:
            break
    return lines


def collect_context(event: dict[str, Any], sources: list[dict[str, Any]]) -> dict[str, list[str]]:
    all_text = "\n".join([event.get("summary", ""), clean_text(event.get("description", ""))] + [s.get("content", "") for s in sources])
    goals = split_signal_lines(all_text, ["goal"], 5)
    decisions = split_signal_lines(all_text, ["decision"], 5)
    risks = split_signal_lines(all_text, ["risk"], 5)
    actions = split_signal_lines(all_text, ["action"], 5)
    if not goals:
        goals = [f"围绕「{event.get('summary','本次会议')}」对齐背景、风险和下一步行动。"]
    return {"goals": goals, "decisions": decisions, "risks": risks, "actions": actions}


def bullet(items: list[str], empty: str = "暂无明确来源，建议会前补充。", limit: int = 5) -> str:
    selected = [item for item in items if item][:limit]
    if not selected:
        return f"- {empty}"
    return "\n".join(f"- {item}" for item in selected)


def source_lines(sources: list[dict[str, Any]], limit: int = 6) -> str:
    if not sources:
        return "- 未在会议描述或知识库搜索中找到可引用资料。"
    lines = []
    for idx, src in enumerate(sources[:limit], 1):
        title = src.get("title") or src.get("url") or f"资料 {idx}"
        url = src.get("url", "")
        origin = "显式资料" if src.get("source") in {"event_description", "explicit_link", "meeting_material", "user_supplied_link"} else "Route 知识库搜索"
        if url:
            lines.append(f"- [{title}]({url})（{origin}）")
        else:
            lines.append(f"- {title}（{origin}）")
    return "\n".join(lines)


def attendee_aliases(attendee: dict[str, Any]) -> list[str]:
    aliases = []
    for key in ["display_name", "name", "email", "user_id"]:
        value = str(attendee.get(key) or "").strip()
        if value and value not in aliases:
            aliases.append(value)
    display = str(attendee.get("display_name") or "")
    if display and " " in display:
        aliases.extend(part for part in display.split() if len(part) >= 2)
    return aliases


def human_aliases(attendee: dict[str, Any]) -> list[str]:
    return [alias for alias in attendee_aliases(attendee) if not alias.startswith("ou_") and len(alias) >= 2]


def split_candidate_lines(text: str) -> list[str]:
    lines = []
    for raw in re.split(r"[\n。；;]", clean_text(text)):
        line = raw.strip("-• 0123456789.、 ")
        if len(line) >= 8:
            lines.append(line[:220])
    return lines


def match_reason(line: str, aliases: list[str]) -> str:
    if any(alias and alias in line for alias in aliases):
        if any(word in line for word in RESPONSIBILITY_WORDS):
            return "姓名/责任线索"
        return "姓名提及"
    if any(word in line for word in RESPONSIBILITY_WORDS):
        return "责任线索"
    return "主题相关"


def attendee_source_hits(attendee: dict[str, Any], sources: list[dict[str, Any]], *, limit: int = 6) -> list[dict[str, str]]:
    aliases = human_aliases(attendee)
    if not aliases:
        return []
    hits: list[dict[str, str]] = []
    seen: set[str] = set()
    for src in sources:
        title = src.get("title") or src.get("url") or "资料"
        url = src.get("url", "")
        for line in split_candidate_lines(src.get("content", "")):
            if not any(alias in line for alias in aliases):
                continue
            key = f"{title}|{line}"
            if key in seen:
                continue
            seen.add(key)
            hits.append({"text": line, "source": title, "url": url, "reason": match_reason(line, aliases)})
            if len(hits) >= limit:
                return hits
    return hits


def normalized_status(row: dict[str, Any]) -> str:
    status = value_text(row.get("status")).strip()
    return status or "unknown"


def is_open_row(row: dict[str, Any]) -> bool:
    status = normalized_status(row).lower()
    if not status or status == "unknown":
        return True
    return any(word in status for word in OPEN_STATUS_WORDS)


def row_type(row: dict[str, Any]) -> str:
    return value_text(row.get("record_type")).lower()


def row_matches_attendee(row: dict[str, Any], attendee: dict[str, Any]) -> bool:
    aliases = attendee_aliases(attendee)
    owner_text = row_owner_text(row)
    title = value_text(row.get("title"))
    return any(alias and (alias in owner_text or alias in title) for alias in aliases)


def row_owner_text(row: dict[str, Any]) -> str:
    return " ".join(value_text(row.get(key)) for key in ["owner", "original_owner", "assignee_open_id"]).strip()


def format_ledger_row(row: dict[str, Any]) -> str:
    title = value_text(row.get("title")) or "未命名事项"
    owner = value_text(row.get("owner")) or value_text(row.get("original_owner"))
    status = normalized_status(row)
    source = value_text(row.get("meeting_title") or row.get("source_meeting"))
    parts = [title]
    if owner:
        parts.append(f"Owner: {owner}")
    if status != "unknown":
        parts.append(f"状态: {status}")
    if source:
        parts.append(f"来源: {source}")
    return f"{parts[0]}（{'；'.join(parts[1:])}）" if len(parts) > 1 else parts[0]


def unique_lines(items: list[str], *, limit: int | None = None) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        text = item.strip()
        if not text or text in seen:
            continue
        seen.add(text)
        out.append(text)
        if limit is not None and len(out) >= limit:
            break
    return out


def attendee_ledger_context(attendee: dict[str, Any], ledger_rows: list[dict[str, Any]], *, limit: int = 6) -> dict[str, list[str]]:
    owned = []
    mentioned = []
    open_route = []
    decisions = []
    for row in ledger_rows:
        line = format_ledger_row(row)
        if row_matches_attendee(row, attendee):
            if row_type(row).find("action") >= 0 or is_open_row(row):
                owned.append(line)
            else:
                mentioned.append(line)
            continue
        if is_open_row(row) and not row_owner_text(row) and len(open_route) < limit:
            open_route.append(line)
        if row_type(row).find("decision") >= 0 and len(decisions) < limit:
            decisions.append(line)
    return {
        "owned": owned[:limit],
        "mentioned": mentioned[:limit],
        "open_route": open_route[:limit],
        "decisions": decisions[:limit],
    }


def hit_lines(hits: list[dict[str, str]], *, limit: int = 5) -> list[str]:
    lines = []
    for hit in hits[:limit]:
        source = hit.get("source", "资料")
        reason = hit.get("reason", "相关")
        lines.append(f"{hit['text']}（{reason}，来源：{source}）")
    return lines


def attendee_related_lines(
    attendee: dict[str, Any],
    sources: list[dict[str, Any]],
    context: dict[str, list[str]],
    ledger_rows: list[dict[str, Any]] | None = None,
) -> list[str]:
    ledger = attendee_ledger_context(attendee, ledger_rows or [])
    source_hits = attendee_source_hits(attendee, sources)
    related = unique_lines(ledger["owned"] + hit_lines(source_hits) + ledger["mentioned"], limit=6)
    if related:
        return related
    if attendee.get("is_organizer"):
        return unique_lines(context["goals"] + context["risks"] + ledger["open_route"] + context["decisions"], limit=6)
    return unique_lines(ledger["open_route"] + context["risks"] + context["goals"], limit=6)


def attendee_source_lines(attendee: dict[str, Any], sources: list[dict[str, Any]], *, limit: int = 4) -> str:
    hits = attendee_source_hits(attendee, sources, limit=limit)
    if not hits:
        return source_lines(sources, limit)
    lines = []
    for hit in hits[:limit]:
        label = f"{hit.get('source')}（{hit.get('reason')}）"
        if hit.get("url"):
            lines.append(f"- [{label}]({hit['url']})")
        else:
            lines.append(f"- {label}")
    return "\n".join(lines)


def build_cards(
    cfg: dict[str, Any],
    event: dict[str, Any],
    attendees: list[dict[str, Any]],
    sources: list[dict[str, Any]],
    route: dict[str, Any] | None = None,
    ledger_rows: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    tz = cfg.get("timezone", "Asia/Shanghai")
    title = event.get("summary", "未命名会议")
    start = format_ts(event_start_ts(event), tz)
    end = format_ts(event_end_ts(event), tz)
    context = collect_context(event, sources)
    keywords = top_keywords(f"{title} {event.get('description','')}", limit=6)
    event_link = event.get("app_link", "")

    group_card = f"""**会前背景卡｜{title}**

**时间**：{start} - {end}
**关键词**：{", ".join(keywords) if keywords else "暂无"}

**本次会议最可能要解决的问题**
{bullet(context["goals"], "需要组织者在会议描述中补充目标。", 4)}

**历史决策 / 既有约束**
{bullet(context["decisions"], "未找到明确历史决策。", 4)}

**风险和待确认点**
{bullet(context["risks"], "未找到明确风险。", 4)}

**会前资料**
{source_lines(sources)}
"""
    if event_link:
        group_card += f"\n**日历事件**：{event_link}\n"

    personal_cards: list[dict[str, str]] = []
    for attendee in attendees:
        name = attendee.get("display_name") or attendee.get("user_id")
        role = "组织者" if attendee.get("is_organizer") else "参会人"
        ledger = attendee_ledger_context(attendee, ledger_rows or [])
        direct_source_hits = attendee_source_hits(attendee, sources)
        related = attendee_related_lines(attendee, sources, context, ledger_rows)
        if attendee.get("is_organizer"):
            focus_title = "你需要推动的确认"
            focus = unique_lines(context["goals"] + ledger["open_route"] + context["risks"] + context["decisions"], limit=5)
        else:
            focus_title = "你需要提前准备"
            direct_focus = unique_lines(ledger["owned"] + hit_lines(direct_source_hits) + ledger["mentioned"], limit=5)
            focus = unique_lines(direct_focus + ([] if direct_focus else context["goals"]) + context["risks"], limit=5)
        owner_note = ledger["owned"] or hit_lines(direct_source_hits, limit=3)
        markdown = f"""**个人会前卡｜{title}**

**对象**：{name}（{role}）
**时间**：{start} - {end}

**与你相关的责任线索**
{bullet(owner_note, "暂未在 route 台账或会前资料中找到明确指向你的责任项。", 5)}

**{focus_title}**
{bullet(focus, "暂无与你直接相关的待办，建议先阅读公共资料。", 5)}

**与你最相关的资料线索**
{bullet(related, "未在资料中直接提到你，将按会议主题提供通用背景。", 4)}

**优先阅读**
{attendee_source_lines(attendee, sources, limit=4)}
"""
        personal_cards.append(
            {
                "user_id": attendee.get("user_id", ""),
                "display_name": name,
                "role": role,
                "markdown": markdown,
                "personalization": {
                    "ledger_owned": len(ledger["owned"]),
                    "ledger_mentioned": len(ledger["mentioned"]),
                    "source_hits": len(direct_source_hits),
                    "is_fallback": not bool(ledger["owned"] or ledger["mentioned"] or direct_source_hits),
                },
            }
        )

    return {
        "event": {
            "event_id": event.get("event_id"),
            "summary": title,
            "start_time": event.get("start_time"),
            "end_time": event.get("end_time"),
        },
        "route": {"id": route.get("id"), "name": route.get("name")} if route else None,
        "sources": [
            {k: v for k, v in src.items() if k != "content"}
            for src in sources
        ],
        "group_card": group_card,
        "personal_cards": personal_cards,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Build Feishu meeting prebrief cards from an event JSON file.")
    add_common_args(parser)
    parser.add_argument("--event-json", required=True, help="Path to event JSON")
    parser.add_argument("--attendees-json", required=True, help="Path to attendee JSON")
    parser.add_argument("--route-id", help="Route id to scope knowledge search")
    args = parser.parse_args()

    cfg = load_config(args.config)
    event = json.loads(Path(args.event_json).read_text(encoding="utf-8"))
    attendees = json.loads(Path(args.attendees_json).read_text(encoding="utf-8"))
    route = None
    if args.route_id:
        route = next((item for item in cfg.get("routes", []) if item.get("id") == args.route_id), None)
    if not route:
        resolution = resolve_route(cfg, event, attendees)
        route = resolution.get("route")
    sources = discover_sources(cfg, event, route=route)
    ledger_rows = route_ledger_rows(cfg, route)
    cards = build_cards(cfg, event, attendees, sources, route=route, ledger_rows=ledger_rows)
    print_json(cards)


if __name__ == "__main__":
    main()
