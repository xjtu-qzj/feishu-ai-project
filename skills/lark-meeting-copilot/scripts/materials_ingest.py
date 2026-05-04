#!/usr/bin/env python3
from __future__ import annotations

import argparse
import mimetypes
from pathlib import Path
from typing import Any

from common import (
    add_common_args,
    extract_feishu_links,
    import_drive_file,
    load_config,
    load_state,
    print_json,
    route_by_id,
    route_knowledge,
    save_state,
)


def classify_local_file(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix in {".md", ".txt", ".docx"}:
        return "docx"
    if suffix in {".csv", ".xlsx", ".xls"}:
        return "bitable" if suffix == ".csv" else "sheet"
    return "file"


def local_material_record(cfg: dict[str, Any], route: dict[str, Any], path_text: str, *, dry_run: bool) -> dict[str, Any]:
    path = Path(path_text).expanduser()
    record: dict[str, Any] = {
        "kind": "local_file",
        "path": str(path),
        "title": path.name,
        "mime_type": mimetypes.guess_type(str(path))[0] or "",
        "exists": path.exists(),
    }
    if not path.exists():
        record["error"] = "file_not_found"
        return record
    knowledge = route_knowledge(cfg, route)
    folder_tokens = [item for item in knowledge.get("drive_folder_tokens", []) if item]
    import_type = classify_local_file(path)
    record["import_type"] = import_type
    if knowledge.get("mode") == "iwiki":
        record["ingest_mode"] = "iwiki_pending"
        record["archive_note"] = "将由 workspace_manager 在飞书 Wiki 中生成资料入口页"
        return record
    if import_type == "file" or not folder_tokens:
        record["ingest_mode"] = "referenced_only"
        return record
    payload = import_drive_file(
        cfg,
        file_path=str(path),
        import_type=import_type,
        name=path.stem,
        folder_token=folder_tokens[0],
        dry_run=dry_run,
    )
    record["ingest_mode"] = "drive_import"
    record["payload"] = payload
    data = payload.get("data", {}) if isinstance(payload, dict) else {}
    if data.get("url"):
        record["url"] = data["url"]
    if data.get("token"):
        record["token"] = data["token"]
    return record


def ingest_materials(
    cfg: dict[str, Any],
    *,
    route: dict[str, Any],
    meeting_key: str,
    text: str = "",
    local_files: list[str] | None = None,
    complete: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    state = load_state(cfg)
    session = state.setdefault("materials_sessions", {}).setdefault(
        meeting_key,
        {"meeting_key": meeting_key, "route_id": route.get("id"), "materials": [], "status": "collecting"},
    )
    materials = session.setdefault("materials", [])
    seen = {item.get("url") or item.get("path") for item in materials}

    for link in extract_feishu_links(text):
        key = link.get("url")
        if key in seen:
            continue
        item = dict(link)
        item["source"] = "user_supplied_link"
        item["title"] = item.get("url", "")
        materials.append(item)
        seen.add(key)

    for local_file in local_files or []:
        item = local_material_record(cfg, route, local_file, dry_run=dry_run)
        key = item.get("url") or item.get("path")
        if key in seen:
            continue
        materials.append(item)
        seen.add(key)

    if complete:
        session["status"] = "completed"
        meeting = state.setdefault("meetings", {}).setdefault(meeting_key, {})
        meeting["route_id"] = route.get("id")
        meeting["materials"] = materials
        if meeting.get("workspace") or meeting.get("event"):
            from workspace_manager import ensure_meeting_workspace

            event = meeting.get("event", {})
            start_ts = None
            if event.get("start_time", {}).get("timestamp"):
                start_ts = int(event["start_time"]["timestamp"])
            workspace_result = ensure_meeting_workspace(
                cfg,
                route=route,
                meeting_key=meeting_key,
                title=event.get("summary") or meeting.get("title") or "未命名会议",
                start_ts=start_ts,
                goal=meeting.get("goal", ""),
                materials=materials,
                dry_run=dry_run,
            )
            session["workspace_result"] = workspace_result
    if not dry_run:
        save_state(cfg, state)
    return {"ok": True, "meeting_key": meeting_key, "route_id": route.get("id"), "status": session["status"], "materials": materials}


def main() -> None:
    parser = argparse.ArgumentParser(description="Collect and ingest meeting materials into a route-scoped material session.")
    add_common_args(parser)
    parser.add_argument("--route-id", required=True)
    parser.add_argument("--meeting-key", required=True)
    parser.add_argument("--text", default="", help="Free text containing Feishu links")
    parser.add_argument("--local-file", action="append", default=[], help="Local file to reference or import")
    parser.add_argument("--complete", action="store_true", help="Mark material collection complete and attach it to the meeting")
    args = parser.parse_args()

    cfg = load_config(args.config)
    route = route_by_id(cfg, args.route_id)
    if not route:
        raise SystemExit(f"Route not found: {args.route_id}")
    print_json(
        ingest_materials(
            cfg,
            route=route,
            meeting_key=args.meeting_key,
            text=args.text,
            local_files=args.local_file,
            complete=args.complete,
            dry_run=args.dry_run,
        )
    )


if __name__ == "__main__":
    main()
