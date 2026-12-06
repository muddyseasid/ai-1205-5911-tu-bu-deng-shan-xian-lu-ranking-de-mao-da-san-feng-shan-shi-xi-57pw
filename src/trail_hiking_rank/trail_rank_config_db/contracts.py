"""Typed contracts for trail ranking policy snapshots, optimistic mutations, and subscriber broadcasts."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable


CANONICAL_TERRAINS: tuple[str, ...] = (
    "canyon",
    "alpine_meadow",
    "forest_trail",
    "danxia",
    "coastline",
)


@dataclass(frozen=True)
class PolicyConfigSnapshot:
    """Immutable active policy version broadcast to downstream ranking modules."""

    policy_version: str
    revision: int
    config_hash: str
    terrain_weights: dict[str, float]
    rule_priorities: dict[str, int]
    active_closures: tuple[dict[str, Any], ...]
    updated_at: str
    circuit_breaker_active: bool = False

    def to_dict(self) -> dict[str, Any]:
        """Serialize policy snapshot into a JSON-safe dictionary."""
        return {
            "policy_version": self.policy_version,
            "revision": self.revision,
            "config_hash": self.config_hash,
            "terrain_weights": dict(self.terrain_weights),
            "rule_priorities": dict(self.rule_priorities),
            "active_closures": [dict(item) for item in self.active_closures],
            "updated_at": self.updated_at,
            "circuit_breaker_active": self.circuit_breaker_active,
        }


@dataclass(frozen=True)
class PolicyMutationRequest:
    """Optimistic-lock mutation request for publishing closure or quota updates."""

    expected_revision: int
    policy_version: str
    terrain_weights: dict[str, float] | None = None
    closures: list[dict[str, Any]] | None = None
    rule_priorities: dict[str, int] | None = None
    change_note: str = "policy_update"


@dataclass(frozen=True)
class PolicyPublishReceipt:
    """Audit receipt returned after a policy publish, rollback, or circuit-break."""

    previous_revision: int
    new_revision: int
    previous_hash: str
    new_hash: str
    notified_subscribers: tuple[str, ...] = field(default_factory=tuple)
    action: str = "publish"

    def to_dict(self) -> dict[str, Any]:
        """Serialize publish receipt into a JSON-safe dictionary."""
        return {
            "previous_revision": self.previous_revision,
            "new_revision": self.new_revision,
            "previous_hash": self.previous_hash,
            "new_hash": self.new_hash,
            "notified_subscribers": list(self.notified_subscribers),
            "action": self.action,
        }


@runtime_checkable
class ConfigSubscriber(Protocol):
    """Protocol implemented by modules that invalidate caches on config_hash updates."""

    @property
    def subscriber_name(self) -> str:
        """Stable identifier of the downstream subscriber."""

    def on_config_update(self, snapshot: PolicyConfigSnapshot) -> None:
        """Invalidate module caches and adopt the new policy snapshot."""
