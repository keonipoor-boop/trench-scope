"""NEWS: a coin named after a real-world event gets the event as its catalyst (e.g. BUFFETTCOIN after Buffett died)."""
from catalysts.news import NewsEvent
from sources.news import parse_rss, relevant, subject

LAUNCH = 1_800_000_000

RSS = """<?xml version="1.0"?><rss><channel>
<item><title>Warren Buffett, legendary investor, dies at 96 - Reuters</title><link>https://news.example/a</link>
<pubDate>Wed, 15 Jan 2027 06:00:00 GMT</pubDate><source url="https://reuters.com">Reuters</source></item>
<item><title>Berkshire shares slip in quiet trade - CNBC</title><link>https://news.example/b</link>
<pubDate>Wed, 15 Jan 2027 07:00:00 GMT</pubDate><source url="https://cnbc.com">CNBC</source></item>
<item><title>Buffett's 1999 letter, revisited - Blog</title><link>https://news.example/c</link>
<pubDate>Mon, 01 Jan 2024 07:00:00 GMT</pubDate><source url="https://x.com">Blog</source></item>
</channel></rss>"""


def test_subject_from_coin_names():
    assert subject({"name": "BUFFETTCOIN"}) == "buffett"
    assert subject({"name": "PeanutTheSquirrel"}) == "peanut squirrel"
    assert subject({"name": "Elonmas"}) == "elonmas"
    assert subject({"name": "The Coin"}) is None


def test_headlines_must_mention_the_subject_and_be_in_the_window():
    items = parse_rss(RSS)
    assert items[0]["title"] == "Warren Buffett, legendary investor, dies at 96" and items[0]["source"] == "Reuters"
    launch = items[0]["ts"] + 3 * 3600
    hits = relevant(items, "buffett", launch - 2 * 86400, launch + 86400)
    assert [h["url"] for h in hits] == ["https://news.example/a"]   # Berkshire one doesn't mention him, 2024 one is too old
    assert hits[0]["shock"] is True


def test_news_becomes_the_catalyst():
    coin = {"name": "BUFFETTCOIN", "created_ts": LAUNCH, "wiki_spike": 41.0, "wiki_title": "Warren Buffett",
            "news": [{"title": "Warren Buffett, legendary investor, dies at 96", "source": "Reuters", "ts": LAUNCH - 3 * 3600, "shock": True}]}
    cat, w, bullet = NewsEvent().check(coin, {})
    assert cat == "news" and w == 90 and "dies at 96" in bullet and "3h before launch" in bullet and "41x" in bullet


def test_wikipedia_spike_alone_counts_as_trending():
    cat, w, bullet = NewsEvent().check({"name": "X", "wiki_spike": 12.0, "wiki_title": "Some Person"}, {})
    assert cat == "news" and w == 66 and "12x" in bullet
