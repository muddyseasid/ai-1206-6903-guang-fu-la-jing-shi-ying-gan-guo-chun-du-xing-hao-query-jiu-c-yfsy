"""Data contracts for dictionary edition publishing, rollback, and invalidation receipts."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class DictPublishRequest:
    """Request payload for publishing a new bubble & synonym dictionary edition."""

    expected_version: int
    version_tag: str
    effective_start_utc: str
    effective_end_utc: str
    bubble_rules: dict[str, dict[str, str]]
    synonym_edges: list[dict[str, Any]]
    actor: str = "process_engineer"
    note: str = ""
    supersede_active: bool = True


@dataclass(frozen=True)
class DictRollbackRequest:
    """Request payload for rolling back the active dictionary to a prior version."""

    expected_version: int
    target_version: int
    actor: str = "process_engineer"
    reason: str = "bubble_defect_rollback"


@dataclass(frozen=True)
class DictRolloutReceipt:
    """Confirmation receipt listing new version, config_hash, and invalidated modules."""

    action: str
    previous_version: int
    new_version: int
    version_tag: str
    config_hash: str
    effective_start_utc: str
    effective_end_utc: str
    propagated_modules: tuple[str, ...]
    module_epochs: dict[str, dict[str, Any]]
    status_code: str = "OK"
    warnings: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        """Serialize rollout receipt into JSON-friendly structure."""
        return {
            "action": self.action,
            "previous_version": self.previous_version,
            "new_version": self.new_version,
            "version_tag": self.version_tag,
            "config_hash": self.config_hash,
            "effective_start_utc": self.effective_start_utc,
            "effective_end_utc": self.effective_end_utc,
            "propagated_modules": list(self.propagated_modules),
            "module_epochs": self.module_epochs,
            "status_code": self.status_code,
            "warnings": list(self.warnings),
        }
