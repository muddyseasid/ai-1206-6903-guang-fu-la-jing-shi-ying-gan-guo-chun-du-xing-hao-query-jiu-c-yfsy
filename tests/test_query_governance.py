"""Integration tests for diameter conflicts, size-only lookup, process clarification, and idempotent replay."""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from quartz_crucible_query.workflow import UNCONFIRMED_PROCESS, CrucibleQueryEngine


class TestDiameterConflictWorkflow(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp_dir.name) / "conflict.sqlite"
        self.engine = CrucibleQueryEngine(db_path=self.db_path)

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_inch_mm_conflict_beyond_tolerance_is_blocked_and_names_both_mentions(self) -> None:
        # 32in = 812.8mm vs 900mm -> delta 87.2mm > 8.0mm tolerance
        result = self.engine.resolve_query(
            raw_query='32" 合成内层 900mm',
            furnace_line="CZ-LINE-B2",
            process_type="TOPCON_N_TYPE",
            at_utc="2026-06-15T09:15:00Z",
        )
        self.assertEqual(result["decision"], "BLOCK_DIAMETER_CONFLICT")
        self.assertEqual(result["reason_code"], "DIAMETER_UNIT_CONFLICT")
        conflicts = result["diameter_conflicts"]
        self.assertEqual(len(conflicts), 1)
        first, second = conflicts[0]["first"], conflicts[0]["second"]
        self.assertEqual(first["raw_text"], '32"')
        self.assertEqual(first["converted_mm"], "812.8")
        self.assertEqual(second["raw_text"], "900mm")
        self.assertEqual(second["converted_mm"], "900.0")
        self.assertEqual(conflicts[0]["delta_mm"], "87.2")
        # Both raw slices must be locatable inside the original query.
        raw = '32" 合成内层 900mm'
        self.assertEqual(raw[first["orig_start"]:first["orig_end"]], '32"')
        self.assertEqual(raw[second["orig_start"]:second["orig_end"]], "900mm")

    def test_dual_units_within_tolerance_remain_valid(self) -> None:
        result = self.engine.resolve_query(
            raw_query='32" 合成内层 813mm',
            furnace_line="CZ-LINE-B2",
            process_type="TOPCON_N_TYPE",
            at_utc="2026-06-15T09:15:00Z",
        )
        self.assertNotEqual(result["decision"], "BLOCK_DIAMETER_CONFLICT")
        self.assertEqual(result["normalized_spec"]["diameter_conflicts"], [])
        self.assertEqual(result["normalized_spec"]["nominal_inch"], 32)

    def test_mm_mm_conflict_is_also_reported(self) -> None:
        result = self.engine.resolve_query(
            raw_query="813mm 900mm 合成内层",
            furnace_line="CZ-LINE-B2",
            process_type="TOPCON_N_TYPE",
            at_utc="2026-06-15T09:15:00Z",
        )
        self.assertEqual(result["decision"], "BLOCK_DIAMETER_CONFLICT")
        self.assertEqual(result["diameter_conflicts"][0]["first"]["raw_text"], "813mm")
        self.assertEqual(result["diameter_conflicts"][0]["second"]["raw_text"], "900mm")


