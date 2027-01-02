"""Offline self-test: synthetic prices and chains, no network."""
import datetime as dt
import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import options_bot as ob  # noqa: E402


def history(start_price, drift, n=300, end=dt.date(2027, 1, 4)):
    bars, p = [], start_price
    d = end - dt.timedelta(days=n * 7 // 5 + 10)
    while len(bars) < n:
        d += dt.timedelta(days=1)
        if d.weekday() >= 5 or d >= end:
            continue
        p *= 1 + drift + (0.004 if len(bars) % 3 == 0 else -0.002)
        bars.append({"date": d.isoformat(), "high": p * 1.003, "low": p * 0.997, "close": p})
    return bars


def chain(spot, today, bump=0.0, ts=None):
    opts = []
    for exp_days in (7, 21, 35):
        exp = today + dt.timedelta(days=exp_days)
        for k in range(int(spot * 0.9), int(spot * 1.1) + 1):
            for right in ("CALL", "PUT"):
                m = (spot - k) / spot
                delta = max(0.05, min(0.95, 0.5 + m * 8)) if right == "CALL" else -max(0.05, min(0.95, 0.5 - m * 8))
                px = max(0.5, spot * 0.02 * (abs(delta) + 0.2)) + bump
                code = f"X{exp.strftime('%y%m%d')}{'C' if right == 'CALL' else 'P'}{int(k * 1000):08d}"
                opts.append({"contract": code, "expiry": exp, "right": right, "strike": float(k),
                             "bid": round(px * 0.98, 2), "ask": round(px * 1.02, 2), "delta": delta,
                             "iv": 0.15, "oi": 1000, "volume": 100})
    return {"spot": spot, "timestamp": ts or today.isoformat() + " 10:00:00", "options": opts}


def macro_risk_on():
    days = [(dt.date(2026, 1, 1) + dt.timedelta(days=i)).isoformat() for i in range(300)]
    return {
        "vix": [(d, 25 - i * 0.03) for i, d in enumerate(days)],
        "hy_spread": [(d, 4.0 - i * 0.002) for i, d in enumerate(days)],
        "nfci": [(d, -0.3 - i * 0.001) for i, d in enumerate(days[::7])],
        "dgs10": [(d, 4.2) for d in days],
        "dgs2": [(d, 4.0) for d in days],
    }


def main():
    tmp = tempfile.mkdtemp()
    ob.RESULTS = tmp
    ob.CFG["tickers"] = ["UP", "DN"]
    ob.CFG["random_entry_prob"] = 0.0
    today = dt.date(2027, 1, 4)  # Monday
    now = dt.datetime(2027, 1, 4, 15, 30, tzinfo=dt.timezone.utc)  # 10:30 ET
    up, dn = history(100, 0.002), history(100, -0.002)
    sup, sdn = up[-1]["close"] * 1.01, dn[-1]["close"] * 0.99
    out = ob.run(now=now, chains={"UP": chain(sup, today), "DN": chain(sdn, today)},
                 histories={"UP": up, "DN": dn}, macro=macro_risk_on())
    assert out["market_open"], out["market_status"]
    got = {(t["setup"], t["ticker"], t["right"]) for t in out["new_entries"]}
    assert ("A", "UP", "CALL") in got and ("A", "DN", "PUT") in got, got
    assert ("C", "UP", "CALL") in got and ("C", "DN", "PUT") in got, got
    assert out["macro"]["score"] == 3, out["macro"]
    assert ("E", "UP", "CALL") in got and not any(g[:2] == ("E", "DN") for g in got), got
    assert ("F", "UP", "CALL") in got and not any(g[:2] == ("F", "DN") for g in got), got
    for t in out["new_entries"]:
        assert 14 <= t["dte_at_entry"] <= 30 and 0.4 <= abs(t["delta_at_entry"]) <= 0.6, t
    n_open = len(out["open_positions"])

    # Second run: option prices jump -> calls hit target at the bid; no duplicate entries.
    now2 = now + dt.timedelta(hours=5)
    out2 = ob.run(now=now2, chains={"UP": chain(sup, today, bump=3.0), "DN": chain(sdn, today, bump=-5.0)},
                  histories={"UP": up, "DN": dn}, macro=macro_risk_on())
    reasons = {t["exit_reason"] for t in out2["exits"]}
    assert "target" in reasons or "stop" in reasons, reasons
    assert not any(e["setup"] == x["setup"] and e["ticker"] == x["ticker"]
                   for e in out2["new_entries"] for x in out2["exits"]), "re-entered same day"
    board = {r["setup"][0]: r for r in out2["scoreboard"]}
    assert board["A"]["closed"] >= 1, board

    # Weekend run does nothing.
    out3 = ob.run(now=dt.datetime(2027, 1, 9, 15, 30, tzinfo=dt.timezone.utc),
                  chains={"UP": chain(sup, today), "DN": chain(sdn, today)}, histories={"UP": up, "DN": dn},
                  macro=macro_risk_on())
    assert not out3["market_open"] and not out3["new_entries"] and not out3["exits"]
    print(f"offline test OK: {n_open} opened, {len(out2['exits'])} closed ({sorted(reasons)})")


if __name__ == "__main__":
    main()
