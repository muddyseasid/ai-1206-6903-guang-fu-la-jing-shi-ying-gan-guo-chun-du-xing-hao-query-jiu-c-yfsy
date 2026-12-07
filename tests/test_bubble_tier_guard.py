"""Unit tests for bubble_tier_guard micro-bubble interception and [start, end) UTC windows."""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from quartz_crucible_query.bubble_tier_guard import BubbleTierGuardService, parse_utc_timestamp
from quartz_crucible_query.wal_ledger import WalLedger


class TestBubbleTierGuard(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp_dir.name) / "bubble_test.sqlite"
        self.ledger = WalLedger(self.db_path)
        self.guard = BubbleTierGuardService(ledger=self.ledger)

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_half_open_window_boundary_semantics(self) -> None:
        win = self.guard.build_window("w1", "2026-06-01T00:00:00Z", "2026-07-01T00:00:00Z")
        self.assertTrue(win.contains(parse_utc_timestamp("2026-06-01T00:00:00Z")))
        self.assertFalse(win.contains(parse_utc_timestamp("2026-07-01T00:00:00Z")))
        self.assertTrue(win.contains(parse_utc_timestamp("2026-06-15T08:00:00+08:00")))

    def test_adjacent_windows_disjoint_while_overlapping_windows_flagged(self) -> None:
        w1 = self.guard.build_window("june", "2026-06-01T00:00:00Z", "2026-07-01T00:00:00Z")
        w2 = self.guard.build_window("july", "2026-07-01T00:00:00Z", "2026-08-01T00:00:00Z")
        ok_rep = self.guard.validate_non_overlapping_windows(w2, [w1])
        self.assertTrue(ok_rep.valid)

        w_overlap = self.guard.build_window("mid", "2026-06-15T00:00:00Z", "2026-07-15T00:00:00Z")
        bad_rep = self.guard.validate_non_overlapping_windows(w_overlap, [w1, w2])
        self.assertFalse(bad_rep.valid)
        self.assertEqual(bad_rep.reason_code, "BLOCK_WINDOW_OVERLAP")
        self.assertEqual(len(bad_rep.conflicting_pairs), 2)

    def test_naive_timestamp_and_inverted_window_rejected(self) -> None:
        with self.assertRaises(ValueError):
            parse_utc_timestamp("2026-06-15T08:00:00")
        with self.assertRaises(ValueError):
            self.guard.build_window("bad", "2026-07-01T00:00:00Z", "2026-06-01T00:00:00Z")

    def test_blocks_natural_sand_inner_layer_substitution_on_topcon(self) -> None:
        bad_sku = {
            "sku_id": "QC-36-NAT-STD-B3",
            "nominal_inch": 36,
            "grade_code": "NAT-STD",
            "bubble_tier": "B3_REJECT_HIGH_BUBBLE",
            "bubble_area_pct": "0.78",
            "max_bubble_mm": "0.62",
        }
        verdict = self.guard.check_sku_guard(
            furnace_line="CZ-LINE-C3",
            process_type="TOPCON_N_TYPE",
            candidate_sku=bad_sku,
            requested_inch=36,
            requested_min_purity_rank=5,
            at_utc="2026-06-15T10:00:00Z",
        )
        self.assertFalse(verdict.allowed)
        self.assertIn("BLOCK_PURITY_DOWNGRADE", verdict.reason_codes)
        self.assertIn("BLOCK_SYNTHETIC_REQUIRED", verdict.reason_codes)
        self.assertIn("BLOCK_BUBBLE_EXCEEDED", verdict.reason_codes)

    def test_blocks_at_exact_end_boundary_of_half_open_window(self) -> None:
        good_sku = {
            "sku_id": "QC-32-SYN-ULOH-B0",
            "nominal_inch": 32,
            "grade_code": "SYN-ULOH",
            "bubble_tier": "B0_ULTRA_CLEAR",
            "bubble_area_pct": "0.03",
            "max_bubble_mm": "0.08",
        }
        verdict = self.guard.check_sku_guard(
            furnace_line="CZ-LINE-A1",
            process_type="HJT_HIGH_LIFE",
            candidate_sku=good_sku,
            requested_inch=32,
            requested_min_purity_rank=5,
            at_utc="2026-12-31T23:59:59Z",
        )
        self.assertFalse(verdict.allowed)
        self.assertIn("BLOCK_OUTSIDE_WINDOW", verdict.reason_codes)

    def test_allows_qualified_synthetic_crucible_inside_window(self) -> None:
        good_sku = {
            "sku_id": "QC-32-SYN-ULOH-B0",
            "nominal_inch": 32,
            "grade_code": "SYN-ULOH",
            "bubble_tier": "B0_ULTRA_CLEAR",
            "bubble_area_pct": "0.03",
            "max_bubble_mm": "0.08",
        }
        verdict = self.guard.check_sku_guard(
            furnace_line="CZ-LINE-A1",
            process_type="HJT_HIGH_LIFE",
            candidate_sku=good_sku,
            requested_inch=32,
            requested_min_purity_rank=5,
            at_utc="2026-06-15T10:00:00Z",
        )
        self.assertTrue(verdict.allowed)
        self.assertEqual(verdict.decision, "ALLOW")


if __name__ == "__main__":
    unittest.main()
