"""Unit tests for terrain_quota_matrix module covering  and ."""

from __future__ import annotations

import unittest

from trail_hiking_rank.terrain_quota_matrix import TerrainQuotaService
from trail_hiking_rank.trail_rank_config_db import PolicyConfigSnapshot


def _make_snapshot(config_hash: str, weights: dict[str, float], version: str = "v2") -> PolicyConfigSnapshot:
    return PolicyConfigSnapshot(
        policy_version=version,
        revision=2,
        config_hash=config_hash,
        terrain_weights=weights,
        rule_priorities={"P1_MUDSLIDE_EVACUATION": 100},
        active_closures=(),
        updated_at="2026-12-05T12:00:00Z",
    )


class TestTerrainQuotaMatrix(unittest.TestCase):
    """Independent unit tests for Hamilton largest-remainder conservation and hash invalidation."""

    def test_hamilton_quota_conservation_across_prime_targets(self) -> None:
        """Allocated slots across five terrains strictly sum to target_k."""
        svc = TerrainQuotaService()
        supply = {
            "canyon": 6,
            "alpine_meadow": 6,
            "forest_trail": 6,
            "danxia": 6,
            "coastline": 6,
        }
        for target_k in (1, 3, 5, 7, 11, 13, 17):
            plan = svc.compute_quota_plan(target_k=target_k, supply_by_terrain=supply)
            self.assertTrue(plan.conservation_verified)
            self.assertEqual(plan.total_allocated(), target_k)
            self.assertTrue(plan.respects_supply_caps())

    def test_supply_cap_overflow_redistributed_without_slot_loss(self) -> None:
        """Saturated terrain caps redistribute remaining slots to unsaturated terrains."""
        snap = _make_snapshot(
            "hash-skewed",
            {
                "canyon": 0.60,
                "alpine_meadow": 0.20,
                "forest_trail": 0.10,
                "danxia": 0.05,
                "coastline": 0.05,
            },
        )
        svc = TerrainQuotaService(initial_snapshot=snap)
        supply = {
            "canyon": 1,
            "alpine_meadow": 4,
            "forest_trail": 4,
            "danxia": 2,
            "coastline": 2,
        }
        plan = svc.compute_quota_plan(target_k=9, supply_by_terrain=supply)
        self.assertEqual(plan.allocations["canyon"], 1)
        self.assertEqual(plan.total_allocated(), 9)
        self.assertTrue(plan.conservation_verified)
        self.assertTrue(plan.respects_supply_caps())

    def test_total_supply_below_target_k_caps_cleanly(self) -> None:
        """When total supply < target_k, effective_k equals total supply with zero overflow."""
        svc = TerrainQuotaService()
        supply = {"canyon": 2, "alpine_meadow": 1, "forest_trail": 0, "danxia": 1, "coastline": 0}
        plan = svc.compute_quota_plan(target_k=10, supply_by_terrain=supply)
        self.assertEqual(plan.effective_k, 4)
        self.assertEqual(plan.total_allocated(), 4)
        self.assertEqual(plan.allocations["forest_trail"], 0)
        self.assertEqual(plan.allocations["coastline"], 0)

    def test_zero_and_negative_weights_fallback_to_uniform(self) -> None:
        """All-zero or negative policy weights sanitize to uniform distribution safely."""
        snap = _make_snapshot(
            "hash-zero-w",
            {"canyon": -1.0, "alpine_meadow": 0.0, "forest_trail": 0.0, "danxia": 0.0, "coastline": 0.0},
        )
        svc = TerrainQuotaService(initial_snapshot=snap)
        supply = {t: 5 for t in ("canyon", "alpine_meadow", "forest_trail", "danxia", "coastline")}
        plan = svc.compute_quota_plan(target_k=5, supply_by_terrain=supply)
        self.assertEqual(plan.total_allocated(), 5)
        for val in plan.allocations.values():
            self.assertEqual(val, 1)

    def test_config_hash_update_invalidates_quota_cache(self) -> None:
        """Publishing a new config_hash clears memoized quota cache and recomputes."""
        snap1 = _make_snapshot(
            "hash-v1",
            {"canyon": 0.2, "alpine_meadow": 0.2, "forest_trail": 0.2, "danxia": 0.2, "coastline": 0.2},
        )
        svc = TerrainQuotaService(initial_snapshot=snap1)
        supply = {t: 5 for t in ("canyon", "alpine_meadow", "forest_trail", "danxia", "coastline")}

        first = svc.compute_quota_plan(target_k=5, supply_by_terrain=supply)
        second = svc.compute_quota_plan(target_k=5, supply_by_terrain=supply)
        self.assertFalse(first.cache_hit)
        self.assertTrue(second.cache_hit)

        snap2 = _make_snapshot(
            "hash-v2",
            {"canyon": 0.0, "alpine_meadow": 0.8, "forest_trail": 0.2, "danxia": 0.0, "coastline": 0.0},
        )
        svc.on_config_update(snap2)
        self.assertEqual(svc.active_config_hash, "hash-v2")
        self.assertEqual(svc.invalidation_count, 2)

        after = svc.compute_quota_plan(target_k=5, supply_by_terrain=supply)
        self.assertFalse(after.cache_hit)
        self.assertEqual(after.config_hash, "hash-v2")
        self.assertEqual(after.allocations["alpine_meadow"], 4)

    def test_zero_target_k_returns_zero_allocations(self) -> None:
        """Zero requested slots produces valid zero-allocation conserved plan."""
        svc = TerrainQuotaService()
        plan = svc.compute_quota_plan(target_k=0, supply_by_terrain={"canyon": 3})
        self.assertEqual(plan.effective_k, 0)
        self.assertEqual(plan.total_allocated(), 0)
        self.assertTrue(plan.conservation_verified)


if __name__ == "__main__":
    unittest.main()
