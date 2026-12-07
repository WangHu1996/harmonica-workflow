import csv
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from core import project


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
        from exports.midi import project_midi_bytes

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            doc = out / "notes.json"
            midi = out / "melody.mid"
            table = out / "notes.csv"
            self.assertFalse(project.read_calibrated(out))
            data = {"notes": [{"phrase": 2, "start": .5, "end": .75, "pitch": 60},
                              {"phrase": 5, "start": 1., "end": 1.5, "pitch": 64}],
                    "duration": 2., "beat_seconds": .5, "calibrated_phrases": [2]}
            doc.write_text(json.dumps(data), encoding="utf-8")
            midi.write_bytes(b"previous MIDI")
            self.assertFalse(project.read_calibrated(out))
            self.assertFalse(project.set_calibrated(out, True))
            self.assertEqual(json.loads(doc.read_text(encoding="utf-8")), data)
            self.assertEqual(midi.read_bytes(), b"previous MIDI")
            data["calibrated_phrases"].append(5)
            doc.write_text(json.dumps(data), encoding="utf-8")
            self.assertTrue(project.set_calibrated(out, True))
            self.assertTrue(project.read_calibrated(out))
            self.assertEqual(project.read_project(doc)["format_version"], "v1.0")
            self.assertEqual(midi.read_bytes(), project_midi_bytes(data))
            self.assertFalse(table.exists())
            self.assertTrue(project.set_calibrated(out, False))
            self.assertEqual(project.read_calibration(out), (False, True))
            self.assertEqual(project.read_project(doc)["format_version"], "v1.0")
            self.assertEqual(midi.read_bytes(), project_midi_bytes(data))
            self.assertFalse(table.exists())

    def test_csv_export_uses_the_latest_saved_notes(self):
        from core.workflow import export_notes_csv, write_json

        with tempfile.TemporaryDirectory() as tmp:
            doc = Path(tmp) / "notes.json"
            table = doc.with_suffix(".csv")
            data = {"notes": [{"phrase": 2, "label": "1", "start": .5, "end": .75,
                              "pitch": 60, "backing_pitch": 62}], "calibrated_phrases": [2]}
            write_json(doc, data)
            self.assertFalse(table.exists())
            self.assertEqual(export_notes_csv(doc), table)
            with table.open(encoding="utf-8-sig", newline="") as stream:
                original = next(csv.DictReader(stream))
            self.assertEqual(original["乐句"], "2")
            self.assertEqual(original["MIDI 音高"], "62")
            self.assertEqual(original["乐句校准"], "已确认")
            before = table.read_bytes()
            data["notes"][0]["start"] = .625
            write_json(doc, data)
            self.assertEqual(table.read_bytes(), before)
            saved = doc.read_bytes()
            export_notes_csv(doc)
            with table.open(encoding="utf-8-sig", newline="") as stream:
                self.assertEqual(next(csv.DictReader(stream))["起音（秒）"], "0.625")
            self.assertEqual(doc.read_bytes(), saved)

    def test_failed_calibration_save_preserves_existing_midi(self):
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            doc = out / "notes.json"
            midi = out / "melody.mid"
            data = {"notes": [{"phrase": 1, "start": .5, "end": .75, "pitch": 60}],
                    "duration": 2., "calibrated_phrases": [1]}
            doc.write_text(json.dumps(data), encoding="utf-8")
            midi.write_bytes(b"previous MIDI")
            with patch("core.workflow.write_json", side_effect=OSError("write failed")):
                self.assertFalse(project.set_calibrated(out, True))
            self.assertFalse(project.read_calibrated(out))
            self.assertEqual(midi.read_bytes(), b"previous MIDI")

    def test_compact_project_drops_unused_fields_and_keeps_calibration(self):
        data = {"calibrated": True, "manually_reviewed": [2], "review_notes": [1],
                "version": 1, "notation": "compact", "original_duration": 8.,
                "alignment_anchors": [[1., 2.]], "original_to_backing_map": [[0., 1.], [1., 2.]],
                "layout": {"font_size": 60, "note_advance": .9}, "notes": [
                    {"phrase": 2, "original_start": 1., "original_end": 1.5, "start": 2., "pitch_match": .4},
                    {"phrase": 5, "pitch": 60, "backing_pitch": 60, "score_start": 3., "start": 4.},
                    {"phrase": 2, "pitch": 62, "backing_pitch": 65, "beat_start": 10., "start": 6.},
                ]}
        cleaned = project.compact_project(data)
        self.assertEqual(cleaned, {
            "format_version": "v1.0",
            "calibrated": True, "calibrated_phrases": [2, 5, 6], "timing_edited": True,
            "original_to_backing_map": [[0., 1.], [1., 2.]], "layout": {"font_size": 60}, "notes": [
                {"phrase": 2, "start": 2.},
                {"phrase": 5, "pitch": 60, "start": 4.},
                {"phrase": 6, "pitch": 62, "backing_pitch": 65, "beat_start": 10., "start": 6.},
            ],
        })
        self.assertEqual(project.compact_project(cleaned), cleaned)

    def test_unsupported_format_cannot_be_rewritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            doc = out / "notes.json"
            payload = b'{"format_version": "v2.0", "notes": []}'
            doc.write_bytes(payload)
            with self.assertRaisesRegex(ValueError, "v2.0"):
                project.read_project(doc)
            self.assertFalse(project.set_calibrated(out, False))
            self.assertEqual(doc.read_bytes(), payload)

    def test_timing_changes_clear_confirmation(self):
        from web.review import apply_calibration

        original = [{"phrase": 1, "start": 0.}, {"phrase": 2, "start": 1.}]
        data = {"notes": [original[0], {"phrase": 2, "start": 1.25}],
                "calibrated": True, "calibrated_phrases": [1, 2]}
        with self.assertRaisesRegex(ValueError, "确认所有乐句"):
            apply_calibration(data, {"calibrated": True}, original, False)
        apply_calibration(data, {}, original, False)
        self.assertEqual(data["calibrated_phrases"], [1])
        self.assertFalse(data["calibrated"])
        self.assertTrue(data["timing_edited"])
        apply_calibration(data, {"calibrated_phrases": [1, 2], "calibrated": True}, data["notes"], False)
        self.assertTrue(data["calibrated"])
        apply_calibration(data, {}, data["notes"], True)
        self.assertEqual(data["calibrated_phrases"], [])
        self.assertFalse(data["calibrated"])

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
