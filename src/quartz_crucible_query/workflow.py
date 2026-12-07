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
    canonical_json,
    canonical_sha256,
    default_repo_root,
    load_json_config,
    utc_now_iso,
)

UNCONFIRMED_PROCESS = "UNCONFIRMED"
_KNOWN_PROCESS_TYPES = frozenset(
    {"TOPCON_N_TYPE", "HJT_HIGH_LIFE", "PERC_STD", "RECHARGE_CZ"}
)
_PROCESS_HINT_TO_CODE = {
    "TOPCON_N_TYPE": "TOPCON_N_TYPE",
    "HJT_HIGH_LIFE": "HJT_HIGH_LIFE",
    "PERC_STD": "PERC_STD",
}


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

    def _skus_matching_diameter(self, nominal_inch: int | None) -> list[dict[str, Any]]:
        """Return catalog SKUs sharing the requested nominal diameter, ordered deterministically."""
        if nominal_inch is None:
            return list(self.catalog.get("crucible_skus", []))
        return [
            sku
            for sku in self.catalog.get("crucible_skus", [])
            if int(sku["nominal_inch"]) == nominal_inch
        ]

    @staticmethod
    def _resolve_process_type(process_type: str | None, parsed: Any) -> tuple[str, bool]:
        """Decide the effective process and whether the caller explicitly confirmed one."""
        if process_type and str(process_type).strip().upper() in _KNOWN_PROCESS_TYPES:
            return str(process_type).strip().upper(), True
        for hint in getattr(parsed, "extracted_process_hints", ()):
            mapped = _PROCESS_HINT_TO_CODE.get(hint)
            if mapped in _KNOWN_PROCESS_TYPES:
                return mapped, True
        return UNCONFIRMED_PROCESS, False

    def _idempotency_key(
        self,
        raw_query: str,
        furnace_line: str,
        process_type: str,
        at_utc: str,
        candidate_sku_id: str | None,
        candidate_logits: list[float] | None,
    ) -> str:
        """Build a deterministic key covering the full query and its effective evaluation conditions."""
        snap = self.ledger.get_active_snapshot()
        payload = {
            "raw_query": raw_query,
            "furnace_line": furnace_line,
            "process_type": process_type,
            "at_utc": at_utc,
            "candidate_sku_id": candidate_sku_id,
            "candidate_logits": list(candidate_logits) if candidate_logits is not None else None,
            "dict_version": snap.version_id,
            "config_hash": snap.config_hash,
        }
        return canonical_sha256(payload)

    @staticmethod
    def _has_domain_evidence(parsed: Any) -> bool:
        """A recognized diameter alone is legitimate crucible lookup evidence, not OOD."""
        return bool(
            parsed.extracted_purity_hints
            or parsed.extracted_bubble_hints
            or parsed.diameter_mentions
        )

    @staticmethod
    def _annotate_replay(result: dict[str, Any], replay: dict[str, Any]) -> dict[str, Any]:
        result = dict(result)
        result["idempotent_replay"] = True
        result["idempotency_key"] = replay["idempotency_key"]
        if "trace_receipt" in result and isinstance(result["trace_receipt"], dict):
            result["trace_receipt"] = dict(result["trace_receipt"])
            result["trace_receipt"]["replayed"] = True
        return result

    def resolve_query(
        self,
        raw_query: str,
        furnace_line: str = "CZ-LINE-A1",
        process_type: str = "TOPCON_N_TYPE",
        at_utc: str | None = None,
        candidate_sku_id: str | None = None,
        candidate_logits: list[float] | None = None,
    ) -> dict[str, Any]:
        """Run full query parsing, normalization, rewrite search, OOD gate, bubble guard, and trace logging.

        Idempotent: an identical query under identical effective conditions (active dictionary
        version, furnace line, process, evaluation instant, candidate inputs) replays the stored
        conclusion without appending a second trace receipt.
        """
        parsed_first = self.parser.parse(raw_query)
        effective_process, process_confirmed = self._resolve_process_type(process_type, parsed_first)
        eval_ts = at_utc or utc_now_iso()
        idempotency_key = self._idempotency_key(
            raw_query=raw_query,
            furnace_line=furnace_line,
            process_type=effective_process,
            at_utc=eval_ts,
            candidate_sku_id=candidate_sku_id,
            candidate_logits=candidate_logits,
        )
        replay = self.ledger.find_idempotent_replay(idempotency_key)
        if replay is not None:
            cached = json.loads(replay["result_json"])
            return self._annotate_replay(cached, replay)

        result = self._resolve_query_once(
            parsed=parsed_first,
            raw_query=raw_query,
            furnace_line=furnace_line,
            effective_process=effective_process,
            process_confirmed=process_confirmed,
            eval_ts=eval_ts,
            candidate_sku_id=candidate_sku_id,
            candidate_logits=candidate_logits,
        )
        self.ledger.store_idempotent_replay(
            idempotency_key=idempotency_key,
            dict_version=self.ledger.get_active_snapshot().version_id,
            decision=str(result.get("decision", "UNKNOWN")),
            result_json=canonical_json(result),
            trace_seq_id=(
                result["trace_receipt"]["seq_id"]
                if isinstance(result.get("trace_receipt"), dict) and "seq_id" in result["trace_receipt"]
                else None
            ),
        )
        result = dict(result)
        result["idempotent_replay"] = False
        result["idempotency_key"] = idempotency_key
        return result

    def _record_and_return(
        self,
        *,
        raw_query: str,
        canonical_spec: str,
        decision: str,
        block_reason: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        receipt = self.trace_log.append_receipt(
            raw_query=raw_query,
            canonical_spec=canonical_spec,
            decision=decision,
            block_reason=block_reason,
            payload=payload,
        )
        body: dict[str, Any] = {
            "decision": decision,
            "reason_code": block_reason,
            "canonical_spec": canonical_spec,
            "trace_receipt": receipt.to_dict(),
        }
        body.update(payload)
        return body

    def _resolve_query_once(
        self,
        *,
        parsed: Any,
        raw_query: str,
        furnace_line: str,
        effective_process: str,
        process_confirmed: bool,
        eval_ts: str,
        candidate_sku_id: str | None,
        candidate_logits: list[float] | None,
    ) -> dict[str, Any]:
        has_domain_tokens = self._has_domain_evidence(parsed)
        size_only = bool(parsed.diameter_mentions) and not (
            parsed.extracted_purity_hints or parsed.extracted_bubble_hints
        )

        logits = candidate_logits if candidate_logits is not None else (
            [8.5, 2.0, -3.5, -9.0] if has_domain_tokens else [-4.0, -4.3, -4.6, -5.0]
        )
        prob_result = self.prob_cal.evaluate(
            logits=logits,
            has_crucible_domain_tokens=has_domain_tokens,
            raise_on_ood=False,
        )

        if parsed.status_code == "EMPTY_QUERY":
            return self._record_and_return(
                raw_query=raw_query,
                canonical_spec="EMPTY",
                decision="REJECT_EMPTY",
                block_reason="EMPTY_QUERY",
                payload={"parsed": parsed.to_dict(), "calibration": prob_result.to_dict()},
            )

        if prob_result.is_ood:
            return self._record_and_return(
                raw_query=raw_query,
                canonical_spec="OOD_REJECTED",
                decision="REJECT_OOD",
                block_reason=prob_result.reason_code,
                payload={"parsed": parsed.to_dict(), "calibration": prob_result.to_dict()},
            )

        norm_spec = self.normalizer.normalize(
            diameter_value=parsed.extracted_diameter_value,
            diameter_unit=parsed.extracted_diameter_unit,
            purity_hints=parsed.extracted_purity_hints,
            diameter_mentions=parsed.diameter_mentions,
        )
        if not norm_spec.is_valid:
            if norm_spec.status_code == "DIAMETER_UNIT_CONFLICT":
                return self._record_and_return(
                    raw_query=raw_query,
                    canonical_spec=f"INVALID-{norm_spec.status_code}",
                    decision="BLOCK_DIAMETER_CONFLICT",
                    block_reason="DIAMETER_UNIT_CONFLICT",
                    payload={
                        "parsed": parsed.to_dict(),
                        "normalized_spec": norm_spec.to_dict(),
                        "calibration": prob_result.to_dict(),
                        "diameter_conflicts": [c.to_dict() for c in norm_spec.diameter_conflicts],
                    },
                )
            return self._record_and_return(
                raw_query=raw_query,
                canonical_spec=f"INVALID-{norm_spec.status_code}",
                decision="BLOCK_INVALID_SPEC",
                block_reason=norm_spec.status_code,
                payload={
                    "parsed": parsed.to_dict(),
                    "normalized_spec": norm_spec.to_dict(),
                    "calibration": prob_result.to_dict(),
                },
            )

        seeds = list(parsed.extracted_purity_hints) + list(parsed.extracted_bubble_hints)
        if not seeds:
            seeds = [norm_spec.target_grade.grade_code]

        rewrite_report = self.syn_graph.rewrite_terms(
            seed_terms=seeds,
            min_purity_rank=norm_spec.target_grade.purity_rank,
            requested_inch=norm_spec.nominal_inch,
        )

        # Size-only furnace lookup is legitimate, but recall stays diameter-scoped.
        # With an unconfirmed process the system decides: a single diameter candidate is
        # returned directly; multiple candidates trigger a clarifying question instead of
        # broad recall that could mix in unrelated material.
        if size_only and not process_confirmed:
            diameter_candidates = self._skus_matching_diameter(norm_spec.nominal_inch)
            candidate_catalog = [
                {
                    "sku_id": sku["sku_id"],
                    "nominal_inch": int(sku["nominal_inch"]),
                    "grade_code": sku["grade_code"],
                    "bubble_tier": sku["bubble_tier"],
                }
                for sku in diameter_candidates
            ]
            canonical_spec = (
                f"{norm_spec.nominal_inch}in-{norm_spec.target_grade.grade_code}-"
                f"OH<={norm_spec.target_grade.max_hydroxyl_ppm}ppm"
            )
            base_payload: dict[str, Any] = {
                "parsed": parsed.to_dict(),
                "normalized_spec": norm_spec.to_dict(),
                "rewrite_graph": rewrite_report.to_dict(),
                "calibration": prob_result.to_dict(),
                "candidate_catalog": candidate_catalog,
                "process_confirmed": False,
                "effective_process": effective_process,
                "size_only_lookup": True,
                "bubble_review_process": None,
            }
            if len(diameter_candidates) == 1:
                sku = diameter_candidates[0]
                impurity_check = self.normalizer.verify_lot_compatibility(
                    target_spec=norm_spec,
                    lot_hydroxyl_ppm=sku["hydroxyl_ppm"],
                    lot_al_ppm=sku["al_ppm"],
                    lot_ca_ppm=sku["ca_ppm"],
                    lot_fe_ppm=sku["fe_ppm"],
                )
                base_payload["impurity_check"] = impurity_check.to_dict()
                return self._record_and_return(
                    raw_query=raw_query,
                    canonical_spec=canonical_spec,
                    decision="RETURN_CANDIDATE",
                    block_reason="OK_SINGLE_DIAMETER_CANDIDATE",
                    payload=base_payload,
                )
            return self._record_and_return(
                raw_query=raw_query,
                canonical_spec=canonical_spec,
                decision="CLARIFY_PROCESS",
                block_reason="PROCESS_UNCONFIRMED_MULTIPLE_CANDIDATES",
                payload=base_payload,
            )

        sku = self._select_candidate_sku(
            nominal_inch=norm_spec.nominal_inch,
            target_grade_code=norm_spec.target_grade.grade_code,
            explicit_sku=candidate_sku_id,
        )
        guard_verdict = self.bubble_guard.check_sku_guard(
            furnace_line=furnace_line,
            process_type=effective_process,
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
        purity_alias_present = bool(parsed.extracted_purity_hints or parsed.extracted_bubble_hints)
        payload: dict[str, Any] = {
            "parsed": parsed.to_dict(),
            "normalized_spec": norm_spec.to_dict(),
            "rewrite_graph": rewrite_report.to_dict(),
            "bubble_guard": guard_verdict.to_dict(),
            "impurity_check": impurity_check.to_dict(),
            "calibration": prob_result.to_dict(),
            "process_confirmed": process_confirmed,
            "effective_process": effective_process,
            "size_only_lookup": size_only,
            "purity_alias_present": purity_alias_present,
            "bubble_review_process": effective_process,
        }
        if not purity_alias_present:
            payload["purity_default_note"] = (
                f"No purity colloquial name supplied; defaulted grade to "
                f"{norm_spec.target_grade.grade_code}; bubble review applied under process "
                f"{effective_process}."
            )
        return self._record_and_return(
            raw_query=raw_query,
            canonical_spec=canonical_spec,
            decision=decision,
            block_reason=reason_code,
            payload=payload,
        )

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
