"""Service facade for trail candidate signal extraction and validation."""

from __future__ import annotations

from typing import Any, Sequence

from trail_hiking_rank.route_signal_extractor.contracts import (
    TERRAIN_LABELS,
    ExtractionBatch,
    TrailCandidateSignal,
)
from trail_hiking_rank.route_signal_extractor.route_parser import (
    classify_elevation_band,
    compute_effort_index,
    extract_route_signals,
    parse_single_route,
)


class RouteSignalExtractorService:
    """Stateless extraction service normalizing raw outdoor routes into typed signals."""

    def extract_batch(self, raw_routes: Sequence[Any] | None, requested_k: int = 8) -> ExtractionBatch:
        """Extract and validate a batch of hiking route records with empty-pool guard."""
        return extract_route_signals(raw_routes=raw_routes, requested_k=requested_k)

    def parse_route(self, raw_route: dict[str, Any]) -> TrailCandidateSignal | None:
        """Parse a single route payload into a normalized TrailCandidateSignal."""
        return parse_single_route(raw_route)

    def summarize_terrain_supply(self, batch: ExtractionBatch) -> dict[str, int]:
        """Count available valid candidates grouped by canonical terrain label."""
        counts: dict[str, int] = {terrain: 0 for terrain in TERRAIN_LABELS}
        for candidate in batch.candidates:
            counts[candidate.terrain] = counts.get(candidate.terrain, 0) + 1
        return counts

    def summarize_band_supply(self, batch: ExtractionBatch) -> dict[str, int]:
        """Count available valid candidates grouped by elevation climb band."""
        bands: dict[str, int] = {}
        for candidate in batch.candidates:
            bands[candidate.elevation_band] = bands.get(candidate.elevation_band, 0) + 1
        return bands

    def filter_by_terrain(self, batch: ExtractionBatch, terrain: str) -> tuple[TrailCandidateSignal, ...]:
        """Return candidates matching a specific canonical terrain label."""
        normalized = terrain.strip().lower()
        return tuple(c for c in batch.candidates if c.terrain == normalized)

    def inspect_quality_report(self, batch: ExtractionBatch) -> dict[str, Any]:
        """Produce a structured quality summary of sanitized fields and terrain distribution."""
        flagged = [
            {"trail_id": c.trail_id, "flags": list(c.sanitized_flags)}
            for c in batch.candidates
            if c.sanitized_flags
        ]
        return {
            "diagnostics": batch.diagnostics.to_dict(),
            "terrain_supply": self.summarize_terrain_supply(batch),
            "elevation_band_supply": self.summarize_band_supply(batch),
            "sanitized_routes": flagged,
        }

    def describe_effort_profile(self, distance_km: float, climb_m: float, max_elev_m: float) -> dict[str, Any]:
        """Compute effort index and elevation band for an arbitrary hiker target profile."""
        effort = compute_effort_index(distance_km, climb_m, max_elev_m)
        band = classify_elevation_band(max_elev_m, climb_m)
        return {"effort_index": effort, "elevation_band": band}
