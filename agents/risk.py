"""
Risk Agent

Six-dimensional risk scoring: IP, regulatory burden, account safety signals,
market concentration, review integrity, demand durability. Composite verdict
of clear / caution / blocked. Hard blocks: Amazon-as-seller (Rule 4.3),
unapproved category (Rule 4). Patent reminder always included for PL
candidates (Rule 5.3).
"""
import math
from pathlib import Path
from typing import Optional

import sqlite_utils
import yaml

from core.db import (
    EnrichmentRecord, ProfitabilityRecord, RiskRecord,
    get_candidates_by_status, get_enrichment, get_profitability,
    update_candidate_status, upsert_risk,
)
from core.logger import get_logger, log_with_context
from core.rules_loader import RulesContext, verify_rules_integrity

logger = get_logger("risk")

_CONFIG_ROOT = Path(__file__).parent.parent / "config"

VERDICT_CLEAR = "clear"
VERDICT_CAUTION = "caution"
VERDICT_BLOCKED = "blocked"


def _score_ip_risk(enrichment: EnrichmentRecord) -> tuple[float, str]:
    """
    0.0 = no risk, 1.0 = maximum risk.

    ip_review_required → 0.8; no trademark data → 0.5 (unknown).
    """
    if enrichment.ip_review_required:
        return 0.8, "live_trademark_match"
    tm = enrichment.trademark_status or {}
    if not tm or tm.get("registries_pending"):
        return 0.5, "trademark_check_pending"
    return 0.1, "no_trademark_hits"


def _score_regulatory(enrichment: EnrichmentRecord, approved_cats: dict) -> tuple[float, str]:
    """Check category against approved list. Unapproved → blocked-level score."""
    cat = enrichment.category_path or ""
    enabled = {c.get("name", "") for c in (approved_cats.get("enabled") or [])}
    if enabled and not any(cat.startswith(e) for e in enabled if e):
        return 0.9, f"category_not_approved: {cat[:60]}"
    return 0.2, "category_permitted"


def _score_account_safety(enrichment: EnrichmentRecord) -> tuple[float, str]:
    """
    Amazon-as-seller is categorically prohibited (Rule 4.3) → hard block.
    """
    if enrichment.amazon_is_seller:
        return 1.0, "amazon_is_seller_blocked"
    fba = enrichment.fba_seller_count or 0
    fbm = enrichment.fbm_seller_count or 0
    if fba + fbm == 0:
        return 0.6, "no_seller_data"
    return 0.15, "no_amazon_seller_detected"


def _score_market_concentration(enrichment: EnrichmentRecord) -> tuple[float, str]:
    """High seller count + low BSR drops = concentrated, hard to enter."""
    fba = enrichment.fba_seller_count or 0
    drops = enrichment.sales_rank_drops_30d or 0
    bsr = enrichment.current_bsr or 99999

    if fba > 20:
        return 0.85, "highly_concentrated_market"
    if fba > 10:
        base = 0.55
    elif fba > 5:
        base = 0.35
    else:
        base = 0.15

    if drops < 5:
        base = min(1.0, base + 0.2)

    return round(base, 3), f"fba_sellers={fba} rank_drops_30d={drops}"


def _score_review_integrity(enrichment: EnrichmentRecord) -> tuple[float, str]:
    if enrichment.review_manipulation_risk:
        return 0.8, "manipulation_signal_detected"
    return 0.1, "no_manipulation_signals"


def _score_demand_durability(enrichment: EnrichmentRecord, profitability: Optional[ProfitabilityRecord]) -> tuple[float, str]:
    """Low BSR + steady BSR history → durable demand."""
    bsr = enrichment.current_bsr or 99999
    hist = enrichment.bsr_history_365d or []

    if bsr > 200_000:
        return 0.85, f"high_bsr={bsr}"
    if not hist or len(hist) < 10:
        return 0.5, "insufficient_bsr_history"

    variance = sum((x - (sum(hist) / len(hist))) ** 2 for x in hist) / len(hist)
    cv = math.sqrt(variance) / (sum(hist) / len(hist)) if hist else 1.0

    if cv > 0.5:
        return 0.6, f"volatile_bsr cv={cv:.2f}"
    if bsr < 5000:
        return 0.1, f"excellent_bsr={bsr}"
    if bsr < 30000:
        return 0.25, f"good_bsr={bsr}"
    return 0.4, f"moderate_bsr={bsr}"


