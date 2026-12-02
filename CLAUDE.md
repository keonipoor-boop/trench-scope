# Trench Scope — architecture & extension guide

A bot that scans pump.fun, finds coins that ran (ATH ≥ $100k by default), explains why, and writes
daily + hourly narrative theses. Python 3.11+, FastAPI, SQLite, vanilla-JS single-page dashboard.

## Layout

```
run.py                 CLI: scan | backfill | thesis | serve | daemon | demo | doctor
config.json            ALL tunables. config.local.json is deep-merged on top (gitignored)
.env                   secrets (HELIUS_API_KEY, X_BEARER_TOKEN, ANTHROPIC_API_KEY)
core/
  config.py            load_config() / get_config(); cfg.get_path("a.b.c"); cfg.demo
  db.py                SQLite. coins = indexed columns + JSON `data` blob (new fields need no migration)
  http.py              shared httpx client: per-source rate limit, retry/backoff on 429/5xx
  registry.py          plugin auto-discovery (imports every module in a package)
  events.py            log() -> THE TRACE, agent_status() -> AGENT STRIP, source_result() -> SENSORY INPUT
  pipeline.py          the scan (discover -> cheap -> ohlcv -> runners -> deep -> signals -> catalysts)
  narratives.py        theme tagging + emerging-word detection
  thesis.py            window-vs-baseline stats, LOOK FOR / AVOID, META SHIFT, prose
  llm.py               optional Claude calls (why-it-ran bullets, thesis prose); None if no key
  scheduler.py         scan every N min, hourly thesis at :MM, daily at HH:00 local
  doctor.py            endpoint/key health check
  links.py             X/Twitter URL parsing (status / community / profile)
sources/   *.py        data source plugins (Source subclasses)
signals/   *.py        REAL-check plugins (Signal subclasses)
catalysts/ *.py        catalyst rule plugins (CatalystRule subclasses)
data/                  narratives.json, celebrities.json, kols.json, *.db
api/server.py          REST API + serves web/
web/                   index.html, style.css, app.js (panels), synapse.js (canvas)
```

## The coin dict

Everything flows through a plain dict keyed by `mint`. Sources return partial dicts; the pipeline
merges them (None never overwrites; `ath_mcap` only ever goes up). Common fields:

| field | set by |
|---|---|
| name, symbol, created_ts, metadata_uri, bonding_curve, complete, migrated_ts | pumpportal (live websocket) |
| symbol, pool_address, usd_market_cap, volume_24h, complete, created_ts (provisional) | gecko_discovery |
| description, twitter_dex, website, telegram, dex_boosts | dex_feeds |
| description, twitter, website, telegram, image | metadata (uri JSON, then GeckoTerminal info) |
| name, symbol, description, image, twitter, website, telegram, created_ts, complete, pf_ath_mcap, livestream, bonding_curve, pool_address | pumpfun (often Cloudflare-blocked on servers; auto-pauses) |
| usd_market_cap, volume_24h, txns_24h, pair_address, dex_url, liquidity_usd | dexscreener |
| ath_mcap, ts_100k (→ time_to_100k_min) | geckoterminal (OHLCV) |
| holders, top10_pct | helius_holders |
| unique_traders, fees_sol, fee_volume_pct, sample_*, round_trip_pct, symmetric_wallet_pct, size_mode_pct, txs_per_trader, interval_cv | helius_txs, or solana_rpc (free fallback) via core/forensics.trade_features |
| staircase_score, green_ratio, step_cv, volume_cv, max_pullback_pct, wick_ratio, cliff_dump | chart_shape (1m candles) via core/forensics.chart_features |
| holders, top10_pct, unique_traders, organic_score, organic_volume_pct | jupiter_tokens |
| kols: [{name, twitter, ts}] | kols |
| x_mentions, x_top_tweets, x_big_account, tweet_author, tweet_author_followers | twitter |
| x_bio, x_pinned_text, x_community_desc, site_text, tweet_text, socials_ts | socials (X API, else free fxtwitter; website text) |
| news [{title,url,source,ts,shock}], news_query, wiki_title, wiki_spike, wiki_views, wiki_base, news_ts | news (Google News RSS + Wikipedia page views, free) |
| themes, is_runner, signals, is_real, primary_catalyst, catalysts, why, why_llm | pipeline |

## Pipeline stages and costs

1. **discover** — every source with `discover(since_ts)`.
2. **cheap** (`stage="cheap"`) — with `pipeline.cheap_scope: "candidates"` (live default) only graduated coins,
   coins with ATH ≥ prefilter, and coins with unknown launch time; `"all"` (demo) = every coin. Due for refresh (`pipeline.cheap_refresh_min`, 60 min for coins >24h old), capped by `max_cheap_per_scan`.
