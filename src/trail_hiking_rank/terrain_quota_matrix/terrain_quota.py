"""Largest Remainder Method (Hamilton) quota conservation across five outdoor terrains."""

from __future__ import annotations

import math
from typing import Any, Sequence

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


#: Default tuning for query-intent-aware adaptive terrain weights. The boost is
#: supply-gated and share-capped so naming a terrain reserves more slots only
#: when safe supply can fill them and never starves the other fitness-matched
#: alternatives entirely.
DEFAULT_ADAPTIVE_BOOST_FACTOR: float = 1.6
DEFAULT_ADAPTIVE_MAX_NAMED_WEIGHT: float = 0.45
DEFAULT_ADAPTIVE_NAMED_SUPPLY_MIN: int = 2


def _enforce_named_weight_ceiling(
    weights: dict[str, float],
    named_terrains: Sequence[str],
    max_named_weight: float,
) -> tuple[dict[str, float], tuple[str, ...]]:
    """Cap named-terrain normalized shares and redistribute excess to the rest."""
    cap = max(0.0, min(1.0, float(max_named_weight)))
    working = dict(weights)
    applied: list[str] = []
    if cap <= 0.0 or cap >= 1.0:
        return sanitize_terrain_weights(working), ()

    for _ in range(len(TERRAIN_LABELS) + 1):
        over = [t for t in named_terrains if working.get(t, 0.0) > cap + 1e-12]
        if not over:
            break
        excess = sum(working[t] - cap for t in over)
        for terrain in over:
            working[terrain] = cap
        recipients = [t for t in TERRAIN_LABELS if t not in over]
        recipient_total = sum(working[t] for t in recipients)
        if recipient_total > 0.0:
            for terrain in recipients:
                working[terrain] += excess * (working[terrain] / recipient_total)
        elif recipients:
            for terrain in recipients:
                working[terrain] += excess / len(recipients)
        applied.extend(over)

    return sanitize_terrain_weights(working), tuple(dict.fromkeys(applied))


def recompute_adaptive_terrain_weights(
    base_weights: dict[str, float],
    intent_terrains: Sequence[str],
    supply_by_terrain: dict[str, int],
    boost_factor: float = DEFAULT_ADAPTIVE_BOOST_FACTOR,
    max_named_weight: float = DEFAULT_ADAPTIVE_MAX_NAMED_WEIGHT,
    named_supply_min: int = DEFAULT_ADAPTIVE_NAMED_SUPPLY_MIN,
    enabled: bool = True,
) -> tuple[dict[str, float], dict[str, Any]]:
    """Recompute terrain weights from query intent and *safe* candidate supply.

    Named terrains receive a multiplicative boost only when their open (post
    closure / post beginner-safety) supply is sufficient to absorb extra slots.
    The boosted share is then capped and the vector re-normalized so Hamilton
    allocation stays conserved. When supply is missing/scarce the base policy
    weights are returned unchanged so a named terrain cannot hoard empty slots.

    Returns the normalized adaptive weights and a deterministic diagnostics dict.
    """
    base = sanitize_terrain_weights(base_weights)
    supply = {terrain: max(0, int(supply_by_terrain.get(terrain, 0))) for terrain in TERRAIN_LABELS}
    intent = tuple(dict.fromkeys(t for t in intent_terrains if t in TERRAIN_LABELS))
    safe_boost = max(1.0, float(boost_factor)) if math.isfinite(float(boost_factor)) else DEFAULT_ADAPTIVE_BOOST_FACTOR
    min_supply = max(0, int(named_supply_min))

    diagnostics: dict[str, Any] = {
        "enabled": bool(enabled),
        "intent_terrains": list(intent),
        "boost_factor": round(safe_boost, 6),
        "max_named_weight": round(max(0.0, min(1.0, float(max_named_weight))), 6),
        "named_supply_min": min_supply,
        "boosted_terrains": [],
        "supply_insufficient_terrains": [],
        "zero_supply_terrains": [],
        "weight_ceiling_applied": [],
        "reason": "generic_policy_weights",
    }

    if not enabled:
        diagnostics["reason"] = "adaptive_disabled"
        return dict(base), diagnostics
    if not intent:
        diagnostics["reason"] = "no_named_terrain"
        return dict(base), diagnostics

    raw = dict(base)
    boosted: list[str] = []
    insufficient: list[str] = []
    zero_supply: list[str] = []
    for terrain in intent:
        available = supply[terrain]
        if available <= 0:
            zero_supply.append(terrain)
            insufficient.append(terrain)
            continue
        if available < min_supply:
            insufficient.append(terrain)
            continue
        raw[terrain] = base[terrain] * safe_boost
        boosted.append(terrain)

    adaptive = sanitize_terrain_weights(raw)
    ceiling_applied: tuple[str, ...] = ()
    if boosted:
        adaptive, ceiling_applied = _enforce_named_weight_ceiling(
            adaptive, boosted, max_named_weight
        )

    diagnostics["boosted_terrains"] = boosted
    diagnostics["supply_insufficient_terrains"] = insufficient
    diagnostics["zero_supply_terrains"] = zero_supply
    diagnostics["weight_ceiling_applied"] = list(ceiling_applied)
    if boosted:
        diagnostics["reason"] = "intent_boost_with_safe_supply"
    elif zero_supply:
        diagnostics["reason"] = "named_terrain_zero_safe_supply"
    elif insufficient:
        diagnostics["reason"] = "named_terrain_supply_below_threshold"
    return adaptive, diagnostics


# Descriptive alias for callers that prefer the "query weights" naming.
build_query_terrain_weights = recompute_adaptive_terrain_weights
compute_adaptive_terrain_weights = recompute_adaptive_terrain_weights
