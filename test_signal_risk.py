
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import signal_risk

from signal_risk import (
    analyse_signal,
    check_analysis_freshness,
)


def make_analysis():
    now = datetime.now(timezone.utc)

    return {
        "symbol": "XAU/USD",
        "feed_type": "EXTERNAL MARKET DATA — TWELVE DATA",
        "experimental": True,
        "generated_at_utc": now.isoformat(),
        "broker_mt5_connected": False,
        "trading_enabled": False,
        "automatic_order_execution": False,
        "multi_timeframe": {
            "signal": "BUY",
            "status": "CONFIRMED",
        },
        "timeframes": {
            "M5": {"signal": "BUY", "status": "FRESH"},
            "M15": {"signal": "BUY", "status": "FRESH"},
            "H1": {"signal": "BUY", "status": "FRESH"},
        },
    }


class TestSignalRisk(unittest.TestCase):

    def setUp(self):
        self.now = datetime.now(timezone.utc)
        self.data = make_analysis()
        self.data["generated_at_utc"] = self.now.isoformat()

    def load_test_data(self):
        """Write test data to a temporary JSON file."""
        temporary_file = tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            suffix=".json",
            delete=False,
        )

        json.dump(self.data, temporary_file)
        temporary_file.close()

        self.addCleanup(Path(temporary_file.name).unlink, missing_ok=True)

        return Path(temporary_file.name)

    def test_fresh_analysis_is_accepted(self):
        valid, _ = check_analysis_freshness(
            self.data, self.now
        )
        self.assertTrue(valid)

    def test_old_analysis_is_rejected(self):
        old_time = self.now - timedelta(minutes=21)
        self.data["generated_at_utc"] = old_time.isoformat()

        valid, _ = check_analysis_freshness(
            self.data, self.now
        )
        self.assertFalse(valid)

    def test_future_timestamp_is_rejected(self):
        future_time = self.now + timedelta(seconds=10)
        self.data["generated_at_utc"] = future_time.isoformat()

        valid, _ = check_analysis_freshness(
            self.data, self.now
        )
        self.assertFalse(valid)

    def test_missing_timestamp_is_rejected(self):
        self.data["generated_at_utc"] = ""

        valid, _ = check_analysis_freshness(
            self.data, self.now
        )
        self.assertFalse(valid)

    def test_timestamp_without_timezone_is_rejected(self):
        self.data["generated_at_utc"] = (
            self.now.replace(tzinfo=None).isoformat()
        )

        valid, _ = check_analysis_freshness(
            self.data, self.now
        )
        self.assertFalse(valid)

    def test_all_timeframes_confirm_buy(self):
        result = analyse_signal(self.data, self.now)
        self.assertEqual(result["signal"], "BUY")

    def test_mismatched_timeframe_returns_wait(self):
        self.data["timeframes"]["M15"]["signal"] = "SELL"

        result = analyse_signal(self.data, self.now)
        self.assertEqual(result["signal"], "WAIT")

    def test_stale_timeframe_returns_wait(self):
        self.data["timeframes"]["H1"]["status"] = "STALE"

        result = analyse_signal(self.data, self.now)
        self.assertEqual(result["signal"], "WAIT")

    def test_unconfirmed_overall_signal_returns_wait(self):
        self.data["multi_timeframe"]["status"] = "NOT_CONFIRMED"

        result = analyse_signal(self.data, self.now)
        self.assertEqual(result["signal"], "WAIT")

    def test_wrong_symbol_is_rejected(self):
        self.data["symbol"] = "EUR/USD"
        path = self.load_test_data()

        with patch.object(signal_risk, "ANALYSIS_FILE", path):
            with self.assertRaises(ValueError):
                signal_risk.load_analysis()

    def test_wrong_feed_is_rejected(self):
        self.data["feed_type"] = "UNKNOWN FEED"
        path = self.load_test_data()

        with patch.object(signal_risk, "ANALYSIS_FILE", path):
            with self.assertRaises(ValueError):
                signal_risk.load_analysis()

    def test_enabled_trading_flag_is_rejected(self):
        self.data["trading_enabled"] = True
        path = self.load_test_data()

        with patch.object(signal_risk, "ANALYSIS_FILE", path):
            with self.assertRaises(ValueError):
                signal_risk.load_analysis()

    def test_safety_flags_remain_disabled(self):
        self.assertIs(self.data["trading_enabled"], False)
        self.assertIs(
            self.data["automatic_order_execution"], False
        )
        self.assertIs(
            self.data["broker_mt5_connected"], False
        )


if __name__ == "__main__":
    unittest.main()
