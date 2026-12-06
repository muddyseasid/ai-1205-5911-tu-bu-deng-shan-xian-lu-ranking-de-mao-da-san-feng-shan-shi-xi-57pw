"""Service layer for terrain quota allocation with policy config_hash cache invalidation."""

from __future__ import annotations

from typing import Sequence

from trail_hiking_rank.core import load_json_config
from trail_hiking_rank.route_signal_extractor.contracts import TERRAIN_LABELS
from trail_hiking_rank.terrain_quota_matrix.contracts import TerrainQuotaPlan
from trail_hiking_rank.terrain_quota_matrix.terrain_quota import (
    allocate_terrain_quotas_hamilton,
    count_supply_by_terrain,
    sanitize_terrain_weights,
)
from trail_hiking_rank.trail_effort_ranker.contracts import EffortScoredRoute
from trail_hiking_rank.trail_rank_config_db.contracts import PolicyConfigSnapshot


class TerrainQuotaService:
    """Computes conserved terrain quotas and invalidates memoized plans on config_hash change."""

    def __init__(self, initial_snapshot: PolicyConfigSnapshot | None = None) -> None:
        default_weights = load_json_config("configs/trail_defaults.json").get(
            "terrain_quotas",
            {t: 0.2 for t in TERRAIN_LABELS},
        )
        self._weights = sanitize_terrain_weights({str(k): float(v) for k, v in default_weights.items()})
        self._active_config_hash = "default-bootstrap"
        self._policy_version = "v0-bootstrap"
        self._quota_cache: dict[tuple[str, int, tuple[tuple[str, int], ...]], TerrainQuotaPlan] = {}
        self._invalidation_count = 0
        if initial_snapshot is not None:
            self.on_config_update(initial_snapshot)

    @property
    def subscriber_name(self) -> str:
        """Stable subscriber name registered in TrailConfigService."""
        return "terrain_quota_matrix"

    @property
    def active_config_hash(self) -> str:
        """Return currently bound policy config_hash."""
        return self._active_config_hash

    @property
    def invalidation_count(self) -> int:
        """Return count of cache invalidations triggered by config_hash updates."""
        return self._invalidation_count

    def on_config_update(self, snapshot: PolicyConfigSnapshot) -> None:
        """Clear memoized quota cache and adopt updated weights when config_hash changes."""
        if snapshot.config_hash != self._active_config_hash:
            self._quota_cache.clear()
            self._invalidation_count += 1
        self._active_config_hash = snapshot.config_hash
        self._policy_version = snapshot.policy_version
        self._weights = sanitize_terrain_weights(snapshot.terrain_weights)

    def compute_quota_plan(self, target_k: int, supply_by_terrain: dict[str, int]) -> TerrainQuotaPlan:
        """Compute or fetch cached conserved terrain quota plan for given target_k and supply."""
        supply_key = tuple((t, max(0, int(supply_by_terrain.get(t, 0)))) for t in TERRAIN_LABELS)
        cache_key = (self._active_config_hash, max(0, int(target_k)), supply_key)
        cached = self._quota_cache.get(cache_key)
        if cached is not None:
            return TerrainQuotaPlan(
                target_k=cached.target_k,
                effective_k=cached.effective_k,
                config_hash=cached.config_hash,
                policy_version=cached.policy_version,
                allocations=dict(cached.allocations),
                supply_by_terrain=dict(cached.supply_by_terrain),
                remainders=dict(cached.remainders),
                conservation_verified=cached.conservation_verified,
                cache_hit=True,
            )

        allocations, remainders, effective_k = allocate_terrain_quotas_hamilton(
            target_k=target_k,
            weights=self._weights,
            supply_by_terrain=dict(supply_key),
        )
        conserved = sum(allocations.values()) == effective_k and all(
            0 <= allocations[t] <= dict(supply_key)[t] for t in TERRAIN_LABELS
        )
        plan = TerrainQuotaPlan(
            target_k=max(0, int(target_k)),
            effective_k=effective_k,
            config_hash=self._active_config_hash,
            policy_version=self._policy_version,
            allocations=allocations,
            supply_by_terrain=dict(supply_key),
            remainders=remainders,
            conservation_verified=conserved,
            cache_hit=False,
        )
        self._quota_cache[cache_key] = plan
        return plan

    def compute_quota_for_routes(
        self,
        target_k: int,
        scored_routes: Sequence[EffortScoredRoute],
    ) -> TerrainQuotaPlan:
        """Compute terrain quota plan directly from surviving EffortScoredRoute candidates."""
        supply = count_supply_by_terrain(scored_routes)
        return self.compute_quota_plan(target_k=target_k, supply_by_terrain=supply)
