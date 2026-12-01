"""Inventory the tradable universe by asset class, and prove quotes arrive.

Two corrections this makes to earlier conclusions:
  * after subscribing everything and waiting once, every symbol has a live quote
    - the earlier "200 symbols without data" was a scan that asked for a tick
    immediately after selecting, which is too soon;
  * Exness puts every symbol in one "Standard" path, so classes must be derived
    from names and descriptions, not from the folder tree.

A compact summary is printed first so the run log is readable even when the JSON
is truncated.
"""
import collections
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import MetaTrader5 as mt5

WAIT_S = float(os.environ.get("WAIT_S", "6"))
FX = ("EUR", "GBP", "USD", "JPY", "CHF", "AUD", "NZD", "CAD", "CNY", "MXN",
      "ZAR", "TRY", "SEK", "NOK", "SGD", "HKD", "PLN", "HUF", "CZK", "DKK", "ILS", "THB", "INR")
METALS = ("XAU", "XAG", "XPT", "XPD")
CRYPTO = ("BTC", "ETH", "XRP", "SOL", "ADA", "DOG", "LTC", "BCH", "DOT", "AVA",
          "LIN", "BNB", "TRX", "XLM", "MAT", "UNI", "SHI", "PEP")
ENERGY = ("USOIL", "UKOIL", "XNG", "XBR", "WTI", "BRENT", "NGAS")
INDEX_HINTS = ("US500", "USTEC", "US30", "US2000", "UK100", "GER", "DE3", "DE4",
               "FRA", "ES35", "IT40", "SWI", "JP225", "AUS200", "HK50", "CHINA",
               "NETH", "EU50", "STOXX")


def classify(name, desc=""):
    n = name.upper()
    for m in METALS:
        if n.startswith(m):
            return "metal"
    for c in CRYPTO:
        if n.startswith(c):
            return "crypto"
    for e in ENERGY:
        if n.startswith(e):
            return "energy"
    for i in INDEX_HINTS:
        if n.startswith(i):
            return "index"
    if len(n) >= 6 and n[:3] in FX and n[3:6] in FX:
        return "fx"
    d = (desc or "").lower()
    if any(k in d for k in ("inc", "corp", "co.", "ltd", "plc", "holdings",
                            "class a", "pharma", "motors", "bank", "group")):
        return "stock"
    return "other"


def main():
    if not mt5.initialize():
        return {"stage": "init failed", "last_error": mt5.last_error()}
    syms = mt5.symbols_get() or []
    for s in syms:
        try:
            mt5.symbol_select(s.name, True)
        except Exception:
            pass
    time.sleep(WAIT_S)

    classes = collections.defaultdict(lambda: {"count": 0, "tick": 0, "tradeable": 0,
                                               "members": [], "spreads": []})
    total_tick = 0
    for s in syms:
        c = classify(s.name, getattr(s, "description", ""))
        tk = None
        try:
            tk = mt5.symbol_info_tick(s.name)
        except Exception:
            tk = None
        has = bool(tk and (tk.bid or tk.ask))
        total_tick += 1 if has else 0
        d = classes[c]
        d["count"] += 1
        d["tick"] += 1 if has else 0
        full = int(getattr(s, "trade_mode", -1)) == 4
        d["tradeable"] += 1 if full else 0
        if has:
            d["spreads"].append(int(getattr(s, "spread", 0) or 0))
        if len(d["members"]) < 40:
            d["members"].append(s.name)
    out = {"stage": "ok", "total": len(syms), "with_tick": total_tick, "wait_s": WAIT_S, "classes": {}}
    for c, d in sorted(classes.items(), key=lambda kv: -kv[1]["count"]):
        sp = sorted(d["spreads"])
        out["classes"][c] = {"count": d["count"], "with_tick": d["tick"],
                             "tradeable": d["tradeable"],
                             "median_spread": sp[len(sp) // 2] if sp else None,
                             "members": d["members"]}
    mt5.shutdown()
    return out


def summary(rep):
    lines = ["UNIVERSE total=%d with_tick=%d wait=%.0fs"
             % (rep.get("total", 0), rep.get("with_tick", 0), rep.get("wait_s", 0))]
    for c, d in (rep.get("classes") or {}).items():
        lines.append("  %-7s n=%-4d tick=%-4d tradeable=%-4d med_spread=%s"
                     % (c, d["count"], d["with_tick"], d["tradeable"], d["median_spread"]))
        if c in ("stock", "energy", "index", "metal"):
            lines.append("      " + ",".join(d["members"][:12]))
    return lines


if __name__ == "__main__":
    rep = main()
    for line in summary(rep):
        print(line)
    print(json.dumps(rep, default=str))