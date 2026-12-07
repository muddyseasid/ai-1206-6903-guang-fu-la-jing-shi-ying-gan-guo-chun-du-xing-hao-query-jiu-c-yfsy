"""Zero-division-safe offline ranking and interception evaluation probe."""

from __future__ import annotations

import math
from typing import Sequence

from quartz_crucible_query.quartz_offline_eval.contracts import (
    EvalQueryCase,
    EvalSliceMetrics,
    PerQueryEvalResult,
)


class QuartzOfflineEvalService:
    """Compute Hit@K, MRR, NDCG@K, and interception F1 with explicit empty-relevant guards."""

    @staticmethod
    def _safe_div(num: float, denom: float) -> tuple[float, bool]:
        if denom <= 0.0:
            return 0.0, False
        return num / denom, True

    def evaluate_single_query(self, case: EvalQueryCase, k: int) -> PerQueryEvalResult:
        """Score a single query's predicted ranking, returning safe zero when relevant_ids is empty."""
        rel_set = set(case.relevant_ids)
        if not rel_set:
            return PerQueryEvalResult(
                query_id=case.query_id,
                hit_at_k=0.0,
                reciprocal_rank=0.0,
                ndcg_at_k=0.0,
                has_relevant=False,
                status_code="NO_RELEVANT_GROUND_TRUTH",
            )

        top_k = case.predicted_ids[:k]
        hit = 1.0 if any(item in rel_set for item in top_k) else 0.0

        rr = 0.0
        for rank_idx, item in enumerate(top_k, start=1):
            if item in rel_set:
                rr = 1.0 / rank_idx
                break

        dcg = 0.0
        seen: set[str] = set()
        for rank_idx, item in enumerate(top_k, start=1):
            if item in rel_set and item not in seen:
                seen.add(item)
                dcg += 1.0 / math.log2(rank_idx + 1)

        ideal_hits = min(k, len(rel_set))
        idcg = sum(1.0 / math.log2(rank_idx + 1) for rank_idx in range(1, ideal_hits + 1))
        ndcg, _ = self._safe_div(dcg, idcg)

        return PerQueryEvalResult(
            query_id=case.query_id,
            hit_at_k=hit,
            reciprocal_rank=rr,
            ndcg_at_k=ndcg,
            has_relevant=True,
            status_code="OK",
        )

    @staticmethod
    def _binary_prf(
        preds: Sequence[bool],
        labels: Sequence[bool],
        flag_prefix: str,
    ) -> tuple[float, float, float, list[str]]:
        tp = sum(1 for p, y in zip(preds, labels) if p and y)
        fp = sum(1 for p, y in zip(preds, labels) if p and not y)
        fn = sum(1 for p, y in zip(preds, labels) if not p and y)

        flags: list[str] = []
        if tp + fp == 0:
            precision = 0.0
            flags.append(f"{flag_prefix}_NO_POSITIVE_PREDICTIONS")
        else:
            precision = tp / (tp + fp)

        if tp + fn == 0:
            recall = 0.0
            flags.append(f"{flag_prefix}_NO_POSITIVE_LABELS")
        else:
            recall = tp / (tp + fn)

        if precision + recall == 0.0:
            f1 = 0.0
        else:
            f1 = 2.0 * precision * recall / (precision + recall)
        return precision, recall, f1, flags

    def evaluate_suite(self, cases: Sequence[EvalQueryCase], k: int = 3) -> EvalSliceMetrics:
        """Aggregate ranking and interception metrics over a benchmark suite safely."""
        if k < 1:
            raise ValueError("k must be >= 1")
        if not cases:
            return EvalSliceMetrics(
                k=k,
                total_queries=0,
                valid_query_count=0,
                empty_relevant_count=0,
                hit_at_k=0.0,
                mrr=0.0,
                ndcg_at_k=0.0,
                interception_precision=0.0,
                interception_recall=0.0,
                interception_f1=0.0,
                ood_precision=0.0,
                ood_recall=0.0,
                status_code="EMPTY_EVAL_SET",
                reason_flags=("EMPTY_EVAL_SET",),
                per_query=(),
            )

        per_query_results = tuple(self.evaluate_single_query(c, k=k) for c in cases)
        valid_results = [r for r in per_query_results if r.has_relevant]
        empty_count = len(per_query_results) - len(valid_results)

        reason_flags: list[str] = []
        if not valid_results:
            hit_k = 0.0
            mrr = 0.0
            ndcg_k = 0.0
            status_code = "ALL_EMPTY_RELEVANT"
            reason_flags.append("ALL_EMPTY_RELEVANT")
        else:
            denom = float(len(valid_results))
            hit_k = sum(r.hit_at_k for r in valid_results) / denom
            mrr = sum(r.reciprocal_rank for r in valid_results) / denom
            ndcg_k = sum(r.ndcg_at_k for r in valid_results) / denom
            if empty_count > 0:
                status_code = "PARTIAL_EMPTY_RELEVANT"
                reason_flags.append("PARTIAL_EMPTY_RELEVANT")
            else:
                status_code = "OK"

        blk_p, blk_r, blk_f1, blk_flags = self._binary_prf(
            [c.predicted_blocked for c in cases],
            [c.actual_should_block for c in cases],
            "INTERCEPTION",
        )
        ood_p, ood_r, _, ood_flags = self._binary_prf(
            [c.predicted_ood for c in cases],
            [c.actual_ood for c in cases],
            "OOD",
        )
        reason_flags.extend(blk_flags)
        reason_flags.extend(ood_flags)

        return EvalSliceMetrics(
            k=k,
            total_queries=len(cases),
            valid_query_count=len(valid_results),
            empty_relevant_count=empty_count,
            hit_at_k=hit_k,
            mrr=mrr,
            ndcg_at_k=ndcg_k,
            interception_precision=blk_p,
            interception_recall=blk_r,
            interception_f1=blk_f1,
            ood_precision=ood_p,
            ood_recall=ood_r,
            status_code=status_code,
            reason_flags=tuple(reason_flags),
            per_query=per_query_results,
        )
