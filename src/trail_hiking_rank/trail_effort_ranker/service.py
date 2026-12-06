"""Service facade for dual-path trail effort ranking, IPS debiasing, and OOD detection."""

from __future__ import annotations

from typing import Sequence

from trail_hiking_rank.core import load_json_config
from trail_hiking_rank.route_signal_extractor.contracts import TrailCandidateSignal
from trail_hiking_rank.trail_effort_ranker.contracts import (
    EffortRankingBatch,
    HikerQueryContext,
)
from trail_hiking_rank.trail_effort_ranker.effort_ranker import (
    compute_ips_weight,
    detect_ood_query,
    rank_trail_efforts,
    renormalize_probability_shares,
    stable_temperature_softmax,
)


class TrailEffortRankerService:
    """Computes calibrated hiking trail probabilities with IPS debiasing and OOD protection."""

    def __init__(self) -> None:
        defaults = load_json_config("configs/trail_defaults.json").get("ranker", {})
        self.completion_weight = float(defaults.get("completion_weight", 0.52))
        self.effort_match_weight = float(defaults.get("effort_match_weight", 0.48))
        self.softmax_temperature = float(defaults.get("softmax_temperature", 0.65))
        self.min_temperature = float(defaults.get("min_temperature", 0.05))
        self.min_propensity = float(defaults.get("min_propensity", 0.08))
        self.max_ips_clip = float(defaults.get("max_ips_clip", 8.0))

    def score_candidates(
        self,
        candidates: Sequence[TrailCandidateSignal],
        query: HikerQueryContext,
        temperature_override: float | None = None,
    ) -> EffortRankingBatch:
        """Rank trail candidates for a hiker query with OOD guard and temperature Softmax."""
        temp = self.softmax_temperature if temperature_override is None else float(temperature_override)
        return rank_trail_efforts(
            candidates=candidates,
            query=query,
            completion_weight=self.completion_weight,
            effort_match_weight=self.effort_match_weight,
            temperature=temp,
            min_temperature=self.min_temperature,
            min_propensity=self.min_propensity,
            max_ips_clip=self.max_ips_clip,
        )

    def check_ood_intent(self, query: HikerQueryContext) -> tuple[bool, str]:
        """Inspect whether an incoming query falls outside the outdoor hiking domain."""
        return detect_ood_query(query)

    def calibrate_probabilities(self, logits: Sequence[float], temperature: float | None = None) -> list[float]:
        """Apply numerically stable max-shift Softmax to arbitrary score logits."""
        temp = self.softmax_temperature if temperature is None else float(temperature)
        return stable_temperature_softmax(logits, temperature=temp, min_temperature=self.min_temperature)

    def renormalize_probability_shares(self, probabilities: Sequence[float]) -> list[float]:
        """Rescale retained open-route probabilities so the removed mass is redistributed."""
        return renormalize_probability_shares(probabilities)

    def compute_position_ips(self, propensity_score: float) -> float:
        """Compute bounded IPS debiasing weight for a logged exposure propensity."""
        return compute_ips_weight(
            propensity_score=propensity_score,
            min_propensity=self.min_propensity,
            max_ips_clip=self.max_ips_clip,
        )
