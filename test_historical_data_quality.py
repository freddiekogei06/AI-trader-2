"""Regression tests for historical RSI and candle timestamp quality."""

import unittest
from datetime import datetime, timedelta, timezone

import pandas as pd

from historical_backtest import (
    calculate_indicators,
    validate_candle_gaps,
)


def make_frame(timestamps):
    return pd.DataFrame({
        "timestamp": timestamps,
        "open": [2000.0] * len(timestamps),
        "high": [2001.0] * len(timestamps),
        "low": [1999.0] * len(timestamps),
        "close": [2000.0] * len(timestamps),
    })


class HistoricalRsiTests(unittest.TestCase):
    def make_prices(self, closes):
        frame = pd.DataFrame({
            "close": closes,
            "high": [value + 1 for value in closes],
            "low": [value - 1 for value in closes],
        })
        return calculate_indicators(frame)[2]

    def test_flat_market_returns_neutral_rsi_50(self):
        rsi = self.make_prices([2000.0] * 60)
        self.assertEqual(float(rsi.iloc[-1]), 50.0)

    def test_only_gains_returns_rsi_100(self):
        rsi = self.make_prices([2000.0 + i for i in range(60)])
        self.assertEqual(float(rsi.iloc[-1]), 100.0)

    def test_only_losses_returns_rsi_zero(self):
        rsi = self.make_prices([2060.0 - i for i in range(60)])
        self.assertEqual(float(rsi.iloc[-1]), 0.0)


class HistoricalCandleGapTests(unittest.TestCase):
    def setUp(self):
        self.start = datetime(2026, 1, 5, tzinfo=timezone.utc)

    def test_contiguous_candles_pass(self):
        times = [self.start + timedelta(minutes=5 * i) for i in range(10)]
        result = validate_candle_gaps(make_frame(times), "5min")
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["reported_session_breaks"], 0)

    def test_short_missing_candle_gap_is_rejected(self):
        times = [
            self.start,
            self.start + timedelta(minutes=5),
            self.start + timedelta(minutes=15),
        ]
        with self.assertRaisesRegex(ValueError, "unexplained short gap"):
            validate_candle_gaps(make_frame(times), "5min")

    def test_long_session_break_is_reported(self):
        times = [
            self.start,
            self.start + timedelta(minutes=5),
            self.start + timedelta(hours=2),
        ]
        result = validate_candle_gaps(make_frame(times), "5min")
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["reported_session_breaks"], 1)
        self.assertEqual(result["session_breaks"][0]["missing_candles"], 22)

    def test_duplicate_timestamps_are_rejected(self):
        times = [self.start, self.start, self.start + timedelta(minutes=5)]
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            validate_candle_gaps(make_frame(times), "5min")

    def test_irregular_timestamp_spacing_is_rejected(self):
        times = [
            self.start,
            self.start + timedelta(minutes=5),
            self.start + timedelta(minutes=12),
        ]
        with self.assertRaisesRegex(ValueError, "Irregular"):
            validate_candle_gaps(make_frame(times), "5min")


if __name__ == "__main__":
    unittest.main()
