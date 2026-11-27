"""One-shot market read: M15 structure for every candidate, with H1/M5 context.

Prints JSON only. No orders, no state - this is the analysis input a human (or
the assistant) reads before deciding.
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import MetaTrader5 as mt5
import ta

CANDIDATES = [
    "BTCUSDm", "ETHUSDm", "SOLUSDm", "XRPUSDm",
    "XAUUSDm", "XAGUSDm", "USOILm", "UKOILm", "XNGUSDm",
    "US500m", "USTECm", "GER40m", "JP225m",
    "EURUSDm", "GBPUSDm", "USDJPYm", "AUDUSDm", "USDCADm", "USDCHFm",
]


def bars(sym, tf, n):
    r = mt5.copy_rates_from_pos(sym, tf, 0, n)
    if r is None:
        return []
    return [{"open": x["open"], "high": x["high"], "low": x["low"],
             "close": x["close"], "tick_volume": x["tick_volume"]} for x in r]


def swing(b, lookback=60, k=3):
    hs = sorted((x["high"] for x in b[-lookback:]), reverse=True)[:k]
    ls = sorted(x["low"] for x in b[-lookback:])[:k]
    return {"res": [round(v, 6) for v in hs], "sup": [round(v, 6) for v in ls]}


def one(name):
    if not mt5.symbol_select(name, True):
        return None
    time.sleep(0.25)
    si = mt5.symbol_info(name)
    tk = mt5.symbol_info_tick(name)
    if not si or not tk or tk.bid <= 0 or tk.ask <= 0:
        return None
    b15, b5, b1 = bars(name, mt5.TIMEFRAME_M15, 240), bars(name, mt5.TIMEFRAME_M5, 200), bars(name, mt5.TIMEFRAME_H1, 300)
    v15, v5, v1 = ta.analyse(b15), ta.analyse(b5), ta.analyse(b1)
    if not v15 or not v1 or not v5:
        return None
    px = (tk.bid + tk.ask) / 2
    spread_cost = (tk.ask - tk.bid) / v15["atr"] if v15["atr"] else None
    dc = v15["dc"]
    rng_pos = (px - dc["low"]) / (dc["high"] - dc["low"]) if dc and dc["high"] > dc["low"] else None
    # volume that risks 5% of equity with a stop at 1.5 x ATR(M15) and 1.5 x ATR(H1)
    acct = mt5.account_info()
    out = {
        "symbol": name, "bid": tk.bid, "ask": tk.ask, "digits": si.digits,
        "spread_pts": si.spread, "spread_atr_frac": round(spread_cost, 3) if spread_cost else None,
        "m15": {"score": round(v15["score"], 2), "atr": round(v15["atr"], 6),
                "rsi": round(v15["rsi"], 1) if v15["rsi"] else None,
                "ema20": round(v15["ema20"], 6), "ema50": round(v15["ema50"], 6),
                "ema200": round(v15["ema200"], 6) if v15["ema200"] else None,
                "macd_hist": round(v15["macd"]["hist"], 6) if v15["macd"] else None,
                "dist_ema20_atr": round(v15["dist_ema20_atr"], 2) if v15["dist_ema20_atr"] else None,
                "bb_pos": (round((px - v15["bb"]["dn"]) / (v15["bb"]["up"] - v15["bb"]["dn"]), 2)
                           if v15["bb"] and v15["bb"]["up"] > v15["bb"]["dn"] else None),
                "range_pos": round(rng_pos, 2) if rng_pos is not None else None},
        "h1": {"score": round(v1["score"], 2), "atr": round(v1["atr"], 6),
               "rsi": round(v1["rsi"], 1) if v1["rsi"] else None},
        "m5": {"score": round(v5["score"], 2), "rsi": round(v5["rsi"], 1) if v5["rsi"] else None},
        "levels": swing(b15),
        "size": {
            "equity": acct.equity if acct else None,
            "risk_5pct": round(acct.equity * 0.05, 2) if acct else None,
            "vol_1p5atr_m15": None, "vol_1p5atr_h1": None,
        },
    }
    for key, atr_v in (("vol_1p5atr_m15", v15["atr"]), ("vol_1p5atr_h1", v1["atr"])):
        if si.trade_tick_value and si.trade_tick_size and atr_v:
            ticks = (1.5 * atr_v) / si.trade_tick_size
            per_lot = ticks * si.trade_tick_value
            if per_lot > 0 and acct:
                vol = round((acct.equity * 0.05) / per_lot / (si.volume_step or 0.01)) * (si.volume_step or 0.01)
                out["size"][key] = round(min(max(vol, si.volume_min), si.volume_max), 2)
    return out


def main():
    if not mt5.initialize():
        return {"stage": "init failed", "last_error": mt5.last_error()}
    rows = []
    for n in CANDIDATES:
        try:
            r = one(n)
            if r:
                rows.append(r)
        except Exception as e:
            rows.append({"symbol": n, "error": str(e)[:120]})
    rows.sort(key=lambda r: abs(r.get("m15", {}).get("score", 0)), reverse=True)
    mt5.shutdown()
    return {"stage": "ok", "count": len(rows), "rows": rows}


if __name__ == "__main__":
    print(json.dumps(main(), indent=2, default=str))