def compute_risk(
    enrichment: EnrichmentRecord,
    profitability: Optional[ProfitabilityRecord],
    approved_cats: dict,
) -> RiskRecord:
    """
    Compute the six-dimensional risk record for one candidate.

    A score of 0.0 is no risk; 1.0 is maximum risk. The composite is a
    weighted mean. Any dimension ≥ 0.9 forces verdict to 'blocked'.

    Parameters:
        enrichment: Enriched product data.
        profitability: Optional profitability record (used for demand durability).
        approved_cats: Parsed contents of config/approved_categories.yaml.

    Returns:
        RiskRecord with all dimension scores and a final verdict.
    """
    from datetime import datetime, timezone

    ip_score, ip_reason = _score_ip_risk(enrichment)
    reg_score, reg_reason = _score_regulatory(enrichment, approved_cats)
    safety_score, safety_reason = _score_account_safety(enrichment)
    conc_score, conc_reason = _score_market_concentration(enrichment)
    review_score, review_reason = _score_review_integrity(enrichment)
    durability_score, durability_reason = _score_demand_durability(enrichment, profitability)

    weights = {
        "ip": 0.20, "regulatory": 0.15, "account_safety": 0.25,
        "market_concentration": 0.15, "review_integrity": 0.10, "demand_durability": 0.15,
    }
    composite = (
        ip_score * weights["ip"]
        + reg_score * weights["regulatory"]
        + safety_score * weights["account_safety"]
        + conc_score * weights["market_concentration"]
        + review_score * weights["review_integrity"]
        + durability_score * weights["demand_durability"]
    )

    if any(s >= 0.9 for s in [ip_score, reg_score, safety_score, conc_score, review_score]):
        verdict = VERDICT_BLOCKED
    elif composite > 0.55 or (enrichment.ip_review_required and ip_score >= 0.7) or enrichment.review_manipulation_risk:
        verdict = VERDICT_CAUTION
    else:
        verdict = VERDICT_CLEAR

    detail = {
        "ip": {"score": ip_score, "reason": ip_reason},
        "regulatory": {"score": reg_score, "reason": reg_reason},
        "account_safety": {"score": safety_score, "reason": safety_reason},
        "market_concentration": {"score": conc_score, "reason": conc_reason},
        "review_integrity": {"score": review_score, "reason": review_reason},
        "demand_durability": {"score": durability_score, "reason": durability_reason},
        "patent_check_reminder": (
            "Manual design and utility patent search required for any private-label candidate."
        ),
    }

    return RiskRecord(
        asin=enrichment.asin,
        ip_risk_score=round(ip_score, 4),
        regulatory_risk_score=round(reg_score, 4),
        account_safety_score=round(safety_score, 4),
        market_concentration_score=round(conc_score, 4),
        review_integrity_score=round(review_score, 4),
        demand_durability_score=round(durability_score, 4),
        composite_risk_score=round(composite, 4),
        verdict=verdict,
        risk_detail=detail,
        assessed_at=datetime.now(tz=timezone.utc).isoformat(),
    )


def run_risk(
    db: sqlite_utils.Database,
    rules_ctx: RulesContext,
    config_root: Path | None = None,
) -> dict:
    """
    Run risk assessment for all 'profiled' candidates.

    Blocked candidates are rejected; caution/clear are advanced to 'assessed'.

    Returns:
        Dict with keys: assessed, blocked, total.
    """
    verify_rules_integrity(rules_ctx)

    root = config_root or _CONFIG_ROOT
    approved_cats = (yaml.safe_load((root / "approved_categories.yaml").read_text()) or {}) \
        if (root / "approved_categories.yaml").exists() else {}

    candidates = get_candidates_by_status(db, "profiled")
    assessed = blocked = 0

    for candidate in candidates:
        asin = candidate.asin
        enrichment = get_enrichment(db, asin)
        profitability = get_profitability(db, asin)

        if not enrichment:
            log_with_context(logger, 30, "No enrichment — skipping risk", asin=asin)
            continue

        record = compute_risk(enrichment, profitability, approved_cats)
        upsert_risk(db, record)

        if record.verdict == VERDICT_BLOCKED:
            blocked += 1
            update_candidate_status(
                db, asin, "rejected",
                rejection_reason=f"risk_blocked: {record.composite_risk_score}",
            )
        else:
            assessed += 1
            update_candidate_status(db, asin, "assessed")

        log_with_context(
            logger, 20, "Risk assessed",
            asin=asin, verdict=record.verdict,
            composite=record.composite_risk_score,
        )

    summary = {"assessed": assessed, "blocked": blocked, "total": len(candidates)}
    log_with_context(logger, 20, "Risk run complete", **summary)
    return summary
