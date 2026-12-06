"""Unit tests for hike_decision_log module verifying WAL persistence and atomic JSON export."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from trail_hiking_rank.core import TrailWalStore
from trail_hiking_rank.elevation_band_packer import ElevationBandPackerService
from trail_hiking_rank.hike_decision_log import HikeDecisionLogService
from trail_hiking_rank.route_signal_extractor import RouteSignalExtractorService
from trail_hiking_rank.storm_closure_decay import StormClosureDecayService
from trail_hiking_rank.terrain_quota_matrix import TerrainQuotaService
from trail_hiking_rank.trail_effort_ranker import (
    HikerQueryContext,
    TrailEffortRankerService,
)
from trail_hiking_rank.trail_rank_config_db import PolicyConfigSnapshot


class TestHikeDecisionLog(unittest.TestCase):
    """Independent unit tests for SQLite WAL decision journaling and atomic snapshots."""

    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp_dir.name) / "decision_test.db"
        self.wal_store = TrailWalStore(db_path=self.db_path)
        self.snap = PolicyConfigSnapshot(
            policy_version="v2026.12.05-log",
            revision=1,
            config_hash="hash-log-001",
            terrain_weights={"canyon": 0.2, "alpine_meadow": 0.2, "forest_trail": 0.2, "danxia": 0.2, "coastline": 0.2},
            rule_priorities={"P1_MUDSLIDE_EVACUATION": 100},
            active_closures=(),
            updated_at="2026-12-05T12:00:00Z",
        )
        self.log_svc = HikeDecisionLogService(self.wal_store, initial_snapshot=self.snap)

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def _build_pack_and_closure(self):
        extractor = RouteSignalExtractorService()
        ranker = TrailEffortRankerService()
        closure_svc = StormClosureDecayService(initial_snapshot=self.snap)
        quota_svc = TerrainQuotaService(initial_snapshot=self.snap)
        packer = ElevationBandPackerService()

        batch = extractor.extract_batch(
            [
                {"trail_id": "T1", "terrain": "canyon", "region": "r1", "distance_km": 15, "cumulative_climb_m": 600},
                {"trail_id": "T2", "terrain": "danxia", "region": "r2", "distance_km": 12, "cumulative_climb_m": 400},
                {"trail_id": "T3", "terrain": "coastline", "region": "r3", "distance_km": 9, "cumulative_climb_m": 250},
            ],
            requested_k=3,
        )
        query = HikerQueryContext(query_id="Q-LOG", query_text="周末徒步")
        ranked = ranker.score_candidates(batch.candidates, query)
        closure_batch = closure_svc.evaluate_routes(
            ranked.scored_routes,
            extra_alerts=[
                {
                    "alert_id": "ALT-LOG",
                    "trail_id": "T1",
                    "region": "r1",
                    "rule_code": "P1_MUDSLIDE_EVACUATION",
                    "issued_at": "2026-12-05T10:00:00Z",
                    "expires_at": "2026-12-06T10:00:00Z",
                    "reason": "mudslide",
                }
            ],
        )
        quota_plan = quota_svc.compute_quota_for_routes(
            target_k=3,
            scored_routes=[s.scored_route for s in closure_batch.survivors],
        )
        packed = packer.pack_sequence(closure_batch.survivors, quota_plan)
        return packed, closure_batch, quota_plan

    def test_record_and_fetch_decision_voucher_by_id(self) -> None:
        """Recorded decision voucher persists in SQLite WAL and can be retrieved by ID."""
        packed, closure_batch, quota_plan = self._build_pack_and_closure()
        voucher = self.log_svc.record_rerank_decision(
            query_id="Q-LOG-1",
            packed_result=packed,
            closure_batch=closure_batch,
            quota_plan=quota_plan,
        )
        fetched = self.log_svc.get_decision(voucher.decision_id)
        self.assertIsNotNone(fetched)
        self.assertEqual(fetched.decision_id, voucher.decision_id)
        self.assertEqual(fetched.config_hash, "hash-log-001")
        self.assertEqual(fetched.selected_count, 2)
        self.assertEqual(fetched.eliminated_count, 1)
        self.assertTrue(fetched.has_quota_proof())

    def test_recent_decisions_ordered_newest_first(self) -> None:
        """list_recent_decisions returns newest persisted decisions first up to limit."""
        packed, closure_batch, quota_plan = self._build_pack_and_closure()
        v1 = self.log_svc.record_rerank_decision("Q1", packed, closure_batch, quota_plan)
        v2 = self.log_svc.record_rerank_decision("Q2", packed, closure_batch, quota_plan)
        recent = self.log_svc.list_recent_decisions(limit=2)
        self.assertEqual(len(recent), 2)
        self.assertEqual(recent[0]["decision_id"], v2.decision_id)
        self.assertEqual(recent[1]["decision_id"], v1.decision_id)

    def test_atomic_json_snapshot_export(self) -> None:
        """export_json_snapshot writes valid JSON atomically without leftover temp files."""
        packed, closure_batch, quota_plan = self._build_pack_and_closure()
        self.log_svc.record_rerank_decision("Q-SNAP", packed, closure_batch, quota_plan)
        out_file = Path(self.tmp_dir.name) / "exports" / "audit_snapshot.json"
        written = self.log_svc.export_json_snapshot(out_file, limit=10)
        self.assertTrue(written.exists())
        payload = json.loads(written.read_text(encoding="utf-8"))
        self.assertEqual(payload["exported_count"], 1)
        self.assertEqual(payload["decisions"][0]["query_id"], "Q-SNAP")
        leftover_tmp = [p for p in out_file.parent.iterdir() if p.name.endswith(".tmp")]
        self.assertEqual(leftover_tmp, [])

    def test_config_hash_sync_updates_stamped_hash(self) -> None:
        """Receiving a new PolicyConfigSnapshot updates stamped config_hash in logs."""
        packed, closure_batch, quota_plan = self._build_pack_and_closure()
        next_snap = PolicyConfigSnapshot(
            policy_version="v2026.12.05-log-v2",
            revision=2,
            config_hash="hash-log-002",
            terrain_weights=self.snap.terrain_weights,
            rule_priorities=self.snap.rule_priorities,
            active_closures=(),
            updated_at="2026-12-05T12:15:00Z",
        )
        self.log_svc.on_config_update(next_snap)
        self.assertEqual(self.log_svc.active_config_hash, "hash-log-002")
        self.assertEqual(self.log_svc.invalidation_count, 2)
        voucher = self.log_svc.record_rerank_decision("Q-SYNC", packed, closure_batch, quota_plan)
        self.assertEqual(voucher.config_hash, "hash-log-002")

    def test_ood_rejected_voucher_persists_zero_selected(self) -> None:
        """OOD-rejected decision logs cleanly with ood_rejected=True and zero selected trails."""
        packed, _, _ = self._build_pack_and_closure()
        empty_pack = type(packed)(
            config_hash=self.snap.config_hash,
            policy_version=self.snap.policy_version,
            target_k=5,
            actual_k=0,
            entries=(),
            terrain_distribution={},
            band_distribution={},
            consecutive_terrain_violations=0,
            consecutive_band_violations=0,
        )
        voucher = self.log_svc.record_rerank_decision(
            query_id="Q-OOD",
            packed_result=empty_pack,
            closure_batch=None,
            quota_plan=None,
            ood_rejected=True,
            rejection_reason="non_outdoor_intent",
        )
        self.assertTrue(voucher.ood_rejected)
        self.assertEqual(voucher.selected_count, 0)
        self.assertTrue(voucher.has_quota_proof())

    def test_missing_decision_id_returns_none(self) -> None:
        """Looking up a non-existent decision_id returns None cleanly."""
        self.assertIsNone(self.log_svc.get_decision("DEC-DOES-NOT-EXIST"))


if __name__ == "__main__":
    unittest.main()
