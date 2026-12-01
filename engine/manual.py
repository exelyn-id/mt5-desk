"""Place one discretionary order with explicit levels.

Env: SYMBOL, SIDE (BUY/SELL), SL, TP, optional VOLUME, optional RISK (0-1).
Validates the level geometry, sizes from risk when VOLUME is empty, retries the
three filling modes, and records the R distance for the exit manager.
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import MetaTrader5 as mt5

import events
import guard
import method

MAGIC = 20261127
HERE = os.path.dirname(os.path.abspath(__file__))
META = os.environ.get("META_PATH") or os.path.join(HERE, "..", "state", "positions.json")


def _load(p):
    try:
        with open(p) as f:
            return json.load(f)
    except Exception:
        return {}


def main():
    sym = os.environ.get("SYMBOL", "").strip()
    side = os.environ.get("SIDE", "BUY").strip().upper()
    sl = float(os.environ.get("SL") or 0)
    tp = float(os.environ.get("TP") or 0)
    vol_in = (os.environ.get("VOLUME") or "").strip()
    risk_frac = float(os.environ.get("RISK") or 0.05)

    if not sym or side not in ("BUY", "SELL") or sl <= 0 or tp <= 0:
        return {"stage": "bad input", "symbol": sym, "side": side, "sl": sl, "tp": tp}

    if not mt5.initialize():
        return {"stage": "init failed", "last_error": mt5.last_error()}
    mt5.symbol_select(sym, True)
    time.sleep(0.6)
    si, tk, acct = mt5.symbol_info(sym), mt5.symbol_info_tick(sym), mt5.account_info()
    if not si or not tk or not acct:
        return {"stage": "symbol/account unavailable", "symbol": sym}

    price = tk.ask if side == "BUY" else tk.bid
    d = si.digits
    out = {"stage": "pre", "symbol": sym, "side": side, "price": price,
           "sl": sl, "tp": tp, "equity": acct.equity, "digits": d,
           "spread_points": si.spread}

    if side == "BUY" and not (sl < price < tp):
        out["stage"] = "invalid levels: need SL < price < TP"
        return out
    if side == "SELL" and not (tp < price < sl):
        out["stage"] = "invalid levels: need TP < price < SL"
        return out

    # never stack a second exposure on the same symbol
    for p in (mt5.positions_get() or []):
        if p.symbol == sym:
            out["stage"] = "already have a position on this symbol"
            out["existing"] = {"ticket": p.ticket, "volume": p.volume, "profit": p.profit}
            return out

    cur = method.currencies(sym)
    ev_blocked, ev_why, _ = events.blackout(cur)
    out["events"] = {"currencies": cur, "blocked": ev_blocked, "reason": ev_why}
    if ev_blocked:
        out["stage"] = "blocked: " + ev_why
        return out

    ok, why, gstats = guard.check(mt5, sym, side, extra_risk=acct.equity * risk_frac)
    out["daily"] = gstats
    if not ok:
        out["stage"] = "blocked: " + why
        return out

    per_unit = si.trade_tick_value / si.trade_tick_size if si.trade_tick_size else None
    dist = abs(price - sl)
    risk_usd = acct.equity * risk_frac
    if vol_in:
        vol = float(vol_in)
    elif per_unit:
        step = si.volume_step or 0.01
        vol = round(risk_usd / (dist * per_unit) / step) * step
    else:
        out["stage"] = "cannot size: no tick value"
        return out
    vol = round(min(max(vol, si.volume_min), si.volume_max), 2)
    out["volume"] = vol
    out["risk_usd_planned"] = round(dist * per_unit * vol, 2) if per_unit else None
    out["stop_distance"] = round(dist, 5)

    base = {
        "action": mt5.TRADE_ACTION_DEAL, "symbol": sym, "volume": vol,
        "type": mt5.ORDER_TYPE_BUY if side == "BUY" else mt5.ORDER_TYPE_SELL,
        "price": float(price), "sl": round(sl, d), "tp": round(tp, d),
        "deviation": 40, "magic": MAGIC, "comment": "hermes-disc",
        "type_time": mt5.ORDER_TIME_GTC,
    }
    tried = []
    res = None
    for filling in (mt5.ORDER_FILLING_IOC, mt5.ORDER_FILLING_FOK, mt5.ORDER_FILLING_RETURN):
        req = dict(base, type_filling=filling)
        r = mt5.order_send(req)
        tried.append({"filling": filling, "retcode": getattr(r, "retcode", None),
                      "comment": getattr(r, "comment", None)})
        if r is not None and r.retcode == mt5.TRADE_RETCODE_DONE:
            res = r
            out["request"] = req
            break
    out["attempts"] = tried

    if res is None:
        out["stage"] = "order rejected"
        out["last_error"] = mt5.last_error()
        return out

    out["stage"] = "filled"
    out["result"] = {"retcode": res.retcode, "order": res.order, "deal": res.deal,
                     "price": res.price, "volume": res.volume, "comment": res.comment}

    meta = _load(META)
    rec = {"symbol": sym, "side": side, "entry": res.price, "r_distance": dist,
           "opened_at": time.time(), "sl0": sl, "tp0": tp, "source": "discretionary"}
    for k in (res.order, res.deal):
        if k:
            meta[str(k)] = rec
    try:
        os.makedirs(os.path.dirname(META) or ".", exist_ok=True)
        with open(META, "w") as f:
            json.dump(meta, f, indent=2)
        out["meta_recorded"] = True
    except Exception as e:
        out["meta_recorded"] = str(e)

    time.sleep(1.5)
    for p in (mt5.positions_get() or []):
        if p.symbol == sym:
            out["position"] = {"ticket": p.ticket, "type": p.type, "volume": p.volume,
                               "price_open": p.price_open, "sl": p.sl, "tp": p.tp,
                               "price_current": p.price_current, "profit": p.profit}
    mt5.shutdown()
    return out


if __name__ == "__main__":
    print(json.dumps(main(), indent=1, default=str))