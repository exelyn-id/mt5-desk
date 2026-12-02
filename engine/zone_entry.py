"""v3 entry: wait at a discount zone, confirm on M5, enter with a limit.

The order of checks is the whole point. Location has veto power (G1) before any
score is computed (LQS), so a beautiful momentum reading at an extended price
cannot buy its way in.

Env: SYMBOL, SIDE (BUY/SELL), MODE (auto|limit|confirm), RR (2.0),
     EXPIRY_MIN (180), RISK (0.05), ZONE_MAX_DIST_ATR (1.5),
     STOP_BUF_ATR5 (0.25), MAX_STOP_ATR15 (2.5), MIN_STOP_ATR5 (0.4).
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
import zones

MAGIC = 20261127
HERE = os.path.dirname(os.path.abspath(__file__))
META = os.environ.get("META_PATH") or os.path.join(HERE, "..", "state", "positions.json")


def _load(p):
    try:
        with open(p) as f:
            return json.load(f)
    except Exception:
        return {}


def bars(sym, tf, n):
    r = mt5.copy_rates_from_pos(sym, tf, 0, n)
    if r is None:
        return []
    return [{"open": x["open"], "high": x["high"], "low": x["low"], "close": x["close"]}
            for x in r]


def _r(x, d=6):
    return round(x, d) if isinstance(x, float) else x


def main():
    sym = os.environ.get("SYMBOL", "").strip()
    side = os.environ.get("SIDE", "").strip().upper()
    mode = (os.environ.get("MODE") or "auto").lower()
    rr_min = float(os.environ.get("RR") or 2.0)
    exp_min = int(os.environ.get("EXPIRY_MIN") or 180)
    risk = float(os.environ.get("RISK") or 0.05)
    max_dist_atr = float(os.environ.get("ZONE_MAX_DIST_ATR") or 1.5)
    stop_buf_atr5 = float(os.environ.get("STOP_BUF_ATR5") or 0.25)
    max_stop_atr15 = float(os.environ.get("MAX_STOP_ATR15") or 2.5)
    h1_min = float(os.environ.get("H1_MIN") or 0.70)
    dry = os.environ.get("DRY_RUN", "0") == "1"
    min_stop_atr5 = float(os.environ.get("MIN_STOP_ATR5") or 0.4)

    if not sym or side not in ("BUY", "SELL"):
        return {"stage": "bad input", "symbol": sym, "side": side}
    if not mt5.initialize():
        return {"stage": "init failed", "last_error": mt5.last_error()}
    mt5.symbol_select(sym, True)
    time.sleep(0.5)
    # A spec read right after symbol_select can answer trade_tick_size/value == 0
    # for a symbol that was not already streaming; size then collapses to zero.
    # Poll until the spec is complete (up to ~4s) before declaring it unsizable.
    si, tk = None, None
    for _ in range(8):
        si, tk = mt5.symbol_info(sym), mt5.symbol_info_tick(sym)
        if si and tk and tk.bid and si.trade_tick_size and si.trade_tick_value:
            break
        time.sleep(0.5)
    acct = mt5.account_info()
    if not si or not tk or not acct or not tk.bid:
        return {"stage": "no quote", "symbol": sym}

    age = guard.tick_age_min(mt5, sym)
    if age is not None and age > 5:
        return {"stage": "blocked: last quote %.0f min old - market closed" % age,
                "symbol": sym, "tick_age_min": age}

    b15 = bars(sym, mt5.TIMEFRAME_M15, 200)
    b5 = bars(sym, mt5.TIMEFRAME_M5, 150)
    b1 = bars(sym, mt5.TIMEFRAME_H1, 250)
    if len(b15) < 60 or len(b5) < 40 or len(b1) < 60:
        return {"stage": "not enough bars", "symbol": sym,
                "bars": [len(b15), len(b5), len(b1)]}
    v15, v1 = ta.analyse(b15), ta.analyse(b1)
    atr15, atr5 = v15["atr"], ta.atr(b5)
    if not atr15 or not atr5:
        return {"stage": "no atr", "symbol": sym}
    px = (tk.bid + tk.ask) / 2
    cost = (tk.ask - tk.bid) / atr15
    out = {"stage": "pre", "symbol": sym, "side": side, "bid": tk.bid, "ask": tk.ask,
           "equity": acct.equity, "atr_m15": _r(atr15), "atr_m5": _r(atr5),
           "cost_atr": round(cost, 3), "rsi_m15": _r(v15["rsi"], 1),
           "h1": round(v1["score"], 2), "dist_ema20_atr": round(v15["dist_ema20_atr"], 2)}

    # --- bias and location veto, in this order ---------------------------------
    h1 = v1["score"]
    if abs(h1) < h1_min or ((h1 > 0) != (side == "BUY")):
        out["stage"] = "blocked: H1 bias %.2f not aligned (need |h1| >= %.2f)" % (h1, h1_min)
        return out
    ok, why = method.chase_ok(side, v15["rsi"], v15["dist_ema20_atr"])
    if not ok:
        out["stage"] = "blocked: " + why
        return out

    # --- the zone ---------------------------------------------------------------
    pool = zones.order_blocks(b15, side) + zones.fvgs(b15, side)
    cand = zones.active(pool, b15, side, px, max_dist_atr * atr15)
    out["zones_found"] = len(pool)
    out["zones_active_near"] = len(cand)
    if not cand:
        out["stage"] = ("blocked: no unmitigated zone within %.1f ATR of price"
                        % max_dist_atr)
        return out
    z = cand[0]
    out["zone"] = {"kind": z["kind"], "top": _r(z["top"]), "bottom": _r(z["bottom"]),
                   "fresh": z.get("fresh"), "touched": z.get("touched"),
                   "note": z.get("note")}

    if side == "BUY":
        limit_px = z["top"]
        stop = z["bottom"] - stop_buf_atr5 * atr5
    else:
        limit_px = z["bottom"]
        stop = z["top"] + stop_buf_atr5 * atr5
    stop_dist = abs(limit_px - stop)
    out["stop"] = _r(stop)
    out["stop_atr15"] = round(stop_dist / atr15, 2)
    if stop_dist > max_stop_atr15 * atr15:
        out["stage"] = "blocked: structural stop %.2f ATR too wide" % (stop_dist / atr15)
        return out
    if stop_dist < min_stop_atr5 * atr5:
        out["stage"] = "blocked: stop inside the noise (%.2f ATR M5)" % (stop_dist / atr5)
        return out

    tgt = zones.nearest_target(b15, side, px)
    if not tgt:
        out["stage"] = "blocked: no structural target"
        return out
    reward = abs(tgt - limit_px)
    rr = reward / stop_dist if stop_dist else 0
    out.update({"target": _r(tgt), "rr": round(rr, 2)})
    if rr < rr_min:
        out["stage"] = "blocked: R:R %.2f to structural target < %.2f" % (rr, rr_min)
        return out
    tp = tgt

    # --- M5 confirmation --------------------------------------------------------
    shifted, shift_level = zones.structure_shift(b5, side)
    out["m5_shift"] = {"ok": bool(shifted), "level": _r(shift_level) if shift_level else None}
    in_zone = (px <= z["top"]) if side == "BUY" else (px >= z["bottom"])
    out["in_zone"] = bool(in_zone)

    q = method.lqs(z, h1, side, shifted, v15["rsi"], cost)
    out["lqs"] = q
    if not q["pass"]:
        out["stage"] = "blocked: lqs %.0f < %.0f" % (q["total"], method.LQS_MIN)
        return out

    # --- guard and calendar -----------------------------------------------------
    cur = method.currencies(sym)
    ev_blocked, ev_why, _ = events.blackout(cur)
    out["events"] = {"currencies": cur, "blocked": ev_blocked, "reason": ev_why}
    if ev_blocked:
        out["stage"] = "blocked: " + ev_why
        return out
    risk_usd = acct.equity * risk
    allowed, why, dstats = guard.check(mt5, sym, side, extra_risk=risk_usd)
    out["daily"] = {k: dstats.get(k) for k in
                    ("loss_streak", "open_positions", "pending_orders",
                     "heat_by_factor", "heat_total_pct", "equity")}
    if not allowed:
        out["stage"] = "blocked: " + why
        return out

    # --- decide the instrument of entry ----------------------------------------
    use_market = (mode == "confirm" or (mode == "auto" and in_zone and shifted))
    if mode == "confirm" and not shifted:
        out["stage"] = "blocked: confirm mode but no M5 structure shift yet"
        return out

    per_unit = si.trade_tick_value / si.trade_tick_size if si.trade_tick_size else None
    if not per_unit:
        out["stage"] = ("cannot size: no tick value (tick_size=%s tick_value=%s)"
                        % (getattr(si, "trade_tick_size", None),
                           getattr(si, "trade_tick_value", None)))
        return out
    step = si.volume_step or 0.01
    vol = round(risk_usd / (stop_dist * per_unit) / step) * step
    vol = round(min(max(vol, si.volume_min), si.volume_max), 2)
    out["volume"] = vol
    out["risk_usd_planned"] = round(stop_dist * per_unit * vol, 2)
    d = si.digits

    if use_market:
        req = {"action": mt5.TRADE_ACTION_DEAL, "symbol": sym, "volume": vol,
               "type": mt5.ORDER_TYPE_BUY if side == "BUY" else mt5.ORDER_TYPE_SELL,
               "price": float(tk.ask if side == "BUY" else tk.bid), "deviation": 40,
               "magic": MAGIC, "comment": "hermes-zone", "type_time": mt5.ORDER_TIME_GTC}
        fillings = (mt5.ORDER_FILLING_IOC, mt5.ORDER_FILLING_FOK, mt5.ORDER_FILLING_RETURN)
    else:
        req = {"action": mt5.TRADE_ACTION_PENDING, "symbol": sym, "volume": vol,
               "type": mt5.ORDER_TYPE_BUY_LIMIT if side == "BUY" else mt5.ORDER_TYPE_SELL_LIMIT,
               "price": float(round(limit_px, d)), "sl": float(round(stop, d)),
               "tp": float(round(tp, d)), "magic": MAGIC, "comment": "hermes-zone",
               "type_time": mt5.ORDER_TIME_SPECIFIED,
               "expiration": int(time.time() + exp_min * 60)}
        fillings = (mt5.ORDER_FILLING_RETURN, mt5.ORDER_FILLING_IOC, mt5.ORDER_FILLING_FOK)
    if "sl" in req or use_market:
        req["sl"] = float(round(stop, d))
        req["tp"] = float(round(tp, d))
    out["entry_mode"] = "market_after_shift" if use_market else "limit_at_zone"
    out["limit_price"] = _r(limit_px)
    if dry:
        out["stage"] = "dry run: plan complete, no order sent"
        mt5.shutdown()
        return out

    res, tries = None, []
    for filling in fillings:
        r = mt5.order_send(dict(req, type_filling=filling))
        tries.append({"filling": filling, "retcode": getattr(r, "retcode", None),
                      "comment": getattr(r, "comment", None)})
        if r is not None and r.retcode == mt5.TRADE_RETCODE_DONE:
            res = r
            break
    out["attempts"] = tries
    if res is None:
        out["stage"] = "order rejected"
        out["last_error"] = mt5.last_error()
        return out
    out["stage"] = "filled" if use_market else "limit placed"
    out["result"] = {"retcode": res.retcode, "order": res.order, "deal": res.deal,
                     "price": getattr(res, "price", None)}

    meta = _load(META)
    meta[str(res.order)] = {"symbol": sym, "side": side, "entry": float(res.price or limit_px),
                            "r_distance": stop_dist, "opened_at": time.time(),
                            "sl0": stop, "tp0": tp, "max_r": 0.0,
                            "source": "zone_v3",
                            "method": {"rule_version": "v3", "lqs": q["total"],
                                       "lqs_parts": q["parts"], "zone": out["zone"],
                                       "m5_shift": out["m5_shift"], "rr": out["rr"],
                                       "factor": method.factor_of(sym, side)}}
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