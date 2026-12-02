from catalysts.base import CatalystRule, has_word, text_of

WORDS = ("breaking", "news", "announced", "headline", "today", "election", "verdict", "launch event",
         "lawsuit", "arrested", "dies", "wins", "tariff", "rip", "died", "passed away", "funeral")


def _ago(launch, ts):
    if not (launch and ts):
        return ""
    d = (launch - ts) / 3600
    return f"{d:.0f}h before launch" if d >= 1 else f"{-d:.0f}h after launch" if d <= -1 else "right at launch"


class NewsEvent(CatalystRule):
    """A real-world event behind the coin: headlines about its subject around launch (sources/news.py, Google News) and/or
    a Wikipedia page-view spike that day; else news words in the coin's own text."""
    category = "news"

    def check(self, coin, ctx):
        news, spike = coin.get("news") or [], coin.get("wiki_spike") or 0
        if news:
            top = news[0]
            w = 72 + (12 if top.get("shock") else 0) + (6 if spike >= 5 else 0)  # a death / arrest headline is the whole story
            extra = f" · Wikipedia views {spike:g}x normal" if spike >= 3 else ""
            return (self.category, min(w, 90),
                    f"News: “{top['title'][:110]}” ({top.get('source') or 'news'}, {_ago(coin.get('created_ts'), top.get('ts'))}){extra}")
        if spike >= 5 and coin.get("wiki_title"):
            return self.category, 66, f"Trending: “{coin['wiki_title']}” Wikipedia views jumped {spike:g}x the day it launched"
        if has_word(text_of(coin), *WORDS):
            return self.category, 58, "Tied to a news cycle / real-world event"
