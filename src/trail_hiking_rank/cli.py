"""CLI entrypoints and end-to-end trail rerank pipeline orchestration."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import tempfile
from typing import Any, Sequence

from trail_hiking_rank.core import (
    RevisionConflictError,
    TrailWalStore,
    load_json_config,
    resolve_project_root,
)
from trail_hiking_rank.elevation_band_packer import (
    ElevationBandPackerService,
    PackedSequenceResult,
)
from trail_hiking_rank.hike_decision_log import HikeDecisionLogService
from trail_hiking_rank.route_signal_extractor import RouteSignalExtractorService
from trail_hiking_rank.storm_closure_decay import StormClosureDecayService
from trail_hiking_rank.terrain_quota_matrix import TerrainQuotaService
from trail_hiking_rank.trail_effort_ranker import (
    HikerQueryContext,
    TrailEffortRankerService,
)
from trail_hiking_rank.trail_rank_config_db import (
    PolicyPublishReceipt,
    TrailConfigService,
)


class TrailRerankPipeline:
    """Orchestrates all 7 trail ranking modules with synchronized config_hash broadcasts."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        self.wal_store = TrailWalStore(db_path=db_path)
        self.config_service = TrailConfigService(self.wal_store)
        self.extractor = RouteSignalExtractorService()
        self.effort_ranker = TrailEffortRankerService()
        self.quota_service = TerrainQuotaService()
        self.closure_service = StormClosureDecayService()
        self.band_packer = ElevationBandPackerService()
        self.decision_log = HikeDecisionLogService(self.wal_store)

        self.config_service.register_subscriber(self.quota_service)
        self.config_service.register_subscriber(self.closure_service)
        self.config_service.register_subscriber(self.decision_log)

    def load_default_routes(self) -> list[dict[str, Any]]:
        """Load the default hiking trail pool from sample_data/hiking_routes_pool.json."""
        payload = load_json_config("sample_data/hiking_routes_pool.json")
        routes = payload.get("routes", [])
        return [dict(item) for item in routes if isinstance(item, dict)]

    def rerank(
        self,
        query: HikerQueryContext,
        raw_routes: Sequence[dict[str, Any]] | None = None,
        extra_alerts: Sequence[dict[str, Any]] | None = None,
        intent_terrains: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        """Execute extraction -> beginner safety screen -> effort ranking -> storm closure
        decay -> intent-adaptive quota -> packing -> log."""
        candidates_raw = list(raw_routes) if raw_routes is not None else self.load_default_routes()
        extraction = self.extractor.extract_batch(candidates_raw, requested_k=query.top_k)

        if extraction.is_empty:
            empty_pack = PackedSequenceResult(
                config_hash=self.config_service.get_active_snapshot().config_hash,
                policy_version=self.config_service.get_active_snapshot().policy_version,
                target_k=query.top_k,
                actual_k=0,
                entries=(),
                terrain_distribution={},
                band_distribution={},
                consecutive_terrain_violations=0,
                consecutive_band_violations=0,
            )
            voucher = self.decision_log.record_rerank_decision(
                query_id=query.query_id,
                packed_result=empty_pack,
                closure_batch=None,
                quota_plan=None,
                ood_rejected=False,
                rejection_reason="empty_candidates",
            )
            return {
                "status": "EMPTY_CANDIDATES",
                "decision_id": voucher.decision_id,
                "config_hash": voucher.config_hash,
                "policy_version": voucher.policy_version,
                "extraction": extraction.diagnostics.to_dict(),
                "ood_rejected": False,
                "beginner_safety": self.extractor.apply_beginner_safety_filter(
                    extraction.candidates,
                    fitness_level=query.fitness_level,
                    query_text=query.query_text,
                ).to_dict(),
                "terrain_intent": list(
                    intent_terrains
                    if intent_terrains is not None
                    else self.extractor.detect_terrain_intent(query.query_text)
                ),
                "packed_sequence": empty_pack.to_dict(),
            }

        # Beginner safety pre-filter: drop >=4000m heavy-load (重装) lines BEFORE
        # the fine-ranker so novices only score walkable routes.
        safety = self.extractor.apply_beginner_safety_filter(
            extraction.candidates,
            fitness_level=query.fitness_level,
            query_text=query.query_text,
        )

        if not safety.candidates:
            empty_pack = PackedSequenceResult(
                config_hash=self.config_service.get_active_snapshot().config_hash,
                policy_version=self.config_service.get_active_snapshot().policy_version,
                target_k=query.top_k,
                actual_k=0,
                entries=(),
                terrain_distribution={},
                band_distribution={},
                consecutive_terrain_violations=0,
                consecutive_band_violations=0,
            )
            voucher = self.decision_log.record_rerank_decision(
                query_id=query.query_id,
                packed_result=empty_pack,
                closure_batch=None,
                quota_plan=None,
                ood_rejected=False,
                rejection_reason="beginner_safety_no_safe_routes",
            )
            return {
                "status": "EMPTY_CANDIDATES",
                "decision_id": voucher.decision_id,
                "config_hash": voucher.config_hash,
                "policy_version": voucher.policy_version,
                "extraction": extraction.diagnostics.to_dict(),
                "ood_rejected": False,
                "beginner_safety": safety.to_dict(),
                "terrain_intent": list(safety.query_intent_hits),
                "rejection_reason": "beginner_safety_no_safe_routes",
                "packed_sequence": empty_pack.to_dict(),
            }

        effort_batch = self.effort_ranker.score_candidates(safety.candidates, query)
        if effort_batch.ood_rejected:
            empty_pack = PackedSequenceResult(
                config_hash=self.config_service.get_active_snapshot().config_hash,
                policy_version=self.config_service.get_active_snapshot().policy_version,
                target_k=query.top_k,
                actual_k=0,
                entries=(),
                terrain_distribution={},
                band_distribution={},
                consecutive_terrain_violations=0,
                consecutive_band_violations=0,
            )
            voucher = self.decision_log.record_rerank_decision(
                query_id=query.query_id,
                packed_result=empty_pack,
                closure_batch=None,
                quota_plan=None,
                ood_rejected=True,
                rejection_reason=effort_batch.rejection_reason,
            )
            return {
                "status": "OOD_REJECTED",
                "decision_id": voucher.decision_id,
                "config_hash": voucher.config_hash,
                "policy_version": voucher.policy_version,
                "ood_rejected": True,
                "rejection_reason": effort_batch.rejection_reason,
                "beginner_safety": safety.to_dict(),
                "terrain_intent": list(safety.query_intent_hits),
                "packed_sequence": empty_pack.to_dict(),
            }

        closure_batch = self.closure_service.evaluate_routes(
            scored_routes=effort_batch.scored_routes,
            reference_time=query.reference_time,
            extra_alerts=extra_alerts,
        )
        surviving_scored = [item.scored_route for item in closure_batch.survivors]

        # Query intent (explicit override wins) drives intent/supply-adaptive
        # terrain weights; supply is the post-safety, post-closure open supply.
        if intent_terrains is not None:
            terrain_intent = tuple(
                str(t) for t in intent_terrains if str(t) in ("canyon", "alpine_meadow", "forest_trail", "danxia", "coastline")
            )
        else:
            terrain_intent = self.extractor.detect_terrain_intent(query.query_text)

        quota_plan = self.quota_service.compute_query_quota_plan(
            target_k=query.top_k,
            scored_routes=surviving_scored,
            intent_terrains=terrain_intent,
        )
        packed = self.band_packer.pack_sequence(
            survivors=closure_batch.survivors,
            quota_plan=quota_plan,
        )
        voucher = self.decision_log.record_rerank_decision(
            query_id=query.query_id,
            packed_result=packed,
            closure_batch=closure_batch,
            quota_plan=quota_plan,
            ood_rejected=False,
        )
        return {
            "status": "OK",
            "decision_id": voucher.decision_id,
            "config_hash": voucher.config_hash,
            "policy_version": voucher.policy_version,
            "ood_rejected": False,
            "extraction": extraction.diagnostics.to_dict(),
            "beginner_safety": safety.to_dict(),
            "terrain_intent": list(terrain_intent),
            "closure_evaluation": closure_batch.to_dict(),
            "quota_plan": quota_plan.to_dict(),
            "packed_sequence": packed.to_dict(),
            "diversity_metrics": self.band_packer.measure_sequence_diversity(packed),
        }

    def publish_closure(
        self,
        expected_revision: int,
        trail_id: str,
        region: str,
        severity: str,
        rainfall_mm_24h: float = 80.0,
        reason: str = "CLI storm closure bulletin",
    ) -> PolicyPublishReceipt:
        """Publish a storm closure alert using optimistic locking and broadcast config_hash."""
        alert = {
            "alert_id": f"CLI-ALT-{trail_id}-{expected_revision + 1}",
            "trail_id": trail_id,
            "region": region,
            "rule_code": severity,
            "rainfall_mm_24h": rainfall_mm_24h,
            "issued_at": "2026-12-05T11:30:00Z",
            "expires_at": "2026-12-07T11:30:00Z",
            "reason": reason,
        }
        return self.config_service.publish_closure_alert(
            expected_revision=expected_revision,
            alert=alert,
        )


def run_demo_command(db_path: str | None = None) -> dict[str, Any]:
    """Run standard demonstration against sample routes and explore query."""
    with tempfile.TemporaryDirectory() as tmp_dir:
        resolved_db = db_path or str(Path(tmp_dir) / "demo_trail.db")
        pipeline = TrailRerankPipeline(db_path=resolved_db)
        queries_doc = load_json_config("sample_data/hiker_explore_queries.json")
        first_query = queries_doc.get("queries", [{}])[0]
        query = HikerQueryContext(
            query_id=str(first_query.get("query_id", "QRY-DEMO")),
            query_text=str(first_query.get("query_text", "周末中级徒步 峡谷高山草甸林道多样探索")),
            fitness_level=str(first_query.get("fitness_level", "intermediate")),
            target_distance_km=float(first_query.get("target_distance_km", 16.0)),
            target_climb_m=float(first_query.get("target_climb_m", 750.0)),
            top_k=int(first_query.get("top_k", 8)),
            reference_time=str(first_query.get("reference_time", "2026-12-05T12:00:00Z")),
        )
        result = pipeline.rerank(query=query)
        snapshot_path = Path(tmp_dir) / "demo_snapshot.json"
        pipeline.decision_log.export_json_snapshot(snapshot_path, limit=10)
        result["snapshot_exported"] = snapshot_path.exists()
        result["wal_mode"] = pipeline.wal_store.check_wal_mode()
        return result


def run_degraded_command(db_path: str | None = None) -> dict[str, Any]:
    """Run degraded edge-case drill: dirty routes, scrambled P1 storm overrides, OOD query, and circuit break."""
    with tempfile.TemporaryDirectory() as tmp_dir:
        resolved_db = db_path or str(Path(tmp_dir) / "degraded_trail.db")
        pipeline = TrailRerankPipeline(db_path=resolved_db)
        dirty_doc = load_json_config("sample_data/dirty_trail_closures.json")
        routes = pipeline.load_default_routes() + list(dirty_doc.get("dirty_routes", []))
        dirty_alerts = list(dirty_doc.get("dirty_closures", []))

        storm_query = HikerQueryContext(
            query_id="QRY-DEGRADED-STORM",
            query_text="雨季周末徒步 峡谷丹霞海岸线",
            fitness_level="intermediate",
            target_distance_km=15.0,
            target_climb_m=650.0,
            top_k=6,
            reference_time=str(dirty_doc.get("reference_time", "2026-12-05T12:00:00Z")),
        )
        storm_result = pipeline.rerank(query=storm_query, raw_routes=routes, extra_alerts=dirty_alerts)

        ood_query = HikerQueryContext(
            query_id="QRY-DEGRADED-OOD",
            query_text="市中心商圈奶茶店打卡与电影院IMAX选座",
            fitness_level="beginner",
            top_k=5,
        )
        ood_result = pipeline.rerank(query=ood_query)

        empty_result = pipeline.rerank(query=storm_query, raw_routes=[])
        cb_receipt = pipeline.config_service.trigger_circuit_breaker("degraded_cli_drill")
        return {
            "mode": "degraded_drill",
            "storm_dirty_result": storm_result,
            "ood_rejection_result": ood_result,
            "empty_pool_result": empty_result,
            "circuit_breaker_receipt": cb_receipt.to_dict(),
            "project_root": str(resolve_project_root().name),
        }


def build_parser() -> argparse.ArgumentParser:
    """Create CLI argument parser with demo, degraded, rerank-trails, and publish-closure."""
    parser = argparse.ArgumentParser(prog="trail-hiking-rank")
    sub = parser.add_subparsers(dest="command", required=True)

    demo_p = sub.add_parser("demo", help="Run standard hiking rerank demonstration")
    demo_p.add_argument("--db-path", default=None)

    deg_p = sub.add_parser("degraded", help="Run degraded storm/OOD/dirty-data drill")
    deg_p.add_argument("--db-path", default=None)

    rerank_p = sub.add_parser("rerank-trails", help="Execute trail reranking for a query")
    rerank_p.add_argument("--query", required=True)
    rerank_p.add_argument("--fitness-level", default="intermediate")
    rerank_p.add_argument("--distance-km", type=float, default=16.0)
    rerank_p.add_argument("--climb-m", type=float, default=750.0)
    rerank_p.add_argument("--top-k", type=int, default=8)
    rerank_p.add_argument("--db-path", default=None)

    pub_p = sub.add_parser("publish-closure", help="Publish closure bulletin with optimistic lock")
    pub_p.add_argument("--trail-id", required=True)
    pub_p.add_argument("--region", default="west_sichuan")
    pub_p.add_argument("--severity", default="P1_MUDSLIDE_EVACUATION")
    pub_p.add_argument("--expected-revision", type=int, required=True)
    pub_p.add_argument("--rainfall-mm", type=float, default=85.0)
    pub_p.add_argument("--reason", default="CLI storm closure alert")
    pub_p.add_argument("--db-path", default=None)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint dispatching subcommands and printing structured JSON output."""
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "demo":
        print(json.dumps(run_demo_command(db_path=args.db_path), ensure_ascii=False, indent=2))
        return 0

    if args.command == "degraded":
        print(json.dumps(run_degraded_command(db_path=args.db_path), ensure_ascii=False, indent=2))
        return 0

    if args.command == "rerank-trails":
        pipeline = TrailRerankPipeline(db_path=args.db_path)
        query = HikerQueryContext(
            query_id="QRY-CLI",
            query_text=args.query,
            fitness_level=args.fitness_level,
            target_distance_km=args.distance_km,
            target_climb_m=args.climb_m,
            top_k=args.top_k,
        )
        output = pipeline.rerank(query=query)
        print(json.dumps(output, ensure_ascii=False, indent=2))
        return 0

    if args.command == "publish-closure":
        pipeline = TrailRerankPipeline(db_path=args.db_path)
        try:
            receipt = pipeline.publish_closure(
                expected_revision=args.expected_revision,
                trail_id=args.trail_id,
                region=args.region,
                severity=args.severity,
                rainfall_mm_24h=args.rainfall_mm,
                reason=args.reason,
            )
        except RevisionConflictError as exc:
            err = {
                "error": "revision_conflict",
                "expected_revision": exc.expected_revision,
                "actual_revision": exc.actual_revision,
            }
            print(json.dumps(err, ensure_ascii=False, indent=2))
            return 1
        print(json.dumps(receipt.to_dict(), ensure_ascii=False, indent=2))
        return 0

    return 2


if __name__ == "__main__":
    sys.exit(main())
