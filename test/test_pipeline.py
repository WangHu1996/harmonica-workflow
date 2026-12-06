import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

SOURCE = ROOT / "local" / "Dear Friends"
SONG = SOURCE / "「白色相簿2」Dear Friends 原曲.mp3"
CHART = SOURCE / "「白色相簿2」Dear Friends.txt"


class PipelineSmokeTest(unittest.TestCase):
    """用 Dear Friends 的 12 秒片段跑一遍导出，确认产物齐全。"""

    def setUp(self):
        from subtitles import ffmpeg
        self.ffmpeg = ffmpeg()
        if not SONG.exists() or not CHART.exists():
            self.skipTest("样例歌曲不存在")
        self.work = Path(tempfile.mkdtemp(prefix="harmonica_smoke_"))

    def tearDown(self):
        shutil.rmtree(self.work, ignore_errors=True)

    def test_exports(self):
        song = self.work / "片段"
        song.mkdir()
        (song / "原曲.mp3").write_bytes(self._cut(SONG, 20))
        lines = [line for line in CHART.read_text(encoding="utf-8-sig").splitlines() if line.strip()]
        (song / "片段.txt").write_text("\n".join(lines[:4]) + "\n", encoding="utf-8")

        out = self.work / "out"
        env = {**os.environ, "PYTHONIOENCODING": "utf-8", "FFMPEG": self.ffmpeg}
        result = subprocess.run(
            [sys.executable, str(ROOT / "src" / "harmonica.py"), "auto", str(song),
             "--out", str(out), "--no-video", "--export", "jianpu,alpha", "--fps", "10"],
            capture_output=True, text=True, encoding="utf-8", env=env, cwd=str(ROOT), timeout=600)
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])

        self.assertTrue((out / "notes.json").is_file())
        self.assertTrue((out / "run.log").is_file())
        pdf = list(out.glob("* 简谱.pdf"))
        self.assertTrue(pdf, "缺少简谱 PDF")
        frames = list((out / "片段 PNG序列").glob("*.png")) if (out / "片段 PNG序列").is_dir() else []
        self.assertGreaterEqual(len(frames), 150, f"PNG 帧数不足：{len(frames)}")

    def _cut(self, source, seconds):
        target = self.work / "cut.mp3"
        subprocess.run([self.ffmpeg, "-v", "error", "-y", "-t", str(seconds), "-i", str(source),
                        "-c:a", "libmp3lame", "-q:a", "4", str(target)], check=True)
        return target.read_bytes()


if __name__ == "__main__":
    unittest.main()
