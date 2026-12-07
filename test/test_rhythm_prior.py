import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from audio.evaluate_timing import f1
from audio.rhythm_prior import apply_profile, fit_profile


class RhythmPriorTests(unittest.TestCase):
    def setUp(self):
        self.profile = fit_profile([{"notes": [dict(beat_start=i / 2, beats=.5) for i in range(40)]}])

    def make_notes(self, starts, length=.2):
        return [dict(start=t, end=t + length, phrase=1) for t in starts]

    def test_regular_phrase_keeps_rest_and_stays_inside_track(self):
        notes = self.make_notes([.035, .27, .52, .78, 1.02, 1.28, 1.52, 2.25])
        self.assertTrue(apply_profile(notes, .5, 0., 2.45, .6, self.profile))
        self.assertEqual([n["start"] for n in notes], [0., .25, .5, .75, 1., 1.25, 1.5, 2.25])
        self.assertLess(notes[-2]["end"], 2.)
        self.assertLessEqual(notes[-1]["end"], 2.45)

    def test_fast_run_and_weak_beat(self):
        starts = [i * .25 for i in range(12)] + [3. + i * .0625 for i in range(8)]
        for strength in (.1, .7):
            notes = self.make_notes(starts, .06)
            applied = apply_profile(notes, .5, 0., 4., strength, self.profile)
            self.assertEqual(applied, strength > .3)
            if applied:
                self.assertEqual([n["start"] for n in notes[-8:]], starts[-8:])
                self.assertTrue(all(a["end"] <= b["start"] for a, b in zip(notes, notes[1:])))
            else:
                self.assertEqual(notes, self.make_notes(starts, .06))

    def test_scoring_counts_insertions_deletions_and_note_ends(self):
        gold = [(60, 0., .25), (60, .25, .5), (62, .5, 1.)]
        pred = [(60, .01, .20), (60, .02, .23), (62, .55 - 1e-8, .8)]
        self.assertAlmostEqual(f1(pred, gold), 2/3)
        self.assertAlmostEqual(f1(pred, gold, check_end=True), 1/3)

