import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from pot_filter import PotFilter


class PotFilterTests(unittest.TestCase):
    def test_jitter_plus_minus_two_at_rest(self):
        f = PotFilter()
        self.assertEqual(f.update([50, 30, 70]), [50, 30, 70])
        for _ in range(20):
            for delta in (-2, 2, -1, 1, 0):
                self.assertEqual(f.update([50+delta, 30-delta, 70+delta]), [50, 30, 70])

    def test_jitter_range_four_does_not_oscillate(self):
        f = PotFilter()
        self.assertEqual(f.update([48, 52, 50]), [48, 52, 50])
        self.assertEqual(f.update([52, 48, 50]), [52, 48, 50])
        for _ in range(30):
            self.assertEqual(f.update([48, 52, 50]), [52, 48, 50])
            self.assertEqual(f.update([52, 48, 50]), [52, 48, 50])

    def test_large_changes_immediate(self):
        f = PotFilter()
        f.update([10, 40, 95])
        self.assertEqual(f.update([85, 10, 0]), [85, 10, 0])
        self.assertEqual(f.update([10, 40, 100]), [10, 40, 100])

    def test_slow_motion_accumulates_and_channels_independent(self):
        f = PotFilter()
        f.update([50, 50, 50])
        self.assertEqual(f.update([51, 49, 60]), [50, 50, 60])
        self.assertEqual(f.update([52, 48, 59]), [50, 50, 60])
        self.assertEqual(f.update([53, 47, 61]), [53, 47, 60])
        self.assertEqual(f.update([52, 50, 58]), [53, 47, 60])
        self.assertEqual(f.update([48, 52, 55]), [48, 52, 55])

    def test_endpoints_reachable_no_bounce(self):
        f = PotFilter()
        f.update([2, 98, 50])
        self.assertEqual(f.update([0, 100, 50]), [2, 98, 50])
        self.assertEqual(f.update([0, 100, 50]), [0, 100, 50])
        for _ in range(20):
            self.assertEqual(f.update([2, 98, 50]), [0, 100, 50])
            self.assertEqual(f.update([0, 100, 50]), [0, 100, 50])
        self.assertEqual(f.update([5, 95, 50]), [5, 95, 50])

    def test_new_connection_starts_fresh(self):
        a = PotFilter()
        a.update([50, 50, 50])
        self.assertEqual(PotFilter().update([10, 20, 30]), [10, 20, 30])

    def test_bad_input_rejected(self):
        with self.assertRaises(ValueError):
            PotFilter().update([1, 2])
