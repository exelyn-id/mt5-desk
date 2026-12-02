"""Exit policy: breakeven, ATR trailing stop and a time stop.

Called once per run for every position this bot opened. Rules:
  * at +1.0R move the stop to breakeven (plus spread) - never risk a winner
  * at +1.5R trail at 1.5 x ATR(M5), and only ever tighten
  * if the trade has gone nowhere (< 0.3R) after MAX_MINUTES, close it
A stop is never widened. That is the whole point of the module.
"""
import json
import os
import time

import events
import method
import zones

MAGIC = 20261127
MAX_MINUTES = int(os.environ.get("TIME_STOP_MIN", "90"))
TRAIL_ATR = float(os.environ.get("TRAIL_ATR", "1.5"))
BE_AT = float(os.environ.get("BE_AT_R", "1.0"))
TRAIL_AT = float(os.environ.get("TRAIL_AT_R", "1.5"))
STALE_AT = float(os.environ.get("STALE_AT_R", "0.3"))
GIVEBACK_AT = float(os.environ.get("GIVEBACK_AT_R", "0.6"))
GIVEBACK_BELOW = float(os.environ.get("GIVEBACK_BELOW_R", "0.15"))


def _d(o):
    """namedtuple -> dict, tolerating the several shapes this API returns."""
    try:
        return dict(o._asdict())
    except Exception:
        pass
    try:
        return {f: getattr(o, f) for f in o._fields}
    except Exception:
        pass
    try:
        return dict(o)
    except Exception:
        return {}


def _load(path):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return {}


def _save(path, data):
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w") as f:
            json.dump(data, f, indent=2)
    except Exception:
        pass


def _modify(mt5, pos, new_sl, new_tp, comment):
    req = {
        "action": mt5.TRADE_ACTION_SLTP,
        "symbol": pos.symbol,
        "position": pos.ticket,
        "sl": float(new_sl),
        "tp": float(new_tp),
        "magic": MAGIC,
        "comment": comment[:26],
    }
    res = mt5.order_send(req)
    return req, (res._asdict() if res is not None else None)


def _close(mt5, pos, comment):
    tick = mt5.symbol_info_tick(pos.symbol)
    if not tick:
        return None, None
    is_buy = pos.type == mt5.POSITION_TYPE_BUY
    req = {
        "action": mt5.TRADE_ACTION_DEAL,
        "symbol": pos.symbol,
        "position": pos.ticket,
        "volume": float(pos.volume),
        "type": mt5.ORDER_TYPE_SELL if is_buy else mt5.ORDER_TYPE_BUY,
        "price": float(tick.bid if is_buy else tick.ask),
        "deviation": 30,
        "magic": MAGIC,
        "comment": comment[:26],
        "type_time": mt5.ORDER_TIME_GTC,
        "type_filling": mt5.ORDER_FILLING_IOC,
    }
    res = mt5.order_send(req)
    return req, (res._asdict() if res is not None else None)


