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

## Setup comparison (paper trade, 2026-12-28 to ~2027-01-27)

`setups.py` runs seven different approaches side by side on the same data each run and grades
each one at Kalshi settlement (one contract per pick, after fees). Picks:
`results/setup_picks.csv`; scoreboard: `results/setups_summary.json` (also in `latest.json`
under `"setups"`). The main picks in `picks.csv` are unchanged and equal setup A.
(`setup_picks_trial1.csv` is a first, superseded version of the experiment.)

| Setup | Approach |
|---|---|
| A Baseline | the bot as is (same-day and next-day, model probability, market orders) |
| B Market blend | next-day; 50% model + 50% market price; edge >= 5c |
| C NWS forecast only | next-day; probability from the official NWS forecast alone |
| D Ensemble only | next-day; probability straight from the raw ensemble members |
| E Limit orders | next-day; bot's model; buys only with a limit at bid + 1c (fill estimated from snapshots) |
| F Fade longshots | next-day; buy NO on brackets priced <= 15c YES when the model gives under half that |
| G Back the favorite | next-day; buy YES on the market favorite when the model agrees, price <= 60c |
