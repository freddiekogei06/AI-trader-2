"""Synthetic-only recovery validation against the pinned PR #3 implementation.

The workflow checks out PR #3 at its reviewed commit and sets PR3_SOURCE_DIR.
No real market-data request is permitted: every provider call is patched.
"""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

SOURCE = Path(os.environ["PR3_SOURCE_DIR"]).resolve()
sys.path.insert(0, str(SOURCE))

import forward_trade_journal as journal  # noqa: E402

START = datetime(2026, 1, 1, tzinfo=timezone.utc)


def make_frame(count=650):
    rows = []
    for index in range(count):
        stamp = START + timedelta(minutes=5 * index)
        # Deterministic, valid OHLC fixture; no provider or network access.
        base = 2000.0 + index * 0.01
        rows.append({
            "timestamp": stamp,
            "end_time": stamp + timedelta(minutes=5),
            "open": base,
            "high": base + 1.0,
            "low": base - 1.0,
            "close": base + 0.25,
        })
    import pandas as pd
    return pd.DataFrame(rows)


def cache_rows(frame):
    return [{
        "timestamp_utc": journal.utc_iso(row.timestamp.to_pydatetime()),
        "end_time_utc": journal.utc_iso(row.end_time.to_pydatetime()),
        "open": float(row.open),
        "high": float(row.high),
        "low": float(row.low),
        "close": float(row.close),
    } for row in frame.itertuples(index=False)]


def mock_provider(frame, calls):
    def request(params):
        start = datetime.strptime(
            params["start_date"], "%Y-%m-%d %H:%M:%S"
        ).replace(tzinfo=timezone.utc)
        end = datetime.strptime(
            params["end_date"], "%Y-%m-%d %H:%M:%S"
        ).replace(tzinfo=timezone.utc)
        calls.append((start, end, params.get("outputsize")))
        values = []
        for row in frame.itertuples(index=False):
            if start <= row.timestamp.to_pydatetime() <= end:
                values.append({
                    "datetime": row.timestamp.strftime("%Y-%m-%d %H:%M:%S"),
                    "open": str(row.open),
                    "high": str(row.high),
                    "low": str(row.low),
                    "close": str(row.close),
                })
        return {"values": list(reversed(values))}
    return request


