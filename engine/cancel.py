"""Cancel one resting pending order by ticket (agent veto path).

Exists because the zone engine places a limit and then cannot take it back:
an agent-side veto on stop geometry needs a way to remove the order again.

Env: TICKET (required). Refuses to touch an order whose magic is not ours,
and reports whether the ticket already became a live position (fill) so the
caller never mistakes "no pending order" for "nothing happened".
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import MetaTrader5 as mt5

MAGIC = 20261127


def _f(o, name, default=None):
    try:
        return getattr(o, name, default)
    except Exception:
        return default


def main():
    ticket = int(os.environ.get("TICKET") or 0)
    out = {"stage": "pre", "ticket": ticket}
    if ticket <= 0:
        out["stage"] = "bad input: TICKET required"
        return out
    if not mt5.initialize():
        out["stage"] = "init failed"
        out["last_error"] = mt5.last_error()
        return out

    acct = mt5.account_info()
    if acct is not None:
        out["equity"] = acct.equity

    orders = mt5.orders_get() or []
    target = None
    for o in orders:
        if int(_f(o, "ticket", 0) or 0) == ticket:
            target = o
            break
    out["pending_now"] = [{"ticket": int(_f(o, "ticket", 0) or 0),
                          "symbol": _f(o, "symbol"),
                          "volume": _f(o, "volume_current", _f(o, "volume_initial")),
                          "price": _f(o, "price_open"),
                          "magic": _f(o, "magic")} for o in orders]

    if target is None:
        pos = None
        for p in (mt5.positions_get() or []):
            if int(_f(p, "ticket", 0) or 0) == ticket:
                pos = p
                break
        if pos is not None:
            out["stage"] = "already filled: position exists"
            out["position"] = {"ticket": ticket, "symbol": _f(pos, "symbol"),
                               "volume": _f(pos, "volume"),
                               "price_open": _f(pos, "price_open"),
                               "sl": _f(pos, "sl"), "tp": _f(pos, "tp"),
                               "profit": _f(pos, "profit")}
        else:
            out["stage"] = "no pending order with that ticket"
        return out

    if int(_f(target, "magic", 0) or 0) != MAGIC:
        out["stage"] = "refused: magic %s is not ours" % _f(target, "magic")
        return out

    out["cancelling"] = {"symbol": _f(target, "symbol"), "type": _f(target, "type"),
                         "price_open": _f(target, "price_open"),
                         "volume": _f(target, "volume_current", _f(target, "volume_initial")),
                         "sl": _f(target, "sl"), "tp": _f(target, "tp")}

    r = mt5.order_send({"action": mt5.TRADE_ACTION_REMOVE, "order": ticket})
    out["retcode"] = _f(r, "retcode")
    out["comment"] = _f(r, "comment")
    time.sleep(1)
    left = [int(_f(o, "ticket", 0) or 0) for o in (mt5.orders_get() or [])]
    out["pending_after"] = left
    out["stage"] = "cancelled" if ticket not in left else "still pending"
    return out


if __name__ == "__main__":
    print(json.dumps(main(), indent=1))