3. **ohlcv** (`stage="ohlcv"`) — only candidates (ATH ≥ `ath_prefilter_usd` or graduated), re-checked every `ohlcv_refresh_min`. GeckoTerminal is rate limited to `rate_per_min` (28).
4. **runners** — `ath_mcap ≥ runner_ath_usd`.
5. **expensive** (`stage="expensive"`) — runners only, at most every `deep_refresh_min` (30), capped by `max_deep_per_scan`.
6. **signals** → `is_real` (all `required` signals must pass; missing data = not real yet, unless the
   signal sets `allow_missing: true`). Fake-chart checks: FEES (fees per $100k ATH, fee/volume, Jupiter organic
   score fallback), WASH (round-trip wallets, buy/sell symmetry, same-size trades, trades per wallet, clockwork
   timing; else volume per trader), CHART (staircase score + cliff dump). Logic lives in `core/forensics.py`.
7. **catalysts** → highest-weight hit is primary; Claude writes `why_llm` (≤10 coins/scan) if a key is set, otherwise `why_template`.

Each stage is wrapped in `AgentRun(...)`, so a failure is logged to THE TRACE, marks the agent red, and
the scan continues.

## How to add things

### A data source
Create `sources/my_source.py`:
```python
from sources.base import Source

class MySource(Source):
    name = "my_source"        # also the config key: config.json -> sources.my_source
    agent = "SCOUT"           # SCOUT | HOLDERS | KOLS | FEES | CATALYST | THESIS (whose ring lights up)
    stage = "expensive"       # cheap | ohlcv | expensive
    order = 50                # run order within the stage
    requires_env = ["MY_KEY"] # source auto-disables if missing; doctor reports it

    def discover(self, since_ts):            # optional
        return [{"mint": "...", "name": "...", "created_ts": 1700000000}]

    def enrich(self, coins):                  # optional
        out = {}
        for c in coins:
            data = self.http_get(f"https://api.example.com/x/{c['mint']}")  # rate-limited + tracked
            out[c["mint"]] = {"my_field": data["value"]}
        return out

    def doctor(self):
        return [("example endpoint", True, "ok")]
```
Add `"my_source": {"enabled": true, "rate_per_min": 60}` under `sources` in config.json. Always use
`self.http_get/http_post` so calls show up in SENSORY INPUT and respect rate limits. Never raise out of
`enrich` for a single bad coin; skip it.

### A signal
Create `signals/my_signal.py`:
```python
from signals.base import Signal

class MySignal(Signal):
    key, label = "my_signal", "MINE"   # config: signals.my_signal

    def evaluate(self, coin):
        v = coin.get("my_field")
        if v is None:
            return self.missing()
        mn = self.conf.get("min", 10)
        return self.result(v >= mn, v / (mn * 2), v, f"{v} vs min {mn}")
```
Add `"my_signal": {"enabled": true, "required": false, "min": 10}` to `signals` in config.json.
`required: true` makes it part of the REAL gate. `score` (0-1) is the bar length in the COIN FILE.

