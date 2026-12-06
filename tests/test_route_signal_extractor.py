"""Unit tests for route_signal_extractor module including  empty-candidate guard."""

from __future__ import annotations

import math
import unittest

from trail_hiking_rank.route_signal_extractor import (
    TERRAIN_LABELS,
    RouteSignalExtractorService,
)


class TestRouteSignalExtractor(unittest.TestCase):
    """Independent unit tests for outdoor trail signal parsing and sanitization."""

    def setUp(self) -> None:
        self.service = RouteSignalExtractorService()

    def test_empty_and_zero_k_candidate_guard(self) -> None:
        """Empty pools and requested_k<=0 return safe EMPTY_CANDIDATES diagnostics."""
        empty_batch = self.service.extract_batch([], requested_k=8)
        self.assertTrue(empty_batch.is_empty)
        self.assertEqual(empty_batch.diagnostics.status, "EMPTY_CANDIDATES")
        self.assertIn("empty_candidate_pool", empty_batch.diagnostics.warnings)

        none_batch = self.service.extract_batch(None, requested_k=6)
        self.assertTrue(none_batch.is_empty)
        self.assertEqual(none_batch.diagnostics.status, "EMPTY_CANDIDATES")

        zero_k_batch = self.service.extract_batch(
            [{"trail_id": "TRL-1", "terrain": "canyon", "distance_km": 10.0}],
            requested_k=0,
        )
        self.assertTrue(zero_k_batch.is_empty)
        self.assertEqual(zero_k_batch.diagnostics.status, "EMPTY_CANDIDATES")
        self.assertIn("requested_k_zero", zero_k_batch.diagnostics.warnings)

    def test_all_corrupted_candidates_guarded(self) -> None:
        """Pool containing only unidentifiable or non-dict entries degrades cleanly."""
        bad_pool = [None, "corrupt", {}, {"trail_id": "   "}, 12345]
        batch = self.service.extract_batch(bad_pool, requested_k=5)
        self.assertTrue(batch.is_empty)
        self.assertEqual(batch.diagnostics.status, "EMPTY_CANDIDATES")
        self.assertEqual(batch.diagnostics.dropped_count, len(bad_pool))

    def test_dirty_numeric_clamping_and_terrain_fallback(self) -> None:
        """Dirty negative distances, NaN climbs, and unknown terrains sanitize without crash."""
        dirty = [
            {
                "trail_id": "TRL-BAD",
                "name": "Dirty Trail",
                "region": "west_sichuan",
                "terrain": "unknown_swamp",
                "distance_km": -8.5,
                "cumulative_climb_m": "NaN",
                "max_elevation_m": None,
                "completion_rate": 1.8,
                "logged_exposure_pos": 0,
                "propensity_score": 0.0,
                "tags": "not-a-list",
            }
        ]
        batch = self.service.extract_batch(dirty, requested_k=4)
        self.assertEqual(batch.diagnostics.status, "OK")
        self.assertEqual(batch.diagnostics.sanitized_count, 1)
        sig = batch.candidates[0]
        self.assertIn(sig.terrain, TERRAIN_LABELS)
        self.assertEqual(sig.distance_km, 0.5)
        self.assertTrue(math.isfinite(sig.cumulative_climb_m))
        self.assertEqual(sig.completion_rate, 1.0)
        self.assertEqual(sig.logged_exposure_pos, 1)
        self.assertEqual(sig.propensity_score, 0.01)

    def test_chinese_terrain_synonyms_canonicalized(self) -> None:
        """Chinese and alias terrain labels map onto the five canonical terrain categories."""
        raw = [
            {"trail_id": "T1", "terrain": "峡谷", "distance_km": 12.0, "cumulative_climb_m": 400},
            {"trail_id": "T2", "terrain": "高山草甸", "distance_km": 14.0, "cumulative_climb_m": 600},
            {"trail_id": "T3", "terrain": "林道", "distance_km": 10.0, "cumulative_climb_m": 300},
            {"trail_id": "T4", "terrain": "丹霞", "distance_km": 11.0, "cumulative_climb_m": 350},
            {"trail_id": "T5", "terrain": "海岸线", "distance_km": 9.0, "cumulative_climb_m": 200},
        ]
        batch = self.service.extract_batch(raw, requested_k=5)
        supply = self.service.summarize_terrain_supply(batch)
        for label in TERRAIN_LABELS:
            self.assertEqual(supply[label], 1)

    def test_duplicate_trail_id_deduplicated(self) -> None:
        """Duplicate trail_id rows are dropped with explicit duplicate warning."""
        raw = [
            {"trail_id": "TRL-DUP", "name": "First", "terrain": "danxia"},
            {"trail_id": "TRL-DUP", "name": "Duplicate", "terrain": "canyon"},
        ]
        batch = self.service.extract_batch(raw, requested_k=4)
        self.assertEqual(len(batch.candidates), 1)
        self.assertEqual(batch.candidates[0].name, "First")
        self.assertIn("duplicate_trail_id:TRL-DUP", batch.diagnostics.warnings)

    def test_elevation_band_classification_and_quality_report(self) -> None:
        """Elevation bands and composite effort profiles classify accurately across tiers."""
        low = self.service.describe_effort_profile(8.0, 220.0, 320.0)
        high = self.service.describe_effort_profile(28.0, 1550.0, 4150.0)
        self.assertEqual(low["elevation_band"], "lowland_leisure")
        self.assertEqual(high["elevation_band"], "extreme_ascent")
        self.assertGreater(high["effort_index"], low["effort_index"])

        batch = self.service.extract_batch(
            [{"trail_id": "T-Q1", "terrain": "coastline", "distance_km": 9.0, "cumulative_climb_m": 250}],
            requested_k=3,
        )
        report = self.service.inspect_quality_report(batch)
        self.assertEqual(report["terrain_supply"]["coastline"], 1)
        self.assertEqual(len(self.service.filter_by_terrain(batch, "coastline")), 1)


if __name__ == "__main__":
    unittest.main()
