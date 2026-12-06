"""Service facade for trail candidate signal extraction and validation."""

from __future__ import annotations

from typing import Any, Sequence

from trail_hiking_rank.core import load_json_config
from trail_hiking_rank.route_signal_extractor.contracts import (
    TERRAIN_LABELS,
    BeginnerSafetyFilterResult,
    ExtractionBatch,
    TrailCandidateSignal,
)
from trail_hiking_rank.route_signal_extractor.route_parser import (
    BEGINNER_HEAVY_MAX_ELEVATION_M,
    classify_elevation_band,
    compute_effort_index,
    detect_terrain_intent,
    extract_route_signals,
    filter_beginner_heavy_candidates,
    is_beginner_query,
    parse_single_route,
)


class RouteSignalExtractorService:
    """Stateless extraction service normalizing raw outdoor routes into typed signals."""

    def __init__(self) -> None:
        adaptive_cfg = load_json_config("configs/trail_defaults.json").get("adaptive_quota", {})
        self.beginner_max_elevation_m = float(
            adaptive_cfg.get("beginner_max_elevation_m", BEGINNER_HEAVY_MAX_ELEVATION_M)
            if isinstance(adaptive_cfg, dict)
            else BEGINNER_HEAVY_MAX_ELEVATION_M
        )

    def extract_batch(self, raw_routes: Sequence[Any] | None, requested_k: int = 8) -> ExtractionBatch:
        """Extract and validate a batch of hiking route records with empty-pool guard."""
        return extract_route_signals(raw_routes=raw_routes, requested_k=requested_k)

    def parse_route(self, raw_route: dict[str, Any]) -> TrailCandidateSignal | None:
        """Parse a single route payload into a normalized TrailCandidateSignal."""
        return parse_single_route(raw_route)

    def detect_terrain_intent(self, query_text: str) -> tuple[str, ...]:
        """Return canonical terrains explicitly named in the query text, in mention order."""
        return detect_terrain_intent(query_text)

    def detect_named_terrains(self, query_text: str) -> tuple[str, ...]:
        """Alias for :meth:`detect_terrain_intent` (query named-landform extraction)."""
        return self.detect_terrain_intent(query_text)

    def is_beginner_query(self, fitness_level: str | None, query_text: str = "") -> bool:
        """Whether a query should receive the beginner high-altitude safety screen."""
        return is_beginner_query(fitness_level, query_text)

    def apply_beginner_safety_filter(
        self,
        candidates: Sequence[TrailCandidateSignal],
        fitness_level: str | None = "beginner",
        query_text: str = "",
        max_elevation_m: float | None = None,
    ) -> BeginnerSafetyFilterResult:
        """Filter >=4000 m heavy-load routes out of a beginner candidate batch pre-ranking."""
        threshold = self.beginner_max_elevation_m if max_elevation_m is None else float(max_elevation_m)
        return filter_beginner_heavy_candidates(
            candidates=candidates,
            fitness_level=fitness_level,
            query_text=query_text,
            max_elevation_m=threshold,
        )

    def filter_beginner_heavy_routes(
        self,
        candidates: Sequence[TrailCandidateSignal],
        fitness_level: str | None = "beginner",
        query_text: str = "",
        max_elevation_m: float | None = None,
    ) -> BeginnerSafetyFilterResult:
        """Alias for :meth:`apply_beginner_safety_filter` with a filter-style name."""
        return self.apply_beginner_safety_filter(
            candidates=candidates,
            fitness_level=fitness_level,
            query_text=query_text,
            max_elevation_m=max_elevation_m,
        )

    def filter_beginner_routes(
        self,
        candidates: Sequence[TrailCandidateSignal],
        fitness_level: str | None = "beginner",
        query_text: str = "",
        max_elevation_m: float | None = None,
    ) -> BeginnerSafetyFilterResult:
        """Shorthand alias for the beginner safety pre-filter."""
        return self.filter_beginner_heavy_routes(
            candidates=candidates,
            fitness_level=fitness_level,
            query_text=query_text,
            max_elevation_m=max_elevation_m,
        )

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
