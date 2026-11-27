"""Indicator maths with no third-party dependency.

Runs inside the Wine Windows Python, which only has numpy from the broker
package, so everything here is plain Python over lists of floats.
"""


def sma(v, p):
    if len(v) < p:
        return None
    return sum(v[-p:]) / p


def ema_series(v, p):
    if len(v) < p:
        return []
    k = 2.0 / (p + 1)
    out = [sum(v[:p]) / p]
    for x in v[p:]:
        out.append(x * k + out[-1] * (1 - k))
    return out


def ema(v, p):
    s = ema_series(v, p)
    return s[-1] if s else None


def rsi(v, p=14):
    if len(v) < p + 1:
        return None
    gains, losses = [], []
    for i in range(1, len(v)):
        d = v[i] - v[i - 1]
        gains.append(max(d, 0.0))
        losses.append(max(-d, 0.0))
    ag = sum(gains[-p:]) / p
    al = sum(losses[-p:]) / p
    if al == 0:
        return 100.0
    rs = ag / al
    return 100.0 - 100.0 / (1.0 + rs)


def atr(bars, p=14):
    """bars: list of dicts/rows with high, low, close."""
    if len(bars) < p + 1:
        return None
    trs = []
    for i in range(1, len(bars)):
        h, l, pc = bars[i]["high"], bars[i]["low"], bars[i - 1]["close"]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    if not trs:
        return None
    return sum(trs[-p:]) / p


def bollinger(v, p=20, k=2.0):
    if len(v) < p:
        return None
    m = sum(v[-p:]) / p
    var = sum((x - m) ** 2 for x in v[-p:]) / p
    sd = var ** 0.5
    return {"mid": m, "up": m + k * sd, "dn": m - k * sd, "width": (2 * k * sd) / m if m else None}


def donchian(bars, p=20):
    if len(bars) < p:
        return None
    hh = max(b["high"] for b in bars[-p:])
    ll = min(b["low"] for b in bars[-p:])
    return {"high": hh, "low": ll}


def macd(v, fast=12, slow=26, sig=9):
    if len(v) < slow + sig:
        return None
    ef, es = ema_series(v, fast), ema_series(v, slow)
    n = min(len(ef), len(es))
    line = [ef[len(ef) - n + i] - es[len(es) - n + i] for i in range(n)]
    signal = ema_series(line, sig)
    if not signal:
        return None
    return {"macd": line[-1], "signal": signal[-1], "hist": line[-1] - signal[-1]}


def slope(v, p=20):
    """Least-squares slope per bar, normalised by price."""
    if len(v) < p:
        return None
    ys = v[-p:]
    n = len(ys)
    mx = (n - 1) / 2.0
    my = sum(ys) / n
    num = sum((i - mx) * (ys[i] - my) for i in range(n))
    den = sum((i - mx) ** 2 for i in range(n))
    if den == 0 or my == 0:
        return None
    return (num / den) / my


def analyse(bars, atr_period=14):
    """One structured technical view from a list of bars (oldest first)."""
    closes = [b["close"] for b in bars]
    a = atr(bars, atr_period)
    if not a or a <= 0:
        return None
    e20, e50, e200 = ema(closes, 20), ema(closes, 50), ema(closes, 200)
    r = rsi(closes)
    m = macd(closes)
    bb = bollinger(closes)
    dc = donchian(bars, 20)
    sl20 = slope(closes, 20)
    px = closes[-1]
    view = {
        "price": px, "atr": a,
        "ema20": e20, "ema50": e50, "ema200": e200,
        "rsi": r, "macd": m, "bb": bb, "dc": dc, "slope20": sl20,
        "dist_ema20_atr": (px - e20) / a if e20 else None,
        "dist_ema50_atr": (px - e50) / a if e50 else None,
    }
    # alignment score in [-1, 1]: stack of EMAs plus slope sign agreement
    s = 0.0
    if e20 and e50 and e200:
        if e20 > e50 > e200:
            s += 0.45
        elif e20 < e50 < e200:
            s -= 0.45
    if sl20:
        s += 0.25 if sl20 > 0 else -0.25
    if m:
        s += 0.15 if m["hist"] > 0 else -0.15
    if r is not None:
        if r > 70:
            s -= 0.15          # overbought: fade the extension, not the trend
        elif r < 30:
            s += 0.15
    view["score"] = max(-1.0, min(1.0, s))
    return view