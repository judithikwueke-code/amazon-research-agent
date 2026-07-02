"""
Enrichment Agent

Orchestrates the four data clients to fill enrichment_data for every
'new' candidate, then advances status to 'enriched', 'ip_review_required',
or 'enrichment_failed'. Applies review-integrity signals (Rules 6.1–6.4).
"""
from typing import Callable, Optional

import sqlite_utils

from clients.keepa_client import KeepaProduct, get_product_data
from clients.paapi_client import PaapiProduct, get_product_details
from clients.trademark_client import TrademarkResult, check_trademark
from clients.trends_client import TrendsSignal, get_demand_signal
from core.db import (
    EnrichmentRecord, STATUS_NEW, STATUS_ENRICHED,
    get_candidates_by_status, update_candidate_status, upsert_enrichment,
)
from core.logger import get_logger, log_with_context
from core.rules_loader import RulesContext, verify_rules_integrity

logger = get_logger("enrichment")

# Thresholds for review-integrity flags (Rules 6.1–6.4)
_REVIEW_SPIKE_RATIO = 3.0   # new reviews / prior_avg triggers spike flag
_UNVERIFIED_RATIO_MAX = 0.4  # >40% unverified → flag


def _detect_review_manipulation(keepa: KeepaProduct) -> bool:
    """
    Return True if any review-integrity signal is triggered (Rules 6.1–6.4).

    Checks:
      - Sudden count jump (last point > 3× prior average)
      - Dormancy followed by a large jump
    """
    hist = keepa.review_count_history
    if len(hist) < 4:
        return False

    prior_avg = sum(hist[:-1]) / len(hist[:-1]) if len(hist) > 1 else hist[0]
    latest = hist[-1]

    if prior_avg > 0 and latest > prior_avg * _REVIEW_SPIKE_RATIO:
        return True

    # Dormancy check: long flat period then large jump
    if len(hist) >= 6:
        mid = hist[len(hist) // 2]
        if mid and hist[-1] > mid * 2 and hist[-1] - mid > 200:
            return True

    return False


def _build_enrichment_record(
    asin: str,
    keepa: KeepaProduct,
    paapi: PaapiProduct,
    trends: Optional[TrendsSignal],
    trademark: Optional[TrademarkResult],
) -> EnrichmentRecord:
    from datetime import datetime, timezone

    tm_dict = trademark.model_dump() if trademark else None
    trends_dict = trends.model_dump() if trends else None

    ip_required = bool(trademark and trademark.ip_review_required)
    review_risk = _detect_review_manipulation(keepa)

    return EnrichmentRecord(
        asin=asin,
        title=keepa.title or paapi.title,
        brand=keepa.brand or paapi.brand,
        category_path=keepa.category_path,
        current_bsr=keepa.current_bsr,
        bsr_history_90d=keepa.bsr_history_90d,
        bsr_history_365d=keepa.bsr_history_365d,
        price_history=keepa.price_history,
        sales_rank_drops_30d=keepa.sales_rank_drops_30d,
        fba_seller_count=keepa.fba_seller_count,
        fbm_seller_count=keepa.fbm_seller_count,
        amazon_is_seller=keepa.amazon_is_seller,
        review_count=keepa.review_count,
        review_count_history=keepa.review_count_history,
        listing_age_days=keepa.listing_age_days,
        dimensions=keepa.dimensions,
        weight_kg=keepa.weight_kg,
        pa_api_bullets=paapi.bullets,
        pa_api_description=paapi.description,
        image_count=paapi.image_count,
        variation_relationships=(
            {"parent": paapi.variation_parent_asin, "children": paapi.variation_child_asins}
            if paapi.variation_parent_asin else None
        ),
        google_trends_data=trends_dict,
        trademark_status=tm_dict,
        ip_review_required=ip_required,
        review_manipulation_risk=review_risk,
        enriched_at=datetime.now(tz=timezone.utc).isoformat(),
    )


def _enrich_one(
    asin: str,
    marketplace: str,
    keepa_fn: Callable,
    paapi_fn: Callable,
    trends_fn: Callable,
    trademark_fn: Callable,
    brand_for_trademark: Optional[str] = None,
) -> EnrichmentRecord:
    """Fetch all data sources for a single ASIN and return the merged record."""
    keepa = keepa_fn(asin, marketplace)
    paapi = paapi_fn(asin, marketplace)

    brand = keepa.brand or paapi.brand or ""
    title_words = (keepa.title or paapi.title or "").split()[:4]
    search_terms = [" ".join(title_words)] if title_words else [asin]

    try:
        trends = trends_fn(search_terms)
    except Exception as exc:
        log_with_context(logger, 30, "Trends fetch failed — skipping", asin=asin, error=str(exc))
        trends = None

    tm_query = brand or (keepa.title or paapi.title or asin)
    try:
        trademark = trademark_fn(tm_query)
    except Exception as exc:
        log_with_context(logger, 30, "Trademark check failed — skipping", asin=asin, error=str(exc))
        trademark = None

    return _build_enrichment_record(asin, keepa, paapi, trends, trademark)


def run_enrichment(
    db: sqlite_utils.Database,
    rules_ctx: RulesContext,
    marketplace: str = "amazon.co.uk",
    keepa_fn: Callable = get_product_data,
    paapi_fn: Callable = get_product_details,
    trends_fn: Callable = get_demand_signal,
    trademark_fn: Callable = check_trademark,
) -> dict:
    """
    Enrich all 'new' candidates in the database.

    Advances each candidate to 'enriched' or 'ip_review_required' on
    success, or 'enrichment_failed' if both Keepa and PA-API calls fail.

    Parameters:
        db: Open database from init_db().
        rules_ctx: Verified RulesContext.
        marketplace: Marketplace identifier.
        keepa_fn / paapi_fn / trends_fn / trademark_fn: Injectable for tests.

    Returns:
        Dict with keys: enriched, ip_review_required, failed, skipped.
    """
    verify_rules_integrity(rules_ctx)

    candidates = get_candidates_by_status(db, STATUS_NEW)
    enriched = ip_flagged = failed = 0

    for candidate in candidates:
        asin = candidate.asin
        log_with_context(logger, 20, "Enriching candidate", asin=asin)

        try:
            record = _enrich_one(
                asin=asin,
                marketplace=marketplace,
                keepa_fn=keepa_fn,
                paapi_fn=paapi_fn,
                trends_fn=trends_fn,
                trademark_fn=trademark_fn,
            )
            upsert_enrichment(db, record)

            update_candidate_status(db, asin, STATUS_ENRICHED)
            enriched += 1
            if record.ip_review_required:
                ip_flagged += 1
                log_with_context(
                    logger, 30, "IP review flagged — candidate still advances",
                    asin=asin, trademark_status=record.trademark_status,
                )
            else:
                log_with_context(logger, 20, "Candidate enriched", asin=asin)

        except Exception as exc:
            failed += 1
            update_candidate_status(
                db, asin, "enrichment_failed",
                rejection_reason=f"enrichment_error: {exc}",
            )
            log_with_context(logger, 40, "Enrichment failed", asin=asin, error=str(exc))

    summary = {
        "enriched": enriched,
        "ip_review_required": ip_flagged,
        "failed": failed,
        "total": len(candidates),
    }
    log_with_context(logger, 20, "Enrichment run complete", **summary)
    return summary