### A catalyst rule
Create `catalysts/my_rule.py`:
```python
from catalysts.base import CatalystRule, has_word, text_of

class Airdrop(CatalystRule):
    category = "airdrop"
    def check(self, coin, ctx):        # ctx = {"cfg": cfg, "celebrities": set(...)}
        if has_word(text_of(coin), "airdrop"):
            return self.category, 62, "Airdrop hype pulled in farmers"
```
Weights in use: celebrity 85-95, tech/github 75, holder rewards / rev share / staking / index 70-85 (`catalysts/rewards.py`,
reads description + X bio + pinned post + X community + website, never the name alone; buyback/burn 62), CTO 70, KOL call 65-85 (early) / 30 (late), tweet 60,
news 72-90 (`sources/news.py`: headlines about the coin's subject from 2 days before to 1 day after launch, +12 for a death / arrest-type headline, +6 for a Wikipedia spike; a >=5x Wikipedia spike alone = 66; news words in its own text = 58), livestream 55, tech pitch 50, community 45, meme 10 (fallback). `text_of()` includes the coin's X bio / pinned post /
community description; "pure meme" is only used in the why when no other rule matched; Claude re-writes `why_llm` when the
primary catalyst changes (`why_llm_cat`). Add a display label in
`CATEGORY_LABELS` (catalysts/base.py) and `CAT` (web/app.js).

### A theme
Edit `data/narratives.json`: `"Theme name": ["keyword", "multi word keyword", ...]`. Matching is
case-insensitive with word boundaries (plurals match) on `narratives.coin_text()`: name (camelCase split), symbol,
description, linked post, X bio / pinned post / community, start of the website. Every runner is re-tagged each scan;
runners no keyword matches get Claude's pick from the EXISTING themes (`llm_themes`, stored as `themes_llm`). Coins are re-tagged on every
cheap refresh. Words that spike in runners but belong to no theme surface as "emerging" (magenta chips)
— that's your cue to add a new theme.

### A KOL / celebrity
- `data/kols.json`: append `{"name": "...", "wallet": "<solana address>", "twitter": "https://x.com/..."}`.
  Needs `HELIUS_API_KEY`. Each wallet's last `sources.kols.tx_limit` swaps are pulled once per scan.
- `data/celebrities.json`: lowercase X handles. A coin whose twitter link is a status by one of these → CELEBRITY TWEET.

### KOL LAB (research agent)
`core/kol_research.py`. KOLs live in `kols.json` (data dir) as `{name, twitter, wallet, side_wallets: [...]}`;
the dashboard's KOL LAB edits them via `/api/kols`. For each KOL it pulls swaps for every wallet (Helius enhanced
txs, else a small public-RPC sample; demo mode synthesizes), rebuilds positions, enriches tokens via Jupiter, then
computes stats -> `archetype()` labels (style + risk) -> `describe()` (Claude if keyed, else template) and
`side_wallet_insights()` (does a side wallet buy before main?). Profiles are stored in the `kol_profiles` table and
refreshed every `kol_research.refresh_h` (1h) by a background worker (`start_worker`, one KOL at a time,
independent of scans); open positions become `holdings` (the planet moons); `pnl_periods()` gives lifetime/month/
week/day PnL and `pnl_series` feeds the profile's PnL chart and the KOL LAB's PNL period bar. Add a label: edit `archetype()`. Add a stat: `stats()`
plus a cell in `openKol()` (web/app.js). Profile pictures are served by `/api/pfp/<handle>` (server fetches + caches in the data dir:
X API photo when `X_BEARER_TOKEN` is set, else unavatar.io; misses retried hourly). UI: a solar system
(web/app.js `loadKols`/`spaceFrame`/`zoomTo`): KOLs orbit the core on 3 rings, ring colour = style
(`STYLE_COLORS`), hover pauses the orbit, click zooms and opens the profile, Esc/✕ zooms out.

### KOL trade history + PnL
Every wallet's swaps are stored in `kol_trades` (sync state in `kol_sync`). With Helius, each research run fetches
new swaps (`forward_pages`) and backfills older ones (`backfill_pages_per_run`, ~3,000 swaps/wallet/hour, following
Helius' "continue with before=<sig>" replies) until the first swap; then `history.complete` is true and lifetime
is real lifetime. `pnl_periods()`: realized = sells inside the period vs average cost; unrealized = held bags;
`pnl_series` = realized PnL bucketed hourly (last 30d) / daily. Without Helius the public RPC adds a small sample per run (marked incomplete).
`positions()` is a running average-cost ledger (like Axiom/kolscan): each sell realizes proceeds - avg cost x tokens sold;
token transfers are stored as `xfer_in`/`xfer_out` with a `peer` (own-wallet moves ignored, others leave at cost / arrive free);
sells whose buys predate the loaded history are counted in `unpriced`, never guessed. The UI headline is REALIZED PnL
("(SO FAR)" until `history.complete`). Token facts are cached in `tok_info`; prices refresh only for recently traded / held mints.
Bump `PARSER_VERSION` when parsing changes: every wallet re-syncs once.

### STRATEGY LIBRARY
`core/strategy.py`, run at the end of every KOL research. `build_spec()` = entry, exit (`exit_model()`: take-profit
ladder, first sell, initials out, runner bag, stop-loss, time stop), risk, rules, confidence. `update()` diffs against
the latest version (`TRACKED` thresholds) and writes a new version + changelog only on a meaningful change; it also
flags a 7-day "shift". `examples()` adds real coins from the wallet (typical entries, best, worst) shown as EXAMPLE
TRADES cards (`exampleShelf` in app.js; refreshed every hourly check). Stored in `kol_strategies`; served by `/api/strategies[/<name>]`; UI is the KOL LAB's
STRATEGY LIBRARY tab (`loadLibrary`/`openCodex` in app.js).

### Hall of Runners + tape tabs
- `/api/leaders?period=hour|day|week|month&real_only=` -> runner of the period (by peak mcap) overall + per narrative;
  panel `#leaders` (`loadLeaders` in app.js). Runners are never pruned, so longer periods fill in over time.
- THE TAPE has REAL (default) / FAKE / ANALYZING / ALL tabs: `/api/state?tape_filter=`; counts in `tape_counts`.
- REAL requires every required check to be measured AND passed; missing data = Analyzing (is_real NULL), never Real.
  FEES estimates total fees like Axiom's F (`signals/fees.total_fees_sol`: the LOWER of sampled fee rate x volume and
  avg fee per trade x trade count; SOL price from Jupiter -> kv `sol_usd`); it must be >= `min_fee_volume_pct` of volume,
  >= `min_sol_per_100k_mcap` (6) SOL per $100k of CURRENT market cap (not ATH: a coin dumping from its peak keeps the
  fees it earned) and >= `min_sol_per_trader` (0.002). The sample is spread evenly over the coin's whole life
  (`HeliusTxs.spread_sample`: every signature back to launch, then an even pick), so a dev who washed the run can't hide
  behind later real traders. `forensics.strip_pool_fees`: SOL sent to a wallet that >=90% of sampled trades pay (creator
  vault, token tax, protocol fee) is NOT a trader fee (a washing dev gets it back). Bump `FORENSICS_VERSION` when
  measurement changes: all runners drop their fee verdict (-> Analyzing) and are re-sampled.
