"""Pick 30-50 distinct briefs from ~300 scored candidates, and fill the online test's arms.

Slots come in three arms (contracts ExperimentArm):
- random: uniform among rubric-passing candidates. This is the control the model is measured against (V5).
- explore: Thompson draw from N(predicted_lift, uncertainty) with a bonus for arms we have no outcomes for,
  so the system keeps learning about what it does not already like (the doc's 20%).
- model: maximal marginal relevance, i.e. best score minus a penalty for similarity to anything already
  picked.

Every arm obeys the same distinctness rules (no two picks at or above the similarity threshold, and no two
picks sharing an exclusive key such as the same hook or the same moment + opening + format), and the
arms take turns in a seeded, shuffled slot order, so neither the model nor the control gets first claim on
the best candidates. Model and explore picks also enforce the variety quota (at least 4 hook types and 3
formats in a set of 30 or more), counting every pick in the set.
"""

from __future__ import annotations

import math
import random
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal
from uuid import UUID

from .config import ScoringSettings
from .similarity import SimilarityModel

Arm = Literal["model", "random", "explore"]


@dataclass
class Candidate:
    variant_id: UUID
    hook_type: str
    format: str
    moment_id: str
    text: str  # hook + on-screen text, what similarity compares
    passes_rubric: bool
    predicted_lift: float
    uncertainty: float
    untested: bool = False
    # Keys no two picks may share, e.g. the hook id and the (moment, opening, format) structure, so two
    # briefs never differ only in hook and caption text. Empty = no hard key (similarity still applies).
    exclusive: tuple[str, ...] = ()


@dataclass
class Pick:
    variant_id: UUID
    arm: Arm
    rank: int  # 1 = highest predicted lift among the selected set (selection_rank)
    fill_order: int  # 1 = first slot filled
    predicted_lift: float


@dataclass
class Selection:
    picks: list[Pick]
    seed: int
    random_share: float
    explore_share: float
    slots: dict[str, int]  # planned slots per arm
    filled: dict[str, int]  # slots actually filled per arm
    unfilled: int = 0
    max_pair_similarity: float = 0.0
    notes: list[str] = field(default_factory=list)

    def params(self) -> dict[str, object]:
        """What goes under generation_batches.params.selection (V5 reads it)."""
        return {
            "seed": self.seed,
            "random_share": self.random_share,
            "explore_share": self.explore_share,
            "slots": self.slots,
            "filled": self.filled,
            "unfilled": self.unfilled,
            "max_pair_similarity": round(self.max_pair_similarity, 4),
        }


def plan_slots(k: int, random_share: float, explore_share: float) -> dict[str, int]:
    """Random takes its share of all slots; explore takes its share of the rest (out of the model's half)."""
    n_random = round(k * random_share)
    n_explore = round((k - n_random) * explore_share)
    return {"model": k - n_random - n_explore, "random": n_random, "explore": n_explore}


def quota(k: int, base: int, available: int) -> int:
    """`base` distinct values per set of 30, scaled down for smaller sets, capped by what exists."""
    scaled = base if k >= 30 else max(1, math.ceil(base * k / 30))
    return min(scaled, available)


