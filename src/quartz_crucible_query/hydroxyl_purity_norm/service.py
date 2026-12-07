"""Physical unit conversion and purity grade normalization service."""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any

from quartz_crucible_query.hydroxyl_purity_norm.contracts import (
    DiameterConflict,
    ImpurityCheckResult,
    NormalizedCrucibleSpec,
    PurityGradeSpec,
)

_DEFAULT_INCH_TO_MM = Decimal("25.4")
_DEFAULT_SUPPORTED_INCHES = (28, 30, 32, 34, 36)
_DEFAULT_TOLERANCE_MM = Decimal("8.0")

_DEFAULT_GRADES: dict[str, dict[str, Any]] = {
    "SYN-ULOH": {
        "purity_rank": 5,
        "max_hydroxyl_ppm": "5.0",
        "max_al_ppm": "8.0",
        "max_ca_ppm": "0.4",
        "max_fe_ppm": "0.15",
        "inner_layer_type": "SYNTHETIC_FUSED",
    },
    "SYN-LOH": {
        "purity_rank": 4,
        "max_hydroxyl_ppm": "15.0",
        "max_al_ppm": "12.0",
        "max_ca_ppm": "0.8",
        "max_fe_ppm": "0.25",
        "inner_layer_type": "SYNTHETIC_FUSED",
    },
    "SYN-STD": {
        "purity_rank": 3,
        "max_hydroxyl_ppm": "30.0",
        "max_al_ppm": "18.0",
        "max_ca_ppm": "1.2",
        "max_fe_ppm": "0.40",
        "inner_layer_type": "SYNTHETIC_FUSED",
    },
    "NAT-HP": {
        "purity_rank": 2,
        "max_hydroxyl_ppm": "65.0",
        "max_al_ppm": "25.0",
        "max_ca_ppm": "2.0",
        "max_fe_ppm": "0.70",
        "inner_layer_type": "HIGH_PURE_NATURAL",
    },
    "NAT-STD": {
        "purity_rank": 1,
        "max_hydroxyl_ppm": "120.0",
        "max_al_ppm": "40.0",
        "max_ca_ppm": "4.0",
        "max_fe_ppm": "1.20",
        "inner_layer_type": "STANDARD_NATURAL",
    },
}

_HINT_TO_GRADE = {
    "SYN-ULOH": "SYN-ULOH",
    "免羟基": "SYN-ULOH",
    "免羟基砂": "SYN-ULOH",
    "超低羟基": "SYN-ULOH",
    "双层合成": "SYN-ULOH",
    "真空无泡": "SYN-ULOH",
    "N型长晶专用": "SYN-ULOH",
    "HJT_HIGH_LIFE": "SYN-ULOH",
    "SYN-LOH": "SYN-LOH",
    "低羟": "SYN-LOH",
    "合成低羟基": "SYN-LOH",
    "低羟合成": "SYN-LOH",
    "合成内层": "SYN-LOH",
    "高纯内层": "SYN-LOH",
    "电弧少泡": "SYN-LOH",
    "TOPCON_N_TYPE": "SYN-LOH",
    "SYN-STD": "SYN-STD",
    "合成标准": "SYN-STD",
    "NAT-HP": "NAT-HP",
    "东海高纯砂": "NAT-HP",
    "高纯天然砂": "NAT-HP",
    "NAT-STD": "NAT-STD",
    "普通天然砂": "NAT-STD",
}