- NARRATIVE ROTATION is a board (`renderRotation`): share bar, Leading/Improving/Weakening/Lagging, heating/cooling.

### DEV SYSTEM
`core/devs.py` (`/api/devs`, `/api/devs/<wallet>`): groups coins by creator (`dev_wallet` from Jupiter, `creator`
from PumpPortal / pump.fun) for every dev behind a runner; Jupiter adds total launches + graduations. Labels in
`labels()` (Hit maker, Fake factory, Clean runners, Serial launcher, One-hit, Migrator, New dev). The KOL LAB's
DEV SYSTEM tab reuses the solar engine with `SYS_MODE = "dev"` (planets = devs, moons = their runners, `openDev`).
Tracked devs (`devs.json` in the data dir: `{name, twitter, wallets}`; **+ ADD DEV** / `POST /api/devs`, `DELETE /api/devs/<name>`)
are pinned (★) even with no runners; all their wallets are pooled (`tracked_profile`). Their launches come from the live feed
(PumpPortal `creator`) plus `scan_dev()`: an hourly Helius scan of each wallet for pump.fun CREATE txs, run by the KOL worker
(`scan_due`); found mints are upserted with `creator` so the scan prices and checks them (kv `devlaunches:<wallet>`, `devscan:<wallet>`).
A tracked dev with no wallet shows "Needs wallet" and an ADD DEV WALLET button.

