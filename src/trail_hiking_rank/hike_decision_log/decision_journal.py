"""SQLite WAL decision journal persistence and atomic JSON audit snapshot exporter."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from trail_hiking_rank.core import TrailWalStore, atomic_write_json
from trail_hiking_rank.hike_decision_log.contracts import HikeDecisionVoucher


class DecisionJournalRepository:
    """Persists hike reranking decisions to SQLite WAL and exports atomic JSON snapshots."""

    def __init__(self, wal_store: TrailWalStore) -> None:
        self.wal_store = wal_store

    def save_voucher(self, voucher: HikeDecisionVoucher) -> None:
        """Insert or replace a HikeDecisionVoucher inside a BEGIN IMMEDIATE WAL transaction."""
        selected_json = json.dumps(list(voucher.selected_trails), ensure_ascii=False)
        eliminated_json = json.dumps(list(voucher.eliminated_trails), ensure_ascii=False)
        quota_json = json.dumps(voucher.quota_voucher, ensure_ascii=False, sort_keys=True)

        with self.wal_store.immediate_transaction() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO hike_decision_records (
                    decision_id, query_id, config_hash, policy_version,
                    ood_rejected, selected_count, eliminated_count,
                    selected_trails_json, eliminated_trails_json, quota_voucher_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    voucher.decision_id,
                    voucher.query_id,
                    voucher.config_hash,
                    voucher.policy_version,
                    1 if voucher.ood_rejected else 0,
                    voucher.selected_count,
                    voucher.eliminated_count,
                    selected_json,
                    eliminated_json,
                    quota_json,
                    voucher.created_at,
                ),
            )

    def fetch_recent(self, limit: int = 20) -> list[HikeDecisionVoucher]:
        """Load recent rerank decision vouchers ordered newest-first."""
        safe_limit = max(1, min(200, int(limit)))
        conn = self.wal_store.connect()
        try:
            rows = conn.execute(
                "SELECT * FROM hike_decision_records ORDER BY rowid DESC LIMIT ?;",
                (safe_limit,),
            ).fetchall()
        finally:
            conn.close()
        return [self._row_to_voucher(row) for row in rows]

    def fetch_by_id(self, decision_id: str) -> HikeDecisionVoucher | None:
        """Fetch a single decision voucher by its unique decision_id."""
        conn = self.wal_store.connect()
        try:
            row = conn.execute(
                "SELECT * FROM hike_decision_records WHERE decision_id = ?;",
                (decision_id,),
            ).fetchone()
        finally:
            conn.close()
        return self._row_to_voucher(row) if row is not None else None

    def count_records(self) -> int:
        """Return total number of persisted decision audit records."""
        conn = self.wal_store.connect()
        try:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM hike_decision_records;").fetchone()
            return int(row["cnt"]) if row else 0
        finally:
            conn.close()

    def export_atomic_snapshot(self, output_path: str | Path, limit: int = 50) -> Path:
        """Export recent decision audit records to disk via atomic tempfile + os.replace."""
        recent = self.fetch_recent(limit=limit)
        payload = {
            "total_records": self.count_records(),
            "exported_count": len(recent),
            "decisions": [voucher.to_dict() for voucher in recent],
        }
        return atomic_write_json(output_path, payload)

    @staticmethod
    def _row_to_voucher(row: Any) -> HikeDecisionVoucher:
        return HikeDecisionVoucher(
            decision_id=str(row["decision_id"]),
            query_id=str(row["query_id"]),
            config_hash=str(row["config_hash"]),
            policy_version=str(row["policy_version"]),
            ood_rejected=bool(int(row["ood_rejected"])),
            selected_count=int(row["selected_count"]),
            eliminated_count=int(row["eliminated_count"]),
            selected_trails=tuple(json.loads(row["selected_trails_json"])),
            eliminated_trails=tuple(json.loads(row["eliminated_trails_json"])),
            quota_voucher=dict(json.loads(row["quota_voucher_json"])),
            created_at=str(row["created_at"]),
        )
