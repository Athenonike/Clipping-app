"""Pattern mining: which combinations of hook and format facets are over-represented among a creator's viral
posts compared with the same creators' normal posts.

A pattern is a conjunction of up to three facets, e.g. `hook_type=pov|hook_named_pain` ("POV hook that names a
pain"). For each one:

    share_viral  = share of viral posts that match       (viral: >= 2x the account's own median)
    share_normal = share of normal posts that match      (normal: <= 1.25x), same accounts only
    ratio        = share_viral / share_normal            (with +0.5 / +1 smoothing)

Only accounts with at least one viral and one normal post count, so account size and niche cancel out: the
question is what a creator does differently when a post takes off. Uncertainty comes from a bootstrap over
accounts (posts from one account are not independent), p-values from the same bootstrap (normal
approximation), and Benjamini-Hochberg keeps the false discovery rate at `fdr` across all tested patterns.
Then, so the list is not twenty restatements of one finding: a longer pattern must clear every shorter
pattern inside it by 10% and be significant within the posts that already match the shorter one; and
patterns (boost and avoid together) are accepted strongest first only if they still hold (Bonferroni) on
the posts that the accepted ones do not cover.

`evaluate_holdout` checks the whole procedure out of sample: mine on 80% of accounts, then measure on the
other 20% whether posts matching a found pattern are viral more often than average (5 folds, pooled).
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from itertools import combinations
from typing import Any

import numpy as np
import numpy.typing as npt

# Facets that are true/false traits; only "true" becomes an item.
_BOOL_TRAITS = ("hook_question", "hook_named_pain", "hook_named_result", "hook_second_person", "hook_number")
# Categorical traits from public_videos.derived (value "none"/None is not an item).
_CAT_TRAITS = {
    "hook_words": "hook_words",
    "duration_bucket": "duration",
    "cta": "cta",
    "hashtags": "hashtags",
}


def facets(
    hook_type: str | None,
    structure: str | None,
    payoff: str | None,
    derived: Mapping[str, Any] | None,
) -> frozenset[str]:
    """The items a video has. Works for public videos (labels from video_features, traits from derived)
    and for scorer candidates (traits from traits.traits_from_text)."""
    items: set[str] = set()
    if hook_type:
        items.add(f"hook_type={hook_type}")
    if structure and structure != "other":
        items.add(f"structure={structure}")
    if payoff:
        items.add(f"payoff={payoff}")
    d = derived or {}
    for k in _BOOL_TRAITS:
        if d.get(k) is True:
            items.add(k)
    for k, name in _CAT_TRAITS.items():
        v = d.get(k)
        if v and v != "none":
            items.add(f"{name}={v}")
    return frozenset(items)


def key_of(items: Iterable[str]) -> str:
    return "|".join(sorted(items))


def items_of(cluster_key: str) -> frozenset[str]:
    return frozenset(x for x in cluster_key.split("|") if x)


def match(item_set: frozenset[str], cluster_keys: Iterable[str]) -> list[str]:
    """Cluster keys (patterns) that a video or candidate with these facets matches."""
    return [k for k in cluster_keys if items_of(k) <= item_set]


def _facet_name(item: str) -> str:
    return item.split("=", 1)[0]


@dataclass
class Sample:
    id: str
    account: str
    viral: bool
    items: frozenset[str]
    ratio: float | None = None


@dataclass
class MinedPattern:
    items: tuple[str, ...]
    n_viral: int
    n_normal: int
    share_viral: float
    share_normal: float
    ratio: float
    ci_low: float
    ci_high: float
    p_value: float
    q_value: float = 1.0
    accounts: int = 0  # accounts with at least one matching viral post
    kind: str = "boost"  # boost: over-represented in viral posts; avoid: under-represented
    member_ids: list[str] = field(default_factory=list)

    @property
    def key(self) -> str:
        return key_of(self.items)

    def stats(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "n_viral": self.n_viral,
            "n_normal": self.n_normal,
            "share_viral": round(self.share_viral, 4),
            "share_normal": round(self.share_normal, 4),
            "ratio_ci_low": round(self.ci_low, 4),
            "ratio_ci_high": round(self.ci_high, 4),
            "p_value": round(self.p_value, 5),
            "q_value": round(self.q_value, 5),
            "accounts": self.accounts,
        }


@dataclass
class MiningParams:
    min_support: int = 15
    max_len: int = 3
    bootstrap: int = 400
    fdr: float = 0.05
    min_ratio: float = 1.2
    redundancy: float = 1.1
    max_boost: int = 30
    max_avoid: int = 10
    seed: int = 7


def matched_accounts(samples: list[Sample]) -> list[Sample]:
    has_v: set[str] = {s.account for s in samples if s.viral}
    has_n: set[str] = {s.account for s in samples if not s.viral}
    both = has_v & has_n
    return [s for s in samples if s.account in both]


def _ratio(a: Any, nv: Any, c: Any, nn: Any) -> Any:
    return ((a + 0.5) / (nv + 1.0)) / ((c + 0.5) / (nn + 1.0))


def _bh(p: npt.NDArray[np.float64]) -> npt.NDArray[np.float64]:
    n = len(p)
    if n == 0:
        return p
    order = np.argsort(p)
    ranked = p[order] * n / (np.arange(n) + 1)
    q = np.minimum.accumulate(ranked[::-1])[::-1]
    out = np.empty(n)
    out[order] = np.minimum(q, 1.0)
    return out


def _enumerate(
    cols: dict[str, npt.NDArray[np.bool_]], min_support: int, max_len: int
) -> dict[tuple[str, ...], npt.NDArray[np.bool_]]:
    """Apriori over item columns: itemsets matched by at least min_support samples, one item per facet."""
    level: dict[tuple[str, ...], npt.NDArray[np.bool_]] = {
        (k,): v for k, v in cols.items() if int(v.sum()) >= min_support
    }
    out = dict(level)
    for _ in range(2, max_len + 1):
        items = sorted({i for s in level for i in s})
        nxt: dict[tuple[str, ...], npt.NDArray[np.bool_]] = {}
        for s, col in level.items():
            for it in items:
                if it <= s[-1] or _facet_name(it) in {_facet_name(x) for x in s}:
                    continue
                cand = (*s, it)
                if any(sub not in level for sub in combinations(cand, len(cand) - 1)):
                    continue
                c = col & cols[it]
                if int(c.sum()) >= min_support:
                    nxt[cand] = c
        out.update(nxt)
        level = nxt
        if not level:
            break
    return out


def mine(samples: list[Sample], p: MiningParams | None = None) -> list[MinedPattern]:
    p = p or MiningParams()
    data = matched_accounts(samples)
    if not data:
        return []
    viral = np.array([s.viral for s in data])
    nv, nn = int(viral.sum()), int((~viral).sum())
    vocab = sorted({i for s in data for i in s.items})
    cols = {it: np.array([it in s.items for s in data]) for it in vocab}
    sets = _enumerate(cols, p.min_support, p.max_len)
    if not sets:
        return []
    keys = list(sets)
    M = np.stack([sets[k] for k in keys], axis=1)  # samples x itemsets
    a = (M & viral[:, None]).sum(axis=0)
    c = (M & ~viral[:, None]).sum(axis=0)
    ratio = _ratio(a, nv, c, nn)
    point = {k: float(r) for k, r in zip(keys, ratio, strict=True)}

    boost = (a >= p.min_support) & (ratio >= p.min_ratio)
    # An absence is only evidence if we would have expected min_support viral posts with the pattern.
    avoid = (c * nv / max(nn, 1) >= p.min_support) & (ratio <= 1.0 / p.min_ratio)
    cand = np.flatnonzero(boost | avoid)
    if len(cand) == 0:
        return []

    accounts = sorted({s.account for s in data})
    aidx = {a_: i for i, a_ in enumerate(accounts)}
    acc = np.array([aidx[s.account] for s in data])
    rng = np.random.default_rng(p.seed)
    draws = rng.integers(0, len(accounts), size=(p.bootstrap, len(accounts)))
    W = np.stack([np.bincount(d, minlength=len(accounts)) for d in draws]).astype(np.float64)

    def boot(cols_: npt.NDArray[np.bool_], keep: npt.NDArray[np.bool_]) -> tuple[Any, Any, Any]:
        """Account-level bootstrap of the ratio for each column, on the samples in `keep`.
        Returns (ci_low, ci_high, two-sided p) arrays."""
        v, n_ = viral & keep, ~viral & keep
        A = np.zeros((len(accounts), cols_.shape[1]))
        C = np.zeros((len(accounts), cols_.shape[1]))
        np.add.at(A, acc[v], cols_[v].astype(np.float64))
        np.add.at(C, acc[n_], cols_[n_].astype(np.float64))
        NV = np.bincount(acc[v], minlength=len(accounts)).astype(np.float64)
        NN = np.bincount(acc[n_], minlength=len(accounts)).astype(np.float64)
        lr = np.log(_ratio(W @ A, (W @ NV)[:, None], W @ C, (W @ NN)[:, None]))
        lo_, hi_ = np.exp(np.percentile(lr, [2.5, 97.5], axis=0))
        # Normal approximation on the bootstrap distribution of the log ratio: smooth p-values in the tail,
        # where counting bootstrap replicates would floor at 1/B and make BH useless.
        sd = lr.std(axis=0, ddof=1)
        z = np.abs(lr.mean(axis=0)) / np.where(sd > 0, sd, np.inf)
        pv = np.array([math.erfc(float(x) / math.sqrt(2)) for x in z])
        return lo_, hi_, pv

    everyone = np.ones(len(data), dtype=bool)
    lo, hi, pval = boot(M[:, cand], everyone)
    qval = _bh(pval)

    # 1. Significant after FDR control, and a longer pattern's lower bound must clear every shorter pattern
    #    inside it (otherwise it only restates the shorter one, with noise).
    survivors: list[int] = []
    for j, ci in enumerate(cand):
        k = keys[ci]
        kind = "boost" if ratio[ci] > 1 else "avoid"
        if qval[j] > p.fdr or not (lo[j] > 1 if kind == "boost" else hi[j] < 1):
            continue
        subs = [point[s] for n in range(1, len(k)) for s in combinations(k, n) if s in point]
        if kind == "boost" and any(lo[j] < r * p.redundancy for r in subs):
            continue
        if kind == "avoid" and any(hi[j] > r / p.redundancy for r in subs):
            continue
        # The extra facets must add information: among posts that already match a shorter pattern inside it,
        # matching the longer one must itself be associated with breaking out.
        if len(k) > 1 and not all(
            _adds_information(boot, M[:, ci], sets[s], kind, p.fdr / len(cand))
            for n in range(1, len(k))
            for s in combinations(k, n)
            if s in sets
        ):
            continue
        survivors.append(j)

    # 2. Greedy, strongest first, boost and avoid together: a pattern is kept only if it still holds on the
    #    posts that the patterns already kept do not cover. Shares are relative (a strong pattern makes
    #    everything else look under- or over-represented), and overlapping restatements of one effect drop
    #    out here too.
    def strength(j: int) -> float:
        return math.log(lo[j]) if ratio[cand[j]] > 1 else -math.log(hi[j])

    found: list[MinedPattern] = []
    covered = np.zeros(len(data), dtype=bool)
    limits = {"boost": p.max_boost, "avoid": p.max_avoid}
    for j in sorted(survivors, key=strength, reverse=True):
        ci = cand[j]
        kind = "boost" if ratio[ci] > 1 else "avoid"
        if sum(1 for x in found if x.kind == kind) >= limits[kind]:
            continue
        col = M[:, ci]
        rest = ~covered
        ra, rc = int((col & viral & rest).sum()), int((col & ~viral & rest).sum())
        rv, rn = int((viral & rest).sum()), int((~viral & rest).sum())
        if (ra if kind == "boost" else rc * rv / max(rn, 1)) < p.min_support:
            continue
        rlo, rhi, rp = boot(col[:, None], rest)
        # Bonferroni over the survivors: each residual test is a fresh test.
        if rp[0] > p.fdr / len(survivors) or not (rlo[0] > 1 if kind == "boost" else rhi[0] < 1):
            continue
        covered |= col
        found.append(
            MinedPattern(
                items=keys[ci],
                n_viral=int(a[ci]),
                n_normal=int(c[ci]),
                share_viral=float(a[ci]) / nv,
                share_normal=float(c[ci]) / nn if nn else 0.0,
                ratio=float(ratio[ci]),
                ci_low=float(lo[j]),
                ci_high=float(hi[j]),
                p_value=float(pval[j]),
                q_value=float(qval[j]),
                accounts=len({data[i].account for i in np.flatnonzero(col & viral)}),
                kind=kind,
                member_ids=[data[i].id for i in np.flatnonzero(col)],
            )
        )
    found.sort(key=lambda m: (m.kind != "boost", -m.ci_low if m.kind == "boost" else m.ci_high))
    return found


def _adds_information(boot: Any, col: Any, parent: Any, kind: str, alpha: float) -> bool:
    lo_, hi_, pv = boot(col[:, None], parent)
    return bool(pv[0] <= alpha and (lo_[0] > 1 if kind == "boost" else hi_[0] < 1))


def _fold(account: str, k: int) -> int:
    return int(hashlib.sha1(account.encode()).hexdigest(), 16) % k  # noqa: S324 - not security


def evaluate_holdout(samples: list[Sample], p: MiningParams | None = None, folds: int = 5) -> dict[str, Any]:
    """Out-of-sample check, k folds split by account. Pooled over folds:

    - base_rate: share of held-out posts that are viral
    - boost_precision / boost_lift: viral share among held-out posts matching any boost pattern, and that over
      base_rate (1.0 = patterns carry no information)
    - boost_coverage: share of held-out viral posts that match a boost pattern
    - avoid_rate / avoid_lift: the same for posts matching an avoid pattern and no boost pattern
    - replication: share of boost patterns whose ratio is also above 1 on the held-out accounts
    """
    p = p or MiningParams()
    data = matched_accounts(samples)
    tot = {"n": 0, "viral": 0, "bm": 0, "bm_viral": 0, "am": 0, "am_viral": 0, "pat": 0, "rep": 0}
    for f in range(folds):
        train = [s for s in data if _fold(s.account, folds) != f]
        test = [s for s in data if _fold(s.account, folds) == f]
        if not train or not test:
            continue
        pats = mine(train, MiningParams(**{**p.__dict__, "bootstrap": min(p.bootstrap, 200)}))
        boost = [frozenset(x.items) for x in pats if x.kind == "boost"]
        avoid = [frozenset(x.items) for x in pats if x.kind == "avoid"]
        tv = sum(s.viral for s in test)
        tn = len(test) - tv
        for s in test:
            b = any(x <= s.items for x in boost)
            av = (not b) and any(x <= s.items for x in avoid)
            tot["n"] += 1
            tot["viral"] += s.viral
            tot["bm"] += b
            tot["bm_viral"] += b and s.viral
            tot["am"] += av
            tot["am_viral"] += av and s.viral
        for x in boost:
            a = sum(1 for s in test if s.viral and x <= s.items)
            c = sum(1 for s in test if not s.viral and x <= s.items)
            tot["pat"] += 1
            tot["rep"] += _ratio(a, tv, c, tn) > 1
    base = tot["viral"] / tot["n"] if tot["n"] else None

    def rate(k: str, n: str) -> float | None:
        return tot[k] / tot[n] if tot[n] else None

    prec, avr = rate("bm_viral", "bm"), rate("am_viral", "am")
    return {
        "folds": folds,
        "held_out_posts": tot["n"],
        "base_rate": base,
        "boost_matched": tot["bm"],
        "boost_precision": prec,
        "boost_lift": prec / base if prec is not None and base else None,
        "boost_coverage": tot["bm_viral"] / tot["viral"] if tot["viral"] else None,
        "avoid_matched": tot["am"],
        "avoid_rate": avr,
        "avoid_lift": avr / base if avr is not None and base else None,
        "replication": tot["rep"] / tot["pat"] if tot["pat"] else None,
        "patterns_tested": tot["pat"],
    }


_PHRASES = {
    "hook_question": "asks a question",
    "hook_named_pain": "names a pain",
    "hook_named_result": "names a concrete result",
    "hook_second_person": "talks to 'you'",
    "hook_number": "a number in the hook",
}


def phrase(item: str) -> str:
    if item in _PHRASES:
        return _PHRASES[item]
    k, _, v = item.partition("=")
    v = v.replace("_", " ")
    return {
        "hook_type": f"{v} hook" if v != "pov" else "POV hook",
        "structure": f"{v} structure",
        "payoff": f"payoff {v}",
        "hook_words": {
            "short": "hook of 6 words or fewer",
            "medium": "hook of 7-12 words",
            "long": "hook over 12 words",
        }.get(v, v),
        "duration": {
            "le15": "15 s or shorter",
            "16 30": "16-30 s",
            "31 60": "31-60 s",
            "gt60": "over 60 s",
        }.get(v, v),
        "cta": f"CTA: {v}",
        "hashtags": f"{v} hashtags",
    }.get(k, item)


def template_writeup(m: MinedPattern) -> tuple[str, str]:
    name = " + ".join(phrase(i) for i in m.items)
    name = name[0].upper() + name[1:]
    if m.kind == "boost":
        desc = (
            f"In {m.share_viral:.0%} of viral posts versus {m.share_normal:.0%} of the same creators' normal "
            f"posts: {m.ratio:.1f}x as common when a post takes off "
            f"(95% interval {m.ci_low:.1f}-{m.ci_high:.1f}x,"
            f" {m.accounts} accounts)."
        )
    else:
        desc = (
            f"Less common when a post takes off: {m.share_viral:.0%} of viral posts "
            f"versus {m.share_normal:.0%} "
            f"of normal ones ({m.ratio:.2f}x, 95% interval {m.ci_low:.2f}-{m.ci_high:.2f}x)."
        )
    return name, desc


def finite(x: float) -> float | None:
    return x if math.isfinite(x) else None
