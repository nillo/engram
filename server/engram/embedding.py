from __future__ import annotations

import hashlib
import math
import os
import re
from typing import Protocol


TOKEN_RE = re.compile(r"[a-zA-Z0-9_]+")


class Embedder(Protocol):
    provider: str
    model: str
    dimensions: int

    def embed(self, text: str) -> list[float]:
        ...


class HashEmbedding:
    """Deterministic local lexical sketch for tests and offline development."""

    def __init__(self, dimensions: int = 64) -> None:
        self.provider = "hash"
        self.model = "blake2b-bow"
        self.dimensions = dimensions

    def embed(self, text: str) -> list[float]:
        vector = [0.0] * self.dimensions
        for token in TOKEN_RE.findall(text.lower()):
            digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
            bucket = int.from_bytes(digest[:4], "big") % self.dimensions
            sign = 1.0 if digest[4] % 2 == 0 else -1.0
            vector[bucket] += sign
        norm = math.sqrt(sum(value * value for value in vector))
        if norm == 0:
            return vector
        return [value / norm for value in vector]


def cosine(left: list[float], right: list[float]) -> float:
    if not left or not right or len(left) != len(right):
        return 0.0
    return sum(a * b for a, b in zip(left, right))


class SentenceTransformerEmbedding:
    def __init__(self, model_name: str | None = None) -> None:
        try:
            from sentence_transformers import SentenceTransformer
        except ImportError as exc:
            raise RuntimeError("ENGRAM_EMBEDDER=semantic requires installing the optional sentence-transformers dependency") from exc
        self.provider = "sentence-transformers"
        self.model = model_name or os.getenv("ENGRAM_EMBEDDER_MODEL", "all-MiniLM-L6-v2")
        self._runtime_model = SentenceTransformer(self.model)
        self.dimensions = int(self._runtime_model.get_sentence_embedding_dimension())

    def embed(self, text: str) -> list[float]:
        return [float(value) for value in self._runtime_model.encode(text, normalize_embeddings=True).tolist()]


def embedder_metadata(embedder: Embedder) -> dict[str, int | str]:
    return {
        "provider": str(getattr(embedder, "provider", "unknown")),
        "model": str(getattr(embedder, "model", "unknown")),
        "dimensions": int(getattr(embedder, "dimensions", 0)),
    }


def create_embedder(kind: str | None = None) -> Embedder:
    selected = (kind or os.getenv("ENGRAM_EMBEDDER", "hash")).lower()
    if selected in {"hash", "lexical", "default"}:
        return HashEmbedding()
    if selected in {"semantic", "sentence-transformers", "sentence_transformers"}:
        return SentenceTransformerEmbedding()
    raise ValueError(f"unknown embedder: {selected}")
