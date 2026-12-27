# Kalshi weather analyzer

Twice a day (about 7 AM and 7 PM Eastern) a GitHub Actions job:

1. Finds every open Kalshi daily high/low temperature market (all cities).
2. Pulls ~140 ensemble forecast members (GFS, ECMWF, ICON, GEM via Open-Meteo), the official
   NWS forecast for each settlement station, and, for same-day markets, what the station has
   already recorded.
3. Turns that into a probability for every bracket and compares it with Kalshi's price after fees.
4. Writes the best opportunities to `results/latest.json` and logs them in `results/picks.csv`,
   then grades past picks once Kalshi settles them.

A Claude scheduled task reads the results, does extra research on the top picks, updates the
dashboard and sends a push notification.

**Not financial advice.** The model has no proven edge until `picks.csv` has 100+ settled
picks. Use limit orders, small stakes, and confirm the market's settlement station in its rules.

Settings: `config.json` (bankroll, minimum edge, price limits, models).
Run manually: Actions tab → "Kalshi weather analysis" → Run workflow.

## Setup comparison (paper trade, 2026-12-27 to ~2027-01-27)

`setups.py` runs six pick rules side by side on the same data each run and grades each one
at Kalshi settlement (one contract at the ask, after fees). Picks: `results/setup_picks.csv`;
scoreboard: `results/setups_summary.json` (also in `latest.json` under `"setups"`).
The main picks in `picks.csv` are unchanged and equal setup A.

| Setup | Rules |
|---|---|
| A Current | today's bot as is |
| B Next-day only | A, but no same-day markets |
| C Next-day + 50/50 | next-day; probability = 50% model + 50% market mid; edge after fees >= 5c |
| D Next-day + 25/75 | next-day; 25% model + 75% market; edge >= 2c |
| E Next-day + 15c gap | B, but skip when model and price differ by more than 15c |
| F Selective (top 3) | next-day; 50/50 blend; edge >= 8c; at most 3 picks per run |
