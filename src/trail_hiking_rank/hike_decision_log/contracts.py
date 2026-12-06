"""Typed contracts for trail ranking audit vouchers and elimination records."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class HikeDecisionVoucher:
    """Immutable audit voucher capturing final packed trails, closures, and quota proof."""

    decision_id: str
    query_id: str
    config_hash: str
    policy_version: str
    ood_rejected: bool
    selected_count: int
    eliminated_count: int
    selected_trails: tuple[dict[str, Any], ...]
    eliminated_trails: tuple[dict[str, Any], ...]
    quota_voucher: dict[str, Any]
    created_at: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize audit voucher into a JSON-safe dictionary."""
        return {
            "decision_id": self.decision_id,
            "query_id": self.query_id,
            "config_hash": self.config_hash,
            "policy_version": self.policy_version,
            "ood_rejected": self.ood_rejected,
            "selected_count": self.selected_count,
            "eliminated_count": self.eliminated_count,
            "selected_trails": [dict(item) for item in self.selected_trails],
            "eliminated_trails": [dict(item) for item in self.eliminated_trails],
            "quota_voucher": dict(self.quota_voucher),
            "created_at": self.created_at,
        }

    def has_quota_proof(self) -> bool:
        """Verify the attached quota voucher confirms slot conservation."""
        if self.ood_rejected:
            return True
        return bool(self.quota_voucher.get("conservation_verified", False))
