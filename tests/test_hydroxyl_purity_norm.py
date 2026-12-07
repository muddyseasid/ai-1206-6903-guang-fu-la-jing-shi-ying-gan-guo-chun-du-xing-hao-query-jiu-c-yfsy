"""Unit tests for hydroxyl_purity_norm unit conversion and trace impurity checks."""

import sys
import unittest
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from quartz_crucible_query.hydroxyl_purity_norm import HydroxylPurityNormService


@dataclass(frozen=True)
class _Mention:
    raw_text: str
    value: str
    unit: str
    orig_start: int = 0
    orig_end: int = 0
    clean_start: int = 0
    clean_end: int = 0


class TestHydroxylPurityNorm(unittest.TestCase):
    def setUp(self) -> None:
        policy_path = Path(__file__).resolve().parents[1] / "configs" / "quartz_policy.json"
        self.norm = HydroxylPurityNormService(policy_path=policy_path)

    def test_exact_inch_to_mm_conversion_across_28_to_36(self) -> None:
        expected = {
            28: Decimal("711.2"),
            30: Decimal("762.0"),
            32: Decimal("812.8"),
            34: Decimal("863.6"),
            36: Decimal("914.4"),
        }
        for inch, mm in expected.items():
            spec = self.norm.normalize(inch, "inch", ["免羟基"])
            self.assertTrue(spec.is_valid)
            self.assertEqual(spec.nominal_inch, inch)
            self.assertEqual(spec.outer_diameter_mm, mm)
            self.assertEqual(spec.status_code, "OK")

    def test_millimeter_snapping_within_tolerance(self) -> None:
        spec = self.norm.normalize("813", "mm", ["合成内层"])
        self.assertTrue(spec.is_valid)
        self.assertEqual(spec.nominal_inch, 32)
        self.assertEqual(spec.outer_diameter_mm, Decimal("812.8"))
        self.assertEqual(spec.snapped_delta_mm, Decimal("0.2"))
        self.assertEqual(spec.status_code, "DIAMETER_SNAPPED")

    def test_out_of_range_and_non_positive_diameters_rejected(self) -> None:
        for bad_val, unit in (("48", "inch"), ("20", "inch"), ("0", "mm"), ("-32", "inch")):
            spec = self.norm.normalize(bad_val, unit, ["免羟基"])
            self.assertFalse(spec.is_valid)
            self.assertIn(spec.status_code, {"OUT_OF_RANGE_DIAMETER", "INVALID_DIAMETER"})

    def test_highest_purity_hint_wins_regardless_of_order(self) -> None:
        spec_a = self.norm.normalize(32, "inch", ["东海高纯砂", "合成内层", "免羟基"])
        spec_b = self.norm.normalize(32, "inch", ["免羟基", "合成内层", "东海高纯砂"])
        self.assertEqual(spec_a.target_grade.grade_code, "SYN-ULOH")
        self.assertEqual(spec_a.target_grade.grade_code, spec_b.target_grade.grade_code)
        self.assertEqual(spec_a.spec_digest, spec_b.spec_digest)

    def test_explicit_ppm_tightens_grade_selection(self) -> None:
        spec = self.norm.normalize(34, "inch", ["合成标准"], explicit_hydroxyl_ppm="4.5")
        self.assertEqual(spec.target_grade.grade_code, "SYN-ULOH")
        self.assertEqual(spec.requested_hydroxyl_ppm, Decimal("4.5"))

    def test_verify_lot_compatibility_catches_hydroxyl_and_metal_violations(self) -> None:
        spec = self.norm.normalize(32, "inch", ["免羟基"])
        ok_res = self.norm.verify_lot_compatibility(spec, "3.8", "6.5", "0.3", "0.10")
        self.assertTrue(ok_res.compatible)
        bad_res = self.norm.verify_lot_compatibility(spec, "9.0", "10.0", "0.6", "0.20")
        self.assertFalse(bad_res.compatible)
        self.assertIn("HYDROXYL_PPM_EXCEEDED", bad_res.reason_codes)
        self.assertIn("ALUMINUM_IMPURITY_EXCEEDED", bad_res.reason_codes)
        self.assertIn("CALCIUM_IMPURITY_EXCEEDED", bad_res.reason_codes)


    def test_inch_mm_mentions_beyond_tolerance_flag_conflict(self) -> None:
        mentions = (
            _Mention(raw_text='32"', value="32", unit="inch", orig_start=0, orig_end=3),
            _Mention(raw_text="900mm", value="900", unit="mm", orig_start=9, orig_end=14),
        )
        spec = self.norm.normalize("32", "inch", ["合成内层"], diameter_mentions=mentions)
        self.assertFalse(spec.is_valid)
        self.assertEqual(spec.status_code, "DIAMETER_UNIT_CONFLICT")
        self.assertEqual(len(spec.diameter_conflicts), 1)
        conflict = spec.diameter_conflicts[0]
        self.assertEqual(conflict.first_mm, "812.8")
        self.assertEqual(conflict.second_mm, "900.0")
        self.assertEqual(conflict.delta_mm, "87.2")
        self.assertEqual(conflict.tolerance_mm, "8.0")

    def test_inch_mm_mentions_within_tolerance_do_not_conflict(self) -> None:
        mentions = (
            _Mention(raw_text='32"', value="32", unit="inch"),
            _Mention(raw_text="813mm", value="813", unit="mm"),
        )
        spec = self.norm.normalize("32", "inch", ["合成内层"], diameter_mentions=mentions)
        self.assertTrue(spec.is_valid)
        self.assertEqual(spec.diameter_conflicts, ())
        self.assertEqual(len(spec.converted_diameter_mentions), 2)

    def test_consistency_check_without_mentions_keeps_legacy_behavior(self) -> None:
        spec = self.norm.normalize("813", "mm", ["合成内层"])
        self.assertTrue(spec.is_valid)
        self.assertEqual(spec.status_code, "DIAMETER_SNAPPED")
        self.assertEqual(spec.diameter_conflicts, ())


if __name__ == "__main__":
    unittest.main()
