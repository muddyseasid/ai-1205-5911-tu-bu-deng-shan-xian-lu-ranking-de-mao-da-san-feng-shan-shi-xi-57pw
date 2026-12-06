"""Standard-library ThreadingHTTPServer exposing trail rerank, closure publish, and audit endpoints."""

from __future__ import annotations

import argparse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from trail_hiking_rank.cli import TrailRerankPipeline
from trail_hiking_rank.core import RevisionConflictError
from trail_hiking_rank.trail_effort_ranker import HikerQueryContext
from trail_hiking_rank.trail_rank_config_db import PolicyMutationRequest


def _read_json_body(handler: BaseHTTPRequestHandler) -> dict[str, Any]:
    raw_len = handler.headers.get("Content-Length", "0")
    try:
        length = int(raw_len)
    except ValueError as exc:
        raise ValueError("Invalid Content-Length header") from exc
    if length <= 0:
        return {}
    body_bytes = handler.rfile.read(length)
    try:
        parsed = json.loads(body_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("Malformed JSON request body") from exc
    if not isinstance(parsed, dict):
        raise ValueError("JSON request body must be an object")
    return parsed


def build_handler_class(pipeline: TrailRerankPipeline) -> type[BaseHTTPRequestHandler]:
    """Bind a TrailRerankPipeline instance to a ThreadingHTTPServer request handler."""

    class TrailRankHttpHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, status: HTTPStatus, payload: dict[str, Any]) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status.value)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            params = parse_qs(parsed.query)

            if path == "/healthz":
                snap = pipeline.config_service.get_active_snapshot()
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "status": "healthy",
                        "wal_mode": pipeline.wal_store.check_wal_mode(),
                        "policy_version": snap.policy_version,
                        "revision": snap.revision,
                        "config_hash": snap.config_hash,
                    },
                )
                return

            if path == "/routes":
                routes = pipeline.load_default_routes()
                batch = pipeline.extractor.extract_batch(routes, requested_k=len(routes))
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "count": len(batch.candidates),
                        "terrain_supply": pipeline.extractor.summarize_terrain_supply(batch),
                        "routes": [c.to_dict() for c in batch.candidates],
                    },
                )
                return

            if path == "/api/v1/trail/decisions/recent":
                raw_limit = params.get("limit", ["20"])[0]
                try:
                    limit = max(1, min(100, int(raw_limit)))
                except ValueError:
                    limit = 20
                records = pipeline.decision_log.list_recent_decisions(limit=limit)
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "count": len(records),
                        "active_config_hash": pipeline.decision_log.active_config_hash,
                        "decisions": records,
                    },
                )
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found", "path": path})

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            try:
                body = _read_json_body(self)
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "bad_request", "detail": str(exc)})
                return

            if path == "/api/v1/trail/rerank":
                query = HikerQueryContext(
                    query_id=str(body.get("query_id", "QRY-HTTP")),
                    query_text=str(body.get("query_text", "")),
                    fitness_level=str(body.get("fitness_level", "intermediate")),
                    target_distance_km=float(body.get("target_distance_km", 15.0)),
                    target_climb_m=float(body.get("target_climb_m", 700.0)),
                    top_k=int(body.get("top_k", 8)),
                    reference_time=str(body.get("reference_time", "2026-12-05T12:00:00Z")),
                )
                raw_routes = body.get("routes")
                extra_alerts = body.get("extra_alerts")
                raw_intent = body.get("terrain_intent")
                intent_terrains = (
                    [str(item) for item in raw_intent if str(item).strip()]
                    if isinstance(raw_intent, list)
                    else None
                )
                result = pipeline.rerank(
                    query=query,
                    raw_routes=raw_routes if isinstance(raw_routes, list) else None,
                    extra_alerts=extra_alerts if isinstance(extra_alerts, list) else None,
                    intent_terrains=intent_terrains,
                )
                self._send_json(HTTPStatus.OK, result)
                return

            if path == "/api/v1/trail/closure/publish":
                try:
                    expected_rev = int(body["expected_revision"])
                except (KeyError, TypeError, ValueError):
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": "missing_or_invalid_expected_revision"},
                    )
                    return

                try:
                    if "closures" in body or "terrain_weights" in body:
                        req = PolicyMutationRequest(
                            expected_revision=expected_rev,
                            policy_version=str(body.get("policy_version", f"v2026.12.05-r{expected_rev + 1}")),
                            terrain_weights=body.get("terrain_weights"),
                            closures=body.get("closures"),
                            rule_priorities=body.get("rule_priorities"),
                            change_note=str(body.get("change_note", "http_publish")),
                        )
                        receipt = pipeline.config_service.publish_policy(req)
                    else:
                        receipt = pipeline.publish_closure(
                            expected_revision=expected_rev,
                            trail_id=str(body.get("trail_id", "TRL-104")),
                            region=str(body.get("region", "west_sichuan")),
                            severity=str(body.get("severity", "P1_MUDSLIDE_EVACUATION")),
                            rainfall_mm_24h=float(body.get("rainfall_mm_24h", 85.0)),
                            reason=str(body.get("reason", "HTTP storm closure alert")),
                        )
                except RevisionConflictError as exc:
                    self._send_json(
                        HTTPStatus.CONFLICT,
                        {
                            "error": "revision_conflict",
                            "expected_revision": exc.expected_revision,
                            "actual_revision": exc.actual_revision,
                        },
                    )
                    return

                self._send_json(HTTPStatus.OK, receipt.to_dict())
                return

            if path == "/api/v1/trail/closure/rollback":
                try:
                    target_rev = int(body["target_revision"])
                    expected_rev = int(body["expected_revision"])
                except (KeyError, TypeError, ValueError):
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": "target_revision_and_expected_revision_required"},
                    )
                    return
                try:
                    receipt = pipeline.config_service.rollback_policy(
                        target_revision=target_rev,
                        expected_revision=expected_rev,
                    )
                except RevisionConflictError as exc:
                    self._send_json(
                        HTTPStatus.CONFLICT,
                        {
                            "error": "revision_conflict",
                            "expected_revision": exc.expected_revision,
                            "actual_revision": exc.actual_revision,
                        },
                    )
                    return
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_target_revision", "detail": str(exc)})
                    return

                self._send_json(HTTPStatus.OK, receipt.to_dict())
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found", "path": path})

    return TrailRankHttpHandler


def create_http_server(
    host: str = "127.0.0.1",
    port: int = 8000,
    db_path: str | Path | None = None,
) -> tuple[ThreadingHTTPServer, TrailRerankPipeline]:
    """Instantiate a ThreadingHTTPServer bound to a TrailRerankPipeline."""
    pipeline = TrailRerankPipeline(db_path=db_path)
    handler_cls = build_handler_class(pipeline)
    server = ThreadingHTTPServer((host, port), handler_cls)
    return server, pipeline


def main() -> None:
    """Start the HTTP server blocking until interrupted."""
    parser = argparse.ArgumentParser(prog="trail-hiking-rank-server")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--db-path", default=None)
    args = parser.parse_args()

    server, _ = create_http_server(host=args.host, port=args.port, db_path=args.db_path)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
