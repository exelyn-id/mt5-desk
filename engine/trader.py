"""Risk-first execution engine for the Exness demo account.

Design rules, deliberately encoded rather than left to judgement:
  * risk per trade is a fixed fraction of equity (default 5 %)
  * a hard daily stop (default 16 %) ends trading for the UTC day
  * position size is derived from the stop distance, never guessed
  * every decision is written to a log with the numbers that produced it

Run with EXECUTE=0 (default) to size trades and log them without sending.
"""
import json
import os
import sys
import time

# the embeddable Python ships a ._pth file, which isolates sys.path and does
# NOT add the script's own directory - do it explicitly or sibling imports fail
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import MetaTrader5 as mt5

import events
import exits
import guard
import ta

RISK_PER_TRADE = float(os.environ.get("RISK_PER_TRADE", "0.05"))
DAILY_STOP = float(os.environ.get("DAILY_STOP", "0.16"))
EXECUTE = os.environ.get("EXECUTE", "0") == "1"
MAGIC = 20261127
MAX_SPREAD_POINTS = float(os.environ.get("MAX_SPREAD_POINTS", "60"))
MAX_STRETCH = float(os.environ.get("MAX_STRETCH", "2.0"))
MIN_SCORE = float(os.environ.get("MIN_SCORE", "0.35"))
MAX_TRADES = int(os.environ.get("MAX_TRADES_PER_DAY", "0"))  # 0 = no cap, guard governs
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
STATE_PATH = os.environ.get("STATE_PATH") or os.path.join(ROOT, "state", "risk.json")
LOG_PATH = os.environ.get("LOG_PATH") or os.path.join(ROOT, "reports", "decisions.jsonl")
META_PATH = os.environ.get("META_PATH") or os.path.join(ROOT, "state", "positions.json")

# liquid instruments worth scanning on this account (Exness 'm' suffix)
CANDIDATES = [
    "BTCUSDm", "ETHUSDm", "XAUUSDm", "US500m", "USTECm",
    "EURUSDm", "GBPUSDm", "USDJPYm", "XAGUSDm", "USOILm",
]
TF = mt5.TIMEFRAME_M5
BARS = 120


def iso_day(ts=None):
    return time.strftime("%Y-%m-%d", time.gmtime(ts))


def load_state(equity):
    try:
        with open(STATE_PATH) as f:
            st = json.load(f)
    except Exception:
        st = {}
    today = iso_day()
    if st.get("day") != today or not st.get("day_start_equity"):
        st = {"day": today, "day_start_equity": equity, "trades_today": 0,
              "day_baseline_source": "run_start"}
    return st


def atr(rates, period=14):
    trs = []
    for i in range(1, len(rates)):
        h, l, pc = rates[i]["high"], rates[i]["low"], rates[i - 1]["close"]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    if len(trs) < period:
        return None
    return sum(trs[-period:]) / period


def score_symbol(name):
    """Momentum/trend quality on M5: |close - SMA20| in ATR units."""
    if not mt5.symbol_select(name, True):
        return None
    time.sleep(0.4)
    si = mt5.symbol_info(name)
    tk = mt5.symbol_info_tick(name)
    if not si or not tk or tk.bid <= 0 or tk.ask <= 0:
        return None
    if si.spread and si.spread > MAX_SPREAD_POINTS:
        return None
    rates = mt5.copy_rates_from_pos(name, TF, 0, BARS)
    if rates is None or len(rates) < 60:
        return None
    a = atr(rates)
    if not a or a <= 0:
        return None
    closes = [r["close"] for r in rates]
    sma20 = sum(closes[-20:]) / 20
    sma50 = sum(closes[-50:]) / 50
    mid = (tk.bid + tk.ask) / 2
    trend = (sma20 - sma50) / a
    stretch = (mid - sma20) / a
    # do not chase: entering 2+ ATR away from the mean with a 1.5 ATR stop is
    # how a good trend becomes a bad trade
    if abs(stretch) > MAX_STRETCH:
        return None
    return {
        "symbol": name, "bid": tk.bid, "ask": tk.ask, "digits": si.digits,
        "point": si.point, "spread": si.spread, "atr": a,
        "sma20": sma20, "sma50": sma50, "trend": trend, "stretch": stretch,
        "tick_value": si.trade_tick_value, "tick_size": si.trade_tick_size,
        "volume_min": si.volume_min, "volume_max": si.volume_max,
        "volume_step": si.volume_step, "filling": si.filling_mode,
        "trade_mode": si.trade_mode, "stops_level": si.trade_stops_level,
    }


