"""Terrain quota conservation allocator using Hamilton largest-remainder method."""

from trail_hiking_rank.terrain_quota_matrix.contracts import TerrainQuotaPlan
from trail_hiking_rank.terrain_quota_matrix.service import TerrainQuotaService

__all__ = [
    "TerrainQuotaPlan",
    "TerrainQuotaService",
]
