"""
Gold Signal Scanner — technical indicator calculations.

Pure calculations only:
No trading, broker connection or order execution.
"""

import math


def _validate_numbers(values, name):
    """Check that a sequence contains finite numeric values."""
    try:
        numbers = [float(value) for value in values]
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{name} must contain valid numbers.")

    if not all(math.isfinite(value) for value in numbers):
        raise ValueError(f"{name} contains NaN or infinity.")

    return numbers


def calculate_ema(values, period):
    """Return EMA values; None means insufficient history."""
    if not isinstance(period, int) or isinstance(period, bool):
        raise ValueError("Period must be a positive integer.")

    if period < 1:
        raise ValueError("Period must be at least 1.")

    values = _validate_numbers(values, "EMA input")
    result = [None] * len(values)

    if len(values) < period:
        return result

    ema = sum(values[:period]) / period
    result[period - 1] = ema
    multiplier = 2 / (period + 1)

    for i in range(period, len(values)):
        ema = (
            values[i] * multiplier
            + ema * (1 - multiplier)
        )
        result[i] = ema

    return result


def calculate_rsi(closes, period=14):
    """Return RSI values using Wilder smoothing."""
    if not isinstance(period, int) or isinstance(period, bool):
        raise ValueError("Period must be a positive integer.")

    if period < 1:
        raise ValueError("Period must be at least 1.")

    closes = _validate_numbers(closes, "RSI input")
    result = [None] * len(closes)

    if len(closes) <= period:
        return result

    changes = [
        closes[i] - closes[i - 1]
        for i in range(1, len(closes))
    ]

    gains = [max(change, 0) for change in changes]
    losses = [max(-change, 0) for change in changes]

    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period

    def rsi_value(gain, loss):
        if gain == 0 and loss == 0:
            return 50.0

        if loss == 0:
            return 100.0

        if gain == 0:
            return 0.0

        relative_strength = gain / loss
        return 100 - (100 / (1 + relative_strength))

    result[period] = rsi_value(avg_gain, avg_loss)

    for i in range(period + 1, len(closes)):
        avg_gain = (
            avg_gain * (period - 1) + gains[i - 1]
        ) / period

        avg_loss = (
            avg_loss * (period - 1) + losses[i - 1]
        ) / period

        result[i] = rsi_value(avg_gain, avg_loss)

    return result


def calculate_atr(highs, lows, closes, period=14):
    """Return ATR values using Wilder smoothing."""
    if not isinstance(period, int) or isinstance(period, bool):
        raise ValueError("Period must be a positive integer.")

    if period < 1:
        raise ValueError("Period must be at least 1.")

    highs = _validate_numbers(highs, "ATR high input")
    lows = _validate_numbers(lows, "ATR low input")
    closes = _validate_numbers(closes, "ATR close input")

    if not (len(highs) == len(lows) == len(closes)):
        raise ValueError("High, low and close lengths must match.")

    for i in range(len(closes)):
        if min(highs[i], lows[i], closes[i]) <= 0:
            raise ValueError("ATR prices must be positive.")

        if highs[i] < max(lows[i], closes[i]):
            raise ValueError(f"Invalid ATR high at index {i}.")

        if lows[i] > min(highs[i], closes[i]):
            raise ValueError(f"Invalid ATR low at index {i}.")

    result = [None] * len(closes)

    if len(closes) <= period:
        return result

    true_ranges = []

    for i in range(len(closes)):
        if i == 0:
            true_range = highs[i] - lows[i]
        else:
            true_range = max(
                highs[i] - lows[i],
                abs(highs[i] - closes[i - 1]),
                abs(lows[i] - closes[i - 1]),
            )

        true_ranges.append(true_range)

    atr = sum(true_ranges[1:period + 1]) / period
    result[period] = atr

    for i in range(period + 1, len(closes)):
        atr = (
            atr * (period - 1) + true_ranges[i]
        ) / period
        result[i] = atr

    return result


def analyse_candles(candles):
    """Calculate indicators from validated OHLC candles."""
    if not candles:
        raise ValueError("No candles supplied.")

    closes = []
    highs = []
    lows = []

    for index, candle in enumerate(candles):
        try:
            open_price = float(candle["open"])
            high_price = float(candle["high"])
            low_price = float(candle["low"])
            close_price = float(candle["close"])
        except (KeyError, TypeError, ValueError, OverflowError):
            raise ValueError(
                f"Missing or invalid OHLC data at candle {index}."
            )

        prices = [
            open_price,
            high_price,
            low_price,
            close_price,
        ]

        if not all(math.isfinite(price) for price in prices):
            raise ValueError(
                f"Invalid numeric OHLC data at candle {index}."
            )

        if any(price <= 0 for price in prices):
            raise ValueError(
                f"Non-positive OHLC price at candle {index}."
            )

        if high_price < max(open_price, close_price, low_price):
            raise ValueError(
                f"Invalid candle high at index {index}."
            )

        if low_price > min(open_price, close_price, high_price):
            raise ValueError(
                f"Invalid candle low at index {index}."
            )

        closes.append(close_price)
        highs.append(high_price)
        lows.append(low_price)

    ema20 = calculate_ema(closes, 20)
    ema50 = calculate_ema(closes, 50)
    rsi14 = calculate_rsi(closes, 14)
    atr14 = calculate_atr(highs, lows, closes, 14)

    latest_values = (
        ema20[-1],
        ema50[-1],
        rsi14[-1],
        atr14[-1],
    )

    ready = all(value is not None for value in latest_values)

    return {
        "close": closes[-1],
        "ema20": ema20[-1],
        "ema50": ema50[-1],
        "rsi14": rsi14[-1],
        "atr14": atr14[-1],
        "candles_used": len(candles),
        "status": "READY" if ready else "NEED MORE CANDLES",
    }
