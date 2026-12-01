"""Screen the Exness symbol universe and rank what is actually tradable.

Two problems this solves: the terminal's symbol database is often not synced, so
symbols_get() returns a handful of names rather than the whole universe; and a
chart that looks perfect is worthless if the spread eats the move. So the scan
enumerates by several methods, falls back to an explicit name list, and rejects
anything whose spread exceeds MAX_SPREAD_ATR of the M15 ATR.
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import MetaTrader5 as mt5
import ta

MAX_COST = float(os.environ.get("MAX_SPREAD_ATR", "0.35"))
TOPN = int(os.environ.get("TOPN", "18"))
BUDGET = float(os.environ.get("SCAN_BUDGET_S", "300"))
SUBSCRIBE_WAIT = float(os.environ.get("SUBSCRIBE_WAIT_S", "6"))
MIN_BARS = 60

FALLBACK = """EURUSDm GBPUSDm USDJPYm USDCHFm USDCADm AUDUSDm NZDUSDm
EURGBPm EURJPYm EURCHFm EURCADm EURAUDm EURNZDm
GBPJPYm GBPCHFm GBPCADm GBPAUDm GBPNZDm
AUDJPYm AUDCHFm AUDCADm AUDNZDm NZDJPYm NZDCHFm NZDCADm CADJPYm CADCHFm CHFJPYm
USDSEKm USDNOKm USDDKKm USDPLNm USDHUFm USDCZRm USDZARm USDTRYm USDMXNm
USDSGDm USDHKDm USDCNHm USDTHBm USDILS m
XAUUSDm XAGUSDm XPTUSDm XPDUSDm
USOILm UKOILm XNGUSDm
US500m USTECm US30m US2000m UK100m GER40m DE30m DE40m FRA40m ES35m IT40m
SWI20m JP225m AUS200m HK50m CHINA50m NETH25m
BTCUSDm ETHUSDm SOLUSDm XRPUSDm LTCUSDm BCHUSDm ADAUSDm DOGUSDm DOTUSDm
AVAXUSDm LINKUSDm BNBUSDm TRXUSDm XLMUSDm
AAPLm MSFTm TSLAm NVDAm AMZNm GOOGLm METAm NFLXm AMDm INTCm""".split()


def bars(sym, tf, n):
    r = mt5.copy_rates_from_pos(sym, tf, 0, n)
    if r is None:
        return []
    return [{"open": x["open"], "high": x["high"], "low": x["low"], "close": x["close"]}
            for x in r]


def r5(x):
    return round(x, 5) if isinstance(x, float) else x


def enumerate_symbols():
    """Try every enumeration route the API offers and keep the largest result."""
    found, how = [], {}
    for label, fn in (("symbols_get()", lambda: mt5.symbols_get()),
                      ("symbols_get('*')", lambda: mt5.symbols_get("*")),
                      ("symbols_get(group='*')", lambda: mt5.symbols_get(group="*"))):
        try:
            r = fn() or []
        except Exception as e:
            how[label] = "error: %s" % str(e)[:60]
            continue
        how[label] = len(r)
        if len(r) > len(found):
            found = list(r)
    names = [s.name for s in found]
    if len(names) < 80:
        for n in FALLBACK:
            if n not in names:
                names.append(n)
        how["fallback_used"] = True
    how["symbols_total"] = mt5.symbols_total()
    return names, how


def score(name):
    if not mt5.symbol_select(name, True):
        return None
    si, tk = mt5.symbol_info(name), mt5.symbol_info_tick(name)
    if not si or not tk or tk.bid <= 0 or tk.ask <= 0:
        return None
    if si.trade_mode != mt5.SYMBOL_TRADE_MODE_FULL:
        return None
    b15 = bars(name, mt5.TIMEFRAME_M15, 200)
    b1 = bars(name, mt5.TIMEFRAME_H1, 250)
    if len(b15) < MIN_BARS or len(b1) < MIN_BARS:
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
    v1dc = v1["dc"]
    return {
        "symbol": name, "bid": tk.bid, "spread_pts": si.spread,
        "cost_atr": round(cost, 3), "atr_m15": r5(v15["atr"]), "atr_h1": r5(v1["atr"]),
        "m15": round(v15["score"], 2), "h1": round(v1["score"], 2),
        "m5": round(v5["score"], 2) if v5 else None,
        "rsi_m15": round(v15["rsi"], 1) if v15["rsi"] else None,
        "ema20": r5(v15["ema20"]), "ema50": r5(v15["ema50"]),
        "dist_ema20_atr": round(v15["dist_ema20_atr"], 2) if v15["dist_ema20_atr"] is not None else None,
        "range_pos": round((px - dc["low"]) / (dc["high"] - dc["low"]), 2) if dc and dc["high"] > dc["low"] else None,
        "h1_range_pos": round((px - v1dc["low"]) / (v1dc["high"] - v1dc["low"]), 2) if v1dc and v1dc["high"] > v1dc["low"] else None,
        "dc_m15": {k: r5(x) for k, x in dc.items()} if dc else None,
        "h1_ema20": r5(v1["ema20"]),
        "above_h1_ema20": bool(v1["ema20"] and px > v1["ema20"]),
        "tick_value": si.trade_tick_value, "tick_size": si.trade_tick_size,
        "vol_min": si.volume_min, "vol_step": si.volume_step,
    }


def main():
    if not mt5.initialize():
        return {"stage": "init failed", "last_error": mt5.last_error()}
    acct = mt5.account_info()
    names, how = enumerate_symbols()

    # Subscribe everything first, then wait once. Asking for a tick immediately
    # after symbol_select returns empty and silently drops the symbol - that is
    # what made the 88 share CFDs look unavailable for two days.
    subs = 0
    for n in names:
        try:
            if mt5.symbol_select(n, True):
                subs += 1
        except Exception:
            pass
    time.sleep(SUBSCRIBE_WAIT)
    how["subscribed"] = subs
    how["subscribe_wait_s"] = SUBSCRIBE_WAIT

    t0 = time.time()
    rows, skipped, scored_names = [], 0, []
    for n in names:
        if time.time() - t0 > BUDGET:
            break
        try:
            r = score(n)
        except Exception:
            r = None
        if r:
            rows.append(r)
            scored_names.append(n)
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
            "enumeration": how, "candidates": len(names),
            "scored": len(rows), "skipped": skipped, "elapsed_s": round(time.time() - t0, 1),
            "tradeable": scored_names[:60], "top": ranked[:TOPN],
            "agreed_total": sum(1 for r in ranked if r["agreed"])}


if __name__ == "__main__":
    print(json.dumps(main(), indent=1, default=str))