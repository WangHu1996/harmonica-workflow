import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import tempfile
from contextlib import redirect_stdout
import io
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from audio.pitch_only import read_compact
from core import workflow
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
        (self.root / workflow.STYLE_PREVIEW).touch()
        score, original, backing, background = _assets(self.args())
        self.assertEqual(score.name, "歌曲.txt")
        self.assertEqual(original.name, "原曲.mp3")
        self.assertEqual(backing.name, "伴奏.mp3")
        # 曲谱扫描件不能顶掉封面，简谱 GIF 不在图片扩展名内。
        self.assertEqual(background.name, "封面.png")

    def test_new_project_defaults_to_the_song_folder(self):
        (self.root / "封面.png").unlink()
        (self.root / workflow.STYLE_PREVIEW).touch()
        args = self.args(out=None, bpm=None)
        with patch.object(workflow, "_generate") as generate:
            workflow.run(args)
        self.assertEqual(generate.call_args.args[-1], self.root.resolve())
        self.assertIsNone(generate.call_args.args[1][-1])

    def test_explicit_background(self):
        *_, background = _assets(self.args(background=Path("吉他谱1.jpg")))
        self.assertEqual(background.name, "吉他谱1.jpg")

    def test_single_recording_is_used_for_both(self):
        (self.root / "伴奏.mp3").unlink()
        score, original, backing, background = _assets(self.args())
        self.assertEqual(backing, original)

    def test_compact_score_respects_grouped_and_nested_octaves(self):
        score = self.root / "歌曲.txt"
        score.write_text("(#66#6)22 （12（#6））[1]", encoding="utf-8")
        self.assertEqual([note["pitch"] for note in read_compact(score)], [58, 57, 58, 62, 62, 48, 50, 46, 72])

    def test_whole_sharp_applies_to_accidentals_and_octaves(self):
        score = self.root / "歌曲.txt"
        score.write_text("全程#\n\n3(6) b3 #4 [1]", encoding="utf-8")
        notes = read_compact(score)
        self.assertEqual([(n["pitch"], n["label"]) for n in notes],
                         [(65, "4"), (58, "(#6)"), (64, "3"), (67, "5"), (73, "[#1]")])
        self.assertEqual({n["phrase"] for n in notes}, {3})

    def test_guarded_midi_replacement_backs_up_existing_outputs_and_locks_calibrated(self):
        out = self.root / "自动出谱"
        out.mkdir()
        args = self.args(out=out, midi_write="new", bpm=None, source_shift=None,
                         reanalyze=False, no_video=True)
        original_assets = {name: f"旧文件：{name}".encode() for name in ("melody.mid", "score.ass")}
        for name, data in original_assets.items():
            (out / name).write_bytes(data)
        doc = out / "notes.json"
        sheet, original, backing, background = _assets(args)
        data = dict(duration=2., beat_seconds=.5, beat_phase=0., source_shift=0, rhythm_zero=0.,
                    original=str(original), backing=str(backing), background=str(background),
                    auto_inputs=dict(files=[workflow._fingerprint(p) for p in (sheet, original, backing, background)],
                                     bpm=None, source_shift=None),
                    notes=[dict(pitch=60, label="1", phrase=1, start=.5, end=1., beat_start=1., beats=1.)])
        workflow.write_project(doc, data)
        original_assets[doc.name] = doc.read_bytes()
        with patch.object(workflow, "LOG_PATH", [None]), redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(ValueError, "确认备份"):
                workflow.run(args)
            self.assertFalse((out / "backups").exists())
            args.midi_write = "replace"
            workflow.run(args)
            backup, = (out / "backups").glob("midi-*")
            for name, content in original_assets.items():
                self.assertEqual((backup / name).read_bytes(), content)
            self.assertTrue((out / "melody.mid").read_bytes().startswith(b"MThd"))

            before = {name: (out / name).read_bytes() for name in original_assets}
            sheet.write_text("5", encoding="utf-8")
            corrected = dict(data, notes=[{**data["notes"][0], "pitch": 67, "label": "5"}])
            refresh = self.args(out=out, midi_write="replace", bpm=None, source_shift=None,
                                reanalyze=False, no_video=True)
            with patch.object(workflow, "align_recordings", return_value=(corrected, .7)) as alignment:
                workflow.run(refresh)
            alignment.assert_called_once()
            self.assertEqual(workflow.read_project(doc)["notes"][0]["pitch"], 67)
            backups = set((out / "backups").iterdir())
            updated_backup, = backups - {backup}
            for name, content in before.items():
                self.assertEqual((updated_backup / name).read_bytes(), content)

            workflow.write_project(doc, {**data, "calibrated": True, "calibrated_phrases": [1]})
            calibrated = doc.read_bytes()
            with self.assertRaisesRegex(ValueError, "已校准"):
                workflow.run(args)
            self.assertEqual(doc.read_bytes(), calibrated)
            self.assertEqual(set((out / "backups").iterdir()), backups)


if __name__ == "__main__":
    unittest.main()
