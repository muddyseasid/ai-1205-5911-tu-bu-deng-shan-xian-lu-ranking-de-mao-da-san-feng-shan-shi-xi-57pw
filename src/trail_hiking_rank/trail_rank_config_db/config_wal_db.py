"""SQLite WAL BEGIN IMMEDIATE optimistic-lock repository for trail policies."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from typing import Any

from trail_hiking_rank.core import (
    RevisionConflictError,
    TrailWalStore,
    compute_canonical_hash,
    load_json_config,
)
from trail_hiking_rank.trail_rank_config_db.contracts import (
    CANONICAL_TERRAINS,
    PolicyConfigSnapshot,
    PolicyMutationRequest,
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _normalize_weights(raw_weights: dict[str, float]) -> dict[str, float]:
    cleaned: dict[str, float] = {}
    for terrain in CANONICAL_TERRAINS:
        val = float(raw_weights.get(terrain, 0.0))
        cleaned[terrain] = max(0.0, val)
    total = sum(cleaned.values())
    if total <= 0.0:
        equal = round(1.0 / len(CANONICAL_TERRAINS), 6)
        return {terrain: equal for terrain in CANONICAL_TERRAINS}
    return {terrain: round(val / total, 6) for terrain, val in cleaned.items()}


def _build_hash_payload(
    policy_version: str,
    terrain_weights: dict[str, float],
    rule_priorities: dict[str, int],
    closures: list[dict[str, Any]],
    circuit_breaker_active: bool = False,
) -> dict[str, Any]:
    return {
        "policy_version": policy_version,
        "terrain_weights": terrain_weights,
        "rule_priorities": rule_priorities,
        "active_closures": closures,
        "circuit_breaker_active": circuit_breaker_active,
    }


class ConfigWalRepository:
    """Optimistic-lock SQLite WAL store for trail closure and terrain quota versions."""

    def __init__(self, wal_store: TrailWalStore) -> None:
        self.wal_store = wal_store

    def bootstrap_if_empty(self) -> PolicyConfigSnapshot:
        """Seed initial policy revision 1 from configs/trail_policies.json if table is empty."""
        defaults = load_json_config("configs/trail_policies.json")
        raw_weights = defaults.get("terrain_weights", {t: 0.2 for t in CANONICAL_TERRAINS})
        weights = _normalize_weights({str(k): float(v) for k, v in raw_weights.items()})
        priorities = {
            str(k): int(v)
            for k, v in defaults.get(
                "rule_priorities",
                {
                    "P1_MUDSLIDE_EVACUATION": 100,
                    "P2_OFFICIAL_CLOSURE": 80,
                    "P3_RAINFALL_SURGE_CUTOFF": 60,
                    "P4_FLASH_FLOOD_DECAY": 40,
                    "P5_ADVISORY_CAUTION": 20,
                },
            ).items()
        }
        closures = [dict(item) for item in defaults.get("active_closures", []) if isinstance(item, dict)]
        policy_version = str(defaults.get("policy_version", "v2026.12.01-initial"))
        now = _utc_now_iso()
        config_hash = compute_canonical_hash(
            _build_hash_payload(policy_version, weights, priorities, closures)
        )

        with self.wal_store.immediate_transaction() as conn:
            row = conn.execute("SELECT * FROM trail_policy_state WHERE slot_id = 1;").fetchone()
            if row is not None:
                return self._row_to_snapshot(row)

            weights_json = json.dumps(weights, sort_keys=True, ensure_ascii=False)
            closures_json = json.dumps(closures, sort_keys=True, ensure_ascii=False)
            priorities_json = json.dumps(priorities, sort_keys=True, ensure_ascii=False)
            conn.execute(
                """
                INSERT INTO trail_policy_state (
                    slot_id, policy_version, revision, config_hash,
                    terrain_weights_json, closures_json, rule_priorities_json, updated_at
                ) VALUES (1, ?, 1, ?, ?, ?, ?, ?);
                """,
                (policy_version, config_hash, weights_json, closures_json, priorities_json, now),
            )
            conn.execute(
                """
                INSERT INTO trail_policy_history (
                    revision, policy_version, config_hash,
                    terrain_weights_json, closures_json, rule_priorities_json, change_note, recorded_at
                ) VALUES (1, ?, ?, ?, ?, ?, 'initial_bootstrap', ?);
                """,
                (policy_version, config_hash, weights_json, closures_json, priorities_json, now),
            )
            inserted = conn.execute("SELECT * FROM trail_policy_state WHERE slot_id = 1;").fetchone()
            return self._row_to_snapshot(inserted)

    def fetch_active(self) -> PolicyConfigSnapshot:
        """Read current active policy snapshot from SQLite WAL."""
        conn = self.wal_store.connect()
        try:
            row = conn.execute("SELECT * FROM trail_policy_state WHERE slot_id = 1;").fetchone()
        finally:
            conn.close()
        if row is None:
            return self.bootstrap_if_empty()
        return self._row_to_snapshot(row)

    def commit_optimistic_update(self, request: PolicyMutationRequest) -> PolicyConfigSnapshot:
        """Atomically verify expected_revision inside BEGIN IMMEDIATE before updating."""
        with self.wal_store.immediate_transaction() as conn:
            row = conn.execute("SELECT * FROM trail_policy_state WHERE slot_id = 1;").fetchone()
            if row is None:
                raise RevisionConflictError(expected_revision=request.expected_revision, actual_revision=0)

            actual_rev = int(row["revision"])
            if actual_rev != request.expected_revision:
                raise RevisionConflictError(expected_revision=request.expected_revision, actual_revision=actual_rev)

            current = self._row_to_snapshot(row)
            next_weights = (
                _normalize_weights(request.terrain_weights)
                if request.terrain_weights is not None
                else dict(current.terrain_weights)
            )
            next_priorities = (
                {str(k): int(v) for k, v in request.rule_priorities.items()}
                if request.rule_priorities is not None
                else dict(current.rule_priorities)
            )
            next_closures = (
                [dict(c) for c in request.closures]
                if request.closures is not None
                else [dict(c) for c in current.active_closures]
            )
            next_rev = actual_rev + 1
            now = _utc_now_iso()
            next_hash = compute_canonical_hash(
                _build_hash_payload(request.policy_version, next_weights, next_priorities, next_closures)
            )
            weights_json = json.dumps(next_weights, sort_keys=True, ensure_ascii=False)
            closures_json = json.dumps(next_closures, sort_keys=True, ensure_ascii=False)
            priorities_json = json.dumps(next_priorities, sort_keys=True, ensure_ascii=False)

            conn.execute(
                """
                UPDATE trail_policy_state
                SET policy_version = ?, revision = ?, config_hash = ?,
                    terrain_weights_json = ?, closures_json = ?, rule_priorities_json = ?, updated_at = ?
                WHERE slot_id = 1 AND revision = ?;
                """,
                (
                    request.policy_version,
                    next_rev,
                    next_hash,
                    weights_json,
                    closures_json,
                    priorities_json,
                    now,
                    actual_rev,
                ),
            )
            conn.execute(
                """
                INSERT INTO trail_policy_history (
                    revision, policy_version, config_hash,
                    terrain_weights_json, closures_json, rule_priorities_json, change_note, recorded_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    next_rev,
                    request.policy_version,
                    next_hash,
                    weights_json,
                    closures_json,
                    priorities_json,
                    request.change_note,
                    now,
                ),
            )
            updated = conn.execute("SELECT * FROM trail_policy_state WHERE slot_id = 1;").fetchone()
            return self._row_to_snapshot(updated)

    def rollback_to_revision(self, target_revision: int, expected_revision: int) -> PolicyConfigSnapshot:
        """Restore a historical policy payload under a fresh monotonic revision number."""
        with self.wal_store.immediate_transaction() as conn:
            current_row = conn.execute("SELECT * FROM trail_policy_state WHERE slot_id = 1;").fetchone()
            if current_row is None:
                raise RevisionConflictError(expected_revision=expected_revision, actual_revision=0)
            actual_rev = int(current_row["revision"])
            if actual_rev != expected_revision:
                raise RevisionConflictError(expected_revision=expected_revision, actual_revision=actual_rev)

            hist_row = conn.execute(
                "SELECT * FROM trail_policy_history WHERE revision = ?;",
                (target_revision,),
            ).fetchone()
            if hist_row is None:
                raise ValueError(f"Historical policy revision {target_revision} does not exist")

            next_rev = actual_rev + 1
            now = _utc_now_iso()
            restored_version = f"{hist_row['policy_version']}-rb{target_revision}"
            weights = json.loads(hist_row["terrain_weights_json"])
            priorities = json.loads(hist_row["rule_priorities_json"])
            closures = json.loads(hist_row["closures_json"])
            next_hash = compute_canonical_hash(
                _build_hash_payload(restored_version, weights, priorities, closures)
            )
            conn.execute(
                """
                UPDATE trail_policy_state
                SET policy_version = ?, revision = ?, config_hash = ?,
                    terrain_weights_json = ?, closures_json = ?, rule_priorities_json = ?, updated_at = ?
                WHERE slot_id = 1 AND revision = ?;
                """,
                (
                    restored_version,
                    next_rev,
                    next_hash,
                    hist_row["terrain_weights_json"],
                    hist_row["closures_json"],
                    hist_row["rule_priorities_json"],
                    now,
                    actual_rev,
                ),
            )
            conn.execute(
                """
                INSERT INTO trail_policy_history (
                    revision, policy_version, config_hash,
                    terrain_weights_json, closures_json, rule_priorities_json, change_note, recorded_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    next_rev,
                    restored_version,
                    next_hash,
                    hist_row["terrain_weights_json"],
                    hist_row["closures_json"],
                    hist_row["rule_priorities_json"],
                    f"rollback_to_rev_{target_revision}",
                    now,
                ),
            )
            updated = conn.execute("SELECT * FROM trail_policy_state WHERE slot_id = 1;").fetchone()
            return self._row_to_snapshot(updated)

    def list_history(self, limit: int = 20) -> list[dict[str, Any]]:
        """List historical policy revisions ordered newest-first."""
        conn = self.wal_store.connect()
        try:
            rows = conn.execute(
                "SELECT revision, policy_version, config_hash, change_note, recorded_at "
                "FROM trail_policy_history ORDER BY revision DESC LIMIT ?;",
                (max(1, int(limit)),),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    @staticmethod
    def _row_to_snapshot(row: Any) -> PolicyConfigSnapshot:
        weights = json.loads(row["terrain_weights_json"])
        priorities = json.loads(row["rule_priorities_json"])
        closures = json.loads(row["closures_json"])
        return PolicyConfigSnapshot(
            policy_version=str(row["policy_version"]),
            revision=int(row["revision"]),
            config_hash=str(row["config_hash"]),
            terrain_weights={str(k): float(v) for k, v in weights.items()},
            rule_priorities={str(k): int(v) for k, v in priorities.items()},
            active_closures=tuple(dict(item) for item in closures),
            updated_at=str(row["updated_at"]),
            circuit_breaker_active=False,
        )
