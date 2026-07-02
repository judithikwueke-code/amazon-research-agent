"""
Strategy Agent

Classifies each assessed candidate as wholesale / bundle / private_label /
none and assigns a capital range. Decision tree: wholesale first, then bundle,
then private label. Threshold 0.55 — candidates scoring below are classified
'none'. All scoring weights come from config/strategy_preferences.yaml.
The operator makes the final go/no-go decision (Rule 9.1).
"""
from pathlib import Path
from typing import Optional

import sqlite_utils
import yaml

from core.db import (
    EnrichmentRecord, ProfitabilityRecord, RiskRecord, StrategyRecord,
    get_candidates_by_status, get_enrichment, get_profitability, get_risk,
    update_candidate_status, upsert_strategy,
)
from core.logger import get_logger, log_with_context
from core.rules_loader import RulesContext, verify_rules_integrity

logger = get_logger("strategy")

_CONFIG_ROOT = Path(__file__).parent.parent / "config"
_STRATEGY_THRESHOLD = 0.55

STRATEGY_WHOLESALE = "wholesale"
STRATEGY_BUNDLE = "bundle"
STRATEGY_PRIVATE_LABEL = "private_label"
STRATEGY_NONE = "none"


def _wholesale_score(
    enrichment: EnrichmentRecord,
    profitability: ProfitabilityRecord,
    risk: RiskRecord,
    prefs: dict,
) -> float:
    """
    Score wholesale viability.

    Wholesale is viable when: brand is identifiable, IP risk is not extreme,
    market is not Amazon-dominated, and margin meets threshold.
    """
    w = prefs.get("scoring_weights", {})
    w_margin = w.get("net_margin", 0.35)
    w_demand = w.get("demand_depth", 0.25)
    w_comp = w.get("competitive_risk", 0.25)
    w_ip = w.get("ip_risk", 0.15)

    if enrichment.amazon_is_seller:
        return 0.0

    # When price is unknown the margin figure is a placeholder — use a neutral
    # score (0.5) so BSR, competition, and IP signals still drive ranking.
    if profitability.price_unknown:
        margin_score = 0.5
    else:
        margin_score = min(1.0, (profitability.net_margin_midpoint or 0) / 0.35)
    demand_score = 1.0 - min(1.0, (risk.demand_durability_score or 0.5))
    comp_score = 1.0 - min(1.0, (risk.market_concentration_score or 0.5))

    ip_raw = risk.ip_risk_score or 0
    if ip_raw >= 0.8:
        ip_score = 0.2  # trademark hit — possible with authorisation, not great
    else:
        ip_score = 1.0 - ip_raw

    return (
        margin_score * w_margin
        + demand_score * w_demand
        + comp_score * w_comp
        + ip_score * w_ip
    )


def _bundle_score(
    enrichment: EnrichmentRecord,
    profitability: ProfitabilityRecord,
    risk: RiskRecord,
    prefs: dict,
) -> float:
    """Bundle score: similar to wholesale but rewards high image count and variation."""
    base = _wholesale_score(enrichment, profitability, risk, prefs)
    bonus = 0.05 if (enrichment.image_count or 0) >= 5 else 0.0
    bonus += 0.05 if enrichment.variation_relationships else 0.0
    return min(1.0, base + bonus)


def _private_label_score(
    enrichment: EnrichmentRecord,
    profitability: ProfitabilityRecord,
    risk: RiskRecord,
    prefs: dict,
) -> float:
    """
    Private label requires clean IP (Rule 5.1), no Amazon seller, and good margin.
    Any trademark hit → disqualified here (operator must resolve first).
    """
    if enrichment.ip_review_required:
        return 0.0
    if enrichment.amazon_is_seller:
        return 0.0
    if (risk.ip_risk_score or 0) >= 0.5:
        return 0.0

    return _wholesale_score(enrichment, profitability, risk, prefs) * 1.05


def _capital_range(strategy: str, sale_price: float, prefs: dict) -> tuple[float, float]:
    ranges = prefs.get("capital_ranges", {}).get(strategy, {})
    units_low = ranges.get("units_low", 50)
    units_high = ranges.get("units_high", 200)
    return (round(sale_price * units_low * 0.35, 0),
            round(sale_price * units_high * 0.35, 0))


