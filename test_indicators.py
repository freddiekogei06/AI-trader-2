
import unittest

from indicators import (
    calculate_ema,
    calculate_rsi,
    calculate_atr,
    analyse_candles,
)
from candle_validation import validate_candles


def make_candles(count=60, start_price=4000.0):
    """Artificial test candles only."""
    candles = []

    for i in range(count):
        close = start_price + i * 0.5
        open_price = close - 0.2

        candles.append({
            "time": 1700000000 + i * 300,
            "open": open_price,
            "high": close + 0.3,
            "low": open_price - 0.2,
            "close": close,
            "tick_volume": 100,
            "spread": 1,
            "real_volume": 100,
        })

    return candles


class IndicatorTests(unittest.TestCase):

    def test_ema(self):
        result = calculate_ema([10, 20, 30], 2)
        self.assertIsInstance(result, list)
        self.assertAlmostEqual(result[-1], 25.0)

    def test_rsi(self):
        result = calculate_rsi(list(range(1, 17)), 14)
        self.assertIsInstance(result, list)
        self.assertAlmostEqual(result[-1], 100.0)

    def test_atr(self):
        candles = make_candles(20)
        highs = [c["high"] for c in candles]
        lows = [c["low"] for c in candles]
        closes = [c["close"] for c in candles]

        result = calculate_atr(highs, lows, closes, 14)

        self.assertIsInstance(result, list)
        self.assertIsNotNone(result[-1])
        self.assertGreater(result[-1], 0)

    def test_valid_candles_pass(self):
        valid, message = validate_candles(make_candles(60))
        self.assertTrue(valid, message)

    def test_insufficient_history(self):
        valid, message = validate_candles(
            make_candles(10), minimum=50
        )
        self.assertFalse(valid)

    def test_duplicate_timestamps_rejected(self):
        candles = make_candles(60)
        candles[10]["time"] = candles[9]["time"]
        valid, message = validate_candles(candles)
        self.assertFalse(valid)

    def test_out_of_order_timestamps_rejected(self):
        candles = make_candles(60)
        candles[10]["time"] = candles[9]["time"] - 300
        valid, message = validate_candles(candles)
        self.assertFalse(valid)

    def test_invalid_price_rejected(self):
        candles = make_candles(60)
        candles[10]["close"] = float("nan")
        valid, message = validate_candles(candles)
        self.assertFalse(valid)

    def test_non_positive_price_rejected(self):
        candles = make_candles(60)
        candles[10]["close"] = 0
        valid, message = validate_candles(candles)
        self.assertFalse(valid)

    def test_impossible_high_rejected(self):
        candles = make_candles(60)
        candles[10]["high"] = 1
        valid, message = validate_candles(candles)
        self.assertFalse(valid)

    def test_full_analysis(self):
        result = analyse_candles(make_candles(60))
        self.assertIsInstance(result, dict)
        self.assertEqual(result["status"], "READY")

    def test_flat_market_rsi_is_50(self):
        result = calculate_rsi([4000.0] * 20, 14)
        self.assertAlmostEqual(result[-1], 50.0)

    def test_ema_insufficient_history(self):
        result = calculate_ema([10, 20, 30], 5)
        self.assertTrue(all(value is None for value in result))

    def test_atr_mismatched_lengths(self):
        with self.assertRaises(ValueError):
            calculate_atr(
                [10, 11],
                [9],
                [9.5, 10.5],
                1,
            )

    def test_nan_ema_input_rejected(self):
        with self.assertRaises(ValueError):
            calculate_ema([10, float("nan"), 12], 2)

    def test_infinite_rsi_input_rejected(self):
        with self.assertRaises(ValueError):
            calculate_rsi([10, 11, float("inf")], 2)

    def test_invalid_ohlc_rejected(self):
        candles = make_candles(60)
        candles[10]["high"] = 1

        with self.assertRaises(ValueError):
            analyse_candles(candles)

    def test_non_positive_ohlc_rejected(self):
        candles = make_candles(60)
        candles[10]["close"] = 0

        with self.assertRaises(ValueError):
            analyse_candles(candles)

if __name__ == "__main__":
    unittest.main(verbosity=2)
