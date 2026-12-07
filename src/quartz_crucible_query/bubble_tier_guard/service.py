"""Micro-bubble tier evaluation and strict [start, end) UTC rollout window verification."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from quartz_crucible_query.bubble_tier_guard.contracts import (
    BubbleGuardVerdict,
    HalfOpenUtcWindow,
    WindowOverlapReport,
)
from quartz_crucible_query.wal_ledger import WalLedger

_BUBBLE_TIER_RANKS: dict[str, int] = {
    "B0_ULTRA_CLEAR": 4,
    "B1_LOW_BUBBLE": 3,
    "B2_STANDARD": 2,
    "B3_REJECT_HIGH_BUBBLE": 1,
}

_GRADE_RANKS: dict[str, int] = {
    "SYN-ULOH": 5,
    "SYN-LOH": 4,
    "SYN-STD": 3,
    "NAT-HP": 2,
    "NAT-STD": 1,
}

_SYNTHETIC_GRADES = frozenset({"SYN-ULOH", "SYN-LOH", "SYN-STD"})

_PROCESS_REQUIREMENTS: dict[str, dict[str, Any]] = {
    "TOPCON_N_TYPE": {"min_purity_rank": 4, "require_synthetic": True, "default_area": "0.15", "default_mm": "0.20", "default_tier": "B1_LOW_BUBBLE"},
    "HJT_HIGH_LIFE": {"min_purity_rank": 5, "require_synthetic": True, "default_area": "0.05", "default_mm": "0.10", "default_tier": "B0_ULTRA_CLEAR"},
    "PERC_STD": {"min_purity_rank": 2, "require_synthetic": False, "default_area": "0.40", "default_mm": "0.35", "default_tier": "B2_STANDARD"},
    "RECHARGE_CZ": {"min_purity_rank": 4, "require_synthetic": True, "default_area": "0.12", "default_mm": "0.18", "default_tier": "B1_LOW_BUBBLE"},
}


def parse_utc_timestamp(raw_ts: str) -> datetime:
    """Parse timezone-aware ISO-8601 timestamp and normalize to UTC; reject naive strings."""
    if not isinstance(raw_ts, str) or not raw_ts.strip():
        raise ValueError("Timestamp string must be non-empty.")
    normalized = raw_ts.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    dt = datetime.fromisoformat(normalized)
    if dt.tzinfo is None:
        raise ValueError(f"Timezone offset is required for UTC window validation: {raw_ts!r}")
    return dt.astimezone(timezone.utc)


class BubbleTierGuardService:
    """Enforce micro-bubble limits, inner-layer anti-downgrade rules, and half-open UTC windows."""

    def __init__(self, ledger: WalLedger | None = None) -> None:
        self.ledger = ledger
        self._active_config_hash = ""
        self._active_dict_version = 0
        self._cached_policy_key: str = ""
        self.invalidation_events: list[tuple[str, int]] = []
        if self.ledger is not None:
            snap = self.ledger.get_active_snapshot()
            self._active_config_hash = snap.config_hash
            self._active_dict_version = snap.version_id
            self._cached_policy_key = snap.config_hash

    @property
    def active_config_hash(self) -> str:
        """Return currently bound configuration hash."""
        return self._active_config_hash

    def invalidate_for_config(self, new_config_hash: str, dict_version: int) -> None:
        """Reset cached policy key on dictionary rollout or rollback."""
        self._cached_policy_key = ""
        self._active_config_hash = new_config_hash
        self._active_dict_version = dict_version
        self.invalidation_events.append((new_config_hash, dict_version))
        if self.ledger is not None:
            self.ledger.record_module_epoch("bubble_tier_guard", new_config_hash, dict_version)

    def build_window(self, window_id: str, start_utc: str, end_utc: str) -> HalfOpenUtcWindow:
        """Construct validated [start_utc, end_utc) half-open interval."""
        start_dt = parse_utc_timestamp(start_utc)
        end_dt = parse_utc_timestamp(end_utc)
        if start_dt >= end_dt:
            raise ValueError(f"Invalid half-open window [{start_utc}, {end_utc}): start must be < end.")
        return HalfOpenUtcWindow(window_id=window_id, start_utc=start_dt, end_utc=end_dt)

    def validate_non_overlapping_windows(
        self,
        candidate_window: HalfOpenUtcWindow,
        existing_windows: list[HalfOpenUtcWindow],
    ) -> WindowOverlapReport:
        """Verify candidate [start, end) does not overlap any existing active window."""
        conflicts: list[tuple[str, str]] = []
        for existing in existing_windows:
            if candidate_window.overlaps(existing):
                conflicts.append((candidate_window.window_id, existing.window_id))
        if conflicts:
            return WindowOverlapReport(
                valid=False,
                conflicting_pairs=tuple(conflicts),
                reason_code="BLOCK_WINDOW_OVERLAP",
                message=f"Window {candidate_window.window_id} overlaps with {[c[1] for c in conflicts]}.",
            )
        return WindowOverlapReport(
            valid=True,
            conflicting_pairs=(),
            reason_code="OK_WINDOW_DISJOINT",
            message=f"Window {candidate_window.window_id} is strictly disjoint under [start, end) semantics.",
        )

    def check_sku_guard(
        self,
        furnace_line: str,
        process_type: str,
        candidate_sku: dict[str, Any],
        requested_inch: int | None,
        requested_min_purity_rank: int,
        at_utc: str,
        override_bubble_rules: dict[str, dict[str, str]] | None = None,
        override_window: tuple[str, str] | None = None,
    ) -> BubbleGuardVerdict:
        """Evaluate whether a candidate SKU satisfies furnace micro-bubble and purity rules at at_utc."""
        instant_utc = parse_utc_timestamp(at_utc)
        if self.ledger is not None:
            snap = self.ledger.get_active_snapshot()
            if snap.config_hash != self._active_config_hash:
                self._active_config_hash = snap.config_hash
                self._active_dict_version = snap.version_id
            config_hash = snap.config_hash
            dict_version = snap.version_id
            bubble_rules = override_bubble_rules if override_bubble_rules is not None else snap.bubble_rules
            win_start, win_end = override_window or (snap.effective_start_utc, snap.effective_end_utc)
        else:
            config_hash = self._active_config_hash or "local-static"
            dict_version = self._active_dict_version or 1
            bubble_rules = override_bubble_rules or {}
            win_start, win_end = override_window or ("2026-01-01T00:00:00Z", "2026-12-31T23:59:59Z")

        self._cached_policy_key = config_hash
        active_window = self.build_window(f"dict-v{dict_version}", win_start, win_end)

        proc_defaults = _PROCESS_REQUIREMENTS.get(process_type, _PROCESS_REQUIREMENTS["TOPCON_N_TYPE"])
        proc_rule = bubble_rules.get(process_type, {})
        max_allowed_area = Decimal(str(proc_rule.get("max_area_ratio_pct", proc_defaults["default_area"])))
        max_allowed_mm = Decimal(str(proc_rule.get("max_bubble_diameter_mm", proc_defaults["default_mm"])))
        min_tier_name = str(proc_rule.get("min_tier", proc_defaults["default_tier"]))
        min_tier_rank = _BUBBLE_TIER_RANKS.get(min_tier_name, 3)

        sku_id = str(candidate_sku.get("sku_id", "UNKNOWN-SKU"))
        sku_inch = int(candidate_sku.get("nominal_inch", 0))
        sku_grade = str(candidate_sku.get("grade_code", "NAT-STD"))
        sku_purity_rank = _GRADE_RANKS.get(sku_grade, 1)
        sku_bubble_tier = str(candidate_sku.get("bubble_tier", "B3_REJECT_HIGH_BUBBLE"))
        sku_tier_rank = _BUBBLE_TIER_RANKS.get(sku_bubble_tier, 1)
        sku_area = Decimal(str(candidate_sku.get("bubble_area_pct", "1.00")))
        sku_mm = Decimal(str(candidate_sku.get("max_bubble_mm", "0.99")))

        reasons: list[str] = []
        warnings: list[str] = []

        if not active_window.contains(instant_utc):
            reasons.append("BLOCK_OUTSIDE_WINDOW")

        if requested_inch is not None and sku_inch < requested_inch:
            reasons.append("BLOCK_DIAMETER_DOWNGRADE")

        effective_min_purity = max(requested_min_purity_rank, int(proc_defaults["min_purity_rank"]))
        if sku_purity_rank < effective_min_purity:
            reasons.append("BLOCK_PURITY_DOWNGRADE")

        if proc_defaults["require_synthetic"] and sku_grade not in _SYNTHETIC_GRADES:
            reasons.append("BLOCK_SYNTHETIC_REQUIRED")

        if sku_tier_rank < min_tier_rank or sku_area > max_allowed_area or sku_mm > max_allowed_mm:
            reasons.append("BLOCK_BUBBLE_EXCEEDED")

        allowed = len(reasons) == 0
        if allowed:
            decision = "ALLOW"
            final_reasons = ("OK_MATCHED",)
        else:
            decision = reasons[0]
            final_reasons = tuple(reasons)
            warnings.append(f"Intercepted {sku_id} on {furnace_line} ({process_type}): {', '.join(reasons)}")

        return BubbleGuardVerdict(
            allowed=allowed,
            decision=decision,
            reason_codes=final_reasons,
            furnace_line=furnace_line,
            process_type=process_type,
            candidate_sku=sku_id,
            config_hash=config_hash,
            dict_version=dict_version,
            evaluated_at_utc=instant_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
            bubble_area_pct=sku_area,
            max_allowed_area_pct=max_allowed_area,
            max_bubble_mm=sku_mm,
            max_allowed_bubble_mm=max_allowed_mm,
            warnings=tuple(warnings),
        )
