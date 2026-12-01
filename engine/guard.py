"""The entry gate (method v2).

Everything is derived from the broker's own deal and order history rather than a
JSON file we must remember to update, so a missed run or a manual order cannot
desynchronise it.

Rules:
  * stop for the day after MAX_LOSS_STREAK consecutive losing trades   (v1, 3)
  * never more than MAX_CONCURRENT live exposures                      (v1, 3)
  * at least MIN_ENTRY_GAP_MIN minutes between entries                 (v1, 20)
  * open risk on one macro factor capped at FACTOR_MAX_HEAT            (v2 R4, 6%)
  * no new long USDJPY inside the 160 intervention zone                (v2 R3)
  * a symbol that just lost twice in a row is benched for BAN_DAYS     (v2 R6)
There is deliberately no cap on trades per day: the limits are damage and pace.
"""
import datetime as dt
import os
import time

import method

MAGIC = 20261127
MAX_LOSS_STREAK = int(os.environ.get("MAX_LOSS_STREAK", "3"))
MAX_CONCURRENT = int(os.environ.get("MAX_CONCURRENT", "3"))
MIN_ENTRY_GAP_MIN = int(os.environ.get("MIN_ENTRY_GAP_MIN", "20"))
FACTOR_MAX_HEAT = float(os.environ.get("FACTOR_MAX_HEAT", "0.06"))
JPY_LONG_BAN_ABOVE = float(os.environ.get("JPY_LONG_BAN_ABOVE", "159.04"))
JPY_SHORT_BAN_BELOW = float(os.environ.get("JPY_SHORT_BAN_BELOW", "152.00"))
BAN_AFTER_LOSSES = int(os.environ.get("BAN_AFTER_LOSSES", "2"))
BAN_DAYS = int(os.environ.get("BAN_DAYS", "5"))
HISTORY_DAYS = 12

_per_unit_cache = {}


def _pos_id(d):
    """Position id of a deal.

    The Windows build names the field `position_id` on TradeDeal; reading
    `d.position` there returns nothing and silently evaluates to 0, which hides
    every closed deal - so loss_streak stays 0, net_today stays 0 and the daily
    drawdown baseline collapses onto the current balance. Prefer position_id and
    keep `position` only as a fallback for other builds.
    """
    return (getattr(d, "position_id", 0) or getattr(d, "position", 0))


def _server_offset(mt5):
    """Seconds the broker's server clock runs ahead of UTC.

    MT5 stamps deals and ticks in server time, not UTC. A window built from UTC
    midnight therefore cuts off every deal booked after UTC-midnight plus the
    offset - i.e. most of the trading day on a GMT+2/+3 server - so the closed
    list reads empty and the loss-streak stop never trips.
    """
    for sym in ("EURUSDm", "USDJPYm", "XAUUSDm", "GBPUSDm"):
        try:
            tk = mt5.symbol_info_tick(sym)
        except Exception:
            tk = None
        if tk and getattr(tk, "time", 0):
            off = tk.time - time.time()
            # A server clock ahead of UTC gives a positive offset. A stale tick
            # gives a large negative one, and treating that as an offset would
            # make every quote look fresh - which silently disables the
            # stale-quote gate on weekends and closed markets.
            if 0 <= off < 14 * 3600:
                return off
            if -300 < off < 0:
                return off
    return 0.0


def _server_day_start_ts(mt5):
    """Midnight of the current server day, expressed in the same epoch deals use."""
    srv_now = time.time() + _server_offset(mt5)
    return srv_now - (srv_now % 86400)


def _wide_deals(mt5, days=HISTORY_DAYS):
    """Fetch wide and filter in Python: window bounds here are unreliable."""
    now = dt.datetime.now()
    try:
        d = mt5.history_deals_get(now - dt.timedelta(days=days), now)
    except Exception:
        d = None
    return list(d or [])


def _per_unit(mt5, symbol):
    if symbol not in _per_unit_cache:
        si = mt5.symbol_info(symbol)
        _per_unit_cache[symbol] = (si.trade_tick_value / si.trade_tick_size
                                   if si and si.trade_tick_size else None)
    return _per_unit_cache[symbol]


