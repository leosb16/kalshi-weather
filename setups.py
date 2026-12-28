"""Paper-trade experiment: seven different approaches run side by side on the same data.

Every run, weather_bot.analyze() fills POOL with every tradable (bracket, side)
option it priced, with three forecasts (the bot's model, NWS alone, raw ensemble
alone), the market's mid price and the best limit price. Each setup picks from
that pool its own way, logs to results/setup_picks.csv, and is graded at Kalshi
settlement: one contract per pick, after fees. Scoreboard:
results/setups_summary.json. Nothing here places orders.

Limit-order fills (setup E) are estimated from the twice-daily snapshots: an order
counts as filled once a later snapshot shows the ask at or below the limit. That is
coarse (it misses fills between snapshots) but it includes the bad fills you get
when the market moves against you.

Experiment: 2026-12-28 to about 2027-01-27.
"""
import csv
import json
import os

EXPERIMENT_START = "2026-12-28"
MAKER_FEE_RATE = 0.0175

SETUPS = {
    "A Baseline (bot as is)": {
        "desc": "current bot, same-day and next-day, model probability, market orders",
        "min_lead": 0, "prob": "pw", "rule": "current", "max_gap": 0.30, "max_picks": 8},
    "B Market blend": {
        "desc": "next-day, 50% model + 50% market price, edge >= 5c, market orders",
        "min_lead": 1, "prob": "blend", "min_edge": 0.05, "max_gap": 0.30, "max_picks": 8},
    "C NWS forecast only": {
        "desc": "next-day, probability from the official NWS forecast alone, edge >= 5c",
        "min_lead": 1, "prob": "pw_nws", "min_edge": 0.05, "max_gap": 0.30, "max_picks": 8},
    "D Ensemble only": {
        "desc": "next-day, probability straight from ~140 raw ensemble members, edge >= 5c",
        "min_lead": 1, "prob": "pw_ens", "min_edge": 0.05, "max_gap": 0.30, "max_picks": 8},
    "E Limit orders": {
        "desc": "next-day, bot's model, buy only with a limit order at the bid + 1c",
        "min_lead": 1, "prob": "pw", "exec": "maker", "min_edge": 0.07, "max_gap": 0.30, "max_picks": 8},
    "F Fade longshots": {
        "desc": "next-day, buy NO on brackets priced <= 15c YES when the model gives under half that",
        "min_lead": 1, "prob": "pw", "filter": "longshot", "min_edge": 0.02, "max_gap": 0.30, "max_picks": 8},
    "G Back the favorite": {
        "desc": "next-day, buy YES on the market's favorite bracket when the model agrees, price <= 60c",
        "min_lead": 1, "prob": "pw", "filter": "favorite", "min_edge": 0.0, "max_gap": 0.30, "max_picks": 8},
}

COLS = ["setup", "run_utc", "date", "lead_days", "kind", "city", "ticker", "bracket", "side",
        "prob_used", "market_price", "exec", "limit_price", "edge", "status", "filled", "result",
        "pnl_per_contract"]


def _prob(o, s):
    if s["prob"] == "blend":
        return 0.5 * o["pw"] + 0.5 * o["mkt"]
    return o.get(s["prob"])


def select(pool, s, cfg, fee):
    rank = {"high": 0, "medium": 1, "low": 2}
    cands = []
    for o in pool:
        if o["lead"] < s["min_lead"] or o["conf"] == "low":
            continue
        q = _prob(o, s)
        if q is None or abs(q - o["px"]) > s["max_gap"]:
            continue
        maker = s.get("exec") == "maker"
        if maker:
            px = o.get("maker_px")
            if not px or px <= 0:
                continue
            edge = q - px - fee(px, MAKER_FEE_RATE)
        else:
            px = o["px"]
            edge = q - px - fee(px)
        f = s.get("filter")
        if f == "longshot":
            yes_mid = o["mkt"] if o["side"] == "YES" else 1 - o["mkt"]
            model_yes = o["pw"] if o["side"] == "YES" else 1 - o["pw"]
            if not (o["side"] == "NO" and yes_mid <= 0.15 and model_yes <= 0.5 * yes_mid):
                continue
        elif f == "favorite":
            if not (o["side"] == "YES" and o["mkt_fav"] and o["model_top"] and px <= 0.60):
                continue
        if s.get("rule") == "current":
            mk = o["maker_edge"] or 0
            if not (edge >= cfg["min_edge_taker"] or mk >= cfg["min_edge_maker"]):
                continue
            key, tier = max(edge, mk), rank[o["conf"]]
        else:
            if edge < s["min_edge"]:
                continue
            key, tier = edge, 0
        cands.append((tier, -key, o, q, px, edge))
    cands.sort(key=lambda c: (c[0], c[1]))
    seen, out = set(), []
    for _, _, o, q, px, edge in cands:
        k = (o["series"], o["date"])
        if k in seen:
            continue
        seen.add(k)
        out.append((o, q, px, edge))
        if len(out) >= s["max_picks"]:
            break
    return out


