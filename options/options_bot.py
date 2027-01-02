"""Paper-trade experiment: swing call/put strategies on SPY, QQQ, IWM and RSP, side by side.

Nothing here places orders. Every run (twice a day on market days):
  1. Reads 15-minute-delayed option chains with greeks from Tradier's API (free
     developer account; token in the TRADIER_TOKEN secret) and daily price history
     (Yahoo, with Stooq as fallback).
  2. Checks every open paper trade against its stop, target and time exit, and
     closes it at the current BID if one is hit.
  3. Computes each setup's signal per ticker and, where a setup has no open trade
     on that ticker, opens one paper trade at the current ASK (what a market buy in
     Robinhood would roughly pay).
  4. Writes options/results/trades.csv (every trade, open and closed),
     scoreboard.csv, signals.csv and latest.json.

Setups (one contract per signal, one open trade per setup per ticker):
  A Trend       price > 20-day avg > 50-day avg and the 20-day avg rising -> call; mirror -> put
  B Mean revert RSI(2) < 10 while above the 200-day avg -> call; RSI(2) > 90 below it -> put
  C Breakout    price above the prior 20-day high -> call; below the prior 20-day low -> put
  D Cheap vol   setup A's signal, only when at-the-money IV <= 1.10 x 20-day realized vol
  E Trend+macro setup A's signal, only when the macro regime agrees (score >= +2 for calls, <= -2 for puts)
  F Multi-factor technical score (price vs 50d, 50d vs 200d, 20d and 60d return, RSI(14)) plus the
                macro score (VIX trend, high-yield credit spread trend, Chicago Fed financial
                conditions, 10y yield moves, equal-weight vs cap-weight breadth): call at +6, put at -6
  R Random      control: coin flip (25% chance per ticker per run, call or put 50/50)

Contract: expiry 14-30 days out, |delta| 0.40-0.60 (closest to 0.50), open interest
>= 500 (RSP: 50), bid-ask spread <= 10% of mid, cost (ask x 100) <= $2,000.
Exit: bid <= entry x 0.65 (stop), bid >= entry x 1.50 (target), or 7 calendar days.
Twice-daily snapshots are coarse: a stop is filled at the snapshot's bid, which can
be well past the stop price. That is deliberate: it is closer to what really happens.
"""
import csv
import datetime as dt
import json
import math
import os
import random
import re
import sys
import time
import urllib.parse
import urllib.request

try:
    from zoneinfo import ZoneInfo
    ET = ZoneInfo("America/New_York")
except Exception:  # noqa: BLE001
    ET = None

ROOT = os.path.dirname(os.path.abspath(__file__))
RESULTS = os.path.join(ROOT, "results")
CFG = json.load(open(os.path.join(ROOT, "config.json")))
UA = "Mozilla/5.0 (options-paper-research; github actions)"
LOG = []

SETUPS = {
    "A": "Trend",
    "B": "Mean reversion",
    "C": "Breakout",
    "D": "Cheap vol trend",
    "E": "Trend + macro",
    "F": "Multi-factor score",
    "R": "Random control",
}
SETUP_DESC = {
    "A": "price > 20d avg > 50d avg, 20d avg rising -> call (mirror -> put)",
    "B": "RSI(2) < 10 above 200d avg -> call; RSI(2) > 90 below 200d avg -> put",
    "C": "price above prior 20-day high -> call; below prior 20-day low -> put",
    "D": "trend signal only when ATM IV <= 1.10 x 20d realized vol",
    "E": "trend signal only when the macro regime agrees (risk-on for calls, risk-off for puts)",
    "F": "technical score (-5..+5) + macro score (-5..+5): call at +6 or more, put at -6 or less",
    "R": "coin flip control: 25% chance per ticker per run, call/put 50/50",
}
# Public FRED downloads (St. Louis Fed), no key needed. Daily unless noted.
FRED_SERIES = {
    "vix": "VIXCLS",             # Cboe VIX close
    "hy_spread": "BAMLH0A0HYM2",  # ICE BofA US high-yield option-adjusted spread, %
    "nfci": "NFCI",               # Chicago Fed financial conditions, weekly (negative = looser than average)
    "dgs10": "DGS10",             # 10-year Treasury yield, %
    "dgs2": "DGS2",               # 2-year Treasury yield, %
}
TRADE_COLS = [
    "id", "setup", "ticker", "right", "reason", "contract", "strike", "expiry",
    "dte_at_entry", "delta_at_entry", "iv_at_entry", "underlying_at_entry",
    "opened_utc", "entry_price", "cost_usd", "stop_price", "target_price",
    "time_exit_date", "status", "last_bid", "last_mark_utc", "closed_utc",
    "exit_price", "exit_reason", "pnl_usd", "return_pct",
    "entry_quote_time", "exit_quote_time", "price_feed",
]
OCC = re.compile(r"^([A-Z]{1,6})(\d{6})([CP])(\d{8})$")


