import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import project


class ProjectHelpersTest(unittest.TestCase):
    def test_song_name(self):
        self.assertEqual(project.song_name("可不可以", r"E:\songs\可不可以"), "可不可以")
        self.assertEqual(project.song_name("  ", r"E:\songs\可不可以"), "可不可以")
        self.assertEqual(project.song_name("", ""), "未命名")

    def test_output_dir(self):
        self.assertEqual(project.output_dir(r"E:\songs\A", r"E:\out"), Path(r"E:\out"))
        self.assertEqual(project.output_dir(r"E:\songs\A", ""),
                         Path(r"E:\songs\A") / "自动出谱")

    def test_calibrated_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            self.assertFalse(project.read_calibrated(out))
            (out / "notes.json").write_text(json.dumps({"notes": []}), encoding="utf-8")
            self.assertFalse(project.read_calibrated(out))
            self.assertTrue(project.set_calibrated(out, True))
            self.assertTrue(project.read_calibrated(out))
            self.assertTrue(project.set_calibrated(out, False))
            self.assertFalse(project.read_calibrated(out))

    def test_last_folder(self):
        original = project.LAST_FILE
        with tempfile.TemporaryDirectory() as tmp:
            project.LAST_FILE = Path(tmp) / ".last.json"
            try:
                self.assertEqual(project.load_last(), "")
                self.assertTrue(project.save_last(r"E:\songs\A"))
                self.assertEqual(project.load_last(), r"E:\songs\A")
            finally:
                project.LAST_FILE = original


if __name__ == "__main__":
    unittest.main()