### SNIPER DESK (paper trading)
`core/sniper.py` (worker started by the scheduler, one tick every `sniper.tick_s`): WATCHER (fresh launches) -> ANALYST
(`evidence()`: FLOW, MOMENTUM, CATALYST, KOLS, DEV, HOLDERS, LIQUIDITY, SOCIAL, CHECKS; unmeasured = None, left out of
`confidence()`, which is discounted below `MIN_MEASURED_WEIGHT`) -> RISK (gate, slots, cash, never a fake) -> EXECUTOR (paper
fill: live DexScreener price + slippage + fee% + priority fee) -> REPORTER (live log) -> HUMAN (DryFlip handoffs). Exits: TP1
partial, TP2, trailing stop after TP1, stop-loss, time stop. Mode "dryflip": every trade becomes a handoff card (open in
Axiom / GMGN, size + TP/SL to type into the DryFlip overlay; DryFlip has no API, so the bot can't click it) and the bot
tracks the same trade. Tables `sniper_positions`, `sniper_ticks`; kv `sniper_balance`, `sniper_settings`.
TOP-UPS (your rule, paper money): `auto_refill` -> equity under `refill_below_sol` (5) is topped back to `refill_to_sol` (10)
(`top_up()`, `_auto_refill()` each tick) until a cycle has `refill_profit_trades` (20) closed trades in profit, then auto top-ups
stop (`refills().done`; switching auto_refill back on or a manual ＋ TOP UP restarts them). A top-up keeps every trade, outcome and
the learning model, logs to `changes` and starts a shadow retrain. `cycles()` = trades / win % / PnL per cycle (EQUITY card), and
the desk's PnL is net of everything added (kv `sniper_refills`). `POST /api/sniper/topup`.
Axiom New Pairs presets: `core/axiom_filters.py` (paste the JSON in ⚙ RULES; default `data/sniper_filters.json`): protocols
(mint suffix / DexScreener dexId / Jupiter launchpad), age window (the WATCHER only looks that far back), volume, mcap,
liquidity, holders, top-10, txns, buys, sells, KOLs, keywords, X handles, dev wallets, socials. Axiom-only data (snipers,
insiders, bundles, fresh wallets, image reuse...) is listed as "not measured", never silently passed.
HISTORY tab (desk header LIVE | HISTORY, `sniper.history(filter)` -> `/api/sniper/history?filter=all|open|wins|losses|mistakes|noted`):
every trade with its entry evidence, exits, what the coin did after (outcomes h1/h24/d7, rescaled to our entry), automatic mistake
tags (`MISTAKES`: sold early, stopped then ran, stop too tight, gave back gains, bought a rug, thin evidence, bought the top), your
note + tag (`POST /api/sniper/history/<id>`), winners-vs-losers evidence gaps, PnL by exit reason, CSV export.
API: `/api/sniper`, `POST /api/sniper/settings|filters|reset`, `POST /api/sniper/handoff/<id>/done|skip`. UI: `web/desk.js`
(own view, SCOPE | SNIPER DESK switch in the top bar; SIGNAL CORE vortex canvas, evidence matrix, risk gauge).

### SPEED (measured, end to end)
`core/perf.py`: per-coin stopwatch `mark(mint, stage)` for launch -> ws (PumpPortal) -> db (first upsert) -> scored -> gated -> filled,
plus timers (`perf.timer`, every `AgentRun` stage, sniper tick parts, API routes via middleware). `/api/perf` -> SPEED card (desk).
- PumpPortal launches are flushed to the DB every second (`pumpportal._flusher`) and wake the sniper (`sniper.wake`); before they
  waited for the next scan (up to `scan_every_min`). Fresh candidates are subscribed to the PumpPortal TRADE stream
  (`pumpportal.watch` -> `BOOK`: price, buys/sells, volume, unique traders, early buyers); `sniper.prices()` uses the book first,
  DexScreener (parallel chunks) for the rest. Trade messages (txType buy/sell) are never mistaken for migrations.
- `core/fastgate.py`: deal-breakers from memory before any price lookup (blacklisted dev, fake-factory dev, flagged fake; post-price:
  >=3 blacklisted early buyers). `devstats` / blacklist / KOL wallets precomputed every 5 min in the background.
- `core/rpc.py`: Solana RPC with failover (Helius first, `rpc.backups`), latency EWMA, slow/erroring endpoints benched `rpc.bench_s`.
- Indexes on `json_extract(data,'$.creator')` / `'$.dev_wallet'` (dev queries use `(dev_wallet IN .. OR creator IN ..)`), kol_trades(wallet, mint).
- AI never on the scan / trading path: why-it-ran bullets are queued and written in a background thread (`pipeline._write_whys`).
- Deep enrichment runs each agent's sources in parallel threads.

### ALWAYS LEARNING (`core/learning.py`, worker every 5 min, LEARNING card on the desk, `/api/learning`)
- OUTCOMES: the sniper records every coin's first decision (exact evidence, conf, shadow conf, dev, early buyers) in `outcomes`;
  `resolve()` fills h1 / h24 / d7 (x now, x peak) and labels ran / rugged / fake / died / flat (demo: simulated future, testable).
- SCORER: `retrain()` = logistic regression on labeled outcomes -> positive coefficients become the sniper's evidence WEIGHTS (same
  0-1 confidence scale, same gate). New versions start in SHADOW (`scorer_versions`), scoring the same coins; `judge()` promotes only on
  AUC +`promote_auc_gain` and no worse hit rate above the gate. Versions kept; `rollback()`.
- GUARD: live hit rate falls `drift_drop` below its reference -> roll back + PAUSE the sniper + alert (toast / Discord); meta shift
  (here or the thesis META SHIFT) -> retrain + alert. Risk limits are never touched: size, max open, stop-loss, time stop, gate,
  starting balance; it can pause but never resume.
- LISTS: rugs / fakes blacklist their dev (`fastgate.add`) and wallets early in 2+ scams; early buyers in 3+ runners at >=35% become
  SMART wallets (count as KOL evidence), dropped under 12% recent hit rate; devs with 2+ REAL runners and no fakes are auto-tracked
  (your devs.json is never edited). `missed()` tests which single evidence threshold would have caught missed runners.
