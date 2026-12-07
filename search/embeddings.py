"""Pluggable local embedders: zero-dependency hashed n-gram default + optional ONNX."""
from __future__ import annotations

import hashlib
import math
import re
from typing import Protocol, Sequence


class Embedder(Protocol):
    model_name: str
    dim: int

    def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


class HashedNgramEmbedder:
    """Deterministic local embedder using word + char 3-gram feature hashing (zero deps)."""

    def __init__(self, dim: int = 256) -> None:
        self.dim = dim
        self.model_name = f"hashed-ngram-{dim}"

    def _featurize(self, text: str) -> list[str]:
        tokens = re.findall(r"[a-z0-9_]+", text.lower())
        feats = list(tokens)
        for tok in tokens:
            if len(tok) >= 3:
                padded = f"^{tok}$"
                for i in range(len(padded) - 2):
                    feats.append(f"c:{padded[i:i+3]}")
        return feats

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for text in texts:
            vec = [0.0] * self.dim
            for feat in self._featurize(text):
                digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
                h = int.from_bytes(digest, "little")
                idx = h % self.dim
                sign = 1.0 if ((h >> 32) & 1) == 0 else -1.0
                vec[idx] += sign
            norm = math.sqrt(sum(v * v for v in vec))
            if norm > 0.0:
                vec = [v / norm for v in vec]
            out.append(vec)
        return out


class OnnxEmbedder:
    """Optional ONNX local embedder via fastembed (e.g. BAAI/bge-small-en-v1.5)."""

    def __init__(self, model_name: str = "BAAI/bge-small-en-v1.5") -> None:
        try:
            from fastembed import TextEmbedding  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError(
                "fastembed is not installed; install with `pip install 'memorymesh[search]'`"
            ) from exc
        self._model = TextEmbedding(model_name=model_name)
        self.model_name = model_name
        probe = list(self._model.embed(["probe"]))[0]
        self.dim = len(probe)

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        return [[float(x) for x in v] for v in self._model.embed(list(texts))]


_CACHED_ONNX: dict[str, Embedder] = {}
_CACHED_HASHED: Embedder | None = None
_ONNX_FAILED: set[str] = set()


def default_embedder(prefer_onnx: bool = True, model_name: str = "BAAI/bge-small-en-v1.5") -> Embedder:
    """Return cached OnnxEmbedder (BAAI/bge-small-en-v1.5) when fastembed is available, else HashedNgramEmbedder.

    Set `MEMORYMESH_EMBEDDER=hashed` to force zero-dependency hashed n-grams.
    """
    import os

    global _CACHED_HASHED
    mode = os.environ.get("MEMORYMESH_EMBEDDER", "auto").strip().lower()
    if prefer_onnx and mode != "hashed" and model_name not in _ONNX_FAILED:
        if model_name in _CACHED_ONNX:
            return _CACHED_ONNX[model_name]
        try:
            emb = OnnxEmbedder(model_name=model_name)
            _CACHED_ONNX[model_name] = emb
            return emb
        except Exception:
            _ONNX_FAILED.add(model_name)
    if _CACHED_HASHED is None:
        _CACHED_HASHED = HashedNgramEmbedder()
    return _CACHED_HASHED
