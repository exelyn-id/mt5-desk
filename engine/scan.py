"""Screen the whole Exness symbol universe and rank what is actually tradable.

Filters, in order: tradeable mode, has a live quote, enough bars, and a cost
budget expressed in ATR (spread must be a small fraction of the M15 ATR - a
great-looking chart with a 3%-of-price spread is not a setup, it is a donation).
Times itself and stops scoring once the budget is spent, so the run cannot hang.
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import MetaTrader5 as mt5
import ta

MAX_COST = float(os.environ.get("MAX_SPREAD_ATR", "0.35"))
TOPN = int(os.environ.get("TOPN", "16"))
BUDGET = float(os.environ.get("SCAN_BUDGET_S", "200"))
MIN_BARS = 60


def bars(sym, tf, n):
    r = mt5.copy_rates_from_pos(sym, tf, 0, n)
    if r is None:
        return []
    return [{"open": x["open"], "high": x["high"], "low": x["low"], "close": x["close"]}
            for x in r]


def r5(x):
    return round(x, 5) if isinstance(x, float) else x


def score(name):
    if not mt5.symbol_select(name, True):
        return None
    si, tk = mt5.symbol_info(name), mt5.symbol_info_tick(name)
    if not si or not tk or tk.bid <= 0 or tk.ask <= 0:
        return None
    if si.trade_mode != mt5.SYMBOL_TRADE_MODE_FULL:
        return None
    b15 = bars(name, mt5.TIMEFRAME_M15, 200)
    if len(b15) < MIN_BARS:
        return None
    b1 = bars(name, mt5.TIMEFRAME_H1, 250)
    if len(b1) < MIN_BARS:
        return None
    v15, v1 = ta.analyse(b15), ta.analyse(b1)
    if not v15 or not v1 or not v15["atr"]:
        return None
    sp = tk.ask - tk.bid
    cost = sp / v15["atr"]
    if cost > MAX_COST:
        return None
    b5 = bars(name, mt5.TIMEFRAME_M5, 150)
    v5 = ta.analyse(b5) if len(b5) >= MIN_BARS else None
    px = (tk.bid + tk.ask) / 2
    dc = v15["dc"]
    return {
        "symbol": name, "bid": tk.bid, "spread_pts": si.spread,
        "cost_atr": round(cost, 3), "atr_m15": r5(v15["atr"]), "atr_h1": r5(v1["atr"]),
        "m15": round(v15["score"], 2), "h1": round(v1["score"], 2),
        "m5": round(v5["score"], 2) if v5 else None,
        "rsi_m15": round(v15["rsi"], 1) if v15["rsi"] else None,
        "ema20": r5(v15["ema20"]), "ema50": r5(v15["ema50"]),
        "stack": ("up" if (v15["ema20"] and v15["ema50"] and v15["ema20"] > v15["ema50"]) else "down"),
        "dist_ema20_atr": round(v15["dist_ema20_atr"], 2) if v15["dist_ema20_atr"] is not None else None,
        "range_pos": round((px - dc["low"]) / (dc["high"] - dc["low"]), 2) if dc and dc["high"] > dc["low"] else None,
        "dc": {k: r5(x) for k, x in dc.items()} if dc else None,
        "h1_ema20": r5(v1["ema20"]),
        "above_h1_ema20": bool(v1["ema20"] and px > v1["ema20"]),
        "tick_value": si.trade_tick_value, "tick_size": si.trade_tick_size,
        "vol_min": si.volume_min, "vol_step": si.volume_step,
    }


def main():
    if not mt5.initialize():
        return {"stage": "init failed", "last_error": mt5.last_error()}
    acct = mt5.account_info()
    allsyms = mt5.symbols_get()
    # cheapest spreads first: a decent liquidity proxy, and it puts the
    # instruments we could actually trade at the front of the budget
    allsyms = sorted([s for s in allsyms if s.spread and s.spread > 0], key=lambda s: s.spread)
    t0 = time.time()
    rows, skipped = [], 0
    for s in allsyms:
        if time.time() - t0 > BUDGET:
            break
        try:
            r = score(s.name)
        except Exception:
            r = None
        if r:
            rows.append(r)
        else:
            skipped += 1
    ranked = []
    for r in rows:
        if r["m15"] is None or r["h1"] is None:
            continue
        agree = 1 if r["m15"] * r["h1"] > 0 else 0
        m5 = r["m5"] if r["m5"] is not None else 0.0
        strength = (abs(r["m15"]) + abs(r["h1"]) + abs(m5)) / 3.0
        r["agreed"] = bool(agree)
        r["strength"] = round(strength, 3)
        r["rank_score"] = round(agree * strength * (1.0 - 0.5 * min(r["cost_atr"], MAX_COST) / MAX_COST), 3)
        ranked.append(r)
    ranked.sort(key=lambda r: (r["rank_score"], r["strength"]), reverse=True)
    mt5.shutdown()
    return {"stage": "ok", "equity": acct.equity if acct else None,
            "universe": len(allsyms), "scored": len(rows), "skipped": skipped,
            "elapsed_s": round(time.time() - t0, 1), "top": ranked[:TOPN],
            "agreed_total": sum(1 for r in ranked if r["agreed"])}


if __name__ == "__main__":
    print(json.dumps(main(), indent=1, default=str))