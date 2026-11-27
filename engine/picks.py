"""Explain the symbol filter, then detail the realistic candidates.

Pass 1 is cheap (symbol_info only) and produces a histogram of WHY symbols are
rejected - a tight filter that says "12 tradeable" is worthless unless you can
show the account really is that limited.
Pass 2 pulls levels and recent bars for symbols that survive.
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import MetaTrader5 as mt5
import ta

TOP = [s.strip() for s in os.environ.get("SYMBOLS", "").split(",") if s.strip()]
MODE_NAMES = {0: "disabled", 1: "long_only", 2: "short_only", 3: "close_only", 4: "full"}


def bars(sym, tf, n):
    r = mt5.copy_rates_from_pos(sym, tf, 0, n)
    if r is None:
        return []
    return [{"open": x["open"], "high": x["high"], "low": x["low"], "close": x["close"],
             "vol": int(x["tick_volume"])} for x in r]


def r5(x):
    return round(x, 5) if isinstance(x, float) else x


def main():
    if not mt5.initialize():
        return {"stage": "init failed"}
    acct = mt5.account_info()
    syms = mt5.symbols_get() or []
    modes, reasons, full_modes = {}, {}, []
    for s in syms:
        m = MODE_NAMES.get(s.trade_mode, str(s.trade_mode))
        modes[m] = modes.get(m, 0) + 1
        if s.trade_mode != mt5.SYMBOL_TRADE_MODE_FULL:
            reasons["trade_mode_" + m] = reasons.get("trade_mode_" + m, 0) + 1
            continue
        full_modes.append(s.name)
    # bar availability for the tradeable set
    rows = []
    nomarket = 0
    for name in full_modes:
        if not mt5.symbol_select(name, True):
            reasons["not_selectable"] = reasons.get("not_selectable", 0) + 1
            continue
        tk = mt5.symbol_info_tick(name)
        if not tk or tk.bid <= 0:
            reasons["no_quote"] = reasons.get("no_quote", 0) + 1
            continue
        b15 = bars(name, mt5.TIMEFRAME_M15, 200)
        if len(b15) < 60:
            reasons["m15_bars<=60"] = reasons.get("m15_bars<=60", 0) + 1
            nomarket += 1
            continue
        si = mt5.symbol_info(name)
        v15 = ta.analyse(b15)
        if not v15 or not v15["atr"]:
            reasons["no_atr"] = reasons.get("no_atr", 0) + 1
            continue
        rows.append({"symbol": name, "atr_m15": r5(v15["atr"]),
                     "spread_pts": si.spread, "cost_atr": round((tk.ask - tk.bid) / v15["atr"], 3),
                     "m15": round(v15["score"], 2), "trade_mode": MODE_NAMES.get(si.trade_mode, si.trade_mode)})
    rows.sort(key=lambda r: r["cost_atr"])
    detail = []
    for name in TOP:
        if not mt5.symbol_select(name, True):
            detail.append({"symbol": name, "error": "not selectable"})
            continue
        time.sleep(0.25)
        si, tk = mt5.symbol_info(name), mt5.symbol_info_tick(name)
        if not si or not tk:
            detail.append({"symbol": name, "error": "no info"})
            continue
        b15 = bars(name, mt5.TIMEFRAME_M15, 200)
        v15 = ta.analyse(b15)
        b1 = ta.analyse(bars(name, mt5.TIMEFRAME_H1, 250))
        if not v15:
            detail.append({"symbol": name, "error": "no bars"})
            continue
        px = (tk.bid + tk.ask) / 2
        detail.append({
            "symbol": name, "bid": tk.bid, "ask": tk.ask, "digits": si.digits,
            "spread_pts": si.spread, "spread_price": r5(tk.ask - tk.bid),
            "cost_atr": round((tk.ask - tk.bid) / v15["atr"], 3),
            "atr_m15": r5(v15["atr"]), "atr_h1": r5(b1["atr"]) if b1 else None,
            "m15": round(v15["score"], 2), "h1": round(b1["score"], 2) if b1 else None,
            "rsi_m15": round(v15["rsi"], 1) if v15["rsi"] else None,
            "ema20": r5(v15["ema20"]), "ema50": r5(v15["ema50"]),
            "h1_ema20": r5(b1["ema20"]) if b1 else None,
            "dc_m15": {k: r5(x) for k, x in (v15["dc"] or {}).items()},
            "dc_h1": {k: r5(x) for k, x in ((b1 or {}).get("dc") or {}).items()} if b1 else None,
            "bb_m15": {k: r5(x) for k, x in (v15["bb"] or {}).items()} if v15["bb"] else None,
            "last12_m15": [{k: r5(x) for k, x in b.items()} for b in b15[-12:]],
            "tick_value": si.trade_tick_value, "tick_size": si.trade_tick_size,
            "vol_min": si.volume_min, "vol_step": si.volume_step,
        })
    mt5.shutdown()
    return {"stage": "ok", "equity": acct.equity if acct else None, "balance": acct.balance if acct else None,
            "universe": len(syms), "modes": modes, "reasons": reasons,
            "tradeable_count": len(full_modes), "with_data": len(rows),
            "cheapest": rows[:25], "detail": detail}


if __name__ == "__main__":
    print(json.dumps(main(), indent=1, default=str))