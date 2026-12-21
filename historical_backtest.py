
"""Historical XAU/USD backtest.

Independent tests:
    M5, M15 and H1.

Combined test:
    M5 entry confirmed by M15 and H1.

Entry:
    Next M5 candle open.

Stop loss:
    1 x ATR.

Take profit:
    2 x ATR.

Higher-timeframe signals use only candles fully closed
by the time the M5 signal candle closes.

External Twelve Data feed only.
No MT5 connection. No order execution.
"""

import json
import math
import os
import sys
import time
import traceback
from bisect import bisect_right
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import pandas as pd
import requests

from daily_risk import (
    DAILY_LOSS_LIMIT_PERCENT,
    DAILY_LOSS_LIMIT_R,
    RISK_PER_TRADE_PERCENT,
    daily_loss_limit_reached,
)


API_URL = "https://api.twelvedata.com/time_series"
SYMBOL = "XAU/USD"
OUTPUT_FILE = "backtest_results.json"

HISTORY_DAYS = 90
MINIMUM_CANDLES = 100
MAX_API_ATTEMPTS = 3
API_RETRY_SECONDS = 20
MAX_TOTAL_RETRY_WAIT_SECONDS = 120
API_MIN_REQUEST_INTERVAL_SECONDS = 8

_last_api_request_at = None


class TwelveDataRateLimitError(ValueError):
    """Raised when Twelve Data rate limits persist after safe retries."""


# Keep each date-range request comfortably below Twelve Data's 5,000-point
# maximum. Requests are made sequentially to limit rate-limit pressure.
CHUNK_DAYS = {
    "5min": 15,
    "15min": 45,
    "1h": 90,
}

STOP_ATR_MULTIPLE = 1.0
TARGET_ATR_MULTIPLE = 2.0
MIN_EMA_SEPARATION_ATR = 0.15

TIMEFRAMES = {
    "M5": "5min",
    "M15": "15min",
    "H1": "1h",
}

INTERVAL_SECONDS = {
    "5min": 300,
    "15min": 900,
    "1h": 3600,
}

SAFETY_FLAGS = {
    "broker_mt5_connected": False,
    "trading_enabled": False,
    "automatic_order_execution": False,
    "real_trading_enabled": False,
}


def finite(value):
    """Check whether a value is a finite number."""
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


