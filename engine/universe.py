"""What is actually available: group every symbol by its market path, then test
whether a quote really arrives.

The earlier scan selected a symbol and immediately asked for a tick. MT5 needs a
moment to subscribe, so symbols that were not already streaming reported "no
quote" and were silently dropped - which looked like "the broker has no stocks".
This selects everything first, waits once, then reads.
"""
import collections
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import MetaTrader5 as mt5

SAMPLE_PER_GROUP = 6
WAIT_S = float(os.environ.get("WAIT_S", "6"))


def group_of(sym_info):
    path = (getattr(sym_info, "path", "") or "").replace("/", "\\")
    return path.split("\\")[0] if path else "unknown"


def main():
    if not mt5.initialize():
        return {"stage": "init failed", "last_error": mt5.last_error()}
    syms = mt5.symbols_get() or []
    groups = collections.defaultdict(list)
    for s in syms:
        groups[group_of(s)].append(s)

    report = {"stage": "ok", "total": len(syms), "groups": {}}

    # pass 1: subscribe to everything, then wait once for ticks to arrive
    selected = 0
    for s in syms:
        try:
            if mt5.symbol_select(s.name, True):
                selected += 1
        except Exception:
            pass
    time.sleep(WAIT_S)

    # pass 2: read the result
    for g, items in sorted(groups.items(), key=lambda kv: -len(kv[1])):
        with_tick, with_bars, modes, sample = 0, 0, collections.Counter(), []
        for s in items:
            tk = None
            try:
                tk = mt5.symbol_info_tick(s.name)
            except Exception:
                tk = None
            has_tick = bool(tk and (tk.bid or tk.ask))
            if has_tick:
                with_tick += 1
            modes[int(getattr(s, "trade_mode", -1))] += 1
            if len(sample) < SAMPLE_PER_GROUP:
                sample.append({"name": s.name, "tick": has_tick,
                               "spread": getattr(s, "spread", None),
                               "mode": int(getattr(s, "trade_mode", -1)),
                               "desc": (getattr(s, "description", "") or "")[:32]})
        for s in items[:40]:
            r = mt5.copy_rates_from_pos(s.name, mt5.TIMEFRAME_M15, 0, 60)
            if r is not None and len(r) >= 60:
                with_bars += 1
        report["groups"][g] = {
            "count": len(items), "with_tick": with_tick, "with_bars_checked40": with_bars,
            "trade_modes": dict(modes), "sample": sample,
        }
    report["selected"] = selected
    report["wait_s"] = WAIT_S
    mt5.shutdown()
    return report


if __name__ == "__main__":
    print(json.dumps(main(), indent=1, default=str))