- Every automatic change -> `changes` table (change log). `core/recap.py`: weekly recap (learned, changed, wins/misses, wallets,
  speed vs last week, next) -> `recaps`, the desk's WEEKLY RECAP button, your Discord webhook.

### KOL per-coin full history
`kol_research.complete_coins()` (each research run, `coin_history_per_run` 40): for coins with sells but no earlier buy (bought
before the loaded wallet history), held coins, then the biggest, it lists every signature on the wallet's TOKEN ACCOUNT for that
coin (`kol_trades.tacct`, learned from stored trades) and stores the missing trades -> the coin's PnL is complete even when the
wallet's overall history isn't loaded that far back.

### LIVE READINESS (both bots)
`sniper.readiness()` and `devlab.readiness()` score 0.0-100 whether a paper record is good enough to risk money: weighted parts
(sample, edge, profit factor / lift vs chance, drawdown, recent form, time) then hard caps (demo data 15, thin record 35,
no better than chance / losing 30). Information only: neither bot can trade or launch live.

### Terminal look (SNIPER DESK + DEV LAB)
`web/field.js` `SignalField`: monochrome fiber field (sources = coins / narratives -> lens -> operator instrument cards) over a
topographic STATE floor (marching-squares contours of real data; lights = open positions / verdicts). Every pulse is a real
event (`pulse(source, sinkIdx, color, chip)`; desk: replayed from `/api/sniper` log at their real spacing; lab: real state
changes), ambient flow + ticker speed follow the real events/min (`setRate`). Palette: near-black, greys, accents
#f2e14c / #e85cf0 / #a78bfa / #7dd3fc.

### DEV LAB (paper deving) + X DRAFTS
`core/devlab.py` (worker every 10 min, view ✦ DEV LAB in `web/devlab.js`): today's runners -> key words (`words()`) -> beta
stats (later coins reusing a word, how many ran) -> 3 RELATED ideas each (keep one word, swap the other; Claude when keyed).
`originality()` flags an exact ticker or a >=86% similar name as CLONE RISK (never suggest clones). 24h later `resolve()`
asks "would it have been right?": a coin sharing the idea's key word, launched after it, reached `devlab.right_mcap` ($40k;
partial `partial_mcap` $30k). Readiness compares the hit rate with the chance of ANY word-matched coin reaching the bar.
Narratives come from runners AND New Pairs (`new_pair_narratives()`: words spiking in fresh launches, last 45 min vs the 6h
before); both are interleaved each pass. Every idea carries a launch `kit` matching Axiom's Token Deploy form (name <=32,
symbol <=13, description, post = the narrative's X post, image prompt, platform, dev-buy presets) with copy buttons;
deploying stays a manual click in Axiom.
`core/devstyle.py`: HOW DEVS POST. Learns the style of launch posts from your tracked devs (pinned post + the post each of their
coins links to; else posts behind REAL runners): length, lowercase, emoji, line breaks, $ticker / hashtags, openers. Drafts get
`guidance()` (style + examples) and templates get `restyle()`; `too_close()` drops any draft sharing a 5-word run (or most words)
with a post: style only, never their words, names or handles. Kits carry a `launch_post`; DEV METAS shows HOW THEY POST.
`dev_metas()` studies tracked devs (DEV SYSTEM): words/themes they launch + their own X bio / pinned post (`dev_x`).
`core/drafts.py`: instant tweet drafts for YOUR account (triggers: REAL runner crossing $100k, sniper buy/sell, META SHIFT,
hourly thesis, an idea you click). Claude in your own voice (your pasted tweets) else templates; never impersonates anyone;
says "I hold this" when the sniper holds the coin. Notified in every view (toast + browser notification) and optionally
your Discord webhook. Never posted automatically: POST ON X opens x.com/intent/post with the text. Views switch via
`window.setView('scope'|'desk'|'lab')` (`window.VIEWS` registry).