def ta_view(name, tf, n=BARS):
    """Bars -> structured technical view, or None when there is not enough data."""
    rates = mt5.copy_rates_from_pos(name, tf, 0, n)
    if rates is None or len(rates) < 60:
        return None
    bars = [{"open": r["open"], "high": r["high"], "low": r["low"], "close": r["close"]}
            for r in rates]
    return ta.analyse(bars)


def _bars(sym, tf, n):
    r = mt5.copy_rates_from_pos(sym, tf, 0, n)
    if r is None:
        return []
    return [{"open": x["open"], "high": x["high"], "low": x["low"], "close": x["close"]}
            for x in r]


def pick_setup(name):
    """Entry timing from M5, direction confirmed on H1. Both must agree."""
    if not mt5.symbol_select(name, True):
        return None
    time.sleep(0.4)
    si = mt5.symbol_info(name)
    tk = mt5.symbol_info_tick(name)
    if not si or not tk or tk.bid <= 0 or tk.ask <= 0:
        return None
    if si.spread and si.spread > MAX_SPREAD_POINTS:
        return None
    m5 = ta_view(name, mt5.TIMEFRAME_M5)
    h1 = ta_view(name, mt5.TIMEFRAME_H1, 300)
    if not m5 or not h1:
        return None
    if m5["score"] * h1["score"] <= 0:
        return None                      # timeframes disagree: stand aside
    if abs(m5["score"]) < MIN_SCORE or abs(h1["score"]) < MIN_SCORE:
        return None
    if abs(m5["dist_ema20_atr"] or 0) > MAX_STRETCH:
        return None                      # too extended to enter late
    return {
        "symbol": name, "bid": tk.bid, "ask": tk.ask, "digits": si.digits,
        "point": si.point, "spread": si.spread, "atr": m5["atr"],
        "trend": m5["score"], "htf": h1["score"],
        "stretch": m5["dist_ema20_atr"] or 0.0, "rsi": m5["rsi"],
        "tick_value": si.trade_tick_value, "tick_size": si.trade_tick_size,
        "volume_min": si.volume_min, "volume_max": si.volume_max,
        "volume_step": si.volume_step, "filling": si.filling_mode,
        "trade_mode": si.trade_mode, "stops_level": si.trade_stops_level,
        "m5": {"score": m5["score"], "rsi": m5["rsi"], "atr": m5["atr"]},
        "h1": {"score": h1["score"], "rsi": h1["rsi"], "atr": h1["atr"]},
    }


def size_position(info, side, sl_distance):
    """volume so that (sl_distance) costs exactly RISK_PER_TRADE of equity."""
    tick_value = info["tick_value"]
    tick_size = info["tick_size"]
    if not tick_value or not tick_size:
        return None, "missing tick value/size"
    ticks = sl_distance / tick_size
    loss_per_lot = ticks * tick_value
    if loss_per_lot <= 0:
        return None, "non-positive loss per lot"
    equity = mt5.account_info().equity
    risk_money = equity * RISK_PER_TRADE
    raw = risk_money / loss_per_lot
    step = info["volume_step"] or 0.01
    vol = round(raw / step) * step
    vol = max(info["volume_min"] or step, min(vol, info["volume_max"] or vol))
    return round(vol, 2), None


