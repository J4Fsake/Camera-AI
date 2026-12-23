"""Immutable known-face gallery: one matrix of embeddings, matched with a single mat-vec product.

A gallery is never mutated. Updating it means building a new ``FaceGallery`` and assigning it
(``recorder.gallery = new``), which is atomic in Python: a matcher that already holds the old object
keeps using it consistently, the next lookup sees the new one, and no model is reloaded.

Brute force (``K x D`` float32 mat-vec) is fine for the expected size (tens of people, a few photos
each: K < 1000 is well under 1 ms). See ``docs/adr/0001-face-gallery-no-faiss.md`` for why there is no FAISS index.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Mapping, Optional, Sequence

import numpy as np

logger = logging.getLogger(__name__)


STRATEGIES = ("max", "mean", "top2")


@dataclass(frozen=True, slots=True)
class FaceMatch:
    name: str
    score: float


class FaceGallery:
    """``names`` (P people), ``matrix`` (K x D, L2-normalized rows), ``labels`` (K,) index into names.

    Rows are ordered person by person, in the insertion order of the source mapping, so ties resolve
    exactly like the old nested for loop (first maximum wins).
    """

    __slots__ = ("names", "matrix", "labels", "centroids")

    def __init__(self, names: Sequence[str], matrix: np.ndarray, labels: np.ndarray):
        matrix = np.ascontiguousarray(matrix, dtype=np.float32)
        labels = np.asarray(labels, dtype=np.int64)
        if matrix.ndim != 2 or labels.shape != (matrix.shape[0],):
            raise ValueError("matrix must be K x D and labels must have K entries")
        matrix.setflags(write=False)
        labels.setflags(write=False)
        object.__setattr__(self, "names", tuple(names))
        object.__setattr__(self, "matrix", matrix)
        object.__setattr__(self, "labels", labels)
        object.__setattr__(self, "centroids", self._centroids(matrix, labels, len(names)))

    @staticmethod
    def _centroids(matrix: np.ndarray, labels: np.ndarray, people: int) -> np.ndarray:
        """Normalized mean embedding of each person, ``(P, D)`` (the ``mean`` strategy)."""
        sums = np.zeros((people, matrix.shape[1]), dtype=np.float32)
        np.add.at(sums, labels, matrix)
        norms = np.linalg.norm(sums, axis=1, keepdims=True)
        sums = sums / np.where(norms == 0.0, 1.0, norms)
        sums.setflags(write=False)
        return sums

    def __setattr__(self, key, value):
        raise AttributeError("FaceGallery is immutable; build a new one and swap it in")

    # ---------------------------------------------------------------- build
    @classmethod
    def empty(cls, dim: int = 512) -> "FaceGallery":
        return cls((), np.zeros((0, dim), np.float32), np.zeros((0,), np.int64))

    @classmethod
    def from_mapping(cls, embeddings: Mapping[str, Sequence[np.ndarray]]) -> "FaceGallery":
        """Build from ``{person: [emb, ...]}`` (the on-disk layout). Rows are re-normalized; rows with
        a different dimension than the first one, or with zero norm, are skipped with a warning."""
        names: list[str] = []
        rows: list[np.ndarray] = []
        labels: list[int] = []
        dim: Optional[int] = None
        for name, embs in embeddings.items():
            person_rows = []
            for emb in embs:
                v = np.asarray(emb, dtype=np.float32).reshape(-1)
                if dim is None:
                    dim = v.shape[0]
                norm = float(np.linalg.norm(v))
                if v.shape[0] != dim or norm == 0.0 or not np.isfinite(norm):
                    logger.warning("Skipping invalid face embedding for %r (dim %d, norm %.3f)",
                                   name, v.shape[0], norm)
                    continue
                person_rows.append(v / norm)
            if not person_rows:
                continue
            idx = len(names)
            names.append(name)
            rows.extend(person_rows)
            labels.extend([idx] * len(person_rows))
        if not rows:
            return cls.empty(dim or 512)
        return cls(names, np.stack(rows), np.asarray(labels, np.int64))

    def to_mapping(self) -> dict[str, list[np.ndarray]]:
        out: dict[str, list[np.ndarray]] = {name: [] for name in self.names}
        for row, label in zip(self.matrix, self.labels):
            out[self.names[label]].append(row)
        return out

    def replace_person(self, name: str, embeddings: Sequence[np.ndarray]) -> "FaceGallery":
        """New gallery where ``name`` has exactly ``embeddings`` (empty = person removed)."""
        mapping = self.to_mapping()
        if embeddings:
            mapping[name] = list(embeddings)
        else:
            mapping.pop(name, None)
        return FaceGallery.from_mapping(mapping)

    # ---------------------------------------------------------------- query
    @property
    def size(self) -> int:
        """Number of embeddings (K)."""
        return int(self.matrix.shape[0])

    @property
    def dim(self) -> int:
        return int(self.matrix.shape[1])

    def __len__(self) -> int:
        """Number of people."""
        return len(self.names)

    @property
    def is_empty(self) -> bool:
        return self.size == 0

    def person_scores(self, query: np.ndarray, strategy: str = "max") -> np.ndarray:
        """Score of each person for ``query`` (L2-normalized, shape (D,) or (1, D)), shape ``(P,)``.

        ``max``  - best cosine over the person's embeddings;
        ``mean`` - cosine to the person's normalized mean embedding;
        ``top2`` - mean of the person's two best cosines (the only one when they have a single photo).
        ``tools/bench/face_eval.py`` compares them; the server default is ``settings.face_gallery_strategy``.
        """
        q = np.asarray(query, dtype=np.float32).reshape(-1)
        if q.shape[0] != self.dim:
            raise ValueError(f"query has dimension {q.shape[0]}, gallery has {self.dim}")
        if strategy == "mean":
            return self.centroids @ q
        scores = self.matrix @ q
        best = np.full(len(self.names), -np.inf, dtype=np.float32)
        np.maximum.at(best, self.labels, scores)
        if strategy == "max":
            return best
        if strategy == "top2":
            masked = np.where(self.labels[:, None] == np.arange(len(self.names))[None, :], scores[:, None], -np.inf)
            masked[np.argmax(masked, axis=0), np.arange(len(self.names))] = -np.inf  # drop each person's best
            second = masked.max(axis=0)
            return np.where(np.isfinite(second), (best + second) / 2.0, best).astype(np.float32)
        raise ValueError(f"unknown gallery strategy {strategy!r} (expected one of {STRATEGIES})")

    def match(self, query: np.ndarray, strategy: str = "max") -> Optional[FaceMatch]:
        """Best person and score (no threshold applied), or None for an empty gallery."""
        if self.is_empty:
            return None
        if strategy != "max":
            scores = self.person_scores(query, strategy)
            p = int(np.argmax(scores))
            return FaceMatch(self.names[p], float(scores[p]))
        q = np.asarray(query, dtype=np.float32).reshape(-1)
        if q.shape[0] != self.dim:
            raise ValueError(f"query has dimension {q.shape[0]}, gallery has {self.dim}")
        scores = self.matrix @ q
        i = int(np.argmax(scores))  # first maximum, like the old `score > best_score` loop
        return FaceMatch(self.names[int(self.labels[i])], float(scores[i]))
