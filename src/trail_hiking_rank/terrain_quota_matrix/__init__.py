"""Terrain quota conservation allocator using Hamilton largest-remainder method."""

from trail_hiking_rank.terrain_quota_matrix.contracts import TerrainQuotaPlan
from trail_hiking_rank.terrain_quota_matrix.service import TerrainQuotaService
from trail_hiking_rank.terrain_quota_matrix.terrain_quota import (
    build_query_terrain_weights,
    compute_adaptive_terrain_weights,
    recompute_adaptive_terrain_weights,
)

__all__ = [
    "TerrainQuotaPlan",
    "TerrainQuotaService",
    "recompute_adaptive_terrain_weights",
    "compute_adaptive_terrain_weights",
    "build_query_terrain_weights",
]
