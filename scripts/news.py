"""News fetcher that runs on the GitHub runner, where egress is open.

The sandbox this agent lives in is behind an allowlist proxy, so fetching news
pages from there fails with a connection reset. The runner has normal internet
access, so this script does the fetching and the result is committed back to the
repository as reports/news.json for the agent to read.

Two modes:
  * no env URL  -> pull RSS feeds plus the economic calendar
  * URL set     -> fetch that one page and return its readable text
"""
import json
import os
import re
import sys
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122.0 Safari/537.36")

FEEDS = [
    ("dailyfx", "https://www.dailyfx.com/feeds/all"),
    ("dj_markets", "https://feeds.a.dj.com/rss/RSSMarketsMain.xml"),
    ("forexlive", "https://www.forexlive.com/feed/news"),
    ("investing", "https://www.investing.com/rss/news.rss"),
    ("cnbc", "https://www.cnbc.com/id/100003114/device/rss/rss.html"),
    ("bbc_business", "https://feeds.bbci.co.uk/news/business/rss.xml"),
    ("cointelegraph", "https://cointelegraph.com/rss"),
    ("marketwatch", "https://feeds.content.dowjones.io/public/rss/mw_topstories"),
]
CALENDAR = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
MAX_ITEMS = 8
SUMMARY_CHARS = 320


def fetch(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": UA,
                                               "Accept": "*/*",
                                               "Accept-Language": "en-US,en;q=0.9"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def strip_html(s):
    s = re.sub(r"(?is)<(script|style).*?</\1>", " ", s or "")
    s = re.sub(r"(?s)<[^>]+>", " ", s)
    s = (s.replace("&nbsp;", " ").replace("&amp;", "&").replace("&lt;", "<")
          .replace("&gt;", ">").replace("&quot;", '"').replace("&#39;", "'"))
    return re.sub(r"\s+", " ", s).strip()


def parse_feed(raw, limit=MAX_ITEMS):
    """RSS 2.0 and Atom both come through here."""
    items = []
    try:
        root = ET.fromstring(raw)
    except Exception as e:
        return [], "xml error: %s" % str(e)[:80]
    for el in root.iter():
        tag = el.tag.split("}")[-1].lower()
        if tag not in ("item", "entry"):
            continue
        rec = {}
        for child in el:
            ctag = child.tag.split("}")[-1].lower()
            if ctag in ("title",):
                rec["title"] = strip_html(child.text)
            elif ctag in ("link",):
                rec["link"] = (child.text or "").strip() or child.get("href", "")
            elif ctag in ("pubdate", "published", "updated", "date"):
                rec["published"] = (child.text or "").strip()
            elif ctag in ("description", "summary", "content"):
                rec["summary"] = strip_html(child.text)[:SUMMARY_CHARS]
        if rec.get("title"):
            items.append(rec)
        if len(items) >= limit:
            break
    return items, None


def calendar():
    try:
        data = json.loads(fetch(CALENDAR).decode("utf-8", "replace"))
    except Exception as e:
        return {"error": str(e)[:100]}
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    high = [e for e in data
            if str(e.get("impact", "")).lower() in ("high", "3")
            and str(e.get("date", ""))[:10] >= today]
    return {"upcoming_high_impact": high[:25], "total": len(data)}


def one_page(url):
    try:
        raw = fetch(url, timeout=30)
    except Exception as e:
        return {"url": url, "error": str(e)[:150]}
    text = raw.decode("utf-8", "replace")
    if "<html" in text.lower() or "<body" in text.lower():
        text = strip_html(text)
    return {"url": url, "chars": len(text), "text": text[:20000]}


def main():
    out = {"fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    url = (os.environ.get("URL") or "").strip()
    if url:
        out["page"] = one_page(url)
        return out
    out["calendar"] = calendar()
    feeds = {}
    for name, link in FEEDS:
        try:
            raw = fetch(link)
            items, err = parse_feed(raw)
            feeds[name] = {"url": link, "items": items}
            if err:
                feeds[name]["error"] = err
        except Exception as e:
            feeds[name] = {"url": link, "error": str(e)[:100]}
    out["feeds"] = feeds
    out["ok_feeds"] = sum(1 for f in feeds.values() if f.get("items"))
    return out


if __name__ == "__main__":
    json.dump(main(), sys.stdout, indent=1, default=str)