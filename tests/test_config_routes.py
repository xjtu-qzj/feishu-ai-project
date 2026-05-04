import sys
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "lark-meeting-copilot" / "scripts"))

import common  # noqa: E402


class ConfigRoutesTest(unittest.TestCase):
    def test_v1_config_migrates_default_chat_to_control_and_route(self):
        cfg = {
            "version": 1,
            "calendar_id": "primary",
            "delivery": {"default_chat_id": "oc_legacy", "send_group_card": True, "send_personal_cards": True},
            "knowledge": {"root_folder_token": "fld_1", "max_search_results": 3, "max_doc_chars": 1000},
            "task": {"enabled": True, "tasklist_guid": "tasklist_1"},
            "ledger": {"enabled": True, "base_token": "base_1", "table_id": "tbl_1"},
            "state_path": "/tmp/state.json",
        }
        common.apply_runtime_defaults(cfg)
        self.assertEqual(cfg["version"], 2)
        self.assertEqual(cfg["fallback"]["control_chat_id"], "oc_legacy")
        self.assertNotIn("default_chat_id", cfg["delivery"])
        self.assertFalse(cfg["delivery"]["fallback_to_group"])
        self.assertEqual(cfg["routes"][0]["delivery"]["group_chat_id"], "")
        self.assertEqual(cfg["routes"][0]["knowledge"]["drive_folder_tokens"], ["fld_1"])

    def test_explicit_route_tag_wins(self):
        cfg = common.default_config()
        cfg["routes"] = [
            common.route_template("alpha", "Alpha"),
            common.route_template("beta", "Beta"),
        ]
        event = {"summary": "普通会议", "description": "#route:beta\n讨论上线"}
        result = common.resolve_route(cfg, event, [])
        self.assertEqual(result["status"], "matched")
        self.assertEqual(result["route_id"], "beta")
        self.assertEqual(result["reason"], "explicit_route_tag")

    def test_tied_routes_are_ambiguous(self):
        cfg = common.default_config()
        one = common.route_template("one")
        two = common.route_template("two")
        one["match"]["title_regex"] = "评审"
        two["match"]["title_regex"] = "评审"
        cfg["routes"] = [one, two]
        result = common.resolve_route(cfg, {"summary": "项目评审", "description": ""}, [])
        self.assertEqual(result["status"], "ambiguous")

    def test_title_regex_only_needs_confirmation(self):
        cfg = common.default_config()
        route = common.route_template("openclaw")
        route["match"]["title_regex"] = "OpenClaw|飞书|会议助手|知识库"
        cfg["routes"] = [route]
        result = common.resolve_route(cfg, {"summary": "OpenClaw 全新主题讨论", "description": ""}, [])
        self.assertEqual(result["status"], "needs_confirmation")
        self.assertEqual(result["route_id"], "openclaw")
        self.assertEqual(result["reason"], "weak_route_match_requires_confirmation")

    def test_required_tag_auto_matches_route(self):
        cfg = common.default_config()
        route = common.route_template("openclaw")
        route["match"]["title_regex"] = "OpenClaw|飞书|会议助手|知识库"
        route["match"]["required_tags"] = ["#OpenClaw会议助手"]
        cfg["routes"] = [route]
        result = common.resolve_route(cfg, {"summary": "OpenClaw 周会", "description": "#OpenClaw会议助手"}, [])
        self.assertEqual(result["status"], "matched")
        self.assertEqual(result["route_id"], "openclaw")

    def test_docs_search_without_route_does_not_call_lark(self):
        cfg = common.default_config()
        cfg["knowledge"]["allow_global_search"] = False
        with patch("common.lark") as mocked:
            self.assertEqual(common.docs_search(cfg, "项目", 5), [])
            mocked.assert_not_called()

    def test_docs_search_with_drive_mode_uses_drive_scope(self):
        cfg = common.default_config()
        route = common.route_template("alpha")
        route["knowledge"]["mode"] = "drive"
        route["knowledge"]["drive_folder_tokens"] = ["fld_1"]
        payload = {
            "data": {
                "results": [
                    {
                        "result_meta": {"url": "https://tenant.feishu.cn/docx/doc_1", "doc_types": "DOCX", "token": "doc_1"},
                        "title_highlighted": "项目资料",
                    }
                ]
            }
        }
        with patch("common.lark", return_value=payload) as mocked:
            results = common.docs_search(cfg, "项目", 5, route=route)
            self.assertEqual(results[0]["source"], "route_scoped_search")
            args = mocked.call_args.args
            self.assertIn("--folder-tokens", args)

    def test_docs_search_with_iwiki_mode_uses_wiki_scope(self):
        cfg = common.default_config()
        route = common.route_template("alpha")
        route["knowledge"]["mode"] = "iwiki"
        route["knowledge"]["drive_folder_tokens"] = ["fld_1"]
        route["knowledge"]["wiki_space_ids"] = ["sp_1"]
        payload = {
            "data": {
                "results": [
                    {
                        "result_meta": {"url": "https://tenant.feishu.cn/wiki/node_1", "doc_types": "DOCX", "token": "node_1"},
                        "title_highlighted": "项目资料",
                    }
                ]
            }
        }
        with patch("common.lark", return_value=payload) as mocked:
            results = common.docs_search(cfg, "项目", 5, route=route)
            self.assertEqual(results[0]["source"], "route_scoped_search")
            args = mocked.call_args.args
            self.assertIn("--space-ids", args)
            self.assertNotIn("--folder-tokens", args)

    def test_route_template_has_standard_iwiki_nodes(self):
        route = common.route_template("alpha", "Alpha")
        knowledge = route["knowledge"]
        self.assertEqual(knowledge["mode"], "iwiki")
        for key in [
            "wiki_home_node_token",
            "wiki_meetings_node_token",
            "wiki_materials_node_token",
            "wiki_memory_node_token",
            "wiki_ledger_node_token",
        ]:
            self.assertIn(key, knowledge)

    def test_add_chat_members_uses_open_id_member_create(self):
        cfg = common.default_config()
        with patch("common.lark", return_value={"ok": True}) as mocked:
            result = common.add_chat_members(cfg, chat_id="oc_1", user_ids=["ou_b", "ou_a", "not_user", "ou_a"])
        self.assertTrue(result["ok"])
        args = mocked.call_args.args
        self.assertIn("chat.members", args)
        self.assertIn("create", args)
        arg_text = "\n".join(str(item) for item in args)
        self.assertIn('"chat_id": "oc_1"', arg_text)
        self.assertIn('"id_list": ["ou_a", "ou_b"]', arg_text)


if __name__ == "__main__":
    unittest.main()