def _side_of(obj, is_order=False):
    t = getattr(obj, "type", None)
    if is_order:
        return "BUY" if t in (2, 4) else "SELL"
    return "BUY" if t == 0 else "SELL"


def tick_age_min(mt5, symbol):
    """Minutes since the last tick, in server time.

    Share CFDs and energies only quote during their cash session; arming a level
    on a quote that stopped an hour ago is how you get filled at the open gap
    instead of at your trigger.
    """
    try:
        tk = mt5.symbol_info_tick(symbol)
    except Exception:
        return None
    if not tk or not getattr(tk, "time", 0):
        return None
    return round((time.time() + _server_offset(mt5) - tk.time) / 60.0, 1)


def open_risks(mt5):
    """Money at risk right now, labelled by the factor it actually bets on.

    Six of the first eight trades were long dollar in disguise; without this
    label the gate cannot see that concentration.
    """
    out = []
    for p in (mt5.positions_get() or []):
        pu = _per_unit(mt5, p.symbol)
        if not pu or not p.sl:
            continue
        side = _side_of(p)
        risk = abs(p.price_open - p.sl) * pu * p.volume
        out.append({"symbol": p.symbol, "side": side, "risk": round(risk, 2),
                    "factor": method.factor_of(p.symbol, side), "kind": "position"})
    for o in (mt5.orders_get() or []):
        pu = _per_unit(mt5, o.symbol)
        if not pu or not o.sl:
            continue
        side = _side_of(o, is_order=True)
        risk = abs(o.price_open - o.sl) * pu * o.volume_current
        out.append({"symbol": o.symbol, "side": side, "risk": round(risk, 2),
                    "factor": method.factor_of(o.symbol, side), "kind": "pending"})
    return out


def stats(mt5):
    """Today's own trading, as the terminal recorded it (server day)."""
    day_start_ts = _server_day_start_ts(mt5)
    wide = _wide_deals(mt5)
    deals = [d for d in wide if getattr(d, "time", 0) >= day_start_ts]
    open_tickets = {p.ticket for p in (mt5.positions_get() or [])}
    try:
        pending = len(mt5.orders_get() or [])
    except Exception:
        pending = 0

    per_pos, close_time, entries, last_entry = {}, {}, 0, 0
    for d in deals:
        if getattr(d, "magic", 0) != MAGIC:
            continue
        pos = _pos_id(d)
        if pos:
            per_pos[pos] = per_pos.get(pos, 0.0) + (d.profit + d.swap + d.commission)
            close_time[pos] = max(close_time.get(pos, 0), d.time)
        if getattr(d, "entry", None) == 0:          # DEAL_ENTRY_IN
            entries += 1
            last_entry = max(last_entry, d.time)

    closed = sorted([p for p in per_pos if p not in open_tickets],
                    key=lambda p: close_time.get(p, 0))
    results = [round(per_pos[p], 2) for p in closed]
    streak = 0
    for v in reversed(results):
        if v < 0:
            streak += 1
        else:
            break

    recent = []
    for d in wide[-16:]:
        if getattr(d, "magic", 0) != MAGIC:
            continue
        recent.append({"t": dt.datetime.fromtimestamp(d.time, dt.UTC).strftime("%m-%d %H:%M"),
                       "sym": d.symbol, "entry": d.entry,
                       "dir": "buy" if d.type == 0 else "sell",
                       "vol": round(d.volume, 2),
                       "profit": round(d.profit + d.swap + d.commission, 2),
                       "cmt": (d.comment or "")[:22]})

    acct = mt5.account_info()
    net = round(sum(results), 2)
    balance = acct.balance if acct else None
    equity = acct.equity if acct else None
    risks = open_risks(mt5)
    heat = {}
    for r in risks:
        heat[r["factor"]] = round(heat.get(r["factor"], 0.0) + r["risk"], 2)
    return {
        "history_window": "epoch filter over %d days" % HISTORY_DAYS,
        "history_probe": {"wide": len(wide), "today": len(deals)},
        "server_offset_h": round(_server_offset(mt5) / 3600.0, 2),
        "recent_deals": recent,
        "entries_today": entries,
        "closed_today": len(closed),
        "results_today": results[-8:],
        "loss_streak": streak,
        "wins": sum(1 for v in results if v > 0),
        "losses": sum(1 for v in results if v < 0),
        "net_today": net,
        "open_positions": len(open_tickets),
        "pending_orders": pending,
        "balance": balance, "equity": equity,
        "day_start_balance_est": round(balance - net, 2) if balance is not None else None,
        "last_entry_age_min": round((time.time() - last_entry) / 60.0, 1) if last_entry else None,
        "open_risks": risks,
        "heat_by_factor": heat,
        "heat_total_pct": round(sum(heat.values()) / equity * 100, 2) if equity else None,
    }


