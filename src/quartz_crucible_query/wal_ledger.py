"""SQLite WAL persistence ledger, optimistic locking, atomic JSON export, and policy loading."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class CrucibleQueryError(Exception):
    """Base error with machine-readable reason code for crucible query operations."""

    def __init__(self, reason_code: str, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.reason_code = reason_code
        self.message = message
        self.details = details or {}


class OptimisticLockConflictError(CrucibleQueryError):
    """Raised when a dictionary rollout or rollback presents a stale expected_version."""

    def __init__(self, expected_version: int, actual_version: int) -> None:
        super().__init__(
            "OPTIMISTIC_LOCK_CONFLICT",
            f"Expected dictionary version {expected_version}, but active version is {actual_version}.",
            {"expected_version": expected_version, "actual_version": actual_version},
        )


class StaleCacheConfigError(CrucibleQueryError):
    """Raised when a downstream module detects a mismatched active config_hash."""

    def __init__(self, module_name: str, cached_hash: str, active_hash: str) -> None:
        super().__init__(
            "STALE_CONFIG_HASH",
            f"Module {module_name} holds stale config_hash={cached_hash}, active={active_hash}.",
            {"module_name": module_name, "cached_hash": cached_hash, "active_hash": active_hash},
        )


class WindowOverlapError(CrucibleQueryError):
    """Raised when a dictionary rollout half-open UTC window overlaps an existing active window."""

    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__("BLOCK_WINDOW_OVERLAP", message, details)


class CyclicAliasError(CrucibleQueryError):
    """Raised when strict cycle detection rejects cyclic synonym edges."""

    def __init__(self, cycles: list[list[str]]) -> None:
        super().__init__(
            "CYCLIC_ALIAS_DETECTED",
            f"Detected {len(cycles)} strongly connected cycle(s) in synonym dictionary.",
            {"cycles": cycles},
        )


class OutOfDistributionQueryError(CrucibleQueryError):
    """Raised when strict OOD rejection refuses a non-crucible query."""

    def __init__(self, free_energy: float, threshold: float) -> None:
        super().__init__(
            "OOD_NON_CRUCIBLE_QUERY",
            f"Query rejected as out-of-distribution (free_energy={free_energy:.4f} > {threshold:.4f}).",
            {"free_energy": free_energy, "threshold": threshold},
        )


def utc_now_iso() -> str:
    """Return current UTC timestamp formatted with trailing Z."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def canonical_json(payload: Any) -> str:
    """Serialize payload deterministically for hashing and ledger verification."""
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def canonical_sha256(payload: Any) -> str:
    """Compute SHA-256 hex digest of deterministic JSON serialization."""
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


def write_atomic_json(target_path: str | Path, payload: Any) -> Path:
    """Atomically write JSON to target_path via same-directory temporary file, fsync, and os.replace."""
    dest = Path(target_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dest.name}.", suffix=".tmp", dir=str(dest.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(serialized)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, dest)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise
    return dest


def default_repo_root() -> Path:
    """Locate repository root from source layout."""
    return Path(__file__).resolve().parents[2]


def load_json_config(path: str | Path) -> dict[str, Any]:
    """Load JSON configuration file as dictionary."""
    with Path(path).open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in {path}")
    return data


@dataclass(frozen=True)
class ActiveDictionarySnapshot:
    """Immutable view of the currently active bubble and synonym dictionary edition."""

    version_id: int
    version_tag: str
    config_hash: str
    effective_start_utc: str
    effective_end_utc: str
    bubble_rules: dict[str, dict[str, str]]
    synonym_edges: list[dict[str, Any]]
    status: str
    created_by: str
    created_at_utc: str


