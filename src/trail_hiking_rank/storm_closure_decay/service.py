"""Service layer for storm closure arbitration and config_hash cache synchronization."""

from __future__ import annotations

from typing import Any, Sequence

from trail_hiking_rank.core import load_json_config
from trail_hiking_rank.storm_closure_decay.closure_decay import (
    DEFAULT_RULE_PRIORITIES,
    arbitrate_winning_alert,
    evaluate_closures_and_decay,
    normalize_closure_alerts,
)
from trail_hiking_rank.storm_closure_decay.contracts import (
    ClosureEvaluationBatch,
    StormClosureAlert,
)
from trail_hiking_rank.trail_effort_ranker.contracts import EffortScoredRoute
from trail_hiking_rank.trail_rank_config_db.contracts import PolicyConfigSnapshot


class StormClosureDecayService:
    """Applies storm closure exclusions and time decay synchronized with policy config_hash."""

    def __init__(self, initial_snapshot: PolicyConfigSnapshot | None = None) -> None:
        defaults = load_json_config("configs/trail_defaults.json").get("closure", {})
        self.half_life_hours = float(defaults.get("half_life_hours", 12.0))
        self.soft_decay_floor = float(defaults.get("soft_decay_floor", 0.2))
        self.hard_cutoff_rainfall_mm = float(defaults.get("hard_cutoff_rainfall_mm", 65.0))

        self._active_config_hash = "default-bootstrap"
        self._policy_version = "v0-bootstrap"
        self._rule_priorities = dict(DEFAULT_RULE_PRIORITIES)
        self._active_closures: tuple[dict[str, Any], ...] = ()
        self._normalized_cache: dict[str, tuple[list[StormClosureAlert], int]] = {}
        self._invalidation_count = 0
        if initial_snapshot is not None:
            self.on_config_update(initial_snapshot)

    @property
    def subscriber_name(self) -> str:
        """Stable subscriber name registered in TrailConfigService."""
        return "storm_closure_decay"

    @property
    def active_config_hash(self) -> str:
        """Return currently bound policy config_hash."""
        return self._active_config_hash

    @property
    def invalidation_count(self) -> int:
        """Return number of closure cache invalidations driven by config_hash changes."""
        return self._invalidation_count

    def on_config_update(self, snapshot: PolicyConfigSnapshot) -> None:
        """Invalidate cached closure alert tables whenever config_hash updates."""
        if snapshot.config_hash != self._active_config_hash:
            self._normalized_cache.clear()
            self._invalidation_count += 1
        self._active_config_hash = snapshot.config_hash
        self._policy_version = snapshot.policy_version
        self._rule_priorities = dict(snapshot.rule_priorities or DEFAULT_RULE_PRIORITIES)
        self._active_closures = snapshot.active_closures

    def get_normalized_alerts(self, reference_time: str) -> tuple[list[StormClosureAlert], int]:
        """Return normalized active alerts for a reference timestamp, cached by config_hash."""
        cache_key = f"{self._active_config_hash}:{reference_time}"
        cached = self._normalized_cache.get(cache_key)
        if cached is not None:
            return cached
        parsed = normalize_closure_alerts(
            raw_alerts=self._active_closures,
            rule_priorities=self._rule_priorities,
            reference_time=reference_time,
        )
        self._normalized_cache[cache_key] = parsed
        return parsed

    def inspect_trail_alert(self, trail_id: str, region: str, reference_time: str) -> StormClosureAlert | None:
        """Return the highest-priority active storm alert affecting a specific trail."""
        alerts, _ = self.get_normalized_alerts(reference_time)
        return arbitrate_winning_alert(trail_id, region, alerts)

    def evaluate_routes(
        self,
        scored_routes: Sequence[EffortScoredRoute],
        reference_time: str = "2026-12-05T12:00:00Z",
        extra_alerts: Sequence[dict[str, Any]] | None = None,
    ) -> ClosureEvaluationBatch:
        """Filter hard-closed trails and apply time decay to soft-warned candidates."""
        combined_alerts: list[Any] = [dict(a) for a in self._active_closures]
        if extra_alerts:
            combined_alerts.extend(dict(a) if isinstance(a, dict) else a for a in extra_alerts)
        return evaluate_closures_and_decay(
            scored_routes=scored_routes,
            raw_alerts=combined_alerts,
            rule_priorities=self._rule_priorities,
            reference_time=reference_time,
            config_hash=self._active_config_hash,
            policy_version=self._policy_version,
            half_life_hours=self.half_life_hours,
            soft_decay_floor=self.soft_decay_floor,
            hard_cutoff_rainfall_mm=self.hard_cutoff_rainfall_mm,
        )