def symbol_cooldown(mt5, symbol, open_tickets):
    """R6: two losses in a row on one symbol benches it for a few days."""
    now = dt.datetime.now()
    try:
        deals = mt5.history_deals_get(now - dt.timedelta(days=HISTORY_DAYS), now) or []
    except Exception:
        return False, None
    per, last_t, sym = {}, {}, {}
    for d in deals:
        if getattr(d, "magic", 0) != MAGIC or not _pos_id(d):
            continue
        p = _pos_id(d)
        per[p] = per.get(p, 0.0) + (d.profit + d.swap + d.commission)
        last_t[p] = max(last_t.get(p, 0), d.time)
        sym[p] = getattr(d, "symbol", "")
    rows = sorted([(last_t[p], per[p]) for p in per
                   if sym.get(p) == symbol and p not in open_tickets],
                  key=lambda x: x[0])
    streak, last_loss = 0, 0
    for ts, v in reversed(rows):
        if v < 0:
            streak += 1
            last_loss = max(last_loss, ts)
        else:
            break
    if streak >= BAN_AFTER_LOSSES:
        until = last_loss + BAN_DAYS * 86400
        if time.time() < until:
            return True, ("cooldown: %d losses in a row on %s, banned until %s UTC"
                          % (streak, symbol,
                             dt.datetime.fromtimestamp(until, dt.UTC).strftime("%d %b %H:%M")))
    return False, None


def check(mt5, symbol=None, side=None, extra_risk=0.0):
    """(allowed, reason, stats). Reason is 'ok' when entry is permitted."""
    s = stats(mt5)
    if s["loss_streak"] >= MAX_LOSS_STREAK:
        return False, "stop for the day: %d losses in a row" % s["loss_streak"], s
    exposure = s["open_positions"] + s["pending_orders"]
    if exposure >= MAX_CONCURRENT:
        return False, "already %d live exposures (limit %d)" % (exposure, MAX_CONCURRENT), s
    age = s["last_entry_age_min"]
    if age is not None and age < MIN_ENTRY_GAP_MIN:
        return False, "last entry %.0f min ago (need %d)" % (age, MIN_ENTRY_GAP_MIN), s

    if not symbol:
        return True, "ok", s

    open_tickets = {p.ticket for p in (mt5.positions_get() or [])}
    banned, why = symbol_cooldown(mt5, symbol, open_tickets)
    if banned:
        return False, why, s

    up = (symbol or "").upper()
    if up.startswith("USDJPY") or up[3:6] == "JPY":
        tk = mt5.symbol_info_tick(symbol)
        px = (tk.bid + tk.ask) / 2 if tk and tk.bid else None
        if px and (side or "").upper() == "BUY" and px > JPY_LONG_BAN_ABOVE:
            return False, ("USDJPY long blocked at %.3f: inside the 160 intervention zone "
                           "(limit %.2f)" % (px, JPY_LONG_BAN_ABOVE)), s
        if px and (side or "").upper() == "SELL" and px < JPY_SHORT_BAN_BELOW:
            return False, ("USDJPY short blocked at %.3f: below %.2f" % (px, JPY_SHORT_BAN_BELOW)), s

    factor = method.factor_of(symbol, side)
    if factor != "netral" and s.get("equity"):
        cap = FACTOR_MAX_HEAT * s["equity"]
        current = s["heat_by_factor"].get(factor, 0.0)
        if current + extra_risk > cap:
            return False, ("%s heat %.2f + %.2f > cap %.2f (%.0f%% of equity)"
                           % (factor, current, extra_risk, cap, FACTOR_MAX_HEAT * 100)), s
    return True, "ok", s