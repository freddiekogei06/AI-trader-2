"""Read-only candle data validation."""

import math
import time


def validate_candles(
    rates,
    minimum=50,
    expected_interval_seconds=None,
    max_gap_intervals=3,
    max_flat_fraction=0.20,
    now_timestamp=None,
    max_age_seconds=None,
):
    """Validate candle timestamps, OHLC prices, gaps and freshness."""

    # Validate configuration first.
    if not isinstance(minimum, int) or isinstance(minimum, bool):
        return False, "Invalid minimum candle count."

    if minimum < 1:
        return False, "Invalid minimum candle count."

    if expected_interval_seconds is not None:
        if (
            not isinstance(expected_interval_seconds, (int, float))
            or isinstance(expected_interval_seconds, bool)
            or not math.isfinite(expected_interval_seconds)
            or expected_interval_seconds <= 0
        ):
            return False, "Invalid expected candle interval."

    if (
        not isinstance(max_gap_intervals, (int, float))
        or isinstance(max_gap_intervals, bool)
        or not math.isfinite(max_gap_intervals)
        or max_gap_intervals < 1
    ):
        return False, "Invalid maximum gap setting."

    if (
        not isinstance(max_flat_fraction, (int, float))
        or isinstance(max_flat_fraction, bool)
        or not math.isfinite(max_flat_fraction)
        or not 0 <= max_flat_fraction <= 1
    ):
        return False, "Invalid flat-candle threshold."

    if max_age_seconds is not None:
        if (
            not isinstance(max_age_seconds, (int, float))
            or isinstance(max_age_seconds, bool)
            or not math.isfinite(max_age_seconds)
            or max_age_seconds <= 0
        ):
            return False, "Invalid maximum candle age."

    if rates is None:
        return False, "Insufficient candle history."

    try:
        if len(rates) < minimum:
            return False, "Insufficient candle history."
    except TypeError:
        return False, "Invalid candle collection."

    previous_time = None
    flat_candles = 0
    checked_candles = 0

    for index, row in enumerate(rates):
        try:
            raw_timestamp = row["time"]

            if isinstance(raw_timestamp, bool):
                raise ValueError("Boolean timestamp")

            timestamp = int(raw_timestamp)

            if timestamp != float(raw_timestamp) or timestamp <= 0:
                return False, f"Invalid timestamp at candle {index}."

            if previous_time is not None:
                if timestamp <= previous_time:
                    return (
                        False,
                        f"Duplicate or out-of-order candle at index {index}.",
                    )

                if expected_interval_seconds is not None:
                    gap = timestamp - previous_time
                    maximum_gap = (
                        expected_interval_seconds * max_gap_intervals
                    )

                    if gap > maximum_gap:
                        return (
                            False,
                            f"Large timestamp gap before candle {index}: "
                            f"{gap} seconds.",
                        )

            previous_time = timestamp

            open_price = float(row["open"])
            high_price = float(row["high"])
            low_price = float(row["low"])
            close_price = float(row["close"])

        except (
            KeyError,
            TypeError,
            ValueError,
            OverflowError,
        ):
            return False, f"Missing or invalid data at candle {index}."

        prices = [
            open_price,
            high_price,
            low_price,
            close_price,
        ]

        if not all(math.isfinite(price) for price in prices):
            return False, f"Invalid numeric price at candle {index}."

        if any(price <= 0 for price in prices):
            return False, f"Non-positive price at candle {index}."

        if high_price < max(open_price, close_price, low_price):
            return False, f"Invalid candle high at index {index}."

        if low_price > min(open_price, close_price, high_price):
            return False, f"Invalid candle low at index {index}."

        checked_candles += 1

        if open_price == high_price == low_price == close_price:
            flat_candles += 1

    if max_age_seconds is not None:
        try:
            current_time = (
                time.time()
                if now_timestamp is None
                else float(now_timestamp)
            )
        except (TypeError, ValueError, OverflowError):
            return False, "Invalid current timestamp."

        if not math.isfinite(current_time):
            return False, "Invalid current timestamp."

        newest_time = int(rates[-1]["time"])
        age_seconds = current_time - newest_time

        if age_seconds < 0:
            return False, "Newest candle timestamp is in the future."

        if age_seconds > max_age_seconds:
            return (
                False,
                f"Stale candle data: newest candle is "
                f"{age_seconds:.0f} seconds old.",
            )

    flat_fraction = flat_candles / checked_candles

    if flat_fraction > max_flat_fraction:
        return (
            False,
            f"Too many flat candles: {flat_fraction:.1%}.",
        )

    return True, "Candle validation passed."
