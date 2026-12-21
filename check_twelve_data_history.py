"""Check Twelve Data historical coverage without exposing the API key.

This diagnostic runs only during a manually dispatched GitHub Actions run.
It makes one earliest_timestamp request for each timeframe and writes a
safe JSON report. It does not download candles, connect to MT5 or trade.
"""

import json
import os
from datetime import datetime, timezone

import requests


API_URL = "https://api.twelvedata.com/earliest_timestamp"
SYMBOL = "XAU/USD"
TIMEFRAMES = {
    "M5": "5min",
    "M15": "15min",
    "H1": "1h",
}
OUTPUT_FILE = "historical_coverage.json"


def check_timeframe(name, interval, api_key):
    params = {
        "symbol": SYMBOL,
        "interval": interval,
        "apikey": api_key,
    }

    response = requests.get(API_URL, params=params, timeout=30)
    response.raise_for_status()
    payload = response.json()

    if not isinstance(payload, dict):
        return {
            "timeframe": name,
            "interval": interval,
            "status": "ERROR",
            "message": "Invalid API response.",
        }

    if payload.get("status") == "error" or "code" in payload:
        # Do not include request URLs or headers, which could expose secrets.
        return {
            "timeframe": name,
            "interval": interval,
            "status": "UNAVAILABLE",
            "api_code": payload.get("code"),
            "message": str(payload.get("message", "API returned an error.")),
        }

    earliest = payload.get("datetime")
    if earliest is None:
        earliest = payload.get("earliest_timestamp")

    if earliest is None:
        return {
            "timeframe": name,
            "interval": interval,
            "status": "UNKNOWN",
            "message": "API response did not include an earliest date.",
        }

    return {
        "timeframe": name,
        "interval": interval,
        "status": "AVAILABLE",
        "earliest_available": earliest,
    }


def main():
    api_key = os.environ.get("TWELVE_DATA_API_KEY")
    report = {
        "symbol": SYMBOL,
        "feed_type": "EXTERNAL MARKET DATA — TWELVE DATA",
        "checked_at_utc": datetime.now(timezone.utc).isoformat(),
        "api_key_present": bool(api_key),
        "timeframes": {},
        "note": (
            "Coverage diagnostic only. It does not download historical "
            "candles or establish broker MT5 feed equivalence."
        ),
        "broker_mt5_connected": False,
        "trading_enabled": False,
        "automatic_order_execution": False,
    }

    if not api_key:
        report["error"] = "TWELVE_DATA_API_KEY is not configured."
    else:
        for name, interval in TIMEFRAMES.items():
            try:
                report["timeframes"][name] = check_timeframe(
                    name, interval, api_key
                )
            except requests.RequestException as exc:
                report["timeframes"][name] = {
                    "timeframe": name,
                    "interval": interval,
                    "status": "REQUEST_ERROR",
                    "message": "HTTP/network request failed; details suppressed to protect the API key.",
                    "error_type": type(exc).__name__,
                }
            except (ValueError, TypeError) as exc:
                report["timeframes"][name] = {
                    "timeframe": name,
                    "interval": interval,
                    "status": "ERROR",
                    "message": str(exc),
                }

    with open(OUTPUT_FILE, "w", encoding="utf-8") as file:
        json.dump(report, file, indent=2, allow_nan=False)

    print(json.dumps(report, indent=2))
    print("Coverage check finished; no MT5 connection or trades.")


if __name__ == "__main__":
    main()
