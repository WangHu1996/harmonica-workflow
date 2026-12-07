import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from core.workflow import _assets


class WorkflowAssetTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name)
        for name in ("歌曲.txt", "原曲.mp3", "伴奏.mp3", "封面.png", "吉他谱1.jpg", "简谱.gif"):
            (self.root / name).write_bytes(b"")

    def tearDown(self):
        self.folder.cleanup()

    def args(self, **overrides):
        base = dict(folder=self.root, score=None, original=None, backing=None, background=None,
                    no_quantize=False)
        base.update(overrides)
        return SimpleNamespace(**base)

    def test_cover_and_tracks_are_detected(self):
        score, original, backing, background = _assets(self.args())
        self.assertEqual(score.name, "歌曲.txt")
        self.assertEqual(original.name, "原曲.mp3")
        self.assertEqual(backing.name, "伴奏.mp3")
        # 曲谱扫描件不能顶掉封面，简谱 GIF 不在图片扩展名内。
        self.assertEqual(background.name, "封面.png")

    def test_explicit_background(self):
        *_, background = _assets(self.args(background=Path("吉他谱1.jpg")))
        self.assertEqual(background.name, "吉他谱1.jpg")

    def test_single_recording_is_used_for_both(self):
        (self.root / "伴奏.mp3").unlink()
        score, original, backing, background = _assets(self.args())
        self.assertEqual(backing, original)


if __name__ == "__main__":
    unittest.main()
