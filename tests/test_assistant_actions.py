import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "studio"))
from unittest.mock import patch

import app as studio_app


class AssistantActionTests(unittest.TestCase):
    def test_parse_edit_command_plan(self):
        plan = studio_app.parse_assistant_plan(
            '{"action":"edit_story","instruction":"เพิ่มจุดหักมุมตอนท้าย","project_id":"project_123"}'
        )
        self.assertEqual(plan["action"], "edit_story")
        self.assertEqual(plan["instruction"], "เพิ่มจุดหักมุมตอนท้าย")

    def test_parse_render_and_voice_actions(self):
        for action in ("render", "voice", "rename_project"):
            value = {"action": action}
            if action == "rename_project":
                value["name"] = "ชื่อใหม่"
            plan = studio_app.parse_assistant_plan(__import__("json").dumps(value))
            self.assertEqual(plan["action"], action)

    def test_reject_unapproved_ai_action(self):
        with self.assertRaises(ValueError):
            studio_app.parse_assistant_plan('{"action":"run_shell","command":"rm -rf"}')

    def test_edit_plan_targets_selected_project(self):
        with patch.object(studio_app, "assistant_chat", return_value={"job_id": "job123"}) as execute:
            result = studio_app.execute_assistant_plan(
                {"action": "edit_story", "instruction": "ทำให้บทกระชับขึ้น"},
                project_id="project_selected"
            )
        self.assertEqual(result["job_id"], "job123")
        execute.assert_called_once_with(
            "แก้บท ทำให้บทกระชับขึ้น",
            project_id="project_selected",
            record_user=False
        )

    def test_chat_plan_is_only_a_reply_not_a_fake_action(self):
        with patch.object(studio_app, "load_assistant_state", return_value={"messages": []}) as load, \
             patch.object(studio_app, "save_assistant_state") as save:
            result = studio_app.execute_assistant_plan({"action": "chat", "reply": "สวัสดีครับ"})
        self.assertEqual(result["reply"], "สวัสดีครับ")
        save.assert_called_once()


if __name__ == "__main__":
    unittest.main()
