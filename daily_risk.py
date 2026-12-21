"""Daily risk guardrails for historical simulation.

This module is read-only and never places orders.
Daily accounting uses UTC dates and CLOSED simulated trades only.
"""

from datetime import datetime, timezone


RISK_PER_TRADE_PERCENT = 0.5
DAILY_LOSS_LIMIT_PERCENT = 2.0

# At 0.5% planned risk per trade, 2% equals four net R losses.
DAILY_LOSS_LIMIT_R = (
    DAILY_LOSS_LIMIT_PERCENT / RISK_PER_TRADE_PERCENT
)


def daily_loss_limit_reached(closed_trades, current_time, limit_r=DAILY_LOSS_LIMIT_R):
    """Return True when the current UTC day's net closed P/L is <= -limit_r."""
    if limit_r <= 0:
        raise ValueError("Daily loss limit must be positive.")

    if isinstance(current_time, str):
        current_time = datetime.fromisoformat(
            current_time.replace("Z", "+00:00")
        )

    if not isinstance(current_time, datetime) or current_time.tzinfo is None:
        raise ValueError("Current time must be a timezone-aware datetime.")

    current_day = current_time.astimezone(timezone.utc).date()
    daily_net_r = 0.0

    for trade in closed_trades:
        exit_time = trade.get("exit_time")
        result_r = trade.get("result_r")

        if not isinstance(exit_time, str):
            continue

        parsed = datetime.fromisoformat(
            exit_time.replace("Z", "+00:00")
        )

        if parsed.tzinfo is None:
            raise ValueError("Trade exit time must include a timezone.")

        if parsed.astimezone(timezone.utc).date() == current_day:
            daily_net_r += float(result_r)

    return daily_net_r <= -float(limit_r)