def validate_candle_gaps(frame, interval, short_gap_limit=6):
    """Validate timestamp spacing while distinguishing session breaks.

    A gap of 1 to short_gap_limit missing candles is treated as an
    unexplained data-quality failure. Larger gaps are reported as likely
    market/session closures rather than silently ignored or rejected.
    """
    if interval not in INTERVAL_SECONDS:
        raise ValueError(f"Unsupported candle interval: {interval}")

    if frame.empty:
        raise ValueError("Cannot validate an empty candle frame.")

    timestamps = pd.to_datetime(frame["timestamp"], utc=True)

    if timestamps.duplicated().any():
        raise ValueError("Duplicate candle timestamps.")
    if not timestamps.is_monotonic_increasing:
        raise ValueError("Candle timestamps are not strictly increasing.")

    interval_seconds = INTERVAL_SECONDS[interval]
    deltas = timestamps.diff().dropna().dt.total_seconds()
    unexplained_gaps = []
    session_breaks = []

    for index, delta in enumerate(deltas.tolist(), start=1):
        if delta <= 0 or delta % interval_seconds != 0:
            raise ValueError(
                f"Irregular candle timestamp spacing at row {index}."
            )

        missing = int(delta // interval_seconds) - 1
        if missing <= 0:
            continue

        detail = {
            "after_utc": timestamps.iloc[index - 1].isoformat(),
            "before_utc": timestamps.iloc[index].isoformat(),
            "missing_candles": missing,
        }

        if missing <= short_gap_limit:
            unexplained_gaps.append(detail)
        else:
            session_breaks.append(detail)

    if unexplained_gaps:
        first = unexplained_gaps[0]
        raise ValueError(
            "Historical candle data contains "
            f"{len(unexplained_gaps)} unexplained short gap(s); "
            f"first gap has {first['missing_candles']} missing candle(s)."
        )

    return {
        "status": "PASS",
        "unexplained_short_gaps": 0,
        "reported_session_breaks": len(session_breaks),
        "session_breaks": session_breaks,
        "note": (
            "Gaps longer than the short-gap threshold are reported as "
            "possible market/session closures and should be reviewed."
        ),
    }


def request_candle_batch(params):
    """Request data with pacing, Retry-After support and bounded retries."""
    global _last_api_request_at
    total_retry_wait = 0

    for attempt in range(MAX_API_ATTEMPTS):
        # Pace every request, including retries and separate timeframe chunks.
        if _last_api_request_at is not None:
            elapsed = time.monotonic() - _last_api_request_at
            pause = API_MIN_REQUEST_INTERVAL_SECONDS - elapsed
            if pause > 0:
                time.sleep(pause)

        try:
            response = requests.get(API_URL, params=params, timeout=45)
        except requests.RequestException:
            raise ValueError("Twelve Data network request failed.") from None
        finally:
            _last_api_request_at = time.monotonic()

        retry_after = None
        if response.status_code == 429:
            header = response.headers.get("Retry-After")
            if header:
                try:
                    retry_after = max(0, float(header))
                except (TypeError, ValueError):
                    try:
                        retry_time = parsedate_to_datetime(header)
                        if retry_time.tzinfo is None:
                            retry_time = retry_time.replace(tzinfo=timezone.utc)
                        retry_after = max(
                            0,
                            (retry_time - datetime.now(timezone.utc)).total_seconds(),
                        )
                    except (TypeError, ValueError, OverflowError):
                        retry_after = None

            if retry_after is None:
                retry_after = API_RETRY_SECONDS * (attempt + 1)

            remaining_budget = (
                MAX_TOTAL_RETRY_WAIT_SECONDS - total_retry_wait
            )
            if attempt + 1 >= MAX_API_ATTEMPTS or retry_after > remaining_budget:
                raise TwelveDataRateLimitError(
                    "Twelve Data rate limit reached; stopped after bounded "
                    "Retry-After-aware retries. Try again later."
                )

            time.sleep(retry_after)
            total_retry_wait += retry_after
            continue

        if response.status_code >= 400:
            raise ValueError(
                f"Twelve Data returned HTTP {response.status_code}."
            )

        try:
            payload = response.json()
        except ValueError:
            raise ValueError("Twelve Data returned invalid JSON.") from None

        if not isinstance(payload, dict):
            raise ValueError("Invalid API response.")

        if payload.get("status") == "error" or "code" in payload:
            code = str(payload.get("code", "")).strip()
            message = str(payload.get("message", "")).lower()
            is_rate_limit = (
                code in ("429", "4290", "403")
                and ("rate" in message or "limit" in message or code == "429")
            )
            if is_rate_limit:
                if attempt + 1 >= MAX_API_ATTEMPTS:
                    raise TwelveDataRateLimitError(
                        "Twelve Data rate limit reached after bounded retries."
                    )
                wait = API_RETRY_SECONDS * (attempt + 1)
                remaining_budget = (
                    MAX_TOTAL_RETRY_WAIT_SECONDS - total_retry_wait
                )
                if wait > remaining_budget:
                    raise TwelveDataRateLimitError(
                        "Twelve Data rate limit reached; retry budget exhausted."
                    )
                time.sleep(wait)
                total_retry_wait += wait
                continue

            # Never print provider messages: they may contain request URLs
            # or credentials. Keep the failure description generic.
            raise ValueError(
                "Twelve Data reported an API error; details withheld."
            )

        return payload

    raise TwelveDataRateLimitError(
        "Twelve Data rate limit reached after bounded retries."
    )

def download_candles(interval, api_key):
    """Download and validate a rolling 90-day history in bounded chunks."""
    if interval not in CHUNK_DAYS:
        raise ValueError(f"Unsupported candle interval: {interval}")

    interval_seconds = INTERVAL_SECONDS[interval]
    requested_end = datetime.now(timezone.utc).replace(microsecond=0)
    requested_start = requested_end - pd.Timedelta(days=HISTORY_DAYS)
    chunk_days = CHUNK_DAYS[interval]

    rows = []
    request_count = 0
    cursor = requested_start

    while cursor < requested_end:
        chunk_end = min(
            cursor + pd.Timedelta(days=chunk_days),
            requested_end,
        )

        params = {
            "symbol": SYMBOL,
            "interval": interval,
            "start_date": cursor.strftime("%Y-%m-%d %H:%M:%S"),
            "end_date": chunk_end.strftime("%Y-%m-%d %H:%M:%S"),
            "timezone": "UTC",
            "apikey": api_key,
        }

        payload = request_candle_batch(params)
        request_count += 1
        values = payload.get("values")

        if not isinstance(values, list) or not values:
            raise ValueError(
                f"No historical candles returned for {interval} "
                f"chunk {params['start_date']} to {params['end_date']}."
            )

        # A full 5,000-row response may indicate that the date chunk was
        # truncated by the provider. Fail safely rather than silently
        # accepting incomplete coverage.
        if len(values) >= 5000:
            raise ValueError(
                f"{interval} history chunk reached the 5,000-candle API "
                "limit; reduce the chunk size before retrying."
            )

        for index, item in enumerate(values):
            if not isinstance(item, dict):
                raise ValueError(f"Invalid candle at chunk row {index}.")

            try:
                timestamp = datetime.strptime(
                    item["datetime"],
                    "%Y-%m-%d %H:%M:%S",
                ).replace(tzinfo=timezone.utc)

                candle = {
                    "timestamp": timestamp,
                    "open": float(item["open"]),
                    "high": float(item["high"]),
                    "low": float(item["low"]),
                    "close": float(item["close"]),
                }
            except (KeyError, TypeError, ValueError, OverflowError) as exc:
                raise ValueError(
                    f"Invalid candle data in {interval} history chunk."
                ) from exc

            prices = [
                candle["open"], candle["high"],
                candle["low"], candle["close"],
            ]

            if not all(finite(price) and price > 0 for price in prices):
                raise ValueError(
                    f"Invalid price in {interval} history chunk."
                )

            if candle["high"] < max(
                candle["open"], candle["close"], candle["low"]
            ):
                raise ValueError("Historical candle has an invalid high.")

            if candle["low"] > min(
                candle["open"], candle["close"], candle["high"]
            ):
                raise ValueError("Historical candle has an invalid low.")

            # Date ranges are inclusive. Drop duplicate boundary records
            # only when their OHLC values match exactly.
            if timestamp < requested_start or timestamp > requested_end:
                continue
            rows.append(candle)

        # Move one second beyond the inclusive end boundary so adjacent
        # requests cannot return the same candle timestamp.
        cursor = chunk_end + pd.Timedelta(seconds=1)

    if not rows:
        raise ValueError(f"No {interval} candles were downloaded.")

    frame = pd.DataFrame(rows)
    frame = frame.sort_values("timestamp").reset_index(drop=True)

    duplicate_mask = frame["timestamp"].duplicated(keep=False)
    if duplicate_mask.any():
        duplicate_rows = frame.loc[duplicate_mask]
        for _, group in duplicate_rows.groupby("timestamp"):
            ohlc = group[["open", "high", "low", "close"]].drop_duplicates()
            if len(ohlc) > 1:
                raise ValueError(
                    "Conflicting OHLC values returned for a duplicate "
                    "historical candle timestamp."
                )
        frame = frame.drop_duplicates(
            subset=["timestamp"],
            keep="first",
        ).reset_index(drop=True)

    frame["end_time"] = frame["timestamp"].apply(
        lambda timestamp: timestamp.timestamp() + interval_seconds
    )

    now = datetime.now(timezone.utc).timestamp()
    frame = frame[
        (frame["end_time"] <= now)
        & (frame["timestamp"] >= requested_start)
    ].copy().reset_index(drop=True)

    if len(frame) < MINIMUM_CANDLES:
        raise ValueError(
            f"Only {len(frame)} closed {interval} candles returned "
            f"for the requested {HISTORY_DAYS}-day window; "
            f"at least {MINIMUM_CANDLES} are required."
        )

    frame.attrs["gap_validation"] = validate_candle_gaps(frame, interval)
    frame.attrs["download"] = {
        "requested_days": HISTORY_DAYS,
        "requested_start_utc": requested_start.isoformat(),
        "requested_end_utc": requested_end.isoformat(),
        "closed_candles_downloaded": len(frame),
        "sequential_api_requests": request_count,
        "chunk_days": chunk_days,
    }
    return frame

def calculate_indicators(frame):
    """Calculate EMA20, EMA50, RSI14 and ATR14."""
    close = frame["close"]
    high = frame["high"]
    low = frame["low"]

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

    # Handle the three zero-denominator cases explicitly:
    # no gains and no losses = neutral RSI; no losses = 100;
    # no gains = 0. This keeps flat-market RSI consistent with
    # the online scanner rather than incorrectly returning 0.
    no_gains = average_gain == 0
    no_losses = average_loss == 0
    rsi14 = rsi14.mask(no_gains & no_losses, 50)
    rsi14 = rsi14.mask(no_losses & ~no_gains, 100)
    rsi14 = rsi14.mask(no_gains & ~no_losses, 0)

    previous_close = close.shift()

    true_range = pd.concat(
        [
            high - low,
            (high - previous_close).abs(),
            (low - previous_close).abs(),
        ],
        axis=1,
    ).max(axis=1)

    atr14 = true_range.ewm(
        alpha=1 / 14,
        adjust=False,
        min_periods=14,
    ).mean()

    return ema20, ema50, rsi14, atr14


def get_signal(close, ema20, ema50, rsi, atr):
    """Apply the scanner's experimental signal conditions."""
    values = [close, ema20, ema50, rsi, atr]

    if not all(finite(value) for value in values):
        return "WAIT"

    close, ema20, ema50, rsi, atr = map(float, values)

    if min(close, ema20, ema50, atr) <= 0:
        return "WAIT"

    if not 0 <= rsi <= 100:
        return "WAIT"

    separation = abs(ema20 - ema50) / atr

    if separation < MIN_EMA_SEPARATION_ATR:
        return "WAIT"

    if close > ema20 > ema50 and 50 <= rsi < 68:
        return "BUY"

    if close < ema20 < ema50 and 32 < rsi <= 50:
        return "SELL"

    return "WAIT"


def build_signal_diagnostics(close, ema20, ema50, rsi, atr):
    """Record indicator context without changing signal decisions."""
    values = [close, ema20, ema50, rsi, atr]
    if not all(finite(value) for value in values):
        return {"status": "UNAVAILABLE"}

    close, ema20, ema50, rsi, atr = map(float, values)
    if atr <= 0:
        return {"status": "UNAVAILABLE"}

    return {
        "status": "RECORDED",
        "close": round(close, 5),
        "ema20": round(ema20, 5),
        "ema50": round(ema50, 5),
        "rsi14": round(rsi, 3),
        "atr14": round(atr, 5),
        "ema_separation_atr": round(abs(ema20 - ema50) / atr, 4),
        "close_to_ema20_atr": round((close - ema20) / atr, 4),
        "rsi_distance_from_50": round(rsi - 50, 3),
        "rsi_distance_from_68": round(68 - rsi, 3),
        "rsi_distance_from_32": round(rsi - 32, 3),
    }


def create_trade(signal, signal_candle, entry_candle, atr, diagnostics=None):
    """Create a simulated trade at the next candle's open."""
    if not finite(atr) or float(atr) <= 0:
        return None

    entry = float(entry_candle["open"])

    risk_distance = float(atr) * STOP_ATR_MULTIPLE
    reward_distance = float(atr) * TARGET_ATR_MULTIPLE

    if not finite(risk_distance) or risk_distance <= 0:
        return None

    if signal == "BUY":
        stop = entry - risk_distance
        target = entry + reward_distance
    elif signal == "SELL":
        stop = entry + risk_distance
        target = entry - reward_distance
    else:
        return None

    return {
        "side": signal,
        "signal_time": signal_candle["timestamp"].isoformat(),
        "entry_time": entry_candle["timestamp"].isoformat(),
        "entry": round(entry, 5),
        "stop_loss": round(stop, 5),
        "take_profit": round(target, 5),
        "risk_distance": risk_distance,
        "signal_diagnostics": diagnostics or {"status": "NOT_RECORDED"},
    }


def check_trade_exit(active_trade, candle):
    """Check stop loss and take profit on one candle."""
    side = active_trade["side"]
    stop = active_trade["stop_loss"]
    target = active_trade["take_profit"]

    if side == "BUY":
        stop_hit = candle["low"] <= stop
        target_hit = candle["high"] >= target
    else:
        stop_hit = candle["high"] >= stop
        target_hit = candle["low"] <= target

    # Conservative rule: stop loss first if both are touched.
    if stop_hit:
        exit_price = stop
        exit_reason = "STOP_LOSS"
    elif target_hit:
        exit_price = target
        exit_reason = "TAKE_PROFIT"
    else:
        return None

    risk_distance = active_trade["risk_distance"]

    if side == "BUY":
        result_r = (
            exit_price - active_trade["entry"]
        ) / risk_distance
    else:
        result_r = (
            active_trade["entry"] - exit_price
        ) / risk_distance

    return {
        **active_trade,
        "exit_time": candle["timestamp"].isoformat(),
        "exit_price": round(float(exit_price), 5),
        "exit_reason": exit_reason,
        "result_r": round(float(result_r), 3),
    }


def simulate_backtest(frame, start_time=None, allowed_directions=None):
    """Run one independent timeframe backtest, optionally after a UTC cutoff."""
    ema20, ema50, rsi14, atr14 = calculate_indicators(frame)

    trades = []
    active_trade = None

    for i in range(50, len(frame) - 1):
        candle = frame.iloc[i]

        if start_time is not None and candle["timestamp"] < start_time:
            continue

        if active_trade is not None:
            completed = check_trade_exit(
                active_trade,
                candle,
            )

            if completed is not None:
                trades.append(completed)
                active_trade = None

        if active_trade is not None:
            continue

        # Stop opening new simulated positions after the UTC daily
        # realized-loss limit has been reached.
        if daily_loss_limit_reached(
            trades,
            candle["timestamp"],
        ):
            continue

        signal = get_signal(
            candle["close"],
            ema20.iloc[i],
            ema50.iloc[i],
            rsi14.iloc[i],
            atr14.iloc[i],
        )

        if signal not in ("BUY", "SELL"):
            continue
        if allowed_directions is not None and signal not in allowed_directions:
            continue

        active_trade = create_trade(
            signal,
            candle,
            frame.iloc[i + 1],
            atr14.iloc[i],
            diagnostics=build_signal_diagnostics(
                candle["close"], ema20.iloc[i], ema50.iloc[i],
                rsi14.iloc[i], atr14.iloc[i],
            ),
        )

    open_trade = None

    if active_trade is not None:
        open_trade = {
            **active_trade,
            "status": "OPEN_AT_END_OF_DATA",
        }

    return trades, open_trade


def simulate_combined_backtest(frames, start_time=None, allowed_directions=None):
    """Test M5 entries confirmed by already-closed M15 and H1."""
    m5 = frames["M5"]
    m15 = frames["M15"]
    h1 = frames["H1"]

    m5_ema20, m5_ema50, m5_rsi, m5_atr = calculate_indicators(m5)

    m15_ema20, m15_ema50, m15_rsi, m15_atr = calculate_indicators(m15)

    h1_ema20, h1_ema50, h1_rsi, h1_atr = calculate_indicators(h1)

    m15_end_times = m15["end_time"].tolist()
    h1_end_times = h1["end_time"].tolist()

    trades = []
    active_trade = None

    for i in range(50, len(m5) - 1):
        candle = m5.iloc[i]

        if start_time is not None and candle["timestamp"] < start_time:
            continue

        # First check whether an existing trade exits.
        if active_trade is not None:
            completed = check_trade_exit(
                active_trade,
                candle,
            )

            if completed is not None:
                trades.append(completed)
                active_trade = None

        if active_trade is not None:
            continue

        # Stop opening new combined MTF positions after the UTC daily
        # realized-loss limit has been reached.
        if daily_loss_limit_reached(
            trades,
            candle["timestamp"],
        ):
            continue

        # The M5 signal becomes available only at candle close.
        signal_close_time = candle["end_time"]

        # Find the latest M15 and H1 candles fully closed
        # by the M5 signal candle's closing time.
        m15_index = bisect_right(
            m15_end_times,
            signal_close_time,
        ) - 1

        h1_index = bisect_right(
            h1_end_times,
            signal_close_time,
        ) - 1

        if m15_index < 50 or h1_index < 50:
            continue

        m5_signal = get_signal(
            candle["close"],
            m5_ema20.iloc[i],
            m5_ema50.iloc[i],
            m5_rsi.iloc[i],
            m5_atr.iloc[i],
        )

        m15_signal = get_signal(
            m15.iloc[m15_index]["close"],
            m15_ema20.iloc[m15_index],
            m15_ema50.iloc[m15_index],
            m15_rsi.iloc[m15_index],
            m15_atr.iloc[m15_index],
        )

        h1_signal = get_signal(
            h1.iloc[h1_index]["close"],
            h1_ema20.iloc[h1_index],
            h1_ema50.iloc[h1_index],
            h1_rsi.iloc[h1_index],
            h1_atr.iloc[h1_index],
        )

        # All three timeframes must agree.
        if not (
            m5_signal in ("BUY", "SELL")
            and m5_signal == m15_signal == h1_signal
        ):
            continue

        if allowed_directions is not None and m5_signal not in allowed_directions:
            continue

        # Enter at the next M5 candle's open.
        active_trade = create_trade(
            m5_signal,
            candle,
            m5.iloc[i + 1],
            m5_atr.iloc[i],
            diagnostics={
                "M5": build_signal_diagnostics(
                    candle["close"], m5_ema20.iloc[i], m5_ema50.iloc[i],
                    m5_rsi.iloc[i], m5_atr.iloc[i],
                ),
                "M15": build_signal_diagnostics(
                    m15.iloc[m15_index]["close"],
                    m15_ema20.iloc[m15_index], m15_ema50.iloc[m15_index],
                    m15_rsi.iloc[m15_index], m15_atr.iloc[m15_index],
                ),
                "H1": build_signal_diagnostics(
                    h1.iloc[h1_index]["close"],
                    h1_ema20.iloc[h1_index], h1_ema50.iloc[h1_index],
                    h1_rsi.iloc[h1_index], h1_atr.iloc[h1_index],
                ),
            },
        )

        if active_trade is not None:
            active_trade["confirmation"] = "M5 + M15 + H1"

    open_trade = None

    if active_trade is not None:
        open_trade = {
            **active_trade,
            "status": "OPEN_AT_END_OF_DATA",
        }

    return trades, open_trade


def calculate_statistics(trades):
    """Calculate performance in R units."""
    if not trades:
        return {
            "closed_trades": 0,
            "wins": 0,
            "losses": 0,
            "win_rate_percent": None,
            "net_result_r": 0,
            "profit_factor": None,
            "maximum_drawdown_r": 0,
        }

    results = [trade["result_r"] for trade in trades]

    wins = [value for value in results if value > 0]
    losses = [value for value in results if value < 0]

    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))

    equity = 0.0
    peak = 0.0
    maximum_drawdown = 0.0

    for result in results:
        equity += result
        peak = max(peak, equity)

        maximum_drawdown = max(
            maximum_drawdown,
            peak - equity,
        )

    profit_factor = (
        round(gross_profit / gross_loss, 3)
        if gross_loss > 0
        else None
    )

    return {
        "closed_trades": len(trades),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate_percent": round(
            len(wins) / len(trades) * 100,
            2,
        ),
        "net_result_r": round(sum(results), 3),
        "profit_factor": profit_factor,
        "maximum_drawdown_r": round(maximum_drawdown, 3),
    }


