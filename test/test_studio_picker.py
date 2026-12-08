import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from web import studio
from exports import subtitles
from exports.jianpu import font, render_file
from exports.subtitles import available_score_fonts, make_ass, score_typeface


class StudioPickerTests(unittest.TestCase):
    def test_song_picker_defaults_to_project_root_without_a_song(self):
        self.assertEqual(studio.picker_start("folder", "", ""), (studio.APP_ROOT, ""))

    def test_picker_resolves_relative_assets_and_uncreated_output(self):
        with tempfile.TemporaryDirectory() as temporary:
            song = Path(temporary).resolve()
            assets = song / "素材"
            assets.mkdir()
            (assets / "口琴谱.txt").touch()
            self.assertEqual(studio.picker_start("score", "素材/口琴谱.txt", str(song)), (assets, "口琴谱.txt"))
            self.assertEqual(studio.picker_start("out", "素材/输出/新目录", str(song)), (assets, ""))

    def test_windows_picker_returns_selection_and_cancellation(self):
        with tempfile.TemporaryDirectory() as temporary, patch.object(studio, "os", SimpleNamespace(name="nt")), \
                patch.object(studio.subprocess, "run") as run:
            run.return_value.stdout = b'"E:/song/score.txt"'
            self.assertEqual(studio.pick_path("score", "", temporary), {"path": "E:/song/score.txt"})
            self.assertEqual(run.call_args.args[0][-1], ".txt")
            run.return_value.stdout = b"null"
            self.assertEqual(studio.pick_path("folder", "", temporary), {"path": None})

    def test_native_unavailable_retains_web_browser(self):
        with tempfile.TemporaryDirectory() as temporary, patch.object(studio, "os", SimpleNamespace(name="nt")), \
                patch.object(studio.subprocess, "run", side_effect=subprocess.CalledProcessError(1, "picker")):
            self.assertEqual(studio.pick_path("out", "", temporary), {"directory": str(Path(temporary).resolve())})

    def test_midi_without_timing_file_is_detected(self):
        with tempfile.TemporaryDirectory() as temporary:
            out = Path(temporary).resolve() / "out"
            out.mkdir()
            (out / "melody.mid").touch()
            state = studio.Studio(temporary).snapshot()
            self.assertEqual(state["fields"]["out"], str(out))
            self.assertTrue(state["midi"])
            self.assertFalse(state["ready"])
            self.assertIsNone(state["review"])


class StudioExportTests(unittest.TestCase):
    project = dict(duration=2., notes=[
        {"pitch": 60, "label": "1", "phrase": 1, "start": .5, "end": 1., "beat_start": 1., "beats": 1.}
    ])

    def test_export_typeface_is_used_in_ass(self):
        for key in available_score_fonts():
            ass = make_ass(self.project, 2., 160, {"score_font": key})
            self.assertIn(f"Style: Notes,{score_typeface(key)[0]},", ass)

    def test_bundled_liberation_bold_is_available_outside_windows(self):
        with patch.object(subtitles, "os", SimpleNamespace(name="posix")):
            self.assertEqual(available_score_fonts()["liberation"], "Liberation Sans Bold")
            family, path = score_typeface("liberation")
            self.assertEqual(font(60, path).getname(), (family, "Bold"))
            project = {**self.project, "notes": [{**self.project["notes"][0], "pitch": 61, "label": "b2"}]}
            ass = make_ass(project, 2., 160, {"score_font": "liberation"})
            flats = [line for line in ass.splitlines() if line.endswith("}♭")]
            self.assertTrue(flats)
            self.assertTrue(all(r"\fnNoto Sans CJK SC" in line for line in flats))

    def test_pdf_only_does_not_create_png_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            doc = root / "notes.json"
            doc.write_text(json.dumps(self.project), encoding="utf-8")
            paths = render_file(doc, root, "样例", pdf=True, png=False)
            self.assertEqual([path.suffix for path in paths], [".pdf"])
            self.assertTrue(paths[0].read_bytes().startswith(b"%PDF-"))
            self.assertEqual(list(root.glob("*.png")), [])
