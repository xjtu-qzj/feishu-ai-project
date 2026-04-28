---
name: lark-meeting-copilot
description: |
  Build and operate a portable Feishu/Lark meeting copilot. Use this skill when a user wants OpenClaw to use Feishu Calendar reminders as meeting triggers, collect linked cloud documents, generate differentiated pre-meeting briefing cards, send them at the reminder time, and turn post-meeting minutes into Feishu tasks without hardcoded users, event times, or demo scenario mappings.
---

# Lark Meeting Copilot

This skill implements a portable Feishu meeting assistant. It must never hardcode a specific user, `open_id`, meeting time, event id, or scenario id. Environment-specific IDs live only in the generated runtime config.

## Runtime Files

- Skill root: `~/.openclaw/workspace/skills/lark-meeting-copilot`
- Runtime config: `~/.openclaw/config/lark-meeting-copilot/meeting_copilot.json`
- Runtime state: `~/.openclaw/state/lark-meeting-copilot/state.json`

## Setup

Run setup before the first use:

```bash
python3 ~/.openclaw/workspace/skills/lark-meeting-copilot/scripts/setup.py
```

For a non-interactive setup, pass discoverable values as arguments instead of editing code:

```bash
python3 ~/.openclaw/workspace/skills/lark-meeting-copilot/scripts/setup.py \
  --chat-query "meeting test" \
  --knowledge-root-url "https://tenant.feishu.cn/drive/folder/..." \
  --tasklist-query "Meeting Copilot"
```

The setup script checks Feishu auth, reads the primary calendar, resolves the selected default chat, tasklist, and knowledge root, then writes `meeting_copilot.json`.

## Calendar Reminder Flow

The production trigger is the native reminder configured on a Feishu Calendar meeting. Do not install minute-level calendar polling.

For a meeting to trigger a prebrief:

1. The meeting exists in the configured Feishu calendar.
2. The meeting has a Feishu Calendar reminder that matches `trigger.reminder_minutes`, default 5 minutes before start.
3. If `trigger.require_tag` is true, the title or description also contains `trigger_tag`, default `#需要会前包`.
4. The meeting description contains Feishu document/wiki/sheet/base links, or the title/description can recall relevant cloud docs through Feishu search.

After a calendar event is created or updated, sync its native reminders into one-shot local jobs:

```bash
python3 ~/.openclaw/workspace/skills/lark-meeting-copilot/scripts/sync_calendar_reminders.py
```

Install the event-driven listener so updates to Feishu Calendar automatically run the sync. This is a long-running event subscription, not polling:

```bash
python3 ~/.openclaw/workspace/skills/lark-meeting-copilot/scripts/install_event_listener.py
```

The sync creates a one-shot macOS LaunchAgent for each matching meeting reminder. At the reminder time, the one-shot job runs:

```bash
python3 ~/.openclaw/workspace/skills/lark-meeting-copilot/scripts/send_reminder.py --key <state-meeting-key>
```

Behavior:

1. Feishu Calendar event changes arrive through `calendar_event_listener.py`, or the user runs `sync_calendar_reminders.py` after creating/updating a meeting.
2. `sync_calendar_reminders.py` reads future calendar events once, filters only events with the configured Feishu reminder, and writes one-shot reminder jobs.
3. Each one-shot job uses `calendar_id + event_id + start_time` as its idempotency key.
4. At the actual reminder time, `send_reminder.py` builds prebrief cards from the event, attendees, linked docs, search results, and historical context.
5. The job sends a public group card and differentiated personal cards, marks the meeting as sent, then removes its one-shot LaunchAgent.

`scan_calendar.py` remains only as a manual repair/debug tool. `install_cron.py` is intentionally deprecated and does not install recurring polling.

## Source Rules

Pre-meeting context must come from real Feishu sources:

1. Parse cloud document, wiki, sheet, base, and drive links in the calendar event description.
2. Fetch readable document content for doc/docx/wiki-like links.
3. Search Feishu docs using title and description keywords.
4. Optionally include task and ledger context from the configured runtime resources.

Do not use local `scenario_manifest.json` as the production source router. Local test data may be imported to Feishu first, then linked from the calendar description or found by Feishu search.

## Post-Meeting Flow

Process minutes after a meeting:

```bash
python3 ~/.openclaw/workspace/skills/lark-meeting-copilot/scripts/process_minutes.py \
  --minutes-url "https://tenant.feishu.cn/docx/..." \
  --create-tasks
```

The script extracts decisions, action items, owners, due dates, and source evidence. It creates Feishu tasks only when the owner can be matched to a real Feishu user or when the caller explicitly supplies a confirmed assignee. Unknown owners are left in a pending-confirmation list.
