# Public corpus and pattern library (virality brief V2)

Thousands of public Shorts and Reels, found only through official APIs, each compared with **the same
account's other recent posts**, mined weekly into named patterns: what creators do differently on the posts
that take off. The scorer (V4) retrieves from it; the admin page `/admin/patterns` shows it.

```
corpus.collect (daily) ─▶ public_videos (+ same-account baseline, is_viral) ─▶ extract.features (V1, metadata only)
corpus.refresh (daily) ─▶ re-read raw fields before 30 days, purge what can't be refreshed
build.patterns (weekly) ─▶ patterns + public_video_patterns + pattern_builds (held-out check)
```

## Labels

For every public post with at least 5 other eligible posts from the same account (7 to 180 days old):

- `view_ratio = (views + 1) / (median views of the account's 20 most recent other posts + 1)`
- `is_viral = true` at 2x or more (the same bar as a creator "hit" in outcome tracking), `false` at 1.25x or
  less, `null` in between or without a baseline.

Comparing within an account removes follower count and niche from the question. Lifetime views are used, so
posts younger than 7 days are left out. Since March 2025 YouTube counts every start or replay of a Short as a
view. Instagram Business Discovery accounts use `view_count` (includes paid views), or likes if it is missing.
Hashtag top posts have no account, so they are examples, never labels.

## Patterns

A pattern is a conjunction of up to three facets (`cluster_key` like `hook_named_pain|hook_type=pov`):

| Facet | From |
| --- | --- |
| `hook_type=…`, `structure=…`, `payoff=…` | V1 labels on the title/caption (`video_features`) |
| `hook_question`, `hook_named_pain`, `hook_named_result`, `hook_second_person`, `hook_number`, `hook_words=short/medium/long` | `traits.py` on the hook text (title, else caption first line) |
| `duration=le15/16_30/31_60/gt60`, `cta=…`, `hashtags=few/many` | API duration, caption |

`patterns.mine` keeps a pattern only if all of these hold (see the module docstring):

1. It is over- (boost) or under-represented (avoid) among viral posts vs the same accounts' normal posts by at
   least 1.2x, with enough support (15 viral posts, or 15 expected for avoid).
2. Its 95% interval from a bootstrap over **accounts** excludes 1, and Benjamini-Hochberg keeps the false
   discovery rate at 5% across everything tested.
3. A longer pattern beats every shorter pattern inside it by 10% and is significant within the posts that
   already match the shorter one.
4. Strongest first, it still holds (Bonferroni) on the posts that already-accepted patterns do not cover.

On simulated data with one planted boost and one planted avoid effect, it finds exactly those two in 13 of 15
seeds (one stray in each of the other two), and nothing in 10 of 10 pure-noise worlds (`tests/test_corpus_patterns.py`).

Every build also runs `evaluate_holdout`: 5 folds split by account, mine on 80%, measure on the other 20%. The
admin page reads it out: how often posts matching a boost pattern broke out on creators the patterns were not
mined from, versus the base rate. **That number, not the pattern count, says whether the library is worth
using.** Patterns are built for all niches and for each niche with at least 45 viral posts.

Names and descriptions: Claude (`CORPUS_WRITEUP_MODEL`, default `claude-sonnet-5-5`) when `ANTHROPIC_API_KEY`
is set, else a template; a pattern that was active last week keeps its name. The measured numbers are always
appended verbatim.

For scorer code (V4): `public.patterns where active` (`stats->>'kind'` is `boost` or `avoid`, `niche` null =
all niches), membership in `public.public_video_patterns`, and for your own candidates
`media.corpus.match(facets(hook_type, structure, payoff, traits_from_text(hook, caption, duration_s)), keys)`.

## Data rules

- Sources: YouTube Data API v3 (API key) and the Instagram Graph API through our own professional account
  (Business Discovery, Hashtag Search). No scraping, no bought datasets, no TikTok (its public-data API is
  research-only). Official APIs do not hand out video files, so public videos go through V1 metadata-only:
  visual and audio signals are null for them.
- Raw API fields expire after `CORPUS_RAW_TTL_DAYS` (30). `corpus.refresh` re-reads YouTube rows 5 days before
  expiry (1 unit per 50 videos) and Business Discovery accounts (1 call each). What cannot be refreshed is
  purged: title, caption, url, handle, account id, stats, `view_ratio` and `is_viral`, plus the same text and
  account numbers inside `video_features.signals`. Kept: ids, niche, source, `derived` traits, V1 labels and
  embeddings. Hand-logged rows (`media-corpus import-manual`) never expire. Whether stats-derived labels may
  be kept longer is a question for the YouTube compliance audit (III.L).
- Quotas: every call is logged in `corpus_api_calls` before it is sent. YouTube stops at
  `CORPUS_YOUTUBE_DAILY_UNITS` (default 9,000 of the 10,000 daily units, Pacific day); one search query costs
  about 100 + 2 per new channel. Instagram stops at 30 unique hashtags per rolling 7 days and reads each
  hashtag at most once a week.

## Run

```bash
cd services/media
CORPUS_FAKE_APIS=1 uv run media-corpus collect youtube --max-units 1500   # fake world, no keys needed
uv run media-worker --once                                                 # extract.features for new rows
CORPUS_FAKE_APIS=1 uv run media-corpus build                               # prints the held-out check
uv run media-corpus stats
uv run media-corpus sweep --loop 3600      # production: enqueue collect/refresh daily, build weekly
```

Seed queries, hashtags and Business Discovery accounts per niche live in `niches.py`
(`media-corpus collect instagram --account fitness:somecoach` adds one for a run). The fake world plants one
boost effect (POV hook that names a pain, about 3x) and one avoid effect (list hooks); a correct pipeline
finds those.

YouTube was run against the real API on Dec 17, 2026: `--max-units 600` per niche, all five niches, about 2,750
units in total, gave 21,250 Shorts from 510 channels, 14,397 of them labelled (5,193 viral). Channel uploads
are where the volume comes from (about 40 Shorts per unit spent), so small runs go a long way. Still taken from
the docs and untested: Instagram `view_count` on Business Discovery and the exact quota error text.

Re-labelled with Claude on Dec 17, 2026 (`claude-haiku-5-5`, 21,210 Shorts, about 13 minutes at 24 parallel
calls, about $3.20, no call fell back to the rules). Hook labels come from titles and captions only, and Haiku
puts 53% of them in `curiosity`. Compared with the keyword-rule build:

| Scope | Rules: patterns, held-out lift | Claude labels: patterns, held-out lift |
| --- | --- | --- |
| all niches | 0 | 2 boost (`hook_type=list` 1.30x over 242 accounts, `structure=list` 1.22x); 1.13x, replication 1.0 |
| ai_tools | 0 | 0 (2 tested, none held) |
| consumer_apps | 1 boost; 1.07x | 2 boost (list hook, over 60 s); 0.99x |
| finance | 2 boost; 1.12x | 1 boost (number in hook); 1.10x |
| fitness | 1 boost | 1 boost (names a concrete result, 1.97x) + 1 avoid (`payoff=none`, 0.65x) |
| productivity | 0 | 0 |

So better labels gave the first pattern that holds across niches (list hooks), but the per-niche patterns did
not get stronger. The bigger limit is that public examples are metadata only (no frames, no spoken first line).

Setting the key: `YOUTUBE_API_KEY` in the media service's environment (wherever `media-worker` and
`media-corpus sweep` run), never in the web app or Vercel's public variables. In Google Cloud, restrict the key
to the YouTube Data API v3. Locally, put it in the repo-root `.env` (git-ignored).
