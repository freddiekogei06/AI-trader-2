"""Read-only comparison of Deriv public gold data and MT5 quotes."""

import json
import time
import urllib.request
from datetime import datetime, timezone

# Public market-data WebSocket endpoint.
WS_URL = "wss://api.derivws.com/trading/v1/options/ws/public"

# Symbol discovered during the earlier Deriv feed test.
SYMBOL = "frxXAUUSD"

MT5_PRICE = None  # Enter a fresh MT5 quote below before running.


def get_deriv_candles():
    """Fetch recent five-minute candles from Deriv's public API."""
    try:
        import websocket
    except ImportError:
        return {
            "status": "ERROR",
            "message": (
                "The websocket-client package is missing. "
                "Install it before running this script."
            ),
        }

    result = {}

    def on_open(ws):
        request = {
            "ticks_history": SYMBOL,
            "end": "latest",
            "count": 10,
            "style": "candles",
            "granularity": 300,
            "adjust_start_time": 1,
            "req_id": 1,
        }
        ws.send(json.dumps(request))

    def on_message(ws, message):
        data = json.loads(message)

        if data.get("req_id") != 1:
            return

        if data.get("error"):
            result["status"] = "ERROR"
            result["message"] = data["error"].get(
                "message", "Deriv API error"
            )
        elif data.get("msg_type") == "candles":
            candles = data.get("candles", [])
            if candles:
                latest = max(candles, key=lambda c: c["epoch"])
                result.update({
                    "status": "OK",
                    "symbol": SYMBOL,
                    "latest_candle_epoch": latest["epoch"],
                    "latest_candle_utc": datetime.fromtimestamp(
                        latest["epoch"], timezone.utc
                    ).isoformat(),
                    "open": latest["open"],
                    "high": latest["high"],
                    "low": latest["low"],
                    "close": latest["close"],
                    "note": (
                        "Candle close is not necessarily the current "
                        "live MT5 quote."
                    ),
                })
            else:
                result.update({
                    "status": "ERROR",
                    "message": "No candles returned.",
                })
        else:
            return

        ws.close()

    def on_error(ws, error):
        result.update({
            "status": "ERROR",
            "message": str(error),
        })

    app = websocket.WebSocketApp(
        WS_URL,
        on_open=on_open,
        on_message=on_message,
        on_error=on_error,
    )

    # Limit how long the script waits for the public feed.
    app.run_forever()
    return result or {
        "status": "ERROR",
        "message": "No usable response received from Deriv.",
    }


def main():
    result = get_deriv_candles()

    report = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "feed": "DERIV PUBLIC MARKET DATA",
        "symbol": SYMBOL,
        "broker_mt5_connected": False,
        "trading_enabled": False,
        "automatic_order_execution": False,
        "deriv": result,
        "mt5_reference_price": MT5_PRICE,
    }

    if result.get("status") == "OK" and MT5_PRICE is not None:
        try:
            deriv_close = float(result["close"])
            mt5_price = float(MT5_PRICE)

            report["comparison"] = {
                "price_difference": round(
                    deriv_close - mt5_price, 5
                ),
                "absolute_difference": round(
                    abs(deriv_close - mt5_price), 5
                ),
                "warning": (
                    "Compare timestamps carefully: a candle close "
                    "is not the same as a live MT5 quote."
                ),
            }
        except (TypeError, ValueError):
            report["comparison"] = {
                "status": "ERROR",
                "message": "Invalid MT5 reference price.",
            }

    print(json.dumps(report, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
