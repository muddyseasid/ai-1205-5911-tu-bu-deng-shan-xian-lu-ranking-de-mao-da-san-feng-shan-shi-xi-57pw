"""Typed contracts for terrain quota allocation plans and conservation verification."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class TerrainQuotaPlan:
    """Conserved integer slot allocation across canonical outdoor terrain categories."""

    target_k: int
    effective_k: int
    config_hash: str
    policy_version: str
    allocations: dict[str, int]
    supply_by_terrain: dict[str, int]
    remainders: dict[str, float]
    conservation_verified: bool
    cache_hit: bool = False

    def to_dict(self) -> dict[str, Any]:
        """Serialize terrain quota plan into a JSON-safe dictionary."""
        return {
            "target_k": self.target_k,
            "effective_k": self.effective_k,
            "config_hash": self.config_hash,
            "policy_version": self.policy_version,
            "allocations": dict(self.allocations),
            "supply_by_terrain": dict(self.supply_by_terrain),
            "remainders": dict(self.remainders),
            "conservation_verified": self.conservation_verified,
            "cache_hit": self.cache_hit,
        }

    def total_allocated(self) -> int:
        """Return total slots allocated across all terrains."""
        return sum(self.allocations.values())

    def respects_supply_caps(self) -> bool:
        """Verify every terrain allocation stays within its available candidate supply."""
        return all(
            0 <= self.allocations.get(t, 0) <= max(0, self.supply_by_terrain.get(t, 0))
            for t in self.allocations
        )