def log(msg):
    LOG.append(str(msg))
    print(msg, file=sys.stderr)


# ---------------------------------------------------------------- HTTP
def get(url, retries=3, as_json=True, headers=None):
    last = None
    for i in range(retries):
        try:
            h = {"User-Agent": UA, "Accept": "*/*"}
            h.update(headers or {})
            req = urllib.request.Request(url, headers=h)
            with urllib.request.urlopen(req, timeout=40) as r:
                body = r.read().decode()
                return json.loads(body) if as_json else body
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(1.5 * (i + 1))
    raise RuntimeError(f"GET failed {url}: {last}")


# ---------------------------------------------------------------- data
def tradier(path, **params):
    token = os.environ.get("TRADIER_TOKEN")
    if not token:
        raise RuntimeError("no TRADIER_TOKEN: add it as a repository secret (see options/README.md)")
    base = os.environ.get("TRADIER_BASE") or "https://sandbox.tradier.com/v1"
    url = f"{base}{path}?{urllib.parse.urlencode(params)}"
    return get(url, headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})


def price_feed():
    base = os.environ.get("TRADIER_BASE") or ""
    return "real-time" if "api.tradier.com" in base else "15-min delayed"


def fresh_quote(contract):
    """A new quote for one option contract, fetched right before it is traded.
    Returns {'bid','ask','time'} or None (then the chain snapshot is used)."""
    if not os.environ.get("TRADIER_TOKEN"):
        return None
    try:
        q = _as_list((tradier("/markets/quotes", symbols=contract, greeks="false").get("quotes") or {}).get("quote"))
        if not q:
            return None
        q = q[0]
        ms = max(q.get("bid_date") or 0, q.get("ask_date") or 0, q.get("trade_date") or 0)
        when = dt.datetime.fromtimestamp(ms / 1000, ET or dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S ET") if ms else ""
        return {"bid": float(q.get("bid") or 0), "ask": float(q.get("ask") or 0), "time": when}
    except Exception as e:  # noqa: BLE001
        log(f"fresh quote {contract} failed, using chain snapshot: {e}")
        return None


def _as_list(x):
    return x if isinstance(x, list) else ([x] if x else [])


def fetch_chain(ticker, today):
    """Tradier (15-min delayed on a free developer account): quote + chains with greeks.
    Only Friday expirations from dte_min to 45 days, to keep the number of calls small."""
    q = _as_list((tradier("/markets/quotes", symbols=ticker).get("quotes") or {}).get("quote"))[0]
    spot = q.get("last") or q.get("close") or q.get("prevclose")
    ts = None
    if q.get("trade_date"):
        ts = dt.datetime.fromtimestamp(q["trade_date"] / 1000, ET or dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    exps = _as_list((tradier("/markets/options/expirations", symbol=ticker).get("expirations") or {}).get("date"))
    wanted = []
    for e in exps:
        d = dt.date.fromisoformat(e)
        if CFG["dte_min"] <= (d - today).days <= 45 and d.weekday() == 4:
            wanted.append(e)
    opts = []
    for e in wanted:
        ch = _as_list((tradier("/markets/options/chains", symbol=ticker, expiration=e,
                               greeks="true").get("options") or {}).get("option"))
        for o in ch:
            g = o.get("greeks") or {}
            iv = g.get("mid_iv") or g.get("smv_vol")
            opts.append({
                "contract": o["symbol"], "expiry": dt.date.fromisoformat(o["expiration_date"]),
                "right": "CALL" if o.get("option_type") == "call" else "PUT",
                "strike": float(o["strike"]),
                "bid": float(o.get("bid") or 0), "ask": float(o.get("ask") or 0),
                "delta": g.get("delta"), "iv": float(iv) if iv else None,
                "oi": int(o.get("open_interest") or 0), "volume": int(o.get("volume") or 0),
            })
    return {"spot": float(spot) if spot else None, "timestamp": ts, "options": opts}


def fetch_history(ticker):
    """Daily bars, oldest first: [{'date','high','low','close'}]. Tries Yahoo, then Stooq."""
    errors = []
    try:
        j = get(f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?range=2y&interval=1d")
        r = j["chart"]["result"][0]
        q = r["indicators"]["quote"][0]
        bars = []
        for t, h, lo, c in zip(r["timestamp"], q["high"], q["low"], q["close"]):
            if c is None:
                continue
            d = dt.datetime.fromtimestamp(t, ET or dt.timezone.utc).date().isoformat()
            bars.append({"date": d, "high": float(h or c), "low": float(lo or c), "close": float(c)})
        if len(bars) > 210:
            return bars[-400:], "yahoo"
        errors.append(f"yahoo: only {len(bars)} bars")
    except Exception as e:  # noqa: BLE001
        errors.append(f"yahoo: {e}")
    try:
        txt = get(f"https://stooq.com/q/d/l/?s={ticker.lower()}.us&i=d", as_json=False)
        rows = list(csv.DictReader(txt.splitlines()))
        bars = [{"date": r["Date"], "high": float(r["High"]), "low": float(r["Low"]),
                 "close": float(r["Close"])} for r in rows if r.get("Close")]
        if len(bars) > 210:
            return bars[-400:], "stooq"
        errors.append(f"stooq: only {len(bars)} bars")
    except Exception as e:  # noqa: BLE001
        errors.append(f"stooq: {e}")
    raise RuntimeError("no price history: " + "; ".join(errors))


def fetch_fred(series_id):
    """[(date, value)] oldest first, from FRED's public CSV download; missing days dropped."""
    start = (dt.date.today() - dt.timedelta(days=400)).isoformat()
    txt = get(f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}&cosd={start}", as_json=False)
    out = []
    for row in list(csv.reader(txt.splitlines()))[1:]:
        if len(row) >= 2 and row[1] not in ("", "."):
            try:
                out.append((row[0], float(row[1])))
            except ValueError:
                pass
    if len(out) < 10:
        raise RuntimeError(f"FRED {series_id}: only {len(out)} values")
    return out


def fetch_macro():
    macro = {}
    for key, sid in FRED_SERIES.items():
        try:
            macro[key] = fetch_fred(sid)
            log(f"macro {key} ({sid}): {len(macro[key])} values, last {macro[key][-1]}")
        except Exception as e:  # noqa: BLE001
            log(f"macro {key} ({sid}) failed: {e}")
    return macro


def macro_regime(macro, spy_closes, rsp_closes):
    """Scores five economy/market-health readings +1 (risk-on), -1 (risk-off) or 0.
    Returns (score, {reading: (score, text)}). Missing data scores 0."""
    parts = {}

    def vals(k):
        return [v for _, v in macro.get(k, [])]

    vix = vals("vix")
    if len(vix) >= 50:
        a = sum(vix[-50:]) / 50
        parts["vix"] = (1 if vix[-1] < a else -1, f"VIX {vix[-1]:.1f} vs 50d avg {a:.1f}")
    hy = vals("hy_spread")
    if len(hy) >= 50:
        a = sum(hy[-50:]) / 50
        parts["credit"] = (1 if hy[-1] < a else -1, f"high-yield spread {hy[-1]:.2f}% vs 50d avg {a:.2f}%")
    nf = vals("nfci")
    if len(nf) >= 5:
        s = 1 if nf[-1] < 0 and nf[-1] <= nf[-5] else -1 if nf[-1] > 0 and nf[-1] >= nf[-5] else 0
        parts["conditions"] = (s, f"financial conditions index {nf[-1]:+.2f} (4 wks ago {nf[-5]:+.2f})")
    y10 = vals("dgs10")
    if len(y10) >= 21:
        ch = (y10[-1] - y10[-21]) * 100
        s = -1 if ch > 25 else 1 if ch < -25 else 0
        y2 = vals("dgs2")
        curve = f", 10y-2y {y10[-1] - y2[-1]:+.2f}" if y2 else ""
        parts["rates"] = (s, f"10y yield {y10[-1]:.2f}% ({ch:+.0f}bp in 20d){curve}")
    if spy_closes and rsp_closes and len(spy_closes) >= 50 and len(rsp_closes) >= 50:
        n = min(len(spy_closes), len(rsp_closes))
        ratio = [r / s for r, s in zip(rsp_closes[-n:], spy_closes[-n:])]
        a = sum(ratio[-50:]) / 50
        parts["breadth"] = (1 if ratio[-1] > a else -1,
                            f"equal-weight vs S&P (RSP/SPY) {'above' if ratio[-1] > a else 'below'} its 50d avg")
    return sum(p[0] for p in parts.values()), parts


def tech_score(ind, closes, spy_closes):
    """Five technical readings, each +1/-1: price vs 50d, 50d vs 200d, 20d and 60d return,
    RSI(14) vs 50. Relative strength vs SPY replaces nothing; it is reported only."""
    p, s50, s200 = ind["price"], ind["sma50"], ind["sma200"]
    sc, txt = 0, []
    if s50:
        sc += 1 if p > s50 else -1
    if s50 and s200:
        sc += 1 if s50 > s200 else -1
    if len(closes) > 60:
        r20, r60 = closes[-1] / closes[-21] - 1, closes[-1] / closes[-61] - 1
        sc += (1 if r20 > 0 else -1) + (1 if r60 > 0 else -1)
        txt.append(f"20d {r20:+.1%}, 60d {r60:+.1%}")
    r14 = rsi(closes, 14)
    if r14 is not None:
        sc += 1 if r14 > 50 else -1
        txt.append(f"RSI(14) {r14:.0f}")
    if spy_closes and len(spy_closes) > 21 and len(closes) > 21:
        rel = (closes[-1] / closes[-21]) / (spy_closes[-1] / spy_closes[-21]) - 1
        txt.append(f"vs SPY {rel:+.1%}")
    return sc, ", ".join(txt)


# ---------------------------------------------------------------- indicators
def sma(xs, n):
    return sum(xs[-n:]) / n if len(xs) >= n else None


def rsi(closes, n=2):
    if len(closes) < n + 20:
        return None
    gains = losses = 0.0
    for i in range(1, n + 1):
        ch = closes[i] - closes[i - 1]
        gains += max(ch, 0)
        losses += max(-ch, 0)
    ag, al = gains / n, losses / n
    for i in range(n + 1, len(closes)):
        ch = closes[i] - closes[i - 1]
        ag = (ag * (n - 1) + max(ch, 0)) / n
        al = (al * (n - 1) + max(-ch, 0)) / n
    if al == 0:
        return 100.0
    return 100 - 100 / (1 + ag / al)


def realized_vol(closes, n=20):
    if len(closes) < n + 1:
        return None
    rets = [math.log(closes[i] / closes[i - 1]) for i in range(len(closes) - n, len(closes))]
    m = sum(rets) / n
    return math.sqrt(sum((r - m) ** 2 for r in rets) / (n - 1)) * math.sqrt(252)


def atm_iv(chain, today):
    spot = chain["spot"]
    cands = [o for o in chain["options"] if 20 <= (o["expiry"] - today).days <= 45 and o["iv"]]
    if not cands or not spot:
        return None
    exp = min({o["expiry"] for o in cands}, key=lambda e: abs((e - today).days - 30))
    near = [o for o in cands if o["expiry"] == exp]
    k = min({o["strike"] for o in near}, key=lambda s: abs(s - spot))
    ivs = [o["iv"] for o in near if o["strike"] == k and o["iv"] > 0]
    return sum(ivs) / len(ivs) if ivs else None


def indicators(bars, spot, today):
    """Daily bars up to yesterday plus today's live price as today's close."""
    past = [b for b in bars if b["date"] < today.isoformat()]
    closes = [b["close"] for b in past] + [spot]
    s20, s50, s200 = sma(closes, 20), sma(closes, 50), sma(closes, 200)
    s20_prev = sma(closes[:-5], 20)
    prior = past[-20:]
    return {
        "price": round(spot, 2), "sma20": s20, "sma50": s50, "sma200": s200, "sma20_5d_ago": s20_prev,
        "rsi2": rsi(closes, 2), "rv20": realized_vol(closes, 20),
        "high20": max(b["high"] for b in prior) if len(prior) == 20 else None,
        "low20": min(b["low"] for b in prior) if len(prior) == 20 else None,
        "last_bar": past[-1]["date"] if past else None,
        "_closes": closes,
    }


def signals(ind, iv, rng, regime=0, regime_txt="", tech=0, tech_txt=""):
    """Returns {setup: (right or None, reason)}. regime and tech are scores from
    macro_regime() (-5..+5) and tech_score() (-5..+5)."""
    p, s20, s50, s200, s20p = ind["price"], ind["sma20"], ind["sma50"], ind["sma200"], ind["sma20_5d_ago"]
    out = {}
    trend = (None, "no trend")
    if None not in (s20, s50, s20p):
        if p > s20 > s50 and s20 > s20p:
            trend = ("CALL", f"uptrend: {p:.2f} > 20d {s20:.2f} > 50d {s50:.2f}, 20d rising")
        elif p < s20 < s50 and s20 < s20p:
            trend = ("PUT", f"downtrend: {p:.2f} < 20d {s20:.2f} < 50d {s50:.2f}, 20d falling")
    out["A"] = trend
    r2 = ind["rsi2"]
    out["B"] = (None, f"RSI(2) {r2:.0f}" if r2 is not None else "no RSI")
    if r2 is not None and s200:
        if r2 < 10 and p > s200:
            out["B"] = ("CALL", f"RSI(2) {r2:.0f} < 10, above 200d {s200:.2f}")
        elif r2 > 90 and p < s200:
            out["B"] = ("PUT", f"RSI(2) {r2:.0f} > 90, below 200d {s200:.2f}")
    out["C"] = (None, "inside 20-day range")
    if ind["high20"] and p > ind["high20"]:
        out["C"] = ("CALL", f"{p:.2f} above 20-day high {ind['high20']:.2f}")
    elif ind["low20"] and p < ind["low20"]:
        out["C"] = ("PUT", f"{p:.2f} below 20-day low {ind['low20']:.2f}")
    rv = ind["rv20"]
    ratio = iv / rv if iv and rv else None
    if trend[0] and ratio is not None and ratio <= CFG["cheap_vol_max_iv_over_rv"]:
        out["D"] = (trend[0], trend[1] + f"; IV/RV {ratio:.2f}")
    else:
        out["D"] = (None, f"IV/RV {ratio:.2f}" if ratio is not None else "no IV/RV") if trend[0] else (None, "no trend")
    lim = CFG["macro_regime_min"]
    if trend[0] == "CALL" and regime >= lim:
        out["E"] = ("CALL", trend[1] + f"; macro risk-on {regime:+d}")
    elif trend[0] == "PUT" and regime <= -lim:
        out["E"] = ("PUT", trend[1] + f"; macro risk-off {regime:+d}")
    else:
        out["E"] = (None, (f"trend {trend[0]}, macro {regime:+d} disagrees" if trend[0] else "no trend"))
    total = tech + regime
    txt = f"score {total:+d} (technical {tech:+d}: {tech_txt}; macro {regime:+d})"
    if total >= CFG["score_min"]:
        out["F"] = ("CALL", txt)
    elif total <= -CFG["score_min"]:
        out["F"] = ("PUT", txt)
    else:
        out["F"] = (None, txt)
    if rng.random() < CFG["random_entry_prob"]:
        out["R"] = (rng.choice(["CALL", "PUT"]), "coin flip")
    else:
        out["R"] = (None, "coin flip: no trade")
    return out


# ---------------------------------------------------------------- contracts
def pick_contract(chain, right, today, ticker):
    min_oi = CFG["min_open_interest_by_ticker"].get(ticker, CFG["min_open_interest"])
    best, why = None, {}
    for o in chain["options"]:
        if o["right"] != right:
            continue
        dte = (o["expiry"] - today).days
        if not CFG["dte_min"] <= dte <= CFG["dte_max"]:
            continue
        if o["delta"] is None or not CFG["delta_min"] <= abs(o["delta"]) <= CFG["delta_max"]:
            continue
        if o["bid"] <= 0 or o["ask"] <= 0:
            why["no quote"] = why.get("no quote", 0) + 1
            continue
        if o["oi"] < min_oi:
            why["low OI"] = why.get("low OI", 0) + 1
            continue
        mid = (o["bid"] + o["ask"]) / 2
        if (o["ask"] - o["bid"]) / mid > CFG["max_spread_pct_of_mid"]:
            why["wide spread"] = why.get("wide spread", 0) + 1
            continue
        if o["ask"] * 100 > CFG["max_cost_usd"]:
            why["too expensive"] = why.get("too expensive", 0) + 1
            continue
        score = (abs(abs(o["delta"]) - CFG["delta_target"]), abs(dte - CFG["dte_target"]))
        if best is None or score < best[0]:
            best = (score, o)
    return (best[1], None) if best else (None, why or {"no contract in range": 1})


# ---------------------------------------------------------------- bookkeeping
def read_trades(path):
    if not os.path.exists(path):
        return []
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def write_csv(path, rows, cols):
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(r)


def fee():
    return CFG["fee_per_contract_per_side"]


def close_trade(t, bid, reason, now_iso, quote_time=""):
    entry = float(t["entry_price"])
    pnl = (bid - entry) * 100 - 2 * fee()
    t.update({"status": "closed", "closed_utc": now_iso, "exit_price": f"{bid:.2f}",
              "exit_quote_time": quote_time or now_iso,
              "exit_reason": reason, "pnl_usd": f"{pnl:.2f}",
              "return_pct": f"{pnl / float(t['cost_usd']) * 100:.1f}"})
    return t


def manage_open(trades, chains, today, now_iso):
    exits = []
    for t in trades:
        if t["status"] != "open":
            continue
        ch = chains.get(t["ticker"])
        o = None
        if ch:
            o = next((x for x in ch["options"] if x["contract"] == t["contract"]), None)
        if o is None:
            log(f"{t['id']}: {t['contract']} not in today's chain, holding")
            continue
        # Price it again right now, not from the chain snapshot. A listed contract with no
        # bid is worth nothing if sold now: that triggers the stop.
        fq = fresh_quote(t["contract"])
        bid = fq["bid"] if fq else o["bid"]
        qtime = fq["time"] if fq else (ch.get("timestamp") or now_iso)
        t["last_bid"], t["last_mark_utc"] = f"{bid:.2f}", now_iso
        reason = None
        if bid <= float(t["stop_price"]):
            reason = "stop"
        elif bid >= float(t["target_price"]):
            reason = "target"
        elif today.isoformat() >= t["time_exit_date"]:
            reason = "time"
        if reason:
            close_trade(t, bid, reason, now_iso, qtime)
            exits.append(t)
    return exits


def scoreboard(trades):
    rows = []
    for k, name in SETUPS.items():
        mine = [t for t in trades if t["setup"] == k]
        closed = [t for t in mine if t["status"] == "closed"]
        opn = [t for t in mine if t["status"] == "open"]
        pnl = sum(float(t["pnl_usd"]) for t in closed)
        capital = sum(float(t["cost_usd"]) for t in closed)
        wins = sum(1 for t in closed if float(t["pnl_usd"]) > 0)
        unreal = sum((float(t["last_bid"] or t["entry_price"]) - float(t["entry_price"])) * 100 for t in opn)
        rows.append({
            "setup": f"{k} {name}", "rule": SETUP_DESC[k], "trades": len(mine), "closed": len(closed),
            "open": len(opn), "wins": wins,
            "win_rate": round(wins / len(closed), 3) if closed else None,
            "pnl_usd": round(pnl, 2), "roi": round(pnl / capital, 3) if capital else None,
            "avg_return_pct": round(sum(float(t["return_pct"]) for t in closed) / len(closed), 1) if closed else None,
            "open_unrealized_usd": round(unreal, 2),
        })
    rows.sort(key=lambda r: (r["roi"] is None, -(r["roi"] or 0)))
    return rows


def market_open(now_et, chain_ts):
    if now_et.weekday() >= 5:
        return False, "weekend"
    hm = now_et.strftime("%H:%M")
    if not CFG["market_open_et"] <= hm <= CFG["market_close_et"]:
        return False, f"outside market hours ({hm} ET)"
    if chain_ts and str(chain_ts)[:10] != now_et.date().isoformat():
        return False, f"quotes are from {str(chain_ts)[:10]} (holiday?)"
    return True, "open"


# ---------------------------------------------------------------- main
def run(now=None, chains=None, histories=None, macro=None):
    now = now or dt.datetime.now(dt.timezone.utc)
    now_et = now.astimezone(ET) if ET else now - dt.timedelta(hours=5)
    today = now_et.date()
    now_iso = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    os.makedirs(RESULTS, exist_ok=True)
    tpath = os.path.join(RESULTS, "trades.csv")
    trades = read_trades(tpath)

    chains = dict(chains or {})
    histories = dict(histories or {})
    for tk in CFG["tickers"]:
        if tk not in chains:
            try:
                chains[tk] = fetch_chain(tk, today)
                log(f"{tk}: chain {len(chains[tk]['options'])} options, spot {chains[tk]['spot']}, ts {chains[tk]['timestamp']}")
            except Exception as e:  # noqa: BLE001
                log(f"{tk}: chain failed: {e}")
        if tk not in histories:
            try:
                histories[tk], src = fetch_history(tk)
                log(f"{tk}: history {len(histories[tk])} bars from {src}, last {histories[tk][-1]['date']}")
            except Exception as e:  # noqa: BLE001
                log(f"{tk}: {e}")

    macro = fetch_macro() if macro is None else macro
    inds = {}
    for tk in CFG["tickers"] + ["SPY", "RSP"]:
        ch, bars = chains.get(tk), histories.get(tk)
        if tk not in inds and ch and bars and ch.get("spot"):
            inds[tk] = indicators(bars, ch["spot"], today)
        elif tk not in inds and bars:
            inds[tk] = indicators(bars[:-1], bars[-1]["close"], dt.date.fromisoformat(bars[-1]["date"]))
    spy_c = inds.get("SPY", {}).get("_closes")
    regime, regime_parts = macro_regime(macro, spy_c, inds.get("RSP", {}).get("_closes"))
    regime_txt = "; ".join(f"{k} {v[0]:+d}: {v[1]}" for k, v in regime_parts.items())
    log(f"macro regime {regime:+d}: {regime_txt}")

    ts = next((c["timestamp"] for c in chains.values() if c and c.get("timestamp")), None)
    is_open, why_closed = market_open(now_et, ts)
    log(f"market: {why_closed}")

    exits, entries, sig_rows = [], [], []
    if is_open:
        exits = manage_open(trades, chains, today, now_iso)
        for tk in CFG["tickers"]:
            ch, bars = chains.get(tk), histories.get(tk)
            if not ch or not bars or not ch["spot"]:
                log(f"{tk}: skipped (missing data)")
                continue
            ind = inds.get(tk) or indicators(bars, ch["spot"], today)
            iv = atm_iv(ch, today)
            rng = random.Random(f"{now_iso}-{tk}")
            tech, tech_txt = tech_score(ind, ind["_closes"], spy_c if tk != "SPY" else None)
            sig = signals(ind, iv, rng, regime, regime_txt, tech, tech_txt)
            for k in SETUPS:
                right, reason = sig[k]
                row = {"run_utc": now_iso, "ticker": tk, "setup": f"{k} {SETUPS[k]}",
                       "signal": right or "none", "reason": reason, "action": ""}
                if right:
                    busy = any(t["setup"] == k and t["ticker"] == tk and t["status"] == "open" for t in trades)
                    closed_today = any(t["setup"] == k and t["ticker"] == tk and t["status"] == "closed"
                                       and t["closed_utc"][:10] == now_iso[:10] for t in trades)
                    if busy:
                        row["action"] = "already open"
                    elif closed_today:
                        row["action"] = "closed today, wait"
                    else:
                        o, why = pick_contract(ch, right, today, tk)
                        if not o:
                            row["action"] = "no contract: " + ", ".join(f"{a} {b}" for a, b in why.items())
                        else:
                            fq = fresh_quote(o["contract"])
                            if fq and fq["ask"] > 0:
                                o = {**o, "bid": fq["bid"], "ask": fq["ask"]}
                            entry = o["ask"]
                            qtime = fq["time"] if fq else (ch.get("timestamp") or now_iso)
                            mid = (o["bid"] + o["ask"]) / 2
                            if (entry * 100 > CFG["max_cost_usd"] or o["bid"] <= 0
                                    or (o["ask"] - o["bid"]) / mid > CFG["max_spread_pct_of_mid"]):
                                row["action"] = f"skipped: fresh quote {o['bid']:.2f}/{o['ask']:.2f} fails cost or spread rule"
                                sig_rows.append(row)
                                continue
                            t = {
                                "id": f"{now_iso[:16].replace(':', '').replace('-', '')}-{k}-{tk}",
                                "setup": k, "ticker": tk, "right": right, "reason": reason,
                                "contract": o["contract"], "strike": o["strike"], "expiry": o["expiry"].isoformat(),
                                "dte_at_entry": (o["expiry"] - today).days, "delta_at_entry": round(o["delta"], 3),
                                "iv_at_entry": round(o["iv"], 4) if o["iv"] else "",
                                "underlying_at_entry": ind["price"], "opened_utc": now_iso,
                                "entry_price": f"{entry:.2f}", "cost_usd": f"{entry * 100 + fee():.2f}",
                                "stop_price": f"{entry * (1 - CFG['stop_loss_pct']):.2f}",
                                "target_price": f"{entry * (1 + CFG['take_profit_pct']):.2f}",
                                "time_exit_date": (today + dt.timedelta(days=CFG["max_hold_days"])).isoformat(),
                                "status": "open", "last_bid": f"{o['bid']:.2f}", "last_mark_utc": now_iso,
                                "closed_utc": "", "exit_price": "", "exit_reason": "", "pnl_usd": "", "return_pct": "",
                                "entry_quote_time": qtime, "exit_quote_time": "", "price_feed": price_feed(),
                            }
                            trades.append(t)
                            entries.append(t)
                            row["action"] = f"OPEN {o['contract']} @ {entry:.2f}"
                sig_rows.append(row)
            sig_rows.append({"run_utc": now_iso, "ticker": tk, "setup": "indicators", "signal": "",
                             "reason": json.dumps({k: (round(v, 3) if isinstance(v, float) else v)
                                                   for k, v in {**ind, "atm_iv": iv, "tech_score": tech}.items()
                                                   if not k.startswith("_")}),
                             "action": ""})

        sig_rows.append({"run_utc": now_iso, "ticker": "ALL", "setup": "macro", "signal": f"{regime:+d}",
                         "reason": regime_txt, "action": ""})

    write_csv(tpath, trades, TRADE_COLS)
    board = scoreboard(trades)
    write_csv(os.path.join(RESULTS, "scoreboard.csv"), board, list(board[0].keys()))
    if sig_rows:
        write_csv(os.path.join(RESULTS, "signals.csv"), sig_rows,
                  ["run_utc", "ticker", "setup", "signal", "reason", "action"])
    latest = {
        "run_utc": now_iso, "market_open": is_open, "market_status": why_closed, "quotes_timestamp": ts,
        "price_feed": price_feed(),
        "experiment_start": CFG["experiment_start"],
        "macro": {"score": regime, "readings": {k: {"score": v[0], "reading": v[1]} for k, v in regime_parts.items()}},
        "rules": {k: CFG[k] for k in ["dte_min", "dte_max", "delta_min", "delta_max", "max_cost_usd",
                                      "stop_loss_pct", "take_profit_pct", "max_hold_days"]},
        "new_entries": entries, "exits": exits,
        "open_positions": [t for t in trades if t["status"] == "open"],
        "scoreboard": board, "notes": LOG,
    }
    write_csv(os.path.join(RESULTS, "run.csv"), [{
        "run_utc": now_iso, "market_status": why_closed, "new_entries": len(entries), "exits": len(exits),
        "open_trades": len(latest["open_positions"]), "quotes_timestamp": ts or "", "price_feed": price_feed()}],
        ["run_utc", "market_status", "new_entries", "exits", "open_trades", "quotes_timestamp", "price_feed"])
    if not sig_rows and not os.path.exists(os.path.join(RESULTS, "signals.csv")):
        write_csv(os.path.join(RESULTS, "signals.csv"), [], ["run_utc", "ticker", "setup", "signal", "reason", "action"])
    with open(os.path.join(RESULTS, "latest.json"), "w") as f:
        json.dump(latest, f, indent=1, default=str)
    return latest


if __name__ == "__main__":
    out = run()
    print(f"market {out['market_status']}: {len(out['new_entries'])} entries, {len(out['exits'])} exits, "
          f"{len(out['open_positions'])} open")
