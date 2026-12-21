
"""
Gold Signal Scanner - Signal and Risk Integration

Reads gold_analysis.json and calculates theoretical risk.
No MT5 connection. No order placement.
"""

import json
from datetime import datetime, timezone
from pathlib import Path

from risk_calculator import calculate_position_size


ANALYSIS_FILE = Path("gold_analysis.json")

ACCOUNT_BALANCE = 10000.00
RISK_PERCENT = 0.5

MAX_ANALYSIS_AGE_SECONDS = 1200
MAX_FUTURE_SECONDS = 5

EXPECTED_SYMBOL = "XAU/USD"
EXPECTED_FEED = "EXTERNAL MARKET DATA — TWELVE DATA"

REQUIRED_TIMEFRAMES = ("M5", "M15", "H1")


def load_analysis():
    """Load analysis and reject unexpected or unsafe data."""

    if not ANALYSIS_FILE.exists():
        raise FileNotFoundError("gold_analysis.json was not found.")

    with ANALYSIS_FILE.open("r", encoding="utf-8") as file:
        data = json.load(file)

    if data.get("symbol") != EXPECTED_SYMBOL:
        raise ValueError("Unexpected market symbol.")

    if data.get("feed_type") != EXPECTED_FEED:
        raise ValueError("Unexpected market data feed.")

    if data.get("experimental") is not True:
        raise ValueError("Analysis must be marked experimental.")

    safety_flags = (
        "broker_mt5_connected",
        "trading_enabled",
        "automatic_order_execution",
    )

    for flag in safety_flags:
        if data.get(flag) is not False:
            raise ValueError(f"Safety check failed: {flag}")

    return data


def check_analysis_freshness(data, now=None):
    """Reject missing, invalid, stale, or future-dated analysis."""

    generated_at = data.get("generated_at_utc")

    if not isinstance(generated_at, str) or not generated_at.strip():
        return False, "Analysis timestamp is missing."

    try:
        timestamp = datetime.fromisoformat(
            generated_at.replace("Z", "+00:00")
        )
    except ValueError:
        return False, "Analysis timestamp is invalid."

    if timestamp.tzinfo is None:
        return False, "Analysis timestamp has no timezone."

    timestamp = timestamp.astimezone(timezone.utc)

    if now is None:
        now = datetime.now(timezone.utc)
    elif now.tzinfo is None:
        return False, "Current time must include a timezone."
    else:
        now = now.astimezone(timezone.utc)

    age_seconds = (now - timestamp).total_seconds()

    if age_seconds < -MAX_FUTURE_SECONDS:
        return False, "Analysis timestamp is in the future."

    if age_seconds > MAX_ANALYSIS_AGE_SECONDS:
        return False, "Analysis is older than 20 minutes."

    return True, "Analysis timestamp is valid and fresh."


def analyse_signal(data, now=None):
    """Accept a signal only when all required checks pass."""

    fresh, freshness_reason = check_analysis_freshness(data, now)

    if not fresh:
        return {
            "signal": "WAIT",
            "reason": freshness_reason,
        }

    multi = data.get("multi_timeframe", {})
    timeframes = data.get("timeframes", {})

    if not isinstance(multi, dict) or not isinstance(timeframes, dict):
        return {
            "signal": "WAIT",
            "reason": "Multi-timeframe analysis is missing or invalid.",
        }

    signal = multi.get("signal")

    if signal not in ("BUY", "SELL"):
        return {
            "signal": "WAIT",
            "reason": "Overall analysis has not confirmed BUY or SELL.",
        }

    if multi.get("status") != "CONFIRMED":
        return {
            "signal": "WAIT",
            "reason": "Multi-timeframe confirmation is incomplete.",
        }

    for timeframe in REQUIRED_TIMEFRAMES:
        frame = timeframes.get(timeframe)

        if not isinstance(frame, dict):
            return {
                "signal": "WAIT",
                "reason": f"{timeframe} analysis is missing.",
            }

        if frame.get("status") != "FRESH":
            return {
                "signal": "WAIT",
                "reason": f"{timeframe} data is not fresh.",
            }

        if frame.get("signal") != signal:
            return {
                "signal": "WAIT",
                "reason": f"{timeframe} does not agree with the overall signal.",
            }

    return {
        "signal": signal,
        "reason": "All required timeframes agree. This remains experimental analysis.",
    }


def calculate_risk_preview(data, entry_price, stop_loss_price, now=None):
    """Calculate an estimated position size without placing an order."""

    assessment = analyse_signal(data, now)
    signal = assessment["signal"]

    if signal not in ("BUY", "SELL"):
        return {
            "signal": "WAIT",
            "reason": assessment["reason"],
            "volume": None,
            "risk_budget": None,
            "estimated_loss": None,
            "currency": "USD",
            "trading_enabled": False,
            "automatic_order_execution": False,
        }

    result = calculate_position_size(
        balance=ACCOUNT_BALANCE,
        risk_percent=RISK_PERCENT,
        entry_price=entry_price,
        stop_loss_price=stop_loss_price,
        side=signal,
    )

    return {
        "signal": signal,
        "reason": assessment["reason"],
        "volume": result.get("volume"),
        "risk_budget": result.get("risk_budget"),
        "estimated_loss": result.get("estimated_loss"),
        "currency": "USD",
        "trading_enabled": False,
        "automatic_order_execution": False,
    }


def main():
    print("=" * 55)
    print("GOLD SIGNAL SCANNER - RISK PREVIEW")
    print("EXPERIMENTAL ANALYSIS ONLY")
    print("TRADING DISABLED")
    print("AUTOMATIC ORDER EXECUTION DISABLED")
    print("=" * 55)

    try:
        data = load_analysis()
        assessment = analyse_signal(data)

        print("Symbol:", data.get("symbol"))
        print("Feed:", data.get("feed_type"))
        print("Signal:", assessment["signal"])
        print("Reason:", assessment["reason"])

        if assessment["signal"] in ("BUY", "SELL"):
            print()
            print("A confirmed analysis is available.")
            print("Entry and stop-loss prices are required")
            print("for a separate theoretical risk preview.")
            print("No position has been opened.")
        else:
            print()
            print("Risk calculation skipped because the signal is WAIT.")

    except (OSError, ValueError, TypeError, json.JSONDecodeError) as error:
        print("SAFE STOP:", error)
        print("Signal: WAIT")
        print("No risk calculation or trade was performed.")

    print()
    print("Trading enabled: False")
    print("Automatic order execution: False")


if __name__ == "__main__":
    main()
