"""Contracts for offline query rewrite and interception safety evaluation."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class EvalQueryCase:
    """Single offline evaluation record with rewrite predictions and interception labels."""

    query_id: str
    predicted_ids: tuple[str, ...]
    relevant_ids: tuple[str, ...]
    predicted_blocked: bool = False
    actual_should_block: bool = False
    predicted_ood: bool = False
    actual_ood: bool = False

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> EvalQueryCase:
        """Construct EvalQueryCase from JSON dictionary."""
        return cls(
            query_id=str(raw["query_id"]),
            predicted_ids=tuple(str(x) for x in raw.get("predicted_ids", [])),
            relevant_ids=tuple(str(x) for x in raw.get("relevant_ids", [])),
            predicted_blocked=bool(raw.get("predicted_blocked", False)),
            actual_should_block=bool(raw.get("actual_should_block", False)),
            predicted_ood=bool(raw.get("predicted_ood", False)),
            actual_ood=bool(raw.get("actual_ood", False)),
        )


@dataclass(frozen=True)
class PerQueryEvalResult:
    """Per-query ranking metric outcome with explicit empty-relevant flag."""

    query_id: str
    hit_at_k: float
    reciprocal_rank: float
    ndcg_at_k: float
    has_relevant: bool
    status_code: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize per-query metric record."""
        return {
            "query_id": self.query_id,
            "hit_at_k": round(self.hit_at_k, 6),
            "reciprocal_rank": round(self.reciprocal_rank, 6),
            "ndcg_at_k": round(self.ndcg_at_k, 6),
            "has_relevant": self.has_relevant,
            "status_code": self.status_code,
        }


@dataclass(frozen=True)
class EvalSliceMetrics:
    """Aggregated offline evaluation metrics safe against empty relevant sets and zero denominators."""

    k: int
    total_queries: int
    valid_query_count: int
    empty_relevant_count: int
    hit_at_k: float
    mrr: float
    ndcg_at_k: float
    interception_precision: float
    interception_recall: float
    interception_f1: float
    ood_precision: float
    ood_recall: float
    status_code: str
    reason_flags: tuple[str, ...] = field(default_factory=tuple)
    per_query: tuple[PerQueryEvalResult, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        """Serialize slice evaluation report."""
        return {
            "k": self.k,
            "total_queries": self.total_queries,
            "valid_query_count": self.valid_query_count,
            "empty_relevant_count": self.empty_relevant_count,
            "hit_at_k": round(self.hit_at_k, 6),
            "mrr": round(self.mrr, 6),
            "ndcg_at_k": round(self.ndcg_at_k, 6),
            "interception_precision": round(self.interception_precision, 6),
            "interception_recall": round(self.interception_recall, 6),
            "interception_f1": round(self.interception_f1, 6),
            "ood_precision": round(self.ood_precision, 6),
            "ood_recall": round(self.ood_recall, 6),
            "status_code": self.status_code,
            "reason_flags": list(self.reason_flags),
            "per_query": [q.to_dict() for q in self.per_query],
        }