def calculate_cost_sensitivity(trades, cost_per_trade_r):
    """Recalculate results after an illustrative fixed cost per trade.

    Cost is expressed in R units per completed trade. It is a sensitivity
    assumption, not a measured Deriv spread, commission, or slippage value.
    """
    if not finite(cost_per_trade_r) or float(cost_per_trade_r) < 0:
        raise ValueError("Cost per trade must be a finite non-negative number.")

    cost = float(cost_per_trade_r)
    adjusted = []

    for trade in trades:
        gross_r = float(trade["result_r"])
        net_r = gross_r - cost
        adjusted.append(net_r)

    wins = [value for value in adjusted if value > 0]
    losses = [value for value in adjusted if value < 0]
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))

    equity = 0.0
    peak = 0.0
    maximum_drawdown = 0.0

    for result in adjusted:
        equity += result
        peak = max(peak, equity)
        maximum_drawdown = max(maximum_drawdown, peak - equity)

    return {
        "assumed_cost_r_per_completed_trade": cost,
        "net_result_r": round(sum(adjusted), 3),
        "profit_factor": (
            round(gross_profit / gross_loss, 3)
            if gross_loss > 0 else None
        ),
        "maximum_drawdown_r": round(maximum_drawdown, 3),
        "wins_after_costs": len(wins),
        "losses_after_costs": len(losses),
        "note": (
            "Illustrative fixed R cost only; not a measured broker cost. "
            "Actual spread, commission, slippage and swap must be measured."
        ),
    }


