"""Physical trail signal parsing, terrain canonicalization, and empty-pool guards."""

from __future__ import annotations

import math
from typing import Any, Sequence

from trail_hiking_rank.route_signal_extractor.contracts import (
    TERRAIN_LABELS,
    ExtractionBatch,
    ExtractionDiagnostics,
    TrailCandidateSignal,
)


_TERRAIN_SYNONYMS: dict[str, str] = {
    "canyon": "canyon",
    "gorge": "canyon",
    "峡谷": "canyon",
    "alpine_meadow": "alpine_meadow",
    "meadow": "alpine_meadow",
    "高山草甸": "alpine_meadow",
    "forest_trail": "forest_trail",
    "forest": "forest_trail",
    "林道": "forest_trail",
    "danxia": "danxia",
    "丹霞": "danxia",
    "coastline": "coastline",
    "coast": "coastline",
    "海岸线": "coastline",
}


def _safe_float(value: Any, default: float, min_val: float, max_val: float, flags: list[str], field_name: str) -> float:
    if value is None or isinstance(value, bool):
        flags.append(f"{field_name}_defaulted")
        return default
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        flags.append(f"{field_name}_invalid")
        return default
    if not math.isfinite(parsed):
        flags.append(f"{field_name}_non_finite")
        return default
    if parsed < min_val:
        flags.append(f"{field_name}_clamped_min")
        return min_val
    if parsed > max_val:
        flags.append(f"{field_name}_clamped_max")
        return max_val
    return parsed


def _safe_int(value: Any, default: int, min_val: int, flags: list[str], field_name: str) -> int:
    if value is None or isinstance(value, bool):
        flags.append(f"{field_name}_defaulted")
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        flags.append(f"{field_name}_invalid")
        return default
    if parsed < min_val:
        flags.append(f"{field_name}_clamped_min")
        return min_val
    return parsed


def classify_elevation_band(max_elevation_m: float, cumulative_climb_m: float) -> str:
    """Assign elevation-climb difficulty band for downstream diversity packing."""
    if max_elevation_m >= 3800.0 or cumulative_climb_m >= 1400.0:
        return "extreme_ascent"
    if max_elevation_m >= 2400.0 or cumulative_climb_m >= 850.0:
        return "high_alpine"
    if max_elevation_m >= 1000.0 or cumulative_climb_m >= 450.0:
        return "mid_ridge"
    return "lowland_leisure"


def compute_effort_index(distance_km: float, cumulative_climb_m: float, max_elevation_m: float) -> float:
    """Compute composite physical exertion index combining distance, climb, and altitude factor."""
    altitude_factor = 1.0 + max(0.0, (max_elevation_m - 2000.0) / 4000.0)
    raw = ((distance_km * 1.15) + (cumulative_climb_m / 110.0)) * altitude_factor
    return round(max(0.5, raw), 4)


def parse_single_route(raw: Any) -> TrailCandidateSignal | None:
    """Parse and sanitize a single raw hiking route dictionary; return None if unidentifiable."""
    if not isinstance(raw, dict):
        return None
    trail_id = str(raw.get("trail_id", "")).strip()
    if not trail_id:
        return None

    flags: list[str] = []
    name = str(raw.get("name", trail_id)).strip() or trail_id
    region = str(raw.get("region", "unknown_region")).strip() or "unknown_region"
    raw_terrain = str(raw.get("terrain", "")).strip().lower()
    terrain = _TERRAIN_SYNONYMS.get(raw_terrain, "")
    if terrain not in TERRAIN_LABELS:
        terrain = "forest_trail"
        flags.append("terrain_fallback")

    distance_km = _safe_float(raw.get("distance_km"), 10.0, 0.5, 250.0, flags, "distance_km")
    climb_m = _safe_float(raw.get("cumulative_climb_m"), 300.0, 0.0, 12000.0, flags, "cumulative_climb_m")
    max_elev_m = _safe_float(raw.get("max_elevation_m"), 800.0, 0.0, 8848.0, flags, "max_elevation_m")
    completion_rate = _safe_float(raw.get("completion_rate"), 0.75, 0.05, 1.0, flags, "completion_rate")
    exposure_pos = _safe_int(raw.get("logged_exposure_pos"), 10, 1, flags, "logged_exposure_pos")
    propensity = _safe_float(raw.get("propensity_score"), 0.25, 0.01, 1.0, flags, "propensity_score")

    raw_tags = raw.get("tags", [])
    if isinstance(raw_tags, (list, tuple)):
        tags = tuple(str(t).strip() for t in raw_tags if str(t).strip())
    else:
        tags = ()
        flags.append("tags_invalid")

    updated_at = str(raw.get("updated_at", "")).strip() or "1970-01-01T00:00:00Z"
    band = classify_elevation_band(max_elev_m, climb_m)
    effort_idx = compute_effort_index(distance_km, climb_m, max_elev_m)

    return TrailCandidateSignal(
        trail_id=trail_id,
        name=name,
        region=region,
        terrain=terrain,
        distance_km=round(distance_km, 2),
        cumulative_climb_m=round(climb_m, 1),
        max_elevation_m=round(max_elev_m, 1),
        elevation_band=band,
        effort_index=effort_idx,
        completion_rate=round(completion_rate, 4),
        logged_exposure_pos=exposure_pos,
        propensity_score=round(propensity, 4),
        tags=tags,
        updated_at=updated_at,
        sanitized_flags=tuple(flags),
    )


def extract_route_signals(raw_routes: Sequence[Any] | None, requested_k: int = 8) -> ExtractionBatch:
    """Safely extract normalized trail signals with explicit guard on empty or invalid pools."""
    safe_k = max(0, int(requested_k)) if isinstance(requested_k, int) and not isinstance(requested_k, bool) else 0
    if not raw_routes or safe_k == 0:
        reason = "requested_k_zero" if safe_k == 0 else "empty_candidate_pool"
        return ExtractionBatch(
            candidates=(),
            diagnostics=ExtractionDiagnostics(
                status="EMPTY_CANDIDATES",
                input_count=len(raw_routes) if raw_routes else 0,
                accepted_count=0,
                dropped_count=len(raw_routes) if raw_routes else 0,
                sanitized_count=0,
                requested_k=safe_k,
                warnings=(reason,),
            ),
        )

    accepted: list[TrailCandidateSignal] = []
    seen_ids: set[str] = set()
    dropped = 0
    sanitized = 0
    warnings: list[str] = []

    for item in raw_routes:
        parsed = parse_single_route(item)
        if parsed is None:
            dropped += 1
            continue
        if parsed.trail_id in seen_ids:
            dropped += 1
            warnings.append(f"duplicate_trail_id:{parsed.trail_id}")
            continue
        seen_ids.add(parsed.trail_id)
        if parsed.sanitized_flags:
            sanitized += 1
        accepted.append(parsed)

    status = "OK" if accepted else "EMPTY_CANDIDATES"
    if not accepted:
        warnings.append("all_candidates_rejected")

    return ExtractionBatch(
        candidates=tuple(accepted),
        diagnostics=ExtractionDiagnostics(
            status=status,
            input_count=len(raw_routes),
            accepted_count=len(accepted),
            dropped_count=dropped,
            sanitized_count=sanitized,
            requested_k=safe_k,
            warnings=tuple(warnings),
        ),
    )
