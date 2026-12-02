"""Dev-style drafts: learn how devs word posts, never copy them."""
from core.devstyle import _stats, restyle, too_close

POSTS = ["this cat just broke the internet and nobody noticed yet 🐱",
         "gm. the frog that ate wall street is live $FROG",
         "ai agents running their own memecoin desk?? we're so early 🚀"]


def test_style_is_measured():
    s = _stats(POSTS)
    assert s["posts"] == 3 and s["lowercase_pct"] == 67 and s["emoji_pct"] == 67 and s["cashtag_pct"] == 33


def test_copy_guard():
    assert too_close("lol this cat just broke the internet and nobody cares", POSTS)      # 5-word run copied
    assert too_close("the frog that ate wall street is live", POSTS)                       # nearly the same post
    assert not too_close("dogs are back and the chart looks clean $DOGE", POSTS)


def test_restyle_reads_like_a_person():
    p = {"lowercase_pct": 80, "no_period_pct": 90, "hashtag_pct": 0, "emoji_pct": 60, "emojis": ["🚀"], "linebreak_pct": 0}
    t = restyle("The Frog meta is Heating Up. #memecoin #solana $FROG.", p)
    assert "#" not in t and not t.endswith(".") and t.startswith("the frog") and "$FROG" in t and "🚀" in t
