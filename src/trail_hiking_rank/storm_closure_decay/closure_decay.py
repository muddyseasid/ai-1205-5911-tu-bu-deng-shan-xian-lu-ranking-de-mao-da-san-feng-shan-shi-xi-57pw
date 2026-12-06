"""Explicit multi-rule priority arbitration and exponential time-decay for storm closures."""

from __future__ import annotations

from datetime import datetime, timezone
from dataclasses import replace
import math
from typing import Any, Sequence

from trail_hiking_rank.storm_closure_decay.contracts import (
    ClosureEliminationRecord,
    ClosureEvaluationBatch,
    DecayedScoredRoute,
    StormClosureAlert,
)
from trail_hiking_rank.trail_effort_ranker.contracts import EffortScoredRoute


DEFAULT_RULE_PRIORITIES: dict[str, int] = {
    "P1_MUDSLIDE_EVACUATION": 100,
    "P2_OFFICIAL_CLOSURE": 80,
    "P3_RAINFALL_SURGE_CUTOFF": 60,
    "P4_FLASH_FLOOD_DECAY": 40,
    "P5_ADVISORY_CAUTION": 20,
}

_HARD_EXCLUDE_RULES: frozenset[str] = frozenset(
    {"P1_MUDSLIDE_EVACUATION", "P2_OFFICIAL_CLOSURE"}
)

_RULE_SEVERITY_DROP: dict[str, float] = {
    "P3_RAINFALL_SURGE_CUTOFF": 0.65,
    "P4_FLASH_FLOOD_DECAY": 0.50,
    "P5_ADVISORY_CAUTION": 0.22,
}


def parse_utc_timestamp(raw_ts: Any) -> datetime | None:
    """Safely parse ISO-8601 UTC timestamps, returning None for malformed strings."""
    if not isinstance(raw_ts, str):
        return None
    cleaned = raw_ts.strip()
    if not cleaned:
        return None
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(cleaned)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def normalize_closure_alerts(
    raw_alerts: Sequence[dict[str, Any]],
    rule_priorities: dict[str, int],
    reference_time: str,
) -> tuple[list[StormClosureAlert], int]:
    """Parse raw closure alerts, discard expired/invalid notices, and assign priority ranks."""
    ref_dt = parse_utc_timestamp(reference_time) or datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
    active: list[StormClosureAlert] = []
    stale_or_invalid = 0

    for idx, item in enumerate(raw_alerts):
        if not isinstance(item, dict):
            stale_or_invalid += 1
            continue
        alert_id = str(item.get("alert_id", f"AUTO-{idx}")).strip()
        trail_id = str(item.get("trail_id", "")).strip()
        region = str(item.get("region", "")).strip()
        rule_code = str(item.get("rule_code", "P5_ADVISORY_CAUTION")).strip().upper()
        if not trail_id and not region:
            stale_or_invalid += 1
            continue

        expires_dt = parse_utc_timestamp(item.get("expires_at"))
        issued_dt = parse_utc_timestamp(item.get("issued_at"))
        if expires_dt is None or expires_dt <= ref_dt or issued_dt is None:
            stale_or_invalid += 1
            continue

        try:
            rainfall = float(item.get("rainfall_mm_24h", 0.0))
            if not math.isfinite(rainfall) or rainfall < 0.0:
                rainfall = 0.0
        except (TypeError, ValueError):
            rainfall = 0.0

        priority = int(rule_priorities.get(rule_code, DEFAULT_RULE_PRIORITIES.get(rule_code, 10)))
        active.append(
            StormClosureAlert(
                alert_id=alert_id,
                trail_id=trail_id,
                region=region,
                rule_code=rule_code,
                priority_rank=priority,
                rainfall_mm_24h=round(rainfall, 2),
                issued_at=issued_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                expires_at=expires_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                reason=str(item.get("reason", rule_code)).strip(),
                is_valid=True,
            )
        )

    return active, stale_or_invalid


def arbitrate_winning_alert(
    trail_id: str,
    region: str,
    alerts: Sequence[StormClosureAlert],
) -> StormClosureAlert | None:
    """Deterministically pick highest-priority closure alert regardless of input order."""
    matching = [
        alert
        for alert in alerts
        if alert.trail_id == trail_id or (alert.trail_id == "*" and alert.region == region)
    ]
    if not matching:
        return None
    matching.sort(
        key=lambda a: (
            -a.priority_rank,
            0 if a.trail_id == trail_id else 1,
            -a.rainfall_mm_24h,
            a.alert_id,
        )
    )
    return matching[0]


