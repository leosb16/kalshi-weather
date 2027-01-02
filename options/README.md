# Options paper-trade experiment

Swing call/put strategies on **SPY, QQQ, IWM and RSP**, run side by side as paper trades so we can
see whether any of them makes money before risking real money. **Nothing here places orders.**
Any real trade is placed by hand in Robinhood.

## How it runs
- `.github/workflows/options.yml` runs `options_bot.py` twice per market day (started by a Claude
  scheduled check-in around 12:17 PM and 3:17 PM Eastern; a GitHub schedule is the backup).
- Data: option chains with bid, ask, delta, IV and open interest from **Tradier's API** (15-minute
  delayed on a free developer account), and daily price history from Yahoo (Stooq as fallback).
- Economy and market health (the "fundamental" side for index ETFs), from the St. Louis Fed's public FRED
  downloads: VIX, the high-yield credit spread, the Chicago Fed financial conditions index, 10- and
  2-year Treasury yields; plus breadth (equal-weight RSP vs cap-weight SPY). Each reading scores +1
  (risk-on), −1 (risk-off) or 0; the sum is the macro regime score used by setups E and F.
- The Claude check-in adds a news and earnings check (Fed, CPI, jobs, big index members reporting) to
  each new trade in the phone summary. That check never changes the paper record, so the strategies
  stay measurable.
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
| E | Trend + macro | setup A's signal, only when the macro regime agrees: score ≥ +2 for calls, ≤ −2 for puts |
| F | Multi-factor score | technical score (−5…+5: price vs 50-day avg, 50-day vs 200-day, 20- and 60-day return, RSI(14)) plus macro score (−5…+5): call at +6 or more, put at −6 or less |
| R | Random control | coin flip (25% per ticker per run, call or put). Any setup that can't beat this has no skill. |

## Trade rules
- Contract: expiry 14–30 days, |delta| 0.40–0.60 (closest to 0.50), open interest ≥ 500 (RSP ≥ 50),
  bid-ask spread ≤ 10% of mid, cost (ask × 100) ≤ $2,000.
- Right before opening or closing, the bot fetches a **fresh quote for that exact contract** and uses
  it (recorded in `entry_quote_time` / `exit_quote_time`). With the free sandbox token quotes are
  15 minutes delayed; with a Tradier brokerage account's live token (and `TRADIER_BASE` set, see above)
  they are real-time. Each trade records which (`price_feed`).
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
