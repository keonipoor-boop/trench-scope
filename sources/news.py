"""NEWS + TRENDING: what was happening in the world when a coin launched. Free, no key needed.

A lot of runners are a real-world event turned into a ticker (someone famous dies, gets arrested, a viral clip...), and the coin
itself often never says so. For runners with no clear catalyst yet, this source:
  1. works out the coin's SUBJECT from its name ("BUFFETTCOIN" -> "buffett", "PeanutTheSquirrel" -> "peanut squirrel")
  2. searches Google News (RSS) for that subject from 2 days before launch to 1 day after -> headlines that mention it
  3. checks Wikipedia: the subject's article page views on launch day vs its usual day -> trending spike (e.g. 40x)
The NEWS catalyst rule (catalysts/news.py) turns a hit into the "why it ran"; the 𝕏 POSTS tab lists the headlines."""
from __future__ import annotations

import html
import re
import statistics
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import quote

from sources.base import Source

SUFFIXES = ("coin", "token", "inu", "sol", "onsol", "fun", "meme", "official", "classic", "2.0", "ai", "cto")
STOP = {"the", "a", "an", "of", "on", "in", "to", "and", "for", "is", "my", "your", "official", "real", "first", "solana",
        "coin", "token", "meme", "inu", "pump", "fun", "sol", "cto", "ai", "x", "dog", "cat", "frog"}
SHOCK = ("dies", "died", "dead", "death", "passes away", "passed away", "killed", "arrested", "charged", "indicted", "resigns",
         "fired", "shot", "crash", "breaking", "announces", "wins", "elected", "banned", "sued", "lawsuit", "viral", "funeral",
         "rip", "obituary", "hospitalized", "attack", "explosion", "verdict", "sentenced", "missing", "escaped")


def subject(coin: dict) -> str | None:
    """The real-world thing the coin is named after, as a search query."""
    name = (coin.get("name") or "").strip() or (coin.get("symbol") or "")
    name = re.sub(r"([a-z])([A-Z])", r"\1 \2", name)                 # camelCase -> words
    words = []
    for w in re.findall(r"[A-Za-z][A-Za-z'.]+", name):
        lw = w.lower().strip("'.")
        for suf in SUFFIXES:                                         # "buffettcoin" -> "buffett"
            if lw.endswith(suf) and len(lw) - len(suf) >= 4:
                lw = lw[: -len(suf)]
                break
        if lw not in STOP and len(lw) >= 3:
            words.append(lw)
    if not words:
        return None
    return " ".join(words[:3])


def parse_rss(xml: str) -> list[dict]:
    out = []
    for item in re.findall(r"<item>(.*?)</item>", xml or "", re.S):
        def tag(t):
            m = re.search(rf"<{t}[^>]*>(.*?)</{t}>", item, re.S)
            return html.unescape(re.sub(r"<!\[CDATA\[|\]\]>", "", m.group(1))).strip() if m else None
        title, link, pub, src = tag("title"), tag("link"), tag("pubDate"), tag("source")
        try:
            ts = int(parsedate_to_datetime(pub).timestamp()) if pub else None
        except (TypeError, ValueError):
            ts = None
        if title and link:
            if src and title.endswith(" - " + src):
                title = title[: -len(src) - 3]
            out.append({"title": title, "url": link, "source": src, "ts": ts})
    return out


def relevant(items: list[dict], subj: str, t0: int, t1: int) -> list[dict]:
    """Headlines inside the window that actually mention the subject (every subject word, or its longest word)."""
    words = subj.split()
    key = max(words, key=len)
    out = []
    for it in items:
        t = (it["title"] or "").lower()
        if not (it.get("ts") and t0 <= it["ts"] <= t1):
            continue
        if all(w in t for w in words) or (len(key) >= 5 and key in t):
            it["shock"] = any(re.search(rf"(?<![a-z]){re.escape(s)}(?![a-z])", t) for s in SHOCK)
            out.append(it)
    out.sort(key=lambda x: (not x["shock"], x["ts"]))
    return out