class Selector:
    def __init__(self, candidates: Sequence[Candidate], sim: SimilarityModel, s: ScoringSettings) -> None:
        self.c = list(candidates)
        self.sim = sim
        self.s = s
        self._index = {c.variant_id: i for i, c in enumerate(self.c)}
        lifts = [c.predicted_lift for c in self.c] or [0.0]
        lo, hi = min(lifts), max(lifts)
        self._norm = [(c.predicted_lift - lo) / (hi - lo) if hi > lo else 0.5 for c in self.c]

    def too_similar(self, a: UUID, b: UUID) -> bool:
        return self.sim.too_similar(self._index[a], self._index[b])

    # --- per-arm choices ------------------------------------------------------------------------------------
    def _eligible(self, picked: list[int]) -> list[int]:
        taken = set(picked)
        used = {k for j in picked for k in self.c[j].exclusive}
        return [
            i
            for i, c in enumerate(self.c)
            if c.passes_rubric
            and i not in taken
            and not used.intersection(c.exclusive)
            and not any(self.sim.too_similar(i, j) for j in picked)
        ]

    def _quota_filter(self, pool: list[int], picked: list[int], remaining: int, k: int) -> list[int]:
        """When the remaining model/explore slots are only just enough to meet the variety quota, only offer
        candidates that add a missing hook type or format."""
        elig_all = [c for c in self.c if c.passes_rubric]
        need_h = quota(k, self.s.selector_min_hook_types, len({c.hook_type for c in elig_all}))
        need_f = quota(k, self.s.selector_min_formats, len({c.format for c in elig_all}))
        have_h = {self.c[i].hook_type for i in picked}
        have_f = {self.c[i].format for i in picked}
        miss_h, miss_f = max(0, need_h - len(have_h)), max(0, need_f - len(have_f))
        if remaining > max(miss_h, miss_f):
            return pool
        both = [i for i in pool if self.c[i].hook_type not in have_h and self.c[i].format not in have_f]
        if miss_h and miss_f and both:
            return both
        if miss_h >= miss_f and miss_h:
            narrowed = [i for i in pool if self.c[i].hook_type not in have_h]
        elif miss_f:
            narrowed = [i for i in pool if self.c[i].format not in have_f]
        else:
            narrowed = pool
        return narrowed or pool

    def _model(self, pool: list[int], picked: list[int]) -> int:
        lam = self.s.selector_lambda
        return max(pool, key=lambda i: (lam * self._norm[i] - (1 - lam) * self.sim.max_sim(i, picked), -i))

    def _explore(self, pool: list[int], rng: random.Random) -> int:
        def draw(i: int) -> float:
            c = self.c[i]
            bonus = c.uncertainty if c.untested else 0.0
            return rng.gauss(c.predicted_lift, max(1e-6, c.uncertainty)) + bonus

        return max(pool, key=draw)

    # --- the whole set --------------------------------------------------------------------------------------
    def pick(
        self, k: int, *, random_share: float = 0.5, explore_share: float = 0.2, seed: int | None = None
    ) -> Selection:
        seed = seed if seed is not None else random.SystemRandom().randrange(2**31)
        rng = random.Random(seed)  # noqa: S311 - experiment randomisation must be reproducible, not secret
        slots = plan_slots(k, random_share, explore_share)
        order: list[Arm] = []
        for arm_name in ("model", "random", "explore"):
            order += [arm_name] * slots[arm_name]
        rng.shuffle(order)
        picked: list[int] = []
        arms: list[Arm] = []
        filled = {"model": 0, "random": 0, "explore": 0}
        unfilled = 0
        for n, arm in enumerate(order):
            pool = self._eligible(picked)
            if not pool:
                unfilled += len(order) - n
                break
            if arm == "random":
                i = rng.choice(pool)
            else:
                remaining = sum(1 for a in order[n:] if a != "random")
                pool = self._quota_filter(pool, picked, remaining, k)
                i = self._model(pool, picked) if arm == "model" else self._explore(pool, rng)
            picked.append(i)
            arms.append(arm)
            filled[arm] += 1
        by_lift = sorted(range(len(picked)), key=lambda p: (-self.c[picked[p]].predicted_lift, p))
        rank = {p: r + 1 for r, p in enumerate(by_lift)}
        picks = [
            Pick(self.c[i].variant_id, arms[p], rank[p], p + 1, self.c[i].predicted_lift)
            for p, i in enumerate(picked)
        ]
        max_pair = max(
            (self.sim.sim(a, b) for x, a in enumerate(picked) for b in picked[x + 1 :]),
            default=0.0,
        )
        sel = Selection(picks, seed, random_share, explore_share, slots, filled, unfilled, max_pair)
        if unfilled:
            sel.notes.append(f"{unfilled} slots unfilled: not enough distinct rubric-passing candidates")
        return sel
