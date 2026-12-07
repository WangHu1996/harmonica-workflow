import csv
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from audio.evaluate_timing import f1, midi_notes

SONG = ROOT / "demo" / "sarabande"
REFERENCE_RATE = 44100  # MusicNet 标注坐标对应原始 WAV 采样率。


class PipelineSmokeTest(unittest.TestCase):
    def test_sarabande_midi_and_exports(self):
        with (SONG / "reference.csv").open(encoding="ascii", newline="") as stream:
            reference = [(int(row["note"]), int(row["start_time"]) / REFERENCE_RATE,
                          int(row["end_time"]) / REFERENCE_RATE) for row in csv.DictReader(stream)]
        with tempfile.TemporaryDirectory(prefix="harmonica_sarabande_") as directory:
            out = Path(directory)
            result = subprocess.run(
                [sys.executable, str(ROOT / "src" / "harmonica.py"), "auto", str(SONG),
                 "--out", str(out), "--no-video", "--export", "jianpu,alpha", "--fps", "10"],
                capture_output=True, text=True, encoding="utf-8", cwd=ROOT,
                env={**os.environ, "PYTHONIOENCODING": "utf-8"}, timeout=120)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

            predicted = midi_notes((out / "melody.mid").read_bytes())
            self.assertEqual([note[0] for note in predicted], [note[0] for note in reference])
            self.assertGreaterEqual(f1(predicted, reference, tolerance=.05), .90)
            self.assertGreaterEqual(f1(predicted, reference, check_end=True, tolerance=.10), .85)

            self.assertEqual(json.loads((out / "notes.json").read_text(encoding="utf-8"))["format_version"], "v1.0")
            self.assertTrue((out / "run.log").is_file())
            self.assertTrue(list(out.glob("* 简谱.pdf")))
            self.assertTrue(list(out.glob("* 简谱_*.png")))
            frames = list((out / "sarabande PNG序列").glob("*.png"))
            self.assertGreaterEqual(len(frames), 90)


if __name__ == "__main__":
    unittest.main()