class News(Source):
    name = "news"
    agent = "CATALYST"
    stage = "expensive"
    order = 45  # after socials (35) and twitter (40): only coins still without a clear catalyst

    WEAK = {None, "meme", "community"}

    def _due(self, c: dict, now: int) -> bool:
        if not c.get("created_ts") or not subject(c):
            return False
        if c.get("primary_catalyst") not in self.WEAK and not c.get("news_ts"):
            return False
        refresh_h = 6 if now - c["created_ts"] < 2 * 86400 else 72  # news catches up for a day or two, then it's settled
        return now - (c.get("news_ts") or 0) > refresh_h * 3600

    def headlines(self, subj: str, launch: int) -> list[dict]:
        d0 = datetime.fromtimestamp(launch - 2 * 86400, timezone.utc).strftime("%Y-%m-%d")
        d1 = datetime.fromtimestamp(launch + 2 * 86400, timezone.utc).strftime("%Y-%m-%d")
        q = quote(f"{subj} after:{d0} before:{d1}")
        xml = self.http_get(f"https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en", rate_key="news", per_min=20)
        return relevant(parse_rss(xml if isinstance(xml, str) else ""), subj, launch - 2 * 86400, launch + 86400)

    def wiki_spike(self, subj: str, launch: int) -> dict:
        """Wikipedia page views for the subject: launch day vs the median of the 14 days before."""
        r = self.http_get(f"https://en.wikipedia.org/w/api.php?action=opensearch&format=json&limit=1&search={quote(subj)}",
                          rate_key="wikipedia", per_min=60)
        titles = r[1] if isinstance(r, list) and len(r) > 1 else []
        if not titles:
            return {}
        title = titles[0]
        day = lambda ts: datetime.fromtimestamp(ts, timezone.utc).strftime("%Y%m%d")
        url = ("https://wikimedia.org/api/rest_v1/metrics/pageviews/per-article/en.wikipedia/all-access/user/"
               f"{quote(title.replace(' ', '_'), safe='')}/daily/{day(launch - 15 * 86400)}/{day(launch + 86400)}")
        pv = self.http_get(url, rate_key="wikipedia", per_min=60)
        items = (pv or {}).get("items") or []
        if len(items) < 5:
            return {}
        launch_day = day(launch)
        before = [i["views"] for i in items if i["timestamp"][:8] < launch_day][-14:]
        peak = max((i["views"] for i in items if i["timestamp"][:8] >= launch_day), default=None)
        base = statistics.median(before) if before else None
        if not base or peak is None:
            return {}
        return {"wiki_title": title, "wiki_views": peak, "wiki_base": int(base), "wiki_spike": round(peak / max(base, 1), 1),
                "wiki_url": "https://en.wikipedia.org/wiki/" + quote(title.replace(" ", "_"))}

    def enrich(self, coins):
        now = int(time.time())
        due = sorted([c for c in coins if self._due(c, now)], key=lambda c: -(c.get("ath_mcap") or 0))[: self.conf.get("coins_per_scan", 20)]
        out = {}
        for c in due:
            subj = subject(c)
            upd = {"news_ts": now, "news_query": subj}
            try:
                hits = self.headlines(subj, c["created_ts"])
                upd["news"] = [{k: h.get(k) for k in ("title", "url", "source", "ts", "shock")} for h in hits[:6]]
            except Exception:
                pass  # a failed lookup is retried next refresh; never blocks the scan
            try:
                upd.update(self.wiki_spike(subj, c["created_ts"]))
            except Exception:
                pass
            out[c["mint"]] = upd
        return out

    def doctor(self):
        try:
            xml = self.http_get("https://news.google.com/rss/search?q=solana&hl=en-US&gl=US&ceid=US:en", rate_key="news", per_min=20)
            n = len(parse_rss(xml if isinstance(xml, str) else ""))
            return [("Google News RSS", n > 0, f"{n} headlines")]
        except Exception as e:
            return [("Google News RSS", False, str(e)[:120])]
