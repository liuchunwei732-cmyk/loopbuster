"""Pluggable similarity backends.

``DefaultSimilarityBackend`` delegates to :func:`loopbuster.similarity.args_similarity`
so the engine and the backend cannot drift apart.

``EmbeddingSimilarityBackend`` is optional and requires ``sentence-transformers``.
Strategies keep using the default lexical scorer unless a backend is passed
into ``LoopBuster(similarity_backend=...)``.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from loopbuster.similarity import args_similarity, normalize_value


class SimilarityBackend(ABC):
    """Similarity backend. Implementations must provide ``similarity()``."""

    @abstractmethod
    def similarity(self, a: Any, b: Any, max_string_len: int = 2000) -> float:
        """Return similarity of ``a`` and ``b`` in ``[0.0, 1.0]``."""

    @property
    @abstractmethod
    def name(self) -> str:
        """Short backend name."""

    def normalize(self, value: Any, max_string_len: int = 2000, _depth: int = 0) -> Any:
        """Normalize a value the same way the default scorer does."""
        return normalize_value(value, max_string_len, _depth)


class DefaultSimilarityBackend(SimilarityBackend):
    """Zero-dependency backend: Jaccard + normalized edit distance + structure."""

    @property
    def name(self) -> str:
        return "default"

    def similarity(self, a: Any, b: Any, max_string_len: int = 2000) -> float:
        return args_similarity(a, b, max_string_len)


class EmbeddingSimilarityBackend(SimilarityBackend):
    """Sentence-Transformers cosine similarity.

    Args:
        model_name: Sentence-Transformer model name. Defaults to
            ``all-MiniLM-L6-v2``.

    Raises:
        ImportError: If ``sentence-transformers`` is not installed.
    """

    def __init__(self, model_name: str = "all-MiniLM-L6-v2") -> None:
        try:
            from sentence_transformers import SentenceTransformer
        except ImportError as exc:
            raise ImportError(
                "EmbeddingSimilarityBackend requires sentence-transformers. "
                "Install it with: pip install sentence-transformers"
            ) from exc
        self._model = SentenceTransformer(model_name)
        self._model_name = model_name

    @property
    def name(self) -> str:
        return f"embedding({self._model_name})"

    def similarity(self, a: Any, b: Any, max_string_len: int = 2000) -> float:
        from numpy import dot
        from numpy.linalg import norm

        text_a = self._to_text(a, max_string_len)
        text_b = self._to_text(b, max_string_len)
        emb_a = self._model.encode(text_a, normalize_embeddings=True)
        emb_b = self._model.encode(text_b, normalize_embeddings=True)
        cos_sim = float(dot(emb_a, emb_b) / (norm(emb_a) * norm(emb_b) + 1e-10))
        return max(0.0, min(1.0, cos_sim))

    @staticmethod
    def _to_text(value: Any, max_string_len: int = 2000) -> str:
        if isinstance(value, str):
            return value[:max_string_len]
        if isinstance(value, dict):
            parts = [f"{key}: {value[key]}" for key in sorted(value.keys())]
            return " ".join(parts)[:max_string_len]
        return str(value)[:max_string_len]


BACKENDS: dict[str, type[SimilarityBackend]] = {
    "default": DefaultSimilarityBackend,
    "embedding": EmbeddingSimilarityBackend,
}


def get_backend(name: str = "default", **kwargs: Any) -> SimilarityBackend:
    """Construct a registered backend by name."""
    cls = BACKENDS.get(name)
    if cls is None:
        raise ValueError(f"Unknown backend: {name}. Available: {list(BACKENDS.keys())}")
    return cls(**kwargs)
