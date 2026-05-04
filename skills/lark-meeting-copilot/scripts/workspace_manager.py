#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from common import (
    add_common_args,
    create_doc,
    create_drive_folder,
    create_drive_shortcut,
    create_wiki_node,
    create_wiki_space,
    format_ts,
    fetch_doc,
    list_wiki_spaces,
    list_wiki_nodes,
    load_config,
    load_state,
    move_drive_file,
    move_doc_to_wiki,
    print_json,
    route_by_id,
    route_knowledge,
    save_config,
    save_state,
    update_doc,
)


ROUTE_HOME_TITLE = "00 项目首页"
ROUTE_MEETINGS_TITLE = "01 会议"
ROUTE_MATERIALS_TITLE = "02 资料库"
ROUTE_MEMORY_TITLE = "03 项目记忆与台账"
ROUTE_LEDGER_TITLE = "台账索引"


def doc_url(payload: dict[str, Any]) -> str:
    if payload.get("dry_run"):
        return ""
    data = payload.get("data", {}) if isinstance(payload, dict) else {}
    doc = data.get("document", {}) if isinstance(data, dict) else {}
    return doc.get("url") or data.get("doc_url") or data.get("url") or payload.get("doc_url", "")


def doc_token(payload: dict[str, Any]) -> str:
    if payload.get("dry_run"):
        return ""
    data = payload.get("data", {}) if isinstance(payload, dict) else {}
    doc = data.get("document", {}) if isinstance(data, dict) else {}
    return doc.get("document_id") or data.get("doc_id") or payload.get("doc_id", "")


def first_nested_value(payload: Any, keys: set[str]) -> str:
    if isinstance(payload, dict):
        for key, value in payload.items():
            if key in keys and isinstance(value, str) and value:
                return value
        for value in payload.values():
            found = first_nested_value(value, keys)
            if found:
                return found
    if isinstance(payload, list):
        for value in payload:
            found = first_nested_value(value, keys)
            if found:
                return found
    return ""


def folder_token(payload: dict[str, Any]) -> str:
    if payload.get("dry_run"):
        return ""
    return first_nested_value(payload, {"folder_token", "token", "file_token"})


def folder_url(payload: dict[str, Any]) -> str:
    if payload.get("dry_run"):
        return ""
    return first_nested_value(payload, {"url", "folder_url"})


def wiki_node(payload: dict[str, Any]) -> dict[str, Any]:
    data = payload.get("data", {}) if isinstance(payload, dict) else {}
    node = data.get("node") if isinstance(data, dict) else None
    if isinstance(node, dict):
        return node
    if isinstance(data, dict) and data.get("node_token"):
        return data
    return {}


def wiki_node_url(cfg: dict[str, Any], route: dict[str, Any], node_token: str) -> str:
    if not node_token:
        return ""
    for url in route_knowledge(cfg, route).get("drive_folder_urls", []) or []:
        if "://" in url:
            host = url.split("://", 1)[1].split("/", 1)[0]
            return f"https://{host}/wiki/{node_token}"
    return f"https://www.feishu.cn/wiki/{node_token}"


def tenant_host(cfg: dict[str, Any], route: dict[str, Any]) -> str:
    for url in route_knowledge(cfg, route).get("drive_folder_urls", []) or []:
        if "://" in url:
            return url.split("://", 1)[1].split("/", 1)[0]
    return "www.feishu.cn"


def base_ledger_url(cfg: dict[str, Any], route: dict[str, Any]) -> str:
    ledger = route.get("ledger", {})
    base_token = ledger.get("base_token", "")
    if not base_token:
        return ""
    table_id = ledger.get("table_id", "")
    params = []
    if table_id:
        params.append(f"table={table_id}")
    if ledger.get("view_id"):
        params.append(f"view={ledger['view_id']}")
    suffix = f"?{'&'.join(params)}" if params else ""
    return f"https://{tenant_host(cfg, route)}/base/{base_token}{suffix}"


def node_url_line(cfg: dict[str, Any], route: dict[str, Any], title: str, token: str) -> str:
    if not token:
        return f"- {title}：未创建"
    return f"- [{title}]({wiki_node_url(cfg, route, token)})"


