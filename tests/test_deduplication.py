import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "studio"))
import app as studio_app


class DuplicateProtectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.old = {
            "PROJECTS": studio_app.PROJECTS,
            "CONTENT_REGISTRY_FILE": studio_app.CONTENT_REGISTRY_FILE,
            "UPLOAD_RESERVATIONS_FILE": studio_app.UPLOAD_RESERVATIONS_FILE,
        }
        studio_app.PROJECTS = root / "projects"
        studio_app.PROJECTS.mkdir()
        studio_app.CONTENT_REGISTRY_FILE = root / "settings" / "content_history.json"
        studio_app.UPLOAD_RESERVATIONS_FILE = root / "settings" / "upload_reservations.json"

    def tearDown(self):
        for key, value in self.old.items():
            setattr(studio_app, key, value)
        self.tmp.cleanup()

    def sample_story(self):
        return {
            "title": "เรื่องทดสอบ",
            "shots": [
                {"say": "คืนหนึ่งมีเสียงเคาะประตูสามครั้ง"},
                {"say": "แต่เมื่อเปิดออกกลับไม่พบใครอยู่ตรงนั้น"},
                {"say": "เสียงเดิมดังขึ้นจากด้านหลังแทน"}
            ]
        }

    def test_same_spoken_story_is_blocked_across_projects(self):
        story = self.sample_story()
        studio_app.record_story_content("เรื่องแรก", story, "project_one")
        duplicate = studio_app.find_story_duplicate(
            story, "หัวข้อชื่อใหม่", exclude_project="project_two"
        )
        self.assertIsNotNone(duplicate)
        self.assertEqual(duplicate["reason"], "บทพูดซ้ำ")
        self.assertEqual(duplicate["project_id"], "project_one")

    def test_topic_history_remains_after_topic_is_removed_from_queue(self):
        studio_app.record_story_content("ตำนานบ้านร้าง", self.sample_story(), "project_one")
        labels = studio_app.known_topic_labels({"topics": []})
        self.assertIn("ตำนานบ้านร้าง", labels)
        self.assertEqual(
            studio_app.topic_is_duplicate("ตำนานบ้านร้าง", labels),
            "ตำนานบ้านร้าง"
        )

    def test_script_fingerprint_ignores_spaces_and_punctuation(self):
        first = {"shots": [{"say": "เสียงเคาะประตู... ดังสามครั้ง!"}]}
        second = {"shots": [{"say": "เสียงเคาะประตู ดังสามครั้ง"}]}
        self.assertEqual(
            studio_app._story_fingerprint(first)[0],
            studio_app._story_fingerprint(second)[0]
        )

    def test_video_hash_uses_file_bytes(self):
        path = Path(self.tmp.name) / "clip.mp4"
        path.write_bytes(b"same-video-bytes")
        first = studio_app._file_sha256(path)
        path.write_bytes(b"same-video-bytes")
        self.assertEqual(first, studio_app._file_sha256(path))
        path.write_bytes(b"different-video-bytes")
        self.assertNotEqual(first, studio_app._file_sha256(path))


if __name__ == "__main__":
    unittest.main()