def path(results):
    return os.path.join(results, "setup_picks.csv")


def log_setups(results, now, pool, cfg, fee):
    p = path(results)
    rows = list(csv.DictReader(open(p))) if os.path.exists(p) else []
    existing = {(r["setup"], r["ticker"], r["side"]) for r in rows}
    new = []
    for name, s in SETUPS.items():
        maker = s.get("exec") == "maker"
        for o, q, px, edge in select(pool, s, cfg, fee):
            if (name, o["ticker"], o["side"]) in existing:
                continue
            existing.add((name, o["ticker"], o["side"]))
            new.append([name, now.isoformat(), o["date"], o["lead"], o["kind"], o["city"], o["ticker"],
                        o["bracket"], o["side"], round(q, 3), o["px"], "maker" if maker else "taker",
                        px if maker else "", round(edge, 3), "open", "" if maker else "yes", "", ""])
    exists = os.path.exists(p)
    with open(p, "a", newline="") as f:
        w = csv.writer(f)
        if not exists:
            w.writerow(COLS)
        w.writerows(new)
    return len(new)


def _snapshots(results):
    snaps = {}
    p = os.path.join(results, "snapshots.csv")
    if not os.path.exists(p):
        return snaps
    for r in csv.DictReader(open(p)):
        try:
            snaps.setdefault(r["ticker"], []).append((r["run_utc"], float(r["yes_bid"]), float(r["yes_ask"])))
        except (TypeError, ValueError):
            continue
    return snaps


def settle_setups(results, get_market, fee, log):
    p = path(results)
    if not os.path.exists(p):
        return
    rows = list(csv.DictReader(open(p)))
    if not any(r["status"] == "open" for r in rows):
        return
    snaps = _snapshots(results) if any(r["exec"] == "maker" and r["status"] == "open" for r in rows) else {}
    cache, changed = {}, False
    for r in rows:
        if r["status"] != "open":
            continue
        if r["exec"] == "maker" and r["filled"] != "yes":
            lim = float(r["limit_price"])
            for t, yb, ya in snaps.get(r["ticker"], []):
                ask = ya if r["side"] == "YES" else round(1 - yb, 2)
                if t > r["run_utc"] and ask <= lim:
                    r["filled"], changed = "yes", True
                    break
        t = r["ticker"]
        if t not in cache:
            try:
                cache[t] = (get_market(t).get("result") or "").lower()
            except Exception as e:  # noqa: BLE001
                log(f"settle setup {t} failed: {e}")
                cache[t] = ""
        res = cache[t]
        if res not in ("yes", "no"):
            continue
        changed = True
        if r["filled"] != "yes":
            r.update(status="unfilled", result="", pnl_per_contract="")
            continue
        maker = r["exec"] == "maker"
        px = float(r["limit_price"] if maker else r["market_price"])
        won = (res == "yes") == (r["side"] == "YES")
        f = fee(px, MAKER_FEE_RATE) if maker else fee(px)
        r.update(status="settled", result="WIN" if won else "LOSS",
                 pnl_per_contract=f"{(1 - px if won else -px) - f:.3f}")
    if changed:
        with open(p, "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=COLS)
            w.writeheader()
            w.writerows(rows)


def summary(results):
    p = path(results)
    rows = list(csv.DictReader(open(p))) if os.path.exists(p) else []
    out = {"experiment_start": EXPERIMENT_START, "setups": []}
    for name, s in SETUPS.items():
        mine = [r for r in rows if r["setup"] == name]
        st = [r for r in mine if r["status"] == "settled"]
        pnl = sum(float(r["pnl_per_contract"]) for r in st)
        cost = sum(float(r["limit_price"] if r["exec"] == "maker" else r["market_price"]) for r in st)
        wins = sum(1 for r in st if r["result"] == "WIN")
        out["setups"].append({
            "setup": name, "approach": s["desc"], "picks": len(mine), "settled": len(st),
            "unfilled": sum(1 for r in mine if r["status"] == "unfilled"),
            "open": sum(1 for r in mine if r["status"] == "open"), "wins": wins,
            "win_rate": round(wins / len(st), 3) if st else None,
            "pnl_per_contract_total": round(pnl, 2),
            "roi": round(pnl / cost, 3) if cost else None,
        })
    json.dump(out, open(os.path.join(results, "setups_summary.json"), "w"), indent=1)
    return out
