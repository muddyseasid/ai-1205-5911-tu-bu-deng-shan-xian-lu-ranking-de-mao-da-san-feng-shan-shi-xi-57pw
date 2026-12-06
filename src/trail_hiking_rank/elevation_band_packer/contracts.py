"""Typed contracts for final packed hiking trail sequences and diversity diagnostics."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class PackedTrailEntry:
    """One trail item positioned in the final diversified recommendation sequence."""

    rank_position: int
    trail_id: str
    name: str
    region: str
    terrain: str
    elevation_band: str
    max_elevation_m: float
    cumulative_climb_m: float
    distance_km: float
    decayed_score: float
    decay_factor: float
    active_rule_code: str
    pack_reason: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize packed trail entry into a JSON-safe dictionary."""
        return {
            "rank_position": self.rank_position,
            "trail_id": self.trail_id,
            "name": self.name,
            "region": self.region,
            "terrain": self.terrain,
            "elevation_band": self.elevation_band,
            "max_elevation_m": self.max_elevation_m,
            "cumulative_climb_m": self.cumulative_climb_m,
            "distance_km": self.distance_km,
            "decayed_score": self.decayed_score,
            "decay_factor": self.decay_factor,
            "active_rule_code": self.active_rule_code,
            "pack_reason": self.pack_reason,
        }


@dataclass(frozen=True)
class PackedSequenceResult:
    """Final packed hiking sequence accompanied by terrain and elevation diversity metrics."""

    config_hash: str
    policy_version: str
    target_k: int
    actual_k: int
    entries: tuple[PackedTrailEntry, ...]
    terrain_distribution: dict[str, int]
    band_distribution: dict[str, int]
    consecutive_terrain_violations: int
    consecutive_band_violations: int

    def to_dict(self) -> dict[str, Any]:
        """Serialize packed sequence result into a JSON-safe dictionary."""
        return {
            "config_hash": self.config_hash,
            "policy_version": self.policy_version,
            "target_k": self.target_k,
            "actual_k": self.actual_k,
            "terrain_distribution": dict(self.terrain_distribution),
            "band_distribution": dict(self.band_distribution),
            "consecutive_terrain_violations": self.consecutive_terrain_violations,
            "consecutive_band_violations": self.consecutive_band_violations,
            "entries": [entry.to_dict() for entry in self.entries],
        }
