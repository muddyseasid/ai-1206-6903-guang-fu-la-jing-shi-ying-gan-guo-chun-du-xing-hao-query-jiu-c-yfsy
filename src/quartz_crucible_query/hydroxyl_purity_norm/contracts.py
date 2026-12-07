"""Contracts for crucible outer diameter conversion, hydroxyl ppm, and metallic impurity ceilings."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any


@dataclass(frozen=True)
class PurityGradeSpec:
    """Canonical purity grade with hydroxyl and trace metal upper bounds."""

    grade_code: str
    purity_rank: int
    max_hydroxyl_ppm: Decimal
    max_al_ppm: Decimal
    max_ca_ppm: Decimal
    max_fe_ppm: Decimal
    inner_layer_type: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize grade ceilings cleanly with string decimals."""
        return {
            "grade_code": self.grade_code,
            "purity_rank": self.purity_rank,
            "max_hydroxyl_ppm": str(self.max_hydroxyl_ppm),
            "max_al_ppm": str(self.max_al_ppm),
            "max_ca_ppm": str(self.max_ca_ppm),
            "max_fe_ppm": str(self.max_fe_ppm),
            "inner_layer_type": self.inner_layer_type,
        }


@dataclass(frozen=True)
class DiameterConflict:
    """Two diameter mentions whose converted values disagree beyond the snap tolerance."""

    first_raw_text: str
    first_unit: str
    first_value: str
    first_mm: str
    second_raw_text: str
    second_unit: str
    second_value: str
    second_mm: str
    delta_mm: str
    tolerance_mm: str
    first_orig_start: int
    first_orig_end: int
    second_orig_start: int
    second_orig_end: int

    def to_dict(self) -> dict[str, Any]:
        """Serialize both conflicting mentions with their original offsets and mm values."""
        return {
            "first": {
                "raw_text": self.first_raw_text,
                "unit": self.first_unit,
                "value": self.first_value,
                "converted_mm": self.first_mm,
                "orig_start": self.first_orig_start,
                "orig_end": self.first_orig_end,
            },
            "second": {
                "raw_text": self.second_raw_text,
                "unit": self.second_unit,
                "value": self.second_value,
                "converted_mm": self.second_mm,
                "orig_start": self.second_orig_start,
                "orig_end": self.second_orig_end,
            },
            "delta_mm": self.delta_mm,
            "tolerance_mm": self.tolerance_mm,
        }


@dataclass(frozen=True)
class NormalizedCrucibleSpec:
    """Normalized physical outer diameter and purity specification for downstream matching."""

    nominal_inch: int | None
    outer_diameter_mm: Decimal | None
    input_diameter_mm: Decimal | None
    snapped_delta_mm: Decimal | None
    target_grade: PurityGradeSpec
    requested_hydroxyl_ppm: Decimal | None
    status_code: str
    is_valid: bool
    spec_digest: str
    warnings: tuple[str, ...] = field(default_factory=tuple)
    diameter_conflicts: tuple[DiameterConflict, ...] = field(default_factory=tuple)
    converted_diameter_mentions: tuple[dict[str, Any], ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        """Serialize normalized physical spec into JSON-compatible dictionary."""
        return {
            "nominal_inch": self.nominal_inch,
            "outer_diameter_mm": str(self.outer_diameter_mm) if self.outer_diameter_mm is not None else None,
            "input_diameter_mm": str(self.input_diameter_mm) if self.input_diameter_mm is not None else None,
            "snapped_delta_mm": str(self.snapped_delta_mm) if self.snapped_delta_mm is not None else None,
            "target_grade": self.target_grade.to_dict(),
            "requested_hydroxyl_ppm": str(self.requested_hydroxyl_ppm) if self.requested_hydroxyl_ppm is not None else None,
            "status_code": self.status_code,
            "is_valid": self.is_valid,
            "spec_digest": self.spec_digest,
            "warnings": list(self.warnings),
            "diameter_conflicts": [conflict.to_dict() for conflict in self.diameter_conflicts],
            "converted_diameter_mentions": list(self.converted_diameter_mentions),
        }


@dataclass(frozen=True)
class ImpurityCheckResult:
    """Verification result comparing candidate lot assay against normalized spec ceilings."""

    compatible: bool
    reason_codes: tuple[str, ...]
    hydroxyl_margin_ppm: Decimal
    al_margin_ppm: Decimal
    ca_margin_ppm: Decimal
    fe_margin_ppm: Decimal

    def to_dict(self) -> dict[str, Any]:
        """Serialize lot assay comparison margins and flags."""
        return {
            "compatible": self.compatible,
            "reason_codes": list(self.reason_codes),
            "hydroxyl_margin_ppm": str(self.hydroxyl_margin_ppm),
            "al_margin_ppm": str(self.al_margin_ppm),
            "ca_margin_ppm": str(self.ca_margin_ppm),
            "fe_margin_ppm": str(self.fe_margin_ppm),
        }
