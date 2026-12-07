"""SQLite WAL optimistic-lock dictionary rollout and downstream invalidation propagation."""

from __future__ import annotations

from typing import Any

from quartz_crucible_query.bubble_tier_guard.service import BubbleTierGuardService
from quartz_crucible_query.crucible_trace_log.service import CrucibleTraceLogService
from quartz_crucible_query.quartz_dict_rollout.contracts import (
    DictPublishRequest,
    DictRollbackRequest,
    DictRolloutReceipt,
)
from quartz_crucible_query.quartz_syn_graph.service import QuartzSynGraphService
from quartz_crucible_query.wal_ledger import (
    CrucibleQueryError,
    OptimisticLockConflictError,
    WalLedger,
    WindowOverlapError,
    canonical_json,
    compute_dict_config_hash,
    utc_now_iso,
)


class QuartzDictRolloutService:
    """Manage atomic dictionary rollouts/rollbacks with WAL optimistic locks and cache propagation."""

    def __init__(
        self,
        ledger: WalLedger,
        syn_graph: QuartzSynGraphService,
        bubble_guard: BubbleTierGuardService,
        trace_log: CrucibleTraceLogService,
    ) -> None:
        self.ledger = ledger
        self.syn_graph = syn_graph
        self.bubble_guard = bubble_guard
        self.trace_log = trace_log

    def publish(self, request: DictPublishRequest) -> DictRolloutReceipt:
        """Publish a new dictionary version under WAL optimistic lock and invalidate downstream."""
        candidate_window = self.bubble_guard.build_window(
            request.version_tag,
            request.effective_start_utc,
            request.effective_end_utc,
        )
        new_hash = compute_dict_config_hash(
            bubble_rules=request.bubble_rules,
            synonym_edges=request.synonym_edges,
            effective_start_utc=request.effective_start_utc,
            effective_end_utc=request.effective_end_utc,
        )
        now = utc_now_iso()

        with self.ledger.connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                head = conn.execute("SELECT current_version FROM rollout_head WHERE id = 1;").fetchone()
                if head is None:
                    raise CrucibleQueryError("MISSING_ROLLOUT_HEAD", "rollout_head is not initialized.")
                current_version = int(head["current_version"])
                if current_version != request.expected_version:
                    raise OptimisticLockConflictError(request.expected_version, current_version)

                # Validate non-overlapping half-open windows against active non-superseded editions
                rows = conn.execute(
                    """
                    SELECT version_id, version_tag, effective_start_utc, effective_end_utc, status
                    FROM dict_rollout_versions
                    WHERE status IN ('ACTIVE', 'STAGED');
                    """
                ).fetchall()
                existing_windows = []
                for r in rows:
                    if request.supersede_active and int(r["version_id"]) == current_version:
                        continue
                    existing_windows.append(
                        self.bubble_guard.build_window(
                            str(r["version_tag"]),
                            str(r["effective_start_utc"]),
                            str(r["effective_end_utc"]),
                        )
                    )
                overlap_report = self.bubble_guard.validate_non_overlapping_windows(
                    candidate_window, existing_windows
                )
                if not overlap_report.valid:
                    raise WindowOverlapError(
                        overlap_report.message,
                        {"conflicting_pairs": [list(p) for p in overlap_report.conflicting_pairs]},
                    )

                if request.supersede_active:
                    conn.execute(
                        "UPDATE dict_rollout_versions SET status = 'SUPERSEDED' WHERE version_id = ?;",
                        (current_version,),
                    )

                cursor = conn.execute(
                    """
                    INSERT INTO dict_rollout_versions (
                        version_tag, config_hash, effective_start_utc, effective_end_utc,
                        bubble_rules_json, synonym_rules_json, status, created_by, created_at_utc, note
                    ) VALUES (?, ?, ?, ?, ?, ?, 'ACTIVE', ?, ?, ?);
                    """,
                    (
                        request.version_tag,
                        new_hash,
                        request.effective_start_utc,
                        request.effective_end_utc,
                        canonical_json(request.bubble_rules),
                        canonical_json(request.synonym_edges),
                        request.actor,
                        now,
                        request.note,
                    ),
                )
                new_version = int(cursor.lastrowid)
                conn.execute(
                    """
                    UPDATE rollout_head
                    SET current_version = ?, active_config_hash = ?, updated_at_utc = ?
                    WHERE id = 1;
                    """,
                    (new_version, new_hash, now),
                )
                conn.execute("COMMIT;")
            except Exception:
                conn.execute("ROLLBACK;")
                raise

        propagated = self._propagate_invalidation(new_hash, new_version)
        return DictRolloutReceipt(
            action="PUBLISH",
            previous_version=current_version,
            new_version=new_version,
            version_tag=request.version_tag,
            config_hash=new_hash,
            effective_start_utc=request.effective_start_utc,
            effective_end_utc=request.effective_end_utc,
            propagated_modules=propagated,
            module_epochs=self.ledger.get_module_epochs(),
            status_code="OK_PUBLISHED",
        )

    def rollback(self, request: DictRollbackRequest) -> DictRolloutReceipt:
        """Roll back to a prior dictionary edition while maintaining monotonic version IDs."""
        now = utc_now_iso()
        with self.ledger.connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                head = conn.execute("SELECT current_version FROM rollout_head WHERE id = 1;").fetchone()
                if head is None:
                    raise CrucibleQueryError("MISSING_ROLLOUT_HEAD", "rollout_head is not initialized.")
                current_version = int(head["current_version"])
                if current_version != request.expected_version:
                    raise OptimisticLockConflictError(request.expected_version, current_version)

                target_row = conn.execute(
                    "SELECT * FROM dict_rollout_versions WHERE version_id = ?;",
                    (request.target_version,),
                ).fetchone()
                if target_row is None:
                    raise CrucibleQueryError(
                        "TARGET_VERSION_NOT_FOUND",
                        f"Target version {request.target_version} does not exist.",
                        {"target_version": request.target_version},
                    )
                if request.target_version >= current_version:
                    raise CrucibleQueryError(
                        "INVALID_ROLLBACK_TARGET",
                        f"Rollback target {request.target_version} must precede current version {current_version}.",
                    )

                conn.execute(
                    "UPDATE dict_rollout_versions SET status = 'ROLLED_BACK' WHERE version_id = ?;",
                    (current_version,),
                )
                restored_hash = str(target_row["config_hash"])
                rollback_tag = f"{target_row['version_tag']}-rb-{current_version}"
                cursor = conn.execute(
                    """
                    INSERT INTO dict_rollout_versions (
                        version_tag, config_hash, effective_start_utc, effective_end_utc,
                        bubble_rules_json, synonym_rules_json, status, created_by, created_at_utc, note
                    ) VALUES (?, ?, ?, ?, ?, ?, 'ACTIVE', ?, ?, ?);
                    """,
                    (
                        rollback_tag,
                        restored_hash,
                        str(target_row["effective_start_utc"]),
                        str(target_row["effective_end_utc"]),
                        str(target_row["bubble_rules_json"]),
                        str(target_row["synonym_rules_json"]),
                        request.actor,
                        now,
                        f"Rollback from v{current_version} to v{request.target_version}: {request.reason}",
                    ),
                )
                new_version = int(cursor.lastrowid)
                conn.execute(
                    """
                    UPDATE rollout_head
                    SET current_version = ?, active_config_hash = ?, updated_at_utc = ?
                    WHERE id = 1;
                    """,
                    (new_version, restored_hash, now),
                )
                conn.execute("COMMIT;")
            except Exception:
                conn.execute("ROLLBACK;")
                raise

        propagated = self._propagate_invalidation(restored_hash, new_version)
        return DictRolloutReceipt(
            action="ROLLBACK",
            previous_version=current_version,
            new_version=new_version,
            version_tag=rollback_tag,
            config_hash=restored_hash,
            effective_start_utc=str(target_row["effective_start_utc"]),
            effective_end_utc=str(target_row["effective_end_utc"]),
            propagated_modules=propagated,
            module_epochs=self.ledger.get_module_epochs(),
            status_code="OK_ROLLED_BACK",
        )

    def _propagate_invalidation(self, config_hash: str, version_id: int) -> tuple[str, ...]:
        """Propagate config_hash invalidation to quartz_syn_graph, bubble_tier_guard, crucible_trace_log."""
        self.syn_graph.invalidate_for_config(config_hash, version_id)
        self.bubble_guard.invalidate_for_config(config_hash, version_id)
        self.trace_log.invalidate_for_config(config_hash, version_id)
        return ("quartz_syn_graph", "bubble_tier_guard", "crucible_trace_log")

    def status(self) -> dict[str, Any]:
        """Return current active edition, full version history, and downstream module epochs."""
        active = self.ledger.get_active_snapshot()
        history = [
            {
                "version_id": item.version_id,
                "version_tag": item.version_tag,
                "config_hash": item.config_hash,
                "status": item.status,
                "effective_start_utc": item.effective_start_utc,
                "effective_end_utc": item.effective_end_utc,
                "created_by": item.created_by,
            }
            for item in self.ledger.list_versions()
        ]
        return {
            "active_version": active.version_id,
            "active_tag": active.version_tag,
            "active_config_hash": active.config_hash,
            "effective_start_utc": active.effective_start_utc,
            "effective_end_utc": active.effective_end_utc,
            "module_epochs": self.ledger.get_module_epochs(),
            "versions": history,
        }
