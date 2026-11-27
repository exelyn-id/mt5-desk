"""The entry gate: loss streak, exposure and overtrading pace.

Everything is derived from the broker's own deal and order history rather than a
JSON file we must remember to update. A missed run, a restart or a manual order
therefore cannot desynchronise the count.

Rules (all overridable by env):
  * stop for the day after MAX_LOSS_STREAK consecutive losing trades  (default 3)
  * never hold more than MAX_CONCURRENT live exposures (positions + pendings)
  * at least MIN_ENTRY_GAP_MIN minutes between entries
There is deliberately no "trades per day" cap: the gate is about damage and
pacing, not about counting opportunities.
"""
import datetime as dt
import os
import time

MAGIC = 20261127
MAX_LOSS_STREAK = int(os.environ.get("MAX_LOSS_STREAK", "3"))
MAX_CONCURRENT = int(os.environ.get("MAX_CONCURRENT", "3"))
MIN_ENTRY_GAP_MIN = int(os.environ.get("MIN_ENTRY_GAP_MIN", "20"))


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
            if abs(off) < 14 * 3600:
                return off
    return 0.0


def stats(mt5):
    """Today's own trading, as the terminal recorded it."""
    now = dt.datetime.now(dt.UTC)
    off = _server_offset(mt5)
    srv_now_ts = now.timestamp() + off
    day_start_ts = (srv_now_ts // 86400) * 86400            # midnight, server clock
    try:
        # wide server-time window: a cold cache or a clock offset must not hide
        # the closing deals of positions that exited today
        q_from = dt.datetime.fromtimestamp(day_start_ts - 8 * 3600, dt.UTC)
        q_to = dt.datetime.fromtimestamp(srv_now_ts + 8 * 3600, dt.UTC)
        deals = [d for d in (mt5.history_deals_get(q_from, q_to) or [])
                 if d.time >= day_start_ts]
    except Exception:
        deals = []
    open_tickets = {p.ticket for p in (mt5.positions_get() or [])}
    try:
        pending = len(mt5.orders_get() or [])
    except Exception:
        pending = 0

    per_pos, close_time, entries, last_entry = {}, {}, 0, 0
    # positions opened under our magic: a closing deal can be booked with magic 0
    # (broker-side SL/TP), so results are attributed by position id, otherwise a
    # real loss is invisible to the streak and the daily stop never trips
    ours = {getattr(d, "position", 0) for d in deals
            if getattr(d, "magic", 0) == MAGIC and getattr(d, "position", 0)}
    for d in deals:
        pos = getattr(d, "position", 0)
        if getattr(d, "magic", 0) != MAGIC and pos not in ours:
            continue
        if pos:
            per_pos[pos] = per_pos.get(pos, 0.0) + (d.profit + d.swap + d.commission)
            close_time[pos] = max(close_time.get(pos, 0), d.time)
        if getattr(d, "magic", 0) == MAGIC and getattr(d, "entry", None) == 0:   # DEAL_ENTRY_IN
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

    return {
        "entries_today": entries,
        "closed_today": len(closed),
        "results_today": results[-8:],
        "loss_streak": streak,
        "wins": sum(1 for v in results if v > 0),
        "losses": sum(1 for v in results if v < 0),
        "net_today": round(sum(results), 2),
        "open_positions": len(open_tickets),
        "pending_orders": pending,
        "last_entry_age_min": round((srv_now_ts - last_entry) / 60.0, 1) if last_entry else None,
        "server_offset_min": round(off / 60.0, 0),
    }


def check(mt5):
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
    return True, "ok", s