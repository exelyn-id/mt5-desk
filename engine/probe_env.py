"""Discover the broker's symbol naming and prove we can select + quote them."""
import json
import sys
import traceback

import MetaTrader5 as mt5


def as_dict(obj):
    if obj is None:
        return None
    try:
        return {k: obj[k] for k in obj._asdict()}
    except Exception:
        try:
            return obj._asdict()
        except Exception:
            return str(obj)


out = {"stage": "start"}
try:
    if not mt5.initialize():
        out["stage"] = "initialize failed"
        out["last_error"] = mt5.last_error()
        print(json.dumps(out, indent=2, default=str))
        sys.exit(1)

    out["account"] = as_dict(mt5.account_info())
    symbols = mt5.symbols_get() or []
    names = [s.name for s in symbols]
    out["symbol_count"] = len(names)
    out["symbol_names_first40"] = names[:40]

    # Exness commonly suffixes instruments; find the real names
    keys = ("EURUSD", "XAUUSD", "XAGUSD", "GBPUSD", "USDJPY", "US100", "USTEC",
            "NAS100", "SP500", "US500", "BTCUSD", "ETHUSD", "USOIL", "XTIUSD")
    cands = sorted({n for n in names for k in keys if n.upper().startswith(k)})
    out["candidates"] = cands[:60]

    probes = {}
    for n in cands[:10]:
        sel = mt5.symbol_select(n, True)
        si = mt5.symbol_info(n)
        tk = mt5.symbol_info_tick(n)
        probes[n] = {
            "selected": bool(sel),
            "visible": bool(si.visible) if si else None,
            "digits": si.digits if si else None,
            "point": si.point if si else None,
            "spread": si.spread if si else None,
            "volume_min": si.volume_min if si else None,
            "volume_step": si.volume_step if si else None,
            "volume_max": si.volume_max if si else None,
            "trade_mode": si.trade_mode if si else None,
            "bid": tk.bid if tk else None,
            "ask": tk.ask if tk else None,
            "time": tk.time if tk else None,
        }
    out["probes"] = probes

    # can we read history for the first candidate?
    if cands:
        rates = mt5.copy_rates_from_pos(cands[0], mt5.TIMEFRAME_M5, 0, 3)
        out["history_check"] = {
            "symbol": cands[0],
            "rows": 0 if rates is None else len(rates),
            "last": None if rates is None or len(rates) == 0 else [float(x) for x in rates[-1]],
        }
    out["stage"] = "ok"
except Exception:
    out["stage"] = "exception"
    out["traceback"] = traceback.format_exc()
finally:
    try:
        mt5.shutdown()
    except Exception:
        pass

print(json.dumps(out, indent=2, default=str))