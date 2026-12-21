import unittest
from datetime import datetime, timezone

from daily_risk import (
    DAILY_LOSS_LIMIT_PERCENT,
    DAILY_LOSS_LIMIT_R,
    RISK_PER_TRADE_PERCENT,
    daily_loss_limit_reached,
)


class DailyRiskTests(unittest.TestCase):
    def test_config_matches_user_limits(self):
        self.assertEqual(RISK_PER_TRADE_PERCENT, 0.5)
        self.assertEqual(DAILY_LOSS_LIMIT_PERCENT, 2.0)
        self.assertEqual(DAILY_LOSS_LIMIT_R, 4.0)

    def test_limit_triggers_at_four_net_r_loss(self):
        trades = [
            {"exit_time": "2026-11-09T08:00:00+00:00", "result_r": -1.0},
            {"exit_time": "2026-11-09T09:00:00+00:00", "result_r": -1.0},
            {"exit_time": "2026-11-09T10:00:00+00:00", "result_r": -2.0},
        ]
        self.assertTrue(
            daily_loss_limit_reached(
                trades, datetime(2026, 11, 9, 11, tzinfo=timezone.utc)
            )
        )

    def test_limit_does_not_trigger_below_threshold(self):
        trades = [
            {"exit_time": "2026-11-09T08:00:00+00:00", "result_r": -1.0},
            {"exit_time": "2026-11-09T09:00:00+00:00", "result_r": -2.0},
        ]
        self.assertFalse(
            daily_loss_limit_reached(
                trades, datetime(2026, 11, 9, 11, tzinfo=timezone.utc)
            )
        )

    def test_new_utc_day_resets_daily_total(self):
        trades = [
            {"exit_time": "2026-11-09T08:00:00+00:00", "result_r": -4.0},
        ]
        self.assertFalse(
            daily_loss_limit_reached(
                trades, datetime(2026, 11, 10, 1, tzinfo=timezone.utc)
            )
        )

    def test_profitable_trade_offsets_net_daily_loss(self):
        trades = [
            {"exit_time": "2026-11-09T08:00:00+00:00", "result_r": -5.0},
            {"exit_time": "2026-11-09T09:00:00+00:00", "result_r": 2.0},
        ]
        self.assertFalse(
            daily_loss_limit_reached(
                trades, datetime(2026, 11, 9, 10, tzinfo=timezone.utc)
            )
        )

    def test_timezone_is_required(self):
        with self.assertRaises(ValueError):
            daily_loss_limit_reached([], datetime(2026, 11, 9, 10))

    def test_invalid_limit_is_rejected(self):
        with self.assertRaises(ValueError):
            daily_loss_limit_reached([], datetime.now(timezone.utc), 0)


if __name__ == "__main__":
    unittest.main()
