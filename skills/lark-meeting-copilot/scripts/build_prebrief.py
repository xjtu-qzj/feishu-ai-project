#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

from common import (
    add_common_args,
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
    top_keywords,
)


SIGNAL_WORDS = {
    "goal": ["目标", "范围", "本期包含", "待评审", "问题", "议程"],
    "decision": ["决定", "确认", "结论", "允许", "不包含", "必须", "通过"],
    "risk": ["风险", "阻断", "回滚", "失败", "异常", "争议", "超过", "兜底"],
    "action": ["待办", "行动", "Action", "Owner", "负责人", "需要", "截止"],
}


def discover_sources(cfg: dict[str, Any], event: dict[str, Any]) -> list[dict[str, Any]]:
    description = event.get("description", "")
    links = extract_feishu_links(description)
    sources: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    max_doc_chars = cfg.get("knowledge", {}).get("max_doc_chars", 6000)

    for link in links:
        url = link["url"]
        if url in seen_urls:
            continue
        seen_urls.add(url)
        item = dict(link)
        if link.get("kind") in {"docx", "docs", "doc", "wiki"}:
            try:
                doc = fetch_doc(cfg, url, max_chars=max_doc_chars)
                item.update({"title": doc["title"], "content": doc["content"], "fetch_ok": True})
            except Exception as exc:
                item.update({"title": url, "content": "", "fetch_ok": False, "error": str(exc)})
        else:
            item.update({"title": url, "content": "", "fetch_ok": False})
        sources.append(item)

    knowledge = cfg.get("knowledge", {})
    if knowledge.get("search_enabled", True):
        query = " ".join(top_keywords(f"{event.get('summary','')} {clean_text(description)}", limit=6))
        for found in docs_search(cfg, query, int(knowledge.get("max_search_results", 5) or 0)):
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
        origin = "日历描述" if src.get("source") == "event_description" else "知识库搜索"
        if url:
            lines.append(f"- [{title}]({url})（{origin}）")
        else:
            lines.append(f"- {title}（{origin}）")
    return "\n".join(lines)


def attendee_related_lines(attendee: dict[str, Any], sources: list[dict[str, Any]], context: dict[str, list[str]]) -> list[str]:
    name = attendee.get("display_name", "")
    related: list[str] = []
    if name:
        for src in sources:
            for line in clean_text(src.get("content", "")).splitlines():
                if name in line and len(line) >= 6:
                    related.append(line[:180])
                if len(related) >= 4:
                    return related
    if attendee.get("is_organizer"):
        return (context["goals"] + context["risks"] + context["decisions"])[:4]
    return (context["actions"] + context["risks"] + context["goals"])[:4]


def build_cards(cfg: dict[str, Any], event: dict[str, Any], attendees: list[dict[str, Any]], sources: list[dict[str, Any]]) -> dict[str, Any]:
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
        related = attendee_related_lines(attendee, sources, context)
        if attendee.get("is_organizer"):
            focus_title = "你需要推动的确认"
            focus = context["goals"] + context["risks"] + context["decisions"]
        else:
            focus_title = "你需要提前准备"
            focus = related + context["actions"] + context["risks"]
        markdown = f"""**个人会前卡｜{title}**

**对象**：{name}（{role}）
**时间**：{start} - {end}

**{focus_title}**
{bullet(focus, "暂无与你直接相关的待办，建议先阅读公共资料。", 5)}

**与你最相关的资料线索**
{bullet(related, "未在资料中直接提到你，将按会议主题提供通用背景。", 4)}

**来源**
{source_lines(sources, 4)}
"""
        personal_cards.append(
            {
                "user_id": attendee.get("user_id", ""),
                "display_name": name,
                "role": role,
                "markdown": markdown,
            }
        )

    return {
        "event": {
            "event_id": event.get("event_id"),
            "summary": title,
            "start_time": event.get("start_time"),
            "end_time": event.get("end_time"),
        },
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
    parser.add_argument("--out", help="Write cards JSON to this path")
    args = parser.parse_args()

    cfg = load_config(args.config)
    event = json.loads(Path(args.event_json).read_text(encoding="utf-8"))
    attendees = json.loads(Path(args.attendees_json).read_text(encoding="utf-8"))
    sources = discover_sources(cfg, event)
    cards = build_cards(cfg, event, attendees, sources)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(cards, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print_json(cards)


if __name__ == "__main__":
    main()

