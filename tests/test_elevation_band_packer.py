"""Unit tests for elevation_band_packer module verifying terrain and band anti-clustering."""

from __future__ import annotations

import unittest

from trail_hiking_rank.elevation_band_packer import ElevationBandPackerService
from trail_hiking_rank.route_signal_extractor import RouteSignalExtractorService
from trail_hiking_rank.storm_closure_decay import StormClosureDecayService
from trail_hiking_rank.terrain_quota_matrix import TerrainQuotaService
from trail_hiking_rank.trail_effort_ranker import (
    HikerQueryContext,
    TrailEffortRankerService,
)


class TestElevationBandPacker(unittest.TestCase):
    """Independent unit tests for elevation band diversity and terrain scattering."""

    def setUp(self) -> None:
        self.extractor = RouteSignalExtractorService()
        self.ranker = TrailEffortRankerService()
        self.closure = StormClosureDecayService()
        self.quota = TerrainQuotaService()
        self.packer = ElevationBandPackerService()

    def _prepare_survivors(self, raw_routes):
        batch = self.extractor.extract_batch(raw_routes, requested_k=len(raw_routes))
        query = HikerQueryContext(query_id="Q-PACK", query_text="周末徒步多样地貌探索", top_k=len(raw_routes))
        ranked = self.ranker.score_candidates(batch.candidates, query)
        return self.closure.evaluate_routes(ranked.scored_routes, reference_time="2026-12-05T12:00:00Z").survivors

    def test_consecutive_terrain_anti_clustering_enforced(self) -> None:
        """Adjacent positions do not repeat identical terrains when multi-terrain supply exists."""
        raw = [
            {"trail_id": "C1", "terrain": "canyon", "distance_km": 15, "cumulative_climb_m": 600, "max_elevation_m": 1500, "completion_rate": 0.96},
            {"trail_id": "C2", "terrain": "canyon", "distance_km": 15, "cumulative_climb_m": 610, "max_elevation_m": 1520, "completion_rate": 0.95},
            {"trail_id": "M1", "terrain": "alpine_meadow", "distance_km": 16, "cumulative_climb_m": 900, "max_elevation_m": 2800, "completion_rate": 0.88},
            {"trail_id": "F1", "terrain": "forest_trail", "distance_km": 14, "cumulative_climb_m": 450, "max_elevation_m": 950, "completion_rate": 0.87},
            {"trail_id": "D1", "terrain": "danxia", "distance_km": 12, "cumulative_climb_m": 380, "max_elevation_m": 720, "completion_rate": 0.86},
            {"trail_id": "S1", "terrain": "coastline", "distance_km": 10, "cumulative_climb_m": 250, "max_elevation_m": 200, "completion_rate": 0.85},
        ]
        survivors = self._prepare_survivors(raw)
        plan = self.quota.compute_quota_for_routes(target_k=6, scored_routes=[s.scored_route for s in survivors])
        packed = self.packer.pack_sequence(survivors, plan)
        self.assertEqual(packed.actual_k, 6)
        self.assertEqual(packed.consecutive_terrain_violations, 0)
        self.assertTrue(self.packer.verify_quota_alignment(packed, plan))

    def test_quota_alignment_verified_against_plan(self) -> None:
        """Packed sequence terrain counts match the Hamilton quota plan exactly."""
        raw = [
            {"trail_id": f"T-{i}", "terrain": t, "distance_km": 12 + i, "cumulative_climb_m": 300 + i * 100, "max_elevation_m": 600 + i * 300}
            for i, t in enumerate(["canyon", "canyon", "alpine_meadow", "alpine_meadow", "forest_trail", "danxia", "coastline"])
        ]
        survivors = self._prepare_survivors(raw)
        plan = self.quota.compute_quota_for_routes(target_k=5, scored_routes=[s.scored_route for s in survivors])
        packed = self.packer.pack_sequence(survivors, plan)
        self.assertTrue(self.packer.verify_quota_alignment(packed, plan))
        self.assertEqual(packed.actual_k, 5)

    def test_single_terrain_pool_relaxes_gracefully_without_dropping_slots(self) -> None:
        """When only one terrain is available, tail relaxation preserves exact quota count."""
        raw = [
            {"trail_id": f"C-{i}", "terrain": "canyon", "distance_km": 14, "cumulative_climb_m": 500 + i * 50, "max_elevation_m": 1200}
            for i in range(4)
        ]
        survivors = self._prepare_survivors(raw)
        plan = self.quota.compute_quota_for_routes(target_k=4, scored_routes=[s.scored_route for s in survivors])
        packed = self.packer.pack_sequence(survivors, plan)
        self.assertEqual(packed.actual_k, 4)
        self.assertGreater(packed.consecutive_terrain_violations, 0)
        self.assertEqual(packed.entries[-1].pack_reason, "fallback_tail_relaxation")

    def test_empty_survivors_returns_empty_packed_result(self) -> None:
        """Empty survivor list produces empty PackedSequenceResult safely."""
        plan = self.quota.compute_quota_plan(target_k=5, supply_by_terrain={"canyon": 0})
        packed = self.packer.pack_sequence([], plan)
        self.assertEqual(packed.actual_k, 0)
        self.assertEqual(len(packed.entries), 0)
        self.assertEqual(packed.consecutive_terrain_violations, 0)

    def test_diversity_metrics_report_distinct_terrains_and_bands(self) -> None:
        """measure_sequence_diversity reports accurate counts across terrains and bands."""
        raw = [
            {"trail_id": "A1", "terrain": "coastline", "distance_km": 8, "cumulative_climb_m": 200, "max_elevation_m": 180},
            {"trail_id": "A2", "terrain": "danxia", "distance_km": 14, "cumulative_climb_m": 520, "max_elevation_m": 1200},
            {"trail_id": "A3", "terrain": "alpine_meadow", "distance_km": 22, "cumulative_climb_m": 1150, "max_elevation_m": 3200},
            {"trail_id": "A4", "terrain": "canyon", "distance_km": 28, "cumulative_climb_m": 1550, "max_elevation_m": 4050},
        ]
        survivors = self._prepare_survivors(raw)
        plan = self.quota.compute_quota_for_routes(target_k=4, scored_routes=[s.scored_route for s in survivors])
        packed = self.packer.pack_sequence(survivors, plan)
        metrics = self.packer.measure_sequence_diversity(packed)
        self.assertEqual(metrics["actual_k"], 4)
        self.assertEqual(metrics["distinct_terrains"], 4)
        self.assertEqual(metrics["distinct_bands"], 4)

    def test_deterministic_ordering_on_identical_inputs(self) -> None:
        """Packing identical survivors and quota plan twice yields identical rank order."""
        raw = [
            {"trail_id": "R1", "terrain": "canyon", "distance_km": 15, "cumulative_climb_m": 600},
            {"trail_id": "R2", "terrain": "forest_trail", "distance_km": 15, "cumulative_climb_m": 600},
            {"trail_id": "R3", "terrain": "danxia", "distance_km": 15, "cumulative_climb_m": 600},
        ]
        survivors = self._prepare_survivors(raw)
        plan = self.quota.compute_quota_for_routes(target_k=3, scored_routes=[s.scored_route for s in survivors])
        p1 = self.packer.pack_sequence(survivors, plan)
        p2 = self.packer.pack_sequence(survivors, plan)
        self.assertEqual([e.trail_id for e in p1.entries], [e.trail_id for e in p2.entries])


if __name__ == "__main__":
    unittest.main()
