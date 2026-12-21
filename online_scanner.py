"""Read-only multi-timeframe gold signal scanner.

Uses Twelve Data external market data, not the broker's exact MT5 feed.
Does not connect to MT5 or execute trades.
"""

import json
import math
import os
from datetime import datetime, timezone

import pandas as pd
import requests

from candle_validation import validate_candles


API_URL = "https://api.twelvedata.com/time_series"
DERIV_WS_URL = "wss://api.derivws.com/trading/v1/options/ws/public"
OUTPUT_FILE = "gold_analysis.json"
SYMBOL = "XAU/USD"
DERIV_SYMBOL = "frxXAUUSD"
CANDLE_COUNT = 100
MINIMUM_CANDLES = 55

MIN_EMA_SEPARATION_ATR = 0.15
FEED_TYPE = "EXTERNAL MARKET DATA — TWELVE DATA"
DERIV_FEED_TYPE = "EXTERNAL MARKET DATA — DERIV PUBLIC"

TIMEFRAMES = {
    "M5": {
        "interval": "5min",
        "seconds": 300,
        "max_age": 7,
    },
    "M15": {
        "interval": "15min",
        "seconds": 900,
        "max_age": 20,
    },
    "H1": {
        "interval": "1h",
        "seconds": 3600,
        "max_age": 70,
    },
}

SAFETY_FLAGS = {
    "broker_mt5_connected": False,
    "trading_enabled": False,
    "automatic_order_execution": False,
}


def utc_now():
    """Return the current UTC time."""
    return datetime.now(timezone.utc)


def finite_number(value):
    """Check whether a value can be converted to a finite float."""
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


def parse_candle_timestamp(value):
    """Parse a Twelve Data timestamp as UTC."""
    if not isinstance(value, str):
        raise ValueError("Invalid candle timestamp.")

    try:
        parsed = datetime.strptime(
            value,
            "%Y-%m-%d %H:%M:%S",
        )
    except ValueError as exc:
        raise ValueError("Invalid candle timestamp.") from exc

    return parsed.replace(tzinfo=timezone.utc)


def _finalize_candles(settings, rows, max_gap_intervals):
    """Sort, validate and return closed candles from a market-data source."""
    frame = pd.DataFrame(rows)

    if frame["timestamp"].duplicated().any():
        raise ValueError("Duplicate candle timestamps returned.")

    frame = (
        frame.sort_values("timestamp")
        .reset_index(drop=True)
    )

    if not frame["timestamp"].is_monotonic_increasing:
        raise ValueError("Candle timestamps are out of order.")

    now = utc_now()
    interval_seconds = settings["seconds"]
    frame["candle_end"] = (
        frame["timestamp"].apply(
            lambda value: value.timestamp() + interval_seconds
        )
    )
    frame = frame[
        frame["candle_end"] <= now.timestamp()
    ].copy().reset_index(drop=True)

    if len(frame) < MINIMUM_CANDLES:
        raise ValueError(
            f"Insufficient closed candles: {len(frame)}."
        )

    gaps = frame["timestamp"].diff().dt.total_seconds()
    maximum_gap = interval_seconds * max_gap_intervals

    if (gaps.dropna() > maximum_gap).any():
        raise ValueError("Candle history contains a timestamp gap.")

    validation_rows = [
        {
            "time": int(row["timestamp"].timestamp()),
            "open": float(row["open"]),
            "high": float(row["high"]),
            "low": float(row["low"]),
            "close": float(row["close"]),
        }
        for _, row in frame.iterrows()
    ]
    is_valid, validation_message = validate_candles(
        validation_rows,
        minimum=MINIMUM_CANDLES,
        expected_interval_seconds=interval_seconds,
        max_gap_intervals=max_gap_intervals,
        max_flat_fraction=0.20,
    )

    if not is_valid:
        raise ValueError(
            f"Candle validation failed: {validation_message}"
        )

    latest = frame.iloc[-1]
    candle_end = float(latest["candle_end"])
    age_seconds = now.timestamp() - candle_end

    if age_seconds < 0:
        raise ValueError("Candle closing time is in the future.")

    age_minutes = age_seconds / 60

    if age_minutes > settings["max_age"]:
        raise ValueError(
            f"Stale candle: {age_minutes:.1f} minutes since close."
        )

    return frame, latest, age_minutes, candle_end


