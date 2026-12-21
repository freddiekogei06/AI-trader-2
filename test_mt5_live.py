"""Tests for guarded MT5 live execution."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from mt5_live import (
    MT5GoldScanner,
    calculate_volume,
    select_filling_mode,
    validate_broker_candles,
)


class FakeMT5:
    ACCOUNT_TRADE_MODE_REAL = 2
    ACCOUNT_TRADE_MODE_DEMO = 0
    SYMBOL_FILLING_FOK = 1
    SYMBOL_FILLING_IOC = 2
    SYMBOL_TRADE_EXECUTION_MARKET = 2
    ORDER_FILLING_FOK = 0
    ORDER_FILLING_IOC = 1
    ORDER_FILLING_RETURN = 2

    def __init__(self, account, terminal):
        self.account = account
        self.terminal = terminal
        self.initialize_calls = 0

    def initialize(self, **kwargs):
        self.initialize_calls += 1
        return bool(kwargs)

    def account_info(self):
        return self.account

    def terminal_info(self):
        return self.terminal

    def shutdown(self):
        return None


class TestMT5Live(unittest.TestCase):
    def setUp(self):
        self.environ = {
            "MT5_ALLOWED_ACCOUNT_LOGIN": "123456",
            "MT5_ALLOWED_SERVER": "Deriv-Server",
        }
        self.account = SimpleNamespace(
            trade_mode=2,
            login=123456,
            server="Deriv-Server",
            trade_allowed=True,
        )
        self.terminal = SimpleNamespace(trade_allowed=True)
        self.mt5 = FakeMT5(self.account, self.terminal)

    def connected_scanner(self):
        scanner = MT5GoldScanner(
            mt5_module=self.mt5,
            environ=self.environ,
        )
        scanner.connect_account(
            "123456", "test-password", "Deriv-Server"
        )
        scanner.set_live_trading(True, acknowledged=True)
        return scanner

    def test_live_orders_require_matching_real_account(self):
        scanner = self.connected_scanner()

        self.assertTrue(
            scanner._live_account_authorized(
                self.mt5, self.account, self.terminal
            )
        )

        self.account.login = 654321
        self.assertFalse(
            scanner._live_account_authorized(
                self.mt5, self.account, self.terminal
            )
        )

    def test_scanner_does_not_reconnect_after_credentials_are_cleared(self):
        scanner = MT5GoldScanner(
            mt5_module=self.mt5,
            environ=self.environ,
        )

        result = scanner.run_cycle()

        self.assertFalse(result["broker_mt5_connected"])
        self.assertEqual(self.mt5.initialize_calls, 0)

    def test_live_orders_are_blocked_without_explicit_acknowledgement(self):
        scanner = MT5GoldScanner(
            mt5_module=self.mt5,
            environ=self.environ,
        )
        scanner.connect_account(
            "123456", "test-password", "Deriv-Server"
        )
        with self.assertRaisesRegex(ValueError, "risk acknowledgement"):
            scanner.set_live_trading(True, acknowledged=False)
        self.assertFalse(scanner._live_requested)

    def test_demo_account_cannot_arm_live_trading(self):
        self.account.trade_mode = self.mt5.ACCOUNT_TRADE_MODE_DEMO
        scanner = MT5GoldScanner(
            mt5_module=self.mt5,
            environ=self.environ,
        )
        result = scanner.connect_account(
            "123456", "test-password", "Deriv-Server"
        )

        self.assertEqual(result["account_mode"], "DEMO")
        with self.assertRaisesRegex(ValueError, "requires a verified real account"):
            scanner.set_live_trading(True, acknowledged=True)

    def test_failed_reconnect_disarms_the_previous_account(self):
        scanner = self.connected_scanner()

        with self.assertRaisesRegex(ValueError, "numeric account ID"):
            scanner.connect_account(
                "not-a-login", "test-password", "Deriv-Server"
            )

        self.assertFalse(scanner._live_requested)
        self.assertIsNone(scanner._credentials)

    def test_volume_is_rounded_down_to_broker_step(self):
        volume = calculate_volume(
            risk_budget=50,
            risk_per_lot=1200,
            minimum=0.01,
            step=0.01,
            maximum=100,
        )

        self.assertEqual(volume, 0.04)
        self.assertLessEqual(volume * 1200, 50)

    def test_rejects_minimum_volume_that_exceeds_risk_budget(self):
        with self.assertRaisesRegex(ValueError, "minimum broker volume"):
            calculate_volume(
                risk_budget=1,
                risk_per_lot=1000,
                minimum=0.01,
                step=0.01,
                maximum=100,
            )

    def test_volume_respects_non_step_aligned_broker_maximum(self):
        volume = calculate_volume(
            risk_budget=100,
            risk_per_lot=100,
            minimum=0.01,
            step=0.01,
            maximum=0.035,
        )

        self.assertEqual(volume, 0.03)

    def test_corrupt_state_blocks_live_orders(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            path.write_text("{", encoding="utf-8")
            scanner = MT5GoldScanner(
                mt5_module=self.mt5,
                environ=self.environ,
                state_path=path,
            )

            with self.assertRaisesRegex(ValueError, "state is unreadable"):
                scanner._read_state()

    def test_fill_policy_uses_symbol_supported_mode(self):
        filling = select_filling_mode(
            self.mt5,
            SimpleNamespace(filling_mode=2, trade_exemode=2),
        )

        self.assertEqual(filling, self.mt5.ORDER_FILLING_IOC)

    def test_unsupported_market_fill_policy_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "does not advertise"):
            select_filling_mode(
                self.mt5,
                SimpleNamespace(filling_mode=0, trade_exemode=2),
            )

    def test_allows_one_closed_market_gap_in_older_history(self):
        rates = self.make_rates(gaps_at={10: 24 * 60 * 60})

        valid, message = validate_broker_candles(rates, 300)

        self.assertTrue(valid, message)

    def test_rejects_recent_or_repeated_market_gaps(self):
        recent_gap = self.make_rates(gaps_at={55: 24 * 60 * 60})
        repeated_gaps = self.make_rates(
            gaps_at={10: 24 * 60 * 60, 30: 24 * 60 * 60}
        )

        self.assertFalse(validate_broker_candles(recent_gap, 300)[0])
        self.assertFalse(validate_broker_candles(repeated_gaps, 300)[0])

    @staticmethod
    def make_rates(count=60, gaps_at=None):
        gaps_at = gaps_at or {}
        timestamp = 1_800_000_000
        rates = []
        close = 2500.0
        for index in range(count):
            if index:
                timestamp += 300 + gaps_at.get(index, 0)
            close += 0.1
            rates.append({
                "time": timestamp,
                "open": close - 0.05,
                "high": close + 0.2,
                "low": close - 0.2,
                "close": close,
            })
        return rates


if __name__ == "__main__":
    unittest.main()
