"""Unit tests for quartz_dict_rollout optimistic locks, rollback, and invalidation propagation."""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from quartz_crucible_query.bubble_tier_guard import BubbleTierGuardService
from quartz_crucible_query.crucible_trace_log import CrucibleTraceLogService
from quartz_crucible_query.quartz_dict_rollout import (
    DictPublishRequest,
    DictRollbackRequest,
    QuartzDictRolloutService,
)
from quartz_crucible_query.quartz_syn_graph import QuartzSynGraphService
from quartz_crucible_query.wal_ledger import (
    OptimisticLockConflictError,
    WalLedger,
    WindowOverlapError,
)


class TestQuartzDictRollout(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp_dir.name) / "rollout.sqlite"
        self.ledger = WalLedger(self.db_path)
        self.syn = QuartzSynGraphService(self.ledger)
        self.guard = BubbleTierGuardService(self.ledger)
        self.trace = CrucibleTraceLogService(self.ledger)
        self.rollout = QuartzDictRolloutService(self.ledger, self.syn, self.guard, self.trace)

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_publish_propagates_config_hash_invalidation_to_three_modules(self) -> None:
        # Warm rewrite cache on v1
        r1 = self.syn.rewrite_terms(["免羟基"], min_purity_rank=5)
        self.assertFalse(r1.cache_hit)
        self.assertEqual(self.syn.cache_size, 1)

        receipt = self.rollout.publish(
            DictPublishRequest(
                expected_version=1,
                version_tag="v2.0.0-strict-bubble",
                effective_start_utc="2026-06-01T00:00:00Z",
                effective_end_utc="2026-12-31T23:59:59Z",
                bubble_rules={
                    "TOPCON_N_TYPE": {
                        "max_area_ratio_pct": "0.08",
                        "max_bubble_diameter_mm": "0.12",
                        "min_tier": "B0_ULTRA_CLEAR",
                    }
                },
                synonym_edges=[
                    {"src": "免羟基", "dst": "SYN-ULOH", "weight": -0.04, "src_grade": "SYN-ULOH", "dst_grade": "SYN-ULOH"}
                ],
            )
        )
        self.assertEqual(receipt.new_version, 2)
        self.assertEqual(set(receipt.propagated_modules), {"quartz_syn_graph", "bubble_tier_guard", "crucible_trace_log"})
        self.assertEqual(self.syn.cache_size, 0)
        self.assertEqual(self.syn.active_config_hash, receipt.config_hash)
        self.assertEqual(self.guard.active_config_hash, receipt.config_hash)
        self.assertEqual(self.trace.active_config_hash, receipt.config_hash)
        epochs = self.ledger.get_module_epochs()
        for mod in ("quartz_syn_graph", "bubble_tier_guard", "crucible_trace_log"):
            self.assertEqual(epochs[mod]["active_config_hash"], receipt.config_hash)
            self.assertEqual(epochs[mod]["version_id"], 2)

    def test_stale_expected_version_commit_is_rejected_without_mutating_state(self) -> None:
        self.rollout.publish(
            DictPublishRequest(
                expected_version=1,
                version_tag="v2.0.0",
                effective_start_utc="2026-06-01T00:00:00Z",
                effective_end_utc="2026-12-31T23:59:59Z",
                bubble_rules={},
                synonym_edges=[],
            )
        )
        hash_v2 = self.ledger.get_active_snapshot().config_hash
        with self.assertRaises(OptimisticLockConflictError) as ctx:
            self.rollout.publish(
                DictPublishRequest(
                    expected_version=1,
                    version_tag="v2.1.0-stale",
                    effective_start_utc="2026-07-01T00:00:00Z",
                    effective_end_utc="2026-12-31T23:59:59Z",
                    bubble_rules={},
                    synonym_edges=[],
                )
            )
        self.assertEqual(ctx.exception.reason_code, "OPTIMISTIC_LOCK_CONFLICT")
        self.assertEqual(self.ledger.get_active_snapshot().version_id, 2)
        self.assertEqual(self.ledger.get_active_snapshot().config_hash, hash_v2)

    def test_rollback_restores_prior_config_hash_with_monotonic_version_and_propagation(self) -> None:
        v1_hash = self.ledger.get_active_snapshot().config_hash
        pub = self.rollout.publish(
            DictPublishRequest(
                expected_version=1,
                version_tag="v2.0.0-faulty",
                effective_start_utc="2026-06-01T00:00:00Z",
                effective_end_utc="2026-12-31T23:59:59Z",
                bubble_rules={"TOPCON_N_TYPE": {"max_area_ratio_pct": "0.01", "max_bubble_diameter_mm": "0.05", "min_tier": "B0_ULTRA_CLEAR"}},
                synonym_edges=[],
            )
        )
        self.assertNotEqual(pub.config_hash, v1_hash)
        rb = self.rollout.rollback(
            DictRollbackRequest(expected_version=2, target_version=1, actor="qa_lead", reason="excessive_blocks")
        )
        self.assertEqual(rb.new_version, 3)
        self.assertEqual(rb.config_hash, v1_hash)
        self.assertEqual(self.syn.active_config_hash, v1_hash)
        self.assertEqual(self.guard.active_config_hash, v1_hash)
        self.assertEqual(self.trace.active_config_hash, v1_hash)

    def test_overlapping_non_superseding_window_rejected(self) -> None:
        with self.assertRaises(WindowOverlapError) as ctx:
            self.rollout.publish(
                DictPublishRequest(
                    expected_version=1,
                    version_tag="v2.0.0-overlap",
                    effective_start_utc="2026-06-01T00:00:00Z",
                    effective_end_utc="2026-08-01T00:00:00Z",
                    bubble_rules={},
                    synonym_edges=[],
                    supersede_active=False,
                )
            )
        self.assertEqual(ctx.exception.reason_code, "BLOCK_WINDOW_OVERLAP")

    def test_stale_rollback_expected_version_rejected(self) -> None:
        self.rollout.publish(
            DictPublishRequest(
                expected_version=1,
                version_tag="v2.0.0",
                effective_start_utc="2026-06-01T00:00:00Z",
                effective_end_utc="2026-12-31T23:59:59Z",
                bubble_rules={},
                synonym_edges=[],
            )
        )
        with self.assertRaises(OptimisticLockConflictError):
            self.rollout.rollback(DictRollbackRequest(expected_version=1, target_version=1))

    def test_status_reports_full_version_history_and_epochs(self) -> None:
        self.rollout.publish(
            DictPublishRequest(
                expected_version=1,
                version_tag="v2.0.0",
                effective_start_utc="2026-06-01T00:00:00Z",
                effective_end_utc="2026-12-31T23:59:59Z",
                bubble_rules={},
                synonym_edges=[],
            )
        )
        st = self.rollout.status()
        self.assertEqual(st["active_version"], 2)
        self.assertEqual(len(st["versions"]), 2)
        self.assertIn("quartz_syn_graph", st["module_epochs"])


if __name__ == "__main__":
    unittest.main()