### ✎ JOURNAL (your own trades) — `core/journal.py`, `web/journal.js`, `/api/journal/*`, tests in `tests/test_journal.py`
Read-only: wallets are PUBLIC addresses added in the tab (`j_wallets`); `looks_secret()` refuses anything shaped like a private
key / seed phrase and the input is cleared. Worker (`start_worker`, every `journal.sync_every_s`): Helius enhanced txs ->
`parse_tx()` (net balance changes, router-agnostic; SOL net of network fee + priority + Jito tips, fee/tip also stored; WSOL = SOL;
USDC/USDT quotes converted at that hour's SOL price; token->token kept as `token_swap`, skipped) -> `j_swaps` -> `rebuild()` ->
`group_trades()` (pure): one trade = one coin across ALL your wallets from first buy until holdings < `dust_pct` of peak; average
cost; re-entry = new trade; own-wallet transfers ignored; airdrops free; transfers out leave at cost; sells with no buy -> `j_orphans`
(never guessed). `enrich_due()`: entry/exit mcap (price x supply x SOL/USD at that hour, `sol_usd_at`), max mcap during the hold
(GeckoTerminal candles), SOL balance before the first buy (RPC preBalances) -> size % of wallet. Unknown stays None.
`pnl_chart(period)` (`/api/journal/pnl?period=1d|7d|30d`): realized PnL counted at each SELL (`pnl_sol` on every sell swap, so
partial sells land in their own window), bars per hour / 6h / day + running total; PNL card in the tab. Bump `TRADES_VERSION` when
`group_trades()` output changes (stored trades are rebuilt once by `ensure_current()`).
HISTORY SYNC (`sync_wallet`, tests `tests/test_journal_sync.py`): NEW pages until a known tx, a GAP cursor (`gap_sig`) when that
didn't fit in `forward_pages`, then HISTORY back to the first tx. Only an EMPTY page (or Helius' end) means done: Helius returns
short pages mid-history (`helius_page`; the same fix is in `kol_research._helius_page`, KOL syncs resumed once). Progress saved
every page; `oldest_ts` ("back to <date>") and `last_error` are shown on the wallet.
CRITIQUES (`core/journal_review.py`, tests `tests/test_journal_review.py`): `facts(t)` = every measured number per trade (incl.
`after_exit_x`: peak in the 24h after your last sell / your exit, from `enrich()` v2; peak capture; drawdown; size; fees; adds;
the coin's REAL verdict). `notes()` rules -> mistakes (sold early, gave back a winner, bought the top, averaged down, no stop,
oversized, fee drag, bought a fake) + good moves; `patterns()` buckets closed trades (entry mcap, size, hold, adds, hour, narrative,
REAL/fake) that differ >= 15 pts from your win rate (n >= 3), each with trade ids; `mistakes()` totals. Coins you traded that the
scanner never checked get the full runner check via `pipeline.check_coins()` (`check_due`, table `j_checks`). Claude (keyed only)
rewrites per-trade reviews / the coach summary, and `grounded()` DROPS any text with a number not in the data it was given or
without a `[trade:<id>]` citation. API: `/api/journal/critique`, trade detail `review`, rows `flags`. UI: CRITIQUE card + REVIEW.
Phases 2-6 of the brief (context, AI review citing trade ids, write-first journal UI, thesis engine, real-time) build on `j_trades`.
Run `python -m pytest tests -q` after touching parsing / grouping.

