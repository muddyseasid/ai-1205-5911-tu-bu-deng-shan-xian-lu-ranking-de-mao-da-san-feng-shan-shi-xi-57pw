"""Typed data contracts for parsed hiking trail candidate signals."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


TERRAIN_LABELS: tuple[str, ...] = (
    "canyon",
    "alpine_meadow",
    "forest_trail",
    "danxia",
    "coastline",
)


@dataclass(frozen=True)
class TrailCandidateSignal:
    """Normalized physical and behavioral signals extracted from one hiking trail."""

    trail_id: str
    name: str
    region: str
    terrain: str
    distance_km: float
    cumulative_climb_m: float
    max_elevation_m: float
    elevation_band: str
    effort_index: float
    completion_rate: float
    logged_exposure_pos: int
    propensity_score: float
    tags: tuple[str, ...]
    updated_at: str
    sanitized_flags: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        """Serialize normalized candidate signal into a JSON-safe dictionary."""
        return {
            "trail_id": self.trail_id,
            "name": self.name,
            "region": self.region,
            "terrain": self.terrain,
            "distance_km": self.distance_km,
            "cumulative_climb_m": self.cumulative_climb_m,
            "max_elevation_m": self.max_elevation_m,
            "elevation_band": self.elevation_band,
            "effort_index": self.effort_index,
            "completion_rate": self.completion_rate,
            "logged_exposure_pos": self.logged_exposure_pos,
            "propensity_score": self.propensity_score,
            "tags": list(self.tags),
            "updated_at": self.updated_at,
            "sanitized_flags": list(self.sanitized_flags),
        }


@dataclass(frozen=True)
class ExtractionDiagnostics:
    """Summary counters and status diagnostics for candidate signal extraction."""

    status: str
    input_count: int
    accepted_count: int
    dropped_count: int
    sanitized_count: int
    requested_k: int
    warnings: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        """Serialize diagnostics into a JSON-safe dictionary."""
        return {
            "status": self.status,
            "input_count": self.input_count,
            "accepted_count": self.accepted_count,
            "dropped_count": self.dropped_count,
            "sanitized_count": self.sanitized_count,
            "requested_k": self.requested_k,
            "warnings": list(self.warnings),
        }


@dataclass(frozen=True)
class ExtractionBatch:
    """Validated batch of normalized trail candidates with safety status."""

    candidates: tuple[TrailCandidateSignal, ...]
    diagnostics: ExtractionDiagnostics

    @property
    def is_empty(self) -> bool:
        """Return True when no valid candidates remain after extraction."""
        return len(self.candidates) == 0


@dataclass(frozen=True)
class BeginnerSafetyExclusion:
    """Audit record for one high-altitude heavy-load route removed for a beginner query."""

    trail_id: str
    name: str
    terrain: str
    region: str
    max_elevation_m: float
    cumulative_climb_m: float
    heavy_markers: tuple[str, ...]
    threshold_max_elevation_m: float
    reason: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize the beginner safety exclusion into a JSON-safe dictionary."""
        return {
            "trail_id": self.trail_id,
            "name": self.name,
            "terrain": self.terrain,
            "region": self.region,
            "max_elevation_m": self.max_elevation_m,
            "cumulative_climb_m": self.cumulative_climb_m,
            "heavy_markers": list(self.heavy_markers),
            "threshold_max_elevation_m": self.threshold_max_elevation_m,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class BeginnerSafetyFilterResult:
    """Result of the pre-fine-ranking beginner safety screen.

    For beginner queries the screen removes high-altitude (>= threshold) heavy-load
    routes so that only walkable candidates enter the effort fine-ranker. For other
    fitness tiers the filter is a passthrough and ``applied`` is False.
    """

    applied: bool
    is_beginner_query: bool
    fitness_level: str
    query_intent_hits: tuple[str, ...]
    threshold_max_elevation_m: float
    candidates: tuple[TrailCandidateSignal, ...]
    excluded: tuple[BeginnerSafetyExclusion, ...]

    @property
    def excluded_ids(self) -> tuple[str, ...]:
        """Return trail ids removed by the safety screen in input order."""
        return tuple(item.trail_id for item in self.excluded)

    def to_dict(self) -> dict[str, Any]:
        """Serialize the safety screen outcome into a JSON-safe dictionary."""
        return {
            "applied": self.applied,
            "is_beginner_query": self.is_beginner_query,
            "fitness_level": self.fitness_level,
            "query_intent_hits": list(self.query_intent_hits),
            "threshold_max_elevation_m": self.threshold_max_elevation_m,
            "input_count": len(self.candidates) + len(self.excluded),
            "kept_count": len(self.candidates),
            "excluded_count": len(self.excluded),
            "excluded": [item.to_dict() for item in self.excluded],
        }
