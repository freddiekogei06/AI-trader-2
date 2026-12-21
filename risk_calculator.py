
"""
Gold Signal Scanner - Risk Calculator

Calculates theoretical XAUUSD position size and stop-loss risk.
This program is standalone: it does not connect to MT5
and cannot place, modify, or close trades.

All results are estimates. Spread, commission, slippage
and gaps are not included.
"""

from decimal import Decimal, ROUND_FLOOR
import math


# Confirmed Deriv MT5 demo specifications
ACCOUNT_BALANCE = 10000.00
ACCOUNT_CURRENCY = "USD"
SYMBOL = "XAUUSD"

CONTRACT_SIZE = 100.0
MINIMUM_VOLUME = 0.01
VOLUME_STEP = 0.01

DEFAULT_RISK_PERCENT = 0.5
MAX_RISK_PERCENT = 0.5


def valid_number(value, name):
    """Convert an input to a finite positive number."""

    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{name} must be a valid number.")

    if not math.isfinite(number) or number <= 0:
        raise ValueError(f"{name} must be greater than zero.")

    return number


def calculate_position_size(
    balance,
    risk_percent,
    entry_price,
    stop_loss_price,
    side,
    contract_size=CONTRACT_SIZE,
    minimum_volume=MINIMUM_VOLUME,
    volume_step=VOLUME_STEP,
):
    """
    Calculate position size using the planned stop-loss distance.

    BUY: stop loss must be below entry.
    SELL: stop loss must be above entry.
    """

    balance = valid_number(balance, "Balance")
    risk_percent = valid_number(risk_percent, "Risk percentage")
    entry_price = valid_number(entry_price, "Entry price")
    stop_loss_price = valid_number(stop_loss_price, "Stop-loss price")
    contract_size = valid_number(contract_size, "Contract size")
    minimum_volume = valid_number(minimum_volume, "Minimum volume")
    volume_step = valid_number(volume_step, "Volume step")

    side = str(side).strip().upper()

    if side not in ("BUY", "SELL"):
        raise ValueError("Side must be BUY or SELL.")

    if risk_percent > MAX_RISK_PERCENT:
        raise ValueError(
            f"Risk percentage cannot exceed {MAX_RISK_PERCENT}% "
            "in this calculator."
        )

    if side == "BUY" and stop_loss_price >= entry_price:
        raise ValueError("For BUY, stop-loss must be below entry price.")

    if side == "SELL" and stop_loss_price <= entry_price:
        raise ValueError("For SELL, stop-loss must be above entry price.")

    risk_budget = balance * risk_percent / 100
    price_distance = abs(entry_price - stop_loss_price)

    # Estimated loss for one full lot, excluding trading costs.
    risk_per_lot = price_distance * contract_size

    if risk_per_lot <= 0:
        raise ValueError("Stop-loss distance must be greater than zero.")

    raw_volume = risk_budget / risk_per_lot

    # Round volume DOWN to the broker's permitted step.
    raw_decimal = Decimal(str(raw_volume))
    step_decimal = Decimal(str(volume_step))

    volume = (
        (raw_decimal / step_decimal).to_integral_value(
            rounding=ROUND_FLOOR
        )
        * step_decimal
    )

    volume = float(volume)

    if volume < minimum_volume:
        minimum_risk = risk_per_lot * minimum_volume

        raise ValueError(
            f"Calculated volume is below the minimum "
            f"{minimum_volume:.2f} lot. "
            f"The minimum volume would risk approximately "
            f"${minimum_risk:.2f}, above your "
            f"${risk_budget:.2f} risk budget."
        )

    estimated_loss = risk_per_lot * volume
    unused_risk_budget = risk_budget - estimated_loss

    return {
        "symbol": SYMBOL,
        "side": side,
        "balance": round(balance, 2),
        "currency": ACCOUNT_CURRENCY,
        "risk_percent": risk_percent,
        "risk_budget": round(risk_budget, 2),
        "entry_price": entry_price,
        "stop_loss_price": stop_loss_price,
        "stop_distance": round(price_distance, 5),
        "contract_size": contract_size,
        "volume": round(volume, 2),
        "estimated_loss": round(estimated_loss, 2),
        "unused_risk_budget": round(unused_risk_budget, 2),
        "trading_enabled": False,
        "automatic_order_execution": False,
    }


def main():
    print("=" * 48)
    print("XAUUSD DEMO RISK CALCULATOR")
    print("CALCULATIONS ONLY — NO TRADING")
    print("=" * 48)

    print(f"Default account balance: ${ACCOUNT_BALANCE:.2f}")
    print(f"Default risk: {DEFAULT_RISK_PERCENT}%")
    print(f"Contract size: {CONTRACT_SIZE} ounces per lot")
    print(f"Minimum volume: {MINIMUM_VOLUME:.2f}")
    print(f"Volume step: {VOLUME_STEP:.2f}")
    print()

    try:
        side = input("Direction (BUY or SELL): ").strip().upper()

        entry = input("Entry price: ").strip()
        stop = input("Stop-loss price: ").strip()

        risk_input = input(
            f"Risk percentage (press Enter for "
            f"{DEFAULT_RISK_PERCENT}%): "
        ).strip()

        risk_percent = (
            DEFAULT_RISK_PERCENT if not risk_input
            else float(risk_input)
        )

        result = calculate_position_size(
            balance=ACCOUNT_BALANCE,
            risk_percent=risk_percent,
            entry_price=entry,
            stop_loss_price=stop,
            side=side,
        )

        print()
        print("=" * 48)
        print("CALCULATION RESULT")
        print("=" * 48)

        for key, value in result.items():
            print(f"{key}: {value}")

        print()
        print("IMPORTANT:")
        print("This is a theoretical risk estimate only.")
        print("Trading costs and slippage are excluded.")
        print("No orders were sent to any broker.")

    except (ValueError, TypeError) as error:
        print()
        print("CALCULATION REJECTED:")
        print(error)
        print("No trading action was performed.")


if __name__ == "__main__":
    main()
