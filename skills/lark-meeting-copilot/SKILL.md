---
name: lark-meeting-copilot
description: |
  OpenClaw-first Feishu/Lark meeting copilot. Use this skill when a user wants to enable a meeting assistant, create a meeting from conversation, route meetings to project groups/knowledge spaces, collect and organize meeting materials, schedule prebrief cards, and turn post-meeting minutes into tasks and route memory without hardcoded tenant resources.
---

# Lark Meeting Copilot

This skill is an OpenClaw-facing Feishu meeting assistant. It acts from user intent and uses scripts only as deterministic execution tools. Do not ask the user to manually run scripts. All tenant-specific IDs live in runtime config under `~/.openclaw/config/lark-meeting-copilot/meeting_copilot.json`.

## Runtime Model

- Config version: `2`
- Config path: `~/.openclaw/config/lark-meeting-copilot/meeting_copilot.json`
- State path: `~/.openclaw/state/lark-meeting-copilot/state.json`
- Primary scheduler: OpenClaw one-shot cron
- Default group semantics: control/alert only, never business prebrief delivery
- Prebrief timing: target `route.prebrief_offset_minutes`, but if a meeting is created inside that window, schedule an immediate catch-up prebrief instead of skipping it.
- Calendar semantics: a successful meeting creation means a Feishu calendar event with a VC/video meeting resource, attendees, route tag, Wiki workspace, and pre/post one-shot jobs. A bare calendar entry is not enough.

## Intent Routing

When the user says **启用会议助手** / **初始化会议助手**:

```bash
python3 ~/.openclaw/workspace/skills/lark-meeting-copilot/scripts/bootstrap.py
```

Then summarize which routes are usable. Do not treat `fallback.control_chat_id` as a business delivery group.

When the user says **我要开会**:

1. Ask only for missing essentials: meeting title, goal, start time, explicit end time or explicit duration, attendees, and whether this is a new project/topic or an existing project route. Do not guess a duration.
2. Run a draft check:

```bash
python3 ~/.openclaw/workspace/skills/lark-meeting-copilot/scripts/meeting_orchestrator.py draft \
  --title "<title>" --goal "<goal>" --start "<ISO>" [--end "<ISO>"|--duration-minutes <minutes>] \
  --attendee-id "<ou_or_oc_id>" [--route-id "<route>"] [--new-topic]
```

3. Follow `group_plan` before creating the meeting:

- `new_project_route_required`: for a new project/topic, directly create a new route, project group, and iWiki space, and add all user attendees to both the group and knowledge space. Do not ask whether to pull attendees into the new group.
- `route_without_group`: ask "这个主题还没有项目群，是否现在新建并邀请参会人？"
- `reuse_group_with_external_attendees`: ask "已有可复用群聊，但有群外参会人，是否拉入群中？"
- `reuse_group`: reuse the route group without extra questions.

If `route_resolution.status` is `needs_confirmation`, do not auto-bind the route. Tell
the user which route was only a weak candidate and ask whether to reuse it or create a
new route. If the user said this is a new topic, always pass `--new-topic` and create or
bind a fresh route unless the user explicitly chooses an existing route.

4. Always follow `materials_plan` before creating the meeting. If it says
`needs_confirmation`, ask: "是否需要为本次会议上传或提供新的会前资料？如果需要，请直接发飞书链接或文件；如果没有资料，请说没有会议资料。"
Use the `meeting_key` returned by `draft` for all material ingestion. Do not create the
calendar event until materials are completed or the user explicitly says there are no
materials.

5. If no route matches and this is a new project/topic, create the route and project resources immediately. Use the `route_setup_plan` returned by `draft` unless the user has supplied a better project name. Resolve names to `ou_` IDs before creating resources.

If the user gives names instead of `ou_` IDs, resolve people first and ask the user to choose if the result is ambiguous:

```bash
python3 ~/.openclaw/workspace/skills/lark-meeting-copilot/scripts/route_manager.py resolve-users \
  --query "<name or email>"
```

```bash
python3 ~/.openclaw/workspace/skills/lark-meeting-copilot/scripts/route_manager.py upsert \
  --route-id "<id>" --name "<name>" \
  --create-chat "<project group name>" \
  --chat-user-id "<attendee_ou_id_1>" --chat-user-id "<attendee_ou_id_2>" \
  --wiki-space-name "<route name> 知识库" --ensure-iwiki --ensure-ledger
```

This command must create the group, add the meeting attendees, create/reuse the route iWiki space, and add the same attendees and project group to the knowledge space. If `wiki_membership.ok` is false, report that as a permission/config warning, but do not silently skip it.

