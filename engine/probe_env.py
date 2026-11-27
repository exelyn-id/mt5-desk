"""Attach to the running MT5 terminal from inside Wine and report live state.

Runs under the *Windows* Python that lives in the Wine prefix, so it can import
the official MetaTrader5 package. Prints JSON to stdout.
"""
import json
import sys
import traceback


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
    import MetaTrader5 as mt5
    out["package"] = "imported"
except Exception:
    out["package"] = "IMPORT FAILED"
    out["traceback"] = traceback.format_exc()
    print(json.dumps(out, indent=2, default=str))
    sys.exit(1)

try:
    # no path/login: attach to the terminal that is already running and authorized
    ok = mt5.initialize()
    out["initialize"] = bool(ok)
    out["last_error"] = mt5.last_error()
    if not ok:
        print(json.dumps(out, indent=2, default=str))
        sys.exit(1)

    out["version"] = list(mt5.version() or [])
    out["terminal"] = as_dict(mt5.terminal_info())
    out["account"] = as_dict(mt5.account_info())

    symbols = mt5.symbols_get() or []
    out["symbol_count"] = len(symbols)

    # a couple of concrete checks a trader would care about
    probes = {}
    for name in ("EURUSD", "XAUUSD", "US100", "BTCUSD"):
        si = mt5.symbol_info(name)
        tick = mt5.symbol_info_tick(name)
        if si is None:
            probes[name] = {"visible": False}
            continue
        probes[name] = {
            "visible": bool(si.visible),
            "digits": si.digits,
            "point": si.point,
            "spread": si.spread,
            "volume_min": si.volume_min,
            "volume_step": si.volume_step,
            "trade_mode": si.trade_mode,
            "tick": as_dict(tick),
        }
    out["probes"] = probes

    rates = mt5.copy_rates_from_pos("EURUSD", mt5.TIMEFRAME_M1, 0, 3)
    out["eurusd_m1_last3"] = [list(map(float, r)) for r in rates] if rates is not None else None

    out["stage"] = "ok"
finally:
    try:
        mt5.shutdown()
    except Exception:
        pass

print(json.dumps(out, indent=2, default=str))