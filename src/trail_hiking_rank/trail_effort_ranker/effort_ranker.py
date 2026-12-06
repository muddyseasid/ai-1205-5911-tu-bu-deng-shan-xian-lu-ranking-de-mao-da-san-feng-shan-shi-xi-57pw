"""Dual-path effort matching, IPS exposure debiasing, max-shift Softmax, and OOD filtering."""

from __future__ import annotations

import math
from typing import Sequence

from trail_hiking_rank.route_signal_extractor.contracts import TrailCandidateSignal
from trail_hiking_rank.trail_effort_ranker.contracts import (
    EffortRankingBatch,
    EffortScoredRoute,
    HikerQueryContext,
)


_OUTDOOR_KEYWORDS: tuple[str, ...] = (
    "徒步",
    "登山",
    "爬山",
    "山",
    "环线",
    "穿越",
    "拉练",
    "重装",
    "轻装",
    "露营",
    "草甸",
    "峡谷",
    "林道",
    "古道",
    "丹霞",
    "海岸线",
    "雪山",
    "山脊",
    "垭口",
    "溯溪",
    "栈道",
    "海崖",
    "竹林",
    "hike",
    "hiking",
    "trail",
    "trek",
    "canyon",
    "meadow",
    "ridge",
    "alpine",
    "summit",
    "danxia",
    "coastline",
    "forest",
)

_NON_OUTDOOR_KEYWORDS: tuple[str, ...] = (
    "奶茶",
    "电影院",
    "imax",
    "商圈",
    "密室",
    "ktv",
    "地铁",
    "外卖",
    "逛街",
    "商场",
    "美甲",
    "火锅",
    "网吧",
    "mall",
    "cinema",
    "subway",
    "shopping",
    "restaurant",
    "coffee",
    "arcade",
)

_FITNESS_IDEAL_EFFORT: dict[str, float] = {
    "beginner": 16.0,
    "intermediate": 26.0,
    "advanced": 42.0,
}


def detect_ood_query(query: HikerQueryContext) -> tuple[bool, str]:
    """Reject out-of-domain non-outdoor queries instead of returning misleading trails."""
    text = query.query_text.strip().lower()
    if not text:
        return True, "empty_query_text"

    outdoor_hits = sum(1 for kw in _OUTDOOR_KEYWORDS if kw in text)
    non_outdoor_hits = sum(1 for kw in _NON_OUTDOOR_KEYWORDS if kw in text)
    alpha_num = sum(1 for ch in text if ch.isalnum())

    if alpha_num == 0:
        return True, "non_informative_punctuation_query"

    if non_outdoor_hits > 0 and outdoor_hits == 0:
        return True, f"non_outdoor_intent_detected(hits={non_outdoor_hits})"

    if outdoor_hits == 0 and len(text) >= 3:
        if non_outdoor_hits > 0:
            return True, "mixed_non_outdoor_low_relevance"
        return True, "no_outdoor_hiking_domain_signal"

    return False, ""


def compute_ips_weight(
    propensity_score: float,
    min_propensity: float = 0.08,
    max_ips_clip: float = 8.0,
) -> float:
    """Compute clipped Inverse Propensity Scoring weight guarding tiny/invalid propensities."""
    if not math.isfinite(propensity_score):
        safe_propensity = min_propensity
    else:
        safe_propensity = max(min_propensity, min(1.0, float(propensity_score)))
    raw_ips = 1.0 / safe_propensity
    return round(min(max_ips_clip, raw_ips), 4)


def stable_temperature_softmax(
    logits: Sequence[float],
    temperature: float = 0.65,
    min_temperature: float = 0.05,
) -> list[float]:
    """Numerically stable max-shift Softmax with guarded temperature calibration."""
    if not logits:
        return []
    safe_temp = max(min_temperature, float(temperature)) if math.isfinite(temperature) else 1.0
    finite_logits = [float(x) if math.isfinite(x) else -1e9 for x in logits]
    max_logit = max(finite_logits)
    exps = [math.exp(max(-700.0, min(0.0, (val - max_logit) / safe_temp))) for val in finite_logits]
    denom = sum(exps)
    if denom <= 0.0 or not math.isfinite(denom):
        uniform = 1.0 / len(finite_logits)
        return [uniform for _ in finite_logits]
    return [val / denom for val in exps]


