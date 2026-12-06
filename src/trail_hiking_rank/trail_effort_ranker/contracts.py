"""Typed contracts for hiker query context, IPS-debiased scores, and OOD rejection."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from trail_hiking_rank.route_signal_extractor.contracts import TrailCandidateSignal


@dataclass(frozen=True)
class HikerQueryContext:
    """Normalized user exploration query and target physical effort parameters."""

    query_id: str
    query_text: str
    fitness_level: str = "intermediate"
    target_distance_km: float = 15.0
    target_climb_m: float = 700.0
    top_k: int = 8
    reference_time: str = "2026-12-05T12:00:00Z"

    def to_dict(self) -> dict[str, Any]:
        """Serialize hiker query context into a JSON-safe dictionary."""
        return {
            "query_id": self.query_id,
            "query_text": self.query_text,
            "fitness_level": self.fitness_level,
            "target_distance_km": self.target_distance_km,
            "target_climb_m": self.target_climb_m,
            "top_k": self.top_k,
            "reference_time": self.reference_time,
        }


@dataclass(frozen=True)
class EffortScoredRoute:
    """Trail candidate annotated with dual-path effort score, IPS weight, and Softmax probability."""

    signal: TrailCandidateSignal
    completion_logit: float
    effort_match_score: float
    ips_weight: float
    debiased_completion: float
    raw_logit: float
    calibrated_prob: float

    def to_dict(self) -> dict[str, Any]:
        """Serialize scored trail candidate into a JSON-safe dictionary."""
        return {
            "trail_id": self.signal.trail_id,
            "name": self.signal.name,
            "terrain": self.signal.terrain,
            "elevation_band": self.signal.elevation_band,
            "completion_logit": self.completion_logit,
            "effort_match_score": self.effort_match_score,
            "ips_weight": self.ips_weight,
            "debiased_completion": self.debiased_completion,
            "raw_logit": self.raw_logit,
            "calibrated_prob": self.calibrated_prob,
        }


@dataclass(frozen=True)
class EffortRankingBatch:
    """Output batch from the fine-ranking module including OOD rejection metadata."""

    query_id: str
    ood_rejected: bool
    rejection_reason: str
    temperature: float
    scored_routes: tuple[EffortScoredRoute, ...]

    def to_dict(self) -> dict[str, Any]:
        """Serialize effort ranking batch into a JSON-safe dictionary."""
        return {
            "query_id": self.query_id,
            "ood_rejected": self.ood_rejected,
            "rejection_reason": self.rejection_reason,
            "temperature": self.temperature,
            "scored_count": len(self.scored_routes),
            "scored_routes": [item.to_dict() for item in self.scored_routes],
        }