def get_candles(timeframe, settings, api_key):
    """Fetch and validate Twelve Data candles or use public Deriv data."""
    if not api_key:
        return get_deriv_candles(timeframe, settings)

    params = {
        "symbol": SYMBOL,
        "interval": settings["interval"],
        "outputsize": CANDLE_COUNT,
        "timezone": "UTC",
        "apikey": api_key,
    }

    response = requests.get(
        API_URL,
        params=params,
        timeout=30,
    )
    response.raise_for_status()

    payload = response.json()

    if not isinstance(payload, dict):
        raise ValueError("Invalid Twelve Data response.")

    if payload.get("status") == "error" or "code" in payload:
        raise ValueError(
            str(payload.get("message", "Twelve Data API error."))
        )

    values = payload.get("values")

    if not isinstance(values, list) or not values:
        raise ValueError("Candle history is missing or empty.")

    rows = []

    # Reject malformed records instead of silently ignoring them.
    for index, item in enumerate(values):
        if not isinstance(item, dict):
            raise ValueError(
                f"Invalid candle record at index {index}."
            )

        try:
            candle = {
                "timestamp": parse_candle_timestamp(item["datetime"]),
                "open": float(item["open"]),
                "high": float(item["high"]),
                "low": float(item["low"]),
                "close": float(item["close"]),
            }
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise ValueError(
                f"Missing or invalid candle data at index {index}."
            ) from exc

        prices = [
            candle["open"],
            candle["high"],
            candle["low"],
            candle["close"],
        ]

        if not all(finite_number(price) for price in prices):
            raise ValueError(
                f"Non-finite price at candle index {index}."
            )

        if min(prices) <= 0:
            raise ValueError(
                f"Non-positive price at candle index {index}."
            )

        if candle["high"] < max(
            candle["open"],
            candle["close"],
            candle["low"],
        ):
            raise ValueError(
                f"Invalid candle high at index {index}."
            )

        if candle["low"] > min(
            candle["open"],
            candle["close"],
            candle["high"],
        ):
            raise ValueError(
                f"Invalid candle low at index {index}."
            )

        rows.append(candle)

    return _finalize_candles(
        settings,
        rows,
        max_gap_intervals=1,
    )


def get_deriv_candles(timeframe, settings):
    """Fetch, normalize and validate closed candles from Deriv's public feed."""
    try:
        import websocket
    except ImportError as exc:
        raise ValueError(
            "websocket-client is required for the public Deriv feed."
        ) from exc

    request = {
        "ticks_history": DERIV_SYMBOL,
        "end": "latest",
        "count": CANDLE_COUNT,
        "style": "candles",
        "granularity": settings["seconds"],
        "adjust_start_time": 1,
        "req_id": 1,
    }

    connection = websocket.create_connection(
        DERIV_WS_URL,
        timeout=15,
    )

    try:
        connection.send(json.dumps(request))

        while True:
            response = json.loads(connection.recv())

            if response.get("req_id") != request["req_id"]:
                continue

            if response.get("error"):
                message = response["error"].get(
                    "message",
                    "Deriv public market-data error.",
                )
                raise ValueError(str(message))

            if response.get("msg_type") == "candles":
                candles = response.get("candles")
                break
    except websocket.WebSocketTimeoutException as exc:
        raise ValueError(
            "Deriv public market-data request timed out."
        ) from exc
    finally:
        connection.close()

    if not isinstance(candles, list) or not candles:
        raise ValueError("Deriv returned no candle history.")

    rows = []

    for index, item in enumerate(candles):
        if not isinstance(item, dict):
            raise ValueError(
                f"Invalid Deriv candle record at index {index}."
            )

        try:
            row = {
                "timestamp": datetime.fromtimestamp(
                    float(item["epoch"]),
                    tz=timezone.utc,
                ),
                "open": float(item["open"]),
                "high": float(item["high"]),
                "low": float(item["low"]),
                "close": float(item["close"]),
            }
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise ValueError(
                f"Missing or invalid Deriv candle data at index {index}."
            ) from exc

        rows.append(row)

    # Deriv omits some market-closure candles; the newest-candle age is
    # still checked separately against the timeframe's strict freshness limit.
    return _finalize_candles(
        settings,
        rows,
        max_gap_intervals=72,
    )