class TestSizeOnlyLookup(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp_dir.name) / "sizeonly.sqlite"
        self.engine = CrucibleQueryEngine(db_path=self.db_path)

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_size_only_query_is_not_rejected_as_ood(self) -> None:
        result = self.engine.resolve_query(
            raw_query='32"',
            furnace_line="CZ-LINE-B2",
            process_type=UNCONFIRMED_PROCESS,
            at_utc="2026-06-15T09:15:00Z",
        )
        self.assertFalse(result["calibration"]["is_ood"])
        self.assertNotEqual(result["decision"], "REJECT_OOD")
        self.assertTrue(result["size_only_lookup"])

    def test_multiple_diameter_candidates_with_unconfirmed_process_triggers_clarification(self) -> None:
        # Catalog has three 32-inch SKUs, so the system asks for the process instead of broad recall.
        result = self.engine.resolve_query(
            raw_query='32"',
            furnace_line="CZ-LINE-B2",
            process_type=UNCONFIRMED_PROCESS,
            at_utc="2026-06-15T09:15:00Z",
        )
        self.assertEqual(result["decision"], "CLARIFY_PROCESS")
        self.assertEqual(result["reason_code"], "PROCESS_UNCONFIRMED_MULTIPLE_CANDIDATES")
        self.assertEqual(len(result["candidate_catalog"]), 3)
        self.assertTrue(all(item["nominal_inch"] == 32 for item in result["candidate_catalog"]))
        self.assertFalse(result["process_confirmed"])

    def test_single_diameter_candidate_is_returned_directly(self) -> None:
        # Only one 28-inch SKU exists in the seed catalog.
        result = self.engine.resolve_query(
            raw_query="28英寸",
            furnace_line="CZ-LINE-A1",
            process_type=UNCONFIRMED_PROCESS,
            at_utc="2026-06-15T09:15:00Z",
        )
        self.assertEqual(result["decision"], "RETURN_CANDIDATE")
        self.assertEqual(result["reason_code"], "OK_SINGLE_DIAMETER_CANDIDATE")
        self.assertEqual(len(result["candidate_catalog"]), 1)
        self.assertEqual(result["candidate_catalog"][0]["sku_id"], "QC-28-SYN-STD-B2")

    def test_size_with_confirmed_process_still_retrieves_without_purity_alias(self) -> None:
        result = self.engine.resolve_query(
            raw_query='32"',
            furnace_line="CZ-LINE-B2",
            process_type="TOPCON_N_TYPE",
            at_utc="2026-06-15T09:15:00Z",
            candidate_sku_id="QC-32-SYN-LOH-B1",
        )
        self.assertIn(result["decision"], {"ALLOW_REWRITE", "INTERCEPT_SUBSTITUTION"})
        self.assertTrue(result["size_only_lookup"])
        self.assertFalse(result["purity_alias_present"])
        self.assertEqual(result["bubble_review_process"], "TOPCON_N_TYPE")
        self.assertIn("TOPCON_N_TYPE", result["purity_default_note"])
        self.assertEqual(result["bubble_guard"]["process_type"], "TOPCON_N_TYPE")

    def test_process_hint_in_query_confirms_process_even_without_explicit_argument(self) -> None:
        result = self.engine.resolve_query(
            raw_query="32英寸 TOPCON",
            furnace_line="CZ-LINE-B2",
            process_type=UNCONFIRMED_PROCESS,
            at_utc="2026-06-15T09:15:00Z",
        )
        self.assertTrue(result["process_confirmed"])
        self.assertEqual(result["effective_process"], "TOPCON_N_TYPE")
        self.assertNotEqual(result["decision"], "CLARIFY_PROCESS")


class TestIdempotentReplay(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp_dir.name) / "idempotent.sqlite"
        self.engine = CrucibleQueryEngine(db_path=self.db_path)

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def _kwargs(self, at_utc: str) -> dict:
        return dict(
            raw_query='34" 双层合成 真空无泡',
            furnace_line="CZ-LINE-A2",
            process_type="HJT_HIGH_LIFE",
            at_utc=at_utc,
            candidate_sku_id="QC-34-SYN-ULOH-B0",
            candidate_logits=[15.2, 3.0, -8.0, -22.0],
        )

    def test_identical_retry_replays_conclusion_without_new_receipt(self) -> None:
        first = self.engine.resolve_query(**self._kwargs("2026-06-15T11:20:00Z"))
        receipts_before = self.engine.trace_log.verify_integrity().total_records
        second = self.engine.resolve_query(**self._kwargs("2026-06-15T11:20:00Z"))
        receipts_after = self.engine.trace_log.verify_integrity().total_records

        self.assertFalse(first["idempotent_replay"])
        self.assertTrue(second["idempotent_replay"])
        self.assertEqual(receipts_after, receipts_before)
        self.assertEqual(first["decision"], second["decision"])
        self.assertEqual(first["reason_code"], second["reason_code"])
        self.assertEqual(first["canonical_spec"], second["canonical_spec"])
        self.assertEqual(
            first["trace_receipt"]["trace_id"],
            second["trace_receipt"]["trace_id"],
        )
        self.assertTrue(self.engine.trace_log.verify_integrity().valid)

    def test_changed_effective_condition_creates_new_receipt(self) -> None:
        first = self.engine.resolve_query(**self._kwargs("2026-06-15T11:20:00Z"))
        second = self.engine.resolve_query(**self._kwargs("2026-06-15T11:21:00Z"))
        self.assertFalse(second["idempotent_replay"])
        self.assertNotEqual(
            first["trace_receipt"]["seq_id"],
            second["trace_receipt"]["seq_id"],
        )

    def test_replay_survives_engine_restart_on_same_db(self) -> None:
        first = self.engine.resolve_query(**self._kwargs("2026-06-15T11:20:00Z"))
        reloaded = CrucibleQueryEngine(db_path=self.db_path)
        second = reloaded.resolve_query(**self._kwargs("2026-06-15T11:20:00Z"))
        self.assertTrue(second["idempotent_replay"])
        self.assertEqual(
            first["trace_receipt"]["trace_id"],
            second["trace_receipt"]["trace_id"],
        )


if __name__ == "__main__":
    unittest.main()
