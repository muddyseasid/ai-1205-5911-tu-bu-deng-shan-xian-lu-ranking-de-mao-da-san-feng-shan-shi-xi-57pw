"""Unit tests for trail_rank_config_db module covering  and ."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from trail_hiking_rank.core import RevisionConflictError, TrailWalStore
from trail_hiking_rank.hike_decision_log import HikeDecisionLogService
from trail_hiking_rank.storm_closure_decay import StormClosureDecayService
from trail_hiking_rank.terrain_quota_matrix import TerrainQuotaService
from trail_hiking_rank.trail_rank_config_db import (
    PolicyMutationRequest,
    TrailConfigService,
)


class TestTrailRankConfigDb(unittest.TestCase):
    """Independent unit tests for SQLite WAL optimistic locking and config_hash broadcast."""

    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp_dir.name) / "config_test.db"
        self.wal_store = TrailWalStore(db_path=self.db_path)
        self.config_svc = TrailConfigService(self.wal_store)

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_wal_journal_mode_enabled_on_bootstrap(self) -> None:
        """SQLite store runs in WAL mode and bootstraps revision 1 cleanly."""
        self.assertEqual(self.wal_store.check_wal_mode().lower(), "wal")
        snap = self.config_svc.get_active_snapshot()
        self.assertEqual(snap.revision, 1)
        self.assertNotEqual(snap.config_hash, "")

    def test_optimistic_lock_rejects_stale_revision(self) -> None:
        """Stale expected_revision raises RevisionConflictError inside BEGIN IMMEDIATE."""
        snap = self.config_svc.get_active_snapshot()
        receipt = self.config_svc.publish_policy(
            PolicyMutationRequest(
                expected_revision=snap.revision,
                policy_version="v2026.12.05-r2",
                terrain_weights={"canyon": 0.4, "alpine_meadow": 0.2, "forest_trail": 0.2, "danxia": 0.1, "coastline": 0.1},
                change_note="first_writer",
            )
        )
        self.assertEqual(receipt.new_revision, 2)

        with self.assertRaises(RevisionConflictError) as ctx:
            self.config_svc.publish_policy(
                PolicyMutationRequest(
                    expected_revision=1,
                    policy_version="v2026.12.05-stale",
                    change_note="stale_writer",
                )
            )
        self.assertEqual(ctx.exception.expected_revision, 1)
        self.assertEqual(ctx.exception.actual_revision, 2)
        self.assertEqual(self.config_svc.get_active_snapshot().policy_version, "v2026.12.05-r2")

    def test_publish_broadcasts_config_hash_to_three_modules(self) -> None:
        """Policy publish broadcasts updated config_hash to quota, closure, and decision log."""
        quota_svc = TerrainQuotaService()
        closure_svc = StormClosureDecayService()
        log_svc = HikeDecisionLogService(self.wal_store)

        self.config_svc.register_subscriber(quota_svc)
        self.config_svc.register_subscriber(closure_svc)
        self.config_svc.register_subscriber(log_svc)

        initial_hash = self.config_svc.get_active_snapshot().config_hash
        self.assertEqual(quota_svc.active_config_hash, initial_hash)
        self.assertEqual(closure_svc.active_config_hash, initial_hash)
        self.assertEqual(log_svc.active_config_hash, initial_hash)

        receipt = self.config_svc.publish_closure_alert(
            expected_revision=1,
            alert={
                "alert_id": "ALT-BCAST-1",
                "trail_id": "TRL-103",
                "region": "yunnan_shangrila",
                "rule_code": "P1_MUDSLIDE_EVACUATION",
                "rainfall_mm_24h": 95.0,
                "issued_at": "2026-12-05T11:00:00Z",
                "expires_at": "2026-12-06T18:00:00Z",
                "reason": "broadcast test",
            },
        )
        self.assertNotEqual(receipt.new_hash, initial_hash)
        self.assertEqual(set(receipt.notified_subscribers), {"terrain_quota_matrix", "storm_closure_decay", "hike_decision_log"})
        self.assertEqual(quota_svc.active_config_hash, receipt.new_hash)
        self.assertEqual(closure_svc.active_config_hash, receipt.new_hash)
        self.assertEqual(log_svc.active_config_hash, receipt.new_hash)

    def test_rollback_restores_weights_and_propagates_hash(self) -> None:
        """Rollback creates new monotonic revision and notifies all subscribers."""
        quota_svc = TerrainQuotaService()
        closure_svc = StormClosureDecayService()
        log_svc = HikeDecisionLogService(self.wal_store)
        self.config_svc.register_subscriber(quota_svc)
        self.config_svc.register_subscriber(closure_svc)
        self.config_svc.register_subscriber(log_svc)

        self.config_svc.publish_policy(
            PolicyMutationRequest(
                expected_revision=1,
                policy_version="v2026.12.05-bad",
                terrain_weights={"canyon": 0.9, "alpine_meadow": 0.1, "forest_trail": 0.0, "danxia": 0.0, "coastline": 0.0},
            )
        )
        rb_receipt = self.config_svc.rollback_policy(target_revision=1, expected_revision=2)
        self.assertEqual(rb_receipt.action, "rollback")
        self.assertEqual(rb_receipt.new_revision, 3)
        self.assertEqual(quota_svc.active_config_hash, rb_receipt.new_hash)
        self.assertEqual(closure_svc.active_config_hash, rb_receipt.new_hash)
        self.assertEqual(log_svc.active_config_hash, rb_receipt.new_hash)

    def test_circuit_breaker_propagates_safe_hash(self) -> None:
        """Triggering circuit breaker broadcasts safe equal-quota config_hash."""
        quota_svc = TerrainQuotaService()
        closure_svc = StormClosureDecayService()
        log_svc = HikeDecisionLogService(self.wal_store)
        self.config_svc.register_subscriber(quota_svc)
        self.config_svc.register_subscriber(closure_svc)
        self.config_svc.register_subscriber(log_svc)

        cb_receipt = self.config_svc.trigger_circuit_breaker("unit_test_cb")
        self.assertEqual(cb_receipt.action, "circuit_break")
        self.assertEqual(quota_svc.active_config_hash, cb_receipt.new_hash)
        self.assertEqual(closure_svc.active_config_hash, cb_receipt.new_hash)
        self.assertEqual(log_svc.active_config_hash, cb_receipt.new_hash)

    def test_policy_history_records_monotonic_audit_trail(self) -> None:
        """Policy history retains every committed mutation and rollback ordered newest-first."""
        self.config_svc.publish_policy(
            PolicyMutationRequest(expected_revision=1, policy_version="v2", change_note="rev2")
        )
        history = self.config_svc.list_history(limit=10)
        self.assertEqual(len(history), 2)
        self.assertEqual(history[0]["revision"], 2)
        self.assertEqual(history[1]["revision"], 1)


if __name__ == "__main__":
    unittest.main()
