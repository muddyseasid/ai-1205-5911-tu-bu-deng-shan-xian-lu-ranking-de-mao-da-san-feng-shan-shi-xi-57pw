"""Outdoor trail route signal parsing, normalization, and empty-candidate safety guards."""

from trail_hiking_rank.route_signal_extractor.contracts import (
    TERRAIN_LABELS,
    ExtractionBatch,
    ExtractionDiagnostics,
    TrailCandidateSignal,
)
from trail_hiking_rank.route_signal_extractor.service import RouteSignalExtractorService

__all__ = [
    "TERRAIN_LABELS",
    "ExtractionBatch",
    "ExtractionDiagnostics",
    "RouteSignalExtractorService",
    "TrailCandidateSignal",
]
