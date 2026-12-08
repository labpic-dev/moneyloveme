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


    def test_rename_project_updates_project_metadata(self):
        import json
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project_dir = root / "project_123"
            project_dir.mkdir()
            (project_dir / "project.json").write_text(
                json.dumps({"id": "project_123", "name": "ชื่อเก่า"}),
                encoding="utf-8"
            )
            with patch.object(studio_app, "PROJECTS", root), \
                 patch.object(studio_app, "list_projects", return_value=[
                     {"id": "project_123", "name": "ชื่อเก่า", "topic": "หัวข้อ", "story": False, "video": False}
                 ]):
                result = studio_app.execute_assistant_plan(
                    {"action": "rename_project", "name": "ชื่อใหม่"},
                    project_id="project_123"
                )
            saved = json.loads((project_dir / "project.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["name"], "ชื่อใหม่")
            self.assertEqual(result["project"]["name"], "ชื่อใหม่")

    def test_render_action_uses_selected_project(self):
        import json
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project_dir = root / "project_123"
            project_dir.mkdir()
            (project_dir / "project.json").write_text(
                json.dumps({"id": "project_123", "name": "งาน"}),
                encoding="utf-8"
            )
            (project_dir / "story.json").write_text('{"shots":[]}', encoding="utf-8")
            (project_dir / "work").mkdir()
            (project_dir / "work" / "timeline.json").write_text("{}", encoding="utf-8")
            (project_dir / "work" / "narration.wav").write_bytes(b"audio")
            with patch.object(studio_app, "PROJECTS", root), \
                 patch.object(studio_app, "list_projects", return_value=[
                     {"id": "project_123", "name": "งาน", "topic": "งาน", "story": True, "video": False}
                 ]), \
                 patch.object(studio_app, "run_job", return_value="render123") as run:
                result = studio_app.execute_assistant_plan(
                    {"action": "render"}, project_id="project_123"
                )
            self.assertEqual(result["job_id"], "render123")
            run.assert_called_once_with("render", "project_123")

    def test_edit_does_not_fall_back_to_another_project(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "project_empty").mkdir()
            with patch.object(studio_app, "PROJECTS", root), \
                 patch.object(studio_app, "list_projects", return_value=[
                    {"id": "project_empty", "name": "งานที่เลือก", "story": False, "video": False}
                 ]), patch.object(studio_app, "load_assistant_state", return_value={
                    "messages": [], "topics": [], "topic_status": {}, "schedule": {}
                 }), patch.object(studio_app, "save_assistant_state"):
                result = studio_app.assistant_chat(
                    "แก้บทให้สั้นลง", project_id="project_empty"
                )
        self.assertIn("ยังไม่มีบท", result["reply"])

    def test_chat_plan_is_only_a_reply_not_a_fake_action(self):
        with patch.object(studio_app, "load_assistant_state", return_value={"messages": []}) as load, \
             patch.object(studio_app, "save_assistant_state") as save:
            result = studio_app.execute_assistant_plan({"action": "chat", "reply": "สวัสดีครับ"})
        self.assertEqual(result["reply"], "สวัสดีครับ")
        save.assert_called_once()


if __name__ == "__main__":
    unittest.main()
