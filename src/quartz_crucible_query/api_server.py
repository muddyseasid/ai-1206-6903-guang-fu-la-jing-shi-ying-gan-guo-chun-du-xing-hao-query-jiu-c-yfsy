"""Standard-library ThreadingHTTPServer JSON API and port-free dispatch router."""

from __future__ import annotations

import argparse
import json
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

from quartz_crucible_query.quartz_dict_rollout.contracts import (
    DictPublishRequest,
    DictRollbackRequest,
)
from quartz_crucible_query.quartz_offline_eval.contracts import EvalQueryCase
from quartz_crucible_query.quartz_syn_graph.contracts import SynonymEdge
from quartz_crucible_query.wal_ledger import CrucibleQueryError
from quartz_crucible_query.workflow import CrucibleQueryEngine

ROUTE_MANIFEST: tuple[dict[str, str], ...] = (
    {"method": "GET", "path": "/healthz", "description": "Service liveness and active dictionary epoch"},
    {"method": "GET", "path": "/routes", "description": "Registered HTTP JSON API routes"},
    {"method": "POST", "path": "/api/query/parse", "description": "Parse shop-floor query with offset restoration"},
    {"method": "POST", "path": "/api/spec/normalize", "description": "Normalize 28-36in outer diameter and OH/metal ceilings"},
    {"method": "POST", "path": "/api/query/rewrite", "description": "Tarjan SCC cycle elimination and constrained beam search"},
    {"method": "POST", "path": "/api/bubble/guard", "description": "Micro-bubble tier and half-open UTC window check"},
    {"method": "POST", "path": "/api/prob/calibrate", "description": "Shifted Softmax calibration and Helmholtz OOD gate"},
    {"method": "POST", "path": "/api/dict/publish", "description": "Publish dictionary edition with WAL optimistic lock"},
    {"method": "POST", "path": "/api/dict/rollback", "description": "Rollback active dictionary edition"},
    {"method": "GET", "path": "/api/dict/status", "description": "Inspect active dictionary version and module epochs"},
    {"method": "GET", "path": "/api/trace/verify", "description": "Verify SHA-256 hash-chained audit ledger"},
    {"method": "POST", "path": "/api/eval/run", "description": "Run zero-division-safe offline rewrite/guard evaluation"},
    {"method": "POST", "path": "/api/workflow/resolve", "description": "Run complete query rewrite and interception workflow"},
)