def manage(mt5, meta_path, atr_tf, bars_fn, dry_run=False):
    """bars_fn(symbol, tf, n) -> list of bars, so this module stays MT5-agnostic.

    dry_run=True computes the same actions but sends no order - the plan is
    reported instead, so a validation run cannot move a real stop.
    """
    meta = _load(meta_path)
    actions = []
    now = time.time()

    for pos in (mt5.positions_get() or []):
        p = _d(pos) or {"ticket": pos.ticket, "symbol": pos.symbol, "type": pos.type,
                        "volume": pos.volume, "price_open": pos.price_open,
                        "price_current": getattr(pos, "price_current", None),
                        "magic": getattr(pos, "magic", 0),
                        "sl": pos.sl, "tp": pos.tp, "profit": pos.profit}
        if p.get("magic") not in (MAGIC, None) and p.get("magic") != 0:
            continue
        ticket = str(p.get("ticket"))
        m = meta.get(ticket) or {}
        is_buy = p.get("type") == 0
        entry = p.get("price_open")
        cur = p.get("price_current") or entry
        sl = p.get("sl") or 0.0
        tp = p.get("tp") or 0.0
        r = m.get("r_distance")
        if not r:
            bars = bars_fn(p["symbol"], atr_tf, 80)
            from ta import atr as _atr
            a = _atr(bars) if bars else None
            r = abs(entry - sl) if sl else (a * 1.5 if a else None)
        if not r or r <= 0:
            continue
        moved = (cur - entry) if is_buy else (entry - cur)
        r_now = moved / r
        info = {"ticket": ticket, "symbol": p["symbol"], "r": round(r_now, 2),
                "sl": sl, "tp": tp, "profit": p.get("profit")}

        bars = bars_fn(p["symbol"], atr_tf, 80)
        from ta import atr as _atr
        a = _atr(bars) if bars else None

        # 1) time stop for a trade that never worked
        age_min = (now - m.get("opened_at", now)) / 60.0
        if age_min >= MAX_MINUTES and r_now < STALE_AT:
            if dry_run:
                info.update({"action": "would_close_stale", "age_min": round(age_min, 1)})
                actions.append(info)
                continue
            req, res = _close(mt5, pos, "hermes-timeout")
            info.update({"action": "close_stale", "age_min": round(age_min, 1),
                         "result": res})
            actions.append(info)
            continue

        # 1b) protect a winner that turns around (v2 R7)
        prev_max = float(m.get("max_r") or 0.0)
        if r_now > prev_max:
            prev_max = r_now
            m["max_r"] = round(prev_max, 3)
            meta[ticket] = m
        if prev_max >= GIVEBACK_AT and r_now < GIVEBACK_BELOW:
            if dry_run:
                info.update({"action": "would_close_giveback", "max_r": round(prev_max, 2)})
                actions.append(info)
                continue
            req, res = _close(mt5, pos, "hermes-giveback")
            info.update({"action": "close_giveback", "max_r": round(prev_max, 2),
                         "result": res})
            actions.append(info)
            continue

        # 1c) never carry a position through a major print (v2 R5)
        soon, ev = events.major_within(method.currencies(p["symbol"]))
        if soon:
            if dry_run:
                info.update({"action": "would_close_event", "event": (ev or {}).get("title")})
                actions.append(info)
                continue
            req, res = _close(mt5, pos, "hermes-event")
            info.update({"action": "close_event", "event": (ev or {}).get("title"),
                         "result": res})
            actions.append(info)
            continue

        # 2) breakeven
        if r_now >= BE_AT:
            be = entry + (r * 0.05 if is_buy else -r * 0.05)
            better = (be > sl) if is_buy else (sl == 0 or be < sl)
            if better:
                if dry_run:
                    info.update({"action": "would_set_breakeven", "new_sl": round(be, 5)})
                    actions.append(info)
                    continue
                req, res = _modify(mt5, pos, round(be, 5), tp, "hermes-be")
                info.update({"action": "breakeven", "new_sl": round(be, 5), "result": res})
                actions.append(info)
                continue

        # 3) ATR trail, tighten only
        if r_now >= TRAIL_AT and a:
            # v3: trail behind the last M5 swing, not a blind ATR multiple, so a
            # winner is not cut short by a normal pullback candle
            m5 = bars_fn(p["symbol"], atr_tf, 80)
            struct = None
            if m5:
                struct = zones.last_swing_low(m5) if is_buy else zones.last_swing_high(m5)
            if struct is None:
                usable = False
            elif is_buy:
                usable = (cur - 3 * a) < struct < cur
            else:
                usable = cur < struct < (cur + 3 * a)
            new_sl = (struct if usable
                      else (cur - TRAIL_ATR * a if is_buy else cur + TRAIL_ATR * a))
            better = (new_sl > sl) if is_buy else (sl == 0 or new_sl < sl)
            if better:
                if dry_run:
                    info.update({"action": "would_trail", "new_sl": round(new_sl, 5),
                                 "atr": round(a, 6)})
                    actions.append(info)
                    continue
                req, res = _modify(mt5, pos, round(new_sl, 5), tp, "hermes-trail")
                info.update({"action": "trail", "new_sl": round(new_sl, 5),
                             "atr": round(a, 6), "result": res})
                actions.append(info)

    live = {str(x.ticket) for x in (mt5.positions_get() or [])}
    try:
        live |= {str(o.ticket) for o in (mt5.orders_get() or [])}
    except Exception:
        pass
    for k in list(meta.keys()):
        if k not in live:
            meta.pop(k, None)
    _save(meta_path, meta)
    return actions