"""Data contracts for tamper-evident rewrite and bubble interception audit receipts."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class TraceReceipt:
    """Single hash-chained audit receipt persisted to SQLite WAL."""

    seq_id: int
    trace_id: str
    config_hash: str
    dict_version: int
    raw_query: str
    canonical_spec: str
    decision: str
    block_reason: str
    prev_hash: str
    record_hash: str
    created_at_utc: str
    stale_against_active: bool = False

    def to_dict(self) -> dict[str, Any]:
        """Serialize receipt fields into JSON dictionary."""
        return {
            "seq_id": self.seq_id,
            "trace_id": self.trace_id,
            "config_hash": self.config_hash,
            "dict_version": self.dict_version,
            "raw_query": self.raw_query,
            "canonical_spec": self.canonical_spec,
            "decision": self.decision,
            "block_reason": self.block_reason,
            "prev_hash": self.prev_hash,
            "record_hash": self.record_hash,
            "created_at_utc": self.created_at_utc,
            "stale_against_active": self.stale_against_active,
        }


@dataclass(frozen=True)
class TraceIntegrityReport:
    """Verification result across the entire SHA-256 linked audit chain."""

    valid: bool
    total_records: int
    active_config_hash: str
    active_dict_version: int
    stale_record_count: int
    broken_seq_ids: tuple[int, ...] = field(default_factory=tuple)
    reason_code: str = "OK_CHAIN_INTACT"

    def to_dict(self) -> dict[str, Any]:
        """Serialize integrity audit summary."""
        return {
            "valid": self.valid,
            "total_records": self.total_records,
            "active_config_hash": self.active_config_hash,
            "active_dict_version": self.active_dict_version,
            "stale_record_count": self.stale_record_count,
            "broken_seq_ids": list(self.broken_seq_ids),
            "reason_code": self.reason_code,
        }
