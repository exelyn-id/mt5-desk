"""Re-shape an open position: trim volume and move the stop to a structural level.

Env: SYMBOL, KEEP (target lots), SL, optional TP.
Order of operations matters: trim first, then move the stop, so the account is
never briefly holding full size with a wider stop.
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import MetaTrader5 as mt5

MAGIC = 20261127


def main():
    sym = os.environ.get("SYMBOL", "").strip()
    keep = float(os.environ.get("KEEP") or 0)
    sl = float(os.environ.get("SL") or 0)
    tp_in = (os.environ.get("TP") or "").strip()
    if not sym or keep <= 0 or sl <= 0:
        return {"stage": "bad input", "symbol": sym, "keep": keep, "sl": sl}

    if not mt5.initialize():
        return {"stage": "init failed", "last_error": mt5.last_error()}
    si = mt5.symbol_info(sym)
    pos = None
    for p in (mt5.positions_get() or []):
        if p.symbol == sym:
            pos = p
            break
    if not pos:
        return {"stage": "no position on symbol", "symbol": sym}
    out = {"stage": "pre", "symbol": sym, "volume_before": pos.volume,
           "entry": pos.price_open, "sl_before": pos.sl, "tp_before": pos.tp,
           "keep": keep, "new_sl": sl, "digits": si.digits}

    step = si.volume_step or 0.01
    trim = round(pos.volume - keep, 2)
    if trim >= step:
        tk = mt5.symbol_info_tick(sym)
        is_buy = pos.type == mt5.POSITION_TYPE_BUY
        req = {
            "action": mt5.TRADE_ACTION_DEAL, "symbol": sym, "position": pos.ticket,
            "volume": trim,
            "type": mt5.ORDER_TYPE_SELL if is_buy else mt5.ORDER_TYPE_BUY,
            "price": float(tk.bid if is_buy else tk.ask),
            "deviation": 40, "magic": MAGIC, "comment": "hermes-trim",
            "type_time": mt5.ORDER_TIME_GTC,
        }
        res = None
        for filling in (mt5.ORDER_FILLING_IOC, mt5.ORDER_FILLING_FOK, mt5.ORDER_FILLING_RETURN):
            r = mt5.order_send(dict(req, type_filling=filling))
            if r is not None and r.retcode == mt5.TRADE_RETCODE_DONE:
                res = r
                break
        out["trim"] = {"volume": trim, "request": req,
                       "result": (res._asdict() if res is not None else None),
                       "retcode": getattr(res, "retcode", None)}
        if res is None:
            out["stage"] = "trim failed, stop left untouched"
            return out
        time.sleep(1.0)
    else:
        out["trim"] = {"volume": 0, "note": "already at or below target"}

    for p in (mt5.positions_get() or []):
        if p.symbol == sym:
            pos = p
            break
    new_tp = float(tp_in) if tp_in else pos.tp
    req = {"action": mt5.TRADE_ACTION_SLTP, "symbol": sym, "position": pos.ticket,
           "sl": round(sl, si.digits), "tp": round(new_tp, si.digits) if new_tp else 0.0}
    r = mt5.order_send(req)
    out["sltp"] = {"request": req,
                   "retcode": getattr(r, "retcode", None),
                   "comment": getattr(r, "comment", None)}
    out["stage"] = "retuned" if getattr(r, "retcode", None) == mt5.TRADE_RETCODE_DONE else "sltp rejected"

    time.sleep(1.0)
    for p in (mt5.positions_get() or []):
        if p.symbol == sym:
            risk = abs(p.price_open - p.sl) * (si.trade_tick_value / si.trade_tick_size) * p.volume
            out["position"] = {"ticket": p.ticket, "volume": p.volume, "entry": p.price_open,
                               "sl": p.sl, "tp": p.tp, "price": p.price_current,
                               "profit": p.profit, "risk_usd_at_sl": round(risk, 2)}
    mt5.shutdown()
    return out


if __name__ == "__main__":
    print(json.dumps(main(), indent=1, default=str))