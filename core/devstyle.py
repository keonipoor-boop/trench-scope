"""HOW DEVS POST: learn the writing style of launch posts from the devs you track, so drafts sound like a real person in the
trenches instead of a bot or a press release.

corpus()      posts from your tracked devs (DEV SYSTEM): their pinned X post + the X post each of their coins links to (+ the
              coin description when it's written like a post). Falls back to the posts behind recent REAL runners.
profile()     the style, measured in code: length, lowercase, emojis, line breaks, cashtags / hashtags / links, how posts open.
examples()    a few real posts as a STYLE reference for Claude.
too_close()   copy guard: a draft that shares a 5-word run or most of its words with any post is rejected.
restyle()     applies the measured style to a template draft (no Claude needed).

Style only: drafts are for YOUR account. They never use a dev's name or handle, never claim to be them, never copy their text."""
from __future__ import annotations

import random
import re
import statistics
import time
from collections import Counter

from core.db import get_db

EMOJI = re.compile("[\U0001F300-\U0001FAFF☀-➿\U0001F000-\U0001F2FF]")
URL = re.compile(r"https?://\S+")
WORD = re.compile(r"[a-z0-9$']+")
_cache: dict = {"ts": 0, "posts": [], "profile": None}


def _clean(t: str | None) -> str | None:
    t = (t or "").strip()
    if len(t) < 12 or len(t) > 600:
        return None
    return t


def corpus(limit: int = 120) -> list[dict]:
    """[{text, src}] newest first. src = 'dev' (a tracked dev's post) or 'runner' (a post behind a REAL runner)."""
    from core import devlab, devs
    db, out, seen = get_db(), [], set()

    def add(text, src, coin=None):
        t = _clean(text)
        if t and t.lower() not in seen:
            seen.add(t.lower())
            out.append({"text": t, "src": src, "coin": " ".join(filter(None, [(coin or {}).get("name"), (coin or {}).get("symbol")])).lower()})

    for t in devs.tracked():
        x = devlab.dev_x(t)
        add(x.get("x_pinned_text"), "dev")
        if t.get("wallets"):
            q = ",".join("?" * len(t["wallets"]))
            for c in db.coins(f"json_extract(data,'$.dev_wallet') IN ({q}) OR json_extract(data,'$.creator') IN ({q})",
                              (*t["wallets"], *t["wallets"]), order="created_ts DESC", limit=60):
                add(c.get("tweet_text"), "dev", c)
                add(c.get("x_pinned_text"), "dev", c)
    if len(out) < 15:  # not enough from your devs yet: learn from the posts behind recent REAL runners
        since = int(time.time() - 14 * 86400)
        rows = db.coins("is_runner=1 AND is_real=1 AND created_ts >= ?", (since,), order="ath_mcap DESC", limit=300)
        for c in rows:  # real X posts first
            add(c.get("tweet_text") or c.get("x_pinned_text"), "runner", c)
        if len(out) < 15:  # last resort: coin descriptions written like posts
            for c in rows:
                add(c.get("description"), "runner", c)
                if len(out) >= limit:
                    break
    return out[:limit]


def _stats(texts: list[str]) -> dict:
    n = len(texts) or 1
    lens = [len(URL.sub("", t).strip()) for t in texts] or [0]
    first = Counter()
    for t in texts:
        w = WORD.findall(URL.sub("", t).lower())
        if w:
            first[w[0]] += 1
    letters = [t for t in texts if re.search(r"[A-Za-z]", t)]
    return {
        "posts": len(texts),
        "median_chars": int(statistics.median(lens)),
        "lowercase_pct": round(sum(1 for t in letters if t == t.lower()) / max(1, len(letters)) * 100),
        "emoji_pct": round(sum(1 for t in texts if EMOJI.search(t)) / n * 100),
        "linebreak_pct": round(sum(1 for t in texts if "\n" in t.strip()) / n * 100),
        "cashtag_pct": round(sum(1 for t in texts if re.search(r"\$[A-Za-z]{2,}", t)) / n * 100),
        "hashtag_pct": round(sum(1 for t in texts if re.search(r"#\w", t)) / n * 100),
        "link_pct": round(sum(1 for t in texts if URL.search(t)) / n * 100),
        "no_period_pct": round(sum(1 for t in texts if not URL.sub("", t).strip().endswith(".")) / n * 100),
        "openers": [w for w, k in first.most_common(8) if k >= 3 and len(w) <= 8],
        "emojis": [e for e, _ in Counter(e for t in texts for e in EMOJI.findall(t)).most_common(6)],
    }


