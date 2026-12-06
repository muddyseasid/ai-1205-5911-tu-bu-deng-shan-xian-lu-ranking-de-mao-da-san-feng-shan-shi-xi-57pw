"""Largest Remainder Method (Hamilton) quota conservation across five outdoor terrains."""

from __future__ import annotations

import math
from typing import Sequence

from trail_hiking_rank.route_signal_extractor.contracts import TERRAIN_LABELS
from trail_hiking_rank.trail_effort_ranker.contracts import EffortScoredRoute


def sanitize_terrain_weights(raw_weights: dict[str, float]) -> dict[str, float]:
    """Normalize terrain weights to non-negative values summing to 1.0."""
    cleaned: dict[str, float] = {}
    for terrain in TERRAIN_LABELS:
        val = raw_weights.get(terrain, 0.0)
        parsed = float(val) if math.isfinite(float(val)) else 0.0
        cleaned[terrain] = max(0.0, parsed)

    total = sum(cleaned.values())
    if total <= 0.0:
        uniform = 1.0 / len(TERRAIN_LABELS)
        return {terrain: uniform for terrain in TERRAIN_LABELS}
    return {terrain: cleaned[terrain] / total for terrain in TERRAIN_LABELS}


def allocate_terrain_quotas_hamilton(
    target_k: int,
    weights: dict[str, float],
    supply_by_terrain: dict[str, int],
) -> tuple[dict[str, int], dict[str, float], int]:
    """Allocate exact integer slots via Largest Remainder Method honoring supply caps."""
    normalized_weights = sanitize_terrain_weights(weights)
    caps = {terrain: max(0, int(supply_by_terrain.get(terrain, 0))) for terrain in TERRAIN_LABELS}
    allocations = {terrain: 0 for terrain in TERRAIN_LABELS}
    last_remainders = {terrain: 0.0 for terrain in TERRAIN_LABELS}

    total_supply = sum(caps.values())
    effective_k = min(max(0, int(target_k)), total_supply)
    if effective_k <= 0:
        return allocations, last_remainders, 0

    while sum(allocations.values()) < effective_k:
        remaining_slots = effective_k - sum(allocations.values())
        unsaturated = [t for t in TERRAIN_LABELS if allocations[t] < caps[t]]
        if not unsaturated:
            break

        active_weight_sum = sum(normalized_weights[t] for t in unsaturated)
        exact_shares: dict[str, float] = {}
        for t in unsaturated:
            if active_weight_sum > 0.0:
                share = remaining_slots * (normalized_weights[t] / active_weight_sum)
            else:
                share = remaining_slots / len(unsaturated)
            exact_shares[t] = share

        granted_this_round = 0
        round_remainders: dict[str, float] = {}
        for t in unsaturated:
            headroom = caps[t] - allocations[t]
            whole = min(headroom, int(math.floor(exact_shares[t])))
            allocations[t] += whole
            granted_this_round += whole
            if allocations[t] < caps[t]:
                round_remainders[t] = exact_shares[t] - math.floor(exact_shares[t])
            else:
                round_remainders[t] = -1.0
            last_remainders[t] = round(max(0.0, exact_shares[t] - math.floor(exact_shares[t])), 6)

        leftover = remaining_slots - granted_this_round
        if leftover > 0:
            ranked_for_remainder = sorted(
                [t for t in unsaturated if allocations[t] < caps[t]],
                key=lambda t: (-round_remainders[t], -normalized_weights[t], t),
            )
            if not ranked_for_remainder:
                break
            for t in ranked_for_remainder[:leftover]:
                allocations[t] += 1

    return allocations, last_remainders, effective_k


def count_supply_by_terrain(routes: Sequence[EffortScoredRoute]) -> dict[str, int]:
    """Count surviving scored candidates per canonical terrain type."""
    counts = {terrain: 0 for terrain in TERRAIN_LABELS}
    for route in routes:
        terrain = route.signal.terrain
        if terrain in counts:
            counts[terrain] += 1
    return counts
