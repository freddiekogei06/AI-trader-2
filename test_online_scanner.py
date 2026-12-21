"""Tests for the read-only external-feed gold scanner."""

import json
import os
import sys
import types
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch

import online_scanner as scanner


FIXED_NOW = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)


def make_candles(count=70, interval_seconds=300, latest_open=None):
    """Create test candles with valid timestamps and OHLC values."""
    if latest_open is None:
        latest_open = FIXED_NOW - timedelta(seconds=interval_seconds)

    candles = []

    for index in range(count):
        timestamp = latest_open - timedelta(
            seconds=interval_seconds * (count - 1 - index)
        )

        close = 2600.0 + index * 0.2

        candles.append({
            "datetime": timestamp.strftime("%Y-%m-%d %H:%M:%S"),
            "open": f"{close - 0.1:.2f}",
            "high": f"{close + 0.3:.2f}",
            "low": f"{close - 0.3:.2f}",
            "close": f"{close:.2f}",
        })

    return candles


def api_response(candles):
    """Build a mock Twelve Data response."""
    response = Mock()
    response.raise_for_status.return_value = None
    response.json.return_value = {"values": candles}
    return response


class TestOnlineScanner(unittest.TestCase):

    def setUp(self):
        self.settings = {
            "interval": "5min",
            "seconds": 300,
            "max_age": 7,
        }

    @patch("online_scanner.validate_candles", return_value=(True, "OK"))
    @patch("online_scanner.utc_now", return_value=FIXED_NOW)
    @patch("online_scanner.requests.get")
    def test_newest_first_candles_are_sorted(
        self, mock_get, mock_now, mock_validate
    ):
        """Newest-first API data should be normalized oldest-first."""
        candles = make_candles()
        mock_get.return_value = api_response(list(reversed(candles)))

        frame, latest, age_minutes, candle_end = scanner.get_candles(
            "M5", self.settings, "test-key"
        )

        self.assertTrue(frame["timestamp"].is_monotonic_increasing)
        self.assertEqual(len(frame), 70)
        self.assertEqual(latest["timestamp"], frame.iloc[-1]["timestamp"])
        self.assertEqual(age_minutes, 0)
        mock_validate.assert_called_once()

    def test_deriv_public_candles_are_normalized_and_validated(self):
        candles = make_candles()
        deriv_candles = []

        for candle in candles:
            timestamp = datetime.strptime(
                candle["datetime"],
                "%Y-%m-%d %H:%M:%S",
            ).replace(tzinfo=timezone.utc)
            deriv_candles.append({
                "epoch": int(timestamp.timestamp()),
                "open": candle["open"],
                "high": candle["high"],
                "low": candle["low"],
                "close": candle["close"],
            })

        connection = Mock()
        connection.recv.return_value = json.dumps({
            "req_id": 1,
            "msg_type": "candles",
            "candles": list(reversed(deriv_candles)),
        })
        websocket_module = types.ModuleType("websocket")
        websocket_module.create_connection = Mock(
            return_value=connection
        )
        websocket_module.WebSocketTimeoutException = TimeoutError

        with (
            patch.dict(sys.modules, {"websocket": websocket_module}),
            patch("online_scanner.utc_now", return_value=FIXED_NOW),
        ):
            frame, latest, age_minutes, _ = scanner.get_deriv_candles(
                "M5",
                self.settings,
            )

        self.assertTrue(frame["timestamp"].is_monotonic_increasing)
        self.assertEqual(len(frame), 70)
        self.assertEqual(latest["timestamp"], frame.iloc[-1]["timestamp"])
        self.assertEqual(age_minutes, 0)
        connection.close.assert_called_once()

    def test_missing_twelve_data_key_uses_public_deriv_feed(self):
        with patch(
            "online_scanner.get_deriv_candles",
            return_value="deriv-candles",
        ) as get_deriv:
            result = scanner.get_candles(
                "M5",
                self.settings,
                None,
            )

        self.assertEqual(result, "deriv-candles")
        get_deriv.assert_called_once_with("M5", self.settings)

    def test_main_publishes_deriv_feed_when_twelve_data_key_is_missing(self):
        mock_result = {
            "status": "FRESH",
            "signal": "WAIT",
        }

        with (
            patch.dict(os.environ, {"TWELVE_DATA_API_KEY": ""}),
            patch("online_scanner.OUTPUT_FILE", "test_deriv_output.json"),
            patch("online_scanner.utc_now", return_value=FIXED_NOW),
            patch(
                "online_scanner.analyse_timeframe",
                return_value=mock_result,
            ) as analyse,
        ):
            try:
                scanner.main()

                with open(
                    "test_deriv_output.json",
                    "r",
                    encoding="utf-8",
                ) as file:
                    output = json.load(file)
            finally:
                if os.path.exists("test_deriv_output.json"):
                    os.remove("test_deriv_output.json")

        self.assertEqual(output["feed_type"], scanner.DERIV_FEED_TYPE)
        self.assertEqual(output["provider_symbol"], scanner.DERIV_SYMBOL)
        self.assertEqual(analyse.call_count, len(scanner.TIMEFRAMES))
        self.assertTrue(
            all(call.args[2] is None for call in analyse.call_args_list)
        )

    @patch("online_scanner.validate_candles", return_value=(True, "OK"))
    @patch("online_scanner.utc_now", return_value=FIXED_NOW)
    @patch("online_scanner.requests.get")
    def test_duplicate_timestamps_are_rejected(
        self, mock_get, mock_now, mock_validate
    ):
        candles = make_candles()
        candles[-1] = dict(candles[-2])
        mock_get.return_value = api_response(candles)

        with self.assertRaisesRegex(ValueError, "Duplicate candle timestamps"):
            scanner.get_candles("M5", self.settings, "test-key")

    @patch("online_scanner.validate_candles", return_value=(True, "OK"))
    @patch("online_scanner.utc_now", return_value=FIXED_NOW)
    @patch("online_scanner.requests.get")
    def test_invalid_ohlc_is_rejected(
        self, mock_get, mock_now, mock_validate
    ):
        candles = make_candles()
        candles[-1]["high"] = "1.0"
        mock_get.return_value = api_response(candles)

        with self.assertRaisesRegex(ValueError, "Invalid candle high"):
            scanner.get_candles("M5", self.settings, "test-key")

    @patch("online_scanner.validate_candles", return_value=(True, "OK"))
    @patch("online_scanner.utc_now", return_value=FIXED_NOW)
    @patch("online_scanner.requests.get")
    def test_stale_candles_are_rejected(
        self, mock_get, mock_now, mock_validate
    ):
        stale_latest_open = FIXED_NOW - timedelta(minutes=20)
        candles = make_candles(latest_open=stale_latest_open)
        mock_get.return_value = api_response(candles)

        with self.assertRaisesRegex(ValueError, "Stale candle"):
            scanner.get_candles("M5", self.settings, "test-key")

    def test_wait_is_returned_when_indicator_values_are_invalid(self):
        signal, reason, separation = scanner.assess_signal(
            close=float("nan"),
            ema20=2600,
            ema50=2590,
            rsi14=55,
            atr14=2,
        )

        self.assertEqual(signal, "WAIT")
        self.assertIn("unavailable or invalid", reason)
        self.assertIsNone(separation)

    def test_one_wait_prevents_multi_timeframe_confirmation(self):
        timeframes = {
            "M5": {"status": "FRESH", "signal": "SELL"},
            "M15": {"status": "FRESH", "signal": "SELL"},
            "H1": {"status": "FRESH", "signal": "WAIT"},
        }

        result = scanner.build_multi_timeframe_assessment(timeframes)

        self.assertEqual(result["signal"], "WAIT")
        self.assertEqual(result["status"], "NOT_CONFIRMED")

    def test_disagreeing_timeframes_prevent_confirmation(self):
        timeframes = {
            "M5": {"status": "FRESH", "signal": "BUY"},
            "M15": {"status": "FRESH", "signal": "SELL"},
            "H1": {"status": "FRESH", "signal": "SELL"},
        }

        result = scanner.build_multi_timeframe_assessment(timeframes)

        self.assertEqual(result["signal"], "WAIT")
        self.assertEqual(result["status"], "NOT_CONFIRMED")

    def test_stale_timeframe_prevents_confirmation(self):
        timeframes = {
            "M5": {"status": "FRESH", "signal": "SELL"},
            "M15": {"status": "STALE", "signal": "WAIT"},
            "H1": {"status": "FRESH", "signal": "SELL"},
        }

        result = scanner.build_multi_timeframe_assessment(timeframes)

        self.assertEqual(result["signal"], "WAIT")
        self.assertEqual(result["status"], "INCOMPLETE")

    def test_safety_flags_remain_disabled(self):
        self.assertFalse(scanner.SAFETY_FLAGS["broker_mt5_connected"])
        self.assertFalse(scanner.SAFETY_FLAGS["trading_enabled"])
        self.assertFalse(
            scanner.SAFETY_FLAGS["automatic_order_execution"]
        )

    def test_output_file_preserves_safety_flags(self):
        output = {
            "feed_type": scanner.FEED_TYPE,
            "symbol": scanner.SYMBOL,
            "experimental": True,
        }

        with patch("online_scanner.OUTPUT_FILE", "test_gold_output.json"):
            try:
                scanner.write_output(output)

                with open(
                    "test_gold_output.json", "r", encoding="utf-8"
                ) as file:
                    saved = json.load(file)

                self.assertFalse(saved["broker_mt5_connected"])
                self.assertFalse(saved["trading_enabled"])
                self.assertFalse(saved["automatic_order_execution"])
            finally:
                import os
                if os.path.exists("test_gold_output.json"):
                    os.remove("test_gold_output.json")


if __name__ == "__main__":
    unittest.main()
