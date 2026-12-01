"""Place a pending order at a level, so latency cannot steal the price.

A market order sent from a cloud runner fills minutes later at whatever price
the market reached meanwhile. A pending order sits on the server: it triggers
the instant price touches the level, and if the level is never reached nothing
happens at all. For entries defined in price space this is the correct tool.

Env: SYMBOL, SIDE (BUY/SELL), TRIGGER, SL, TP, EXPIRY_MIN (default 180),
     optional VOLUME, optional KIND (auto|stop|limit), optional RISK.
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
    side = os.environ.get("SIDE", "").strip().upper()
    trig = float(os.environ.get("TRIGGER") or 0)
    sl = float(os.environ.get("SL") or 0)
    tp = float(os.environ.get("TP") or 0)
    kind = (os.environ.get("KIND") or "auto").strip().lower()
    exp_min = int(os.environ.get("EXPIRY_MIN") or 180)
    vol_in = (os.environ.get("VOLUME") or "").strip()
    risk = float(os.environ.get("RISK") or 0.05)

    if not sym or side not in ("BUY", "SELL") or min(trig, sl, tp) <= 0:
        return {"stage": "bad input", "symbol": sym, "side": side,
                "trigger": trig, "sl": sl, "tp": tp}

    if not mt5.initialize():
        return {"stage": "init failed", "last_error": mt5.last_error()}
    mt5.symbol_select(sym, True)
    time.sleep(0.6)
    si, tk, acct = mt5.symbol_info(sym), mt5.symbol_info_tick(sym), mt5.account_info()
    if not si or not tk or not acct:
        return {"stage": "symbol unavailable", "symbol": sym}
    d = si.digits
    out = {"stage": "pre", "symbol": sym, "side": side, "trigger": trig,
           "sl": sl, "tp": tp, "bid": tk.bid, "ask": tk.ask, "equity": acct.equity}

    # geometry before anything else
    if side == "BUY":
        if not (sl < trig < tp):
            out["stage"] = "invalid: need SL < trigger < TP for a buy"
            return out
        otype = (mt5.ORDER_TYPE_BUY_STOP if trig > tk.ask else mt5.ORDER_TYPE_BUY_LIMIT)
    else:
        if not (tp < trig < sl):
            out["stage"] = "invalid: need TP < trigger < SL for a sell"
            return out
        otype = (mt5.ORDER_TYPE_SELL_STOP if trig < tk.bid else mt5.ORDER_TYPE_SELL_LIMIT)
    if kind == "stop":
        otype = mt5.ORDER_TYPE_BUY_STOP if side == "BUY" else mt5.ORDER_TYPE_SELL_STOP
    elif kind == "limit":
        otype = mt5.ORDER_TYPE_BUY_LIMIT if side == "BUY" else mt5.ORDER_TYPE_SELL_LIMIT
    out["order_type"] = {mt5.ORDER_TYPE_BUY_STOP: "buy_stop", mt5.ORDER_TYPE_SELL_STOP: "sell_stop",
                         mt5.ORDER_TYPE_BUY_LIMIT: "buy_limit",
                         mt5.ORDER_TYPE_SELL_LIMIT: "sell_limit"}[otype]
    atr_bars = mt5.copy_rates_from_pos(sym, mt5.TIMEFRAME_M15, 0, 60)
    if atr_bars is not None and len(atr_bars) > 20:
        trs = [max(atr_bars[i]["high"] - atr_bars[i]["low"],
                   abs(atr_bars[i]["high"] - atr_bars[i - 1]["close"]),
                   abs(atr_bars[i]["low"] - atr_bars[i - 1]["close"]))
               for i in range(1, len(atr_bars))]
        atr = sum(trs[-14:]) / 14
        out["atr_m15"] = round(atr, 6)
        out["stop_in_atr"] = round(abs(trig - sl) / atr, 2) if atr else None

    _bars = [{"open": r["open"], "high": r["high"], "low": r["low"], "close": r["close"]}
             for r in atr_bars] if atr_bars is not None and len(atr_bars) > 20 else []
    _atr = out.get("atr_m15")
    _touches = method.touches(_bars, trig, side, atr=_atr) if _bars else None
    out["touches"] = _touches
    if _touches is not None and _touches >= method.REJECT_TOUCHES:
        out["stage"] = "blocked: level already tested %d times (v2 R1)" % _touches
        return out

    cur = method.currencies(sym)
    ev_blocked, ev_why, _ = events.blackout(cur)
    out["events"] = {"currencies": cur, "blocked": ev_blocked, "reason": ev_why}
    if ev_blocked:
        out["stage"] = "blocked: " + ev_why
        return out

    ok, why, gstats = guard.check(mt5, sym, side, extra_risk=acct.equity * risk)
    out["daily"] = gstats
    if not ok:
        out["stage"] = "blocked: " + why
        return out

    per_unit = si.trade_tick_value / si.trade_tick_size if si.trade_tick_size else None
    dist = abs(trig - sl)
    if vol_in:
        vol = float(vol_in)
    elif per_unit:
        step = si.volume_step or 0.01
        vol = round((acct.equity * risk) / (dist * per_unit) / step) * step
    else:
        out["stage"] = "cannot size: no tick value"
        return out
    vol = round(min(max(vol, si.volume_min), si.volume_max), 2)
    out["volume"] = vol
    out["risk_usd_planned"] = round(dist * per_unit * vol, 2) if per_unit else None

    req = {
        "action": mt5.TRADE_ACTION_PENDING, "symbol": sym, "volume": vol,
        "type": otype, "price": float(round(trig, d)),
        "sl": float(round(sl, d)), "tp": float(round(tp, d)),
        "deviation": 40, "magic": MAGIC, "comment": "hermes-pend",
        "type_time": mt5.ORDER_TIME_SPECIFIED,
        "expiration": int(time.time() + exp_min * 60),
    }
    res, tries = None, []
    for filling in (mt5.ORDER_FILLING_RETURN, mt5.ORDER_FILLING_IOC, mt5.ORDER_FILLING_FOK):
        r = mt5.order_send(dict(req, type_filling=filling))
        tries.append({"filling": filling, "retcode": getattr(r, "retcode", None),
                      "comment": getattr(r, "comment", None)})
        if r is not None and r.retcode == mt5.TRADE_RETCODE_DONE:
            res = r
            break
    out["attempts"] = tries
    if res is None:
        out["stage"] = "pending rejected"
        out["last_error"] = mt5.last_error()
        return out

    out["stage"] = "pending placed"
    out["result"] = {"retcode": res.retcode, "order": res.order, "comment": res.comment}
    out["expires_in_min"] = exp_min

    meta = _load(META)
    meta[str(res.order)] = {"symbol": sym, "side": side, "entry": float(round(trig, d)),
                            "r_distance": dist, "opened_at": time.time(),
                            "sl0": sl, "tp0": tp, "source": "pending",
                            "pending_order": res.order, "max_r": 0.0,
                            "method": {"rule_version": method.RULE_VERSION,
                                       "touches": _touches,
                                       "factor": method.factor_of(sym, side)}}
    try:
        os.makedirs(os.path.dirname(META) or ".", exist_ok=True)
        with open(META, "w") as f:
            json.dump(meta, f, indent=2)
        out["meta_recorded"] = True
    except Exception as e:
        out["meta_recorded"] = str(e)

    for o in (mt5.orders_get() or []):
        if o.ticket == res.order:
            out["order"] = {"ticket": o.ticket, "type": o.type, "price_open": o.price_open,
                            "sl": o.sl, "tp": o.tp, "volume": o.volume_current,
                            "state": o.state}
    mt5.shutdown()
    return out


if __name__ == "__main__":
    print(json.dumps(main(), indent=1, default=str))