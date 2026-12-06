"""Service facade for elevation-band diversity packing and anti-clustering metrics."""

from __future__ import annotations

from typing import Any, Sequence

from trail_hiking_rank.core import load_json_config
from trail_hiking_rank.elevation_band_packer.band_reranker import (
    count_consecutive_violations,
    pack_diverse_trails,
)
from trail_hiking_rank.elevation_band_packer.contracts import PackedSequenceResult
from trail_hiking_rank.storm_closure_decay.contracts import DecayedScoredRoute
from trail_hiking_rank.terrain_quota_matrix.contracts import TerrainQuotaPlan


class ElevationBandPackerService:
    """Arranges surviving trail routes into terrain- and elevation-diversified sequences."""

    def __init__(self) -> None:
        defaults = load_json_config("configs/trail_defaults.json").get("packer", {})
        self.max_consecutive_same_terrain = int(defaults.get("max_consecutive_same_terrain", 1))
        self.max_consecutive_same_band = int(defaults.get("max_consecutive_same_band", 2))
        self.default_top_k = int(defaults.get("default_top_k", 8))

    def pack_sequence(
        self,
        survivors: Sequence[DecayedScoredRoute],
        quota_plan: TerrainQuotaPlan,
    ) -> PackedSequenceResult:
        """Pack final recommendation list obeying quota allocations and anti-clustering rules."""
        return pack_diverse_trails(
            survivors=survivors,
            quota_plan=quota_plan,
            max_consecutive_same_terrain=self.max_consecutive_same_terrain,
            max_consecutive_same_band=self.max_consecutive_same_band,
        )

    def measure_sequence_diversity(self, result: PackedSequenceResult) -> dict[str, Any]:
        """Compute diversity summary metrics for a packed trail sequence."""
        terrains = [entry.terrain for entry in result.entries]
        bands = [entry.elevation_band for entry in result.entries]
        return {
            "actual_k": result.actual_k,
            "distinct_terrains": len(set(terrains)),
            "distinct_bands": len(set(bands)),
            "consecutive_terrain_violations": count_consecutive_violations(
                terrains, self.max_consecutive_same_terrain
            ),
            "consecutive_band_violations": count_consecutive_violations(
                bands, self.max_consecutive_same_band
            ),
        }

    def verify_quota_alignment(
        self,
        result: PackedSequenceResult,
        quota_plan: TerrainQuotaPlan,
    ) -> bool:
        """Confirm packed sequence counts match the conserved terrain quota plan."""
        if result.actual_k != quota_plan.effective_k:
            return False
        for terrain, expected_count in quota_plan.allocations.items():
            if result.terrain_distribution.get(terrain, 0) != expected_count:
                return False
        return True
