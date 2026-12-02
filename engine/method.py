"""Method v2: level freshness, breakout quality score, factor labels.

The evidence behind this: of six breakout entries, the two winners broke a fresh
session extreme, while the losers broke levels that had already been tested or
that were crossed before the order existed. So freshness is a hard gate, not a
subtlety - and every component is logged so the rule can be validated on real
trades instead of being assumed right.
"""
import os

RULE_VERSION = "v2"
BQS_MIN = float(os.environ.get("BQS_MIN", "60"))
REJECT_TOUCHES = int(os.environ.get("BQS_REJECT_TOUCHES", "2"))
TOL_ATR = float(os.environ.get("BQS_TOUCH_TOL_ATR", "0.10"))


CRYPTO_BASES = ("BTC", "ETH", "XRP", "SOL", "ADA", "DOG", "LTC", "BCH",
                "DOT", "AVA", "LIN", "BNB", "TRX", "XLM", "MAT", "UNI")


def factor_of(symbol, side):
    """Which macro factor this position actually bets on.

    Six of the first eight trades were long dollar in disguise; the heat cap
    needs that label or it cannot see the concentration. Metals are kept in the
    dollar bucket because the inverse link is strong and well documented; crypto
    is not, because its dollar correlation is weak and unstable - lumping it in
    would block legitimate diversification.
    """
    s = (symbol or "").upper()
    base, quote = s[:3], s[3:6]
    side = (side or "").upper()
    if base in CRYPTO_BASES:
        return "netral"
    if base == "USD":
        return "long_usd" if side == "BUY" else "short_usd"
    if quote == "USD":
        return "short_usd" if side == "BUY" else "long_usd"
    return "netral"


def currencies(symbol):
    """Currencies whose high-impact events matter to this symbol."""
    s = (symbol or "").upper()
    found = []
    for c in ("USD", "EUR", "GBP", "JPY", "CHF", "AUD", "NZD", "CAD",
              "CNY", "MXN", "ZAR", "TRY", "SEK", "NOK", "SGD", "HKD"):
        if s.startswith(c) or s[3:6] == c:
            if c not in found:
                found.append(c)
    return found or ["USD"]          # metals, indices, crypto are dollar driven


def touches(bars, level, side, lookback=20, atr=None, tol_atr=TOL_ATR):
    """How many of the last N bars already reached this level."""
    tol = (atr or 0.0) * tol_atr
    n = 0
    for b in bars[-lookback:]:
        if (side or "").upper() == "BUY":
            if b["high"] >= level - tol:
                n += 1
        else:
            if b["low"] <= level + tol:
                n += 1
    return n


def is_session_extreme(bars, level, side, lookback=96):
    """Is this the highest high / lowest low of roughly the last 24 hours?"""
    if not bars:
        return False
    w = bars[-lookback:]
    if (side or "").upper() == "BUY":
        return level >= max(b["high"] for b in w)
    return level <= min(b["low"] for b in w)


def bqs(bars, level, side, atr, h1_score, cost_atr):
    """Breakout quality, 0-100. Returns pass/fail plus the component breakdown."""
    t = touches(bars, level, side, atr=atr)
    if t >= REJECT_TOUCHES:
        return {"total": 0.0, "pass": False, "touches": t,
                "reject": "level already tested %d times in 20 bars" % t, "parts": {"touches": t}}
    side = (side or "").upper()
    s, parts = 0.0, {"touches": t}
    if h1_score is not None and abs(h1_score) >= 0.7 and ((h1_score > 0) == (side == "BUY")):
        s += 30
        parts["h1_aligned_strong"] = 30
    if t == 0:
        s += 25
        parts["fresh_level"] = 25
    elif t == 1:
        s += 12
        parts["level_tested_once"] = 12
    last = bars[-1] if bars else None
    if last and atr and (last["high"] - last["low"]) >= 1.2 * atr:
        s += 20
        parts["expansion_bar"] = 20
    if is_session_extreme(bars, level, side):
        s += 15
        parts["day_extreme"] = 15
    if cost_atr is not None and cost_atr <= 0.15:
        s += 10
        parts["cheap_spread"] = 10
    return {"total": round(s, 1), "pass": s >= BQS_MIN, "touches": t, "parts": parts}


LQS_MIN = float(os.environ.get("LQS_MIN", "70"))


def chase_ok(side, rsi_m15, dist_ema_atr, rsi_max=70.0, dist_max=1.2):
    """G1: the gate that would have blocked every entry of 1 December.

    Those entries scored 80-100 on momentum while sitting 2.4-2.9 ATR above the
    mean at RSI 75-83. Location has veto power now, so no score can override it.
    """
    if rsi_m15 is None or dist_ema_atr is None:
        return False, "no rsi/ema data"
    if side == "BUY":
        if rsi_m15 > rsi_max:
            return False, "rsi %.1f > %.0f (chasing)" % (rsi_m15, rsi_max)
        if dist_ema_atr > dist_max:
            return False, "%.2f ATR above EMA20 (chasing)" % dist_ema_atr
    else:
        if rsi_m15 < 100.0 - rsi_max:
            return False, "rsi %.1f < %.0f (chasing)" % (rsi_m15, 100.0 - rsi_max)
        if dist_ema_atr < -dist_max:
            return False, "%.2f ATR below EMA20 (chasing)" % dist_ema_atr
    return True, "ok"


def lqs(zone, h1_score, side, m5_shift, rsi_m15, cost_atr):
    """Location quality, 0-100. Zone and structure, not momentum."""
    s, parts = 0.0, {}
    if zone and not zone.get("invalid"):
        s += 30
        parts["zone_active"] = 30
        if zone.get("fresh"):
            parts["zone_fresh"] = True
    if h1_score is not None and abs(h1_score) >= 0.7 and ((h1_score > 0) == (side == "BUY")):
        s += 25
        parts["h1_aligned"] = 25
    if m5_shift:
        s += 20
        parts["m5_structure_shift"] = 20
    if rsi_m15 is not None:
        lo, hi = (40, 65) if side == "BUY" else (35, 60)
        if lo <= rsi_m15 <= hi:
            s += 15
            parts["rsi_mid"] = 15
    if cost_atr is not None and cost_atr <= 0.15:
        s += 10
        parts["cheap_spread"] = 10
    return {"total": round(s, 1), "pass": s >= LQS_MIN, "parts": parts}


def record(bqs_res, factor):
    """Compact tag written next to every entry for later validation."""
    return {"rule_version": RULE_VERSION, "bqs": bqs_res.get("total"),
            "bqs_parts": bqs_res.get("parts"), "touches": bqs_res.get("touches"),
            "factor": factor}