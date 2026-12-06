"""Tests for the beginner safety pre-filter, intent/supply-adaptive terrain quota,
and open-route probability renormalization described in the novice terrain intent change."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from trail_hiking_rank.cli import TrailRerankPipeline
from trail_hiking_rank.route_signal_extractor import (
    BEGINNER_HEAVY_MAX_ELEVATION_M,
    RouteSignalExtractorService,
    detect_terrain_intent,
    filter_beginner_heavy_candidates,
    is_beginner_query,
)
from trail_hiking_rank.server import create_http_server
from trail_hiking_rank.storm_closure_decay import (
    StormClosureDecayService,
    renormalize_open_probabilities,
)
from trail_hiking_rank.terrain_quota_matrix import (
    TerrainQuotaService,
    recompute_adaptive_terrain_weights,
)
from trail_hiking_rank.trail_effort_ranker import (
    HikerQueryContext,
    TrailEffortRankerService,
)


def _http_json(url: str, method: str = "GET", payload: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if payload is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode("utf-8"))


class TestTerrainIntentDetection(unittest.TestCase):
    """Free-text query intent canonicalizes onto the five terrain labels."""

    def test_chinese_meadow_named(self) -> None:
        self.assertEqual(detect_terrain_intent("新手入门想看高山草甸轻松徒步"), ("alpine_meadow",))
        self.assertEqual(detect_terrain_intent("点名草甸的周末线路"), ("alpine_meadow",))

    def test_multi_terrain_keeps_mention_order_and_dedupes(self) -> None:
        intent = detect_terrain_intent("峡谷之后上高山草甸再走林道")
        self.assertEqual(intent, ("canyon", "alpine_meadow", "forest_trail"))
        self.assertEqual(detect_terrain_intent("高山草甸与草甸环线"), ("alpine_meadow",))

    def test_english_aliases(self) -> None:
        self.assertEqual(detect_terrain_intent("easy meadow hike"), ("alpine_meadow",))
        intent = detect_terrain_intent("canyon gorge and coastline trail")
        self.assertIn("canyon", intent)
        self.assertIn("coastline", intent)

    def test_no_terrain_signal_returns_empty(self) -> None:
        self.assertEqual(detect_terrain_intent("周末徒步多样探索"), ())
        self.assertEqual(detect_terrain_intent(""), ())
        self.assertEqual(detect_terrain_intent("   "), ())

    def test_beginner_detection_from_level_and_text(self) -> None:
        self.assertTrue(is_beginner_query("beginner", ""))
        self.assertTrue(is_beginner_query(None, "新手想看草甸"))
        self.assertTrue(is_beginner_query("intermediate", "入门轻松海岸线"))
        self.assertFalse(is_beginner_query("intermediate", "周末中级徒步"))
        self.assertFalse(is_beginner_query("advanced", "高海拔重装拉练"))


class TestBeginnerSafetyPreFilter(unittest.TestCase):
    """Beginner queries lose >=4000 m high-altitude heavy-load routes before fine ranking."""

    def setUp(self) -> None:
        self.extractor = RouteSignalExtractorService()

    def _signals(self, raw: list[dict]):
        batch = self.extractor.extract_batch(raw, requested_k=len(raw))
        self.assertFalse(batch.is_empty)
        return batch.candidates

    def test_threshold_cutoff_removes_high_altitude_routes_for_beginner(self) -> None:
        signals = self._signals(
            [
                {
                    "trail_id": "TRL-HIGH-MEADOW",
                    "terrain": "alpine_meadow",
                    "name": "某高山草甸重装线",
                    "distance_km": 30.0,
                    "cumulative_climb_m": 1600,
                    "max_elevation_m": 4210,
                    "tags": ["高山草甸", "重装"],
                },
                {
                    "trail_id": "TRL-EDGE-4000",
                    "terrain": "canyon",
                    "distance_km": 20.0,
                    "cumulative_climb_m": 1200,
                    "max_elevation_m": 4000.0,
                    "tags": ["高海拔"],
                },
                {
                    "trail_id": "TRL-SAFE-MEADOW",
                    "terrain": "alpine_meadow",
                    "name": "长坪沟草甸轻装环线",
                    "distance_km": 16.4,
                    "cumulative_climb_m": 640,
                    "max_elevation_m": 3680,
                    "tags": ["高山草甸", "轻装"],
                },
                {
                    "trail_id": "TRL-LOW-HEAVY",
                    "terrain": "forest_trail",
                    "name": "低海拔重装露营线",
                    "distance_km": 25.0,
                    "cumulative_climb_m": 900,
                    "max_elevation_m": 1200,
                    "tags": ["重装露营"],
                },
            ]
        )
        result = self.extractor.apply_beginner_safety_filter(
            signals, fitness_level="beginner", query_text="新手想看高山草甸"
        )
        self.assertTrue(result.applied)
        self.assertEqual(result.threshold_max_elevation_m, BEGINNER_HEAVY_MAX_ELEVATION_M)
        self.assertEqual(set(result.excluded_ids), {"TRL-HIGH-MEADOW", "TRL-EDGE-4000"})
        kept_ids = {c.trail_id for c in result.candidates}
        self.assertEqual(kept_ids, {"TRL-SAFE-MEADOW", "TRL-LOW-HEAVY"})
        reasons = {item.trail_id: item.reason for item in result.excluded}
        self.assertEqual(reasons["TRL-HIGH-MEADOW"], "beginner_high_altitude_heavy_pack")
        self.assertIn("重装", result.excluded[0].heavy_markers)
        # Serialized audit payload is JSON-safe and carries counts.
        payload = result.to_dict()
        self.assertEqual(payload["excluded_count"], 2)
        self.assertEqual(payload["kept_count"], 2)
        self.assertEqual(payload["input_count"], 4)

    def test_non_beginner_query_passes_all_candidates_through(self) -> None:
        signals = self._signals(
            [
                {"trail_id": "TRL-HIGH", "terrain": "alpine_meadow", "max_elevation_m": 4210, "tags": ["重装"]},
                {"trail_id": "TRL-LOW", "terrain": "coastline", "max_elevation_m": 200},
            ]
        )
        result = self.extractor.apply_beginner_safety_filter(
            signals, fitness_level="intermediate", query_text="中级草甸穿越"
        )
        self.assertFalse(result.applied)
        self.assertEqual(result.excluded, ())
        self.assertEqual(len(result.candidates), 2)

    def test_pure_function_matches_service_and_empty_pool_safe(self) -> None:
        result = filter_beginner_heavy_candidates((), fitness_level="beginner")
        self.assertTrue(result.applied)
        self.assertEqual(result.candidates, ())
        self.assertEqual(result.excluded, ())

    def test_custom_threshold_respected(self) -> None:
        signals = self._signals(
            [{"trail_id": "T1", "terrain": "canyon", "max_elevation_m": 3900}]
        )
        result = filter_beginner_heavy_candidates(
            signals, fitness_level="beginner", max_elevation_m=3800.0
        )
        self.assertEqual(result.excluded_ids, ("T1",))


class TestAdaptiveTerrainWeights(unittest.TestCase):
    """Weights recompute from intent plus safe supply with bounded named boost."""

    BASE = {
        "canyon": 0.22,
        "alpine_meadow": 0.25,
        "forest_trail": 0.23,
        "danxia": 0.15,
        "coastline": 0.15,
    }
    AMPLE_SUPPLY = {"canyon": 6, "alpine_meadow": 6, "forest_trail": 6, "danxia": 6, "coastline": 6}

    def test_named_terrain_weight_boosted_when_supply_ample(self) -> None:
        weights, diag = recompute_adaptive_terrain_weights(
            self.BASE, ("alpine_meadow",), self.AMPLE_SUPPLY
        )
        self.assertGreater(weights["alpine_meadow"], self.BASE["alpine_meadow"])
        self.assertEqual(diag["boosted_terrains"], ["alpine_meadow"])
        self.assertAlmostEqual(sum(weights.values()), 1.0, places=9)
        # Other terrains are not increased; normalization keeps a healthy alternative share.
        self.assertLess(weights["canyon"], self.BASE["canyon"] + 0.001)
        self.assertGreater(weights["forest_trail"], 0.15)

    def test_scarce_and_zero_supply_do_not_boost(self) -> None:
        scarce, diag_scarce = recompute_adaptive_terrain_weights(
            self.BASE, ("alpine_meadow",), {**self.AMPLE_SUPPLY, "alpine_meadow": 1}
        )
        self.assertEqual(diag_scarce["boosted_terrains"], [])
        self.assertAlmostEqual(scarce["alpine_meadow"], self.BASE["alpine_meadow"], places=9)
        self.assertEqual(diag_scarce["reason"], "named_terrain_supply_below_threshold")

        zero, diag_zero = recompute_adaptive_terrain_weights(
            self.BASE, ("alpine_meadow",), {**self.AMPLE_SUPPLY, "alpine_meadow": 0}
        )
        self.assertEqual(diag_zero["zero_supply_terrains"], ["alpine_meadow"])
        self.assertAlmostEqual(sum(zero.values()), 1.0, places=9)

    def test_no_intent_or_disabled_returns_base_weights(self) -> None:
        weights, diag = recompute_adaptive_terrain_weights(self.BASE, (), self.AMPLE_SUPPLY)
        self.assertEqual(weights, TerrainQuotaService()._weights)
        self.assertEqual(diag["reason"], "no_named_terrain")
        disabled, diag_disabled = recompute_adaptive_terrain_weights(
            self.BASE, ("alpine_meadow",), self.AMPLE_SUPPLY, enabled=False
        )
        self.assertEqual(disabled["alpine_meadow"], self.BASE["alpine_meadow"])
        self.assertEqual(diag_disabled["reason"], "adaptive_disabled")

    def test_named_share_ceiling_prevents_over_reservation(self) -> None:
        skewed_base = {
            "canyon": 0.05,
            "alpine_meadow": 0.60,
            "forest_trail": 0.15,
            "danxia": 0.10,
            "coastline": 0.10,
        }
        weights, diag = recompute_adaptive_terrain_weights(
            skewed_base,
            ("alpine_meadow",),
            self.AMPLE_SUPPLY,
            boost_factor=3.0,
            max_named_weight=0.45,
        )
        self.assertLessEqual(weights["alpine_meadow"], 0.45 + 1e-9)
        self.assertIn("alpine_meadow", diag["weight_ceiling_applied"])
        self.assertAlmostEqual(sum(weights.values()), 1.0, places=9)
        # Alternatives still hold meaningful combined share.
        self.assertGreater(sum(v for t, v in weights.items() if t != "alpine_meadow"), 0.5)

    def test_service_adaptive_plan_grants_extra_named_slots_and_conserves(self) -> None:
        svc = TerrainQuotaService()
        base_plan = svc.compute_quota_plan(target_k=8, supply_by_terrain=self.AMPLE_SUPPLY)
        adaptive_plan = svc.compute_query_quota_plan(
            target_k=8,
            supply_by_terrain=self.AMPLE_SUPPLY,
            intent_terrains=("alpine_meadow",),
        )
        self.assertTrue(adaptive_plan.conservation_verified)
        self.assertEqual(adaptive_plan.total_allocated(), 8)
        self.assertTrue(adaptive_plan.respects_supply_caps())
        self.assertGreater(
            adaptive_plan.allocations["alpine_meadow"],
            base_plan.allocations["alpine_meadow"],
        )
        self.assertEqual(adaptive_plan.intent_terrains, ("alpine_meadow",))
        self.assertTrue(adaptive_plan.adaptive_applied)
        self.assertGreater(adaptive_plan.adaptive_weights["alpine_meadow"],
                           adaptive_plan.base_weights["alpine_meadow"])
        # Repeated identical query is served from the adaptive cache.
        cached = svc.compute_query_quota_plan(
            target_k=8,
            supply_by_terrain=self.AMPLE_SUPPLY,
            intent_terrains=("alpine_meadow",),
        )
        self.assertTrue(cached.cache_hit)

    def test_adaptive_plan_without_intent_matches_policy_hamilton(self) -> None:
        svc = TerrainQuotaService()
        supply = {"canyon": 4, "alpine_meadow": 4, "forest_trail": 4, "danxia": 4, "coastline": 4}
        base = svc.compute_quota_plan(target_k=6, supply_by_terrain=supply)
        via_routes = svc.compute_quota_for_routes(target_k=6, scored_routes=[])  # empty supply path
        adaptive = svc.compute_query_quota_plan(target_k=6, supply_by_terrain=supply)
        self.assertEqual(adaptive.allocations, base.allocations)
        self.assertFalse(adaptive.adaptive_applied)
        self.assertEqual(via_routes.effective_k, 0)


class TestOpenProbabilityRenormalization(unittest.TestCase):
    """Closure-eliminated routes must not retain probability share over open routes."""

    def _scored_batch(self):
        extractor = RouteSignalExtractorService()
        ranker = TrailEffortRankerService()
        batch = extractor.extract_batch(
            [
                {
                    "trail_id": "T-OPEN-1",
                    "terrain": "canyon",
                    "distance_km": 15.0,
                    "cumulative_climb_m": 600,
                    "max_elevation_m": 1500,
                    "completion_rate": 0.9,
                    "propensity_score": 0.5,
                },
                {
                    "trail_id": "T-CLOSED",
                    "terrain": "alpine_meadow",
                    "distance_km": 20.0,
                    "cumulative_climb_m": 1000,
                    "max_elevation_m": 3000,
                    "completion_rate": 0.8,
                    "propensity_score": 0.5,
                },
                {
                    "trail_id": "T-OPEN-2",
                    "terrain": "coastline",
                    "distance_km": 9.0,
                    "cumulative_climb_m": 250,
                    "max_elevation_m": 200,
                    "completion_rate": 0.94,
                    "propensity_score": 0.5,
                },
            ],
            requested_k=3,
        )
        query = HikerQueryContext(query_id="Q-PROB", query_text="周末徒步峡谷草甸海岸线")
        return ranker.score_candidates(batch.candidates, query).scored_routes

    def test_renormalize_helper_sums_to_one_over_survivors(self) -> None:
        scored = self._scored_batch()
        svc = StormClosureDecayService()
        batch = svc.evaluate_routes(
            scored,
            reference_time="2026-12-05T12:00:00Z",
            extra_alerts=[
                {
                    "alert_id": "ALT-CLOSE",
                    "trail_id": "T-CLOSED",
                    "region": "unknown_region",
                    "rule_code": "P1_MUDSLIDE_EVACUATION",
                    "issued_at": "2026-12-05T09:00:00Z",
                    "expires_at": "2026-12-06T21:00:00Z",
                    "reason": "closed",
                }
            ],
        )
        self.assertEqual([e.trail_id for e in batch.eliminated], ["T-CLOSED"])
        open_probs = {s.scored_route.signal.trail_id: s.open_probability for s in batch.survivors}
        self.assertEqual(set(open_probs), {"T-OPEN-1", "T-OPEN-2"})
        self.assertAlmostEqual(sum(open_probs.values()), 1.0, places=5)
        # The retained raw mass is strictly below 1 because the closed route had mass.
        self.assertLess(batch.open_probability_mass, 1.0)
        self.assertGreater(batch.open_probability_mass, 0.0)

        annotated, mass = renormalize_open_probabilities(batch.survivors)
        self.assertEqual(len(annotated), 2)
        self.assertAlmostEqual(sum(item.open_probability for item in annotated), 1.0, places=5)
        empty_annotated, empty_mass = renormalize_open_probabilities(())
        self.assertEqual(empty_annotated, ())
        self.assertEqual(empty_mass, 0.0)

    def test_dict_payload_exposes_renormalized_survivors(self) -> None:
        scored = self._scored_batch()
        batch = StormClosureDecayService().evaluate_routes(scored, reference_time="2026-12-05T12:00:00Z")
        payload = batch.to_dict()
        self.assertTrue(payload["probability_renormalized"])
        self.assertEqual(len(payload["survivors"]), 3)
        self.assertAlmostEqual(
            sum(item["open_probability"] for item in payload["survivors"]), 1.0, places=5
        )


class TestBeginnerMeadowEndToEnd(unittest.TestCase):
    """Full pipeline: beginner meadow query filters unsafe high lines, adapts quota, keeps meadow."""

    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp_dir.name) / "beginner_meadow.db"
        self.pipeline = TrailRerankPipeline(db_path=self.db_path)

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def _beginner_meadow_query(self, top_k: int = 6) -> HikerQueryContext:
        return HikerQueryContext(
            query_id="Q-BEG-MEADOW-TEST",
            query_text="新手入门想看高山草甸轻松徒步",
            fitness_level="beginner",
            target_distance_km=10.0,
            target_climb_m=350.0,
            top_k=top_k,
        )

    def test_pipeline_filters_high_heavy_and_boosts_named_meadow(self) -> None:
        result = self.pipeline.rerank(query=self._beginner_meadow_query())
        self.assertEqual(result["status"], "OK")

        safety = result["beginner_safety"]
        self.assertTrue(safety["applied"])
        excluded_ids = {item["trail_id"] for item in safety["excluded"]}
        self.assertIn("TRL-112", excluded_ids)  # 4210m 高山草甸重装线
        self.assertIn("TRL-104", excluded_ids)  # 4160m 峡谷重装高危线
        self.assertEqual(safety["threshold_max_elevation_m"], 4000.0)
        self.assertEqual(safety["kept_count"], 14)

        self.assertEqual(result["terrain_intent"], ["alpine_meadow"])
        quota = result["quota_plan"]
        self.assertTrue(quota["conservation_verified"])
        self.assertEqual(sum(quota["allocations"].values()), 6)
        self.assertTrue(quota["adaptive_applied"])
        self.assertEqual(quota["intent_terrains"], ["alpine_meadow"])
        self.assertGreater(quota["adaptive_weights"]["alpine_meadow"],
                           quota["base_weights"]["alpine_meadow"])
        self.assertEqual(quota["allocations"]["alpine_meadow"], 2)  # capped by 2 safe meadow supply

        packed_ids = [e["trail_id"] for e in result["packed_sequence"]["entries"]]
        self.assertEqual(len(packed_ids), 6)
        self.assertNotIn("TRL-112", packed_ids)
        self.assertNotIn("TRL-104", packed_ids)
        self.assertIn("TRL-101", packed_ids)  # walkable 3680m 轻装草甸 remains
        # Packed terrain counts exactly match the conserved adaptive quota plan.
        self.assertEqual(
            result["packed_sequence"]["terrain_distribution"],
            {t: n for t, n in quota["allocations"].items() if n > 0},
        )
        # The greedy anti-clustering packer best-effort scatters; with a doubled
        # named terrain at k=6 a single tail adjacency may remain and is reported.
        self.assertLessEqual(result["packed_sequence"]["consecutive_terrain_violations"], 1)

        # Open probability shares cover only the 14 post-safety candidates and sum to 1.
        survivor_probs = [s["open_probability"] for s in result["closure_evaluation"]["survivors"]]
        self.assertEqual(len(survivor_probs), 14)
        self.assertAlmostEqual(sum(survivor_probs), 1.0, places=5)

        # Audit voucher persists the adaptive quota evidence.
        voucher = self.pipeline.decision_log.get_decision(result["decision_id"])
        self.assertIsNotNone(voucher)
        self.assertTrue(voucher.has_quota_proof())
        self.assertEqual(voucher.quota_voucher["intent_terrains"], ["alpine_meadow"])
        self.assertIn("adaptive_weights", voucher.quota_voucher)

    def test_beginner_meadow_k8_scatters_named_meadow_without_clustering(self) -> None:
        """Larger top-k lets the packer interleave both safe meadow slots with alternatives."""
        result = self.pipeline.rerank(query=self._beginner_meadow_query(top_k=8))
        self.assertEqual(result["status"], "OK")
        packed = result["packed_sequence"]
        self.assertEqual(packed["actual_k"], 8)
        self.assertEqual(packed["consecutive_terrain_violations"], 0)
        meadow_positions = [
            e["rank_position"] for e in packed["entries"] if e["terrain"] == "alpine_meadow"
        ]
        self.assertEqual(len(meadow_positions), 2)
        self.assertGreater(abs(meadow_positions[0] - meadow_positions[1]), 1)
        ids = [e["trail_id"] for e in packed["entries"]]
        self.assertIn("TRL-101", ids)
        self.assertIn("TRL-102", ids)
        self.assertNotIn("TRL-112", ids)

    def test_beginner_query_with_explicit_intent_override(self) -> None:
        query = self._beginner_meadow_query(top_k=5)
        result = self.pipeline.rerank(query=query, intent_terrains=["coastline"])
        self.assertEqual(result["terrain_intent"], ["coastline"])
        self.assertTrue(result["quota_plan"]["adaptive_applied"])
        self.assertGreater(
            result["quota_plan"]["adaptive_weights"]["coastline"],
            result["quota_plan"]["base_weights"]["coastline"],
        )

    def test_intermediate_query_does_not_apply_beginner_screen_but_renormalizes(self) -> None:
        query = HikerQueryContext(
            query_id="Q-MID-MEADOW",
            query_text="周末中级徒步 峡谷高山草甸林道丹霞海岸线",
            fitness_level="intermediate",
            target_distance_km=16.0,
            target_climb_m=750.0,
            top_k=8,
        )
        result = self.pipeline.rerank(query=query)
        self.assertEqual(result["status"], "OK")
        self.assertFalse(result["beginner_safety"]["applied"])
        eliminated = {e["trail_id"] for e in result["closure_evaluation"]["eliminated"]}
        self.assertIn("TRL-104", eliminated)  # policy P1 closure after fine ranking
        survivor_ids = {s["trail_id"] for s in result["closure_evaluation"]["survivors"]}
        self.assertNotIn("TRL-104", survivor_ids)
        self.assertIn("TRL-112", survivor_ids)  # advanced-tier route stays for intermediate
        probs = [s["open_probability"] for s in result["closure_evaluation"]["survivors"]]
        self.assertAlmostEqual(sum(probs), 1.0, places=5)
        self.assertLess(result["closure_evaluation"]["open_probability_mass"], 1.0)
        self.assertEqual(result["packed_sequence"]["actual_k"], 8)

    def test_http_rerank_beginner_meadow_exposes_new_evidence(self) -> None:
        server, _ = create_http_server(host="127.0.0.1", port=0, db_path=self.db_path)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            status, doc = _http_json(
                f"http://127.0.0.1:{port}/api/v1/trail/rerank",
                method="POST",
                payload={
                    "query_id": "Q-HTTP-BEG-MEADOW",
                    "query_text": "新手入门想看高山草甸轻松徒步",
                    "fitness_level": "beginner",
                    "target_distance_km": 10.0,
                    "target_climb_m": 350.0,
                    "top_k": 6,
                },
            )
            self.assertEqual(status, 200)
            self.assertEqual(doc["status"], "OK")
            self.assertTrue(doc["beginner_safety"]["applied"])
            excluded = {item["trail_id"] for item in doc["beginner_safety"]["excluded"]}
            self.assertIn("TRL-112", excluded)
            self.assertEqual(doc["terrain_intent"], ["alpine_meadow"])
            self.assertTrue(doc["quota_plan"]["adaptive_applied"])
            ids = [e["trail_id"] for e in doc["packed_sequence"]["entries"]]
            self.assertNotIn("TRL-112", ids)
            self.assertIn("TRL-101", ids)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