class CrucibleApiRouter:
    """Port-free JSON request dispatcher backing both unit tests and ThreadingHTTPServer."""

    def __init__(self, engine: CrucibleQueryEngine) -> None:
        self.engine = engine

    def dispatch(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        """Route an HTTP method and path to module handlers and return (status_code, body)."""
        clean_path = path.split("?", 1)[0]
        body = payload or {}
        verb = method.upper()

        try:
            if verb == "GET" and clean_path == "/healthz":
                snap = self.engine.ledger.get_active_snapshot()
                return HTTPStatus.OK, {
                    "status": "ok",
                    "active_version": snap.version_id,
                    "active_tag": snap.version_tag,
                    "active_config_hash": snap.config_hash,
                }

            if verb == "GET" and clean_path == "/routes":
                return HTTPStatus.OK, {"routes": list(ROUTE_MANIFEST)}

            if verb == "GET" and clean_path == "/api/dict/status":
                return HTTPStatus.OK, self.engine.rollout.status()

            if verb == "GET" and clean_path == "/api/trace/verify":
                return HTTPStatus.OK, self.engine.trace_log.verify_integrity().to_dict()

            if verb == "POST" and clean_path == "/api/query/parse":
                parsed = self.engine.parser.parse(str(body.get("raw_query", "")))
                return HTTPStatus.OK, parsed.to_dict()

            if verb == "POST" and clean_path == "/api/spec/normalize":
                norm = self.engine.normalizer.normalize(
                    diameter_value=body.get("diameter_value"),
                    diameter_unit=body.get("diameter_unit"),
                    purity_hints=body.get("purity_hints", []),
                    explicit_hydroxyl_ppm=body.get("explicit_hydroxyl_ppm"),
                )
                return HTTPStatus.OK, norm.to_dict()

            if verb == "POST" and clean_path == "/api/query/rewrite":
                raw_edges = body.get("override_edges")
                edges = (
                    [
                        SynonymEdge(
                            src=str(e["src"]),
                            dst=str(e["dst"]),
                            weight=float(e.get("weight", -0.1)),
                            src_grade=str(e.get("src_grade", "SYN-STD")),
                            dst_grade=str(e.get("dst_grade", "SYN-STD")),
                            src_inch=e.get("src_inch"),
                            dst_inch=e.get("dst_inch"),
                        )
                        for e in raw_edges
                    ]
                    if raw_edges is not None
                    else None
                )
                rep = self.engine.syn_graph.rewrite_terms(
                    seed_terms=body.get("seed_terms", []),
                    min_purity_rank=int(body.get("min_purity_rank", 1)),
                    requested_inch=body.get("requested_inch"),
                    override_edges=edges,
                    strict_cycle_error=bool(body.get("strict_cycle_error", False)),
                )
                return HTTPStatus.OK, rep.to_dict()

            if verb == "POST" and clean_path == "/api/bubble/guard":
                sku = body.get("candidate_sku")
                if isinstance(sku, str):
                    sku = self.engine.skus_by_id.get(sku, {"sku_id": sku})
                verdict = self.engine.bubble_guard.check_sku_guard(
                    furnace_line=str(body.get("furnace_line", "CZ-LINE-A1")),
                    process_type=str(body.get("process_type", "TOPCON_N_TYPE")),
                    candidate_sku=sku or {},
                    requested_inch=body.get("requested_inch"),
                    requested_min_purity_rank=int(body.get("requested_min_purity_rank", 1)),
                    at_utc=str(body.get("at_utc", "2026-06-15T08:00:00Z")),
                )
                return HTTPStatus.OK, verdict.to_dict()

            if verb == "POST" and clean_path == "/api/prob/calibrate":
                res = self.engine.prob_cal.evaluate(
                    logits=[float(x) for x in body.get("logits", [0.0])],
                    temperature=body.get("temperature"),
                    ood_threshold=body.get("ood_threshold"),
                    has_crucible_domain_tokens=bool(body.get("has_crucible_domain_tokens", True)),
                )
                return HTTPStatus.OK, res.to_dict()

            if verb == "POST" and clean_path == "/api/dict/publish":
                receipt = self.engine.rollout.publish(
                    DictPublishRequest(
                        expected_version=int(body["expected_version"]),
                        version_tag=str(body["version_tag"]),
                        effective_start_utc=str(body["effective_start_utc"]),
                        effective_end_utc=str(body["effective_end_utc"]),
                        bubble_rules=dict(body.get("bubble_rules", {})),
                        synonym_edges=list(body.get("synonym_edges", [])),
                        actor=str(body.get("actor", "api_client")),
                        note=str(body.get("note", "")),
                        supersede_active=bool(body.get("supersede_active", True)),
                    )
                )
                return HTTPStatus.OK, receipt.to_dict()

            if verb == "POST" and clean_path == "/api/dict/rollback":
                receipt = self.engine.rollout.rollback(
                    DictRollbackRequest(
                        expected_version=int(body["expected_version"]),
                        target_version=int(body["target_version"]),
                        actor=str(body.get("actor", "api_client")),
                        reason=str(body.get("reason", "api_rollback")),
                    )
                )
                return HTTPStatus.OK, receipt.to_dict()

            if verb == "POST" and clean_path == "/api/eval/run":
                cases = [EvalQueryCase.from_dict(r) for r in body.get("records", [])]
                metrics = self.engine.evaluator.evaluate_suite(cases, k=int(body.get("k", 3)))
                return HTTPStatus.OK, metrics.to_dict()

            if verb == "POST" and clean_path == "/api/workflow/resolve":
                result = self.engine.resolve_query(
                    raw_query=str(body.get("raw_query", "")),
                    furnace_line=str(body.get("furnace_line", "CZ-LINE-A1")),
                    process_type=str(body.get("process_type", "TOPCON_N_TYPE")),
                    at_utc=body.get("at_utc"),
                    candidate_sku_id=body.get("candidate_sku_id"),
                    candidate_logits=body.get("candidate_logits"),
                )
                return HTTPStatus.OK, result

            return HTTPStatus.NOT_FOUND, {"error": "ROUTE_NOT_FOUND", "path": clean_path}

        except CrucibleQueryError as exc:
            status = (
                HTTPStatus.CONFLICT
                if exc.reason_code in {"OPTIMISTIC_LOCK_CONFLICT", "BLOCK_WINDOW_OVERLAP"}
                else HTTPStatus.BAD_REQUEST
            )
            return status, {
                "error": exc.reason_code,
                "message": exc.message,
                "details": exc.details,
            }
        except (KeyError, ValueError, TypeError) as exc:
            return HTTPStatus.BAD_REQUEST, {"error": "INVALID_REQUEST", "message": str(exc)}


def create_app(
    db_path: str | Path | None = None,
    policy_path: str | Path | None = None,
    catalog_path: str | Path | None = None,
) -> CrucibleApiRouter:
    """Create a port-free CrucibleApiRouter instance backed by CrucibleQueryEngine."""
    engine = CrucibleQueryEngine(db_path=db_path, policy_path=policy_path, catalog_path=catalog_path)
    return CrucibleApiRouter(engine)


def _make_handler(router: CrucibleApiRouter) -> type[BaseHTTPRequestHandler]:
    class CrucibleRequestHandler(BaseHTTPRequestHandler):
        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            encoded = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def do_GET(self) -> None:
            code, body = router.dispatch("GET", self.path, None)
            self._send_json(int(code), body)

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                payload = json.loads(raw.decode("utf-8"))
            except json.JSONDecodeError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "INVALID_JSON", "message": str(exc)})
                return
            code, body = router.dispatch("POST", self.path, payload)
            self._send_json(int(code), body)

        def log_message(self, format: str, *args: Any) -> None:
            return

    return CrucibleRequestHandler


def serve_http(
    host: str = "0.0.0.0",
    port: int = 8000,
    db_path: str | Path | None = None,
    on_ready: Callable[[ThreadingHTTPServer], None] | None = None,
) -> None:
    """Start ThreadingHTTPServer serving the crucible query JSON API."""
    router = create_app(db_path=db_path)
    server = ThreadingHTTPServer((host, port), _make_handler(router))
    if on_ready is not None:
        on_ready(server)
    try:
        server.serve_forever()
    finally:
        server.server_close()


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for launching HTTP API server."""
    parser = argparse.ArgumentParser(description="Quartz crucible query HTTP API server")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--db-path", default=None)
    args = parser.parse_args(argv)
    serve_http(host=args.host, port=args.port, db_path=args.db_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