class HydroxylPurityNormService:
    """Normalize crucible nominal outer diameters (28-36 in) and inner hydroxyl/impurity specs."""

    def __init__(self, policy_path: str | Path | None = None) -> None:
        self.inch_to_mm = _DEFAULT_INCH_TO_MM
        self.supported_inches = _DEFAULT_SUPPORTED_INCHES
        self.tolerance_mm = _DEFAULT_TOLERANCE_MM
        raw_grades = _DEFAULT_GRADES
        if policy_path is not None and Path(policy_path).is_file():
            with Path(policy_path).open("r", encoding="utf-8") as handle:
                policy = json.load(handle)
            self.inch_to_mm = Decimal(str(policy.get("inch_to_mm", "25.4")))
            self.supported_inches = tuple(int(x) for x in policy.get("supported_inches", _DEFAULT_SUPPORTED_INCHES))
            self.tolerance_mm = Decimal(str(policy.get("diameter_snap_tolerance_mm", "8.0")))
            raw_grades = policy.get("purity_grades", _DEFAULT_GRADES)

        self.grades: dict[str, PurityGradeSpec] = {
            code: PurityGradeSpec(
                grade_code=code,
                purity_rank=int(cfg["purity_rank"]),
                max_hydroxyl_ppm=Decimal(str(cfg["max_hydroxyl_ppm"])),
                max_al_ppm=Decimal(str(cfg["max_al_ppm"])),
                max_ca_ppm=Decimal(str(cfg["max_ca_ppm"])),
                max_fe_ppm=Decimal(str(cfg["max_fe_ppm"])),
                inner_layer_type=str(cfg["inner_layer_type"]),
            )
            for code, cfg in raw_grades.items()
        }

    def get_grade(self, grade_code: str) -> PurityGradeSpec:
        """Return PurityGradeSpec for canonical grade code."""
        if grade_code not in self.grades:
            raise ValueError(f"Unknown purity grade code: {grade_code}")
        return self.grades[grade_code]

    def convert_diameter(
        self,
        diameter_value: str | float | Decimal | None,
        unit: str | None,
    ) -> tuple[int | None, Decimal | None, Decimal | None, Decimal | None, str, list[str]]:
        """Convert inch/mm diameter to nearest supported standard inch and exact mm value."""
        if diameter_value is None:
            return None, None, None, None, "MISSING_DIAMETER", ["No outer diameter provided in query."]
        try:
            raw_val = Decimal(str(diameter_value))
        except (InvalidOperation, ValueError):
            return None, None, None, None, "INVALID_DIAMETER", [f"Non-numeric diameter: {diameter_value}"]

        if raw_val <= Decimal("0"):
            return None, None, None, None, "INVALID_DIAMETER", [f"Non-positive diameter: {raw_val}"]

        norm_unit = (unit or "inch").strip().lower()
        if norm_unit in {"mm", "毫米"}:
            input_mm = raw_val.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
        elif norm_unit in {"inch", "in", "寸", "英寸", '"'}:
            input_mm = (raw_val * self.inch_to_mm).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
        else:
            return None, None, None, None, "INVALID_DIAMETER_UNIT", [f"Unsupported unit: {unit}"]

        best_inch: int | None = None
        best_mm: Decimal | None = None
        best_delta: Decimal | None = None
        for std_inch in self.supported_inches:
            std_mm = (Decimal(std_inch) * self.inch_to_mm).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
            delta = abs(input_mm - std_mm)
            if best_delta is None or delta < best_delta:
                best_delta = delta
                best_inch = std_inch
                best_mm = std_mm

        assert best_delta is not None and best_inch is not None and best_mm is not None
        if best_delta > self.tolerance_mm:
            return (
                None,
                None,
                input_mm,
                best_delta,
                "OUT_OF_RANGE_DIAMETER",
                [f"Outer diameter {input_mm}mm deviates {best_delta}mm from supported 28-36 inch series."],
            )

        warnings: list[str] = []
        status = "OK"
        if best_delta > Decimal("0.0"):
            status = "DIAMETER_SNAPPED"
            warnings.append(f"Snapped {input_mm}mm to standard {best_inch}in ({best_mm}mm, delta={best_delta}mm).")
        return best_inch, best_mm, input_mm, best_delta, status, warnings

    def _to_millimeters(
        self,
        diameter_value: str | float | Decimal | None,
        unit: str | None,
    ) -> Decimal | None:
        """Convert any supported diameter mention into millimeters without range snapping."""
        if diameter_value is None:
            return None
        try:
            raw_val = Decimal(str(diameter_value))
        except (InvalidOperation, ValueError):
            return None
        if raw_val <= Decimal("0"):
            return None
        norm_unit = (unit or "inch").strip().lower()
        if norm_unit in {"mm", "毫米"}:
            return raw_val.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
        if norm_unit in {"inch", "in", "寸", "英寸", '"'}:
            return (raw_val * self.inch_to_mm).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
        return None

    def check_diameter_consistency(
        self,
        diameter_mentions: tuple[Any, ...] | list[Any],
    ) -> tuple[tuple[DiameterConflict, ...], tuple[dict[str, Any], ...]]:
        """Pairwise-compare every diameter mention in mm and report pairs beyond snap tolerance."""
        converted: list[dict[str, Any]] = []
        for mention in diameter_mentions:
            mm_value = self._to_millimeters(
                getattr(mention, "value", None),
                getattr(mention, "unit", None),
            )
            converted.append(
                {
                    "raw_text": getattr(mention, "raw_text", ""),
                    "value": getattr(mention, "value", ""),
                    "unit": getattr(mention, "unit", ""),
                    "converted_mm": str(mm_value) if mm_value is not None else None,
                    "orig_start": int(getattr(mention, "orig_start", 0)),
                    "orig_end": int(getattr(mention, "orig_end", 0)),
                }
            )

        conflicts: list[DiameterConflict] = []
        for idx in range(len(converted)):
            for jdx in range(idx + 1, len(converted)):
                first = converted[idx]
                second = converted[jdx]
                if first["converted_mm"] is None or second["converted_mm"] is None:
                    continue
                delta = abs(Decimal(first["converted_mm"]) - Decimal(second["converted_mm"]))
                if delta > self.tolerance_mm:
                    conflicts.append(
                        DiameterConflict(
                            first_raw_text=first["raw_text"],
                            first_unit=first["unit"],
                            first_value=first["value"],
                            first_mm=first["converted_mm"],
                            second_raw_text=second["raw_text"],
                            second_unit=second["unit"],
                            second_value=second["value"],
                            second_mm=second["converted_mm"],
                            delta_mm=str(delta),
                            tolerance_mm=str(self.tolerance_mm),
                            first_orig_start=int(first["orig_start"]),
                            first_orig_end=int(first["orig_end"]),
                            second_orig_start=int(second["orig_start"]),
                            second_orig_end=int(second["orig_end"]),
                        )
                    )
        return tuple(conflicts), tuple(converted)

    def resolve_grade(
        self,
        purity_hints: tuple[str, ...] | list[str],
        explicit_hydroxyl_ppm: str | float | Decimal | None = None,
    ) -> tuple[PurityGradeSpec, Decimal | None]:
        """Resolve highest-purity grade requested by shop-floor hints and explicit ppm ceiling."""
        selected: PurityGradeSpec | None = None
        parsed_ppm: Decimal | None = None

        if explicit_hydroxyl_ppm is not None:
            try:
                parsed_ppm = Decimal(str(explicit_hydroxyl_ppm))
            except (InvalidOperation, ValueError):
                parsed_ppm = None

        for hint in purity_hints:
            upper_hint = hint.strip()
            if upper_hint.lower().endswith("ppm"):
                try:
                    ppm_val = Decimal(upper_hint[:-3].strip())
                    if parsed_ppm is None or ppm_val < parsed_ppm:
                        parsed_ppm = ppm_val
                except (InvalidOperation, ValueError):
                    pass
                continue
            grade_code = _HINT_TO_GRADE.get(upper_hint) or _HINT_TO_GRADE.get(upper_hint.upper())
            if grade_code and grade_code in self.grades:
                candidate = self.grades[grade_code]
                if selected is None or candidate.purity_rank > selected.purity_rank:
                    selected = candidate

        if parsed_ppm is not None:
            ppm_grade = self._grade_for_hydroxyl_ppm(parsed_ppm)
            if selected is None or ppm_grade.purity_rank > selected.purity_rank:
                selected = ppm_grade

        if selected is None:
            selected = self.grades["SYN-STD"]

        return selected, parsed_ppm

    def _grade_for_hydroxyl_ppm(self, ppm: Decimal) -> PurityGradeSpec:
        """Select tightest grade whose hydroxyl ceiling accommodates requested ppm."""
        ordered = sorted(self.grades.values(), key=lambda g: g.max_hydroxyl_ppm)
        for grade in ordered:
            if ppm <= grade.max_hydroxyl_ppm:
                return grade
        return ordered[-1]

    def normalize(
        self,
        diameter_value: str | float | Decimal | None,
        diameter_unit: str | None,
        purity_hints: tuple[str, ...] | list[str],
        explicit_hydroxyl_ppm: str | float | Decimal | None = None,
        diameter_mentions: tuple[Any, ...] | list[Any] | None = None,
    ) -> NormalizedCrucibleSpec:
        """Produce canonical physical diameter and purity specification."""
        nominal_inch, std_mm, input_mm, delta_mm, diam_status, warnings = self.convert_diameter(
            diameter_value, diameter_unit
        )
        target_grade, parsed_ppm = self.resolve_grade(purity_hints, explicit_hydroxyl_ppm)

        conflicts: tuple[DiameterConflict, ...] = ()
        converted_mentions: tuple[dict[str, Any], ...] = ()
        if diameter_mentions:
            conflicts, converted_mentions = self.check_diameter_consistency(diameter_mentions)

        is_valid = nominal_inch is not None and std_mm is not None and not conflicts
        if conflicts:
            status_code = "DIAMETER_UNIT_CONFLICT"
            warning_msg = (
                f"Conflicting diameter mentions beyond {self.tolerance_mm}mm tolerance: "
                f"{conflicts[0].first_raw_text} ({conflicts[0].first_mm}mm) vs "
                f"{conflicts[0].second_raw_text} ({conflicts[0].second_mm}mm)."
            )
            warnings = [*warnings, warning_msg]
        else:
            status_code = diam_status if not is_valid else ("OK" if diam_status == "OK" else diam_status)
        digest_payload = {
            "nominal_inch": nominal_inch,
            "outer_diameter_mm": str(std_mm) if std_mm is not None else None,
            "grade_code": target_grade.grade_code,
            "max_hydroxyl_ppm": str(target_grade.max_hydroxyl_ppm),
            "conflict_count": len(conflicts),
        }
        spec_digest = hashlib.sha256(json.dumps(digest_payload, sort_keys=True).encode("utf-8")).hexdigest()[:16]
        return NormalizedCrucibleSpec(
            nominal_inch=nominal_inch,
            outer_diameter_mm=std_mm,
            input_diameter_mm=input_mm,
            snapped_delta_mm=delta_mm,
            target_grade=target_grade,
            requested_hydroxyl_ppm=parsed_ppm,
            status_code=status_code,
            is_valid=is_valid,
            spec_digest=spec_digest,
            warnings=tuple(warnings),
            diameter_conflicts=conflicts,
            converted_diameter_mentions=converted_mentions,
        )

    def verify_lot_compatibility(
        self,
        target_spec: NormalizedCrucibleSpec,
        lot_hydroxyl_ppm: str | float | Decimal,
        lot_al_ppm: str | float | Decimal,
        lot_ca_ppm: str | float | Decimal,
        lot_fe_ppm: str | float | Decimal,
    ) -> ImpurityCheckResult:
        """Verify whether a candidate crucible lot satisfies hydroxyl and trace-metal limits."""
        oh = Decimal(str(lot_hydroxyl_ppm))
        al = Decimal(str(lot_al_ppm))
        ca = Decimal(str(lot_ca_ppm))
        fe = Decimal(str(lot_fe_ppm))
        grade = target_spec.target_grade

        oh_ceiling = grade.max_hydroxyl_ppm
        if target_spec.requested_hydroxyl_ppm is not None and target_spec.requested_hydroxyl_ppm < oh_ceiling:
            oh_ceiling = target_spec.requested_hydroxyl_ppm

        oh_margin = oh_ceiling - oh
        al_margin = grade.max_al_ppm - al
        ca_margin = grade.max_ca_ppm - ca
        fe_margin = grade.max_fe_ppm - fe

        reasons: list[str] = []
        if oh_margin < Decimal("0"):
            reasons.append("HYDROXYL_PPM_EXCEEDED")
        if al_margin < Decimal("0"):
            reasons.append("ALUMINUM_IMPURITY_EXCEEDED")
        if ca_margin < Decimal("0"):
            reasons.append("CALCIUM_IMPURITY_EXCEEDED")
        if fe_margin < Decimal("0"):
            reasons.append("IRON_IMPURITY_EXCEEDED")

        return ImpurityCheckResult(
            compatible=len(reasons) == 0,
            reason_codes=tuple(reasons) if reasons else ("IMPURITY_WITHIN_LIMITS",),
            hydroxyl_margin_ppm=oh_margin,
            al_margin_ppm=al_margin,
            ca_margin_ppm=ca_margin,
            fe_margin_ppm=fe_margin,
        )