def send_order(info, side, volume, sl, tp, comment):
    tick = mt5.symbol_info_tick(info["symbol"])
    price = tick.ask if side == "BUY" else tick.bid
    order_type = mt5.ORDER_TYPE_BUY if side == "BUY" else mt5.ORDER_TYPE_SELL
    fm = info["filling"] or 0
    filling = mt5.ORDER_FILLING_IOC if fm & 1 else mt5.ORDER_FILLING_FOK
    req = {
        "action": mt5.TRADE_ACTION_DEAL,
        "symbol": info["symbol"],
        "volume": float(volume),
        "type": order_type,
        "price": float(price),
        "sl": float(sl),
        "tp": float(tp),
        "deviation": 30,
        "magic": MAGIC,
        "comment": comment[:26],
        "type_time": mt5.ORDER_TIME_GTC,
        "type_filling": filling,
    }
    res = mt5.order_send(req)
    return req, (res._asdict() if res is not None else None)


def main():
    out = {"stage": "start", "execute": EXECUTE, "decisions": []}
    if not mt5.initialize():
        out["stage"] = "init failed"; out["last_error"] = mt5.last_error()
        return out

    acct = mt5.account_info()
    equity = acct.equity
    out["account"] = {"login": acct.login, "equity": equity, "balance": acct.balance,
                      "currency": acct.currency, "leverage": acct.leverage,
                      "trade_allowed": acct.trade_allowed}
    state = load_state(equity)
    out["state"] = state

    # always show what is actually open at the broker
    def _d(o):
        try:
            return {k: o[k] for k in o._asdict()}
        except Exception:
            return str(o)
    out["positions"] = [_d(p) for p in (mt5.positions_get() or [])]
    out["orders"] = [_d(o) for o in (mt5.orders_get() or [])][:10]

    # manage what is already open before considering anything new
    out["exit_actions"] = exits.manage(mt5, META_PATH, mt5.TIMEFRAME_M5,
                                       lambda s, tf, n: _bars(s, tf, n),
                                       dry_run=not EXECUTE)
    if out["exit_actions"]:
        acct = mt5.account_info()
        equity = acct.equity
        out["account"]["equity"] = equity

    dstats = guard.stats(mt5)
    out["daily"] = dstats
    # prove the calendar feed is actually reachable from inside Wine; R5 silently
    # fails open otherwise, and a safety rule that is quietly off is worse than none
    try:
        ev_blocked, ev_why, ev_meta = events.blackout(["USD"])
        out["calendar_probe"] = {"blocked": ev_blocked, "reason": ev_why,
                                 "checked": (ev_meta or {}).get("checked"),
                                 "error": (ev_meta or {}).get("calendar_error")}
    except Exception as e:
        out["calendar_probe"] = {"error": str(e)[:120]}

    # daily drawdown is reported even during an exits-only pass.
    # The baseline is balance minus today's realised result, which is what the
    # day actually started with; equity-at-first-run can be hours late and can
    # even sit above the starting equity, hiding a real drawdown.
    base = dstats.get("day_start_balance_est") or state["day_start_equity"]
    dd = 1 - (equity / base) if base else 0
    out["day_drawdown"] = round(dd, 4)
    out["day_baseline"] = {"used": round(base, 2) if base else None,
                           "from_state": state["day_start_equity"],
                           "source": "balance minus realised today" if dstats.get("day_start_balance_est") else "run start"}

    if os.environ.get("EXITS_ONLY") == "1":
        # managed what is open, then stop: no new entries in this pass
        out["stage"] = "exits managed, entries skipped (EXITS_ONLY)"
        out["exits_only"] = True
        return out

    if dd >= DAILY_STOP:
        out["stage"] = "blocked: daily stop reached"
        out["blocked"] = {"drawdown": dd, "limit": DAILY_STOP}
        return out
    if not acct.trade_allowed:
        out["stage"] = "blocked: trading not allowed by terminal"
        return out

    allowed, why, _ = guard.check(mt5)
    if not allowed:
        out["stage"] = "blocked: " + why
        out["blocked"] = dstats
        return out

    # method v2 (R9): every entry must rest at a level as a pending order, so the
    # runner's six-minute latency cannot move the entry price. The legacy market
    # path stays available only behind an explicit flag.
    if os.environ.get("ALLOW_MARKET_ENTRY", "0") != "1":
        out["stage"] = "exits managed; entries only via arm/pending (method v2)"
        out["method"] = {"rule_version": "v2", "market_entry_disabled": True}
        return out

    open_syms = {p.get("symbol") for p in out["positions"]}
    ranked = []
    for name in CANDIDATES:
        if name in open_syms:
            continue          # already exposed to this symbol: no doubling up
        info = pick_setup(name)
        if info:
            ranked.append(info)
    if not ranked:
        out["stage"] = "no setup: nothing passed the multi-timeframe filter"
        return out
    ranked.sort(key=lambda i: abs(i["trend"]) * (0.5 + abs(i["htf"])), reverse=True)
    best = ranked[0]
    out["scanned"] = [{"symbol": r["symbol"], "m5": round(r["trend"], 2),
                       "h1": round(r["htf"], 2), "stretch": round(r["stretch"], 2),
                       "rsi": round(r["rsi"] or 0, 1), "spread": r["spread"]}
                      for r in ranked]
    out["chosen"] = {k: (round(v, 6) if isinstance(v, float) else v)
                     for k, v in best.items()}

    side = "BUY" if best["trend"] > 0 else "SELL"
    entry = best["ask"] if side == "BUY" else best["bid"]
    sl_distance = 1.5 * best["atr"]
    sl = entry - sl_distance if side == "BUY" else entry + sl_distance
    tp = entry + 2 * sl_distance if side == "BUY" else entry - 2 * sl_distance
    d = best["digits"]
    sl, tp = round(sl, d), round(tp, d)

    volume, err = size_position(best, side, sl_distance)
    decision = {"symbol": best["symbol"], "side": side, "entry": entry,
                "sl": sl, "tp": tp, "sl_distance": round(sl_distance, 6),
                "atr": round(best["atr"], 6), "volume": volume,
                "risk_money": round(equity * RISK_PER_TRADE, 2),
                "size_error": err, "ts": iso_day() + " " + time.strftime("%H:%M:%S", time.gmtime())}
    out["decision"] = decision

    if volume is None:
        out["stage"] = "sizing failed"
        return out

    if EXECUTE:
        req, res = send_order(best, side, volume, sl, tp, "hermes-m2")
        decision["request"] = req
        decision["result"] = res
        ok = bool(res and res.get("retcode") == mt5.TRADE_RETCODE_DONE)
        decision["filled"] = ok
        state["trades_today"] = state.get("trades_today", 0) + (1 if ok else 0)
        if ok:
            # remember the R distance so the exit manager can measure progress
            try:
                meta = json.load(open(META_PATH))
            except Exception:
                meta = {}
            rec = {"symbol": best["symbol"], "side": side, "entry": entry,
                   "r_distance": sl_distance, "opened_at": time.time(),
                   "sl0": sl, "tp0": tp}
            for key in (res.get("order"), res.get("deal")):
                if key:
                    meta[str(key)] = rec
            try:
                os.makedirs(os.path.dirname(META_PATH) or ".", exist_ok=True)
                json.dump(meta, open(META_PATH, "w"), indent=2)
            except Exception as e:
                decision["meta_write_error"] = str(e)
        out["stage"] = "executed" if ok else "order rejected"
    else:
        out["stage"] = "dry run (EXECUTE=0), no order sent"

    try:
        os.makedirs(os.path.dirname(STATE_PATH) or ".", exist_ok=True)
        with open(STATE_PATH, "w") as f:
            json.dump(state, f, indent=2)
    except Exception as e:
        out["state_write_error"] = str(e)
    try:
        os.makedirs(os.path.dirname(LOG_PATH) or ".", exist_ok=True)
        with open(LOG_PATH, "a") as f:
            f.write(json.dumps(decision) + "\n")
    except Exception as e:
        out["log_write_error"] = str(e)

    mt5.shutdown()
    return out


if __name__ == "__main__":
    try:
        print(json.dumps(main(), indent=2, default=str))
    except Exception:
        import traceback
        print(json.dumps({"stage": "exception", "traceback": traceback.format_exc()}, indent=2))
        sys.exit(1)