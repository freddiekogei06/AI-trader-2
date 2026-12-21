"""Tests for common-window alignment and chronological backtest splits."""

import unittest
from datetime import datetime, timedelta, timezone

import pandas as pd

from historical_backtest import (
    align_frames_to_common_window,
    calculate_oos_start_time,
)


def make_frame(count, interval_seconds, start):
    timestamps = [start + timedelta(seconds=interval_seconds * i) for i in range(count)]
    return pd.DataFrame({
        "timestamp": timestamps,
        "end_time": [value.timestamp() + interval_seconds for value in timestamps],
        "open": [2000.0] * count,
        "high": [2001.0] * count,
        "low": [1999.0] * count,
        "close": [2000.0] * count,
    })


class BacktestValidationTests(unittest.TestCase):
    def setUp(self):
        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        self.frames = {
            "M5": make_frame(1200, 300, start),
            "M15": make_frame(400, 900, start),
            "H1": make_frame(100, 3600, start),
        }

    def test_all_timeframes_are_trimmed_to_common_end(self):
        aligned, metadata = align_frames_to_common_window(self.frames)
        ends = [frame["end_time"].iloc[-1] for frame in aligned.values()]
        self.assertEqual(len(set(ends)), 1)
        self.assertEqual(metadata["candles_by_timeframe"]["H1"], 100)
        self.assertGreaterEqual(metadata["candles_by_timeframe"]["M5"], 100)

    def test_alignment_rejects_too_short_common_history(self):
        short = dict(self.frames)
        short["H1"] = make_frame(
            50, 3600, datetime(2026, 1, 1, tzinfo=timezone.utc)
        )
        with self.assertRaises(ValueError):
            align_frames_to_common_window(short)

    def test_oos_cutoff_is_chronological_and_after_warmup(self):
        aligned, _ = align_frames_to_common_window(self.frames)
        cutoff = calculate_oos_start_time(aligned["M5"], 0.70)
        self.assertGreater(cutoff, aligned["M5"]["timestamp"].iloc[50])
        self.assertLess(cutoff, aligned["M5"]["timestamp"].iloc[-1])

    def test_invalid_training_fraction_is_rejected(self):
        with self.assertRaises(ValueError):
            calculate_oos_start_time(self.frames["M5"], 1.0)


if __name__ == "__main__":
    unittest.main()
