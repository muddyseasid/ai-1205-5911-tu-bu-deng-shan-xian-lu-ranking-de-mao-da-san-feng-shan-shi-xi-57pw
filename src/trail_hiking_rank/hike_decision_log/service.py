"""Service facade for trail rerank decision logging and config_hash audit stamping."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any
import uuid

from trail_hiking_rank.core import TrailWalStore
from trail_hiking_rank.elevation_band_packer.contracts import PackedSequenceResult
from trail_hiking_rank.hike_decision_log.contracts import HikeDecisionVoucher
from trail_hiking_rank.hike_decision_log.decision_journal import DecisionJournalRepository
from trail_hiking_rank.storm_closure_decay.contracts import ClosureEvaluationBatch
from trail_hiking_rank.terrain_quota_matrix.contracts import TerrainQuotaPlan
from trail_hiking_rank.trail_rank_config_db.contracts import PolicyConfigSnapshot


class HikeDecisionLogService:
    """Persists reranking decisions and tracks synchronized policy config_hash versions."""

    def __init__(
        self,
        wal_store: TrailWalStore,
        initial_snapshot: PolicyConfigSnapshot | None = None,
    ) -> None:
        self._repo = DecisionJournalRepository(wal_store)
        self._active_config_hash = "default-bootstrap"
        self._policy_version = "v0-bootstrap"
        self._invalidation_count = 0
        self._last_stamped_hash = ""
        if initial_snapshot is not None:
            self.on_config_update(initial_snapshot)

    @property
    def subscriber_name(self) -> str:
        """Stable subscriber name registered in TrailConfigService."""
        return "hike_decision_log"

    @property
    def active_config_hash(self) -> str:
        """Return currently stamped policy config_hash."""
        return self._active_config_hash

    @property
    def invalidation_count(self) -> int:
        """Return number of policy config_hash transitions observed."""
        return self._invalidation_count

    def on_config_update(self, snapshot: PolicyConfigSnapshot) -> None:
        """Synchronize audit logger config_hash upon policy publish/rollback/circuit-break."""
        if snapshot.config_hash != self._active_config_hash:
            self._invalidation_count += 1
        self._active_config_hash = snapshot.config_hash
        self._policy_version = snapshot.policy_version

    def record_rerank_decision(
        self,
        query_id: str,
        packed_result: PackedSequenceResult,
        closure_batch: ClosureEvaluationBatch | None,
        quota_plan: TerrainQuotaPlan | None,
        ood_rejected: bool = False,
        rejection_reason: str = "",
    ) -> HikeDecisionVoucher:
        """Persist one end-to-end rerank decision voucher into SQLite WAL."""
        decision_id = f"DEC-{uuid.uuid4().hex[:12].upper()}"
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        eliminated = (
            tuple(item.to_dict() for item in closure_batch.eliminated)
            if closure_batch is not None
            else ()
        )
        quota_voucher = (
            quota_plan.to_dict()
            if quota_plan is not None
            else {"ood_rejected": ood_rejected, "rejection_reason": rejection_reason}
        )
        stamped_hash = self._active_config_hash
        self._last_stamped_hash = stamped_hash

        voucher = HikeDecisionVoucher(
            decision_id=decision_id,
            query_id=query_id,
            config_hash=stamped_hash,
            policy_version=self._policy_version,
            ood_rejected=ood_rejected,
            selected_count=packed_result.actual_k,
            eliminated_count=len(eliminated),
            selected_trails=tuple(entry.to_dict() for entry in packed_result.entries),
            eliminated_trails=eliminated,
            quota_voucher=quota_voucher,
            created_at=now,
        )
        self._repo.save_voucher(voucher)
        return voucher

    def list_recent_decisions(self, limit: int = 20) -> list[dict[str, Any]]:
        """Fetch recent persisted decision vouchers serialized as dictionaries."""
        return [v.to_dict() for v in self._repo.fetch_recent(limit=limit)]

    def get_decision(self, decision_id: str) -> HikeDecisionVoucher | None:
        """Retrieve a specific persisted decision voucher by ID."""
        return self._repo.fetch_by_id(decision_id)

    def export_json_snapshot(self, output_path: str | Path, limit: int = 50) -> Path:
        """Atomically export recent decisions as a JSON audit snapshot."""
        return self._repo.export_atomic_snapshot(output_path=output_path, limit=limit)
