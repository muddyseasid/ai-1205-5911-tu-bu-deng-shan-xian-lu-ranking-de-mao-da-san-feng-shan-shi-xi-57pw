"""Service layer coordinating optimistic policy mutations and config_hash broadcasts."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from trail_hiking_rank.core import TrailWalStore, compute_canonical_hash
from trail_hiking_rank.trail_rank_config_db.config_wal_db import ConfigWalRepository
from trail_hiking_rank.trail_rank_config_db.contracts import (
    CANONICAL_TERRAINS,
    ConfigSubscriber,
    PolicyConfigSnapshot,
    PolicyMutationRequest,
    PolicyPublishReceipt,
)


class TrailConfigService:
    """Manages active policy revisions and broadcasts config_hash changes to subscribers."""

    def __init__(self, wal_store: TrailWalStore) -> None:
        self._repo = ConfigWalRepository(wal_store)
        self._subscribers: dict[str, ConfigSubscriber] = {}
        self._active_snapshot = self._repo.bootstrap_if_empty()

    def register_subscriber(self, subscriber: ConfigSubscriber) -> None:
        """Register a downstream module subscriber and sync current snapshot immediately."""
        self._subscribers[subscriber.subscriber_name] = subscriber
        subscriber.on_config_update(self._active_snapshot)

    def get_active_snapshot(self) -> PolicyConfigSnapshot:
        """Return currently active policy snapshot (synced with SQLite WAL)."""
        if not self._active_snapshot.circuit_breaker_active:
            self._active_snapshot = self._repo.fetch_active()
        return self._active_snapshot

    def publish_policy(self, request: PolicyMutationRequest) -> PolicyPublishReceipt:
        """Commit an optimistic-lock update and broadcast the new config_hash to subscribers."""
        previous = self.get_active_snapshot()
        updated = self._repo.commit_optimistic_update(request)
        self._active_snapshot = updated
        notified = self._broadcast(updated)
        return PolicyPublishReceipt(
            previous_revision=previous.revision,
            new_revision=updated.revision,
            previous_hash=previous.config_hash,
            new_hash=updated.config_hash,
            notified_subscribers=notified,
            action="publish",
        )

    def publish_closure_alert(
        self,
        expected_revision: int,
        alert: dict[str, Any],
        policy_version: str | None = None,
    ) -> PolicyPublishReceipt:
        """Append or replace a trail storm closure alert under optimistic lock."""
        current = self.get_active_snapshot()
        merged = [dict(item) for item in current.active_closures if item.get("alert_id") != alert.get("alert_id")]
        merged.append(dict(alert))
        next_version = policy_version or f"v{datetime.now(timezone.utc).strftime('%Y.%m.%d')}-rev{expected_revision + 1}"
        request = PolicyMutationRequest(
            expected_revision=expected_revision,
            policy_version=next_version,
            closures=merged,
            change_note=f"closure_alert:{alert.get('trail_id', 'unknown')}",
        )
        return self.publish_policy(request)

    def rollback_policy(self, target_revision: int, expected_revision: int) -> PolicyPublishReceipt:
        """Rollback to a historical revision and broadcast the restored config_hash."""
        previous = self.get_active_snapshot()
        restored = self._repo.rollback_to_revision(
            target_revision=target_revision,
            expected_revision=expected_revision,
        )
        self._active_snapshot = restored
        notified = self._broadcast(restored)
        return PolicyPublishReceipt(
            previous_revision=previous.revision,
            new_revision=restored.revision,
            previous_hash=previous.config_hash,
            new_hash=restored.config_hash,
            notified_subscribers=notified,
            action="rollback",
        )

    def trigger_circuit_breaker(self, reason: str = "manual_safe_mode") -> PolicyPublishReceipt:
        """Activate safe equal-quota circuit-breaker snapshot and broadcast new config_hash."""
        previous = self.get_active_snapshot()
        equal_weight = round(1.0 / len(CANONICAL_TERRAINS), 6)
        safe_weights = {terrain: equal_weight for terrain in CANONICAL_TERRAINS}
        safe_version = f"{previous.policy_version}-cb"
        safe_hash = compute_canonical_hash(
            {
                "policy_version": safe_version,
                "terrain_weights": safe_weights,
                "rule_priorities": previous.rule_priorities,
                "active_closures": [dict(c) for c in previous.active_closures],
                "circuit_breaker_active": True,
                "reason": reason,
            }
        )
        safe_snapshot = PolicyConfigSnapshot(
            policy_version=safe_version,
            revision=previous.revision,
            config_hash=safe_hash,
            terrain_weights=safe_weights,
            rule_priorities=dict(previous.rule_priorities),
            active_closures=previous.active_closures,
            updated_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            circuit_breaker_active=True,
        )
        self._active_snapshot = safe_snapshot
        notified = self._broadcast(safe_snapshot)
        return PolicyPublishReceipt(
            previous_revision=previous.revision,
            new_revision=safe_snapshot.revision,
            previous_hash=previous.config_hash,
            new_hash=safe_snapshot.config_hash,
            notified_subscribers=notified,
            action="circuit_break",
        )

    def list_history(self, limit: int = 20) -> list[dict[str, Any]]:
        """List historical policy revision entries."""
        return self._repo.list_history(limit=limit)

    def _broadcast(self, snapshot: PolicyConfigSnapshot) -> tuple[str, ...]:
        """Notify all registered downstream modules of updated config_hash."""
        notified: list[str] = []
        for name in sorted(self._subscribers.keys()):
            self._subscribers[name].on_config_update(snapshot)
            notified.append(name)
        return tuple(notified)
