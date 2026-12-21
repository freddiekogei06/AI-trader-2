"""Deriv MT5 gold scanner with guarded, opt-in live execution."""

from datetime import datetime, time, timezone
from decimal import Decimal, ROUND_FLOOR
import json
import logging
import math
import os
from pathlib import Path
import tempfile

from candle_validation import validate_candles


FEED_TYPE = "BROKER MT5 MARKET DATA — DERIV"
SYMBOL = os.environ.get("MT5_SYMBOL", "XAUUSD")
MINIMUM_CANDLES = 55
CANDLE_COUNT = 100
RISK_PERCENT = 0.5
DAILY_LOSS_LIMIT_PERCENT = 2.0
ATR_STOP_MULTIPLIER = 1.5
REWARD_RISK_RATIO = 2.0
STATE_PATH = Path(
    os.environ.get("LIVE_TRADE_STATE_PATH", "data/live_trade_state.json")
)

TIMEFRAMES = {
    "M5": {
        "attribute": "TIMEFRAME_M5",
        "seconds": 300,
        "max_age_minutes": 7,
    },
    "M15": {
        "attribute": "TIMEFRAME_M15",
        "seconds": 900,
        "max_age_minutes": 20,
    },
    "H1": {
        "attribute": "TIMEFRAME_H1",
        "seconds": 3600,
        "max_age_minutes": 70,
    },
}


def utc_now():
    return datetime.now(timezone.utc)


def finite_number(value):
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


def account_mode_name(mt5, account):
    trade_mode = getattr(account, "trade_mode", None)
    if trade_mode == getattr(mt5, "ACCOUNT_TRADE_MODE_REAL", object()):
        return "REAL"
    if trade_mode == getattr(mt5, "ACCOUNT_TRADE_MODE_DEMO", object()):
        return "DEMO"
    return "UNKNOWN"


def validate_broker_candles(rates, interval_seconds):
    valid, message = validate_candles(
        rates,
        minimum=MINIMUM_CANDLES,
        expected_interval_seconds=interval_seconds,
        max_gap_intervals=1000,
        max_flat_fraction=0.20,
    )
    if not valid:
        return False, message

    timestamps = [int(row["time"]) for row in rates]
    major_gaps = []
    for index in range(1, len(timestamps)):
        gap = timestamps[index] - timestamps[index - 1]
        if gap > 3 * interval_seconds:
            major_gaps.append((index, gap))

    if any(gap > 3 * 24 * 60 * 60 for _, gap in major_gaps):
        return False, "Candle history contains a gap longer than three days."
    if len(major_gaps) > 1:
        return False, "Candle history contains repeated major market gaps."
    if any(index >= len(timestamps) - 10 for index, _ in major_gaps):
        return False, "Recent candle history contains a market-data gap."

    return True, "Candle validation passed."


def empty_analysis(error, symbol=SYMBOL):
    now = utc_now().isoformat()
    return {
        "feed_type": FEED_TYPE,
        "symbol": symbol,
        "broker_mt5_connected": False,
        "account_authorized": False,
        "account_mode": "UNKNOWN",
        "trading_enabled": False,
        "automatic_order_execution": False,
        "live_trading_requested": False,
        "experimental": True,
        "generated_at_utc": now,
        "timeframes": {},
        "timeframe_status": {},
        "errors": {"MT5": str(error)},
        "multi_timeframe": {
            "signal": "WAIT",
            "status": "INCOMPLETE",
            "reason": "Broker data is unavailable.",
            "confirmed_timeframes": [],
        },
        "trade_execution": {
            "status": "BLOCKED",
            "message": str(error),
        },
    }


def calculate_volume(risk_budget, risk_per_lot, minimum, step, maximum):
    """Round volume down; reject if the broker minimum breaks the risk cap."""
    values = (risk_budget, risk_per_lot, minimum, step, maximum)
    if not all(finite_number(value) and float(value) > 0 for value in values):
        raise ValueError("Invalid broker volume or risk values.")

    raw_volume = Decimal(str(risk_budget)) / Decimal(str(risk_per_lot))
    step_decimal = Decimal(str(step))
    volume = (
        (raw_volume / step_decimal).to_integral_value(rounding=ROUND_FLOOR)
        * step_decimal
    )
    maximum_volume = (
        (Decimal(str(maximum)) / step_decimal).to_integral_value(
            rounding=ROUND_FLOOR
        )
        * step_decimal
    )
    volume = min(volume, maximum_volume)

    if volume < Decimal(str(minimum)):
        raise ValueError(
            "The minimum broker volume would exceed the 0.5% risk limit."
        )

    return float(volume)


