"""Tamper-evident hash chain persistence and atomic JSON snapshot export service."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

from quartz_crucible_query.crucible_trace_log.contracts import (
    TraceIntegrityReport,
    TraceReceipt,
)
from quartz_crucible_query.wal_ledger import (
    WalLedger,
    canonical_json,
    canonical_sha256,
    utc_now_iso,
    write_atomic_json,
)


class CrucibleTraceLogService:
    """Record rewrite graphs and inner-layer interception orders with SHA-256 chain verification."""

    def __init__(self, ledger: WalLedger, export_path: str | Path | None = None) -> None:
        self.ledger = ledger
        self.export_path = Path(export_path) if export_path else None
        snap = self.ledger.get_active_snapshot()
        self._active_config_hash = snap.config_hash
        self._active_dict_version = snap.version_id
        self.invalidation_events: list[tuple[str, int]] = []

    @property
    def active_config_hash(self) -> str:
        """Return currently bound configuration hash."""
        return self._active_config_hash

    def invalidate_for_config(self, new_config_hash: str, dict_version: int) -> None:
        """Update active ledger epoch when dictionary edition changes."""
        self._active_config_hash = new_config_hash
        self._active_dict_version = dict_version
        self.invalidation_events.append((new_config_hash, dict_version))
        self.ledger.record_module_epoch("crucible_trace_log", new_config_hash, dict_version)

    @staticmethod
    def _compute_record_hash(
        trace_id: str,
        config_hash: str,
        dict_version: int,
        raw_query: str,
        canonical_spec: str,
        decision: str,
        block_reason: str,
        payload_json: str,
        prev_hash: str,
        created_at_utc: str,
    ) -> str:
        return canonical_sha256(
            {
                "trace_id": trace_id,
                "config_hash": config_hash,
                "dict_version": dict_version,
                "raw_query": raw_query,
                "canonical_spec": canonical_spec,
                "decision": decision,
                "block_reason": block_reason,
                "payload_json": payload_json,
                "prev_hash": prev_hash,
                "created_at_utc": created_at_utc,
            }
        )

    def append_receipt(
        self,
        raw_query: str,
        canonical_spec: str,
        decision: str,
        block_reason: str,
        payload: dict[str, Any],
        trace_id: str | None = None,
    ) -> TraceReceipt:
        """Append a tamper-evident trace receipt inside an immediate WAL transaction."""
        snap = self.ledger.get_active_snapshot()
        self._active_config_hash = snap.config_hash
        self._active_dict_version = snap.version_id
        tid = trace_id or f"tr-{uuid.uuid4().hex[:12]}"
        payload_json = canonical_json(payload)
        created_at = utc_now_iso()

        with self.ledger.connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                last_row = conn.execute(
                    "SELECT record_hash FROM trace_audit_chain ORDER BY seq_id DESC LIMIT 1;"
                ).fetchone()
                prev_hash = str(last_row["record_hash"]) if last_row else "GENESIS"
                record_hash = self._compute_record_hash(
                    trace_id=tid,
                    config_hash=snap.config_hash,
                    dict_version=snap.version_id,
                    raw_query=raw_query,
                    canonical_spec=canonical_spec,
                    decision=decision,
                    block_reason=block_reason,
                    payload_json=payload_json,
                    prev_hash=prev_hash,
                    created_at_utc=created_at,
                )
                cursor = conn.execute(
                    """
                    INSERT INTO trace_audit_chain (
                        trace_id, config_hash, dict_version, raw_query, canonical_spec,
                        decision, block_reason, payload_json, prev_hash, record_hash, created_at_utc
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                    """,
                    (
                        tid,
                        snap.config_hash,
                        snap.version_id,
                        raw_query,
                        canonical_spec,
                        decision,
                        block_reason,
                        payload_json,
                        prev_hash,
                        record_hash,
                        created_at,
                    ),
                )
                seq_id = int(cursor.lastrowid)
                conn.execute("COMMIT;")
            except Exception:
                conn.execute("ROLLBACK;")
                raise

        receipt = TraceReceipt(
            seq_id=seq_id,
            trace_id=tid,
            config_hash=snap.config_hash,
            dict_version=snap.version_id,
            raw_query=raw_query,
            canonical_spec=canonical_spec,
            decision=decision,
            block_reason=block_reason,
            prev_hash=prev_hash,
            record_hash=record_hash,
            created_at_utc=created_at,
            stale_against_active=False,
        )
        if self.export_path is not None:
            self.export_snapshot_atomic(self.export_path)
        return receipt

    def list_receipts(self, limit: int = 100) -> list[TraceReceipt]:
        """Return recent audit receipts annotated with active config_hash staleness."""
        snap = self.ledger.get_active_snapshot()
        with self.ledger.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM trace_audit_chain ORDER BY seq_id ASC LIMIT ?;",
                (int(limit),),
            ).fetchall()
        return [
            TraceReceipt(
                seq_id=int(r["seq_id"]),
                trace_id=str(r["trace_id"]),
                config_hash=str(r["config_hash"]),
                dict_version=int(r["dict_version"]),
                raw_query=str(r["raw_query"]),
                canonical_spec=str(r["canonical_spec"]),
                decision=str(r["decision"]),
                block_reason=str(r["block_reason"]),
                prev_hash=str(r["prev_hash"]),
                record_hash=str(r["record_hash"]),
                created_at_utc=str(r["created_at_utc"]),
                stale_against_active=(str(r["config_hash"]) != snap.config_hash),
            )
            for r in rows
        ]

    def verify_integrity(self) -> TraceIntegrityReport:
        """Replay SHA-256 links over all ledger rows and detect tampering or broken predecessors."""
        snap = self.ledger.get_active_snapshot()
        with self.ledger.connect() as conn:
            rows = conn.execute("SELECT * FROM trace_audit_chain ORDER BY seq_id ASC;").fetchall()

        expected_prev = "GENESIS"
        broken: list[int] = []
        stale_count = 0

        for row in rows:
            seq_id = int(row["seq_id"])
            if str(row["config_hash"]) != snap.config_hash:
                stale_count += 1
            recomputed = self._compute_record_hash(
                trace_id=str(row["trace_id"]),
                config_hash=str(row["config_hash"]),
                dict_version=int(row["dict_version"]),
                raw_query=str(row["raw_query"]),
                canonical_spec=str(row["canonical_spec"]),
                decision=str(row["decision"]),
                block_reason=str(row["block_reason"]),
                payload_json=str(row["payload_json"]),
                prev_hash=str(row["prev_hash"]),
                created_at_utc=str(row["created_at_utc"]),
            )
            if str(row["prev_hash"]) != expected_prev or str(row["record_hash"]) != recomputed:
                broken.append(seq_id)
            expected_prev = str(row["record_hash"])

        valid = len(broken) == 0
        return TraceIntegrityReport(
            valid=valid,
            total_records=len(rows),
            active_config_hash=snap.config_hash,
            active_dict_version=snap.version_id,
            stale_record_count=stale_count,
            broken_seq_ids=tuple(broken),
            reason_code="OK_CHAIN_INTACT" if valid else "ERR_TAMPERED_LEDGER",
        )

    def export_snapshot_atomic(self, target_path: str | Path) -> Path:
        """Atomically persist full ledger and integrity report to JSON."""
        receipts = [r.to_dict() for r in self.list_receipts(limit=10000)]
        integrity = self.verify_integrity().to_dict()
        snapshot_doc = {
            "exported_at_utc": utc_now_iso(),
            "integrity": integrity,
            "receipts": receipts,
        }
        return write_atomic_json(target_path, snapshot_doc)

    def load_exported_snapshot(self, target_path: str | Path) -> dict[str, Any]:
        """Read back an atomically persisted JSON snapshot."""
        with Path(target_path).open("r", encoding="utf-8") as handle:
            return json.load(handle)
