"""Command-line interface for quartz crucible query rewrite, dictionary rollout, and evaluation."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from quartz_crucible_query.api_server import serve_http
from quartz_crucible_query.quartz_dict_rollout.contracts import (
    DictPublishRequest,
    DictRollbackRequest,
)
from quartz_crucible_query.quartz_offline_eval.contracts import EvalQueryCase
from quartz_crucible_query.wal_ledger import CrucibleQueryError, load_json_config
from quartz_crucible_query.workflow import CrucibleQueryEngine


def _print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def build_parser() -> argparse.ArgumentParser:
    """Construct argparse parser with subcommands for demo, degraded, resolve, rollout, eval, and serve."""
    parser = argparse.ArgumentParser(
        prog="quartz-crucible-query",
        description="Photovoltaic CZ quartz crucible query rewrite and micro-bubble dictionary CLI",
    )
    parser.add_argument("--db-path", default=None, help="Path to SQLite WAL database")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("demo", help="Run standard and dirty sample query demonstration")
    sub.add_parser("degraded", help="Run degraded boundary scenarios (locks, cycles, OOD, overlap, empty eval)")

    resolve_cmd = sub.add_parser("resolve", help="Resolve a single crucible query")
    resolve_cmd.add_argument("--query", required=True)
    resolve_cmd.add_argument("--furnace-line", default="CZ-LINE-A1")
    resolve_cmd.add_argument(
        "--process",
        default="TOPCON_N_TYPE",
        choices=["TOPCON_N_TYPE", "HJT_HIGH_LIFE", "PERC_STD", "RECHARGE_CZ", "UNCONFIRMED"],
        help="Confirmed crystal-pulling process, or UNCONFIRMED to let the system return a candidate or ask for clarification",
    )
    resolve_cmd.add_argument("--at-utc", default=None)
    resolve_cmd.add_argument("--sku", default=None)

    pub_cmd = sub.add_parser("publish", help="Publish a dictionary edition from JSON file")
    pub_cmd.add_argument("--file", required=True)
    pub_cmd.add_argument("--expected-version", type=int, required=True)
    pub_cmd.add_argument("--actor", default="cli_operator")

    rb_cmd = sub.add_parser("rollback", help="Roll back active dictionary to prior version")
    rb_cmd.add_argument("--target-version", type=int, required=True)
    rb_cmd.add_argument("--expected-version", type=int, required=True)
    rb_cmd.add_argument("--actor", default="cli_operator")
    rb_cmd.add_argument("--reason", default="cli_rollback")

    eval_cmd = sub.add_parser("eval", help="Run offline rewrite and interception evaluation")
    eval_cmd.add_argument("--file", required=True)
    eval_cmd.add_argument("--k", type=int, default=None)

    sub.add_parser("verify-trace", help="Verify SHA-256 hash-chained audit ledger")

    serve_cmd = sub.add_parser("serve", help="Run ThreadingHTTPServer HTTP JSON API")
    serve_cmd.add_argument("--host", default="0.0.0.0")
    serve_cmd.add_argument("--port", type=int, default=8000)

    return parser


def main(argv: list[str] | None = None) -> int:
    """Execute CLI subcommand and return process exit code."""
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "serve":
        serve_http(host=args.host, port=args.port, db_path=args.db_path)
        return 0

    engine = CrucibleQueryEngine(db_path=args.db_path)

    try:
        if args.command == "demo":
            _print_json(engine.run_demo_suite())
            return 0

        if args.command == "degraded":
            _print_json(engine.run_degraded_suite())
            return 0

        if args.command == "resolve":
            result = engine.resolve_query(
                raw_query=args.query,
                furnace_line=args.furnace_line,
                process_type=args.process,
                at_utc=args.at_utc,
                candidate_sku_id=args.sku,
            )
            _print_json(result)
            return 0

        if args.command == "publish":
            payload = load_json_config(Path(args.file))
            receipt = engine.rollout.publish(
                DictPublishRequest(
                    expected_version=args.expected_version,
                    version_tag=str(payload["version_tag"]),
                    effective_start_utc=str(payload["effective_start_utc"]),
                    effective_end_utc=str(payload["effective_end_utc"]),
                    bubble_rules=dict(payload.get("bubble_rules", {})),
                    synonym_edges=list(payload.get("synonym_edges", [])),
                    actor=args.actor,
                    supersede_active=bool(payload.get("supersede_active", True)),
                )
            )
            _print_json(receipt.to_dict())
            return 0

        if args.command == "rollback":
            receipt = engine.rollout.rollback(
                DictRollbackRequest(
                    expected_version=args.expected_version,
                    target_version=args.target_version,
                    actor=args.actor,
                    reason=args.reason,
                )
            )
            _print_json(receipt.to_dict())
            return 0

        if args.command == "eval":
            data = load_json_config(Path(args.file))
            cases = [EvalQueryCase.from_dict(r) for r in data.get("records", [])]
            k_val = int(args.k) if args.k is not None else int(data.get("k", 3))
            metrics = engine.evaluator.evaluate_suite(cases, k=k_val)
            _print_json(metrics.to_dict())
            return 0

        if args.command == "verify-trace":
            _print_json(engine.trace_log.verify_integrity().to_dict())
            return 0

    except CrucibleQueryError as exc:
        _print_json({"error": exc.reason_code, "message": exc.message, "details": exc.details})
        return 2

    parser.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
