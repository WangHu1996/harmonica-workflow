from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from exports import jianpu


class JianpuPhraseTests(unittest.TestCase):
    @staticmethod
    def note(phrase, start, length, label="1", pitch=60):
        return dict(phrase=phrase, label=label, pitch=pitch, start=start/2, end=(start+length)/2,
                    beat_start=start, beats=length)

    def test_phrase_starts_new_row_after_rest_in_same_measure(self):
        data = {"notes": [self.note(4, 0, 3), self.note(9, 5.5, 1, "2", 62)]}
        with tempfile.TemporaryDirectory() as directory, patch.object(jianpu, "draw_line", wraps=jianpu.draw_line) as draw:
            pages = jianpu.render(data, directory)
            self.assertEqual(len(pages), 1)
            self.assertTrue(pages[0].is_file())
            first, second = [call.args for call in draw.call_args_list]
            self.assertEqual([first[-1], second[-1]], ["第 1 句", "第 2 句"])
            self.assertGreater(second[2], first[2])
            self.assertEqual([(bar, barline) for bar, _, barline in first[1]], [(0, True), (1, False)])
            rests = [symbol["beats"] for _, marks, _ in first[1] for symbol in marks if symbol["digit"] == "0"]
            self.assertEqual(rests, [1, 1.5])
            self.assertEqual(second[1][0][0], 1)
            self.assertEqual([symbol["digit"] for symbol in second[1][0][1]], ["2"])

    def test_cross_measure_tie_and_eighth_beat_phrase_gap(self):
        data = {"notes": [self.note(1, 3.5, 1), self.note(2, 4.625, 1, "2", 62)]}
        previous, following = list(jianpu.phrase_measures(data, 4, .5))
        self.assertTrue(previous[0][1][-1]["tie"])
        self.assertFalse(previous[1][1][0]["tie"])
        self.assertEqual(len(list(jianpu.measure_rows(previous, 3))), 2)
        self.assertEqual([symbol["beats"] for symbol in previous[1][1]], [.5, .125])
        self.assertEqual(following[0][0], previous[1][0])

    def test_projects_without_explicit_beats_keep_phrase_gap(self):
        notes = [self.note(1, 8, 2), self.note(2, 14, 1, "2", 62)]
        for note in notes:
            note.pop("beat_start")
            note.pop("beats")
        first, second = list(jianpu.phrase_measures({"notes": notes}, 4, .5))
        self.assertEqual(first[0][0], 0)
        self.assertEqual(second[0][0], 1)
        self.assertEqual(sum(symbol["beats"] for _, marks, _ in first
                             for symbol in marks if symbol["digit"] == "0"), 4)
