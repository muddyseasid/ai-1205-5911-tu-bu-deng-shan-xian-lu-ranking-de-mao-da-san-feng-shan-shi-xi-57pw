"""Service layer for terrain quota allocation with policy config_hash cache invalidation."""

from __future__ import annotations

from typing import Any, Sequence

from trail_hiking_rank.core import load_json_config
from trail_hiking_rank.route_signal_extractor.contracts import TERRAIN_LABELS
from trail_hiking_rank.terrain_quota_matrix.contracts import TerrainQuotaPlan
from trail_hiking_rank.terrain_quota_matrix.terrain_quota import (
    DEFAULT_ADAPTIVE_BOOST_FACTOR,
    DEFAULT_ADAPTIVE_MAX_NAMED_WEIGHT,
    DEFAULT_ADAPTIVE_NAMED_SUPPLY_MIN,
    allocate_terrain_quotas_hamilton,
    count_supply_by_terrain,
    recompute_adaptive_terrain_weights,
    sanitize_terrain_weights,
)
from trail_hiking_rank.trail_effort_ranker.contracts import EffortScoredRoute
from trail_hiking_rank.trail_rank_config_db.contracts import PolicyConfigSnapshot


class TerrainQuotaService:
    """Computes conserved terrain quotas and invalidates memoized plans on config_hash change."""

    def __init__(self, initial_snapshot: PolicyConfigSnapshot | None = None) -> None:
        defaults_doc = load_json_config("configs/trail_defaults.json")
        default_weights = defaults_doc.get(
            "terrain_quotas",
            {t: 0.2 for t in TERRAIN_LABELS},
        )
        adaptive_cfg = defaults_doc.get("adaptive_quota", {}) if isinstance(defaults_doc, dict) else {}
        self._adaptive_enabled = bool(adaptive_cfg.get("enabled", True))
        self._adaptive_boost_factor = float(
            adaptive_cfg.get("intent_boost_factor", DEFAULT_ADAPTIVE_BOOST_FACTOR)
        )
        self._adaptive_max_named_weight = float(
            adaptive_cfg.get("max_named_weight", DEFAULT_ADAPTIVE_MAX_NAMED_WEIGHT)
        )
        self._adaptive_named_supply_min = int(
            adaptive_cfg.get("named_supply_min", DEFAULT_ADAPTIVE_NAMED_SUPPLY_MIN)
        )
        self._weights = sanitize_terrain_weights({str(k): float(v) for k, v in default_weights.items()})
        self._active_config_hash = "default-bootstrap"
        self._policy_version = "v0-bootstrap"
        self._quota_cache: dict[tuple[str, int, tuple[tuple[str, int], ...]], TerrainQuotaPlan] = {}
        self._adaptive_cache: dict[tuple[Any, ...], TerrainQuotaPlan] = {}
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
            self._adaptive_cache.clear()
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
        intent_terrains: Sequence[str] | None = None,
        query_text: str = "",
    ) -> TerrainQuotaPlan:
        """Compute terrain quota plan directly from surviving EffortScoredRoute candidates.

        When ``intent_terrains`` is supplied (or ``query_text`` names terrains), the
        policy weights are first recomputed from query intent and safe supply so the
        named terrain receives extra conserved slots whenever supply allows. With no
        intent the immutable policy weights drive the unchanged Hamilton allocation.
        """
        supply = count_supply_by_terrain(scored_routes)
        if intent_terrains is None and not query_text:
            return self.compute_quota_plan(target_k=target_k, supply_by_terrain=supply)
        return self.compute_query_quota_plan(
            target_k=target_k,
            supply_by_terrain=supply,
            intent_terrains=intent_terrains or (),
            query_text=query_text,
        )

    def compute_query_quota_plan(
        self,
        target_k: int,
        scored_routes: Sequence[EffortScoredRoute] | None = None,
        supply_by_terrain: dict[str, int] | None = None,
        intent_terrains: Sequence[str] = (),
        query_text: str = "",
    ) -> TerrainQuotaPlan:
        """Compute an intent/supply-adaptive conserved quota plan for one query.

        Supply is counted from the post-closure surviving routes (i.e. the safe
        open supply); beginner-filtered and closure-eliminated routes are absent.
        """
        if supply_by_terrain is None:
            supply = count_supply_by_terrain(scored_routes or ())
        else:
            supply = {
                terrain: max(0, int(supply_by_terrain.get(terrain, 0)))
                for terrain in TERRAIN_LABELS
            }

        intent = tuple(str(t) for t in intent_terrains if str(t) in TERRAIN_LABELS)
        if not intent and query_text:
            # Lazy facade import keeps the terrain module DAG below the extractor
            # public facade while reusing the canonical Chinese/English intent lexicon.
            from trail_hiking_rank.route_signal_extractor import detect_terrain_intent

            intent = detect_terrain_intent(query_text)

        supply_key = tuple((t, supply[t]) for t in TERRAIN_LABELS)
        cache_key = (
            self._active_config_hash,
            max(0, int(target_k)),
            supply_key,
            intent,
            self._adaptive_enabled,
            round(self._adaptive_boost_factor, 6),
            round(self._adaptive_max_named_weight, 6),
            self._adaptive_named_supply_min,
            tuple(sorted(self._weights.items())),
        )
        cached = self._adaptive_cache.get(cache_key)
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
                intent_terrains=tuple(cached.intent_terrains),
                base_weights=dict(cached.base_weights),
                adaptive_weights=dict(cached.adaptive_weights),
                adaptive_applied=cached.adaptive_applied,
                adaptive_diagnostics=dict(cached.adaptive_diagnostics),
            )

        adaptive_weights, diagnostics = recompute_adaptive_terrain_weights(
            base_weights=self._weights,
            intent_terrains=intent,
            supply_by_terrain=supply,
            boost_factor=self._adaptive_boost_factor,
            max_named_weight=self._adaptive_max_named_weight,
            named_supply_min=self._adaptive_named_supply_min,
            enabled=self._adaptive_enabled,
        )
        allocations, remainders, effective_k = allocate_terrain_quotas_hamilton(
            target_k=target_k,
            weights=adaptive_weights,
            supply_by_terrain=dict(supply_key),
        )
        conserved = sum(allocations.values()) == effective_k and all(
            0 <= allocations[t] <= supply[t] for t in TERRAIN_LABELS
        )
        adaptive_applied = bool(diagnostics.get("boosted_terrains"))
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
            intent_terrains=intent,
            base_weights=dict(self._weights),
            adaptive_weights=dict(adaptive_weights),
            adaptive_applied=adaptive_applied,
            adaptive_diagnostics=diagnostics,
        )
        self._adaptive_cache[cache_key] = plan
        return plan

    def compute_adaptive_quota(
        self,
        target_k: int,
        scored_routes: Sequence[EffortScoredRoute],
        intent_terrains: Sequence[str] = (),
        query_text: str = "",
    ) -> TerrainQuotaPlan:
        """Intent/supply-adaptive quota entry point named for the feature contract."""
        return self.compute_query_quota_plan(
            target_k=target_k,
            scored_routes=scored_routes,
            intent_terrains=intent_terrains,
            query_text=query_text,
        )
