"""Unit tests for quartz_offline_eval metrics and empty-relevant zero-division guards."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from quartz_crucible_query.quartz_offline_eval import (
    EvalQueryCase,
    QuartzOfflineEvalService,
)


class TestQuartzOfflineEval(unittest.TestCase):
    def setUp(self) -> None:
        self.evaluator = QuartzOfflineEvalService()

    def test_exact_hit_mrr_ndcg_and_interception_f1_on_valid_cases(self) -> None:
        cases = [
            EvalQueryCase("q1", ("A", "B", "C"), ("A",), predicted_blocked=False, actual_should_block=False),
            EvalQueryCase("q2", ("X", "B", "C"), ("B",), predicted_blocked=True, actual_should_block=True),
        ]
        res = self.evaluator.evaluate_suite(cases, k=3)
        self.assertEqual(res.status_code, "OK")
        self.assertAlmostEqual(res.hit_at_k, 1.0, places=6)
        self.assertAlmostEqual(res.mrr, 0.75, places=6)
        self.assertAlmostEqual(res.interception_precision, 1.0, places=6)
        self.assertAlmostEqual(res.interception_recall, 1.0, places=6)
        self.assertAlmostEqual(res.interception_f1, 1.0, places=6)

    def test_all_empty_relevant_ground_truth_returns_safe_zeros_without_zero_division(self) -> None:
        cases = [
            EvalQueryCase("q_empty_1", ("A", "B"), (), predicted_ood=True, actual_ood=True),
            EvalQueryCase("q_empty_2", (), (), predicted_ood=True, actual_ood=True),
        ]
        res = self.evaluator.evaluate_suite(cases, k=3)
        self.assertEqual(res.status_code, "ALL_EMPTY_RELEVANT")
        self.assertEqual(res.valid_query_count, 0)
        self.assertEqual(res.empty_relevant_count, 2)
        self.assertEqual(res.hit_at_k, 0.0)
        self.assertEqual(res.mrr, 0.0)
        self.assertEqual(res.ndcg_at_k, 0.0)
        self.assertIn("ALL_EMPTY_RELEVANT", res.reason_flags)

    def test_partial_empty_relevant_excludes_empty_queries_from_ranking_denominator(self) -> None:
        cases = [
            EvalQueryCase("q_valid", ("A", "B"), ("A",)),
            EvalQueryCase("q_ood", (), (), predicted_ood=True, actual_ood=True),
        ]
        res = self.evaluator.evaluate_suite(cases, k=3)
        self.assertEqual(res.status_code, "PARTIAL_EMPTY_RELEVANT")
        self.assertEqual(res.valid_query_count, 1)
        self.assertEqual(res.empty_relevant_count, 1)
        self.assertAlmostEqual(res.hit_at_k, 1.0, places=6)
        self.assertAlmostEqual(res.mrr, 1.0, places=6)
        self.assertAlmostEqual(res.ndcg_at_k, 1.0, places=6)

    def test_empty_eval_suite_returns_explicit_empty_code(self) -> None:
        res = self.evaluator.evaluate_suite([], k=3)
        self.assertEqual(res.status_code, "EMPTY_EVAL_SET")
        self.assertEqual(res.total_queries, 0)
        self.assertEqual(res.ndcg_at_k, 0.0)

    def test_duplicate_predicted_items_do_not_inflate_ndcg_above_one(self) -> None:
        case = EvalQueryCase("q_dup", ("A", "A", "A"), ("A",))
        single = self.evaluator.evaluate_single_query(case, k=3)
        self.assertLessEqual(single.ndcg_at_k, 1.0 + 1e-9)
        self.assertAlmostEqual(single.ndcg_at_k, 1.0, places=6)

    def test_zero_positive_interception_labels_safe_precision_recall(self) -> None:
        cases = [
            EvalQueryCase("q1", ("A",), ("A",), predicted_blocked=False, actual_should_block=False),
        ]
        res = self.evaluator.evaluate_suite(cases, k=3)
        self.assertEqual(res.interception_precision, 0.0)
        self.assertEqual(res.interception_recall, 0.0)
        self.assertIn("INTERCEPTION_NO_POSITIVE_LABELS", res.reason_flags)


if __name__ == "__main__":
    unittest.main()
