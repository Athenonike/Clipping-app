"""Text embeddings for moments (and anything else that needs one), stored in public.embeddings.

Two backends behind one interface:
- fastembed (ONNX on CPU, default model BAAI/bge-small-en-v1.5, 384 dims; downloads once from Hugging Face)
- hash: deterministic bag-of-words feature hashing, no download. For tests and offline dev only; it
  captures word overlap, not meaning.
Rows record `model`, so vectors from different backends are never compared with each other.
"""

from __future__ import annotations

import hashlib
import math
import re
import threading
from typing import Any, Protocol


class Embedder(Protocol):
    model: str
    dims: int

    def embed(self, texts: list[str]) -> list[list[float]]: ...


class HashEmbedder:
    def __init__(self, dims: int = 384) -> None:
        self.dims = dims
        self.model = f"hash-bow-{dims}"

    def _vec(self, text: str) -> list[float]:
        v = [0.0] * self.dims
        tokens = re.findall(r"[a-z0-9']+", text.lower())
        grams = tokens + [f"{a} {b}" for a, b in zip(tokens, tokens[1:], strict=False)]
        for g in grams:
            h = hashlib.blake2b(g.encode(), digest_size=8).digest()
            idx = int.from_bytes(h[:4], "little") % self.dims
            v[idx] += 1.0 if h[4] & 1 else -1.0
        norm = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / norm for x in v]

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [self._vec(t) for t in texts]


class FastEmbedEmbedder:
    _lock = threading.Lock()
    _models: dict[str, Any] = {}

    def __init__(self, model_name: str = "BAAI/bge-small-en-v1.5") -> None:
        self.model = model_name
        self.dims = 0

    def _load(self) -> Any:
        with self._lock:
            if self.model not in self._models:
                from fastembed import TextEmbedding

                self._models[self.model] = TextEmbedding(model_name=self.model)
            return self._models[self.model]

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        out = [[float(x) for x in v] for v in self._load().embed(texts)]
        self.dims = len(out[0])
        return out


def get_embedder(model: str) -> Embedder:
    """`model` is "hash" or "hash-<dims>", or a fastembed model name."""
    if model == "hash" or model.startswith("hash-"):
        dims = int(model.split("-")[-1]) if model != "hash" and model.split("-")[-1].isdigit() else 384
        return HashEmbedder(dims)
    return FastEmbedEmbedder(model)


def cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a)) or 1.0
    nb = math.sqrt(sum(y * y for y in b)) or 1.0
    return dot / (na * nb)