def find_child_node(
    cfg: dict[str, Any],
    *,
    space_id: str,
    parent_node_token: str,
    node_token: str = "",
    titles: list[str] | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    if dry_run:
        return {}
    try:
        nodes = list_wiki_nodes(cfg, space_id=space_id, parent_node_token=parent_node_token, dry_run=False)
    except Exception:
        return {}
    title_set = set(titles or [])
    for node in nodes:
        if node_token and node.get("node_token") == node_token:
            return node
    for node in nodes:
        if node.get("title") in title_set:
            return node
    return {}


def ensure_standard_node(
    cfg: dict[str, Any],
    route: dict[str, Any],
    *,
    space_id: str,
    title: str,
    token_key: str,
    doc_key: str,
    parent_node_token: str = "",
    aliases: list[str] | None = None,
    markdown: str = "",
    dry_run: bool = False,
) -> dict[str, Any]:
    knowledge = route.setdefault("knowledge", {})
    existing = find_child_node(
        cfg,
        space_id=space_id,
        parent_node_token=parent_node_token,
        node_token=knowledge.get(token_key, ""),
        titles=[title, *(aliases or [])],
        dry_run=dry_run,
    )
    payload: dict[str, Any] = {}
    node = existing
    if not node and knowledge.get(token_key):
        node = {"node_token": knowledge.get(token_key, ""), "obj_token": knowledge.get(doc_key, "")}
    if not node:
        payload = create_wiki_node(
            cfg,
            space_id=space_id,
            title=title,
            obj_type="docx",
            node_type="origin",
            parent_node_token=parent_node_token,
            dry_run=dry_run,
        )
        node = wiki_node(payload)
    node_token = node.get("node_token") or knowledge.get(token_key, "")
    obj_token = node.get("obj_token") or knowledge.get(doc_key, "")
    if dry_run:
        node_token = node_token or f"dry_run_node_{safe_folder_name(title)}"
        obj_token = obj_token or f"dry_run_doc_{safe_folder_name(title)}"
    if node_token:
        knowledge[token_key] = node_token
    if obj_token:
        knowledge[doc_key] = obj_token
    if obj_token and markdown:
        update_doc(cfg, doc=obj_token, markdown=markdown, mode="overwrite", new_title=title, dry_run=dry_run)
    return {"node": node, "payload": payload, "node_token": node_token, "doc_token": obj_token, "url": wiki_node_url(cfg, route, node_token)}


def route_recent_sync_lines(cfg: dict[str, Any], route: dict[str, Any], limit: int = 8) -> str:
    state = load_state(cfg)
    rows = [
        (meeting_key, item)
        for meeting_key, item in state.get("route_memory_sync", {}).items()
        if item.get("route_id") == route.get("id")
    ]
    if not rows:
        return "- 暂无会后同步记录。"
    lines = []
    for meeting_key, item in rows[-limit:]:
        summary = item.get("summary_doc_url") or "未记录"
        lines.append(
            f"- `{meeting_key}`：决策 {item.get('decisions', 0)}，风险 {item.get('risks', 0)}，行动项 {item.get('action_items', 0)}；[总结]({summary})"
        )
    return "\n".join(lines)


def route_home_markdown(cfg: dict[str, Any], route: dict[str, Any]) -> str:
    knowledge = route.setdefault("knowledge", {})
    ledger_url = base_ledger_url(cfg, route) or "未配置"
    group = route.get("delivery", {}).get("group_chat_id", "") or "未绑定"
    return f"""## Route
- 名称：{route.get("name")}
- ID：`{route.get("id")}`
- 项目群：`{group}`

## 知识库结构
{node_url_line(cfg, route, "会议", knowledge.get("wiki_meetings_node_token") or knowledge.get("wiki_parent_node_token", ""))}
{node_url_line(cfg, route, "资料库", knowledge.get("wiki_materials_node_token", ""))}
{node_url_line(cfg, route, "项目记忆与台账", knowledge.get("wiki_memory_node_token", ""))}
{node_url_line(cfg, route, "台账索引", knowledge.get("wiki_ledger_node_token", ""))}

## Base 台账
{ledger_url}

## 使用规则
- 同一个长期主题维护同一个 route 和同一个 Wiki 知识库。
- 每次会议只在 `会议` 目录下新增一个会议节点。
- 会前资料、会前包、会后纪要、会后总结和待确认行动项都归档在本知识库内。
- Base 台账保存跨会议的决策、风险和 Action Items；Wiki 台账索引提供可见入口。
"""


def route_ledger_markdown(cfg: dict[str, Any], route: dict[str, Any]) -> str:
    ledger_url = base_ledger_url(cfg, route)
    ledger = route.get("ledger", {})
    return f"""## Base 台账入口
{ledger_url or "未配置 Base 台账。"}

## 绑定信息
- Base token：`{ledger.get("base_token", "") or "未配置"}`
- Table ID：`{ledger.get("table_id", "") or "未配置"}`

## 最近会后沉淀
{route_recent_sync_lines(cfg, route)}

## 说明
- 会议结束后，决策、风险和 Action Items 会先写入本会议的 Wiki 页面。
- 待确认 Action Items 会同步到 Base 台账；创建飞书任务前必须再次获得用户确认。
- 第二期同主题会议会优先召回这个 route 下未关闭事项和最近会议沉淀。
"""


def ensure_route_iwiki(cfg: dict[str, Any], route: dict[str, Any], *, dry_run: bool = False) -> dict[str, Any]:
    knowledge = route.setdefault("knowledge", {})
    knowledge.setdefault("mode", "iwiki")
    space_id = (knowledge.get("wiki_space_ids") or [""])[0]
    created: dict[str, Any] = {}
    desired_name = knowledge.get("wiki_space_name") or f"{route.get('name') or route.get('id')} 知识库"

    if not space_id:
        spaces_payload = list_wiki_spaces(cfg, dry_run=dry_run)
        created["space_lookup"] = spaces_payload
        spaces = spaces_payload.get("data", {}).get("items", []) if isinstance(spaces_payload, dict) else []
        match = next((item for item in spaces if item.get("name") == desired_name), None)
        if match:
            space_id = match.get("space_id", "")
        else:
            payload = create_wiki_space(
                cfg,
                name=desired_name,
                description=f"由 OpenClaw 会议助手为 route {route.get('id')} 自动维护。",
                dry_run=dry_run,
            )
            created["space_create"] = payload
            space_id = first_nested_value(payload, {"space_id"})
        if dry_run and not space_id:
            space_id = "dry_run_iwiki_space"
        if space_id:
            knowledge["wiki_space_ids"] = [space_id]
            knowledge["wiki_space_name"] = desired_name

    if space_id:
        created["home_node"] = ensure_standard_node(
            cfg,
            route,
            space_id=space_id,
            title=ROUTE_HOME_TITLE,
            token_key="wiki_home_node_token",
            doc_key="wiki_home_doc_token",
            dry_run=dry_run,
        )
        if knowledge.get("wiki_parent_node_token") and not knowledge.get("wiki_meetings_node_token"):
            knowledge["wiki_meetings_node_token"] = knowledge["wiki_parent_node_token"]
        created["meetings_node"] = ensure_standard_node(
            cfg,
            route,
            space_id=space_id,
            title=ROUTE_MEETINGS_TITLE,
            token_key="wiki_meetings_node_token",
            doc_key="wiki_meetings_doc_token",
            aliases=["会议"],
            markdown="本目录按会议日期保存同一 route 下的每一期会议工作区。\n",
            dry_run=dry_run,
        )
        parent_node = created["meetings_node"].get("node_token", "")
        if parent_node:
            knowledge["wiki_parent_node_token"] = parent_node
        created["materials_node"] = ensure_standard_node(
            cfg,
            route,
            space_id=space_id,
            title=ROUTE_MATERIALS_TITLE,
            token_key="wiki_materials_node_token",
            doc_key="wiki_materials_doc_token",
            markdown="本目录用于沉淀跨会议复用资料。单次会议资料入口仍保存在对应会议节点下。\n",
            dry_run=dry_run,
        )
        created["memory_node"] = ensure_standard_node(
            cfg,
            route,
            space_id=space_id,
            title=ROUTE_MEMORY_TITLE,
            token_key="wiki_memory_node_token",
            doc_key="wiki_memory_doc_token",
            aliases=["项目记忆与会后沉淀"],
            markdown="本目录保存跨会议决策、风险、行动项和台账入口。\n",
            dry_run=dry_run,
        )
        created["ledger_node"] = ensure_standard_node(
            cfg,
            route,
            space_id=space_id,
            title=ROUTE_LEDGER_TITLE,
            token_key="wiki_ledger_node_token",
            doc_key="wiki_ledger_doc_token",
            parent_node_token=knowledge.get("wiki_memory_node_token", ""),
            markdown=route_ledger_markdown(cfg, route),
            dry_run=dry_run,
        )
        if knowledge.get("wiki_home_doc_token"):
            update_doc(
                cfg,
                doc=knowledge["wiki_home_doc_token"],
                markdown=route_home_markdown(cfg, route),
                mode="overwrite",
                new_title=ROUTE_HOME_TITLE,
                dry_run=dry_run,
            )

    if created and not dry_run:
        save_config(cfg)
    return {
        "space_id": space_id,
        "parent_node_token": knowledge.get("wiki_parent_node_token", ""),
        "home_node_token": knowledge.get("wiki_home_node_token", ""),
        "meetings_node_token": knowledge.get("wiki_meetings_node_token", ""),
        "materials_node_token": knowledge.get("wiki_materials_node_token", ""),
        "memory_node_token": knowledge.get("wiki_memory_node_token", ""),
        "ledger_node_token": knowledge.get("wiki_ledger_node_token", ""),
        "home_url": wiki_node_url(cfg, route, knowledge.get("wiki_home_node_token", "")),
        "meetings_url": wiki_node_url(cfg, route, knowledge.get("wiki_meetings_node_token", "")),
        "materials_url": wiki_node_url(cfg, route, knowledge.get("wiki_materials_node_token", "")),
        "memory_url": wiki_node_url(cfg, route, knowledge.get("wiki_memory_node_token", "")),
        "ledger_url": wiki_node_url(cfg, route, knowledge.get("wiki_ledger_node_token", "")),
        "base_ledger_url": base_ledger_url(cfg, route),
        "space_name": desired_name,
        "created": created,
    }


def create_wiki_page(
    cfg: dict[str, Any],
    route: dict[str, Any],
    *,
    space_id: str,
    parent_node_token: str,
    title: str,
    markdown: str,
    dry_run: bool = False,
) -> dict[str, Any]:
    payload = create_wiki_node(
        cfg,
        space_id=space_id,
        title=title,
        obj_type="docx",
        node_type="origin",
        parent_node_token=parent_node_token,
        dry_run=dry_run,
    )
    node = wiki_node(payload)
    obj_token = node.get("obj_token", "")
    if dry_run and not obj_token:
        obj_token = f"dry_run_doc_{safe_folder_name(title)}"
    if obj_token:
        update_doc(cfg, doc=obj_token, markdown=markdown, mode="overwrite", new_title=title, dry_run=dry_run)
    node_token = node.get("node_token", "")
    if dry_run and not node_token:
        node_token = f"dry_run_node_{safe_folder_name(title)}"
    return {
        "payload": payload,
        "node": node,
        "node_token": node_token,
        "doc_token": obj_token,
        "url": wiki_node_url(cfg, route, node_token),
    }


def workspace_target(cfg: dict[str, Any], route: dict[str, Any]) -> dict[str, str]:
    knowledge = route_knowledge(cfg, route)
    folder_tokens = [item for item in knowledge.get("drive_folder_tokens", []) if item]
    wiki_nodes = [knowledge.get("wiki_parent_node_token", "")]
    wiki_spaces = [item for item in knowledge.get("wiki_space_ids", []) if item]
    if wiki_nodes and wiki_nodes[0]:
        return {"wiki_node": wiki_nodes[0]}
    if wiki_spaces:
        return {"wiki_space": wiki_spaces[0]}
    if folder_tokens:
        return {"folder_token": folder_tokens[0]}
    return {}


def drive_root_token(cfg: dict[str, Any], route: dict[str, Any]) -> str:
    knowledge = route_knowledge(cfg, route)
    folder_tokens = [item for item in knowledge.get("drive_folder_tokens", []) if item]
    return folder_tokens[0] if folder_tokens else ""


def safe_folder_name(value: str) -> str:
    cleaned = "".join(ch if ch not in '/\\:*?"<>|' else " " for ch in value)
    cleaned = " ".join(cleaned.split())
    return cleaned[:80] or "未命名会议"


def material_drive_type(item: dict[str, Any]) -> str:
    kind = (item.get("kind") or "").lower()
    if kind in {"docx", "docs"}:
        return "docx"
    if kind == "doc":
        return "doc"
    if kind in {"sheets", "sheet"}:
        return "sheet"
    if kind in {"base", "bitable"}:
        return "bitable"
    if kind in {"drive/file", "file"}:
        return "file"
    if item.get("ingest_mode") == "drive_import":
        return item.get("import_type", "docx")
    return ""


def archive_line(item: dict[str, Any]) -> str:
    title = item.get("title") or item.get("url") or item.get("path") or "资料"
    url = item.get("url", "")
    status = item.get("archive_status", "indexed")
    detail = item.get("archive_detail", "")
    label = f"{status}{f'：{detail}' if detail else ''}"
    if url:
        return f"- [{title}]({url})（{label}）"
    return f"- {title}（{label}）"


def material_archive_lines(materials: list[dict[str, Any]]) -> str:
    if not materials:
        return "- 暂无可归档资料。"
    return "\n".join(archive_line(item) for item in materials)


def material_lines(materials: list[dict[str, Any]]) -> str:
    if not materials:
        return "- 暂无资料。"
    lines = []
    for item in materials:
        title = item.get("title") or item.get("url") or item.get("path") or item.get("kind", "资料")
        url = item.get("url", "")
        kind = item.get("kind", "link")
        if url:
            lines.append(f"- [{title}]({url})（{kind}）")
        else:
            lines.append(f"- {title}（{kind}）")
    return "\n".join(lines)


def ensure_meeting_drive_folder(
    cfg: dict[str, Any],
    route: dict[str, Any],
    workspace: dict[str, Any],
    *,
    folder_name: str,
    dry_run: bool,
) -> tuple[dict[str, str], dict[str, Any]]:
    root_token = drive_root_token(cfg, route)
    if not root_token:
        return workspace_target(cfg, route), {"skipped": True, "reason": "route has no drive folder token"}
    if workspace.get("meeting_folder_token"):
        return {"folder_token": workspace["meeting_folder_token"]}, {"skipped": True, "reason": "meeting folder already exists"}
    payload = create_drive_folder(cfg, name=folder_name, parent_folder_token=root_token, dry_run=dry_run)
    token = folder_token(payload)
    url = folder_url(payload)
    if token:
        workspace["meeting_folder_token"] = token
    if url:
        workspace["meeting_folder_url"] = url
    workspace["knowledge_archive"] = {
        "type": "drive_folder",
        "route_root_token": root_token,
        "folder_token": token,
        "folder_url": url,
        "folder_name": folder_name,
    }
    return {"folder_token": token or root_token}, payload


def archive_workspace_docs(
    cfg: dict[str, Any],
    workspace: dict[str, Any],
    *,
    folder_token_value: str,
    dry_run: bool,
) -> list[dict[str, Any]]:
    if not folder_token_value or workspace.get("docs_archived_to_folder") == folder_token_value:
        return []
    moved = []
    for key in ["materials_index_token", "prebrief_doc_token", "decisions_doc_token"]:
        token = workspace.get(key)
        if not token:
            continue
        try:
            payload = move_drive_file(cfg, file_token=token, file_type="docx", folder_token=folder_token_value, dry_run=dry_run)
            moved.append({"token": token, "kind": key, "ok": True, "payload": payload})
        except Exception as exc:
            moved.append({"token": token, "kind": key, "ok": False, "error": str(exc)})
    if moved and not dry_run:
        workspace["docs_archived_to_folder"] = folder_token_value
    return moved


def archive_material_shortcuts(
    cfg: dict[str, Any],
    materials: list[dict[str, Any]],
    *,
    folder_token_value: str,
    dry_run: bool,
) -> list[dict[str, Any]]:
    if not folder_token_value:
        return []
    results = []
    for item in materials:
        if item.get("archive_status") in {"shortcut_created", "imported"}:
            continue
        if item.get("ingest_mode") == "drive_import":
            item["archive_status"] = "imported"
            item["archive_detail"] = "本地文件已导入 route 知识库"
            continue
        token = item.get("token", "")
        file_type = material_drive_type(item)
        if not token or not file_type:
            item["archive_status"] = "indexed"
            item["archive_detail"] = "外部链接或 Wiki 节点，已进入索引"
            continue
        try:
            payload = create_drive_shortcut(cfg, file_token=token, file_type=file_type, folder_token=folder_token_value, dry_run=dry_run)
            item["archive_status"] = "shortcut_created"
            item["archive_detail"] = "已在会议包中创建快捷方式"
            results.append({"token": token, "type": file_type, "ok": True, "payload": payload})
        except Exception as exc:
            item["archive_status"] = "indexed"
            item["archive_detail"] = "快捷方式创建失败，保留索引链接"
            results.append({"token": token, "type": file_type, "ok": False, "error": str(exc)})
    return results


def material_reference_markdown(cfg: dict[str, Any], item: dict[str, Any]) -> str:
    title = item.get("title") or item.get("url") or item.get("path") or "资料"
    url = item.get("url", "")
    content = ""
    if url and item.get("kind") in {"docx", "docs", "doc", "wiki", "link"}:
        try:
            doc = fetch_doc(cfg, url, max_chars=3000)
            content = doc.get("content", "")
            if not item.get("title"):
                item["title"] = doc.get("title") or title
        except Exception as exc:
            item["fetch_error"] = str(exc)
    elif item.get("path"):
        path = Path(item["path"]).expanduser()
        if path.exists() and path.suffix.lower() in {".md", ".txt"}:
            content = path.read_text(encoding="utf-8")[:3000]
    source_line = f"[原始链接]({url})" if url else item.get("path", "无原始链接")
    excerpt = content.strip() or "暂无可读取正文。"
    return f"""## 资料来源
{source_line}

## 资料类型
{item.get("kind") or item.get("import_type") or item.get("mime_type") or "unknown"}

## 内容摘录
{excerpt}
"""


def archive_material_wiki_pages(
    cfg: dict[str, Any],
    route: dict[str, Any],
    materials: list[dict[str, Any]],
    *,
    space_id: str,
    parent_node_token: str,
    dry_run: bool,
) -> list[dict[str, Any]]:
    if not space_id or not parent_node_token:
        return []
    results = []
    for idx, item in enumerate(materials, 1):
        if item.get("wiki_reference_node_token"):
            continue
        title = safe_folder_name(f"资料 {idx} - {item.get('title') or item.get('url') or item.get('path') or item.get('kind', '资料')}")
        try:
            page = create_wiki_page(
                cfg,
                route,
                space_id=space_id,
                parent_node_token=parent_node_token,
                title=title,
                markdown=material_reference_markdown(cfg, item),
                dry_run=dry_run,
            )
            item["archive_status"] = "iwiki_reference"
            item["archive_detail"] = "已在会议 Wiki 包中生成资料入口页"
            item["wiki_reference_node_token"] = page.get("node_token", "")
            item["wiki_reference_url"] = page.get("url", "")
            results.append({"material": title, "ok": True, "page": page})
        except Exception as exc:
            item["archive_status"] = "iwiki_indexed"
            item["archive_detail"] = "无法创建资料入口页，已保留在资料索引"
            results.append({"material": title, "ok": False, "error": str(exc)})
    return results


def ensure_meeting_workspace(
    cfg: dict[str, Any],
    *,
    route: dict[str, Any],
    meeting_key: str,
    title: str,
    start_ts: int | None = None,
    goal: str = "",
    materials: list[dict[str, Any]] | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    state = load_state(cfg)
    entry = state.setdefault("meetings", {}).setdefault(meeting_key, {})
    workspace = entry.setdefault("workspace", {})
    materials = materials or entry.get("materials", [])
    date_prefix = format_ts(start_ts, cfg.get("timezone", "Asia/Shanghai")).split(" ")[0] if start_ts else "待定日期"
    base_title = f"{date_prefix} {title}".strip()
    wiki_info = ensure_route_iwiki(cfg, route, dry_run=dry_run)
    if not wiki_info.get("space_id"):
        raise RuntimeError("Route has no writable iWiki space. Configure wiki_space_ids or allow the assistant to create one.")
    workspace["route_home_url"] = wiki_info.get("home_url", "")
    workspace["route_ledger_url"] = wiki_info.get("ledger_url", "")
    workspace["base_ledger_url"] = wiki_info.get("base_ledger_url", "")
    if not workspace.get("wiki_meeting_node_token"):
        payload = create_wiki_node(
            cfg,
            space_id=wiki_info["space_id"],
            parent_node_token=wiki_info.get("meetings_node_token") or wiki_info.get("parent_node_token", ""),
            title=safe_folder_name(base_title),
            obj_type="docx",
            node_type="origin",
            dry_run=dry_run,
        )
        node = wiki_node(payload)
        workspace["wiki_meeting_node_token"] = node.get("node_token", "")
        workspace["wiki_meeting_doc_token"] = node.get("obj_token", "")
        if dry_run and not workspace["wiki_meeting_node_token"]:
            workspace["wiki_meeting_node_token"] = f"dry_run_meeting_node_{safe_folder_name(base_title)}"
        if dry_run and not workspace["wiki_meeting_doc_token"]:
            workspace["wiki_meeting_doc_token"] = f"dry_run_meeting_doc_{safe_folder_name(base_title)}"
        workspace["wiki_meeting_url"] = wiki_node_url(cfg, route, workspace["wiki_meeting_node_token"])
        workspace["knowledge_archive"] = {
            "type": "iwiki",
            "space_id": wiki_info["space_id"],
            "space_name": wiki_info.get("space_name", ""),
            "node_token": workspace["wiki_meeting_node_token"],
            "url": workspace["wiki_meeting_url"],
            "title": base_title,
        }
        if workspace.get("wiki_meeting_doc_token"):
            update_doc(
                cfg,
                doc=workspace["wiki_meeting_doc_token"],
                markdown=f"""## 会议目标
{goal or '待补充'}

## 本次会议工作区
- 资料索引：待生成
- 会前包：待生成
- 决策与 Action Items：待生成
- 会后纪要：会后自动生成或等待用户补充
- 会后总结：会后自动生成

## Route
- 项目首页：{workspace.get("route_home_url") or "待生成"}
- 台账索引：{workspace.get("route_ledger_url") or "待生成"}
""",
                mode="overwrite",
                new_title=base_title,
                dry_run=dry_run,
            )
        meeting_node_payload = payload
    else:
        meeting_node_payload = {"skipped": True, "reason": "meeting wiki node already exists"}

    material_archive = archive_material_wiki_pages(
        cfg,
        route,
        materials,
        space_id=wiki_info["space_id"],
        parent_node_token=workspace.get("wiki_meeting_node_token", ""),
        dry_run=dry_run,
    )

    created: dict[str, Any] = {"iwiki": wiki_info, "meeting_node": meeting_node_payload, "material_archive": material_archive}
    if not workspace.get("materials_index_url"):
        markdown = f"""## 会议目标
{goal or "待补充"}

## 知识库归档位置
- Route：{route.get("name")} (`{route.get("id")}`)
- Wiki 知识库：{wiki_info.get("space_name")} (`{wiki_info.get("space_id")}`)
- 项目首页：{wiki_info.get("home_url") or "待生成"}
- 台账索引：{wiki_info.get("ledger_url") or "待生成"}
- 会议节点：{workspace.get("wiki_meeting_url") or workspace.get("wiki_meeting_node_token")}

## 资料索引
{material_lines(materials)}

## 资料归档状态
{material_archive_lines(materials)}

## Route
- Route：{route.get("name")} (`{route.get("id")}`)
- Meeting key：`{meeting_key}`
"""
        page = create_wiki_page(
            cfg,
            route,
            space_id=wiki_info["space_id"],
            parent_node_token=workspace.get("wiki_meeting_node_token", ""),
            title=f"{base_title} - 资料索引",
            markdown=markdown,
            dry_run=dry_run,
        )
        workspace["materials_index_url"] = page.get("url", "")
        workspace["materials_index_token"] = page.get("doc_token", "")
        workspace["materials_index_node_token"] = page.get("node_token", "")
        created["materials_index"] = page
    if not workspace.get("prebrief_doc_url"):
        markdown = f"""## 会前包状态
会前包将在提醒时间由 OpenClaw 自动生成或更新。

## 资料索引
{workspace.get("materials_index_url", "待生成")}
"""
        page = create_wiki_page(
            cfg,
            route,
            space_id=wiki_info["space_id"],
            parent_node_token=workspace.get("wiki_meeting_node_token", ""),
            title=f"{base_title} - 会前包",
            markdown=markdown,
            dry_run=dry_run,
        )
        workspace["prebrief_doc_url"] = page.get("url", "")
        workspace["prebrief_doc_token"] = page.get("doc_token", "")
        workspace["prebrief_node_token"] = page.get("node_token", "")
        created["prebrief"] = page
    if not workspace.get("decisions_doc_url"):
        markdown = "## 决策\n\n待会后更新。\n\n## Action Items\n\n待会后更新。\n"
        page = create_wiki_page(
            cfg,
            route,
            space_id=wiki_info["space_id"],
            parent_node_token=workspace.get("wiki_meeting_node_token", ""),
            title=f"{base_title} - 决策与 Action Items",
            markdown=markdown,
            dry_run=dry_run,
        )
        workspace["decisions_doc_url"] = page.get("url", "")
        workspace["decisions_doc_token"] = page.get("doc_token", "")
        workspace["decisions_node_token"] = page.get("node_token", "")
        created["decisions"] = page

    if workspace.get("materials_index_url") or workspace.get("materials_index_token"):
        markdown = f"""## 会议目标
{goal or "待补充"}

## 知识库归档位置
- Route：{route.get("name")} (`{route.get("id")}`)
- Wiki 知识库：{wiki_info.get("space_name")} (`{wiki_info.get("space_id")}`)
- 项目首页：{wiki_info.get("home_url") or workspace.get("route_home_url") or "待生成"}
- 台账索引：{wiki_info.get("ledger_url") or workspace.get("route_ledger_url") or "待生成"}
- 会议节点：{workspace.get("wiki_meeting_url") or workspace.get("wiki_meeting_node_token")}

## 资料索引
{material_lines(materials)}

## 资料归档状态
{material_archive_lines(materials)}

## 会议工作区
- 会前包：{workspace.get("prebrief_doc_url") or "待生成"}
- 决策与 Action Items：{workspace.get("decisions_doc_url") or "待生成"}
- 台账索引：{wiki_info.get("ledger_url") or workspace.get("route_ledger_url") or "待生成"}
- Base 台账：{wiki_info.get("base_ledger_url") or workspace.get("base_ledger_url") or "未配置"}

## Route
- Route：{route.get("name")} (`{route.get("id")}`)
- Meeting key：`{meeting_key}`
"""
        update_doc(
            cfg,
            doc=workspace.get("materials_index_url") or workspace.get("materials_index_token"),
            markdown=markdown,
            mode="overwrite",
            new_title=f"{base_title} - 资料索引",
            dry_run=dry_run,
        )

    entry["workspace"] = workspace
    entry["materials"] = materials
    entry["route_id"] = route.get("id", "")
    if not dry_run:
        save_state(cfg, state)
    return {"ok": True, "meeting_key": meeting_key, "route_id": route.get("id"), "workspace": workspace, "created": created}


def main() -> None:
    parser = argparse.ArgumentParser(description="Create or update a route-scoped Feishu meeting workspace.")
    add_common_args(parser)
    parser.add_argument("--route-id", required=True)
    parser.add_argument("--meeting-key", required=True)
    parser.add_argument("--title", required=True)
    parser.add_argument("--start-ts", type=int)
    parser.add_argument("--goal", default="")
    parser.add_argument("--materials-json", help="Path to JSON list of material records")
    args = parser.parse_args()

    cfg = load_config(args.config)
    route = route_by_id(cfg, args.route_id)
    if not route:
        raise SystemExit(f"Route not found: {args.route_id}")
    materials = json.loads(Path(args.materials_json).read_text(encoding="utf-8")) if args.materials_json else []
    print_json(
        ensure_meeting_workspace(
            cfg,
            route=route,
            meeting_key=args.meeting_key,
            title=args.title,
            start_ts=args.start_ts,
            goal=args.goal,
            materials=materials,
            dry_run=args.dry_run,
        )
    )


if __name__ == "__main__":
    main()
