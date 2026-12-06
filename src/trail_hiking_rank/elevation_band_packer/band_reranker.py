"""Greedy elevation-band and terrain anti-clustering reranker preserving quota conservation."""

from __future__ import annotations

from typing import Sequence

from trail_hiking_rank.elevation_band_packer.contracts import (
    PackedSequenceResult,
    PackedTrailEntry,
)
from trail_hiking_rank.storm_closure_decay.contracts import DecayedScoredRoute
from trail_hiking_rank.terrain_quota_matrix.contracts import TerrainQuotaPlan


def _tail_run_length(values: Sequence[str], target: str) -> int:
    count = 0
    for val in reversed(values):
        if val == target:
            count += 1
        else:
            break
    return count


def count_consecutive_violations(values: Sequence[str], max_consecutive: int) -> int:
    """Count adjacent sequence positions exceeding max_consecutive identical labels."""
    if not values or max_consecutive < 1:
        return 0
    violations = 0
    run_len = 1
    for idx in range(1, len(values)):
        if values[idx] == values[idx - 1]:
            run_len += 1
            if run_len > max_consecutive:
                violations += 1
        else:
            run_len = 1
    return violations


def pack_diverse_trails(
    survivors: Sequence[DecayedScoredRoute],
    quota_plan: TerrainQuotaPlan,
    max_consecutive_same_terrain: int = 1,
    max_consecutive_same_band: int = 2,
) -> PackedSequenceResult:
    """Select quota-matching trails per terrain and arrange them with anti-clustering constraints."""
    if not survivors or quota_plan.effective_k <= 0:
        return PackedSequenceResult(
            config_hash=quota_plan.config_hash,
            policy_version=quota_plan.policy_version,
            target_k=quota_plan.target_k,
            actual_k=0,
            entries=(),
            terrain_distribution={},
            band_distribution={},
            consecutive_terrain_violations=0,
            consecutive_band_violations=0,
        )

    buckets: dict[str, list[DecayedScoredRoute]] = {}
    for route in survivors:
        t = route.scored_route.signal.terrain
        buckets.setdefault(t, []).append(route)

    for t in buckets:
        buckets[t].sort(
            key=lambda r: (
                -r.decayed_score,
                -r.scored_route.calibrated_prob,
                r.scored_route.signal.trail_id,
            )
        )

    selected_pool: list[DecayedScoredRoute] = []
    for terrain, quota_count in quota_plan.allocations.items():
        if quota_count <= 0:
            continue
        bucket = buckets.get(terrain, [])
        selected_pool.extend(bucket[:quota_count])

    remaining = list(selected_pool)
    ordered: list[tuple[DecayedScoredRoute, str]] = []
    terrain_history: list[str] = []
    band_history: list[str] = []

    while remaining:
        tier0: list[DecayedScoredRoute] = []
        tier1: list[DecayedScoredRoute] = []
        tier2: list[DecayedScoredRoute] = []

        for cand in remaining:
            sig = cand.scored_route.signal
            terrain_ok = _tail_run_length(terrain_history, sig.terrain) < max_consecutive_same_terrain
            band_ok = _tail_run_length(band_history, sig.elevation_band) < max_consecutive_same_band
            if terrain_ok and band_ok:
                tier0.append(cand)
            elif terrain_ok:
                tier1.append(cand)
            else:
                tier2.append(cand)

        if tier0:
            chosen_pool = tier0
            pack_reason = "strict_terrain_and_band_diverse"
        elif tier1:
            chosen_pool = tier1
            pack_reason = "terrain_diverse_band_relaxed"
        else:
            chosen_pool = tier2
            pack_reason = "fallback_tail_relaxation"

        chosen_pool.sort(
            key=lambda r: (
                -r.decayed_score,
                -r.scored_route.calibrated_prob,
                r.scored_route.signal.trail_id,
            )
        )
        picked = chosen_pool[0]
        ordered.append((picked, pack_reason))
        remaining.remove(picked)
        terrain_history.append(picked.scored_route.signal.terrain)
        band_history.append(picked.scored_route.signal.elevation_band)

    entries: list[PackedTrailEntry] = []
    terrain_dist: dict[str, int] = {}
    band_dist: dict[str, int] = {}

    for idx, (route, reason) in enumerate(ordered, start=1):
        sig = route.scored_route.signal
        terrain_dist[sig.terrain] = terrain_dist.get(sig.terrain, 0) + 1
        band_dist[sig.elevation_band] = band_dist.get(sig.elevation_band, 0) + 1
        entries.append(
            PackedTrailEntry(
                rank_position=idx,
                trail_id=sig.trail_id,
                name=sig.name,
                region=sig.region,
                terrain=sig.terrain,
                elevation_band=sig.elevation_band,
                max_elevation_m=sig.max_elevation_m,
                cumulative_climb_m=sig.cumulative_climb_m,
                distance_km=sig.distance_km,
                decayed_score=route.decayed_score,
                decay_factor=route.decay_factor,
                active_rule_code=route.active_rule_code,
                pack_reason=reason,
            )
        )

    return PackedSequenceResult(
        config_hash=quota_plan.config_hash,
        policy_version=quota_plan.policy_version,
        target_k=quota_plan.target_k,
        actual_k=len(entries),
        entries=tuple(entries),
        terrain_distribution=terrain_dist,
        band_distribution=band_dist,
        consecutive_terrain_violations=count_consecutive_violations(terrain_history, max_consecutive_same_terrain),
        consecutive_band_violations=count_consecutive_violations(band_history, max_consecutive_same_band),
    )
