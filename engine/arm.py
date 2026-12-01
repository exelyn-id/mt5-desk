"""Arm a breakout: compute the level from fresh structure inside the runner.

A fixed price in a dispatch payload is stale by the time the Wine terminal has
finished booting (~6 minutes). So the decision here is expressed as a rule -
"break the 20-bar extreme, stop 1.5 ATR behind, target RR times that" - and the
numbers are computed against the bars the terminal is looking at right now.

Env: SYMBOL, SIDE (BUY/SELL), RR (default 2.2), EXPIRY_MIN (default 180),
     optional SL_ATR (default 1.5), optional RISK, optional MAX_COST_ATR (0.30).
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
import ta

MAGIC = 20261127
HERE = os.path.dirname(os.path.abspath(__file__))
META = os.environ.get("META_PATH") or os.path.join(HERE, "..", "state", "positions.json")


def _load(p):
    try:
        with open(p) as f:
            return json.load(f)
    except Exception:
        return {}


def _specs(mt5, sym, tries=8):
    """symbol_info() can answer with trade_tick_size/trade_tick_value == 0.

    The contract spec is populated lazily for symbols that were not already
    streaming, so a single read 0.6 s after symbol_select makes sizing return
    "cannot size" on instruments whose specs arrive a moment later (Nikkei,
    UK100). Poll before concluding the symbol cannot be sized.
    """
    si = mt5.symbol_info(sym)
    for _ in range(tries):
        if si and getattr(si, "trade_tick_size", 0) and getattr(si, "trade_tick_value", 0):
            return si
        mt5.symbol_select(sym, True)
        time.sleep(0.5)
        si = mt5.symbol_info(sym)
    return si


def main():
    sym = os.environ.get("SYMBOL", "").strip()
    side = os.environ.get("SIDE", "BUY").strip().upper()
    rr = float(os.environ.get("RR") or 2.2)
    sl_atr = float(os.environ.get("SL_ATR") or 1.5)
    exp_min = int(os.environ.get("EXPIRY_MIN") or 180)
    risk = float(os.environ.get("RISK") or 0.05)
    max_cost = float(os.environ.get("MAX_COST_ATR") or 0.30)
    max_tick_age = float(os.environ.get("MAX_TICK_AGE_MIN") or 5)
    if not sym or side not in ("BUY", "SELL"):
        return {"stage": "bad input", "symbol": sym, "side": side}

    if not mt5.initialize():
        return {"stage": "init failed", "last_error": mt5.last_error()}
    mt5.symbol_select(sym, True)
    time.sleep(0.6)
    si, tk, acct = mt5.symbol_info(sym), mt5.symbol_info_tick(sym), mt5.account_info()
    if not si or not tk or not acct:
        return {"stage": "symbol unavailable", "symbol": sym}
    rates = mt5.copy_rates_from_pos(sym, mt5.TIMEFRAME_M15, 0, 200)
    if rates is None or len(rates) < 60:
        return {"stage": "not enough bars", "symbol": sym}
    bars = [{"open": r["open"], "high": r["high"], "low": r["low"], "close": r["close"]}
            for r in rates]
    v = ta.analyse(bars)
    if not v or not v["atr"]:
        return {"stage": "no atr", "symbol": sym}
    atr = v["atr"]
    _h1 = mt5.copy_rates_from_pos(sym, mt5.TIMEFRAME_H1, 0, 250)
    h1_bars = [{"open": r["open"], "high": r["high"], "low": r["low"], "close": r["close"]}
               for r in (_h1 if _h1 is not None else [])]
    v1 = ta.analyse(h1_bars) if len(h1_bars) >= 60 else None
    h1_score = round(v1["score"], 2) if v1 else None
    px = (tk.bid + tk.ask) / 2
    spread = tk.ask - tk.bid
    cost = spread / atr
    d = si.digits
    out = {"stage": "pre", "symbol": sym, "side": side, "bid": tk.bid, "ask": tk.ask,
           "atr_m15": round(atr, 6), "cost_atr": round(cost, 3), "equity": acct.equity,
           "dc": {k: round(x, 6) for k, x in v["dc"].items()}, "rsi": round(v["rsi"], 1) if v["rsi"] else None}

    out["h1_score"] = h1_score
    tick_age = guard.tick_age_min(mt5, sym)
    out["tick_age_min"] = tick_age
    if tick_age is not None and tick_age > max_tick_age:
        out["stage"] = ("blocked: last quote %.0f min old - market likely closed "
                        "for this symbol" % tick_age)
        return out
    if cost > max_cost:
        out["stage"] = "too expensive: spread is %.2f ATR" % cost
        return out
    if si.trade_stops_level and (sl_atr * atr) < si.trade_stops_level * si.point:
        out["stage"] = "stop distance below broker minimum"
        return out

    # the rule: require a fresh extreme, and if price is already beyond it,
    # require a further 0.3 ATR of continuation rather than chasing the level
    if side == "BUY":
        base = max(v["dc"]["high"], px + 0.30 * atr)
        trig = base + 0.12 * atr
        sl = trig - sl_atr * atr
        tp = trig + rr * (trig - sl)
        otype = mt5.ORDER_TYPE_BUY_STOP
    else:
        base = min(v["dc"]["low"], px - 0.30 * atr)
        trig = base - 0.12 * atr
        sl = trig + sl_atr * atr
        tp = trig - rr * (sl - trig)
        otype = mt5.ORDER_TYPE_SELL_STOP
    trig, sl, tp = round(trig, d), round(sl, d), round(tp, d)
    out.update({"trigger": trig, "sl": sl, "tp": tp,
                "stop_distance": round(abs(trig - sl), 6),
                "target_distance": round(abs(tp - trig), 6)})

    if side == "BUY" and not (sl < trig < tp):
        out["stage"] = "computed levels are inconsistent"
        return out
    if side == "SELL" and not (tp < trig < sl):
        out["stage"] = "computed levels are inconsistent"
        return out
    if side == "BUY" and trig <= tk.ask:
        out["stage"] = "trigger would fire immediately"
        return out
    if side == "SELL" and trig >= tk.bid:
        out["stage"] = "trigger would fire immediately"
        return out

    q = method.bqs(bars, trig, side, atr, h1_score, cost)
    out["bqs"] = q
    if not q["pass"]:
        out["stage"] = "blocked: bqs %.0f < %.0f%s" % (
            q["total"], method.BQS_MIN,
            (" - " + q["reject"]) if q.get("reject") else "")
        return out

    cur = method.currencies(sym)
    ev_blocked, ev_why, ev_meta = events.blackout(cur)
    out["events"] = {"currencies": cur, "blocked": ev_blocked, "reason": ev_why}
    if ev_blocked:
        out["stage"] = "blocked: " + ev_why
        return out

    ok, why, gstats = guard.check(mt5, sym, side, extra_risk=acct.equity * risk)
    out["daily"] = gstats
    if not ok:
        out["stage"] = "blocked: " + why
        return out

    spec = _specs(mt5, sym)
    ts, tv = getattr(spec, "trade_tick_size", 0), getattr(spec, "trade_tick_value", 0)
    per_unit = (tv / ts) if ts else None
    out["spec"] = {"tick_size": ts, "tick_value": tv,
                   "point": getattr(spec, "point", None),
                   "trade_mode": getattr(spec, "trade_mode", None),
                   "vol_min": getattr(spec, "volume_min", None),
                   "vol_max": getattr(spec, "volume_max", None),
                   "vol_step": getattr(spec, "volume_step", None)}
    if not per_unit:
        out["stage"] = "cannot size: tick_size=%r tick_value=%r" % (ts, tv)
        return out
    dist = abs(trig - sl)
    step = si.volume_step or 0.01
    vol = round((acct.equity * risk) / (dist * per_unit) / step) * step
    vol = round(min(max(vol, si.volume_min), si.volume_max), 2)
    out["volume"] = vol
    out["risk_usd_planned"] = round(dist * per_unit * vol, 2)

    req = {"action": mt5.TRADE_ACTION_PENDING, "symbol": sym, "volume": vol,
           "type": otype, "price": trig, "sl": sl, "tp": tp, "deviation": 40,
           "magic": MAGIC, "comment": "hermes-break",
           "type_time": mt5.ORDER_TIME_SPECIFIED,
           "expiration": int(time.time() + exp_min * 60)}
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
    out["stage"] = "armed"
    out["result"] = {"retcode": res.retcode, "order": res.order, "comment": res.comment}
    out["expires_in_min"] = exp_min

    meta = _load(META)
    meta[str(res.order)] = {"symbol": sym, "side": side, "entry": trig, "r_distance": dist,
                            "opened_at": time.time(), "sl0": sl, "tp0": tp,
                            "source": "breakout_pending", "pending_order": res.order,
                            "method": method.record(q, method.factor_of(sym, side)),
                            "max_r": 0.0}
    try:
        os.makedirs(os.path.dirname(META) or ".", exist_ok=True)
        with open(META, "w") as f:
            json.dump(meta, f, indent=2)
        out["meta_recorded"] = True
    except Exception as e:
        out["meta_recorded"] = str(e)
    mt5.shutdown()
    return out


if __name__ == "__main__":
    print(json.dumps(main(), indent=1, default=str))