def build_cost_sensitivity(trades):
    """Show how small per-trade costs affect the same trade sequence."""
    assumptions = (0.0, 0.05, 0.10, 0.20)
    return [
        calculate_cost_sensitivity(trades, cost)
        for cost in assumptions
    ]


def build_timeframe_result(timeframe, interval, frame, oos_start_time):
    """Build aligned full-period and out-of-sample timeframe results."""
    trades, open_trade = simulate_backtest(frame)
    oos_trades, oos_open_trade = simulate_backtest(
        frame,
        start_time=oos_start_time,
    )

    return {
        "timeframe": timeframe,
        "interval": interval,
        "candles_tested": len(frame),
        "first_candle_utc": frame.iloc[0]["timestamp"].isoformat(),
        "last_candle_utc": frame.iloc[-1]["timestamp"].isoformat(),
        "data_quality": frame.attrs.get(
            "gap_validation",
            {"status": "NOT_RECORDED"},
        ),
        "statistics": calculate_statistics(trades),
        "cost_sensitivity": build_cost_sensitivity(trades),
        "out_of_sample": {
            "start_utc": oos_start_time.isoformat(),
            "statistics": calculate_statistics(oos_trades),
            "cost_sensitivity": build_cost_sensitivity(oos_trades),
            "open_trade": oos_open_trade,
        },
        "open_trade": open_trade,
        "trades": trades,
    }



