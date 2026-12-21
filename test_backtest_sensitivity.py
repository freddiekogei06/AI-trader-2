"""Tests for historical backtest cost sensitivity."""

import unittest

from historical_backtest import (
    build_cost_sensitivity,
    calculate_cost_sensitivity,
    calculate_statistics,
)


class BacktestCostSensitivityTests(unittest.TestCase):
    def setUp(self):
        self.trades = [
            {"result_r": 2.0},
            {"result_r": -1.0},
            {"result_r": -1.0},
            {"result_r": 2.0},
        ]

    def test_zero_cost_matches_gross_net_result(self):
        gross = calculate_statistics(self.trades)
        zero_cost = calculate_cost_sensitivity(self.trades, 0.0)
        self.assertEqual(zero_cost["net_result_r"], gross["net_result_r"])

    def test_cost_reduces_net_result(self):
        zero = calculate_cost_sensitivity(self.trades, 0.0)
        costed = calculate_cost_sensitivity(self.trades, 0.10)
        self.assertLess(costed["net_result_r"], zero["net_result_r"])

    def test_cost_can_turn_small_edge_negative(self):
        trades = [{"result_r": 0.05}, {"result_r": 0.05}]
        result = calculate_cost_sensitivity(trades, 0.10)
        self.assertEqual(result["net_result_r"], -0.1)

    def test_negative_cost_is_rejected(self):
        with self.assertRaises(ValueError):
            calculate_cost_sensitivity(self.trades, -0.01)

    def test_scenario_builder_returns_four_assumptions(self):
        scenarios = build_cost_sensitivity(self.trades)
        self.assertEqual(
            [item["assumed_cost_r_per_completed_trade"] for item in scenarios],
            [0.0, 0.05, 0.10, 0.20],
        )


if __name__ == "__main__":
    unittest.main()