For an explicit user request to reuse an existing group:

```bash
python3 ~/.openclaw/workspace/skills/lark-meeting-copilot/scripts/route_manager.py upsert \
  --route-id "<id>" --name "<name>" \
  --chat-query "<existing group name>" --wiki-space-name "<route name> 知识库" --ensure-iwiki --ensure-ledger
```

For an existing route with group-external attendees, invite them only after the user agrees:

```bash
python3 ~/.openclaw/workspace/skills/lark-meeting-copilot/scripts/route_manager.py upsert \
  --route-id "<route>" --add-chat-user-id "<ou_id>" --ensure-iwiki
```
This also adds approved attendees to the route knowledge space.

When the user uploads or links materials, collect them under the current meeting key:

```bash
python3 ~/.openclaw/workspace/skills/lark-meeting-copilot/scripts/materials_ingest.py \
  --route-id "<route>" --meeting-key "<meeting-key>" --text "<links or notes>" [--local-file "<path>"]
```

When the user says **资料传完了**:

```bash
python3 ~/.openclaw/workspace/skills/lark-meeting-copilot/scripts/materials_ingest.py \
  --route-id "<route>" --meeting-key "<meeting-key>" --complete
```

When the user says **没有会议资料** / **本次没有资料**:

Remember that decision and pass `--no-materials` when creating the meeting.

All knowledge operations are iWiki-first. If a route has no Wiki space, create or reuse one named `<route name> 知识库`. Keep the same route/topic in the same Wiki space. Standard route structure:

```text
<route name> 知识库
├── 00 项目首页
├── 01 会议
│   └── <date> <meeting title>
│       ├── 资料索引
│       ├── 会前包
│       ├── 决策与 Action Items
│       ├── 会后纪要
│       └── 会后总结
├── 02 资料库
└── 03 项目记忆与台账
    └── 台账索引
```

For local files and Feishu links, create iWiki material entry pages under the meeting node. External/cross-tenant Wiki links must be indexed and summarized rather than copied into the tenant. A generated document outside the route Wiki is a production bug.

When the user confirms meeting creation, create the Feishu calendar event and register prebrief and post-meeting cron:

```bash
python3 ~/.openclaw/workspace/skills/lark-meeting-copilot/scripts/meeting_orchestrator.py create \
  --route-id "<route>" --title "<title>" --goal "<goal>" --start "<ISO>" [--end "<ISO>"|--duration-minutes <minutes>] \
  --attendee-id "<ou_or_oc_id>" [--group-decision invite|skip] [--materials-confirmed|--no-materials]
```

If `create` returns `materials_need_confirmation`, ask for materials or no-materials
confirmation and rerun. If it returns `route_group_required` or
`group_external_attendees_need_decision`, ask the corresponding group question and rerun
with the user's decision.
If it returns `invalid_time`, ask for an explicit end time or duration and rerun.
If it returns `calendar_event_not_created` or `video_meeting_not_reserved`, do not claim the meeting is booked; surface the failure and retry after permissions/config are fixed.

If `prebrief_schedule.status` is `catchup_before_start` or `catchup_after_start`, `meeting_orchestrator.py create` must directly run the prebrief sender after the calendar event and Wiki workspace are saved. Do not rely on a delayed agent-turn cron for temporary meetings inside the prebrief window, and do not report the flow as automatic unless `prebrief_dispatch.ok` is true.

When a scheduled prebrief job fires, OpenClaw should call:

```bash
python3 ~/.openclaw/workspace/skills/lark-meeting-copilot/scripts/send_prebrief_job.py --meeting-key "<meeting-key>"
```

The prebrief job must refresh attendees from the Feishu calendar event before sending.
It sends one public group card plus differentiated personal cards. Personal cards are
built from the attendee's display name/open_id matched against route Base ledger rows,
unfinished route actions, explicit meeting materials, and route iWiki search results.
If no direct responsibility or name match is found, the card may fall back to shared
meeting context, but it must mark that as fallback metadata and must not copy another
attendee's private responsibility section.

When the scheduled post-meeting job fires, OpenClaw should call:

```bash
python3 ~/.openclaw/workspace/skills/lark-meeting-copilot/scripts/post_meeting_job.py --meeting-key "<meeting-key>"
```

The job must first query Feishu VC notes/minutes by calendar event. If Feishu has no
accessible minutes yet, mark the meeting as `waiting_for_minutes`, reschedule the same post-meeting job, and keep retrying within the configured wait window. Only after the wait window is exhausted should it become `needs_minutes` and ask for a link/file. Do not pretend OpenClaw can generate a real transcript without audio or minutes. If minutes are available, automatically create iWiki minutes and summary pages, update the decision page, update the route `台账索引`, write Base ledger rows, and distribute the summary to the route group.