def align_frames_to_common_window(frames):
    """Trim all timeframe data to the same UTC overlap."""
    if not all(name in frames for name in TIMEFRAMES):
        raise ValueError("M5, M15 and H1 data are all required for alignment.")

    common_start = max(frame["timestamp"].iloc[0] for frame in frames.values())
    common_end = min(frame["end_time"].iloc[-1] for frame in frames.values())
    aligned = {}

    for name, frame in frames.items():
        subset = frame[
            (frame["timestamp"] >= common_start)
            & (frame["end_time"] <= common_end)
        ].copy().reset_index(drop=True)

        if len(subset) < MINIMUM_CANDLES:
            raise ValueError(
                f"Common date window leaves only {len(subset)} {name} "
                f"candles; at least {MINIMUM_CANDLES} are required."
            )

        aligned[name] = subset

    return aligned, {
        "start_utc": common_start.isoformat(),
        "end_utc": datetime.fromtimestamp(
            common_end,
            tz=timezone.utc,
        ).isoformat(),
        "candles_by_timeframe": {
            name: len(frame) for name, frame in aligned.items()
        },
    }


def calculate_oos_start_time(m5_frame, training_fraction=0.70):
    """Choose one chronological cutoff from the aligned M5 dataset."""
    if not 0.5 <= training_fraction < 1.0:
        raise ValueError("Training fraction must be between 0.5 and 1.0.")

    index = int(len(m5_frame) * training_fraction)
    index = min(max(index, 50), len(m5_frame) - 2)
    return m5_frame.iloc[index]["timestamp"]


