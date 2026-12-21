
import unittest

from risk_calculator import calculate_position_size


class RiskCalculatorTests(unittest.TestCase):

    def test_buy_position_size(self):
        result = calculate_position_size(
            balance=10000,
            risk_percent=0.5,
            entry_price=4000,
            stop_loss_price=3995,
            side="BUY",
        )

        self.assertEqual(result["volume"], 0.10)
        self.assertEqual(result["risk_budget"], 50.00)
        self.assertEqual(result["estimated_loss"], 50.00)

    def test_sell_position_size(self):
        result = calculate_position_size(
            balance=10000,
            risk_percent=0.5,
            entry_price=4000,
            stop_loss_price=4005,
            side="SELL",
        )

        self.assertEqual(result["volume"], 0.10)
        self.assertEqual(result["estimated_loss"], 50.00)

    def test_volume_rounds_down(self):
        result = calculate_position_size(
            balance=10000,
            risk_percent=0.5,
            entry_price=4000,
            stop_loss_price=3997,
            side="BUY",
        )

        self.assertEqual(result["volume"], 0.16)
        self.assertLessEqual(result["estimated_loss"], 50.00)

    def test_wrong_buy_stop_loss_rejected(self):
        with self.assertRaises(ValueError):
            calculate_position_size(
                10000, 0.5, 4000, 4005, "BUY"
            )

    def test_wrong_sell_stop_loss_rejected(self):
        with self.assertRaises(ValueError):
            calculate_position_size(
                10000, 0.5, 4000, 3995, "SELL"
            )

    def test_invalid_direction_rejected(self):
        with self.assertRaises(ValueError):
            calculate_position_size(
                10000, 0.5, 4000, 3995, "HOLD"
            )

    def test_risk_above_half_percent_limit_rejected(self):
        with self.assertRaises(ValueError):
            calculate_position_size(
                10000, 0.51, 4000, 3995, "BUY"
            )

    def test_half_percent_risk_is_allowed(self):
        result = calculate_position_size(
            10000, 0.5, 4000, 3995, "BUY"
        )
        self.assertEqual(result["risk_percent"], 0.5)

    def test_volume_below_minimum_rejected(self):
        with self.assertRaises(ValueError):
            calculate_position_size(
                10000, 0.5, 4000, 3900, "BUY"
            )

    def test_invalid_prices_rejected(self):
        with self.assertRaises(ValueError):
            calculate_position_size(
                10000, 0.5, 0, 3995, "BUY"
            )

    def test_safety_flags_remain_disabled(self):
        result = calculate_position_size(
            10000, 0.5, 4000, 3995, "BUY"
        )

        self.assertFalse(result["trading_enabled"])
        self.assertFalse(result["automatic_order_execution"])


if __name__ == "__main__":
    unittest.main()
