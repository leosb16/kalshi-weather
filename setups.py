"""Paper-trade experiment: several pick rules run side by side on the same data.

Every run, weather_bot.analyze() fills a pool with every tradable (bracket, side)
option it priced. Each setup below picks from that same pool with its own rules,
logs its picks to results/setup_picks.csv, and gets graded at the Kalshi
settlement exactly like the main picks (one contract at the ask, after fees).
results/setups_summary.json holds the scoreboard. Nothing here places orders.

The experiment started 2026-12-27 and runs until about 2027-01-27.
"""
import csv
import json
import os

EXPERIMENT_START = "2026-12-27"

# name -> rules. blend = weight on the model (the rest goes to the market's mid price).
SETUPS = {
    "A Current":             {"min_lead": 0, "blend": 1.00, "rule": "current", "max_gap": 0.30, "max_picks": 8},
    "B Next-day only":       {"min_lead": 1, "blend": 1.00, "rule": "current", "max_gap": 0.30, "max_picks": 8},
    "C Next-day + 50/50":    {"min_lead": 1, "blend": 0.50, "rule": "taker", "min_edge": 0.05, "max_gap": 0.30, "max_picks": 8},
    "D Next-day + 25/75":    {"min_lead": 1, "blend": 0.25, "rule": "taker", "min_edge": 0.02, "max_gap": 0.30, "max_picks": 8},
    "E Next-day + 15c gap":  {"min_lead": 1, "blend": 1.00, "rule": "current", "max_gap": 0.15, "max_picks": 8},
    "F Selective (top 3)":   {"min_lead": 1, "blend": 0.50, "rule": "taker", "min_edge": 0.08, "max_gap": 0.30, "max_picks": 3},
}

COLS = ["setup", "run_utc", "date", "lead_days", "kind", "city", "ticker", "bracket", "side",
        "model_prob", "blended_prob", "market_price", "edge", "confidence", "status", "result",
        "pnl_per_contract"]


def select(pool, s, cfg, fee):
    rank = {"high": 0, "medium": 1, "low": 2}
    cands = []
    for o in pool:
        if o["lead"] < s["min_lead"] or o["conf"] == "low":
            continue
        pw, px = o["pw"], o["px"]
        if abs(pw - px) > s["max_gap"]:
            continue
        q = s["blend"] * pw + (1 - s["blend"]) * o["mkt"]
        edge = q - px - fee(px)
        if s["rule"] == "current":
            maker = o["maker_edge"] or 0
            if not (edge >= cfg["min_edge_taker"] or maker >= cfg["min_edge_maker"]):
                continue
            key = max(edge, maker)
        else:
            if edge < s["min_edge"]:
                continue
            key = edge
        cands.append((rank[o["conf"]] if s["rule"] == "current" else 0, -key, o, q, edge))
    cands.sort(key=lambda c: (c[0], c[1]))
    seen, out = set(), []
    for _, _, o, q, edge in cands:
        k = (o["series"], o["date"])
        if k in seen:
            continue
        seen.add(k)
        out.append((o, q, edge))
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
        for o, q, edge in select(pool, s, cfg, fee):
            if (name, o["ticker"], o["side"]) in existing:
                continue
            existing.add((name, o["ticker"], o["side"]))
            new.append([name, now.isoformat(), o["date"], o["lead"], o["kind"], o["city"], o["ticker"],
                        o["bracket"], o["side"], round(o["pw"], 3), round(q, 3), o["px"], round(edge, 3),
                        o["conf"], "open", "", ""])
    exists = os.path.exists(p)
    with open(p, "a", newline="") as f:
        w = csv.writer(f)
        if not exists:
            w.writerow(COLS)
        w.writerows(new)
    return len(new)


def settle_setups(results, get_market, fee, log):
    p = path(results)
    if not os.path.exists(p):
        return
    rows = list(csv.DictReader(open(p)))
    cache, changed = {}, False
    for r in rows:
        if r["status"] != "open":
            continue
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
        px = float(r["market_price"])
        won = (res == "yes") == (r["side"] == "YES")
        r.update(status="settled", result="WIN" if won else "LOSS",
                 pnl_per_contract=f"{(1 - px if won else -px) - fee(px):.3f}")
        changed = True
    if changed:
        with open(p, "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=COLS)
            w.writeheader()
            w.writerows(rows)


def summary(results):
    p = path(results)
    rows = list(csv.DictReader(open(p))) if os.path.exists(p) else []
    out = {"experiment_start": EXPERIMENT_START, "setups": []}
    for name in SETUPS:
        mine = [r for r in rows if r["setup"] == name]
        st = [r for r in mine if r["status"] == "settled"]
        pnl = sum(float(r["pnl_per_contract"]) for r in st)
        cost = sum(float(r["market_price"]) for r in st)
        wins = sum(1 for r in st if r["result"] == "WIN")
        out["setups"].append({
            "setup": name, "rules": SETUPS[name], "picks": len(mine), "settled": len(st),
            "open": len(mine) - len(st), "wins": wins,
            "win_rate": round(wins / len(st), 3) if st else None,
            "pnl_per_contract_total": round(pnl, 2),
            "roi": round(pnl / cost, 3) if cost else None,
        })
    json.dump(out, open(os.path.join(results, "setups_summary.json"), "w"), indent=1)
    return out