def calculate_indicators(frame):
    """Calculate EMA20, EMA50, RSI14, and ATR14."""
    close = frame["close"].astype(float)
    high = frame["high"].astype(float)
    low = frame["low"].astype(float)

    ema20 = close.ewm(
        span=20,
        adjust=False,
    ).mean()

    ema50 = close.ewm(
        span=50,
        adjust=False,
    ).mean()

    change = close.diff()
    gains = change.clip(lower=0)
    losses = -change.clip(upper=0)

    average_gain = gains.ewm(
        alpha=1 / 14,
        adjust=False,
        min_periods=14,
    ).mean()

    average_loss = losses.ewm(
        alpha=1 / 14,
        adjust=False,
        min_periods=14,
    ).mean()

    relative_strength = average_gain / average_loss
    rsi14 = 100 - (100 / (1 + relative_strength))

    # Handle periods with no gains or no losses.
    rsi14 = rsi14.where(average_loss != 0, 100)
    rsi14 = rsi14.where(average_gain != 0, 0)

    true_range = pd.concat(
        [
            high - low,
            (high - close.shift()).abs(),
            (low - close.shift()).abs(),
        ],
        axis=1,
    ).max(axis=1)

    atr14 = true_range.ewm(
        alpha=1 / 14,
        adjust=False,
        min_periods=14,
    ).mean()

    return ema20, ema50, rsi14, atr14


def assess_signal(close, ema20, ema50, rsi14, atr14):
    """Produce an experimental assessment without placing trades."""
    values = [close, ema20, ema50, rsi14, atr14]

    if not all(finite_number(value) for value in values):
        return (
            "WAIT",
            "Indicator values are unavailable or invalid.",
            None,
        )

    close, ema20, ema50, rsi14, atr14 = map(float, values)

    if min(close, ema20, ema50, atr14) <= 0:
        return (
            "WAIT",
            "Invalid price or ATR value.",
            None,
        )

    if not 0 <= rsi14 <= 100:
        return (
            "WAIT",
            "RSI is outside its valid range.",
            None,
        )

    separation = abs(ema20 - ema50) / atr14

    if separation < MIN_EMA_SEPARATION_ATR:
        return (
            "WAIT",
            "EMA separation is too small relative to ATR.",
            separation,
        )

    if close > ema20 > ema50 and 50 <= rsi14 < 68:
        return (
            "BUY",
            "Bullish EMA alignment and RSI filter passed.",
            separation,
        )

    if close < ema20 < ema50 and 32 < rsi14 <= 50:
        return (
            "SELL",
            "Bearish EMA alignment and RSI filter passed.",
            separation,
        )

    return (
        "WAIT",
        "Trend and RSI conditions do not fully agree.",
        separation,
    )


def analyse_timeframe(timeframe, settings, api_key):
    """Analyse one timeframe using validated closed candles."""
    frame, latest, age_minutes, candle_end = get_candles(
        timeframe,
        settings,
        api_key,
    )

    ema20, ema50, rsi14, atr14 = calculate_indicators(frame)

    indicator_values = [
        ema20.iloc[-1],
        ema50.iloc[-1],
        rsi14.iloc[-1],
        atr14.iloc[-1],
    ]

    if not all(finite_number(value) for value in indicator_values):
        raise ValueError(
            "One or more indicators are unavailable or invalid."
        )

    close_value = float(latest["close"])
    ema20_value = float(ema20.iloc[-1])
    ema50_value = float(ema50.iloc[-1])
    rsi_value = float(rsi14.iloc[-1])
    atr_value = float(atr14.iloc[-1])

    signal, reason, separation = assess_signal(
        close_value,
        ema20_value,
        ema50_value,
        rsi_value,
        atr_value,
    )

    return {
        "timeframe": timeframe,
        "signal": signal,
        "signal_reason": reason,
        "latest_time_utc": latest["timestamp"].isoformat(),
        "candle_end_time_utc": datetime.fromtimestamp(
            candle_end,
            tz=timezone.utc,
        ).isoformat(),
        "age_minutes": round(age_minutes, 2),
        "candles_used": int(len(frame)),
        "close": close_value,
        "ema20": ema20_value,
        "ema50": ema50_value,
        "rsi14": rsi_value,
        "atr14": atr_value,
        "ema_separation_atr": (
            round(separation, 4)
            if separation is not None
            else None
        ),
        "status": "FRESH",
    }


