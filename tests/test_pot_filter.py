import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from pot_filter import PotFilter


class PotFilterTests(unittest.TestCase):
    def test_jitter_up_to_two_at_rest(self):
        f = PotFilter()
        self.assertEqual(f.update([50, 30, 70]), [50, 30, 70])
        for _ in range(20):
            for delta in (-2, -2, 2, 2, -1, 1, 0):
                self.assertEqual(f.update([50+delta, 30-delta, 70+delta]), [50, 30, 70])

    def test_jitter_range_four_does_not_oscillate(self):
        f = PotFilter()
        self.assertEqual(f.update([48, 52, 50]), [48, 52, 50])
        self.assertEqual(f.update([52, 48, 50]), [48, 52, 50])
        for _ in range(30):
            self.assertEqual(f.update([48, 52, 50]), [48, 52, 50])
            self.assertEqual(f.update([52, 48, 50]), [48, 52, 50])

    def test_large_spike_rejected_but_confirmed_turn_accepted(self):
        f = PotFilter()
        f.update([10, 40, 95])
        self.assertEqual(f.update([85, 10, 0]), [10, 40, 95])
        self.assertEqual(f.update([10, 40, 95]), [10, 40, 95])
        self.assertEqual(f.update([80, 20, 10]), [10, 40, 95])
        self.assertEqual(f.update([85, 10, 0]), [80, 20, 10])

    def test_slow_motion_accumulates_and_channels_independent(self):
        f = PotFilter()
        f.update([50, 50, 50])
        self.assertEqual(f.update([51, 49, 60]), [50, 50, 50])
        self.assertEqual(f.update([53, 47, 60]), [50, 50, 60])
        self.assertEqual(f.update([56, 44, 61]), [53, 47, 60])
        self.assertEqual(f.update([57, 43, 58]), [56, 44, 60])
        self.assertEqual(f.update([60, 40, 60]), [56, 44, 60])
        self.assertEqual(f.update([61, 39, 60]), [60, 40, 60])

    def test_endpoints_reachable_no_bounce(self):
        f = PotFilter()
        f.update([14, 86, 50])
        f.update([2, 98, 50])
        self.assertEqual(f.update([0, 100, 50]), [2, 98, 50])
        self.assertEqual(f.update([0, 100, 50]), [0, 100, 50])
        for _ in range(20):
            self.assertEqual(f.update([2, 98, 50]), [0, 100, 50])
            self.assertEqual(f.update([0, 100, 50]), [0, 100, 50])
        self.assertEqual(f.update([6, 94, 50]), [0, 100, 50])
        self.assertEqual(f.update([7, 93, 50]), [6, 94, 50])

    def test_after_pause_filter_requires_larger_movement_again(self):
        f = PotFilter()
        with patch('pot_filter.monotonic', side_effect=[0, .06, .12, .52, .58]):
            f.update([40, 50, 50])
            f.update([47, 50, 50])
            self.assertEqual(f.update([47, 50, 50]), [47, 50, 50])
            f.update([49, 50, 50])
            self.assertEqual(f.update([49, 50, 50]), [47, 50, 50])

    def test_small_confirmed_start_then_two_point_movement(self):
        f = PotFilter()
        f.update([17, 50, 50])
        self.assertEqual(f.update([20, 50, 50]), [17, 50, 50])
        self.assertEqual(f.update([20, 50, 50]), [20, 50, 50])
        self.assertEqual(f.update([22, 50, 50]), [20, 50, 50])
        self.assertEqual(f.update([22, 50, 50]), [22, 50, 50])

    def test_new_connection_starts_fresh(self):
        a = PotFilter()
        a.update([50, 50, 50])
        self.assertEqual(PotFilter().update([10, 20, 30]), [10, 20, 30])

    def test_bad_input_rejected(self):
        with self.assertRaises(ValueError):
            PotFilter().update([1, 2])