Feishu `vc +notes --calendar-event-ids` may return `meeting_notes` document tokens
without exporting body files. Treat those tokens as note documents and fetch them before
declaring minutes unavailable.

When the user later provides a minutes link/file after `needs_minutes`, continue the
same automatic post-meeting workflow, not the task-confirmation workflow:

```bash
python3 ~/.openclaw/workspace/skills/lark-meeting-copilot/scripts/post_meeting_job.py \
  --meeting-key "<meeting-key>" --minutes-url "<doc url>"
```

This step should automatically extract decisions, risks, and pending Action Items,
update the meeting iWiki pages, write route-scoped Base ledger rows, and distribute the
summary. Do not ask for extra confirmation for decision extraction, summary generation,
Wiki updates, Base ledger writes, or route memory updates.
Use `--force` only when the user explicitly wants to replace an already distributed
post-meeting result with a different minutes source.

Ledger operations are route-scoped. For inspection, cleanup, or route view repair use:

```bash
python3 ~/.openclaw/workspace/skills/lark-meeting-copilot/scripts/ledger_manager.py list --route-id "<route>"
python3 ~/.openclaw/workspace/skills/lark-meeting-copilot/scripts/ledger_manager.py ensure-view --route-id "<route>"
```

Do not rely on an unfiltered Base table as the product surface; each route should have `ledger.view_id` filtered by `route_id`.

`post_meeting_job.py --simulate` is a testing-only escape hatch. It must not be used in
normal production runs unless the command is `--dry-run`, `config.testing.allow_simulated_minutes`
is true, or `OPENCLAW_MEETING_COPILOT_ALLOW_SIMULATE=1` is set.

Only create actual Feishu tasks after the user confirms task creation. `process_minutes.py`
is a task-creation helper, not the normal post-meeting summary/ledger path:

```bash
python3 ~/.openclaw/workspace/skills/lark-meeting-copilot/scripts/process_minutes.py \
  --meeting-key "<meeting-key>" --minutes-url "<doc url>" --create-tasks
```

## Route Rules

Every business meeting must resolve to one route before sending a prebrief. A route owns:

- Project group chat
- Feishu iWiki knowledge space
- Task list
- Base/Bitable action ledger
- Matching rules and prebrief offset

Resolution priority:

1. Explicit `#route:<route_id>` in title or description
2. Calendar chat attendee / project group
3. Organizer or configured attendee rules
4. Title/description regex and tags
5. Control-only fallback

Title regex alone is a weak candidate, not an automatic binding. If route resolution is
missing, ambiguous, or `needs_confirmation`, do not search global docs and do not send
business material. Notify the control chat if configured.

## Source Rules

Prebrief context must come from route-scoped sources:

1. Explicit Feishu links supplied by the user or calendar description
2. Route iWiki space search
3. Explicit material entry pages under the meeting Wiki node
4. Route Base/ledger memory
5. Same-route recent meetings and unfinished action items

Pre-meeting and post-meeting outputs are not complete until they are visible under the
route iWiki space. A generated document in a personal root folder or Drive-only folder is
a bug for production paths.

Global document search is disabled by default. Do not use local scenario manifests as production routing or retrieval sources.

## Safety Defaults

- Public prebriefs go only to `route.delivery.group_chat_id`.
- `fallback.control_chat_id` receives only warnings, confirmations, and failure summaries.
- Never invite users into a reusable project group without asking when `group_plan.outside_user_ids` is non-empty.
- For new project groups, attendee invitation is part of creation and does not require a separate pull-in question.
- Whenever a route iWiki space is created or reused for a meeting, ensure approved attendees and the project group are members of that knowledge space.
- Personal-card failures are not forwarded to group chats.
- `meeting_key` controls idempotency; repeated cron runs must not duplicate sends.
- GitHub-published code must not contain real `open_id`, `chat_id`, folder tokens, base tokens, or import manifests.

## Active Scripts

Use these in normal conversation paths: `bootstrap.py`, `route_manager.py`, `meeting_orchestrator.py`, `materials_ingest.py`, `workspace_manager.py`, `send_prebrief_job.py`, `post_meeting_job.py`, `process_minutes.py`, `ledger_manager.py`, `validate_config.py`.

Do not present local schedulers, local scanners, or local cache/export files as user-facing workflow. Meeting knowledge and ledgers belong in Feishu Wiki/Base.