def select_filling_mode(mt5, symbol_info):
    """Choose one broker-advertised fill policy without retrying orders."""
    modes = int(getattr(symbol_info, "filling_mode", 0))
    if modes & int(getattr(mt5, "SYMBOL_FILLING_FOK", 0)):
        return mt5.ORDER_FILLING_FOK
    if modes & int(getattr(mt5, "SYMBOL_FILLING_IOC", 0)):
        return mt5.ORDER_FILLING_IOC

    market_execution = getattr(
        mt5, "SYMBOL_TRADE_EXECUTION_MARKET", object()
    )
    if getattr(symbol_info, "trade_exemode", None) != market_execution:
        return mt5.ORDER_FILLING_RETURN

    raise ValueError("Deriv symbol does not advertise a supported fill policy.")


class MT5GoldScanner:
    def __init__(self, mt5_module=None, environ=None, state_path=None):
        self._mt5_module = mt5_module
        self._environ = os.environ if environ is None else environ
        self._state_path = Path(state_path or STATE_PATH)
        self._live_requested = False
        self._acknowledged = False
        self._credentials = None
        self._connected_account_mode = "UNKNOWN"
        self._connected_trade_allowed = False
        self._configuration_error = None
        try:
            login = self._environ.get("MT5_ALLOWED_ACCOUNT_LOGIN", "").strip()
            self._allowed_login = int(login) if login else None
        except ValueError as error:
            self._allowed_login = None
            self._configuration_error = (
                "MT5_ALLOWED_ACCOUNT_LOGIN must be a numeric account ID."
            )
        self._configured_login = self._allowed_login
        self._allowed_server = self._environ.get(
            "MT5_ALLOWED_SERVER", ""
        ).strip()
        self._configured_server = self._allowed_server
        self._symbol = self._environ.get("MT5_SYMBOL", SYMBOL).strip()

    def _mt5(self):
        if self._mt5_module is not None:
            return self._mt5_module
        try:
            import MetaTrader5 as mt5
        except ImportError as error:
            raise RuntimeError(
                "Install the MetaTrader5 package on the Windows MT5 host."
            ) from error
        self._mt5_module = mt5
        return mt5

    def _live_account_authorized(self, mt5, account, terminal):
        return (
            self._live_requested
            and self._acknowledged
            and self._credentials is not None
            and self._allowed_login is not None
            and bool(self._allowed_server)
            and getattr(account, "trade_mode", None)
            == getattr(mt5, "ACCOUNT_TRADE_MODE_REAL", object())
            and getattr(account, "login", None) == self._allowed_login
            and getattr(account, "server", None) == self._allowed_server
            and getattr(account, "trade_allowed", False) is True
            and getattr(terminal, "trade_allowed", False) is True
        )

    def connect_account(self, login, password, server):
        self.disconnect_account()
        if self._configuration_error:
            raise ValueError(self._configuration_error)
        try:
            login = int(str(login).strip())
        except (TypeError, ValueError, OverflowError) as error:
            raise ValueError("MT5 login must be a numeric account ID.") from error
        if not isinstance(password, str) or not password:
            raise ValueError("Enter the MT5 account password.")
        if not isinstance(server, str) or not server.strip():
            raise ValueError("Enter the exact Deriv MT5 server name.")
        server = server.strip()
        if "deriv" not in server.lower():
            raise ValueError("Select the Deriv MT5 server shown in your account.")

        if self._configured_login is not None and login != self._configured_login:
            raise ValueError("This MT5 login does not match the configured account.")
        if self._configured_server and server != self._configured_server:
            raise ValueError("This MT5 server does not match the configured server.")

        self._allowed_login = login
        self._allowed_server = server
        mt5 = self._mt5()
        try:
            connected = mt5.initialize(
                login=login,
                password=password,
                server=server,
            )
            if not connected:
                raise ValueError(
                    f"MT5 login failed: {mt5.last_error()}"
                )
            account = mt5.account_info()
            terminal = mt5.terminal_info()
            if account is None or terminal is None:
                raise ValueError("MT5 did not verify the account session.")
            if (
                getattr(account, "login", None) != login
                or getattr(account, "server", None) != server
            ):
                raise ValueError("MT5 connected to a different account or server.")

            account_mode = account_mode_name(mt5, account)
            trade_allowed = (
                getattr(account, "trade_allowed", False) is True
                and getattr(terminal, "trade_allowed", False) is True
            )
            self._credentials = {
                "login": login,
                "password": password,
                "server": server,
            }
            self._allowed_login = login
            self._allowed_server = server
            self._connected_account_mode = account_mode
            self._connected_trade_allowed = trade_allowed
            return {
                "connected": True,
                "account_mode": account_mode,
                "trade_allowed": trade_allowed,
                "server": server,
            }
        finally:
            mt5.shutdown()

    def set_live_trading(self, enabled, acknowledged=False):
        if not enabled:
            self._live_requested = False
            self._acknowledged = False
            return {
                "enabled": False,
                "message": "Automatic live trading is disabled.",
            }
        if self._credentials is None:
            raise ValueError("Connect to your Deriv MT5 account first.")
        if self._connected_account_mode != "REAL":
            raise ValueError("Automatic live trading requires a verified real account.")
        if not self._connected_trade_allowed:
            raise ValueError("Enable trading permissions in the MT5 terminal first.")
        if acknowledged is not True:
            raise ValueError("Confirm the live-trading risk acknowledgement.")

        self._live_requested = True
        self._acknowledged = True
        return {
            "enabled": True,
            "message": "Live execution will arm after MT5 account verification.",
        }

    def disconnect_account(self):
        self._live_requested = False
        self._acknowledged = False
        self._credentials = None
        self._connected_account_mode = "UNKNOWN"
        self._connected_trade_allowed = False
        self._allowed_login = self._configured_login
        self._allowed_server = self._configured_server
        if self._mt5_module is not None:
            self._mt5_module.shutdown()

    def _analyse_timeframe(self, mt5, name, settings, now):
        import pandas as pd
        from online_scanner import (
            assess_signal,
            calculate_indicators,
        )

        timeframe = getattr(mt5, settings["attribute"], None)
        if timeframe is None:
            raise ValueError(f"MT5 does not provide {name} timeframe data.")

        rates = mt5.copy_rates_from_pos(
            self._symbol,
            timeframe,
            1,
            CANDLE_COUNT,
        )

        valid, message = validate_broker_candles(
            rates,
            settings["seconds"],
        )
        if not valid:
            raise ValueError(message)

        frame = pd.DataFrame(rates)
        latest = frame.iloc[-1]
        latest_open = datetime.fromtimestamp(
            int(latest["time"]), tz=timezone.utc
        )
        candle_end = latest_open.timestamp() + settings["seconds"]
        age_seconds = now.timestamp() - candle_end
        age_minutes = age_seconds / 60

        if age_seconds < 0:
            raise ValueError("Candle close time is in the future.")
        if age_minutes > settings["max_age_minutes"]:
            raise ValueError(
                f"Stale candle: {age_minutes:.1f} minutes since close."
            )

        ema20, ema50, rsi14, atr14 = calculate_indicators(frame)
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

        if not all(
            finite_number(value)
            for value in (
                close_value,
                ema20_value,
                ema50_value,
                rsi_value,
                atr_value,
            )
        ):
            raise ValueError("Indicator values are invalid.")

        return {
            "timeframe": name,
            "signal": signal,
            "signal_reason": reason,
            "latest_time_utc": latest_open.isoformat(),
            "candle_end_time_utc": datetime.fromtimestamp(
                candle_end, tz=timezone.utc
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

    def _initial_output(self):
        return {
            "feed_type": FEED_TYPE,
            "symbol": self._symbol,
            "broker_mt5_connected": False,
            "account_authorized": False,
            "account_mode": "UNKNOWN",
            "trading_enabled": False,
            "automatic_order_execution": False,
            "live_trading_requested": self._live_requested,
            "experimental": True,
            "generated_at_utc": utc_now().isoformat(),
            "timeframes": {},
            "timeframe_status": {},
            "errors": {},
            "multi_timeframe": {
                "signal": "WAIT",
                "status": "INCOMPLETE",
                "reason": "Waiting for broker data.",
                "confirmed_timeframes": [],
            },
            "trade_execution": {
                "status": "DISABLED",
                "message": "Live trading is disabled by configuration.",
            },
        }

    def run_cycle(self):
        if self._credentials is None:
            return empty_analysis(
                "Connect to your Deriv MT5 account in the dashboard.",
                symbol=self._symbol,
            )

        mt5 = self._mt5()
        output = self._initial_output()
        now = utc_now()

        initialized = mt5.initialize(**self._credentials)
        if not initialized:
            return empty_analysis(
                f"Could not connect to MT5: {mt5.last_error()}",
                symbol=self._symbol,
            )

        try:
            terminal = mt5.terminal_info()
            account = mt5.account_info()
            if terminal is None or account is None:
                return empty_analysis(
                    "MT5 terminal or account is unavailable.",
                    symbol=self._symbol,
                )
            if getattr(terminal, "connected", False) is not True:
                return empty_analysis(
                    "MT5 terminal is disconnected.",
                    symbol=self._symbol,
                )

            output["broker_mt5_connected"] = True
            output["account_mode"] = account_mode_name(mt5, account)
            symbol_info = mt5.symbol_info(self._symbol)
            if symbol_info is None or not mt5.symbol_select(self._symbol, True):
                output["errors"]["SYMBOL"] = (
                    f"Deriv MT5 symbol {self._symbol} is unavailable."
                )
                output["trade_execution"] = {
                    "status": "BLOCKED",
                    "message": output["errors"]["SYMBOL"],
                }
                output["generated_at_utc"] = now.isoformat()
                return output

            for name, settings in TIMEFRAMES.items():
                try:
                    result = self._analyse_timeframe(
                        mt5, name, settings, now
                    )
                    output["timeframes"][name] = result
                    output["timeframe_status"][name] = "FRESH"
                except (
                    KeyError,
                    TypeError,
                    ValueError,
                    OverflowError,
                ) as error:
                    message = str(error)
                    status = (
                        "STALE"
                        if "stale" in message.lower()
                        or "future" in message.lower()
                        else "ERROR"
                    )
                    output["timeframe_status"][name] = status
                    output["errors"][name] = message
                    output["timeframes"][name] = {
                        "timeframe": name,
                        "signal": "WAIT",
                        "signal_reason": "Analysis failed; confirmation unavailable.",
                        "status": status,
                    }

            from online_scanner import build_multi_timeframe_assessment

            output["multi_timeframe"] = build_multi_timeframe_assessment(
                output["timeframes"]
            )

            authorized = self._live_account_authorized(
                mt5, account, terminal
            )
            output["account_authorized"] = authorized
            output["trading_enabled"] = authorized
            output["automatic_order_execution"] = authorized

            if not self._live_requested:
                output["trade_execution"] = {
                    "status": "DISABLED",
                    "message": "Connect to a verified real account and enable live trading in the dashboard.",
                }
            elif not authorized:
                output["trade_execution"] = {
                    "status": "BLOCKED",
                    "message": (
                        "Live account verification failed. Check the explicit "
                        "acknowledgement, Deriv server, account login, and MT5 "
                        "trade permissions."
                    ),
                }
            elif output["multi_timeframe"]["status"] != "CONFIRMED":
                output["trade_execution"] = {
                    "status": "WAIT",
                    "message": output["multi_timeframe"]["reason"],
                }
            else:
                try:
                    output["trade_execution"] = self._execute_signal(
                        mt5,
                        account,
                        symbol_info,
                        output["multi_timeframe"]["signal"],
                        output["timeframes"],
                        now,
                    )
                except (KeyError, OSError, TypeError, ValueError) as error:
                    logging.exception("Live order was blocked")
                    output["trade_execution"] = {
                        "status": "BLOCKED",
                        "message": str(error),
                    }

            output["generated_at_utc"] = now.isoformat()
            return output
        finally:
            mt5.shutdown()

    def _read_state(self):
        if not self._state_path.exists():
            return None
        try:
            state = json.loads(self._state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise ValueError("Live-trading state is unreadable; orders halted.") from error
        if (
            not isinstance(state, dict)
            or (
                state.get("last_attempted_m5") is not None
                and not isinstance(state.get("last_attempted_m5"), str)
            )
        ):
            raise ValueError("Live-trading state is invalid; orders halted.")
        return state

    def _write_state(self, state):
        self._state_path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path = None
        try:
            with tempfile.NamedTemporaryFile(
                "w",
                encoding="utf-8",
                dir=self._state_path.parent,
                delete=False,
            ) as temporary_file:
                json.dump(state, temporary_file)
                temporary_path = Path(temporary_file.name)
            os.replace(temporary_path, self._state_path)
        except OSError:
            if temporary_path is not None and temporary_path.exists():
                temporary_path.unlink()
            raise

    def _execute_signal(
        self,
        mt5,
        account,
        symbol_info,
        signal,
        timeframes,
        now,
    ):
        m5 = timeframes["M5"]
        bar_key = m5["candle_end_time_utc"]
        state = self._read_state()
        if state is None:
            self._write_state({"last_attempted_m5": bar_key})
            return {
                "status": "ARMED",
                "message": "Waiting for the next new closed M5 candle.",
            }

        previous_key = state.get("last_attempted_m5")
        if previous_key == bar_key:
            return {
                "status": "WAIT",
                "message": "This closed M5 candle has already been checked.",
            }
        if previous_key and previous_key > bar_key:
            raise ValueError("Live-trading state is newer than broker data.")

        self._write_state({"last_attempted_m5": bar_key})

        positions = mt5.positions_get(symbol=self._symbol)
        if positions is None:
            raise ValueError("Could not verify existing MT5 positions.")
        if len(positions) > 0:
            return {
                "status": "BLOCKED",
                "message": "An MT5 position already exists for this symbol.",
            }

        start_of_day = datetime.combine(
            now.date(), time.min, tzinfo=timezone.utc
        )
        deals = mt5.history_deals_get(start_of_day, now)
        if deals is None:
            raise ValueError("Could not verify today's account trading losses.")

        trade_types = {
            getattr(mt5, "DEAL_TYPE_BUY", -1),
            getattr(mt5, "DEAL_TYPE_SELL", -2),
        }
        daily_net = sum(
            float(deal.profit)
            + float(getattr(deal, "commission", 0))
            + float(getattr(deal, "swap", 0))
            + float(getattr(deal, "fee", 0))
            for deal in deals
            if getattr(deal, "type", None) in trade_types
        )
        day_start_equity = float(account.balance) - daily_net
        equity = float(account.equity)
        if (
            not finite_number(day_start_equity)
            or not finite_number(equity)
            or day_start_equity <= 0
        ):
            raise ValueError("Account equity data is invalid.")

        daily_loss = max(0.0, day_start_equity - equity)
        daily_loss_percent = 100 * daily_loss / day_start_equity
        if daily_loss_percent >= DAILY_LOSS_LIMIT_PERCENT:
            return {
                "status": "BLOCKED",
                "message": (
                    "Daily loss limit reached; no further orders today "
                    f"({daily_loss_percent:.2f}%)."
                ),
            }

        tick = mt5.symbol_info_tick(self._symbol)
        if tick is None:
            raise ValueError("Deriv MT5 did not return a current price.")
        tick_timestamp = float(tick.time)
        if not finite_number(tick_timestamp):
            raise ValueError("Deriv MT5 price time is invalid.")
        tick_age = now.timestamp() - tick_timestamp
        if tick_age < -5 or tick_age > 180:
            raise ValueError("Deriv MT5 price is stale or has an invalid time.")

        side = str(signal).upper()
        if side not in ("BUY", "SELL"):
            return {"status": "WAIT", "message": "No confirmed direction."}

        order_type = (
            mt5.ORDER_TYPE_BUY if side == "BUY" else mt5.ORDER_TYPE_SELL
        )
        bid = float(tick.bid)
        ask = float(tick.ask)
        if (
            not finite_number(bid)
            or not finite_number(ask)
            or min(bid, ask) <= 0
            or ask < bid
        ):
            raise ValueError("Deriv MT5 bid/ask quote is invalid.")

        entry = ask if side == "BUY" else bid
        atr = float(m5["atr14"])
        stop_distance = atr * ATR_STOP_MULTIPLIER
        point = float(symbol_info.point)
        digits = int(symbol_info.digits)
        tick_size = float(
            getattr(symbol_info, "trade_tick_size", point) or point
        )
        if (
            not all(finite_number(value) and value > 0 for value in (
                entry, atr, point, tick_size
            ))
        ):
            raise ValueError("Current quote or broker tick size is invalid.")

        spread = ask - bid
        if not finite_number(spread) or spread > stop_distance * 0.10:
            raise ValueError("Spread is too wide for the ATR-based stop.")

        minimum_stop = float(
            getattr(symbol_info, "trade_stops_level", 0)
        ) * point
        if not finite_number(minimum_stop) or minimum_stop < 0:
            raise ValueError("Broker stop distance is invalid.")
        entry = round(round(entry / tick_size) * tick_size, digits)
        stop_distance = max(stop_distance, minimum_stop)
        stop_distance = math.ceil(stop_distance / tick_size) * tick_size
        if side == "BUY":
            stop_loss = entry - stop_distance
            take_profit = entry + stop_distance * REWARD_RISK_RATIO
        else:
            stop_loss = entry + stop_distance
            take_profit = entry - stop_distance * REWARD_RISK_RATIO

        stop_loss = round(round(stop_loss / tick_size) * tick_size, digits)
        take_profit = round(round(take_profit / tick_size) * tick_size, digits)
        if (
            not finite_number(stop_loss)
            or not finite_number(take_profit)
            or min(stop_loss, take_profit) <= 0
        ):
            raise ValueError("Calculated Stop Loss or Take Profit is invalid.")
        risk_budget = equity * RISK_PERCENT / 100
        loss_for_one_lot = mt5.order_calc_profit(
            order_type,
            self._symbol,
            1.0,
            entry,
            stop_loss,
        )
        if loss_for_one_lot is None or not finite_number(loss_for_one_lot):
            raise ValueError("MT5 could not calculate stop-loss risk.")
        risk_per_lot = abs(float(loss_for_one_lot))
        volume = calculate_volume(
            risk_budget,
            risk_per_lot,
            symbol_info.volume_min,
            symbol_info.volume_step,
            symbol_info.volume_max,
        )

        margin = mt5.order_calc_margin(
            order_type, self._symbol, volume, entry
        )
        free_margin = float(account.margin_free)
        if (
            margin is None
            or not finite_number(margin)
            or not finite_number(free_margin)
        ):
            raise ValueError("MT5 could not calculate required margin.")
        if free_margin < float(margin):
            raise ValueError("Free margin is insufficient for this order.")

        request = {
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": self._symbol,
            "volume": volume,
            "type": order_type,
            "price": entry,
            "sl": stop_loss,
            "tp": take_profit,
            "deviation": 20,
            "magic": 20261221,
            "comment": "Gold Signal Scanner",
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": select_filling_mode(mt5, symbol_info),
        }
        check = mt5.order_check(request)
        if check is None or getattr(check, "retcode", None) != 0:
            message = (
                getattr(check, "comment", "MT5 order pre-check failed.")
                if check is not None
                else "MT5 order pre-check returned no result."
            )
            raise ValueError(str(message))

        result = mt5.order_send(request)
        if result is None:
            raise ValueError("MT5 did not return an order result.")
        accepted_codes = {
            getattr(mt5, "TRADE_RETCODE_DONE", -1),
            getattr(mt5, "TRADE_RETCODE_DONE_PARTIAL", -2),
        }
        if getattr(result, "retcode", None) not in accepted_codes:
            return {
                "status": "REJECTED",
                "message": str(getattr(result, "comment", "MT5 rejected the order.")),
            }

        partially_filled = (
            getattr(result, "retcode", None)
            == getattr(mt5, "TRADE_RETCODE_DONE_PARTIAL", object())
        )
        filled_volume = float(getattr(result, "volume", volume))
        logging.warning(
            "Live %s order result for %s: volume=%s, SL=%s, TP=%s",
            side,
            self._symbol,
            filled_volume,
            stop_loss,
            take_profit,
        )
        return {
            "status": "PARTIAL_FILL" if partially_filled else "ORDER_SENT",
            "message": (
                f"{side} {filled_volume:g} {self._symbol}; "
                f"SL {stop_loss:g}, TP {take_profit:g}."
            ),
        }
