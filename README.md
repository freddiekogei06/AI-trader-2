# Gold Signal Scanner

AI-trader-2 runs the Gold Signal Scanner dashboard against the Deriv MT5
terminal. It keeps the same EMA 20/50, RSI 14, ATR 14 signal rules and the
M5/M15/H1 confirmation logic. The dashboard continues to show M15.

## Run on the MT5 computer

Use Windows with the Deriv MT5 desktop terminal installed. In a PowerShell
window in this project folder:

```powershell
py -m pip install -r requirements.txt
py api.py
```

Open `http://127.0.0.1:5000`, enter your MT5 login, exact Deriv server name,
and password in the connection panel, then connect. Credentials are sent only
to the local service, held in memory while it is running, and cleared from the
password field; they are not saved to browser storage or project files.
The service binds to loopback only. GitHub Pages or a public web host cannot
connect to your terminal to place orders.

## Live automatic execution

Live trading is disabled by default. After connecting to your Deriv account,
check the live-risk acknowledgement and select **Enable automatic live
trading**. Orders are armed only after MT5 verifies that the connected account
is real and has trading permissions. Optional environment allowlists can
restrict the accepted account login and server:

```powershell
$env:MT5_ALLOWED_ACCOUNT_LOGIN = "YOUR_DERIV_LOGIN"
$env:MT5_ALLOWED_SERVER = "EXACT_DERIV_SERVER_NAME"
$env:MT5_SYMBOL = "XAUUSD"
py api.py
```

The engine will not trade unless the account matches both allowlists when set,
MT5 confirms a real account, terminal/account trade permissions are enabled,
and fresh broker candles are available. Never commit account identifiers or
secrets.

## Execution limits

- Maximum planned risk: 0.5% of current equity per order.
- Daily loss stop: 2% of estimated day-start equity.
- Stop loss: 1.5 × M5 ATR; take profit: 2 × the stop distance.
- Only a fresh M5/M15/H1 consensus can trigger an order.
- At most one open position per symbol; only one attempt per closed M5 bar.
- The daily loss cap blocks new entries; it does not force-close an open
  position. Use the dashboard's **Disable** or **Disconnect** controls, or
  stop the local service, to stop new automated orders.
- Volume is calculated from MT5's profit estimate and rounded down to the
  broker's volume step. If minimum volume exceeds the risk limit, no order is
  sent.
- Every order is pre-checked by MT5 and submitted with attached SL and TP.
  Rejected/uncertain orders are not automatically retried.

These are safeguards, not guarantees. Slippage, gaps, spread changes, platform
disconnects and broker execution can cause actual losses to differ from the
planned risk. The scanner is experimental and does not guarantee profits.

## Development checks

Run the platform-independent tests with:

```powershell
py -m unittest discover -s . -p "test_*.py"
```

MT5 connection and live order submission require Windows, an installed MT5
terminal, and a configured real Deriv account; they are not exercised by the
unit tests.
