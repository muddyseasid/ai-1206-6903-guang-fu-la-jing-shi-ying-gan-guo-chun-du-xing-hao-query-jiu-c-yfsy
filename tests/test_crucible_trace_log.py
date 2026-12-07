"""Unit tests for crucible_trace_log hash-chain tamper detection and atomic JSON writes."""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from quartz_crucible_query.crucible_trace_log import CrucibleTraceLogService
from quartz_crucible_query.wal_ledger import WalLedger


class TestCrucibleTraceLog(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp_dir.name) / "trace.sqlite"
        self.export_path = Path(self.tmp_dir.name) / "trace_snapshot.json"
        self.ledger = WalLedger(self.db_path)
        self.trace = CrucibleTraceLogService(self.ledger, export_path=self.export_path)

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_hash_chain_links_sequential_receipts(self) -> None:
        r1 = self.trace.append_receipt("32寸 免羟基", "32in-SYN-ULOH", "ALLOW_REWRITE", "OK_MATCHED", {"step": 1})
        r2 = self.trace.append_receipt("36寸 普通砂", "36in-NAT-STD", "INTERCEPT_SUBSTITUTION", "BLOCK_BUBBLE_EXCEEDED", {"step": 2})
        self.assertEqual(r1.prev_hash, "GENESIS")
        self.assertEqual(r2.prev_hash, r1.record_hash)
        report = self.trace.verify_integrity()
        self.assertTrue(report.valid)
        self.assertEqual(report.total_records, 2)
        self.assertEqual(report.reason_code, "OK_CHAIN_INTACT")

    def test_tampering_with_decision_row_breaks_chain_verification(self) -> None:
        self.trace.append_receipt("32寸 免羟基", "32in-SYN-ULOH", "ALLOW_REWRITE", "OK_MATCHED", {"a": 1})
        self.trace.append_receipt("34寸 低羟", "34in-SYN-LOH", "ALLOW_REWRITE", "OK_MATCHED", {"a": 2})

        with self.ledger.connect() as conn:
            conn.execute("UPDATE trace_audit_chain SET decision = 'ALLOW_ALL_BYPASS' WHERE seq_id = 1;")

        report = self.trace.verify_integrity()
        self.assertFalse(report.valid)
        self.assertEqual(report.reason_code, "ERR_TAMPERED_LEDGER")
        self.assertIn(1, report.broken_seq_ids)

    def test_atomic_json_snapshot_roundtrip_and_no_leftover_tmp_files(self) -> None:
        self.trace.append_receipt("32寸 免羟基", "32in-SYN-ULOH", "ALLOW_REWRITE", "OK_MATCHED", {"ok": True})
        loaded = self.trace.load_exported_snapshot(self.export_path)
        self.assertTrue(loaded["integrity"]["valid"])
        self.assertEqual(len(loaded["receipts"]), 1)
        leftover_tmps = [p for p in Path(self.tmp_dir.name).iterdir() if p.name.endswith(".tmp")]
        self.assertEqual(leftover_tmps, [])

    def test_non_writable_parent_blocker_raises_oserror_cleanly(self) -> None:
        blocker_file = Path(self.tmp_dir.name) / "regular_file_blocker"
        blocker_file.write_text("occupied", encoding="utf-8")
        with self.assertRaises(OSError):
            self.trace.export_snapshot_atomic(blocker_file / "nested_snapshot.json")

    def test_invalidation_marks_prior_receipts_as_stale_against_active(self) -> None:
        self.trace.append_receipt("32寸 免羟基", "32in-SYN-ULOH", "ALLOW_REWRITE", "OK_MATCHED", {"k": 1})
        with self.ledger.connect() as conn:
            conn.execute("UPDATE rollout_head SET active_config_hash = 'changed-hash-v2' WHERE id = 1;")
            conn.execute(
                """
                INSERT INTO dict_rollout_versions (
                    version_tag, config_hash, effective_start_utc, effective_end_utc,
                    bubble_rules_json, synonym_rules_json, status, created_by, created_at_utc, note
                ) VALUES ('v2-sim', 'changed-hash-v2', '2026-06-01T00:00:00Z', '2026-12-31T23:59:59Z', '{}', '[]', 'ACTIVE', 'test', '2026-06-01T00:00:00Z', '');
                """
            )
            conn.execute("UPDATE rollout_head SET current_version = 2 WHERE id = 1;")
        self.trace.invalidate_for_config("changed-hash-v2", 2)
        receipts = self.trace.list_receipts()
        self.assertTrue(receipts[0].stale_against_active)
        self.assertEqual(self.trace.verify_integrity().stale_record_count, 1)

    def test_empty_ledger_verifies_valid_with_zero_records(self) -> None:
        report = self.trace.verify_integrity()
        self.assertTrue(report.valid)
        self.assertEqual(report.total_records, 0)


if __name__ == "__main__":
    unittest.main()