class WalLedger:
    """SQLite WAL state store for dictionary versions, cache invalidation epochs, and audit chain."""

    def __init__(
        self,
        db_path: str | Path,
        catalog_path: str | Path | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.catalog_path = Path(catalog_path) if catalog_path else default_repo_root() / "configs" / "crucible_catalog.json"
        self._init_schema()
        self._seed_initial_edition_if_empty()

    def connect(self) -> sqlite3.Connection:
        """Open a SQLite connection configured with WAL journaling and row factory."""
        conn = sqlite3.connect(str(self.db_path), timeout=5.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA busy_timeout=5000;")
        return conn

    def _init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS dict_rollout_versions (
                    version_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    version_tag TEXT NOT NULL UNIQUE,
                    config_hash TEXT NOT NULL,
                    effective_start_utc TEXT NOT NULL,
                    effective_end_utc TEXT NOT NULL,
                    bubble_rules_json TEXT NOT NULL,
                    synonym_rules_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_by TEXT NOT NULL,
                    created_at_utc TEXT NOT NULL,
                    note TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS rollout_head (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    current_version INTEGER NOT NULL,
                    active_config_hash TEXT NOT NULL,
                    updated_at_utc TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS module_cache_epochs (
                    module_name TEXT PRIMARY KEY,
                    active_config_hash TEXT NOT NULL,
                    version_id INTEGER NOT NULL,
                    invalidated_at_utc TEXT NOT NULL,
                    invalidation_count INTEGER NOT NULL DEFAULT 1
                );

                CREATE TABLE IF NOT EXISTS trace_audit_chain (
                    seq_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    trace_id TEXT NOT NULL UNIQUE,
                    config_hash TEXT NOT NULL,
                    dict_version INTEGER NOT NULL,
                    raw_query TEXT NOT NULL,
                    canonical_spec TEXT NOT NULL,
                    decision TEXT NOT NULL,
                    block_reason TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    prev_hash TEXT NOT NULL,
                    record_hash TEXT NOT NULL,
                    created_at_utc TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS query_idempotency (
                    idempotency_key TEXT PRIMARY KEY,
                    dict_version INTEGER NOT NULL,
                    decision TEXT NOT NULL,
                    trace_seq_id INTEGER,
                    result_json TEXT NOT NULL,
                    created_at_utc TEXT NOT NULL
                );
                """
            )

    def _seed_initial_edition_if_empty(self) -> None:
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                head = conn.execute("SELECT current_version FROM rollout_head WHERE id = 1;").fetchone()
                if head is not None:
                    conn.execute("COMMIT;")
                    return
                catalog = load_json_config(self.catalog_path)
                seed = catalog["initial_dict_edition"]
                bubble_rules = seed["bubble_rules"]
                synonym_edges = seed["synonym_edges"]
                config_hash = compute_dict_config_hash(
                    bubble_rules=bubble_rules,
                    synonym_edges=synonym_edges,
                    effective_start_utc=seed["effective_start_utc"],
                    effective_end_utc=seed["effective_end_utc"],
                )
                now = utc_now_iso()
                cursor = conn.execute(
                    """
                    INSERT INTO dict_rollout_versions (
                        version_tag, config_hash, effective_start_utc, effective_end_utc,
                        bubble_rules_json, synonym_rules_json, status, created_by, created_at_utc, note
                    ) VALUES (?, ?, ?, ?, ?, ?, 'ACTIVE', 'system_seed', ?, 'Initial baseline dictionary');
                    """,
                    (
                        seed["version_tag"],
                        config_hash,
                        seed["effective_start_utc"],
                        seed["effective_end_utc"],
                        canonical_json(bubble_rules),
                        canonical_json(synonym_edges),
                        now,
                    ),
                )
                version_id = int(cursor.lastrowid)
                conn.execute(
                    """
                    INSERT INTO rollout_head (id, current_version, active_config_hash, updated_at_utc)
                    VALUES (1, ?, ?, ?);
                    """,
                    (version_id, config_hash, now),
                )
                for module_name in ("quartz_syn_graph", "bubble_tier_guard", "crucible_trace_log"):
                    conn.execute(
                        """
                        INSERT INTO module_cache_epochs (
                            module_name, active_config_hash, version_id, invalidated_at_utc, invalidation_count
                        ) VALUES (?, ?, ?, ?, 1);
                        """,
                        (module_name, config_hash, version_id, now),
                    )
                conn.execute("COMMIT;")
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def get_active_snapshot(self) -> ActiveDictionarySnapshot:
        """Fetch currently active dictionary snapshot from WAL head."""
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT v.*
                FROM rollout_head h
                JOIN dict_rollout_versions v ON v.version_id = h.current_version
                WHERE h.id = 1;
                """
            ).fetchone()
        if row is None:
            raise CrucibleQueryError("MISSING_ACTIVE_DICT", "No active dictionary snapshot in rollout_head.")
        return self._row_to_snapshot(row)

    def get_version_snapshot(self, version_id: int) -> ActiveDictionarySnapshot | None:
        """Fetch a specific dictionary edition by version_id."""
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM dict_rollout_versions WHERE version_id = ?;",
                (version_id,),
            ).fetchone()
        return self._row_to_snapshot(row) if row is not None else None

    def list_versions(self) -> list[ActiveDictionarySnapshot]:
        """List all recorded dictionary versions ordered by version_id ascending."""
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM dict_rollout_versions ORDER BY version_id ASC;").fetchall()
        return [self._row_to_snapshot(r) for r in rows]

    def get_module_epochs(self) -> dict[str, dict[str, Any]]:
        """Read current propagation epochs for version-sensitive downstream modules."""
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM module_cache_epochs ORDER BY module_name ASC;").fetchall()
        return {
            str(r["module_name"]): {
                "active_config_hash": str(r["active_config_hash"]),
                "version_id": int(r["version_id"]),
                "invalidated_at_utc": str(r["invalidated_at_utc"]),
                "invalidation_count": int(r["invalidation_count"]),
            }
            for r in rows
        }

    def record_module_epoch(self, module_name: str, config_hash: str, version_id: int) -> int:
        """Record an invalidation epoch bump for a downstream module and return new count."""
        now = utc_now_iso()
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                conn.execute(
                    """
                    INSERT INTO module_cache_epochs (
                        module_name, active_config_hash, version_id, invalidated_at_utc, invalidation_count
                    ) VALUES (?, ?, ?, ?, 1)
                    ON CONFLICT(module_name) DO UPDATE SET
                        active_config_hash = excluded.active_config_hash,
                        version_id = excluded.version_id,
                        invalidated_at_utc = excluded.invalidated_at_utc,
                        invalidation_count = module_cache_epochs.invalidation_count + 1;
                    """,
                    (module_name, config_hash, version_id, now),
                )
                row = conn.execute(
                    "SELECT invalidation_count FROM module_cache_epochs WHERE module_name = ?;",
                    (module_name,),
                ).fetchone()
                conn.execute("COMMIT;")
                return int(row["invalidation_count"]) if row else 1
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def find_idempotent_replay(self, idempotency_key: str) -> dict[str, Any] | None:
        """Return a stored replay record for an idempotency key, or None on first sight."""
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM query_idempotency WHERE idempotency_key = ?;",
                (idempotency_key,),
            ).fetchone()
        if row is None:
            return None
        return {
            "idempotency_key": str(row["idempotency_key"]),
            "dict_version": int(row["dict_version"]),
            "decision": str(row["decision"]),
            "trace_seq_id": int(row["trace_seq_id"]) if row["trace_seq_id"] is not None else None,
            "result_json": str(row["result_json"]),
            "created_at_utc": str(row["created_at_utc"]),
        }

    def store_idempotent_replay(
        self,
        idempotency_key: str,
        dict_version: int,
        decision: str,
        result_json: str,
        trace_seq_id: int | None = None,
    ) -> None:
        """Persist the canonical result for an idempotency key; ignore racing duplicate inserts."""
        now = utc_now_iso()
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO query_idempotency (
                        idempotency_key, dict_version, decision, trace_seq_id, result_json, created_at_utc
                    ) VALUES (?, ?, ?, ?, ?, ?);
                    """,
                    (idempotency_key, int(dict_version), decision, trace_seq_id, result_json, now),
                )
                conn.execute("COMMIT;")
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    @staticmethod
    def _row_to_snapshot(row: sqlite3.Row) -> ActiveDictionarySnapshot:
        return ActiveDictionarySnapshot(
            version_id=int(row["version_id"]),
            version_tag=str(row["version_tag"]),
            config_hash=str(row["config_hash"]),
            effective_start_utc=str(row["effective_start_utc"]),
            effective_end_utc=str(row["effective_end_utc"]),
            bubble_rules=json.loads(str(row["bubble_rules_json"])),
            synonym_edges=json.loads(str(row["synonym_rules_json"])),
            status=str(row["status"]),
            created_by=str(row["created_by"]),
            created_at_utc=str(row["created_at_utc"]),
        )


def compute_dict_config_hash(
    bubble_rules: dict[str, Any],
    synonym_edges: list[dict[str, Any]],
    effective_start_utc: str,
    effective_end_utc: str,
) -> str:
    """Compute canonical configuration hash covering rules and validity window."""
    return canonical_sha256(
        {
            "bubble_rules": bubble_rules,
            "synonym_edges": sorted(
                synonym_edges,
                key=lambda item: (str(item.get("src", "")), str(item.get("dst", "")), str(item.get("dst_grade", ""))),
            ),
            "effective_start_utc": effective_start_utc,
            "effective_end_utc": effective_end_utc,
        }
    )
