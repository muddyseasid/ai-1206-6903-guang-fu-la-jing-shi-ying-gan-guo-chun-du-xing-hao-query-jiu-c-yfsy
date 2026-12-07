"""End-to-end orchestration workflow linking all eight crucible query subsystems."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from quartz_crucible_query.bubble_tier_guard.service import BubbleTierGuardService
from quartz_crucible_query.crucible_prob_cal.service import CrucibleProbCalService
from quartz_crucible_query.crucible_query_parser.service import CrucibleQueryParserService
from quartz_crucible_query.crucible_trace_log.service import CrucibleTraceLogService
from quartz_crucible_query.hydroxyl_purity_norm.service import HydroxylPurityNormService
from quartz_crucible_query.quartz_dict_rollout.contracts import (
    DictPublishRequest,
    DictRollbackRequest,
)
from quartz_crucible_query.quartz_dict_rollout.service import QuartzDictRolloutService
from quartz_crucible_query.quartz_offline_eval.contracts import EvalQueryCase
from quartz_crucible_query.quartz_offline_eval.service import QuartzOfflineEvalService
from quartz_crucible_query.quartz_syn_graph.service import QuartzSynGraphService
from quartz_crucible_query.wal_ledger import (
    OptimisticLockConflictError,
    WalLedger,
    WindowOverlapError,
    default_repo_root,
    load_json_config,
    utc_now_iso,
)


class CrucibleQueryEngine:
    """Facade orchestrating query parsing, purity normalization, rewrite search, bubble guard, and rollout."""

    def __init__(
        self,
        db_path: str | Path | None = None,
        policy_path: str | Path | None = None,
        catalog_path: str | Path | None = None,
        trace_export_path: str | Path | None = None,
    ) -> None:
        root = default_repo_root()
        resolved_db = Path(
            db_path
            or os.environ.get("QUARTZ_DB_PATH")
            or Path(tempfile.gettempdir()) / "quartz_crucible_query.sqlite"
        )
        self.policy_path = Path(policy_path or os.environ.get("QUARTZ_POLICY_PATH") or root / "configs" / "quartz_policy.json")
        self.catalog_path = Path(catalog_path or os.environ.get("QUARTZ_CATALOG_PATH") or root / "configs" / "crucible_catalog.json")
        self.policy = load_json_config(self.policy_path)
        self.catalog = load_json_config(self.catalog_path)
        self.skus_by_id: dict[str, dict[str, Any]] = {
            str(item["sku_id"]): item for item in self.catalog.get("crucible_skus", [])
        }

        self.ledger = WalLedger(resolved_db, catalog_path=self.catalog_path)
        self.parser = CrucibleQueryParserService()
        self.normalizer = HydroxylPurityNormService(self.policy_path)

        beam_cfg = self.policy.get("beam_search", {})
        self.syn_graph = QuartzSynGraphService(
            ledger=self.ledger,
            beam_width=int(beam_cfg.get("beam_width", 4)),
            max_depth=int(beam_cfg.get("max_depth", 4)),
            length_penalty_alpha=float(beam_cfg.get("length_penalty_alpha", 0.7)),
        )
        self.bubble_guard = BubbleTierGuardService(ledger=self.ledger)

        cal_cfg = self.policy.get("calibration", {})
        self.prob_cal = CrucibleProbCalService(
            default_temperature=float(cal_cfg.get("default_temperature", 1.35)),
            ood_energy_threshold=float(cal_cfg.get("ood_energy_threshold", -1.25)),
            ece_bins=int(cal_cfg.get("ece_bins", 10)),
        )
        resolved_export = (
            trace_export_path
            or os.environ.get("QUARTZ_TRACE_EXPORT_PATH")
            or resolved_db.with_suffix(".trace.json")
        )
        self.trace_log = CrucibleTraceLogService(self.ledger, export_path=resolved_export)
        self.rollout = QuartzDictRolloutService(
            ledger=self.ledger,
            syn_graph=self.syn_graph,
            bubble_guard=self.bubble_guard,
            trace_log=self.trace_log,
        )
        self.evaluator = QuartzOfflineEvalService()

    def _select_candidate_sku(
        self,
        nominal_inch: int | None,
        target_grade_code: str,
        explicit_sku: str | None = None,
    ) -> dict[str, Any]:
        if explicit_sku and explicit_sku in self.skus_by_id:
            return self.skus_by_id[explicit_sku]
        for sku in self.catalog.get("crucible_skus", []):
            if (nominal_inch is None or int(sku["nominal_inch"]) == nominal_inch) and sku["grade_code"] == target_grade_code:
                return sku
        for sku in self.catalog.get("crucible_skus", []):
            if nominal_inch is not None and int(sku["nominal_inch"]) == nominal_inch:
                return sku
        return self.catalog["crucible_skus"][0]

    def resolve_query(
        self,
        raw_query: str,
        furnace_line: str = "CZ-LINE-A1",
        process_type: str = "TOPCON_N_TYPE",
        at_utc: str | None = None,
        candidate_sku_id: str | None = None,
        candidate_logits: list[float] | None = None,
    ) -> dict[str, Any]:
        """Run full query parsing, normalization, rewrite search, OOD gate, bubble guard, and trace logging."""
        eval_ts = at_utc or utc_now_iso()
        parsed = self.parser.parse(raw_query)
        has_domain_tokens = bool(parsed.extracted_purity_hints or parsed.extracted_bubble_hints)

        logits = candidate_logits if candidate_logits is not None else (
            [8.5, 2.0, -3.5, -9.0] if has_domain_tokens else [-4.0, -4.3, -4.6, -5.0]
        )
        prob_result = self.prob_cal.evaluate(
            logits=logits,
            has_crucible_domain_tokens=has_domain_tokens,
            raise_on_ood=False,
        )

        if parsed.status_code == "EMPTY_QUERY":
            receipt = self.trace_log.append_receipt(
                raw_query=raw_query,
                canonical_spec="EMPTY",
                decision="REJECT_EMPTY",
                block_reason="EMPTY_QUERY",
                payload={"parsed": parsed.to_dict()},
            )
            return {
                "decision": "REJECT_EMPTY",
                "reason_code": "EMPTY_QUERY",
                "parsed": parsed.to_dict(),
                "calibration": prob_result.to_dict(),
                "trace_receipt": receipt.to_dict(),
            }

        if prob_result.is_ood:
            receipt = self.trace_log.append_receipt(
                raw_query=raw_query,
                canonical_spec="OOD_REJECTED",
                decision="REJECT_OOD",
                block_reason=prob_result.reason_code,
                payload={"parsed": parsed.to_dict(), "calibration": prob_result.to_dict()},
            )
            return {
                "decision": "REJECT_OOD",
                "reason_code": prob_result.reason_code,
                "parsed": parsed.to_dict(),
                "calibration": prob_result.to_dict(),
                "trace_receipt": receipt.to_dict(),
            }

        norm_spec = self.normalizer.normalize(
            diameter_value=parsed.extracted_diameter_value,
            diameter_unit=parsed.extracted_diameter_unit,
            purity_hints=parsed.extracted_purity_hints,
        )
        if not norm_spec.is_valid:
            receipt = self.trace_log.append_receipt(
                raw_query=raw_query,
                canonical_spec=f"INVALID-{norm_spec.status_code}",
                decision="BLOCK_INVALID_SPEC",
                block_reason=norm_spec.status_code,
                payload={"parsed": parsed.to_dict(), "normalized_spec": norm_spec.to_dict()},
            )
            return {
                "decision": "BLOCK_INVALID_SPEC",
                "reason_code": norm_spec.status_code,
                "parsed": parsed.to_dict(),
                "normalized_spec": norm_spec.to_dict(),
                "calibration": prob_result.to_dict(),
                "trace_receipt": receipt.to_dict(),
            }

        seeds = list(parsed.extracted_purity_hints) + list(parsed.extracted_bubble_hints)
        if not seeds:
            seeds = [norm_spec.target_grade.grade_code]

        rewrite_report = self.syn_graph.rewrite_terms(
            seed_terms=seeds,
            min_purity_rank=norm_spec.target_grade.purity_rank,
            requested_inch=norm_spec.nominal_inch,
        )

        sku = self._select_candidate_sku(
            nominal_inch=norm_spec.nominal_inch,
            target_grade_code=norm_spec.target_grade.grade_code,
            explicit_sku=candidate_sku_id,
        )
        guard_verdict = self.bubble_guard.check_sku_guard(
            furnace_line=furnace_line,
            process_type=process_type,
            candidate_sku=sku,
            requested_inch=norm_spec.nominal_inch,
            requested_min_purity_rank=norm_spec.target_grade.purity_rank,
            at_utc=eval_ts,
        )
        impurity_check = self.normalizer.verify_lot_compatibility(
            target_spec=norm_spec,
            lot_hydroxyl_ppm=sku["hydroxyl_ppm"],
            lot_al_ppm=sku["al_ppm"],
            lot_ca_ppm=sku["ca_ppm"],
            lot_fe_ppm=sku["fe_ppm"],
        )

        overall_allowed = guard_verdict.allowed and impurity_check.compatible
        if overall_allowed:
            decision = "ALLOW_REWRITE"
            reason_code = "OK_MATCHED"
        else:
            decision = "INTERCEPT_SUBSTITUTION"
            reason_code = (
                guard_verdict.decision
                if not guard_verdict.allowed
                else impurity_check.reason_codes[0]
            )

        canonical_spec = (
            f"{norm_spec.nominal_inch}in-{norm_spec.target_grade.grade_code}-"
            f"OH<={norm_spec.target_grade.max_hydroxyl_ppm}ppm"
        )
        receipt = self.trace_log.append_receipt(
            raw_query=raw_query,
            canonical_spec=canonical_spec,
            decision=decision,
            block_reason=reason_code,
            payload={
                "rewrite_graph": rewrite_report.to_dict(),
                "bubble_guard": guard_verdict.to_dict(),
                "impurity_check": impurity_check.to_dict(),
            },
        )
        return {
            "decision": decision,
            "reason_code": reason_code,
            "canonical_spec": canonical_spec,
            "parsed": parsed.to_dict(),
            "normalized_spec": norm_spec.to_dict(),
            "rewrite_graph": rewrite_report.to_dict(),
            "bubble_guard": guard_verdict.to_dict(),
            "impurity_check": impurity_check.to_dict(),
            "calibration": prob_result.to_dict(),
            "trace_receipt": receipt.to_dict(),
        }

    def run_demo_suite(self) -> dict[str, Any]:
        """Execute representative sample queries and verify end-to-end ledger integrity."""
        sample_path = default_repo_root() / "sample_data" / "crucible_queries_dirty.json"
        data = load_json_config(sample_path)
        results = []
        for item in data["cases"]:
            res = self.resolve_query(
                raw_query=item["raw_query"],
                furnace_line=item["furnace_line"],
                process_type=item["process_type"],
                at_utc=item["at_utc"],
                candidate_sku_id=item.get("candidate_sku"),
                candidate_logits=item.get("candidate_logits"),
            )
            results.append(
                {
                    "case_id": item["case_id"],
                    "decision": res["decision"],
                    "reason_code": res["reason_code"],
                    "canonical_spec": res.get("canonical_spec"),
                }
            )
        eval_path = default_repo_root() / "sample_data" / "eval_relevance_cases.json"
        eval_data = load_json_config(eval_path)
        eval_cases = [EvalQueryCase.from_dict(r) for r in eval_data["records"]]
        eval_metrics = self.evaluator.evaluate_suite(eval_cases, k=int(eval_data.get("k", 3)))
        integrity = self.trace_log.verify_integrity()
        return {
            "query_results": results,
            "offline_eval": eval_metrics.to_dict(),
            "trace_integrity": integrity.to_dict(),
            "dict_status": self.rollout.status(),
        }

    def run_degraded_suite(self) -> dict[str, Any]:
        """Demonstrate handling of dirty inputs, cyclic aliases, stale locks, overlap, and empty eval."""
        releases = load_json_config(default_repo_root() / "sample_data" / "bubble_dict_releases.json")[
            "rollout_scenarios"
        ]
        # 1. Publish v2 strict TOPCon policy
        rel_v2 = releases[0]
        v2_receipt = self.rollout.publish(
            DictPublishRequest(
                expected_version=self.ledger.get_active_snapshot().version_id,
                version_tag=f"{rel_v2['version_tag']}-{utc_now_iso()}",
                effective_start_utc=rel_v2["effective_start_utc"],
                effective_end_utc=rel_v2["effective_end_utc"],
                bubble_rules=rel_v2["bubble_rules"],
                synonym_edges=rel_v2["synonym_edges"],
                actor=rel_v2["actor"],
            )
        )

        # 2. Stale optimistic lock attempt
        stale_lock_code = "NONE"
        try:
            self.rollout.publish(
                DictPublishRequest(
                    expected_version=v2_receipt.previous_version,
                    version_tag="v-stale-attempt",
                    effective_start_utc="2027-01-01T00:00:00Z",
                    effective_end_utc="2027-02-01T00:00:00Z",
                    bubble_rules=rel_v2["bubble_rules"],
                    synonym_edges=rel_v2["synonym_edges"],
                )
            )
        except OptimisticLockConflictError as exc:
            stale_lock_code = exc.reason_code

        # 3. Overlapping half-open window rejection (without superseding)
        overlap_code = "NONE"
        rel_overlap = releases[2]
        try:
            self.rollout.publish(
                DictPublishRequest(
                    expected_version=v2_receipt.new_version,
                    version_tag=f"{rel_overlap['version_tag']}-{utc_now_iso()}",
                    effective_start_utc=rel_overlap["effective_start_utc"],
                    effective_end_utc=rel_overlap["effective_end_utc"],
                    bubble_rules=rel_overlap["bubble_rules"],
                    synonym_edges=rel_overlap["synonym_edges"],
                    supersede_active=False,
                )
            )
        except WindowOverlapError as exc:
            overlap_code = exc.reason_code

        # 4. Rollback to v1
        rb_receipt = self.rollout.rollback(
            DictRollbackRequest(
                expected_version=v2_receipt.new_version,
                target_version=v2_receipt.previous_version,
                actor="qa_verifier",
                reason="degraded_suite_check",
            )
        )

        # 5. Empty relevant ground truth eval safety
        empty_eval = self.evaluator.evaluate_suite(
            [EvalQueryCase(query_id="EMPTY-1", predicted_ids=("QC-32-SYN-ULOH-B0",), relevant_ids=())],
            k=3,
        )

        # 6. Dirty query + OOD query
        dirty_res = self.resolve_query(
            raw_query="\ufeff３２″\u200b　高纯内层\u00a0低羟\u200d电弧少泡 813mm",
            furnace_line="CZ-LINE-B2",
            process_type="TOPCON_N_TYPE",
            at_utc="2026-06-15T09:15:00Z",
            candidate_sku_id="QC-32-SYN-LOH-B1",
            candidate_logits=[480.0, 472.0, -490.0, -500.0],
        )
        ood_res = self.resolve_query(
            raw_query="石墨保温毡 导流筒",
            furnace_line="CZ-LINE-A1",
            process_type="TOPCON_N_TYPE",
            at_utc="2026-06-15T09:15:00Z",
            candidate_logits=[-4.2, -4.5, -4.8, -5.1],
        )

        return {
            "v2_publish_version": v2_receipt.new_version,
            "stale_lock_rejected": stale_lock_code,
            "window_overlap_rejected": overlap_code,
            "rollback_version": rb_receipt.new_version,
            "empty_eval_status": empty_eval.status_code,
            "dirty_extreme_logits_decision": dirty_res["decision"],
            "ood_decision": ood_res["decision"],
            "ood_reason": ood_res["reason_code"],
            "trace_valid": self.trace_log.verify_integrity().valid,
        }
