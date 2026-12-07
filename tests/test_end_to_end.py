"""End-to-end integration tests across workflow, HTTP router dispatch, CLI, and sample data."""

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from quartz_crucible_query.api_server import create_app
from quartz_crucible_query.cli import main as cli_main
from quartz_crucible_query.workflow import CrucibleQueryEngine


class TestEndToEnd(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp_dir.name) / "e2e.sqlite"
        self.engine = CrucibleQueryEngine(db_path=self.db_path)

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_full_demo_suite_with_sample_data_and_integrity_check(self) -> None:
        summary = self.engine.run_demo_suite()
        by_id = {r["case_id"]: r for r in summary["query_results"]}
        self.assertEqual(by_id["Q-CLEAN-32-ULOH"]["decision"], "ALLOW_REWRITE")
        self.assertEqual(by_id["Q-DIRTY-FULLWIDTH-ZWS"]["decision"], "ALLOW_REWRITE")
        self.assertEqual(by_id["Q-DOWNGRADE-BLOCK"]["decision"], "INTERCEPT_SUBSTITUTION")
        self.assertEqual(by_id["Q-OOD-NON-CRUCIBLE"]["decision"], "REJECT_OOD")
        self.assertEqual(by_id["Q-OUT-OF-RANGE-DIAM"]["decision"], "BLOCK_INVALID_SPEC")
        self.assertTrue(summary["trace_integrity"]["valid"])
        self.assertEqual(summary["offline_eval"]["status_code"], "PARTIAL_EMPTY_RELEVANT")

    def test_degraded_suite_exercises_locks_overlap_rollback_and_ood(self) -> None:
        summary = self.engine.run_degraded_suite()
        self.assertEqual(summary["stale_lock_rejected"], "OPTIMISTIC_LOCK_CONFLICT")
        self.assertEqual(summary["window_overlap_rejected"], "BLOCK_WINDOW_OVERLAP")
        self.assertEqual(summary["empty_eval_status"], "ALL_EMPTY_RELEVANT")
        self.assertEqual(summary["ood_decision"], "REJECT_OOD")
        self.assertTrue(summary["trace_valid"])

    def test_port_free_api_router_dispatch_across_endpoints(self) -> None:
        router = create_app(db_path=self.db_path)
        code, health = router.dispatch("GET", "/healthz")
        self.assertEqual(int(code), 200)
        self.assertEqual(health["status"], "ok")

        code, routes = router.dispatch("GET", "/routes")
        self.assertEqual(int(code), 200)
        self.assertGreaterEqual(len(routes["routes"]), 10)

        code, resolved = router.dispatch(
            "POST",
            "/api/workflow/resolve",
            {
                "raw_query": "３２″\u200b 高纯内层 低羟 电弧少泡",
                "furnace_line": "CZ-LINE-B2",
                "process_type": "TOPCON_N_TYPE",
                "at_utc": "2026-06-15T09:15:00Z",
                "candidate_sku_id": "QC-32-SYN-LOH-B1",
            },
        )
        self.assertEqual(int(code), 200)
        self.assertEqual(resolved["decision"], "ALLOW_REWRITE")

    def test_api_publish_conflict_returns_409_and_propagates_epochs(self) -> None:
        router = create_app(db_path=self.db_path)
        code, pub = router.dispatch(
            "POST",
            "/api/dict/publish",
            {
                "expected_version": 1,
                "version_tag": "v2-api-tight",
                "effective_start_utc": "2026-06-01T00:00:00Z",
                "effective_end_utc": "2026-12-31T23:59:59Z",
                "bubble_rules": {
                    "TOPCON_N_TYPE": {
                        "max_area_ratio_pct": "0.06",
                        "max_bubble_diameter_mm": "0.10",
                        "min_tier": "B0_ULTRA_CLEAR",
                    }
                },
                "synonym_edges": [],
            },
        )
        self.assertEqual(int(code), 200)
        self.assertEqual(pub["new_version"], 2)

        # Now QC-32-SYN-LOH-B1 (0.11% area) should be intercepted under tightened v2 rule
        code, blocked = router.dispatch(
            "POST",
            "/api/workflow/resolve",
            {
                "raw_query": "32\" 合成内层 低羟",
                "furnace_line": "CZ-LINE-B2",
                "process_type": "TOPCON_N_TYPE",
                "at_utc": "2026-06-15T09:15:00Z",
                "candidate_sku_id": "QC-32-SYN-LOH-B1",
            },
        )
        self.assertEqual(int(code), 200)
        self.assertEqual(blocked["decision"], "INTERCEPT_SUBSTITUTION")

        # Stale expected_version=1 returns HTTP 409
        code, err = router.dispatch(
            "POST",
            "/api/dict/publish",
            {
                "expected_version": 1,
                "version_tag": "v2-stale",
                "effective_start_utc": "2026-06-01T00:00:00Z",
                "effective_end_utc": "2026-12-31T23:59:59Z",
                "bubble_rules": {},
                "synonym_edges": [],
            },
        )
        self.assertEqual(int(code), 409)
        self.assertEqual(err["error"], "OPTIMISTIC_LOCK_CONFLICT")

    def test_router_exposes_diameter_conflict_and_clarification_decisions(self) -> None:
        router = create_app(db_path=self.db_path)
        code, conflict = router.dispatch(
            "POST",
            "/api/workflow/resolve",
            {
                "raw_query": '32" 合成内层 900mm',
                "furnace_line": "CZ-LINE-B2",
                "process_type": "TOPCON_N_TYPE",
                "at_utc": "2026-06-15T09:15:00Z",
            },
        )
        self.assertEqual(int(code), 200)
        self.assertEqual(conflict["decision"], "BLOCK_DIAMETER_CONFLICT")
        self.assertEqual(conflict["diameter_conflicts"][0]["second"]["raw_text"], "900mm")

        code, clarify = router.dispatch(
            "POST",
            "/api/workflow/resolve",
            {
                "raw_query": '32"',
                "furnace_line": "CZ-LINE-B2",
                "process_type": "UNCONFIRMED",
                "at_utc": "2026-06-15T09:15:00Z",
            },
        )
        self.assertEqual(int(code), 200)
        self.assertEqual(clarify["decision"], "CLARIFY_PROCESS")
        self.assertGreaterEqual(len(clarify["candidate_catalog"]), 2)

        # Immediate retry over HTTP must replay without growing the audit chain.
        before = router.engine.trace_log.verify_integrity().total_records
        code, replay = router.dispatch(
            "POST",
            "/api/workflow/resolve",
            {
                "raw_query": '32"',
                "furnace_line": "CZ-LINE-B2",
                "process_type": "UNCONFIRMED",
                "at_utc": "2026-06-15T09:15:00Z",
            },
        )
        after = router.engine.trace_log.verify_integrity().total_records
        self.assertEqual(int(code), 200)
        self.assertTrue(replay["idempotent_replay"])
        self.assertEqual(after, before)

    def test_cli_demo_and_degraded_commands_return_zero_json(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli_main(["--db-path", str(self.db_path), "demo"])
        self.assertEqual(rc, 0)
        demo_out = json.loads(buf.getvalue())
        self.assertTrue(demo_out["trace_integrity"]["valid"])

        buf2 = io.StringIO()
        with redirect_stdout(buf2):
            rc2 = cli_main(["--db-path", str(self.db_path), "degraded"])
        self.assertEqual(rc2, 0)
        deg_out = json.loads(buf2.getvalue())
        self.assertEqual(deg_out["stale_lock_rejected"], "OPTIMISTIC_LOCK_CONFLICT")

    def test_deterministic_replay_produces_identical_rewrite_and_calibration(self) -> None:
        r1 = self.engine.resolve_query(
            raw_query="34\" 双层合成 真空无泡",
            furnace_line="CZ-LINE-A2",
            process_type="HJT_HIGH_LIFE",
            at_utc="2026-06-15T11:20:00Z",
            candidate_sku_id="QC-34-SYN-ULOH-B0",
            candidate_logits=[15.2, 3.0, -8.0, -22.0],
        )
        r2 = self.engine.resolve_query(
            raw_query="34\" 双层合成 真空无泡",
            furnace_line="CZ-LINE-A2",
            process_type="HJT_HIGH_LIFE",
            at_utc="2026-06-15T11:20:00Z",
            candidate_sku_id="QC-34-SYN-ULOH-B0",
            candidate_logits=[15.2, 3.0, -8.0, -22.0],
        )
        self.assertEqual(r1["decision"], r2["decision"])
        self.assertEqual(r1["canonical_spec"], r2["canonical_spec"])
        self.assertEqual(r1["calibration"]["probabilities"], r2["calibration"]["probabilities"])


if __name__ == "__main__":
    unittest.main()
