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


def _deals_since(mt5, start_naive):
    """MT5's Python API wants naive datetimes; try both and report which worked.

    A silently empty history is the worst failure mode here - the loss-streak
    rule reads zero and permits trading it should have blocked - so the probe
    counts go into the report where they can be seen.
    """
    probes = {}
    now_naive, now_aware = dt.datetime.now(), dt.datetime.now(dt.UTC)
    for label, s, e in (("naive", start_naive, now_naive),
                        ("aware", start_naive.replace(tzinfo=dt.UTC), now_aware)):
        try:
            d = mt5.history_deals_get(s, e)
            n = len(d) if d is not None else 0
        except Exception as ex:
            n = -1
            probes[label + "_err"] = str(ex)[:70]
        probes[label] = n
        if n > 0:
            return list(d), probes, label
    # nothing today: probe a wider window so an empty day is distinguishable
    for label, s, e in (("naive_4d", start_naive - dt.timedelta(days=4), now_naive),
                        ("aware_4d", start_naive.replace(tzinfo=dt.UTC) - dt.timedelta(days=4), now_aware)):
        try:
            d = mt5.history_deals_get(s, e)
            probes[label] = len(d) if d is not None else 0
        except Exception as ex:
            probes[label + "_err"] = str(ex)[:70]
    return [], probes, None


def stats(mt5):
    """Today's own trading, as the terminal recorded it."""
    now = dt.datetime.now(dt.UTC)
    start_naive = dt.datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    deals, probes, source = _deals_since(mt5, start_naive)
    open_tickets = {p.ticket for p in (mt5.positions_get() or [])}
    try:
        pending = len(mt5.orders_get() or [])
    except Exception:
        pending = 0

    per_pos, close_time, entries, last_entry = {}, {}, 0, 0
    for d in deals:
        if getattr(d, "magic", 0) != MAGIC:
            continue
        pos = getattr(d, "position", 0)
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

    acct = mt5.account_info()
    net = round(sum(results), 2)
    balance = acct.balance if acct else None
    return {
        "history_window": source,
        "history_probe": probes,
        "entries_today": entries,
        "closed_today": len(closed),
        "results_today": results[-8:],
        "loss_streak": streak,
        "wins": sum(1 for v in results if v > 0),
        "losses": sum(1 for v in results if v < 0),
        "net_today": net,
        "open_positions": len(open_tickets),
        "pending_orders": pending,
        "balance": balance,
        "day_start_balance_est": round(balance - net, 2) if balance is not None else None,
        "last_entry_age_min": round((time.time() - last_entry) / 60.0, 1) if last_entry else None,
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