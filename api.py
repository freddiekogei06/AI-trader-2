"""Local dashboard and Deriv MT5 scanner service."""

import logging
from pathlib import Path
import threading
import time

from flask import Flask, jsonify, request, send_file
from werkzeug.serving import make_server

from mt5_live import MT5GoldScanner, empty_analysis


app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 16 * 1024
scanner = MT5GoldScanner()
analysis_lock = threading.Lock()
scanner_lock = threading.Lock()
latest_analysis = empty_analysis("Scanner has not completed its first check.")
SCAN_INTERVAL_SECONDS = 60
scan_requested = threading.Event()


def is_local_request():
    if request.remote_addr not in ("127.0.0.1", "::1"):
        return False
    if request.host.lower() not in {
        "127.0.0.1",
        "127.0.0.1:5000",
        "localhost",
        "localhost:5000",
    }:
        return False
    origin = request.headers.get("Origin")
    if not origin:
        return True
    return origin.rstrip("/").lower() in {
        "http://127.0.0.1",
        "http://127.0.0.1:5000",
        "http://localhost",
        "http://localhost:5000",
    }


def scan_loop():
    global latest_analysis

    while True:
        scan_requested.clear()
        try:
            with scanner_lock:
                result = scanner.run_cycle()
        except (
            ImportError,
            KeyError,
            OSError,
            RuntimeError,
            TypeError,
            ValueError,
        ) as error:
            logging.exception("Scanner cycle failed")
            result = empty_analysis(str(error), symbol=scanner._symbol)

        with scanner_lock:
            live_requested = scanner._live_requested
            result["live_trading_requested"] = live_requested
            if not live_requested:
                result["account_authorized"] = False
                result["trading_enabled"] = False
                result["automatic_order_execution"] = False
                result["trade_execution"] = {
                    "status": "DISABLED",
                    "message": "Automatic live trading is disabled.",
                }
        with analysis_lock:
            latest_analysis = result
        scan_requested.wait(SCAN_INTERVAL_SECONDS)


@app.get("/")
def dashboard():
    return send_file(Path(__file__).with_name("index.html"))


@app.get("/analysis")
def analysis():
    with analysis_lock:
        return jsonify(latest_analysis)


@app.post("/connect")
def connect():
    global latest_analysis
    if not is_local_request():
        return jsonify({"error": "Local requests only."}), 403
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Invalid connection request."}), 400
    try:
        with scanner_lock:
            result = scanner.connect_account(
                data.get("login"),
                data.get("password"),
                data.get("server"),
            )
    except (RuntimeError, ValueError) as error:
        with analysis_lock:
            latest_analysis = empty_analysis(
                str(error), symbol=scanner._symbol
            )
        scan_requested.set()
        return jsonify({"error": str(error)}), 400
    with analysis_lock:
        latest_analysis = empty_analysis(
            "MT5 connection is being verified.",
            symbol=scanner._symbol,
        )
        latest_analysis["broker_mt5_connected"] = True
        latest_analysis["account_mode"] = result["account_mode"]
    scan_requested.set()
    return jsonify(result)


@app.post("/trading")
def trading():
    global latest_analysis
    if not is_local_request():
        return jsonify({"error": "Local requests only."}), 403
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not isinstance(data.get("enabled"), bool):
        return jsonify({"error": "Invalid trading setting."}), 400
    try:
        with scanner_lock:
            result = scanner.set_live_trading(
                data["enabled"],
                acknowledged=data.get("acknowledged") is True,
            )
    except ValueError as error:
        return jsonify({"error": str(error)}), 400
    with analysis_lock:
        latest_analysis["live_trading_requested"] = result["enabled"]
        latest_analysis["trading_enabled"] = False
        latest_analysis["automatic_order_execution"] = False
        latest_analysis["trade_execution"] = {
            "status": "ARMING" if result["enabled"] else "DISABLED",
            "message": result["message"],
        }
    scan_requested.set()
    return jsonify(result)


@app.post("/disconnect")
def disconnect():
    if not is_local_request():
        return jsonify({"error": "Local requests only."}), 403
    global latest_analysis
    with scanner_lock:
        scanner.disconnect_account()
    with analysis_lock:
        latest_analysis = empty_analysis("Deriv MT5 account disconnected.")
    scan_requested.set()
    return jsonify({"connected": False})


def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )
    server = make_server("127.0.0.1", 5000, app, threaded=True)
    threading.Thread(
        target=scan_loop,
        name="mt5-gold-scanner",
        daemon=True,
    ).start()
    try:
        server.serve_forever()
    finally:
        with scanner_lock:
            scanner.disconnect_account()
        server.server_close()


if __name__ == "__main__":
    main()