def build_multi_timeframe_assessment(timeframes):
    """Require fresh M5, M15, and H1 results before confirmation."""
    required = ("M5", "M15", "H1")

    for timeframe in required:
        result = timeframes.get(timeframe)

        if not isinstance(result, dict):
            return {
                "signal": "WAIT",
                "status": "INCOMPLETE",
                "reason": f"{timeframe} analysis is unavailable.",
                "confirmed_timeframes": [],
            }

        if result.get("status") != "FRESH":
            return {
                "signal": "WAIT",
                "status": "INCOMPLETE",
                "reason": f"{timeframe} data is not fresh.",
                "confirmed_timeframes": [],
            }

        if result.get("signal") not in ("BUY", "SELL", "WAIT"):
            return {
                "signal": "WAIT",
                "status": "INCOMPLETE",
                "reason": f"{timeframe} signal is invalid.",
                "confirmed_timeframes": [],
            }

    signals = [timeframes[name]["signal"] for name in required]

    if all(signal == "BUY" for signal in signals):
        return {
            "signal": "BUY",
            "status": "CONFIRMED",
            "reason": "M5, M15 and H1 all agree on BUY.",
            "confirmed_timeframes": list(required),
        }

    if all(signal == "SELL" for signal in signals):
        return {
            "signal": "SELL",
            "status": "CONFIRMED",
            "reason": "M5, M15 and H1 all agree on SELL.",
            "confirmed_timeframes": list(required),
        }

    if "WAIT" in signals:
        reason = (
            "At least one timeframe returned WAIT; "
            "full confirmation is incomplete."
        )
    else:
        reason = (
            "M5, M15 and H1 disagree; "
            "full confirmation is not available."
        )

    return {
        "signal": "WAIT",
        "status": "NOT_CONFIRMED",
        "reason": reason,
        "confirmed_timeframes": [],
    }


def write_output(output):
    """Write JSON while preserving all safety flags."""
    output.update(SAFETY_FLAGS)

    with open(
        OUTPUT_FILE,
        "w",
        encoding="utf-8",
    ) as file:
        json.dump(
            output,
            file,
            indent=2,
            allow_nan=False,
        )


def main():
    """Run the scanner and always produce a safe result."""
    api_key = os.environ.get("TWELVE_DATA_API_KEY") or None
    feed_type = FEED_TYPE if api_key else DERIV_FEED_TYPE

    output = {
        "feed_type": feed_type,
        "symbol": SYMBOL,
        "provider_symbol": SYMBOL if api_key else DERIV_SYMBOL,
        **SAFETY_FLAGS,
        "experimental": True,
        "generated_at_utc": utc_now().isoformat(),
        "timeframes": {},
        "timeframe_status": {},
        "errors": {},
    }

    for timeframe, settings in TIMEFRAMES.items():
        try:
            result = analyse_timeframe(
                timeframe,
                settings,
                api_key,
            )

            output["timeframes"][timeframe] = result
            output["timeframe_status"][timeframe] = result["status"]

        except Exception as exc:
            message = str(exc)
            lower_message = message.lower()

            is_stale = (
                "stale" in lower_message
                or "minutes since close" in lower_message
                or "closing time is in the future" in lower_message
            )

            status = "STALE" if is_stale else "ERROR"

            output["timeframe_status"][timeframe] = status
            output["errors"][timeframe] = message

            output["timeframes"][timeframe] = {
                "timeframe": timeframe,
                "signal": "WAIT",
                "signal_reason": (
                    "Data is stale."
                    if is_stale
                    else "Analysis failed; confirmation unavailable."
                ),
                "status": status,
            }

    output["multi_timeframe"] = build_multi_timeframe_assessment(
        output["timeframes"]
    )

    write_output(output)


if __name__ == "__main__":
    main()
