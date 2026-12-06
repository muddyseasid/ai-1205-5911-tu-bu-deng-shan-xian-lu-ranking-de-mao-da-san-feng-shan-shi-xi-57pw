"""Unit tests for storm_closure_decay module covering  and ."""

from __future__ import annotations

import unittest

from trail_hiking_rank.route_signal_extractor import RouteSignalExtractorService
from trail_hiking_rank.storm_closure_decay import StormClosureDecayService
from trail_hiking_rank.trail_effort_ranker import (
    HikerQueryContext,
    TrailEffortRankerService,
)
from trail_hiking_rank.trail_rank_config_db import PolicyConfigSnapshot


class TestStormClosureDecay(unittest.TestCase):
    """Independent unit tests for multi-rule storm closure arbitration and time decay."""

    def setUp(self) -> None:
        self.extractor = RouteSignalExtractorService()
        self.ranker = TrailEffortRankerService()

    def _build_scored(self):
        batch = self.extractor.extract_batch(
            [
                {
                    "trail_id": "TRL-103",
                    "name": "Tiger Leaping Canyon",
                    "region": "yunnan_shangrila",
                    "terrain": "canyon",
                    "distance_km": 18.0,
                    "cumulative_climb_m": 900,
                    "max_elevation_m": 2500,
                    "completion_rate": 0.90,
                    "propensity_score": 0.4,
                },
                {
                    "trail_id": "TRL-109",
                    "name": "Taihang Gorge",
                    "region": "taihang_gorge",
                    "terrain": "canyon",
                    "distance_km": 16.0,
                    "cumulative_climb_m": 700,
                    "max_elevation_m": 1500,
                    "completion_rate": 0.88,
                    "propensity_score": 0.45,
                },
                {
                    "trail_id": "TRL-112",
                    "name": "Zhagana Alpine",
                    "region": "gansu_gannan",
                    "terrain": "alpine_meadow",
                    "distance_km": 22.0,
                    "cumulative_climb_m": 1100,
                    "max_elevation_m": 3800,
                    "completion_rate": 0.85,
                    "propensity_score": 0.35,
                },
            ],
            requested_k=5,
        )
        query = HikerQueryContext(query_id="Q-STORM", query_text="周末峡谷高山徒步")
        return self.ranker.score_candidates(batch.candidates, query).scored_routes

    def test_higher_priority_rule_wins_regardless_of_alert_order(self) -> None:
        """P1 mudslide alert beats P5 advisory even when P5 appears first in input."""
        scored = self._build_scored()
        alerts_order_a = [
            {
                "alert_id": "A-LOW",
                "trail_id": "TRL-103",
                "region": "yunnan_shangrila",
                "rule_code": "P5_ADVISORY_CAUTION",
                "rainfall_mm_24h": 12.0,
                "issued_at": "2026-12-05T10:00:00Z",
                "expires_at": "2026-12-06T12:00:00Z",
                "reason": "light rain",
            },
            {
                "alert_id": "A-HIGH",
                "trail_id": "TRL-103",
                "region": "yunnan_shangrila",
                "rule_code": "P1_MUDSLIDE_EVACUATION",
                "rainfall_mm_24h": 95.0,
                "issued_at": "2026-12-05T11:00:00Z",
                "expires_at": "2026-12-06T18:00:00Z",
                "reason": "mudslide evacuation",
            },
        ]
        alerts_order_b = list(reversed(alerts_order_a))

        svc = StormClosureDecayService()
        res_a = svc.evaluate_routes(scored, reference_time="2026-12-05T12:00:00Z", extra_alerts=alerts_order_a)
        res_b = svc.evaluate_routes(scored, reference_time="2026-12-05T12:00:00Z", extra_alerts=alerts_order_b)

        self.assertEqual(len(res_a.eliminated), 1)
        self.assertEqual(res_a.eliminated[0].winning_rule_code, "P1_MUDSLIDE_EVACUATION")
        self.assertEqual(res_b.eliminated[0].winning_rule_code, "P1_MUDSLIDE_EVACUATION")
        self.assertEqual([s.scored_route.signal.trail_id for s in res_a.survivors], [s.scored_route.signal.trail_id for s in res_b.survivors])

    def test_rainfall_surge_hard_cutoff_vs_soft_decay(self) -> None:
        """P3 rainfall surge hard-excludes when >= 65mm and soft-decays when below cutoff."""
        scored = self._build_scored()
        svc = StormClosureDecayService()
        alerts = [
            {
                "alert_id": "R-HARD",
                "trail_id": "TRL-112",
                "region": "gansu_gannan",
                "rule_code": "P3_RAINFALL_SURGE_CUTOFF",
                "rainfall_mm_24h": 72.0,
                "issued_at": "2026-12-05T11:00:00Z",
                "expires_at": "2026-12-06T12:00:00Z",
                "reason": "heavy storm cutoff",
            },
            {
                "alert_id": "R-SOFT",
                "trail_id": "TRL-109",
                "region": "taihang_gorge",
                "rule_code": "P4_FLASH_FLOOD_DECAY",
                "rainfall_mm_24h": 35.0,
                "issued_at": "2026-12-05T11:00:00Z",
                "expires_at": "2026-12-06T12:00:00Z",
                "reason": "creek rise",
            },
        ]
        res = svc.evaluate_routes(scored, reference_time="2026-12-05T12:00:00Z", extra_alerts=alerts)
        elim_ids = {e.trail_id for e in res.eliminated}
        self.assertIn("TRL-112", elim_ids)
        surv_map = {s.scored_route.signal.trail_id: s for s in res.survivors}
        self.assertIn("TRL-109", surv_map)
        self.assertLess(surv_map["TRL-109"].decay_factor, 1.0)
        self.assertGreaterEqual(surv_map["TRL-109"].decay_factor, svc.soft_decay_floor)

    def test_exponential_time_decay_recovers_over_hours(self) -> None:
        """Older soft alerts recover score closer to 1.0 than freshly issued alerts."""
        scored = self._build_scored()
        svc = StormClosureDecayService()
        fresh_alert = [
            {
                "alert_id": "T-FRESH",
                "trail_id": "TRL-109",
                "region": "taihang_gorge",
                "rule_code": "P4_FLASH_FLOOD_DECAY",
                "rainfall_mm_24h": 30.0,
                "issued_at": "2026-12-05T11:30:00Z",
                "expires_at": "2026-12-07T12:00:00Z",
            }
        ]
        old_alert = [
            {
                "alert_id": "T-OLD",
                "trail_id": "TRL-109",
                "region": "taihang_gorge",
                "rule_code": "P4_FLASH_FLOOD_DECAY",
                "rainfall_mm_24h": 30.0,
                "issued_at": "2026-12-04T00:00:00Z",
                "expires_at": "2026-12-07T12:00:00Z",
            }
        ]
        fresh_res = svc.evaluate_routes(scored, reference_time="2026-12-05T12:00:00Z", extra_alerts=fresh_alert)
        old_res = svc.evaluate_routes(scored, reference_time="2026-12-05T12:00:00Z", extra_alerts=old_alert)
        fresh_f = next(s.decay_factor for s in fresh_res.survivors if s.scored_route.signal.trail_id == "TRL-109")
        old_f = next(s.decay_factor for s in old_res.survivors if s.scored_route.signal.trail_id == "TRL-109")
        self.assertGreater(old_f, fresh_f)

    def test_dirty_malformed_and_expired_alerts_ignored(self) -> None:
        """Malformed timestamps and expired closure alerts are safely ignored without crashing."""
        scored = self._build_scored()
        svc = StormClosureDecayService()
        dirty = [
            {"alert_id": "D1", "trail_id": "TRL-103", "rule_code": "P1_MUDSLIDE_EVACUATION", "issued_at": "bad-ts", "expires_at": "2026-12-06T00:00:00Z"},
            {"alert_id": "D2", "trail_id": "TRL-109", "rule_code": "P2_OFFICIAL_CLOSURE", "issued_at": "2026-12-04T00:00:00Z", "expires_at": "2026-12-05T08:00:00Z"},
            "not-a-dict",
        ]
        res = svc.evaluate_routes(scored, reference_time="2026-12-05T12:00:00Z", extra_alerts=dirty)
        self.assertEqual(res.ignored_stale_alerts, 3)
        self.assertEqual(len(res.eliminated), 0)
        self.assertEqual(len(res.survivors), 3)

    def test_region_wildcard_closure_matches_all_trails_in_region(self) -> None:
        """Wildcard trail_id='*' closures apply to all trails within the matching region."""
        scored = self._build_scored()
        svc = StormClosureDecayService()
        res = svc.evaluate_routes(
            scored,
            reference_time="2026-12-05T12:00:00Z",
            extra_alerts=[
                {
                    "alert_id": "REG-01",
                    "trail_id": "*",
                    "region": "yunnan_shangrila",
                    "rule_code": "P2_OFFICIAL_CLOSURE",
                    "rainfall_mm_24h": 50.0,
                    "issued_at": "2026-12-05T09:00:00Z",
                    "expires_at": "2026-12-06T09:00:00Z",
                    "reason": "regional reserve closed",
                }
            ],
        )
        self.assertEqual([e.trail_id for e in res.eliminated], ["TRL-103"])

    def test_config_hash_update_invalidates_closure_cache(self) -> None:
        """Updating policy config_hash clears cached closure index and adopts new alerts."""
        snap1 = PolicyConfigSnapshot(
            policy_version="v1",
            revision=1,
            config_hash="closure-hash-1",
            terrain_weights={"canyon": 1.0},
            rule_priorities={"P1_MUDSLIDE_EVACUATION": 100},
            active_closures=(),
            updated_at="2026-12-05T10:00:00Z",
        )
        svc = StormClosureDecayService(initial_snapshot=snap1)
        alerts_1, _ = svc.get_normalized_alerts("2026-12-05T12:00:00Z")
        self.assertEqual(len(alerts_1), 0)

        snap2 = PolicyConfigSnapshot(
            policy_version="v2",
            revision=2,
            config_hash="closure-hash-2",
            terrain_weights={"canyon": 1.0},
            rule_priorities={"P1_MUDSLIDE_EVACUATION": 100},
            active_closures=(
                {
                    "alert_id": "ALT-NEW",
                    "trail_id": "TRL-103",
                    "region": "yunnan_shangrila",
                    "rule_code": "P1_MUDSLIDE_EVACUATION",
                    "rainfall_mm_24h": 88.0,
                    "issued_at": "2026-12-05T11:00:00Z",
                    "expires_at": "2026-12-06T12:00:00Z",
                    "reason": "new closure",
                },
            ),
            updated_at="2026-12-05T11:05:00Z",
        )
        svc.on_config_update(snap2)
        self.assertEqual(svc.active_config_hash, "closure-hash-2")
        self.assertEqual(svc.invalidation_count, 2)
        winner = svc.inspect_trail_alert("TRL-103", "yunnan_shangrila", "2026-12-05T12:00:00Z")
        self.assertIsNotNone(winner)
        self.assertEqual(winner.alert_id, "ALT-NEW")


if __name__ == "__main__":
    unittest.main()
