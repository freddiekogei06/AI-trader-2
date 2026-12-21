# Gold Signal Scanner

AI-trader-2 includes a read-only phone view of the Gold Signal Scanner and a
local Deriv MT5 dashboard. The scanner uses EMA 20/50, RSI 14 and ATR 14, and
requires M5/M15/H1 agreement before showing a confirmed setup.

## View signals from a phone without MT5

Open the GitHub Pages dashboard at
`https://freddiekogei06.github.io/AI-trader-2/`. It reads the published
`gold_analysis.json` snapshot and refreshes the page every minute. GitHub
Actions updates the snapshot every 15 minutes. A manual run of the **Gold
Signal Scanner** workflow also refreshes it.

If the repository has a Twelve Data API key stored as the Actions secret
`TWELVE_DATA_API_KEY`, the workflow uses Twelve Data. Without that key it
automatically falls back to Deriv's public XAUUSD feed (`frxXAUUSD`), which
does not require account credentials. Never put API keys or account
credentials in the code. If both feeds fail, the page suppresses signals and
displays a warning.

This mode uses external market data, not your exact Deriv MT5 quotes. Prices,
spreads and candle timing can differ. The page can show
market-data warnings such as stale data or an unconfirmed setup, but it is not
connected to your account: it cannot see positions, balance or daily loss,
send an emergency exit, or guarantee a phone notification. Keep using the
Deriv MT5 app to monitor and manage any open trade. A browser page may also be
suspended when Android puts it in the background.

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