def renormalize_probability_shares(probabilities: Sequence[float]) -> list[float]:
    """Renormalize a probability vector over a retained (e.g. open-route) subset.

    Closed/removed routes are dropped from the vector first; the remaining shares
    are rescaled to sum to 1 so removed items no longer occupy probability mass.
    Non-finite or non-positive inputs degrade to a uniform distribution.
    """
    values = [float(p) for p in probabilities]
    if not values:
        return []
    total = sum(p for p in values if math.isfinite(p) and p > 0.0)
    if total <= 0.0 or not math.isfinite(total):
        uniform = 1.0 / len(values)
        return [uniform for _ in values]
    return [max(0.0, p) / total if math.isfinite(p) else 0.0 for p in values]


def compute_effort_match_score(signal: TrailCandidateSignal, query: HikerQueryContext) -> float:
    """Compute hiker physical match score from distance delta, climb delta, and fitness tier."""
    target_dist = max(1.0, float(query.target_distance_km))
    target_climb = max(50.0, float(query.target_climb_m))
    dist_gap = abs(signal.distance_km - target_dist) / target_dist
    climb_gap = abs(signal.cumulative_climb_m - target_climb) / target_climb

    ideal_effort = _FITNESS_IDEAL_EFFORT.get(query.fitness_level.lower(), 26.0)
    effort_gap = abs(signal.effort_index - ideal_effort) / max(10.0, ideal_effort)

    dist_sim = math.exp(-1.1 * dist_gap)
    climb_sim = math.exp(-0.9 * climb_gap)
    tier_sim = math.exp(-0.8 * effort_gap)

    text_lower = query.query_text.lower()
    tag_bonus = 0.0
    for tag in signal.tags:
        if tag.lower() in text_lower:
            tag_bonus += 0.04
    tag_bonus = min(0.12, tag_bonus)

    score = (0.40 * dist_sim) + (0.35 * climb_sim) + (0.25 * tier_sim) + tag_bonus
    return round(min(1.0, max(0.0, score)), 4)


def rank_trail_efforts(
    candidates: Sequence[TrailCandidateSignal],
    query: HikerQueryContext,
    completion_weight: float = 0.52,
    effort_match_weight: float = 0.48,
    temperature: float = 0.65,
    min_temperature: float = 0.05,
    min_propensity: float = 0.08,
    max_ips_clip: float = 8.0,
) -> EffortRankingBatch:
    """Execute OOD guard, dual-path IPS-debiased scoring, and temperature-calibrated Softmax."""
    rejected, reason = detect_ood_query(query)
    if rejected:
        return EffortRankingBatch(
            query_id=query.query_id,
            ood_rejected=True,
            rejection_reason=reason,
            temperature=max(min_temperature, temperature),
            scored_routes=(),
        )

    if not candidates:
        return EffortRankingBatch(
            query_id=query.query_id,
            ood_rejected=False,
            rejection_reason="",
            temperature=max(min_temperature, temperature),
            scored_routes=(),
        )

    preliminary: list[tuple[TrailCandidateSignal, float, float, float, float, float]] = []
    raw_logits: list[float] = []
    for sig in candidates:
        ips_w = compute_ips_weight(sig.propensity_score, min_propensity=min_propensity, max_ips_clip=max_ips_clip)
        debiased_comp = min(1.8, sig.completion_rate * (1.0 + 0.18 * math.log1p(ips_w)))
        effort_score = compute_effort_match_score(sig, query)
        comp_logit = round(debiased_comp, 4)
        logit = (completion_weight * comp_logit) + (effort_match_weight * effort_score)
        preliminary.append((sig, comp_logit, effort_score, ips_w, round(debiased_comp, 4), round(logit, 4)))
        raw_logits.append(logit)

    probs = stable_temperature_softmax(raw_logits, temperature=temperature, min_temperature=min_temperature)
    scored: list[EffortScoredRoute] = []
    for (sig, comp_logit, effort_score, ips_w, debiased_comp, logit), prob in zip(preliminary, probs):
        scored.append(
            EffortScoredRoute(
                signal=sig,
                completion_logit=comp_logit,
                effort_match_score=effort_score,
                ips_weight=ips_w,
                debiased_completion=debiased_comp,
                raw_logit=logit,
                calibrated_prob=round(prob, 6),
            )
        )

    scored.sort(key=lambda item: (-item.calibrated_prob, -item.raw_logit, item.signal.trail_id))
    return EffortRankingBatch(
        query_id=query.query_id,
        ood_rejected=False,
        rejection_reason="",
        temperature=max(min_temperature, temperature),
        scored_routes=tuple(scored),
    )
