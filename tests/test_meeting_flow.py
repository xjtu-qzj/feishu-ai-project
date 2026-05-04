import json
import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "lark-meeting-copilot" / "scripts"))

import common  # noqa: E402
import build_prebrief  # noqa: E402
import meeting_orchestrator  # noqa: E402
import post_meeting_job  # noqa: E402
import route_manager  # noqa: E402
import send_prebrief_job  # noqa: E402


def temp_cfg(tmp: str) -> dict:
    cfg = common.default_config()
    cfg["state_path"] = str(Path(tmp) / "state.json")
    cfg["_config_path"] = str(Path(tmp) / "meeting_copilot.json")
    route = common.route_template("alpha", "Alpha")
    route["delivery"]["group_chat_id"] = "oc_alpha"
    route["knowledge"]["wiki_space_name"] = "Alpha 知识库"
    route["prebrief_offset_minutes"] = 30
    cfg["routes"] = [route]
    return cfg


class MeetingFlowTest(unittest.TestCase):
    def test_create_inside_prebrief_window_schedules_catchup(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = temp_cfg(tmp)
            now = common.now_in_tz(cfg["timezone"])
            start = now + timedelta(minutes=10)
            end = start + timedelta(minutes=30)
            args = SimpleNamespace(
                meeting_key=None,
                route_id="alpha",
                new_topic=False,
                title="临时评审会",
                goal="快速对齐上线风险",
                description="",
                start=start.isoformat(timespec="seconds"),
                end=end.isoformat(timespec="seconds"),
                duration_minutes=None,
                attendee_id=["ou_a"],
                organizer_open_id=None,
                add_attendees_to_route_chat=False,
                group_decision="skip",
                allow_no_route_group=False,
                materials_confirmed=False,
                no_materials=True,
                force_recreate=False,
                dry_run=True,
            )
            result = meeting_orchestrator.create_meeting(cfg, args)
        self.assertTrue(result["ok"])
        self.assertEqual(result["prebrief_schedule"]["status"], "catchup_before_start")
        self.assertGreaterEqual(result["prebrief_schedule"]["send_at_ts"], int(now.timestamp()))
        self.assertLess(result["prebrief_schedule"]["send_at_ts"], int(start.timestamp()))
        self.assertTrue(result["meeting_reservation"]["has_video_meeting"])

    def test_create_inside_prebrief_window_dispatches_prebrief_directly(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = temp_cfg(tmp)
            cfg["routes"][0]["knowledge"]["wiki_space_ids"] = ["space_alpha"]
            now = common.now_in_tz(cfg["timezone"])
            start = now + timedelta(minutes=10)
            end = start + timedelta(minutes=20)
            args = SimpleNamespace(
                meeting_key=None,
                route_id="alpha",
                new_topic=False,
                title="临时自动会前卡",
                goal="验证临时会直接发送会前卡",
                description="",
                start=start.isoformat(timespec="seconds"),
                end=end.isoformat(timespec="seconds"),
                duration_minutes=None,
                attendee_id=["ou_a"],
                organizer_open_id=None,
                add_attendees_to_route_chat=False,
                group_decision="skip",
                allow_no_route_group=False,
                materials_confirmed=False,
                no_materials=True,
                force_recreate=False,
                dry_run=False,
            )
            with patch("meeting_orchestrator.chat_members", return_value=[{"member_id": "ou_a"}]), patch(
                "meeting_orchestrator.ensure_meeting_workspace",
                return_value={"workspace": {"materials_index_url": "u1", "prebrief_doc_url": "u2"}},
            ), patch(
                "meeting_orchestrator.create_calendar_event",
                return_value={"data": {"event_id": "evt_1"}},
            ), patch(
                "meeting_orchestrator.get_calendar_event",
                return_value={"event_id": "evt_1", "vchat": {"meeting_url": "https://vc.feishu.cn/j/1", "vc_type": "vc"}},
            ), patch(
                "meeting_orchestrator.calendar_payload_has_video_meeting", return_value=True
            ), patch(
                "meeting_orchestrator.add_wiki_members", return_value={"ok": True}
            ), patch(
                "meeting_orchestrator.sync_jobs"
            ) as sync_jobs_mock, patch(
                "meeting_orchestrator.sync_post_jobs", return_value={"ok": True, "results": []}
            ), patch(
                "send_prebrief_job.run_job", return_value={"ok": True, "meeting_key": "sent"}
            ) as send_mock:
                result = meeting_orchestrator.create_meeting(cfg, args)
        self.assertTrue(result["ok"])
        self.assertEqual(result["prebrief_schedule"]["status"], "catchup_before_start")
        self.assertEqual(result["cron"]["results"][0]["action"], "direct_catchup_send")
        self.assertEqual(result["prebrief_dispatch"], {"ok": True, "meeting_key": "sent"})
        send_mock.assert_called_once()
        sync_jobs_mock.assert_not_called()

    def test_create_requires_explicit_end_or_duration(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = temp_cfg(tmp)
            start = common.now_in_tz(cfg["timezone"]) + timedelta(hours=1)
            args = SimpleNamespace(
                meeting_key=None,
                route_id="alpha",
                new_topic=False,
                title="没有结束时间的会",
                goal="验证时间约束",
                description="",
                start=start.isoformat(timespec="seconds"),
                end=None,
                duration_minutes=None,
                attendee_id=["ou_a"],
                organizer_open_id=None,
                add_attendees_to_route_chat=False,
                group_decision="skip",
                allow_no_route_group=False,
                materials_confirmed=False,
                no_materials=True,
                force_recreate=False,
                dry_run=True,
            )
            result = meeting_orchestrator.create_meeting(cfg, args)
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "invalid_time")
        self.assertEqual(result["time_error"], "end_or_duration_required")

    def test_draft_new_topic_defaults_to_route_group_creation(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = temp_cfg(tmp)
            start = common.now_in_tz(cfg["timezone"]) + timedelta(hours=2)
            end = start + timedelta(minutes=45)
            args = SimpleNamespace(
                meeting_key=None,
                route_id=None,
                new_topic=True,
                title="全新项目启动会",
                goal="明确项目目标",
                description="",
                start=start.isoformat(timespec="seconds"),
                end=end.isoformat(timespec="seconds"),
                duration_minutes=None,
                attendee_id=["ou_a", "ou_b"],
                organizer_open_id=None,
                dry_run=True,
            )
            result = meeting_orchestrator.draft_meeting(cfg, args)
        self.assertEqual(result["group_plan"]["status"], "new_project_route_required")
        self.assertEqual(result["group_plan"]["question"], "")
        self.assertFalse(result["route_setup_plan"]["ask_user"])
        self.assertEqual(result["route_setup_plan"]["attendee_user_ids"], ["ou_a", "ou_b"])

    def test_route_creation_adds_attendees_to_iwiki(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = temp_cfg(tmp)
            args = SimpleNamespace(
                route_id="new-alpha",
                name="新 Alpha",
                priority=None,
                title_regex=None,
                description_regex=None,
                tag=None,
                organizer_open_id=None,
                attendee_chat_id=None,
                chat_id=None,
                chat_query=None,
                create_chat="新 Alpha 项目群",
                chat_user_id=["ou_a", "ou_b"],
                chat_user_query=None,
                add_chat_user_id=None,
                add_chat_user_query=None,
                knowledge_folder_token=None,
                knowledge_folder_url=None,
                wiki_space_id=None,
                wiki_space_name="新 Alpha 知识库",
                wiki_parent_node_token=None,
                tasklist_guid=None,
                tasklist_query=None,
                create_tasklist=None,
                ledger_base_token=None,
                ledger_table_id=None,
                ensure_iwiki=True,
                ensure_ledger=False,
                prebrief_offset_minutes=None,
                post_meeting_delay_minutes=None,
                dry_run=True,
            )
            result = route_manager.upsert_route(cfg, args)
        self.assertTrue(result["ok"])
        members = result["wiki_membership"]["members"]
        self.assertEqual([item["member_id"] for item in members], ["ou_a", "ou_b"])
        self.assertTrue(all(item["ok"] for item in members))

    def test_normalize_attendees_prefers_calendar_user_identity_over_chat_expansion(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = temp_cfg(tmp)
            raw = [
                {"type": "chat", "chat_id": "oc_alpha"},
                {"type": "user", "user_id": "ou_a", "display_name": "Alice 日历", "rsvp_status": "accepted"},
            ]
            members = [
                {"member_id": "ou_a", "name": "Alice 群昵称"},
                {"member_id": "ou_b", "name": "Bob 群昵称"},
            ]
            with patch("common.chat_members", return_value=members):
                attendees = common.normalize_attendees(raw, cfg)
        self.assertEqual([item["user_id"] for item in attendees], ["ou_a", "ou_b"])
        self.assertEqual(attendees[0]["display_name"], "Alice 日历")
        self.assertIn("chat_attendee", attendees[0]["source"])
        self.assertEqual(attendees[1]["display_name"], "Bob 群昵称")

    def test_personal_prebrief_cards_use_attendee_specific_material_and_ledger(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = temp_cfg(tmp)
            now = common.now_in_tz(cfg["timezone"])
            event = {
                "summary": "母猪产后护理评审",
                "description": "评审产后护理 SOP 和饲料数据。",
                "start_time": {"timestamp": str(int(now.timestamp()))},
                "end_time": {"timestamp": str(int((now + timedelta(minutes=30)).timestamp()))},
            }
            attendees = [
                {"type": "user", "user_id": "ou_alice", "display_name": "Alice"},
                {"type": "user", "user_id": "ou_bob", "display_name": "Bob"},
                {"type": "user", "user_id": "ou_charlie", "display_name": "Charlie"},
            ]
            sources = [
                {
                    "title": "会前资料",
                    "url": "https://example.test/doc",
                    "content": "Alice 负责产后护理 SOP 梳理。\nBob 负责饲料数据核对。",
                }
            ]
            ledger_rows = [
                {"route_id": "alpha", "record_type": "action", "title": "Alice 跟进疫苗复盘", "owner": "Alice", "status": "open"},
                {"route_id": "alpha", "record_type": "action", "title": "Bob 补齐采食数据", "owner": "Bob", "status": "open"},
            ]
            cards = build_prebrief.build_cards(cfg, event, attendees, sources, route=cfg["routes"][0], ledger_rows=ledger_rows)
        alice = next(card for card in cards["personal_cards"] if card["display_name"] == "Alice")
        bob = next(card for card in cards["personal_cards"] if card["display_name"] == "Bob")
        charlie = next(card for card in cards["personal_cards"] if card["display_name"] == "Charlie")
        self.assertIn("Alice 跟进疫苗复盘", alice["markdown"])
        self.assertIn("Alice 负责产后护理 SOP 梳理", alice["markdown"])
        self.assertNotIn("Bob 负责饲料数据核对", alice["markdown"])
        self.assertIn("Bob 补齐采食数据", bob["markdown"])
        self.assertIn("Bob 负责饲料数据核对", bob["markdown"])
        self.assertNotIn("Alice 负责产后护理 SOP 梳理", charlie["markdown"])
        self.assertNotIn("Bob 负责饲料数据核对", charlie["markdown"])
        self.assertTrue(charlie["personalization"]["is_fallback"])
        self.assertGreaterEqual(alice["personalization"]["ledger_owned"], 1)
        self.assertFalse(alice["personalization"]["is_fallback"])

    def test_prebrief_job_refreshes_calendar_attendees_before_sending(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = temp_cfg(tmp)
            event = {"event_id": "evt_1", "event_organizer": {"user_id": "ou_host"}}
            entry = {"attendees": [{"type": "user", "user_id": "ou_old", "display_name": "旧参会人"}]}
            calendar_attendees = [
                {"type": "chat", "chat_id": "oc_alpha"},
                {"type": "user", "user_id": "ou_host", "display_name": "主持人"},
                {"type": "user", "user_id": "ou_guest", "display_name": "嘉宾"},
            ]
            with patch("send_prebrief_job.list_event_attendees", return_value=calendar_attendees), patch(
                "common.chat_members", return_value=[{"member_id": "ou_guest", "name": "群内嘉宾"}]
            ):
                result = send_prebrief_job.resolve_send_attendees(cfg, event, entry, dry_run=False)
        self.assertEqual(result["source"], "calendar")
        self.assertEqual([item["user_id"] for item in result["attendees"]], ["ou_host", "ou_guest"])
        self.assertTrue(result["attendees"][0]["is_organizer"])
        self.assertEqual(result["attendees"][1]["display_name"], "嘉宾")

    def test_post_meeting_simulation_requires_testing_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = temp_cfg(tmp)
            state_path = Path(cfg["state_path"])
            now = common.now_in_tz(cfg["timezone"])
            state = {
                "version": 2,
                "meetings": {
                    "m1": {
                        "key": "m1",
                        "route_id": "alpha",
                        "status": "scheduled",
                        "event": {
                            "event_id": "evt_1",
                            "summary": "模拟纪要门禁",
                            "start_time": {"timestamp": str(int((now - timedelta(hours=1)).timestamp()))},
                            "end_time": {"timestamp": str(int((now - timedelta(minutes=30)).timestamp()))},
                        },
                    }
                },
            }
            state_path.parent.mkdir(parents=True, exist_ok=True)
            state_path.write_text(json.dumps(state), encoding="utf-8")
            result = post_meeting_job.run_job(cfg, "m1", simulate=True, dry_run=False)
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "simulated_minutes_disabled")

    def test_post_meeting_fetches_meeting_note_tokens_from_vc_notes(self):
        payload = {
            "data": {
                "notes": [
                    {
                        "calendar_event_id": "evt_1",
                        "meeting_notes": ["AbCdEfGhIjKlMnOpQrStUvWx"],
                    }
                ]
            }
        }
        with patch("post_meeting_job.run_cmd", return_value=payload), patch(
            "post_meeting_job.fetch_doc",
            return_value={"title": "会后智能纪要", "content": "## 摘要\n确认采用自动化会后总结。\n## Action Items\n负责人: Alice 跟进稳定性验证。"},
        ):
            result = post_meeting_job.discover_feishu_minutes(
                temp_cfg(tempfile.mkdtemp()),
                "m1",
                {
                    "event_id": "evt_1",
                    "summary": "自动纪要验证",
                    "start_time": {"timestamp": "1777600000"},
                    "end_time": {"timestamp": "1777600300"},
                },
            )
        self.assertEqual(result["status"], "found")
        self.assertIn("自动化会后总结", result["text"])
        self.assertEqual(result["attempts"][0]["meeting_note_tokens"], ["AbCdEfGhIjKlMnOpQrStUvWx"])

    def test_post_meeting_waits_and_reschedules_before_asking_for_minutes(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = temp_cfg(tmp)
            state_path = Path(cfg["state_path"])
            now = common.now_in_tz(cfg["timezone"])
            end = now - timedelta(minutes=1)
            start = end - timedelta(minutes=30)
            state = {
                "version": 2,
                "meetings": {
                    "m1": {
                        "key": "m1",
                        "route_id": "alpha",
                        "goal": "验证纪要重试",
                        "status": "scheduled",
                        "post_meeting_delay_minutes": 5,
                        "event": {
                            "event_id": "evt_1",
                            "summary": "会后纪要验证",
                            "start_time": {"timestamp": str(int(start.timestamp()))},
                            "end_time": {"timestamp": str(int(end.timestamp()))},
                        },
                    }
                },
            }
            state_path.parent.mkdir(parents=True, exist_ok=True)
            state_path.write_text(json.dumps(state), encoding="utf-8")
            with patch("post_meeting_job.discover_feishu_minutes", return_value={"status": "not_found", "text": "", "source": ""}), patch(
                "post_meeting_job.sync_post_jobs", return_value={"ok": True, "results": []}
            ) as sync_mock:
                result = post_meeting_job.run_job(cfg, "m1", dry_run=False)
            saved = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "minutes pending")
        self.assertEqual(saved["meetings"]["m1"]["post_meeting"]["status"], "waiting_for_minutes")
        self.assertIn("next_retry_at", saved["meetings"]["m1"]["post_meeting"])
        sync_mock.assert_called_once()


if __name__ == "__main__":
    unittest.main()
