# Options paper-trade experiment

Swing call/put strategies on **SPY, QQQ, IWM and RSP**, run side by side as paper trades so we can
see whether any of them makes money before risking real money. **Nothing here places orders.**
Any real trade is placed by hand in Robinhood.

## How it runs
- `.github/workflows/options.yml` runs `options_bot.py` twice per market day (started by a Claude
  scheduled check-in around 12:15 PM and 3:40 PM Eastern; a GitHub schedule is the backup).
- Data: option chains with bid, ask, delta, IV and open interest from **Tradier's API** (15-minute
  delayed on a free developer account), and daily price history from Yahoo (Stooq as fallback).
- One-time setup: create a free developer account at https://developer.tradier.com, copy the
  **sandbox access token**, and add it in GitHub → this repo → Settings → Secrets and variables →
  Actions → New repository secret, named `TRADIER_TOKEN`. (With a Tradier brokerage account you can
  use its live token instead and set a repository *variable* `TRADIER_BASE` = `https://api.tradier.com/v1`.)
  Without the token the bot runs but can't price options, and says so.
- Outside market hours, or on holidays, the bot does nothing.

## Setups (one contract per signal, at most one open trade per setup per ticker)
| | Setup | Signal |
|---|---|---|
| A | Trend | price > 20-day avg > 50-day avg and the 20-day avg rising → call; mirror → put |
| B | Mean reversion | RSI(2) < 10 while above the 200-day avg → call; RSI(2) > 90 below it → put |
| C | Breakout | price above the prior 20-day high → call; below the prior 20-day low → put |
| D | Cheap vol trend | setup A's signal, only when at-the-money IV ≤ 1.10 × 20-day realized volatility |
| R | Random control | coin flip (25% per ticker per run, call or put). Any setup that can't beat this has no skill. |

## Trade rules
- Contract: expiry 14–30 days, |delta| 0.40–0.60 (closest to 0.50), open interest ≥ 500 (RSP ≥ 50),
  bid-ask spread ≤ 10% of mid, cost (ask × 100) ≤ $2,000.
- Entry at the **ask**, exit at the **bid** (what market orders roughly get), $0.03/contract/side fees.
- Exit at the first check where: bid ≤ 65% of entry (stop), bid ≥ 150% of entry (target), or 7 days held.
  Checks are twice a day, so a stop fills at that check's bid, possibly well below the stop price.

## Files (`options/results/`)
- `trades.csv` — every paper trade, open and closed, with entry/exit prices and P&L.
- `scoreboard.csv` — per setup: trades, wins, P&L, ROI, open unrealized P&L.
- `signals.csv` — the latest run's signal and action for every setup and ticker, plus indicators.
- `run.csv` — when the latest run happened and what it did.
- `latest.json` — the latest run: new entries, exits, open positions, scoreboard, log notes.

Judge results only after many closed trades (50+ per setup) and compared with the random control.