def main():
    api_key = os.environ.get("TWELVE_DATA_API_KEY")

    output = {
        "project": "Gold Signal Scanner",
        "symbol": SYMBOL,
        "feed_type": "EXTERNAL MARKET DATA — TWELVE DATA",
        "generated_at_utc": datetime.now(
            timezone.utc
        ).isoformat(),
        "experimental": True,
        "stop_loss_atr": STOP_ATR_MULTIPLE,
        "take_profit_atr": TARGET_ATR_MULTIPLE,
        "entry_rule": "Next candle open after signal candle closes",
        "combined_entry_rule": (
            "M5 signal confirmed by M15 and H1 using only "
            "higher-timeframe candles already closed at signal time."
        ),
        "same_candle_rule": (
            "Stop loss is counted first if stop and target "
            "are both touched in one candle."
        ),
        "requested_history_days": HISTORY_DAYS,
        "direction_comparison": {
            "enabled": True,
            "experimental_variant": "SELL_ONLY",
            "baseline_preserved": True,
            "changes_existing_signal_rules": False,
            "same_entry_exit_and_daily_risk_rules": True,
            "purpose": "Compare a sell-only research variant against the unchanged BUY+SELL baseline on identical data and date windows.",
            "note": "Research comparison only; not a trading recommendation and not evidence of future profitability.",
        },
        "trade_diagnostics": {
            "enabled": True,
            "fields": [
                "close", "ema20", "ema50", "rsi14", "atr14",
                "ema_separation_atr", "close_to_ema20_atr",
                "rsi_distance_from_50", "rsi_distance_from_68",
                "rsi_distance_from_32",
            ],
            "combined_mtf_records_each_timeframe": True,
            "changes_signal_rules": False,
            "note": "Diagnostic values are recorded at signal time; no entry rules, exits, or risk limits are changed.",
        },
        "history_download_method": (
            "Sequential start_date/end_date chunks, merged chronologically "
            "and validated; no single request exceeds the provider limit."
        ),
        "costs_included": False,
        "cost_sensitivity_assumptions_r_per_trade": [0.0, 0.05, 0.10, 0.20],
        "cost_sensitivity_note": (
            "Sensitivity scenarios subtract an illustrative fixed R cost "
            "per completed trade. They are not measured broker costs and "
            "must not be treated as a live profitability estimate."
        ),
        "risk_per_trade_percent": RISK_PER_TRADE_PERCENT,
        "daily_loss_limit_percent": DAILY_LOSS_LIMIT_PERCENT,
        "daily_loss_limit_r": DAILY_LOSS_LIMIT_R,
        "daily_loss_rule": (
            "Stop opening new simulated trades after net closed "
            "P/L reaches -2% (4R) for the UTC day. Open/unrealized "
            "P/L and trading costs are not included."
        ),
        **SAFETY_FLAGS,
        "timeframes": {},
        "download_summary": {},
        "combined_mtf": {},
        "errors": {},
    }

    if not api_key:
        output["errors"]["API"] = (
            "TWELVE_DATA_API_KEY is not configured."
        )
    else:
        frames = {}

        # Download each timeframe once.
        for timeframe, interval in TIMEFRAMES.items():
            try:
                frames[timeframe] = download_candles(
                    interval,
                    api_key,
                )
                output["download_summary"][timeframe] = (
                    frames[timeframe].attrs.get("download", {})
                )
            except Exception as exc:
                output["errors"][timeframe] = (
                    str(exc) if isinstance(exc, ValueError)
                    else "Unexpected analysis failure; details withheld."
                )
                # A rate limit is account-wide: stop requesting other
                # timeframes rather than continuing to hit the provider.
                if isinstance(exc, TwelveDataRateLimitError):
                    for remaining in TIMEFRAMES:
                        if remaining not in frames and remaining not in output["errors"]:
                            output["errors"][remaining] = (
                                "Download skipped after Twelve Data rate limit; "
                                "no further API requests were made."
                            )
                    break

        # Align all three datasets so timeframe results cover the same dates.
        if all(name in frames for name in TIMEFRAMES):
            try:
                frames, common_window = align_frames_to_common_window(frames)
                oos_start_time = calculate_oos_start_time(frames["M5"])
                output["validation"] = {
                    "common_window": common_window,
                    "training_fraction": 0.70,
                    "out_of_sample_start_utc": oos_start_time.isoformat(),
                    "method": (
                        "Chronological 70/30 split. Indicators use prior "
                        "historical candles for warm-up; no simulated entries "
                        "are opened before the out-of-sample cutoff."
                    ),
                }
            except Exception as exc:
                output["errors"]["DATA_ALIGNMENT"] = (
                    str(exc) if isinstance(exc, ValueError)
                    else "Data alignment failed; details withheld."
                )
                frames = {}

        # Independent tests share the same aligned window and OOS cutoff.
        # Do not run them if any required timeframe is missing or alignment
        # failed; otherwise oos_start_time would not exist and comparisons
        # would use inconsistent date ranges.
        if "validation" not in output:
            for timeframe in TIMEFRAMES:
                if timeframe in frames:
                    output["errors"][f"{timeframe}_BACKTEST"] = (
                        "Backtest skipped because the common M5/M15/H1 "
                        "date window could not be established."
                    )
        else:
            for timeframe, interval in TIMEFRAMES.items():
                try:
                    output["timeframes"][timeframe] = (
                        build_timeframe_result(
                            timeframe,
                            interval,
                            frames[timeframe],
                            oos_start_time,
                        )
                    )
                except Exception as exc:
                    trace = traceback.extract_tb(exc.__traceback__)
                    location = trace[-1] if trace else None
                    diagnostic = (
                        f"{location.name}:{location.lineno}"
                        if location else "location unavailable"
                    )
                    output["errors"][f"{timeframe}_BACKTEST"] = (
                        f"Timeframe backtest failed ({type(exc).__name__}) "
                        f"at {diagnostic}; exception details withheld."
                    )

        # Run a SELL-only comparison independently. The baseline results above
        # remain unchanged; this variant uses the same data, entry/exit logic,
        # daily loss guard, and chronological out-of-sample cutoff.
        if "validation" in output:
            sell_only = {"timeframes": {}, "combined_mtf": {}}
            for timeframe, interval in TIMEFRAMES.items():
                try:
                    full_trades, full_open = simulate_backtest(
                        frames[timeframe],
                        allowed_directions={"SELL"},
                    )
                    oos_trades, oos_open = simulate_backtest(
                        frames[timeframe],
                        start_time=oos_start_time,
                        allowed_directions={"SELL"},
                    )
                    sell_only["timeframes"][timeframe] = {
                        "variant": "SELL_ONLY",
                        "statistics": calculate_statistics(full_trades),
                        "cost_sensitivity": build_cost_sensitivity(full_trades),
                        "out_of_sample": {
                            "start_utc": oos_start_time.isoformat(),
                            "statistics": calculate_statistics(oos_trades),
                            "cost_sensitivity": build_cost_sensitivity(oos_trades),
                            "open_trade": oos_open,
                        },
                        "open_trade": full_open,
                        "trades": full_trades,
                    }
                except Exception:
                    output["errors"][f"{timeframe}_SELL_ONLY"] = (
                        "SELL-only comparison failed; details withheld."
                    )

            if all(name in frames for name in ("M5", "M15", "H1")):
                try:
                    full_trades, full_open = simulate_combined_backtest(
                        frames,
                        allowed_directions={"SELL"},
                    )
                    oos_trades, oos_open = simulate_combined_backtest(
                        frames,
                        start_time=oos_start_time,
                        allowed_directions={"SELL"},
                    )
                    sell_only["combined_mtf"] = {
                        "variant": "SELL_ONLY",
                        "timeframes_required": ["M5", "M15", "H1"],
                        "statistics": calculate_statistics(full_trades),
                        "cost_sensitivity": build_cost_sensitivity(full_trades),
                        "out_of_sample": {
                            "start_utc": oos_start_time.isoformat(),
                            "statistics": calculate_statistics(oos_trades),
                            "cost_sensitivity": build_cost_sensitivity(oos_trades),
                            "open_trade": oos_open,
                        },
                        "open_trade": full_open,
                        "trades": full_trades,
                    }
                except Exception:
                    output["errors"]["COMBINED_MTF_SELL_ONLY"] = (
                        "Combined SELL-only comparison failed; details withheld."
                    )
            output["sell_only_comparison"] = sell_only

        # Run the combined test only when all datasets are available.
        if all(
            name in frames
            for name in ("M5", "M15", "H1")
        ):
            try:
                trades, open_trade = simulate_combined_backtest(frames)
                oos_trades, oos_open_trade = simulate_combined_backtest(
                    frames,
                    start_time=oos_start_time,
                )

                output["combined_mtf"] = {
                    "timeframes_required": ["M5", "M15", "H1"],
                    "entry_timeframe": "M5",
                    "confirmation_rule": (
                        "All three timeframe signals must agree."
                    ),
                    "higher_timeframe_data_rule": (
                        "Only M15 and H1 candles closed by the "
                        "M5 signal candle close are used."
                    ),
                    "candles_tested": len(frames["M5"]),
                    "statistics": calculate_statistics(trades),
                    "cost_sensitivity": build_cost_sensitivity(trades),
                    "out_of_sample": {
                        "start_utc": oos_start_time.isoformat(),
                        "statistics": calculate_statistics(oos_trades),
                        "cost_sensitivity": build_cost_sensitivity(oos_trades),
                        "open_trade": oos_open_trade,
                    },
                    "open_trade": open_trade,
                    "trades": trades,
                }

            except Exception as exc:
                trace = traceback.extract_tb(exc.__traceback__)
                location = trace[-1] if trace else None
                diagnostic = (
                    f"{location.name}:{location.lineno}"
                    if location else "location unavailable"
                )
                output["errors"]["COMBINED_MTF"] = (
                    f"Combined backtest failed ({type(exc).__name__}) "
                    f"at {diagnostic}; exception details withheld."
                )
        else:
            output["errors"]["COMBINED_MTF"] = (
                "Combined test requires successful M5, M15 and H1 data."
            )

    # Save all results, including safety flags.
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

    complete = (
        not output["errors"]
        and all(name in output["timeframes"] for name in TIMEFRAMES)
        and bool(output["combined_mtf"])
        and bool(output.get("validation"))
    )
    output["status"] = "COMPLETE" if complete else "INCOMPLETE"

    # Rewrite with final status before returning a failing process code.
    with open(OUTPUT_FILE, "w", encoding="utf-8") as file:
        json.dump(output, file, indent=2, allow_nan=False)

    print("Historical backtest completed." if complete else "Historical backtest INCOMPLETE.")
    print("No MT5 connection. No orders placed.")

    if output.get("validation"):
        print(
            "COMMON_WINDOW",
            json.dumps(output["validation"], indent=2),
        )

    for timeframe, result in output["timeframes"].items():
        print(
            timeframe,
            "FULL",
            json.dumps(result["statistics"], indent=2),
        )
        print(
            timeframe,
            "OUT_OF_SAMPLE",
            json.dumps(
                result["out_of_sample"]["statistics"],
                indent=2,
            ),
        )

    if output["combined_mtf"]:
        print(
            "COMBINED_MTF FULL",
            json.dumps(
                output["combined_mtf"]["statistics"],
                indent=2,
            ),
        )
        print(
            "COMBINED_MTF OUT_OF_SAMPLE",
            json.dumps(
                output["combined_mtf"]["out_of_sample"]["statistics"],
                indent=2,
            ),
        )

    if output["errors"]:
        print(
            "Errors:",
            json.dumps(output["errors"], indent=2),
        )

    if not complete:
        sys.exit(1)


if __name__ == "__main__":
    main()
