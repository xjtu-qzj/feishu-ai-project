#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from common import (
    add_common_args,
    event_end_ts,
    event_start_ts,
    fetch_doc,
    format_ts,
    iso_now,
    lark_args,
    load_config,
    load_state,
    now_in_tz,
    print_json,
    route_by_id,
    route_delivery,
    run_cmd,
    save_state,
    send_markdown,
    update_doc,
    write_ledger_records_for_route,
)
from process_minutes import extract_items
from sync_meeting_jobs import sync_post_jobs
from workspace_manager import create_wiki_page, ensure_meeting_workspace, ensure_route_iwiki


def local_text(path_text: str | None) -> tuple[str, str]:
    if not path_text:
        return "", ""
    path = Path(path_text).expanduser()
    return path.read_text(encoding="utf-8"), str(path)


def notes_artifact_text(output_dir: Path) -> str:
    chunks: list[str] = []
    for path in sorted(output_dir.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in {".md", ".txt", ".json"}:
            continue
        try:
            chunks.append(path.read_text(encoding="utf-8")[:30000])
        except UnicodeDecodeError:
            continue
    return "\n\n".join(chunks)


def collect_meeting_note_tokens(payload: Any) -> list[str]:
    tokens: list[str] = []

    def visit(value: Any) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                if key in {"meeting_notes", "meeting_note_tokens", "note_tokens"}:
                    visit(item)
                elif key in {"meeting_note", "note_token", "document_id", "doc_token"} and isinstance(item, str):
                    tokens.append(item)
                else:
                    visit(item)
        elif isinstance(value, list):
            for item in value:
                visit(item)
        elif isinstance(value, str) and value:
            # Feishu meeting note document tokens are mixed-case doc tokens; vc minute tokens are lowercase.
            if any(ch.isupper() for ch in value) and len(value) >= 16:
                tokens.append(value)

    visit(payload)
    return list(dict.fromkeys(tokens))


def useful_minutes_text(text: str) -> bool:
    stripped = text.strip()
    if not stripped:
        return False
    lines = [line.strip() for line in stripped.splitlines() if line.strip()]
    if len(lines) <= 1 and len(stripped) < 80:
        return False
    return True


def fetch_note_documents(cfg: dict[str, Any], tokens: list[str]) -> tuple[str, list[dict[str, Any]]]:
    chunks: list[str] = []
    attempts: list[dict[str, Any]] = []
    for token in tokens:
        try:
            doc = fetch_doc(cfg, token, max_chars=50000)
            content = doc.get("content", "")
            attempts.append({"token": token, "title": doc.get("title", ""), "text_chars": len(content)})
            if useful_minutes_text(content):
                chunks.append(content)
        except Exception as exc:
            attempts.append({"token": token, "error": str(exc)})
    return "\n\n".join(chunks), attempts


def discover_feishu_minutes(cfg: dict[str, Any], meeting_key: str, event: dict[str, Any]) -> dict[str, Any]:
    event_id = event.get("event_id", "")
    title = event.get("summary", "")
    attempts: list[dict[str, Any]] = []

    if event_id:
        try:
            with tempfile.TemporaryDirectory(prefix="lark-meeting-copilot-notes-", dir=".") as tmp:
                output_dir = Path(tmp)
                payload = run_cmd(
                    [
                        *lark_args(cfg, "vc", "+notes"),
                        "--as",
                        "user",
                        "--calendar-event-ids",
                        event_id,
                        "--output-dir",
                        output_dir.name,
                        "--overwrite",
                        "--format",
                        "json",
                    ]
                )
                text = notes_artifact_text(output_dir)
            note_tokens = collect_meeting_note_tokens(payload)
            fetched_text, fetch_attempts = fetch_note_documents(cfg, note_tokens)
            if fetched_text:
                text = "\n\n".join(item for item in [text, fetched_text] if item.strip())
            attempts.append(
                {
                    "method": "vc_notes",
                    "payload": payload,
                    "text_chars": len(text),
                    "meeting_note_tokens": note_tokens,
                    "fetch_note_documents": fetch_attempts,
                }
            )
            if useful_minutes_text(text):
                return {"status": "found", "source": f"vc_notes:{event_id}", "text": text, "attempts": attempts}
        except Exception as exc:
            attempts.append({"method": "vc_notes", "error": str(exc)})

    try:
        payload = run_cmd(
            [
                *lark_args(cfg, "minutes", "+search"),
                "--as",
                "user",
                "--query",
                title[:50],
                "--start",
                format_ts(event_start_ts(event), cfg.get("timezone", "Asia/Shanghai")).split(" ")[0],
                "--end",
                format_ts(event_end_ts(event), cfg.get("timezone", "Asia/Shanghai")).split(" ")[0],
                "--format",
                "json",
            ]
        )
        attempts.append({"method": "minutes_search", "payload": payload})
    except Exception as exc:
        attempts.append({"method": "minutes_search", "error": str(exc)})
    return {"status": "not_found", "source": "", "text": "", "attempts": attempts}


def synthetic_owner_labels(entry: dict[str, Any]) -> tuple[str, str]:
    labels: list[str] = []
    for item in entry.get("attendees", []):
        if item.get("type") != "user":
            continue
        label = item.get("display_name") or item.get("name") or ""
        if label and not label.startswith("ou_") and label not in labels:
            labels.append(label)
    labels.extend(["参会人A", "参会人B"])
    return labels[0], labels[1]


def synthetic_minutes(entry: dict[str, Any]) -> str:
    event = entry.get("event", {})
    materials = entry.get("materials", [])
    material_lines = "\n".join(f"- {item.get('title') or item.get('url') or item.get('path')}" for item in materials) or "- 无"
    owner_a, owner_b = synthetic_owner_labels(entry)
    return f"""# {event.get('summary', '会议')} 模拟会后纪要

## 决策
- 确认本次会议助手流程以 iWiki 知识库为唯一知识沉淀入口。
- 确认会前资料、会前包、会后总结和 Action Items 均归档到同一 route 知识库。

## 风险
- 如果飞书会议未开启妙记或当前账号无权限，自动纪要发现会失败，需要用户补充纪要或录音。
- 外部租户 Wiki 链接无法直接移动到当前租户知识库，只能生成索引与摘要入口。

## Action Items
- 负责人: {owner_a} 需要检查 iWiki 会议包结构和群分发内容，截止 5月1日。
- 负责人: {owner_b} 需要确认个人会前卡和会后总结是否可读，截止 5月1日。

## 会前资料
{material_lines}
"""


def simulation_allowed(cfg: dict[str, Any], *, dry_run: bool) -> bool:
    if dry_run:
        return True
    testing = cfg.get("testing", {})
    return bool(testing.get("allow_simulated_minutes")) or os.environ.get("OPENCLAW_MEETING_COPILOT_ALLOW_SIMULATE") == "1"


def minutes_wait_state(cfg: dict[str, Any], entry: dict[str, Any], discovery: dict[str, Any] | None) -> dict[str, Any]:
    tz_name = cfg.get("timezone", "Asia/Shanghai")
    now = now_in_tz(tz_name)
    now_ts = int(now.timestamp())
    event = entry.get("event", {})
    end_ts = event_end_ts(event)
    retry_minutes = int(cfg.get("post_meeting_retry_minutes", 5))
    max_wait_minutes = int(cfg.get("post_meeting_max_wait_minutes", 20))
    retry_at = now + timedelta(minutes=retry_minutes)
    if now_ts < end_ts:
        delay = int(entry.get("post_meeting_delay_minutes", 5))
        retry_at = datetime.fromtimestamp(end_ts + delay * 60, now.tzinfo)
    if now_ts <= end_ts + max_wait_minutes * 60:
        return {
            "status": "waiting_for_minutes",
            "discovery": discovery,
            "message": "智能纪要尚未生成或当前账号暂不可访问，已安排自动重试。",
            "next_retry_at": retry_at.isoformat(timespec="seconds"),
            "retry_minutes": retry_minutes,
            "max_wait_minutes": max_wait_minutes,
        }
    return {
        "status": "needs_minutes",
        "discovery": discovery,
        "message": "超过自动等待窗口后仍未发现可访问的飞书妙记或会议记录，需要用户补充纪要、录音或链接。",
        "max_wait_minutes": max_wait_minutes,
    }


def summary_markdown(cfg: dict[str, Any], entry: dict[str, Any], extracted: dict[str, Any], source: str) -> str:
    event = entry.get("event", {})
    decisions = "\n".join(f"- {item}" for item in extracted.get("decisions", [])) or "- 暂无明确决策。"
    risks = "\n".join(f"- {item}" for item in extracted.get("risks", [])) or "- 暂无明确风险。"
    actions = "\n".join(
        f"- {item.get('title')}（Owner: {item.get('owner') or '待确认'}；Due: {item.get('due') or '待确认'}）"
        for item in extracted.get("action_items", [])
    ) or "- 暂无行动项。"
    return f"""## 会议
{event.get('summary', '未命名会议')}

## 纪要来源
{source}

## 决策
{decisions}

## 风险
{risks}

## 待确认 Action Items
{actions}
"""


def build_ledger_records(
    entry: dict[str, Any],
    extracted: dict[str, Any],
    *,
    route_id: str,
    meeting_key: str,
    source: str,
    workspace: dict[str, Any],
) -> list[dict[str, Any]]:
    event = entry.get("event", {})
    source_path = workspace.get("summary_doc_url") or workspace.get("minutes_doc_url") or source
    scenario_id = f"{route_id}:{meeting_key}"
    rows: list[dict[str, Any]] = []
    def useful_title(value: str) -> bool:
        text = (value or "").strip()
        return bool(text) and not text.startswith("#") and not text.startswith("http://") and not text.startswith("https://")

    for decision in extracted.get("decisions", []):
        if not useful_title(decision):
            continue
        rows.append(
            {
                "scenario_id": scenario_id,
                "route_id": route_id,
                "meeting_key": meeting_key,
                "record_type": "decision",
                "title": decision,
                "status": "done",
                "priority": "P1",
                "source_path": source_path,
                "source_url": source_path,
                "source_meeting": event.get("summary", ""),
                "meeting_title": event.get("summary", ""),
                "project": route_id,
                "project_id": route_id,
            }
        )
    for risk in extracted.get("risks", []):
        if not useful_title(risk):
            continue
        rows.append(
            {
                "scenario_id": scenario_id,
                "route_id": route_id,
                "meeting_key": meeting_key,
                "record_type": "decision",
                "title": f"风险：{risk}",
                "status": "open",
                "priority": "P1",
                "source_path": source_path,
                "source_url": source_path,
                "source_meeting": event.get("summary", ""),
                "meeting_title": event.get("summary", ""),
                "project": route_id,
                "project_id": route_id,
            }
        )
    for item in extracted.get("action_items", []):
        if not useful_title(item.get("title", "")):
            continue
        rows.append(
            {
                "scenario_id": scenario_id,
                "route_id": route_id,
                "meeting_key": meeting_key,
                "record_type": "action",
                "title": item.get("title", ""),
                "owner": item.get("owner", ""),
                "original_owner": item.get("owner", ""),
                "due_date": item.get("due", ""),
                "status": "open",
                "priority": "P1",
                "source_path": source_path,
                "source_url": source_path,
                "source_meeting": event.get("summary", ""),
                "meeting_title": event.get("summary", ""),
                "project": route_id,
                "project_id": route_id,
            }
        )
    return rows


def append_ledger_section(summary: str, ledger_result: dict[str, Any], workspace: dict[str, Any]) -> str:
    ledger_line = (
        f"已写入 Base 台账：{ledger_result.get('rows', 0)} 条"
        if ledger_result.get("ok")
        else f"Base 台账未写入：{ledger_result.get('reason', 'unknown')}"
    )
    return f"""{summary}

## 台账与分发
- 同步状态：{ledger_line}
- Wiki 台账索引：{workspace.get("route_ledger_url") or "未创建"}
- Base 台账：{workspace.get("base_ledger_url") or "未配置"}
"""


def run_job(
    cfg: dict[str, Any],
    meeting_key: str,
    *,
    minutes_url: str = "",
    minutes_file: str = "",
    simulate: bool = False,
    dry_run: bool = False,
    force: bool = False,
) -> dict[str, Any]:
    state = load_state(cfg)
    entry = state.get("meetings", {}).get(meeting_key)
    if not entry:
        return {"ok": False, "reason": "meeting key not found", "meeting_key": meeting_key}
    route = route_by_id(cfg, entry.get("route_id"))
    if not route:
        return {"ok": False, "reason": "route not found", "route_id": entry.get("route_id")}
    if simulate and not simulation_allowed(cfg, dry_run=dry_run):
        return {
            "ok": False,
            "reason": "simulated_minutes_disabled",
            "message": "模拟会后纪要只允许在 --dry-run、config.testing.allow_simulated_minutes=true 或 OPENCLAW_MEETING_COPILOT_ALLOW_SIMULATE=1 下使用。",
            "meeting_key": meeting_key,
        }
    existing_post = entry.get("post_meeting", {})
    requested_source = minutes_url or minutes_file or ("simulated_minutes" if simulate else "")
    if existing_post.get("status") == "processing" and not force:
        return {
            "ok": True,
            "skipped": True,
            "reason": "post meeting already processing",
            "meeting_key": meeting_key,
        }
    if existing_post.get("status") == "distributed" and existing_post.get("ledger", {}).get("ok") and not force:
        return {"ok": True, "skipped": True, "reason": "post meeting already distributed with ledger", "meeting_key": meeting_key}
    if (
        existing_post.get("status") == "distributed"
        and existing_post.get("ledger", {}).get("ok")
        and force
        and requested_source
        and existing_post.get("source") == requested_source
    ):
        return {
            "ok": True,
            "skipped": True,
            "reason": "post meeting already distributed for the same source",
            "meeting_key": meeting_key,
            "source": requested_source,
        }

    if existing_post.get("status") != "distributed" and not dry_run:
        entry["post_meeting"] = {
            "status": "processing",
            "source_hint": requested_source or "auto_discovery",
            "started_at": iso_now(cfg.get("timezone", "Asia/Shanghai")),
            "previous_status": existing_post.get("status", ""),
        }
        save_state(cfg, state)

    source = ""
    text = ""
    if minutes_url:
        doc = fetch_doc(cfg, minutes_url, max_chars=50000)
        text, source = doc.get("content", ""), minutes_url
    if not text:
        text, source = local_text(minutes_file)
    discovery = None
    if not text and not (simulate and dry_run):
        discovery = discover_feishu_minutes(cfg, meeting_key, entry.get("event", {}))
        text, source = discovery.get("text", ""), discovery.get("source", "")
    if not text and simulate:
        text, source = synthetic_minutes(entry), "simulated_minutes"
    if not text:
        state = load_state(cfg)
        entry = state.get("meetings", {}).get(meeting_key, entry)
        entry["post_meeting"] = minutes_wait_state(cfg, entry, discovery)
        if entry["post_meeting"]["status"] == "waiting_for_minutes":
            entry["post_at"] = entry["post_meeting"]["next_retry_at"]
        if not dry_run:
            save_state(cfg, state)
            if entry["post_meeting"]["status"] == "waiting_for_minutes":
                try:
                    entry["post_meeting"]["cron_retry"] = sync_post_jobs(cfg, meeting_key=meeting_key, dry_run=False)
                    state = load_state(cfg)
                    state.get("meetings", {}).get(meeting_key, {}).setdefault("post_meeting", {}).update(
                        {"cron_retry": entry["post_meeting"]["cron_retry"]}
                    )
                    save_state(cfg, state)
                except Exception as exc:
                    entry["post_meeting"]["cron_retry"] = {"ok": False, "warning": str(exc)}
        reason = "minutes pending" if entry["post_meeting"]["status"] == "waiting_for_minutes" else "minutes unavailable"
        return {"ok": False, "reason": reason, "post_meeting": entry["post_meeting"], "discovery": discovery}

    if existing_post.get("status") == "distributed" and not dry_run:
        entry["post_meeting"] = {
            "status": "processing",
            "source_hint": source,
            "started_at": iso_now(cfg.get("timezone", "Asia/Shanghai")),
            "previous_status": "distributed",
        }
        save_state(cfg, state)

    workspace_result = ensure_meeting_workspace(
        cfg,
        route=route,
        meeting_key=meeting_key,
        title=entry.get("event", {}).get("summary", "未命名会议"),
        start_ts=event_start_ts(entry.get("event", {})),
        goal=entry.get("goal", ""),
        materials=entry.get("materials", []),
        dry_run=dry_run,
    )
    workspace = workspace_result.get("workspace", {})
    extracted = extract_items(text)
    summary = summary_markdown(cfg, entry, extracted, source)

    created: dict[str, Any] = {}
    space_id = workspace.get("knowledge_archive", {}).get("space_id")
    parent = workspace.get("wiki_meeting_node_token")
    if space_id and parent and not workspace.get("minutes_doc_token"):
        page = create_wiki_page(
            cfg,
            route,
            space_id=space_id,
            parent_node_token=parent,
            title=f"{entry.get('event', {}).get('summary', '会议')} - 会后纪要",
            markdown=text,
            dry_run=dry_run,
        )
        workspace["minutes_doc_url"] = page.get("url", "")
        workspace["minutes_doc_token"] = page.get("doc_token", "")
        workspace["minutes_node_token"] = page.get("node_token", "")
        created["minutes"] = page
    elif workspace.get("minutes_doc_token"):
        update_doc(
            cfg,
            doc=workspace["minutes_doc_token"],
            markdown=text,
            mode="overwrite",
            new_title=f"{entry.get('event', {}).get('summary', '会议')} - 会后纪要",
            dry_run=dry_run,
        )
    if space_id and parent and not workspace.get("summary_doc_token"):
        page = create_wiki_page(
            cfg,
            route,
            space_id=space_id,
            parent_node_token=parent,
            title=f"{entry.get('event', {}).get('summary', '会议')} - 会后总结",
            markdown=summary,
            dry_run=dry_run,
        )
        workspace["summary_doc_url"] = page.get("url", "")
        workspace["summary_doc_token"] = page.get("doc_token", "")
        workspace["summary_node_token"] = page.get("node_token", "")
        created["summary"] = page
    elif workspace.get("summary_doc_token"):
        update_doc(
            cfg,
            doc=workspace["summary_doc_token"],
            markdown=summary,
            mode="overwrite",
            new_title=f"{entry.get('event', {}).get('summary', '会议')} - 会后总结",
            dry_run=dry_run,
        )
    if workspace.get("decisions_doc_token"):
        update_doc(
            cfg,
            doc=workspace["decisions_doc_token"],
            markdown=summary,
            mode="overwrite",
            new_title=f"{entry.get('event', {}).get('summary', '会议')} - 决策与 Action Items",
            dry_run=dry_run,
        )

    ledger_rows = build_ledger_records(
        entry,
        extracted,
        route_id=route.get("id", ""),
        meeting_key=meeting_key,
        source=source,
        workspace=workspace,
    )
    ledger_result = write_ledger_records_for_route(cfg, ledger_rows, route=route, dry_run=dry_run)
    summary_with_ledger = append_ledger_section(summary, ledger_result, workspace)
    if workspace.get("summary_doc_token"):
        update_doc(
            cfg,
            doc=workspace["summary_doc_token"],
            markdown=summary_with_ledger,
            mode="overwrite",
            new_title=f"{entry.get('event', {}).get('summary', '会议')} - 会后总结",
            dry_run=dry_run,
        )
    if workspace.get("decisions_doc_token"):
        update_doc(
            cfg,
            doc=workspace["decisions_doc_token"],
            markdown=summary_with_ledger,
            mode="overwrite",
            new_title=f"{entry.get('event', {}).get('summary', '会议')} - 决策与 Action Items",
            dry_run=dry_run,
        )

    delivery = route_delivery(cfg, route)
    group_result = None
    if delivery.get("send_group_card", True) and delivery.get("group_chat_id"):
        ledger_line = (
            f"已写入 Base 台账：{ledger_result.get('rows', 0)} 条"
            if ledger_result.get("ok")
            else f"Base 台账未写入：{ledger_result.get('reason', 'unknown')}"
        )
        group_text = f"**会后总结｜{entry.get('event', {}).get('summary', '会议')}**\n\n{summary}\n\n**台账同步**：{ledger_line}\n\n**台账索引**：{workspace.get('route_ledger_url') or '未创建'}\n\n**完整总结**：{workspace.get('summary_doc_url') or workspace.get('summary_doc_token')}"
        group_result = send_markdown(cfg, group_text, chat_id=delivery["group_chat_id"], dry_run=dry_run)

    post_meeting = {
        "status": "distributed",
        "source": source,
        "discovery": discovery,
        "extracted": extracted,
        "ledger_rows": len(ledger_rows),
        "ledger": ledger_result,
        "workspace": workspace,
        "group_result": group_result,
    }
    entry["workspace"] = workspace
    entry["post_meeting"] = post_meeting
    state.setdefault("route_memory_sync", {})[meeting_key] = {
        "route_id": route.get("id", ""),
        "source": source,
        "decisions": len(extracted.get("decisions", [])),
        "risks": len(extracted.get("risks", [])),
        "action_items": len(extracted.get("action_items", [])),
        "summary_doc_url": workspace.get("summary_doc_url", ""),
    }
    if not dry_run:
        save_state(cfg, state)
        try:
            ensure_route_iwiki(cfg, route, dry_run=False)
        except Exception as exc:
            post_meeting["route_index_update"] = {"ok": False, "warning": str(exc)}
        try:
            post_meeting["cron_cleanup"] = sync_post_jobs(cfg, meeting_key=meeting_key, dry_run=False)
        except Exception as exc:
            post_meeting["cron_cleanup"] = {"ok": False, "warning": str(exc)}
    return {"ok": True, "meeting_key": meeting_key, "route_id": route.get("id"), "created": created, "post_meeting": post_meeting}


def main() -> None:
    parser = argparse.ArgumentParser(description="Auto-discover or process post-meeting minutes, archive summaries to iWiki, and distribute the result.")
    add_common_args(parser)
    parser.add_argument("--meeting-key", required=True)
    parser.add_argument("--minutes-url", default="")
    parser.add_argument("--minutes-file", default="")
    parser.add_argument("--simulate", action="store_true", help="Testing-only: generate deterministic simulated minutes when explicitly allowed.")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    cfg = load_config(args.config)
    print_json(
        run_job(
            cfg,
            args.meeting_key,
            minutes_url=args.minutes_url,
            minutes_file=args.minutes_file,
            simulate=args.simulate,
            dry_run=args.dry_run,
            force=args.force,
        )
    )


if __name__ == "__main__":
    main()
