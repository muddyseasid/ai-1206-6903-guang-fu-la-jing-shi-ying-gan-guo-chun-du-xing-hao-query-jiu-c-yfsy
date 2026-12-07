"""Contracts for quartz synonym graph cycle elimination and constrained rewrite search."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class SynonymEdge:
    """Directed synonym transition edge carrying grade and optional nominal diameter bounds."""

    src: str
    dst: str
    weight: float
    src_grade: str = "SYN-STD"
    dst_grade: str = "SYN-STD"
    src_inch: int | None = None
    dst_inch: int | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize edge metadata."""
        return {
            "src": self.src,
            "dst": self.dst,
            "weight": self.weight,
            "src_grade": self.src_grade,
            "dst_grade": self.dst_grade,
            "src_inch": self.src_inch,
            "dst_inch": self.dst_inch,
        }


@dataclass(frozen=True)
class CondensedDagResult:
    """Result of Tarjan SCC analysis and DAG condensation."""

    is_acyclic_input: bool
    detected_cycles: tuple[tuple[str, ...], ...]
    scc_representatives: dict[str, str]
    dag_edges: tuple[SynonymEdge, ...]

    def to_dict(self) -> dict[str, Any]:
        """Serialize condensation diagnostics."""
        return {
            "is_acyclic_input": self.is_acyclic_input,
            "detected_cycles": [list(c) for c in self.detected_cycles],
            "scc_representatives": dict(self.scc_representatives),
            "dag_edge_count": len(self.dag_edges),
        }


@dataclass(frozen=True)
class RewriteCandidatePath:
    """Single beam-search rewrite trajectory with raw and length-normalized scores."""

    nodes: tuple[str, ...]
    terminal_node: str
    terminal_grade: str
    raw_score: float
    normalized_score: float
    hop_count: int

    def to_dict(self) -> dict[str, Any]:
        """Serialize beam rewrite trajectory."""
        return {
            "nodes": list(self.nodes),
            "terminal_node": self.terminal_node,
            "terminal_grade": self.terminal_grade,
            "raw_score": round(self.raw_score, 6),
            "normalized_score": round(self.normalized_score, 6),
            "hop_count": self.hop_count,
        }


@dataclass(frozen=True)
class RewriteGraphReport:
    """Complete rewrite graph output including cycle diagnostics, beam paths, and pruned downgrades."""

    config_hash: str
    dict_version: int
    cache_hit: bool
    detected_cycles: tuple[tuple[str, ...], ...]
    candidates: tuple[RewriteCandidatePath, ...]
    pruned_downgrades: tuple[dict[str, Any], ...]
    canonical_grades: tuple[str, ...]
    status_code: str = "OK"
    warnings: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        """Serialize rewrite graph report for CLI/API responses and audit ledger."""
        return {
            "config_hash": self.config_hash,
            "dict_version": self.dict_version,
            "cache_hit": self.cache_hit,
            "detected_cycles": [list(c) for c in self.detected_cycles],
            "candidates": [c.to_dict() for c in self.candidates],
            "pruned_downgrades": list(self.pruned_downgrades),
            "canonical_grades": list(self.canonical_grades),
            "status_code": self.status_code,
            "warnings": list(self.warnings),
        }