### STRATEGY (thesis panel)
`core/playbook.py` -> `/api/playbook?tf=`: SPOT (hit rate + lift by narrative, socials, dev record, KOL buy, holder rewards),
BUY (odds ladder: P(next level | reached level), speed to $100k, REAL vs FAKE), EXIT OR HOLD (share of peak runners keep by
group / catalyst), TAKING LOSSES (after -30/50/70% from the high, how often a runner made a new high, from `snapshots`; your
KOLs' stop-losses). `rules()` writes the thesis; Claude rewrites it when keyed. Cached `playbook.cache_min` (15).

### Timeframes
The dashboard's TIMEFRAME bar (7D … 1H; 1H is the shortest) passes `?tf=` to `/api/state`. `api/server.py:TIMEFRAMES` lists them;
runners count by when they crossed the bar (`ts_100k`, else launch), launches by launch time. Add a timeframe
there and in `TFS` in web/app.js.

### Coin pictures + fake explanations
- `api/images.py` (async, cached in the data dir, misses retried hourly): `/api/img/<mint>` (coin's own link, KOL
  holdings link, pump.fun metadata JSON image, Jupiter icon, DexScreener CDN, pump.fun image service),
  `/api/pfp/<handle>` (X photo / unavatar), `/api/srcicon/<source>` (site favicons for SENSORY INPUT; add the
  domain to `SOURCE_DOMAINS` for a new source). Only public https URLs are fetched (`safe_url`).
  Frontend: `coinImg(url, sym, big, mint)`; pass the mint so the proxy is used.
- `core/forensics.explain_fake(coin)` -> `coin["fake"] = {headline, failed, reasons, metrics}` for coins with
  is_real False; shown by `fakeBlock()` in the coin popover, COIN FILE and the FEES agent list.

### 𝕏 POSTS tab
`core/xposts.py` -> `/api/coin/<mint>/x`: the posts that pushed a coin. Sources: the tweet the coin links to (X API with
`X_BEARER_TOKEN`, else the free `publish.twitter.com/oembed`, cached in kv `oembed:<id>`), tweet links in the description,
and X search results (`x_top_tweets`, top 8 by engagement, from `sources/twitter.py`). Each post gets a phase vs the run
(before launch / before it crossed $100k / after) and `boost` = before or during the run AND (linked tweet, celebrity,
KOL, big account, or real engagement). UI: COIN FILE tabs (`CF_TAB`, `xPostsHtml`) and the coin popover's "Posts that boosted it" (key B).

### QUARANTINE (fake runners out of the narrative web)
`api/server.themes_live()` feeds the Synapse with REAL + still-analyzing runners only (`thesis.compute(..., coins=clean)`); fake runners
(is_real False) go to `quarantine` {count, pct, by_theme, top} shown under SENSORY INPUT (`#quarantine`); "view all" -> `fakeListPop`
(`/api/coins?real=false`, each with its fake headline). Narrative popovers list `real=notfake` coins.

### Clickable Synapse + popovers
Everything in the Synapse opens a Claude-style popover (`#coinpop`, web/app.js): narrative neurons -> `themePop`,
agent blobs -> `agentPop` (SCOUT/HOLDERS/KOLS/FEES/CATALYST/THESIS), SENSORY INPUT cards -> `sourcePop`, tape rows
and coin lists -> `openPop` (coin card; Backspace/← returns to the list it came from). Hit-testing lives in
web/synapse.js `pick()`. Lists come from `/api/coins?tf=&theme=&catalyst=&real=&fail=&kols=&sort=`.

### A dashboard panel
Add a `<section class="panel p-cyan" id="x">` in web/index.html, a grid-area in style.css, and a
`renderX()` in app.js called from `refresh()`. Data comes from `/api/state`; add fields in
`api/server.py:state()`.

## Shipping (cloud + desktop)
- `python run.py` with no args = `start` (scheduler + dashboard). It binds `0.0.0.0:$PORT` when `PORT` is set.
- **Cloud:** `render.yaml` (Render button, auto-deploys on push) and a `Dockerfile` (Railway, Fly, any VPS; data in `/data`).
- **Desktop:** `launcher.py` is the app entry point. `build_desktop.py` runs PyInstaller, and
  `.github/workflows/desktop.yml` builds Windows/macOS/Linux and publishes a GitHub Release on every push to main.
  `version.json` is stamped at build time. `core/updates.py` compares it with the latest release and drives the update banner.
- **Friends Edition** (`core/edition.py`): the same code built a second time (`EDITION=friends` in the workflow matrix) as
  `TrenchScope-Friends-v1.N-*`: its own data folder (`TrenchScopeFriends`), port 8100 and a FRIENDS EDITION badge, so it never
  shares keys, KOLs or history with the main copy, even on one computer. Same release, same update banner. Run from source
  with `TRENCH_EDITION=friends`. Add an edition: a row in `EDITIONS` + the workflow matrix.
- **Writable state** (db, `settings.json`, your copies of data/*.json, `config.local.json`) lives in `TRENCH_DATA_DIR`
  (desktop: the OS user-data folder; default: `./data`). Bundled defaults in `ROOT/data` are the fallback.
- **Settings API** (`/api/settings`): saving is allowed from localhost, or with header `x-admin-password` when `ADMIN_PASSWORD`
  is set (hosted). Changing the mode re-execs the process.
- New plugin modules are picked up by the desktop build automatically (`--collect-submodules`).

- `created_ts` always keeps the earliest value any source reports (DexScreener's first pair = launch).
- Non-runners older than lookback + 4 days are pruned each scan.

- DB reads use per-thread read connections (WAL), so the dashboard never waits on a scan's writes; writes
  commit in chunks of 200.
- Popovers render instantly from cached/known data (`cj`/`cjTrack`/`peek` in app.js); hovering a coin prefetches it.

## Conventions
- All thresholds in config.json; read via `self.conf` (plugins) or `get_config().get_path(...)`.
- Demo mode (`--demo` / `TRENCH_MODE=demo`) uses only `is_demo=True` sources and `data/trench_demo.db`.
- Log with `core.events.log(AGENT, msg, level)`; it feeds THE TRACE and stdout.
- Escape every external string in the frontend with `esc()` (coin names are attacker-controlled).
- Quick check after changes: `python run.py scan --demo && python run.py thesis daily --demo`.
- Journal math: `python -m pytest tests -q`.
