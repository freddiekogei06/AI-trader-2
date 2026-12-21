
"""
Gold Signal Scanner — read-only MT5 market feed test.
Trading is disabled: this file contains no order-placement functions.
"""

from datetime import datetime, timezone

import MetaTrader5 as mt5

SYMBOL = "XAUUSD"
CANDLE_COUNT = 10
TIMEFRAME = mt5.TIMEFRAME_M5


def main():
    print("GOLD SIGNAL SCANNER")
    print("Mode: READ-ONLY — NO TRADES")
    print("-" * 40)

    # Connect to the MT5 desktop terminal already running on Windows.
    if not mt5.initialize():
        print("ERROR: Could not connect to MT5.")
        print("Open your MT5 desktop terminal and log in to your demo account.")
        print("Then check that the MetaTrader5 Python package is installed.")
        return

    try:
        terminal = mt5.terminal_info()
        if terminal is None:
            print("ERROR: Could not read MT5 terminal information.")
            return

        account = mt5.account_info()
        if account is None:
            print("ERROR: No MT5 account is connected.")
            return

        if not mt5.symbol_select(SYMBOL, True):
            print(f"ERROR: Symbol {SYMBOL} is unavailable.")
            print("Check the exact gold symbol in your broker's Market Watch.")
            return

        tick = mt5.symbol_info_tick(SYMBOL)
        if tick is None:
            print("ERROR: No current price received.")
            return

        candles = mt5.copy_rates_from_pos(
            SYMBOL, TIMEFRAME, 0, CANDLE_COUNT
        )

        if candles is None or len(candles) == 0:
            print("ERROR: No candle data received.")
            print("Check your connection and available chart history.")
            return

        print("Feed: CONNECTED MT5 DESKTOP TERMINAL")
        print("Broker server:", account.server)
        print("Symbol:", SYMBOL)
        print("Terminal connected:", terminal.connected)
        print(
            "Latest tick time (UTC):",
            datetime.fromtimestamp(
                tick.time, tz=timezone.utc
            ).strftime("%Y-%m-%d %H:%M:%S")
        )
        print(f"Bid: {tick.bid}")
        print(f"Ask: {tick.ask}")
        print()
        print("Recent M5 candles (UTC)")
        print("Time                 Open       High       Low        Close")

        for candle in candles:
            candle_time = datetime.fromtimestamp(
                int(candle["time"]), tz=timezone.utc
            ).strftime("%Y-%m-%d %H:%M")

            print(
                f"{candle_time}  "
                f"{candle['open']:.3f}  "
                f"{candle['high']:.3f}  "
                f"{candle['low']:.3f}  "
                f"{candle['close']:.3f}"
            )

        print()
        print("SUCCESS: Read-only market data received.")
        print("No orders were placed.")

    finally:
        mt5.shutdown()


if __name__ == "__main__":
    main()
