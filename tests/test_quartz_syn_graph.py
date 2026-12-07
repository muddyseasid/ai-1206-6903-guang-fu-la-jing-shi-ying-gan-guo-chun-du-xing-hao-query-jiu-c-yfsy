"""Unit tests for quartz_syn_graph Tarjan SCC cycle removal and constrained beam search."""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from quartz_crucible_query.quartz_syn_graph import QuartzSynGraphService, SynonymEdge
from quartz_crucible_query.wal_ledger import CyclicAliasError, WalLedger


class TestQuartzSynGraph(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp_dir.name) / "syn_test.sqlite"
        self.ledger = WalLedger(self.db_path)
        self.service = QuartzSynGraphService(ledger=self.ledger, beam_width=4, max_depth=5)

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_tarjan_scc_detects_and_contracts_cycle(self) -> None:
        edges = [
            SynonymEdge("高纯内层", "低羟合成", -0.1, "SYN-LOH", "SYN-LOH"),
            SynonymEdge("低羟合成", "免羟基砂", -0.1, "SYN-LOH", "SYN-ULOH"),
            SynonymEdge("免羟基砂", "高纯内层", -0.1, "SYN-ULOH", "SYN-LOH"),
            SynonymEdge("免羟基砂", "SYN-ULOH", -0.05, "SYN-ULOH", "SYN-ULOH"),
        ]
        condensed = self.service.analyze_and_condense_graph(edges, strict_cycle_error=False)
        self.assertFalse(condensed.is_acyclic_input)
        self.assertEqual(len(condensed.detected_cycles), 1)
        self.assertEqual(set(condensed.detected_cycles[0]), {"高纯内层", "低羟合成", "免羟基砂"})
        # Self-loops eliminated after condensation
        self.assertTrue(all(e.src != e.dst for e in condensed.dag_edges))

    def test_strict_cycle_mode_raises_explicit_error(self) -> None:
        edges = [
            SynonymEdge("A", "B", -0.1, "SYN-LOH", "SYN-LOH"),
            SynonymEdge("B", "A", -0.1, "SYN-LOH", "SYN-LOH"),
        ]
        with self.assertRaises(CyclicAliasError) as ctx:
            self.service.analyze_and_condense_graph(edges, strict_cycle_error=True)
        self.assertEqual(ctx.exception.reason_code, "CYCLIC_ALIAS_DETECTED")

    def test_constrained_beam_blocks_purity_and_diameter_downgrades(self) -> None:
        edges = [
            SynonymEdge("免羟基", "SYN-ULOH", -0.25, "SYN-ULOH", "SYN-ULOH", src_inch=36, dst_inch=36),
            SynonymEdge("免羟基", "NAT-STD", -0.01, "SYN-ULOH", "NAT-STD", src_inch=36, dst_inch=36),
            SynonymEdge("免羟基", "SYN-ULOH-32", -0.02, "SYN-ULOH", "SYN-ULOH", src_inch=36, dst_inch=32),
        ]
        report = self.service.rewrite_terms(
            seed_terms=["免羟基"],
            min_purity_rank=5,
            requested_inch=36,
            override_edges=edges,
        )
        reasons = {p["reason"] for p in report.pruned_downgrades}
        self.assertIn("DOWNGRADE_PURITY_BLOCKED", reasons)
        self.assertIn("DOWNGRADE_DIAMETER_BLOCKED", reasons)
        self.assertEqual(report.candidates[0].terminal_node, "SYN-ULOH")

    def test_length_normalization_prevents_unfair_crushing_of_multi_hop_chain(self) -> None:
        edges = [
            SynonymEdge("电弧法", "中间低羟", -0.15, "SYN-LOH", "SYN-LOH"),
            SynonymEdge("中间低羟", "SYN-LOH", -0.15, "SYN-LOH", "SYN-LOH"),
            SynonymEdge("电弧法", "SYN-STD", -0.28, "SYN-LOH", "SYN-STD"),
        ]
        report = self.service.rewrite_terms(
            seed_terms=["电弧法"],
            min_purity_rank=3,
            override_edges=edges,
        )
        # Raw sum -0.30 across 2 hops -> -0.30 / (2**0.7 = 1.6245) = -0.1846 > -0.28 / 1.0
        self.assertEqual(report.candidates[0].terminal_node, "SYN-LOH")
        self.assertGreater(report.candidates[0].normalized_score, -0.25)

    def test_cache_hit_and_config_hash_invalidation(self) -> None:
        first = self.service.rewrite_terms(["免羟基"], min_purity_rank=5)
        second = self.service.rewrite_terms(["免羟基"], min_purity_rank=5)
        self.assertFalse(first.cache_hit)
        self.assertTrue(second.cache_hit)
        self.assertGreater(self.service.cache_size, 0)

        self.service.invalidate_for_config("new-hash-deadbeef", dict_version=2)
        self.assertEqual(self.service.cache_size, 0)
        third = self.service.rewrite_terms(["免羟基"], min_purity_rank=5)
        self.assertFalse(third.cache_hit)

    def test_beam_search_completes_on_cyclic_input_without_infinite_loop(self) -> None:
        cyclic_edges = [
            SynonymEdge("A_alias", "B_alias", -0.05, "SYN-ULOH", "SYN-ULOH"),
            SynonymEdge("B_alias", "A_alias", -0.05, "SYN-ULOH", "SYN-ULOH"),
            SynonymEdge("B_alias", "SYN-ULOH", -0.04, "SYN-ULOH", "SYN-ULOH"),
        ]
        report = self.service.rewrite_terms(["A_alias"], min_purity_rank=5, override_edges=cyclic_edges)
        self.assertEqual(len(report.detected_cycles), 1)
        self.assertEqual(report.candidates[0].terminal_node, "SYN-ULOH")


if __name__ == "__main__":
    unittest.main()
