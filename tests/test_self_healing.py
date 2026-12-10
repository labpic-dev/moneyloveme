import json
import tempfile
import unittest
from pathlib import Path
from self_healing import inspect_project, repair_project

class SelfHealingTests(unittest.TestCase):
    def make_project(self, root, story):
        project = Path(root) / "project"
        (project / "work").mkdir(parents=True)
        (project / "story.json").write_text(json.dumps(story), encoding="utf-8")
        return project

    def test_repairs_only_known_pose_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as root:
            project = self.make_project(root, {"shots":[{"who":["host:calm:type::front","host:calm:write::front","host:calm:type::side"]}]})
            report = repair_project(project)
            self.assertEqual(report["repair_count"], 2)
            self.assertTrue(report["backup_created"])
            self.assertTrue(report["after"]["healthy"])
            story = json.loads((project / "story.json").read_text(encoding="utf-8"))
            self.assertEqual(story["shots"][0]["who"], ["host:calm:type::", "host:calm:write::", "host:calm:type::side"])
            self.assertEqual(repair_project(project)["repair_count"], 0)
            self.assertTrue(list((project / "work").glob("story-before-self-heal-*.json")))

    def test_invalid_json_is_not_modified(self):
        with tempfile.TemporaryDirectory() as root:
            project = Path(root) / "project"
            (project / "work").mkdir(parents=True)
            source = project / "story.json"
            source.write_text("{broken", encoding="utf-8")
            with self.assertRaises(RuntimeError):
                repair_project(project)
            self.assertEqual(source.read_text(encoding="utf-8"), "{broken")

    def test_missing_story_is_reported_and_not_guessed(self):
        with tempfile.TemporaryDirectory() as root:
            project = Path(root) / "project"
            project.mkdir()
            self.assertFalse(inspect_project(project)["healthy"])
            with self.assertRaises(RuntimeError):
                repair_project(project)

if __name__ == "__main__":
    unittest.main()
