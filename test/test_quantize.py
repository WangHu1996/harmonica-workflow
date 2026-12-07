import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import unittest

from audio.quantize import quantize, standard_length


class QuantizeTests(unittest.TestCase):
    def test_lengths_come_from_the_standard_table(self):
        self.assertEqual(standard_length(0.26), 0.25)
        self.assertEqual(standard_length(0.72), 0.75)
        self.assertEqual(standard_length(1.9), 2.0)
        self.assertEqual(standard_length(0.01), 0.125)

    def test_starts_snap_to_the_grid_and_durations_are_standard(self):
        notes = [dict(start=.02, end=.30), dict(start=.34, end=.61), dict(start=.66, end=1.20)]
        quantize(notes, beat=.5, phase=0.)
        self.assertEqual([n["start"] for n in notes], [0., .3125, .6875])
        self.assertEqual([n["beats"] for n in notes], [.5, .5, 1.])
        self.assertEqual([n["beat_start"] for n in notes], [0., .625, 1.375])
        for n in notes:
            self.assertAlmostEqual(n["end"], n["start"] + n["beats"]*.5, places=6)
            self.assertAlmostEqual(n["beats"]*8, round(n["beats"]*8), places=6)

    def test_notes_keep_order_and_never_overlap(self):
        notes = [dict(start=.10, end=.50), dict(start=.12, end=.52), dict(start=.14, end=.54)]
        quantize(notes, beat=.5, phase=0.)
        for a, b in zip(notes, notes[1:]):
            self.assertLessEqual(a["end"], b["start"]+.0001)
        self.assertTrue(all(n["end"] > n["start"] for n in notes))


if __name__ == "__main__":
    unittest.main()
