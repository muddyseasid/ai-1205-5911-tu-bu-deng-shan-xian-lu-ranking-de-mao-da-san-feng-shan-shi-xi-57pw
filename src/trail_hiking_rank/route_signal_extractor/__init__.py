"""Outdoor trail route signal parsing, normalization, and empty-candidate safety guards."""

from trail_hiking_rank.route_signal_extractor.contracts import (
    TERRAIN_LABELS,
    BeginnerSafetyExclusion,
    BeginnerSafetyFilterResult,
    ExtractionBatch,
    ExtractionDiagnostics,
    TrailCandidateSignal,
)
from trail_hiking_rank.route_signal_extractor.route_parser import (
    BEGINNER_HEAVY_MAX_ELEVATION_M,
    detect_terrain_intent,
    filter_beginner_heavy_candidates,
    is_beginner_query,
    parse_query_terrain_intent,
)
from trail_hiking_rank.route_signal_extractor.service import RouteSignalExtractorService

__all__ = [
    "TERRAIN_LABELS",
    "BEGINNER_HEAVY_MAX_ELEVATION_M",
    "BeginnerSafetyExclusion",
    "BeginnerSafetyFilterResult",
    "ExtractionBatch",
    "ExtractionDiagnostics",
    "RouteSignalExtractorService",
    "TrailCandidateSignal",
    "detect_terrain_intent",
    "parse_query_terrain_intent",
    "filter_beginner_heavy_candidates",
    "is_beginner_query",
]
