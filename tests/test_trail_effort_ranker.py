"""Unit tests for trail_effort_ranker module covering , , and ."""

from __future__ import annotations

import math
import unittest

from trail_hiking_rank.route_signal_extractor import RouteSignalExtractorService
from trail_hiking_rank.trail_effort_ranker import (
    HikerQueryContext,
    TrailEffortRankerService,
)


class TestTrailEffortRanker(unittest.TestCase):
    """Independent unit tests for dual-path scoring, IPS, Softmax stability, and OOD guard."""

    def setUp(self) -> None:
        self.extractor = RouteSignalExtractorService()
        self.ranker = TrailEffortRankerService()

    def test_max_shift_softmax_extreme_logits_no_overflow(self) -> None:
        """Extreme positive/negative logits never overflow and sum strictly to 1.0."""
        extreme_logits = [1400.0, 1399.5, 1398.0, -5000.0]
        probs = self.ranker.calibrate_probabilities(extreme_logits, temperature=0.5)
        self.assertEqual(len(probs), 4)
        self.assertTrue(all(math.isfinite(p) and p >= 0.0 for p in probs))
        self.assertAlmostEqual(sum(probs), 1.0, places=9)
        self.assertGreater(probs[0], probs[1])
        self.assertGreater(probs[1], probs[2])
        self.assertLess(probs[3], 1e-9)

    def test_zero_or_negative_temperature_clamped(self) -> None:
        """Non-positive or NaN temperatures clamp safely without ZeroDivisionError."""
        logits = [2.4, 1.8, 0.5]
        probs_zero = self.ranker.calibrate_probabilities(logits, temperature=0.0)
        probs_neg = self.ranker.calibrate_probabilities(logits, temperature=-2.0)
        probs_nan = self.ranker.calibrate_probabilities(logits, temperature=float("nan"))
        for probs in (probs_zero, probs_neg, probs_nan):
            self.assertAlmostEqual(sum(probs), 1.0, places=9)
            self.assertTrue(all(math.isfinite(p) for p in probs))

    def test_ips_weight_clipped_and_zero_safe(self) -> None:
        """Zero, negative, or NaN propensity scores never explode IPS weight."""
        w_zero = self.ranker.compute_position_ips(0.0)
        w_neg = self.ranker.compute_position_ips(-0.5)
        w_nan = self.ranker.compute_position_ips(float("nan"))
        w_top = self.ranker.compute_position_ips(0.95)
        w_tail = self.ranker.compute_position_ips(0.15)

        for w in (w_zero, w_neg, w_nan):
            self.assertTrue(math.isfinite(w))
            self.assertLessEqual(w, self.ranker.max_ips_clip)
            self.assertGreater(w, 0.0)
        self.assertGreater(w_tail, w_top)

    def test_ips_debiasing_lifts_underexposed_high_completion_trail(self) -> None:
        """Deep-position trail with matching effort & high completion benefits from IPS."""
        batch = self.extractor.extract_batch(
            [
                {
                    "trail_id": "TRL-TOP-EXPOSED",
                    "terrain": "forest_trail",
                    "distance_km": 15.0,
                    "cumulative_climb_m": 700,
                    "max_elevation_m": 1500,
                    "completion_rate": 0.85,
                    "logged_exposure_pos": 1,
                    "propensity_score": 0.92,
                },
                {
                    "trail_id": "TRL-DEEP-HIDDEN",
                    "terrain": "forest_trail",
                    "distance_km": 15.0,
                    "cumulative_climb_m": 700,
                    "max_elevation_m": 1500,
                    "completion_rate": 0.85,
                    "logged_exposure_pos": 9,
                    "propensity_score": 0.14,
                },
            ],
            requested_k=2,
        )
        query = HikerQueryContext(
            query_id="Q-IPS",
            query_text="周末中级林道徒步",
            fitness_level="intermediate",
            target_distance_km=15.0,
            target_climb_m=700.0,
        )
        ranked = self.ranker.score_candidates(batch.candidates, query)
        self.assertFalse(ranked.ood_rejected)
        self.assertEqual(ranked.scored_routes[0].signal.trail_id, "TRL-DEEP-HIDDEN")
        self.assertGreater(ranked.scored_routes[0].ips_weight, ranked.scored_routes[1].ips_weight)

    def test_ood_non_outdoor_query_rejected(self) -> None:
        """Urban non-outdoor queries and blank strings are cleanly rejected as OOD."""
        batch = self.extractor.extract_batch(
            [{"trail_id": "TRL-1", "terrain": "canyon", "distance_km": 12.0, "cumulative_climb_m": 400}],
            requested_k=4,
        )
        for bad_text in ("市中心商圈奶茶店打卡与电影院IMAX选座", "subway mall shopping", "   ", "!!!"):
            query = HikerQueryContext(query_id="Q-OOD", query_text=bad_text)
            ranked = self.ranker.score_candidates(batch.candidates, query)
            self.assertTrue(ranked.ood_rejected, msg=f"Expected OOD rejection for: {bad_text}")
            self.assertEqual(len(ranked.scored_routes), 0)
            self.assertNotEqual(ranked.rejection_reason, "")

    def test_in_domain_fitness_matching_orders_correctly(self) -> None:
        """Beginner query ranks gentle low-climb trail ahead of extreme alpine ascent."""
        batch = self.extractor.extract_batch(
            [
                {
                    "trail_id": "TRL-EASY",
                    "terrain": "coastline",
                    "distance_km": 9.0,
                    "cumulative_climb_m": 250,
                    "max_elevation_m": 180,
                    "completion_rate": 0.94,
                    "propensity_score": 0.5,
                    "tags": ["入门徒步", "海岸线"],
                },
                {
                    "trail_id": "TRL-HARD",
                    "terrain": "alpine_meadow",
                    "distance_km": 32.0,
                    "cumulative_climb_m": 1750,
                    "max_elevation_m": 4200,
                    "completion_rate": 0.72,
                    "propensity_score": 0.5,
                    "tags": ["重装", "高海拔"],
                },
            ],
            requested_k=2,
        )
        query = HikerQueryContext(
            query_id="Q-BEG",
            query_text="入门海岸线轻徒步",
            fitness_level="beginner",
            target_distance_km=9.0,
            target_climb_m=260.0,
        )
        ranked = self.ranker.score_candidates(batch.candidates, query)
        self.assertFalse(ranked.ood_rejected)
        self.assertEqual(ranked.scored_routes[0].signal.trail_id, "TRL-EASY")
        self.assertAlmostEqual(sum(r.calibrated_prob for r in ranked.scored_routes), 1.0, places=5)


if __name__ == "__main__":
    unittest.main()
