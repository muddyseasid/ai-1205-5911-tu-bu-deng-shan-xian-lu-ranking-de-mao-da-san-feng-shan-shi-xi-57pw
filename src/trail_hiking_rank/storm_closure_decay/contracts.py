"""Typed contracts for storm closure alerts, priority arbitration, and time-decayed routes."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from trail_hiking_rank.trail_effort_ranker.contracts import EffortScoredRoute


@dataclass(frozen=True)
class StormClosureAlert:
    """Normalized storm, mudslide, or flood closure notice with explicit priority rank."""

    alert_id: str
    trail_id: str
    region: str
    rule_code: str
    priority_rank: int
    rainfall_mm_24h: float
    issued_at: str
    expires_at: str
    reason: str
    is_valid: bool = True


@dataclass(frozen=True)
class ClosureEliminationRecord:
    """Audit record for a trail removed or penalized by storm closure arbitration."""

    trail_id: str
    name: str
    region: str
    winning_rule_code: str
    priority_rank: int
    action: str
    decay_factor: float
    reason: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize closure action record into a JSON-safe dictionary."""
        return {
            "trail_id": self.trail_id,
            "name": self.name,
            "region": self.region,
            "winning_rule_code": self.winning_rule_code,
            "priority_rank": self.priority_rank,
            "action": self.action,
            "decay_factor": self.decay_factor,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class DecayedScoredRoute:
    """Surviving trail candidate with time-decay multiplier applied after closure arbitration."""

    scored_route: EffortScoredRoute
    decayed_score: float
    decay_factor: float
    active_rule_code: str
    closure_note: str
    open_probability: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        """Serialize time-decayed trail candidate into a JSON-safe dictionary."""
        base = self.scored_route.to_dict()
        base.update(
            {
                "decayed_score": self.decayed_score,
                "decay_factor": self.decay_factor,
                "active_rule_code": self.active_rule_code,
                "closure_note": self.closure_note,
                "open_probability": self.open_probability,
            }
        )
        return base


@dataclass(frozen=True)
class ClosureEvaluationBatch:
    """Result of evaluating all scored candidates against active storm closure rules."""

    config_hash: str
    policy_version: str
    survivors: tuple[DecayedScoredRoute, ...]
    eliminated: tuple[ClosureEliminationRecord, ...]
    ignored_stale_alerts: int
    open_probability_mass: float = 1.0

    def to_dict(self) -> dict[str, Any]:
        """Serialize closure evaluation batch into a JSON-safe dictionary."""
        return {
            "config_hash": self.config_hash,
            "policy_version": self.policy_version,
            "survivor_count": len(self.survivors),
            "eliminated_count": len(self.eliminated),
            "ignored_stale_alerts": self.ignored_stale_alerts,
            "open_probability_mass": self.open_probability_mass,
            "probability_renormalized": True,
            "survivors": [item.to_dict() for item in self.survivors],
            "eliminated": [item.to_dict() for item in self.eliminated],
        }