def compute_time_decay_factor(
    rule_code: str,
    issued_at: str,
    reference_time: str,
    half_life_hours: float = 12.0,
    soft_decay_floor: float = 0.2,
) -> float:
    """Compute bounded exponential recovery decay multiplier for non-excluded storm notices."""
    issued_dt = parse_utc_timestamp(issued_at)
    ref_dt = parse_utc_timestamp(reference_time)
    if issued_dt is None or ref_dt is None:
        return round(max(soft_decay_floor, 0.5), 4)
    age_hours = max(0.0, (ref_dt - issued_dt).total_seconds() / 3600.0)
    safe_half_life = max(1.0, float(half_life_hours))
    severity_drop = _RULE_SEVERITY_DROP.get(rule_code, 0.25)
    recency_weight = math.exp(-math.log(2.0) * (age_hours / safe_half_life))
    factor = 1.0 - (severity_drop * recency_weight)
    return round(min(1.0, max(soft_decay_floor, factor)), 4)


def renormalize_open_probabilities(
    survivors: Sequence[DecayedScoredRoute],
) -> tuple[tuple[DecayedScoredRoute, ...], float]:
    """Renormalize Softmax probability shares over open (surviving) routes only.

    Fine-ranking Softmax is computed over the pre-closure candidate set, so hard-
    closed routes carry away probability mass. This redistributes the surviving
    mass proportionally: ``open_probability_i = calibrated_prob_i / sum_open``.
    Eliminated routes therefore no longer occupy any share of the open routes'
    probability distribution. Returns the annotated survivor tuple and the mass
    that was retained before renormalization.
    """
    if not survivors:
        return (), 0.0

    raw_mass = sum(item.scored_route.calibrated_prob for item in survivors)
    if not math.isfinite(raw_mass) or raw_mass <= 0.0:
        uniform = 1.0 / len(survivors)
        annotated = tuple(replace(item, open_probability=round(uniform, 6)) for item in survivors)
        return annotated, 0.0

    annotated = tuple(
        replace(
            item,
            open_probability=round(item.scored_route.calibrated_prob / raw_mass, 6),
        )
        for item in survivors
    )
    return annotated, round(raw_mass, 6)


def evaluate_closures_and_decay(
    scored_routes: Sequence[EffortScoredRoute],
    raw_alerts: Sequence[dict[str, Any]],
    rule_priorities: dict[str, int],
    reference_time: str,
    config_hash: str,
    policy_version: str,
    half_life_hours: float = 12.0,
    soft_decay_floor: float = 0.2,
    hard_cutoff_rainfall_mm: float = 65.0,
) -> ClosureEvaluationBatch:
    """Evaluate all candidates against storm alerts, excluding closed trails and decaying soft hits."""
    active_alerts, ignored_stale = normalize_closure_alerts(raw_alerts, rule_priorities, reference_time)
    survivors: list[DecayedScoredRoute] = []
    eliminated: list[ClosureEliminationRecord] = []

    for route in scored_routes:
        sig = route.signal
        winner = arbitrate_winning_alert(sig.trail_id, sig.region, active_alerts)
        if winner is None:
            survivors.append(
                DecayedScoredRoute(
                    scored_route=route,
                    decayed_score=round(route.calibrated_prob, 6),
                    decay_factor=1.0,
                    active_rule_code="CLEAR",
                    closure_note="trail_open",
                )
            )
            continue

        is_hard_cutoff = (
            winner.rule_code in _HARD_EXCLUDE_RULES
            or (
                winner.rule_code == "P3_RAINFALL_SURGE_CUTOFF"
                and winner.rainfall_mm_24h >= hard_cutoff_rainfall_mm
            )
        )
        if is_hard_cutoff:
            eliminated.append(
                ClosureEliminationRecord(
                    trail_id=sig.trail_id,
                    name=sig.name,
                    region=sig.region,
                    winning_rule_code=winner.rule_code,
                    priority_rank=winner.priority_rank,
                    action="HARD_EXCLUDE",
                    decay_factor=0.0,
                    reason=winner.reason,
                )
            )
            continue

        decay = compute_time_decay_factor(
            rule_code=winner.rule_code,
            issued_at=winner.issued_at,
            reference_time=reference_time,
            half_life_hours=half_life_hours,
            soft_decay_floor=soft_decay_floor,
        )
        decayed_score = round(route.calibrated_prob * decay, 6)
        survivors.append(
            DecayedScoredRoute(
                scored_route=route,
                decayed_score=decayed_score,
                decay_factor=decay,
                active_rule_code=winner.rule_code,
                closure_note=winner.reason,
            )
        )

    renormalized_survivors, open_probability_mass = renormalize_open_probabilities(survivors)
    ordered_survivors = sorted(
        renormalized_survivors,
        key=lambda item: (-item.decayed_score, -item.scored_route.raw_logit, item.scored_route.signal.trail_id),
    )
    return ClosureEvaluationBatch(
        config_hash=config_hash,
        policy_version=policy_version,
        survivors=tuple(ordered_survivors),
        eliminated=tuple(eliminated),
        ignored_stale_alerts=ignored_stale,
        open_probability_mass=open_probability_mass,
    )