class RecoveryValidationTests(unittest.TestCase):
    def setUp(self):
        self.frame = make_frame()
        self.cursor_index = 499
        self.cursor = journal.utc_iso(
            self.frame.iloc[self.cursor_index]["end_time"].to_pydatetime()
        )
        self.state = journal.new_journal(START)
        self.state["last_processed_candle_close_utc"] = self.cursor
        self.state["warmup_candles"] = cache_rows(
            self.frame.iloc[:journal.CANDLE_COUNT]
        )

    def test_resume_after_interruption_and_persisted_restart(self):
        """Persist after one run, reload, then resume from the saved cursor."""
        calls = []
        provider = mock_provider(self.frame, calls)
        first_now = self.frame.iloc[524]["end_time"].to_pydatetime()
        final_now = self.frame.iloc[-1]["end_time"].to_pydatetime()

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            paths = (
                root / "journal.json",
                root / "journal.csv",
                root / "summary.json",
            )
            with patch.object(journal, "request_candle_batch", side_effect=provider):
                journal.recover_journal(self.state, "synthetic-only", 288, now=first_now)
            first_cursor = self.state["last_processed_candle_close_utc"]
            self.assertEqual(first_cursor, journal.utc_iso(first_now))
            journal.write_outputs(self.state, *paths)

            # A fresh object/process loads only the persisted journal.
            resumed = journal.load_journal(paths[0])
            self.assertEqual(resumed["last_processed_candle_close_utc"], first_cursor)
            with patch.object(journal, "request_candle_batch", side_effect=provider):
                journal.recover_journal(resumed, "synthetic-only", 288, now=final_now)
            journal.write_outputs(resumed, *paths)

            records = resumed["signal_records"]
            close_times = [r["candle_close_utc"] for r in records]
            self.assertEqual(close_times, sorted(close_times))
            self.assertEqual(len(close_times), len(set(close_times)))
            self.assertEqual(
                resumed["last_processed_candle_close_utc"],
                journal.utc_iso(final_now),
            )
            self.assertEqual(resumed["recovery_status"]["state"], "complete")
            self.assertEqual(len(resumed["warmup_candles"]), journal.CANDLE_COUNT)
            self.assertGreaterEqual(len(calls), 2)

    def test_recovery_is_chronological_and_duplicate_free(self):
        calls = []
        with patch.object(
            journal, "request_candle_batch",
            side_effect=mock_provider(self.frame, calls),
        ):
            journal.recover_journal(
                self.state, "synthetic-only", 288,
                now=self.frame.iloc[-1]["end_time"].to_pydatetime(),
            )
        ids = [r["signal_id"] for r in self.state["signal_records"]]
        self.assertEqual(ids, sorted(ids))
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(self.state["recovery_status"]["state"], "complete")

    def test_second_recovery_run_is_idempotent(self):
        calls = []
        provider = mock_provider(self.frame, calls)
        now = self.frame.iloc[-1]["end_time"].to_pydatetime()
        with patch.object(journal, "request_candle_batch", side_effect=provider):
            journal.recover_journal(self.state, "synthetic-only", 288, now=now)
            counts = (len(self.state["signal_records"]), len(self.state["trades"]))
            call_count = len(calls)
            journal.recover_journal(self.state, "synthetic-only", 288, now=now)
        self.assertEqual(
            (len(self.state["signal_records"]), len(self.state["trades"])),
            counts,
        )
        self.assertEqual(len(calls), call_count)

    def test_empty_history_preserves_cursor_and_marks_incomplete(self):
        with patch.object(
            journal, "request_candle_batch", return_value={"values": []}
        ):
            with self.assertRaises(journal.JournalRecoveryError):
                journal.recover_journal(
                    self.state, "synthetic-only", 288,
                    now=self.frame.iloc[-1]["end_time"].to_pydatetime(),
                )
        self.assertEqual(self.state["last_processed_candle_close_utc"], self.cursor)
        self.assertEqual(self.state["recovery_status"]["state"], "incomplete")

    def test_malformed_cursor_preserves_value_and_marks_incomplete(self):
        malformed_cursor = "not-a-valid-iso-timestamp"
        self.state["last_processed_candle_close_utc"] = malformed_cursor
        with self.assertRaisesRegex(journal.JournalRecoveryError, "cursor is invalid"):
            journal.recover_journal(
                self.state, "synthetic-only", 288,
                now=self.frame.iloc[-1]["end_time"].to_pydatetime(),
            )
        self.assertEqual(
            self.state["last_processed_candle_close_utc"], malformed_cursor
        )
        self.assertEqual(self.state["recovery_status"]["state"], "incomplete")

    def test_api_limit_preserves_cursor_and_marks_incomplete(self):
        limited = {"values": [{"synthetic": index} for index in range(
            journal.MAX_HISTORICAL_POINTS
        )]}
        with patch.object(journal, "request_candle_batch", return_value=limited):
            with self.assertRaisesRegex(journal.JournalRecoveryError, "5,000-point"):
                journal.recover_journal(
                    self.state, "synthetic-only", 288,
                    now=self.frame.iloc[-1]["end_time"].to_pydatetime(),
                )
        self.assertEqual(self.state["last_processed_candle_close_utc"], self.cursor)
        self.assertEqual(self.state["recovery_status"]["state"], "incomplete")

    def test_invalid_candle_history_preserves_cursor_and_marks_incomplete(self):
        invalid = {"values": [{
            "datetime": "2026-01-02 00:00:00",
            "open": "2000", "high": "NaN", "low": "1999", "close": "2000",
        }]}
        with patch.object(journal, "request_candle_batch", return_value=invalid):
            with self.assertRaises(journal.JournalRecoveryError):
                journal.recover_journal(
                    self.state, "synthetic-only", 288,
                    now=self.frame.iloc[-1]["end_time"].to_pydatetime(),
                )
        self.assertEqual(self.state["last_processed_candle_close_utc"], self.cursor)
        self.assertEqual(self.state["recovery_status"]["state"], "incomplete")

    def test_open_trades_and_pending_signals_survive_history_failure(self):
        open_trade = {
            "trade_id": "baseline:existing",
            "strategy": "baseline",
            "signal_id": "existing",
            "signal_time_utc": self.cursor,
            "direction": "BUY",
            "entry_time_utc": self.cursor,
            "entry_price": 2000.0,
            "stop_loss": 1990.0,
            "take_profit": 2020.0,
            "exit_time_utc": None,
            "exit_price": None,
            "outcome": None,
            "gross_r": None,
            "bars_held": 0,
            "max_holding_candles": 288,
            "risk_distance": 10.0,
            "status": "OPEN",
        }
        pending = {
            "strategy": "market_quality_filtered",
            "signal_id": "pending-existing",
            "signal_time_utc": self.cursor,
            "signal_candle_close_utc": self.cursor,
            "direction": "SELL",
            "atr14": 10.0,
        }
        self.state["trades"] = [open_trade.copy()]
        self.state["pending_signals"] = [pending.copy()]
        with patch.object(
            journal, "request_candle_batch", return_value={"values": []}
        ):
            with self.assertRaises(journal.JournalRecoveryError):
                journal.recover_journal(
                    self.state, "synthetic-only", 288,
                    now=self.frame.iloc[-1]["end_time"].to_pydatetime(),
                )
        self.assertEqual(self.state["trades"], [open_trade])
        self.assertEqual(self.state["pending_signals"], [pending])
        self.assertEqual(self.state["last_processed_candle_close_utc"], self.cursor)

    def test_fixture_is_deterministic(self):
        first = make_frame()
        second = make_frame()
        self.assertEqual(
            first[["open", "high", "low", "close"]].to_dict("records"),
            second[["open", "high", "low", "close"]].to_dict("records"),
        )

    def test_safety_flags_are_all_false(self):
        self.assertEqual(journal.SAFETY_FLAGS, {
            "trading_enabled": False,
            "automatic_order_execution": False,
            "real_trading_enabled": False,
        })
        summary = journal.summarize(self.state)
        self.assertFalse(summary["trading_enabled"])
        self.assertFalse(summary["automatic_order_execution"])
        self.assertFalse(summary["real_trading_enabled"])

    def test_saved_journal_and_summary_round_trip(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            journal_path = root / "journal.json"
            csv_path = root / "journal.csv"
            summary_path = root / "summary.json"
            journal.write_outputs(self.state, journal_path, csv_path, summary_path)
            loaded = journal.load_journal(journal_path)
            summary = json.loads(summary_path.read_text(encoding="utf-8"))
            self.assertEqual(
                loaded["last_processed_candle_close_utc"], self.cursor
            )
            self.assertEqual(summary["recovery"]["state"], "not_started")
            self.assertFalse(summary["trading_enabled"])
            self.assertTrue(csv_path.exists())


if __name__ == "__main__":
    unittest.main()
