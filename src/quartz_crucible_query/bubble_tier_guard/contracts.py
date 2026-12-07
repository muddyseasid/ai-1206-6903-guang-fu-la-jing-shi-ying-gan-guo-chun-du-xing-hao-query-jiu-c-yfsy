"""Contracts for micro-bubble interception orders and half-open UTC furnace rollout windows."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any


@dataclass(frozen=True)
class HalfOpenUtcWindow:
    """Half-open UTC time interval [start_utc, end_utc) for dictionary activation."""

    window_id: str
    start_utc: datetime
    end_utc: datetime

    def contains(self, instant_utc: datetime) -> bool:
        """Return True iff start_utc <= instant_utc < end_utc."""
        return self.start_utc <= instant_utc < self.end_utc

    def overlaps(self, other: HalfOpenUtcWindow) -> bool:
        """Return True iff two half-open intervals share any non-empty intersection."""
        return self.start_utc < other.end_utc and other.start_utc < self.end_utc

    def to_dict(self) -> dict[str, str]:
        """Serialize interval with Z-suffixed UTC timestamps."""
        return {
            "window_id": self.window_id,
            "start_utc": self.start_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "end_utc": self.end_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        }


@dataclass(frozen=True)
class WindowOverlapReport:
    """Validation result when checking candidate rollout windows against existing ones."""

    valid: bool
    conflicting_pairs: tuple[tuple[str, str], ...]
    reason_code: str
    message: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize overlap diagnostic report."""
        return {
            "valid": self.valid,
            "conflicting_pairs": [list(p) for p in self.conflicting_pairs],
            "reason_code": self.reason_code,
            "message": self.message,
        }


@dataclass(frozen=True)
class BubbleGuardVerdict:
    """Interception order deciding whether a candidate crucible SKU is safe for a CZ pull line."""

    allowed: bool
    decision: str
    reason_codes: tuple[str, ...]
    furnace_line: str
    process_type: str
    candidate_sku: str
    config_hash: str
    dict_version: int
    evaluated_at_utc: str
    bubble_area_pct: Decimal
    max_allowed_area_pct: Decimal
    max_bubble_mm: Decimal
    max_allowed_bubble_mm: Decimal
    warnings: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        """Serialize bubble guard verdict into JSON-ready interception receipt."""
        return {
            "allowed": self.allowed,
            "decision": self.decision,
            "reason_codes": list(self.reason_codes),
            "furnace_line": self.furnace_line,
            "process_type": self.process_type,
            "candidate_sku": self.candidate_sku,
            "config_hash": self.config_hash,
            "dict_version": self.dict_version,
            "evaluated_at_utc": self.evaluated_at_utc,
            "bubble_area_pct": str(self.bubble_area_pct),
            "max_allowed_area_pct": str(self.max_allowed_area_pct),
            "max_bubble_mm": str(self.max_bubble_mm),
            "max_allowed_bubble_mm": str(self.max_allowed_bubble_mm),
            "warnings": list(self.warnings),
        }
