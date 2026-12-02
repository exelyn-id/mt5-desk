"""v3 location engine: order blocks, fair value gaps, M5 structure shift.

Definitions are mechanical on purpose so they can be tested and falsified:

  * order block - the last opposite-colour candle before a candle that CLOSES
    beyond the previous `lookback` bars' extreme (a break of structure)
  * fair value gap - three candles where candle[i-1].high < candle[i+1].low
    (bullish) or candle[i-1].low > candle[i+1].high (bearish)
  * invalidated - a later candle CLOSED through the far side of the zone;
    that zone is dead and is never used again
  * fresh - price has not traded into the zone since it formed
  * structure shift (M5) - the last closed M5 candle closes beyond the most
    recent fractal swing in the trade's direction
"""
import os

LOOKBACK = int(os.environ.get("ZONE_LOOKBACK", "10"))
FRACTAL_K = int(os.environ.get("ZONE_FRACTAL_K", "2"))


def _hi(b):
    return b["high"]


def _lo(b):
    return b["low"]


def order_blocks(bars, side, lookback=LOOKBACK):
    out = []
    for i in range(lookback, len(bars)):
        prior_hi = max(_hi(b) for b in bars[i - lookback:i])
        prior_lo = min(_lo(b) for b in bars[i - lookback:i])
        if side == "BUY" and bars[i]["close"] > prior_hi:
            j = i - 1
            while j >= 0 and bars[j]["close"] >= bars[j]["open"]:
                j -= 1
            if j >= 0:
                out.append({"kind": "ob", "top": bars[j]["high"], "bottom": bars[j]["low"],
                            "at": j, "break_at": i, "note": "last down candle before BOS up"})
        elif side == "SELL" and bars[i]["close"] < prior_lo:
            j = i - 1
            while j >= 0 and bars[j]["close"] <= bars[j]["open"]:
                j -= 1
            if j >= 0:
                out.append({"kind": "ob", "top": bars[j]["high"], "bottom": bars[j]["low"],
                            "at": j, "break_at": i, "note": "last up candle before BOS down"})
    return out


def fvgs(bars, side):
    out = []
    for i in range(1, len(bars) - 1):
        a, c = bars[i - 1], bars[i + 1]
        if side == "BUY" and a["high"] < c["low"]:
            out.append({"kind": "fvg", "top": c["low"], "bottom": a["high"],
                        "at": i, "break_at": i + 1, "note": "3-candle bullish imbalance"})
        elif side == "SELL" and a["low"] > c["high"]:
            out.append({"kind": "fvg", "top": a["low"], "bottom": c["high"],
                        "at": i, "break_at": i + 1, "note": "3-candle bearish imbalance"})
    return out


def annotate(zones, bars, side):
    """Mark each zone as touched / fresh / invalid given what happened after it."""
    for z in zones:
        start = z.get("break_at", z["at"]) + 1
        touched, invalid = 0, False
        for b in bars[start:]:
            if side == "BUY":
                if _lo(b) <= z["top"]:
                    touched += 1
                if b["close"] < z["bottom"]:
                    invalid = True
                    break
            else:
                if _hi(b) >= z["bottom"]:
                    touched += 1
                if b["close"] > z["top"]:
                    invalid = True
                    break
        z["touched"] = touched
        z["invalid"] = invalid
        z["fresh"] = touched == 0
    return zones


def active(zones, bars, side, price, max_dist):
    """Unmitigated zones on the right side of price, nearest first."""
    live = [z for z in annotate(zones, bars, side) if not z["invalid"]]
    if side == "BUY":
        cand = [z for z in live if z["top"] <= price and (price - z["top"]) <= max_dist]
        cand.sort(key=lambda z: -z["top"])
    else:
        cand = [z for z in live if z["bottom"] >= price and (z["bottom"] - price) <= max_dist]
        cand.sort(key=lambda z: z["bottom"])
    return cand


def swings(bars, k=FRACTAL_K):
    """(high indices, low indices) of fractal swings."""
    hi, lo = [], []
    for i in range(k, len(bars) - k):
        others = [j for j in range(i - k, i + k + 1) if j != i]
        if all(bars[i]["high"] >= bars[j]["high"] for j in others):
            hi.append(i)
        if all(bars[i]["low"] <= bars[j]["low"] for j in others):
            lo.append(i)
    return hi, lo


def structure_shift(m5, side, k=FRACTAL_K):
    """Did the last closed M5 candle take out the most recent M5 swing?"""
    if len(m5) < 12:
        return False, None
    hist = m5[:-1]
    hi, lo = swings(hist, k)
    last = m5[-1]
    if side == "BUY":
        if not hi:
            return False, None
        level = hist[hi[-1]]["high"]
        return last["close"] > level, level
    if not lo:
        return False, None
    level = hist[lo[-1]]["low"]
    return last["close"] < level, level


def nearest_target(bars, side, price, k=FRACTAL_K):
    """Nearest structural level in the trade's direction, for the take profit."""
    hi, lo = swings(bars, k)
    if side == "BUY":
        cand = [bars[i]["high"] for i in hi if bars[i]["high"] > price]
        return min(cand) if cand else (max(_hi(b) for b in bars) if bars else None)
    cand = [bars[i]["low"] for i in lo if bars[i]["low"] < price]
    return max(cand) if cand else (min(_lo(b) for b in bars) if bars else None)


def last_swing_low(m5, k=FRACTAL_K):
    """For a structural trailing stop on a long."""
    hi, lo = swings(m5, k)
    return m5[lo[-1]]["low"] if lo else None


def last_swing_high(m5, k=FRACTAL_K):
    hi, lo = swings(m5, k)
    return m5[hi[-1]]["high"] if hi else None