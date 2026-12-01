"""Economic calendar blackout (method v2, R5).

Fetched from inside the runner, which has open internet access - the agent's own
sandbox cannot reach this host at all. The response is cached in state/calendar.json
so a six-minute run does not spend its time on HTTP.

Fails open: if the feed cannot be read, trading is not blocked, but the caller is
told the calendar is unavailable so the session can say so in its report.
"""
import datetime as dt
import json
import os
import time
import urllib.request

CAL_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, "..", "state", "calendar.json")
MAX_AGE_S = 3 * 3600
BLACKOUT_MIN = float(os.environ.get("EVENT_BLACKOUT_MIN", "30"))
MAJOR_MIN = float(os.environ.get("EVENT_MAJOR_MIN", "15"))
MAJOR_KEYS = ("non-farm", "nonfarm", "cpi", "fomc", "interest rate decision",
              "federal funds rate", "unemployment rate", "gdp")


def _fetch():
    try:
        req = urllib.request.Request(CAL_URL, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=20) as r:
            raw = json.loads(r.read().decode("utf-8", "replace"))
    except Exception as e:
        return None, str(e)[:120]
    events = []
    for e in raw if isinstance(raw, list) else []:
        try:
            when = dt.datetime.fromisoformat(str(e.get("date", "")))
            if when.tzinfo is None:
                when = when.replace(tzinfo=dt.UTC)
            events.append({"when": when.astimezone(dt.UTC).timestamp(),
                           "country": str(e.get("country", "")).upper(),
                           "title": str(e.get("title", "")),
                           "impact": str(e.get("impact", "")).lower()})
        except Exception:
            continue
    try:
        os.makedirs(os.path.dirname(CACHE), exist_ok=True)
        with open(CACHE, "w") as f:
            json.dump({"_ts": time.time(), "events": events}, f)
    except Exception:
        pass
    return events, None


def _load():
    try:
        with open(CACHE) as f:
            d = json.load(f)
        if time.time() - d.get("_ts", 0) < MAX_AGE_S:
            return d.get("events") or [], None
    except Exception:
        pass
    return None, None


def events():
    ev, err = _load()
    if ev is not None:
        return ev, err
    return _fetch()


def _is_major(title):
    t = title.lower()
    return any(k in t for k in MAJOR_KEYS)


def blackout(currencies, now=None):
    """(blocked, reason, meta). Blocks entry shortly before a high-impact print."""
    now = now or time.time()
    ev, err = events()
    if not ev:
        return False, "calendar unavailable", {"calendar_error": err}
    cc = [c.upper() for c in (currencies or [])]
    for e in ev:
        if e["country"] not in cc:
            continue
        if e["impact"] not in ("high", "3"):
            continue
        delta_min = (e["when"] - now) / 60.0
        if 0 <= delta_min <= BLACKOUT_MIN:
            return True, "high-impact %s %s in %.0f min" % (e["country"], e["title"], delta_min), e
    return False, "ok", {"checked": len(ev)}


def major_within(currencies, minutes=None, now=None):
    """(soon, meta) for the events a position must not be carried through."""
    minutes = MAJOR_MIN if minutes is None else minutes
    now = now or time.time()
    ev, err = events()
    if not ev:
        return False, {"calendar_error": err}
    cc = [c.upper() for c in (currencies or [])]
    for e in ev:
        if e["country"] not in cc or e["impact"] not in ("high", "3"):
            continue
        delta_min = (e["when"] - now) / 60.0
        if 0 <= delta_min <= minutes and _is_major(e["title"]):
            return True, e
    return False, None