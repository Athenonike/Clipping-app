"""When two variants are too alike to send to creators in the same niche.

Instagram stops recommending near-identical reposts, TikTok keeps unoriginal content out of For You, and
YouTube's inauthentic-content policy covers templated Shorts. A variant is not filmed yet, so similarity is
a composite of what will make the videos look and sound alike: the hook and on-screen text (text
embedding), the source moment (same clip, or visually close clips by moment embedding), and the format.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from typing import Protocol

import numpy as np
import numpy.typing as npt

from .config import ScoringSettings

Vec = npt.NDArray[np.float32]


class Embedder(Protocol):
    model: str

    def embed(self, texts: list[str]) -> list[list[float]]: ...


class HashingEmbedder:
    """Offline fallback: hashed word and character-trigram counts. Catches near-duplicates and shared
    phrasing, not paraphrases. Used when media.analysis.embed is not installed."""

    model = "hash-ngram-512"

    def __init__(self, dims: int = 512) -> None:
        self.dims = dims

    def _vec(self, text: str) -> list[float]:
        v = np.zeros(self.dims, dtype=np.float32)
        low = re.sub(r"\s+", " ", text.lower()).strip()
        feats = re.findall(r"[a-z0-9']+", low)
        feats += [low[i : i + 3] for i in range(max(0, len(low) - 2))]
        for f in feats:
            h = int.from_bytes(hashlib.blake2b(f.encode(), digest_size=8).digest(), "little")
            v[h % self.dims] += 1.0 if (h >> 63) == 0 else -1.0
        n = float(np.linalg.norm(v))
        return (v / n).tolist() if n > 0 else v.tolist()

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [self._vec(t) for t in texts]


def default_embedder() -> Embedder:
    """media.analysis.embed when installed (the same text model the extractor uses), else hashing."""
    try:
        from ..features.analysis_adapter import Toolkit

        e = Toolkit().text_embedder()
    except Exception:  # noqa: BLE001 - any import or model-load failure means: use the fallback
        e = None
    return e if e is not None else HashingEmbedder()


def normalize(rows: Sequence[Sequence[float]]) -> npt.NDArray[np.float32]:
    m = np.asarray(rows, dtype=np.float32)
    if m.size == 0:
        return m.reshape(0, 0)
    n = np.linalg.norm(m, axis=1, keepdims=True)
    n[n == 0] = 1.0
    return np.asarray(m / n, dtype=np.float32)


class SimilarityModel:
    """Pairwise composite similarity over a fixed candidate list, precomputed once (300 x 300 is tiny)."""

    def __init__(
        self,
        texts: list[str],
        moment_ids: list[str],
        formats: list[str],
        s: ScoringSettings,
        embedder: Embedder | None = None,
        moment_vectors: dict[str, list[float]] | None = None,
    ) -> None:
        n = len(texts)
        embedder = embedder or default_embedder()
        emb = normalize(embedder.embed(texts)) if n else np.zeros((0, 0), np.float32)
        text_sim = np.clip(emb @ emb.T, 0.0, 1.0) if n else np.zeros((0, 0), np.float32)
        same_moment = np.array([[a == b for b in moment_ids] for a in moment_ids], dtype=np.float32)
        moment_sim = same_moment
        if moment_vectors:
            mv = {k: v for k, v in moment_vectors.items() if k in set(moment_ids)}
            if mv:
                keys = list(mv)
                mm = normalize([mv[k] for k in keys])
                idx = {k: i for i, k in enumerate(keys)}
                close = np.clip(mm @ mm.T, 0.0, 1.0)
                moment_sim = same_moment.copy()
                for i, a in enumerate(moment_ids):
                    for j, b in enumerate(moment_ids):
                        if a != b and a in idx and b in idx:
                            moment_sim[i, j] = close[idx[a], idx[b]]
        same_format = np.array([[a == b for b in formats] for a in formats], dtype=np.float32)
        w = s.sim_w_text + s.sim_w_moment + s.sim_w_format
        self.matrix: npt.NDArray[np.float32] = np.asarray(
            (s.sim_w_text * text_sim + s.sim_w_moment * moment_sim + s.sim_w_format * same_format) / w,
            dtype=np.float32,
        )
        self.text_model: str = embedder.model
        self.threshold = s.selector_max_similarity

    def sim(self, i: int, j: int) -> float:
        return float(self.matrix[i, j])

    def too_similar(self, i: int, j: int) -> bool:
        return i != j and self.sim(i, j) >= self.threshold - 1e-9

    def max_sim(self, i: int, others: Sequence[int]) -> float:
        if not others:
            return 0.0
        return float(np.max(self.matrix[i, list(others)]))
