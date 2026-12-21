
"""
Gold Signal Scanner
Read-only experimental analysis for MT5 XAUUSD.
DEMO ACCOUNT ONLY — NO TRADE EXECUTION.
"""

from datetime import datetime, timezone
import math

import MetaTrader5 as mt5
from candle_validation import validate_candles
from indicators import analyse_candles


SYMBOL = "XAUUSD"
TIMEFRAME = mt5.TIMEFRAME_M5
CANDLE_COUNT = 200

EXPECTED_INTERVAL_SECONDS = 300
MINIMUM_CANDLES = 50

MAX_TICK_AGE_SECONDS = 180
MAX_CANDLE_AGE_SECONDS = 900
MAX_FUTURE_CLOCK_SECONDS = 5


def get_assessment(result):
    """Return an experimental assessment, never a trade order."""

    if result["status"] != "READY":
        return "WAIT", "Not enough candles for all indicators."

    close = result["close"]
    ema20 = result["ema20"]
    ema50 = result["ema50"]
    rsi = result["rsi14"]

    values = (close, ema20, ema50, rsi)

    try:
        if not all(math.isfinite(float(value)) for value in values):
            return "WAIT", "Invalid indicator values."
    except (TypeError, ValueError, OverflowError):
        return "WAIT", "Invalid indicator values."

    if close > ema20 > ema50 and 50 <= rsi < 70:
        return "BUY", "Experimental bullish alignment."

    if close < ema20 < ema50 and 30 < rsi <= 50:
        return "SELL", "Experimental bearish alignment."

    return "WAIT", "Trend and RSI conditions are not aligned."


def main():
    print("=" * 48)
    print("GOLD SIGNAL SCANNER — DEMO TEST")
    print("MODE: READ-ONLY")
    print("ACCOUNT REQUIREMENT: DEMO ONLY")
    print("TRADING: DISABLED")
    print("ORDER EXECUTION: DISABLED")
    print("=" * 48)

    if not mt5.initialize():
        print("ERROR: Cannot connect to MT5 desktop.")
        print("Open MT5 and log in to your demo account.")
        print("Details:", mt5.last_error())
        return

    try:
        account = mt5.account_info()

        if account is None:
            print("ERROR: No MT5 account is connected.")
            return

        demo_mode = getattr(mt5, "ACCOUNT_TRADE_MODE_DEMO", None)

        if demo_mode is None or account.trade_mode != demo_mode:
            print("SAFETY STOP: Account is not identified as DEMO.")
            print("No market analysis will be performed.")
            return

        if not mt5.symbol_select(SYMBOL, True):
            print("ERROR: Symbol not found:", SYMBOL)
            print("Check your broker's exact gold symbol.")
            return

        now = datetime.now(timezone.utc)

        tick = mt5.symbol_info_tick(SYMBOL)

        if tick is None or tick.time <= 0:
            print("ERROR: No valid tick received.")
            return

        tick_time = datetime.fromtimestamp(
            tick.time, tz=timezone.utc
        )
        tick_age = (now - tick_time).total_seconds()

        print("Feed: BROKER MT5 DESKTOP TERMINAL")
        print("Account mode: DEMO")
        print("Broker server:", account.server)
        print("Symbol:", SYMBOL)
        print("Timeframe: M5")
        print("Latest tick UTC:", tick_time.isoformat())
        print("Tick age (seconds):", round(tick_age, 1))

        if (
            tick_age < -MAX_FUTURE_CLOCK_SECONDS
            or tick_age > MAX_TICK_AGE_SECONDS
        ):
            print("FEED STATUS: STALE OR INVALID")
            print("ASSESSMENT: WAIT")
            return

        if (
            not math.isfinite(float(tick.bid))
            or not math.isfinite(float(tick.ask))
            or tick.bid <= 0
            or tick.ask <= 0
            or tick.ask < tick.bid
        ):
            print("FEED STATUS: INVALID PRICE")
            print("ASSESSMENT: WAIT")
            return

        print("Bid:", tick.bid)
        print("Ask:", tick.ask)

        # Position 1 excludes the currently forming candle.
        rates = mt5.copy_rates_from_pos(
            SYMBOL, TIMEFRAME, 1, CANDLE_COUNT
        )

        valid, message = validate_candles(
            rates,
            minimum=MINIMUM_CANDLES,
            expected_interval_seconds=EXPECTED_INTERVAL_SECONDS,
            max_gap_intervals=3,
            max_flat_fraction=0.20,
        )

        print("Candle validation:", message)

        if not valid:
            print("ASSESSMENT: WAIT")
            return

        if len(rates) < MINIMUM_CANDLES:
            print("ASSESSMENT: WAIT")
            print("Reason: Insufficient closed candles.")
            return

        # MT5 candle timestamps represent opening times.
        latest_open_time = datetime.fromtimestamp(
            int(rates[-1]["time"]), tz=timezone.utc
        )

        latest_close_timestamp = (
            latest_open_time.timestamp()
            + EXPECTED_INTERVAL_SECONDS
        )

        candle_age = now.timestamp() - latest_close_timestamp

        latest_close_time = datetime.fromtimestamp(
            latest_close_timestamp, tz=timezone.utc
        )

        print("Latest closed candle UTC:", latest_close_time.isoformat())
        print("Candle age (seconds):", round(candle_age, 1))
        print("Candles received:", len(rates))

        if (
            candle_age < -MAX_FUTURE_CLOCK_SECONDS
            or candle_age > MAX_CANDLE_AGE_SECONDS
        ):
            print("CANDLE STATUS: STALE OR INVALID")
            print("ASSESSMENT: WAIT")
            return

        candles = [
            {
                "open": float(row["open"]),
                "high": float(row["high"]),
                "low": float(row["low"]),
                "close": float(row["close"]),
            }
            for row in rates
        ]

        result = analyse_candles(candles)
        assessment, explanation = get_assessment(result)

        print()
        print("CLOSED-CANDLE INDICATORS")
        print("Close:", result["close"])
        print("EMA 20:", result["ema20"])
        print("EMA 50:", result["ema50"])
        print("RSI 14:", result["rsi14"])
        print("ATR 14:", result["atr14"])

        print()
        print("EXPERIMENTAL ASSESSMENT:", assessment)
        print("Reason:", explanation)
        print()
        print("No orders were placed or modified.")
        print("Trading and automatic execution remain disabled.")

    except (KeyError, TypeError, ValueError, OverflowError) as error:
        print("DATA VALIDATION ERROR:", error)
        print("ASSESSMENT: WAIT")

    finally:
        mt5.shutdown()


if __name__ == "__main__":
    main()