def _load_prefs(config_root: Path) -> dict:
    path = config_root / "strategy_preferences.yaml"
    if not path.exists():
        return {}
    return yaml.safe_load(path.read_text()) or {}


def classify_strategy(
    enrichment: EnrichmentRecord,
    profitability: ProfitabilityRecord,
    risk: RiskRecord,
    prefs: dict,
) -> StrategyRecord:
    """
    Classify one candidate into a strategy.

    Decision tree: wholesale → bundle → private_label → none.
    The highest-scoring eligible strategy above threshold wins.
    This produces a recommendation only — the operator decides (Rule 9.1).

    Parameters:
        enrichment: Enriched product data.
        profitability: Fee-breakdown profitability data.
        risk: Six-dimensional risk record.
        prefs: Parsed strategy_preferences.yaml.

    Returns:
        StrategyRecord with strategy, score, capital range, and rationale.
    """
    from datetime import datetime, timezone

    if risk.verdict == "blocked":
        return StrategyRecord(
            asin=enrichment.asin,
            strategy=STRATEGY_NONE,
            strategy_score=0.0,
            rationale="risk_verdict_blocked",
            decided_at=datetime.now(tz=timezone.utc).isoformat(),
        )

    scores = {
        STRATEGY_WHOLESALE: _wholesale_score(enrichment, profitability, risk, prefs),
        STRATEGY_BUNDLE: _bundle_score(enrichment, profitability, risk, prefs),
        STRATEGY_PRIVATE_LABEL: _private_label_score(enrichment, profitability, risk, prefs),
    }

    enabled = set(prefs.get("enabled_strategies", list(scores.keys())))
    best_strategy = STRATEGY_NONE
    best_score = 0.0

    for strategy in [STRATEGY_WHOLESALE, STRATEGY_BUNDLE, STRATEGY_PRIVATE_LABEL]:
        if strategy not in enabled:
            continue
        if scores[strategy] >= _STRATEGY_THRESHOLD and scores[strategy] > best_score:
            best_strategy = strategy
            best_score = scores[strategy]

    sale_price = profitability.sale_price or 0
    cap_low, cap_high = _capital_range(best_strategy, sale_price, prefs) if best_strategy != STRATEGY_NONE else (0, 0)

    rationale_parts = [f"{s}={v:.2f}" for s, v in scores.items()]
    rationale = f"scores: {', '.join(rationale_parts)}; selected={best_strategy}"

    return StrategyRecord(
        asin=enrichment.asin,
        strategy=best_strategy,
        strategy_score=round(best_score, 4),
        capital_range_low=cap_low,
        capital_range_high=cap_high,
        rationale=rationale,
        decided_at=datetime.now(tz=timezone.utc).isoformat(),
    )


def run_strategy(
    db: sqlite_utils.Database,
    rules_ctx: RulesContext,
    config_root: Path | None = None,
) -> dict:
    """
    Run strategy classification for all 'assessed' candidates.

    Candidates with strategy='none' are deprioritised (not deleted).
    Advances status to 'decided'.

    Returns:
        Dict with keys: decided, no_strategy, total.
    """
    verify_rules_integrity(rules_ctx)
    root = config_root or _CONFIG_ROOT
    prefs = _load_prefs(root)

    candidates = get_candidates_by_status(db, "assessed")
    decided = no_strat = 0

    for candidate in candidates:
        asin = candidate.asin
        enrichment = get_enrichment(db, asin)
        profitability = get_profitability(db, asin)
        risk = get_risk(db, asin)

        if not all([enrichment, profitability, risk]):
            log_with_context(logger, 30, "Missing data — skipping strategy", asin=asin)
            continue

        record = classify_strategy(enrichment, profitability, risk, prefs)
        upsert_strategy(db, record)
        update_candidate_status(db, asin, "decided")
        decided += 1
        if record.strategy == STRATEGY_NONE:
            no_strat += 1

        log_with_context(
            logger, 20, "Strategy decided",
            asin=asin, strategy=record.strategy, score=record.strategy_score,
        )

    summary = {"decided": decided, "no_strategy": no_strat, "total": len(candidates)}
    log_with_context(logger, 20, "Strategy run complete", **summary)
    return summary