def profile(refresh_s: int = 1800) -> dict:
    if _cache["profile"] and time.time() - _cache["ts"] < refresh_s:
        return _cache["profile"]
    posts = corpus()
    p = _stats([x["text"] for x in posts])
    names = set(" ".join(x.get("coin", "") for x in posts).split())
    p["openers"] = [w for w in p["openers"] if w not in names]  # "pickle is live" -> the coin's name isn't a style
    p["from"] = "your tracked devs" if any(x["src"] == "dev" for x in posts) else "posts behind recent REAL runners"
    p["dev_posts"] = sum(1 for x in posts if x["src"] == "dev")
    _cache.update(ts=time.time(), posts=posts, profile=p)
    return p


def examples(k: int = 6, seed: int | None = None) -> list[str]:
    profile()
    posts = [x["text"] for x in _cache["posts"]]
    devs_first = [x["text"] for x in _cache["posts"] if x["src"] == "dev"] or posts
    r = random.Random(seed)
    return r.sample(devs_first, min(k, len(devs_first)))


def _words(t: str) -> list[str]:
    return WORD.findall(URL.sub("", t.lower()))


def too_close(text: str, posts: list[str] | None = None, run: int = 5, jaccard: float = 0.6) -> bool:
    """True when the draft copies a post: a shared run of `run` words, or most of the same words."""
    if posts is None:
        profile()
        posts = [x["text"] for x in _cache["posts"]]
    w = _words(text)
    grams = {tuple(w[i:i + run]) for i in range(len(w) - run + 1)}
    sw = set(w)
    for p in posts:
        pw = _words(p)
        if grams and grams & {tuple(pw[i:i + run]) for i in range(len(pw) - run + 1)}:
            return True
        ps = set(pw)
        if len(sw) >= 4 and len(sw & ps) / max(1, len(sw | ps)) >= jaccard:
            return True
    return False


def restyle(text: str, p: dict | None = None, seed: int = 0) -> str:
    """Make a template draft read like the posts devs actually write (measured style, no Claude)."""
    p = p or profile()
    r = random.Random(seed)
    t = re.sub(r"#\w+\s*", "", text) if p.get("hashtag_pct", 0) < 20 else text
    t = re.sub(r"\s+", " ", t).strip()
    if p.get("lowercase_pct", 0) >= 50:
        t = re.sub(r"(?<!\$)\b([A-Z][a-z]+)\b", lambda m: m.group(1).lower(), t)
        t = t[:1].lower() + t[1:]
    if p.get("no_period_pct", 0) >= 60:
        t = t.rstrip(".")
    if p.get("linebreak_pct", 0) >= 40 and ". " in t:
        t = t.replace(". ", "\n\n", 1)
    if p.get("emojis") and p.get("emoji_pct", 0) >= 35 and not EMOJI.search(t):
        t += " " + r.choice(p["emojis"])
    return t


STYLE_RULES = ("Sound like a regular person posting in the trenches, not a bot, a brand or a press release: casual, short, a hook in "
               "the first line that makes people curious, no corporate words ('excited to announce', 'community-driven', 'revolutionary'). "
               "Match the STYLE of the example posts (length, casing, punctuation, emoji use, line breaks, how they open) but write "
               "completely original text: never copy a phrase from them, never mention their names or handles, never claim to be them.")


def guidance() -> str:
    """Prompt block for Claude: the measured style + a few examples (style reference only)."""
    p = profile()
    ex = examples(6)
    lines = [STYLE_RULES,
             f"Measured style of {p['posts']} launch posts ({p['from']}): about {p['median_chars']} characters; "
             f"{p['lowercase_pct']}% all lowercase; {p['emoji_pct']}% use emojis {' '.join(p['emojis'][:4])}; {p['linebreak_pct']}% use line breaks; "
             f"{p['cashtag_pct']}% use a $TICKER; {p['hashtag_pct']}% use hashtags; {p['no_period_pct']}% skip the final period."]
    if ex:
        lines.append("Style examples (do NOT copy):\n" + "\n---\n".join(e[:280] for e in ex))
    return "\n".join(lines)


def summary() -> dict:
    p = profile()
    return {**p, "examples": examples(3, seed=int(time.time() // 3600))}
