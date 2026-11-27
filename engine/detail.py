"""Detail read for a short list: recent M15 bars, levels, true cost in ATR terms."""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import MetaTrader5 as mt5
import ta

SYMS = [s.strip() for s in os.environ.get("SYMBOLS", "").split(",") if s.strip()] or \
       ["GBPUSDm", "USTECm", "XAGUSDm", "EURUSDm", "XAUUSDm"]


def bars(sym, tf, n):
    r = mt5.copy_rates_from_pos(sym, tf, 0, n)
    if r is None:
        return []
    return [{"open": x["open"], "high": x["high"], "low": x["low"], "close": x["close"],
             "v": int(x["tick_volume"])} for x in r]


def r6(x):
    return round(x, 6) if isinstance(x, float) else x


def main():
    if not mt5.initialize():
        return {"stage": "init failed"}
    acct = mt5.account_info()
    rows = []
    for s in SYMS:
        if not mt5.symbol_select(s, True):
            rows.append({"symbol": s, "error": "not selectable"})
            continue
        time.sleep(0.3)
        si, tk = mt5.symbol_info(s), mt5.symbol_info_tick(s)
        if not si or not tk or tk.bid <= 0:
            rows.append({"symbol": s, "error": "no quote"})
            continue
        b15, b5, b1 = bars(s, mt5.TIMEFRAME_M15, 180), bars(s, mt5.TIMEFRAME_M5, 120), bars(s, mt5.TIMEFRAME_H1, 240)
        v15, v5, v1 = ta.analyse(b15), ta.analyse(b5), ta.analyse(b1)
        if not (v15 and v1):
            rows.append({"symbol": s, "error": "not enough bars"})
            continue
        sp = tk.ask - tk.bid
        rows.append({
            "symbol": s, "bid": tk.bid, "ask": tk.ask, "digits": si.digits,
            "spread_pts": si.spread, "spread_price": r6(sp),
            "spread_pct_of_atr": round(sp / v15["atr"], 3) if v15["atr"] else None,
            "atr_m15": r6(v15["atr"]), "atr_h1": r6(v1["atr"]),
            "ema20_m15": r6(v15["ema20"]), "ema50_m15": r6(v15["ema50"]),
            "ema200_m15": r6(v15["ema200"]) if v15["ema200"] else None,
            "ema20_h1": r6(v1["ema20"]),
            "rsi_m15": round(v15["rsi"], 1) if v15["rsi"] else None,
            "macd_hist_m15": r6(v15["macd"]["hist"]) if v15["macd"] else None,
            "score": {"m15": round(v15["score"], 2), "h1": round(v1["score"], 2),
                      "m5": round(v5["score"], 2) if v5 else None},
            "dc20": {k: r6(x) for k, x in v15["dc"].items()} if v15["dc"] else None,
            "bb": {k: r6(x) for k, x in v15["bb"].items()} if v15["bb"] else None,
            "last16_m15": [{k: r6(x) for k, x in b.items()} for b in b15[-16:]],
            "tick_value": si.trade_tick_value, "tick_size": si.trade_tick_size,
            "volume_min": si.volume_min, "volume_step": si.volume_step,
        })
    mt5.shutdown()
    return {"stage": "ok", "equity": acct.equity if acct else None,
            "balance": acct.balance if acct else None, "rows": rows}


if __name__ == "__main__":
    print(json.dumps(main(), indent=1, default=str))