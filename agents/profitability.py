"""
Profitability Agent

Full fee breakdown per Rule 7.2: referral fee, FBA fulfilment, storage,
inbound shipping, returns buffer, PPC buffer, VAT. Dual COGS estimates
(low/high) from config or operator input. Gross margin is never presented
as net margin (Rule 7.4). Writes to the profitability table and advances
candidate status to 'profiled'.
"""
import math
from pathlib import Path
from typing import Optional

import sqlite_utils
import yaml

from core.db import (
    EnrichmentRecord, ProfitabilityRecord, STATUS_ENRICHED,
    get_candidates_by_status, get_enrichment,
    update_candidate_status, upsert_profitability,
)
from core.logger import get_logger, log_with_context
from core.rules_loader import RulesContext, verify_rules_integrity

logger = get_logger("profitability")

_CONFIG_ROOT = Path(__file__).parent.parent / "config"


# ---------------------------------------------------------------------------
# FBA size tier classification (amazon.co.uk as of 2024)
# ---------------------------------------------------------------------------

def _classify_size_tier(weight_kg: float, dims: Optional[dict]) -> str:
    """
    Return the FBA size tier name for the given weight and dimensions.

    Uses Amazon UK's published size tiers. When dimensions are absent,
    classification falls back to weight only.
    """
    if dims:
        max_side = max(
            dims.get("length_mm", 0),
            dims.get("width_mm", 0),
            dims.get("height_mm", 0),
        )
        mid_side = sorted([
            dims.get("length_mm", 0),
            dims.get("width_mm", 0),
            dims.get("height_mm", 0),
        ])[1]

        if max_side <= 330 and mid_side <= 250 and weight_kg <= 0.4:
            return "small_parcel"
        if max_side <= 600 and weight_kg <= 2.0:
            return "standard_parcel"
        if max_side <= 1200 and weight_kg <= 23.0:
            return "large_parcel"
        return "oversize"

    if weight_kg <= 0.4:
        return "small_parcel"
    if weight_kg <= 2.0:
        return "standard_parcel"
    if weight_kg <= 23.0:
        return "large_parcel"
    return "oversize"


def _load_config(filename: str, config_root: Path) -> dict:
    path = config_root / filename
    if not path.exists():
        return {}
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def _referral_fee(sale_price: float, referral_pct: float, min_fee: float) -> float:
    return max(sale_price * referral_pct, min_fee)


def _fba_fee(size_tier: str, weight_kg: float, fee_schedule: dict) -> float:
    tiers = fee_schedule.get("fulfilment_fees", {})
    tier_data = tiers.get(size_tier, tiers.get("standard_parcel", {}))
    base = tier_data.get("base_fee", 2.0)
    per_kg = tier_data.get("per_kg_over_first", 0.0)
    threshold = tier_data.get("first_kg_threshold", 0.5)
    extra = max(0.0, weight_kg - threshold) * per_kg
    return round(base + extra, 4)


def _storage_fee(dims: Optional[dict], monthly_rate_per_cbm: float) -> float:
    if not dims:
        return 0.0
    vol_m3 = (
        dims.get("length_mm", 0)
        * dims.get("width_mm", 0)
        * dims.get("height_mm", 0)
    ) / 1e9
    return round(vol_m3 * monthly_rate_per_cbm, 4)


def _calculate_margin(
    sale_price: float,
    cogs: float,
    referral: float,
    fba: float,
    storage: float,
    shipping: float,
    returns_buffer_pct: float,
    ppc_buffer_pct: float,
    vat_pct: float,
) -> tuple[float, dict]:
    """Return (net_margin, fee_breakdown_dict)."""
    returns_buf = sale_price * returns_buffer_pct
    ppc_buf = sale_price * ppc_buffer_pct
    vat = sale_price * vat_pct

    total_costs = cogs + referral + fba + storage + shipping + returns_buf + ppc_buf + vat
    net_profit = sale_price - total_costs
    net_margin = net_profit / sale_price if sale_price else 0.0

    breakdown = {
        "sale_price": sale_price,
        "cogs": cogs,
        "referral_fee": referral,
        "fba_fulfilment_fee": fba,
        "storage_fee_monthly": storage,
        "inbound_shipping": shipping,
        "returns_buffer": returns_buf,
        "ppc_buffer": ppc_buf,
        "vat": vat,
        "total_costs": total_costs,
        "net_profit": net_profit,
        "net_margin": net_margin,
    }
    return net_margin, breakdown


def compute_profitability(
    enrichment: EnrichmentRecord,
    fee_schedule: dict,
    cogs_config: dict,
    thresholds: dict,
    cogs_low_override: Optional[float] = None,
    cogs_high_override: Optional[float] = None,
) -> ProfitabilityRecord:
    """
    Compute the full profitability record for one candidate.

    Parameters:
        enrichment: The enriched product data.
        fee_schedule: Contents of config/fba_fees.yaml.
        cogs_config: Contents of config/cogs_heuristics.yaml.
        thresholds: Contents of config/thresholds.yaml.
        cogs_low_override: Operator-supplied COGS; bypasses heuristics if set.
        cogs_high_override: Operator-supplied COGS (high estimate).

    Returns:
        ProfitabilityRecord with all fields populated.
    """
    from datetime import datetime, timezone

    asin = enrichment.asin
    weight = enrichment.weight_kg or 0.5
    dims = enrichment.dimensions
    category = enrichment.category_path or ""

    # Derive sale price from price_history median (pence → pounds)
    price_hist = enrichment.price_history or []
    valid_prices = [p / 100.0 for p in price_hist if p and p > 0]
    if valid_prices:
        sale_price = sorted(valid_prices)[len(valid_prices) // 2]
        price_unknown = False
    else:
        sale_price = 0.0
        price_unknown = True

    if sale_price <= 0:
        log_with_context(logger, 30, "No valid sale price — using placeholder", asin=asin)
        sale_price = 20.0

    size_tier = _classify_size_tier(weight, dims)

    # --- Fee components ---
    cat_fees = fee_schedule.get("category_overrides", {}).get(category, {})
    ref_pct = cat_fees.get("referral_fee_pct") or fee_schedule.get("default_referral_fee_pct", 0.15)
    min_ref = cat_fees.get("min_referral_fee") or fee_schedule.get("default_min_referral_fee", 0.30)
    referral = _referral_fee(sale_price, ref_pct, min_ref)

    fba = _fba_fee(size_tier, weight, fee_schedule)

    storage_rate = fee_schedule.get("storage_fee_per_cbm_monthly", 20.0)
    storage = _storage_fee(dims, storage_rate)

    shipping = weight * fee_schedule.get("inbound_shipping_per_kg", 1.50)

    returns_pct = thresholds.get("returns_buffer_default", 0.05)
    ppc_pct = thresholds.get("ppc_buffer_default", 0.15)

    vat_pct = fee_schedule.get("vat_rate", 0.20)

    # --- COGS ---
    cogs_estimated = cogs_low_override is None
    default_cogs_pct = (
        cogs_config.get("category_overrides", {})
        .get(category, {})
        .get("cogs_as_pct_of_sale_price")
        or cogs_config.get("default", {}).get("cogs_as_pct_of_sale_price", 0.32)
    )
    cogs_low = cogs_low_override if cogs_low_override is not None else sale_price * (default_cogs_pct * 0.85)
    cogs_high = cogs_high_override if cogs_high_override is not None else sale_price * (default_cogs_pct * 1.15)

    margin_low, breakdown_low = _calculate_margin(
        sale_price, cogs_high, referral, fba, storage, shipping, returns_pct, ppc_pct, vat_pct
    )
    margin_high, breakdown_high = _calculate_margin(
        sale_price, cogs_low, referral, fba, storage, shipping, returns_pct, ppc_pct, vat_pct
    )
    margin_mid = (margin_low + margin_high) / 2

    threshold = thresholds.get("margin_threshold", 0.20)
    # Don't fail on margin when price is unknown — a placeholder price produces
    # a meaningless margin. Pass through and let risk/strategy filter instead.
    below = False if price_unknown else margin_mid < threshold

    # Demand-weighted monthly profit (BSR-based estimate)
    bsr = enrichment.current_bsr or 0
    est_units = max(1, int(3000 / math.log1p(bsr))) if bsr > 0 else 0
    demand_weighted = est_units * sale_price * margin_mid

    breakdown = {
        "low_cogs_scenario": breakdown_high,
        "high_cogs_scenario": breakdown_low,
        "size_tier": size_tier,
    }

    return ProfitabilityRecord(
        asin=asin,
        sale_price=round(sale_price, 2),
        cogs_low=round(cogs_low, 2),
        cogs_high=round(cogs_high, 2),
        referral_fee=round(referral, 4),
        referral_fee_pct=ref_pct,
        fba_fulfilment_fee=round(fba, 4),
        storage_fee_monthly=round(storage, 4),
        inbound_shipping_estimate=round(shipping, 4),
        returns_buffer=round(sale_price * returns_pct, 4),
        ppc_buffer=round(sale_price * ppc_pct, 4),
        vat_amount=round(sale_price * vat_pct, 4),
        net_margin_low=round(margin_low, 4),
        net_margin_high=round(margin_high, 4),
        net_margin_midpoint=round(margin_mid, 4),
        demand_weighted_monthly_profit=round(demand_weighted, 2),
        below_margin_threshold=below,
        cogs_estimated=cogs_estimated,
        price_unknown=price_unknown,
        fee_breakdown=breakdown,
        calculated_at=datetime.now(tz=timezone.utc).isoformat(),
    )


def run_profitability(
    db: sqlite_utils.Database,
    rules_ctx: RulesContext,
    config_root: Path | None = None,
) -> dict:
    """
    Run profitability calculations for all 'enriched' candidates.

    Reads fee schedule, COGS heuristics, and thresholds from config/.
    Writes ProfitabilityRecord to the DB and advances status to 'profiled'.
    Below-threshold candidates are deprioritised but not deleted (Rule 7.3).

    Parameters:
        db: Open database.
        rules_ctx: Verified RulesContext.
        config_root: Override for the config directory.

    Returns:
        Dict with keys: profiled, below_threshold, total.
    """
    verify_rules_integrity(rules_ctx)

    root = config_root or _CONFIG_ROOT
    fee_schedule = _load_config("fba_fees.yaml", root)
    cogs_config = _load_config("cogs_heuristics.yaml", root)
    thresholds = _load_config("thresholds.yaml", root)

    candidates = get_candidates_by_status(db, STATUS_ENRICHED)
    profiled = below = 0

    for candidate in candidates:
        asin = candidate.asin
        enrichment = get_enrichment(db, asin)
        if not enrichment:
            log_with_context(logger, 30, "No enrichment data — skipping", asin=asin)
            continue

        try:
            record = compute_profitability(enrichment, fee_schedule, cogs_config, thresholds)
            upsert_profitability(db, record)
            update_candidate_status(db, asin, "profiled")
            profiled += 1
            if record.below_margin_threshold:
                below += 1
            log_with_context(
                logger, 20, "Profitability calculated",
                asin=asin,
                net_margin_mid=record.net_margin_midpoint,
                below_threshold=record.below_margin_threshold,
            )
        except Exception as exc:
            log_with_context(logger, 40, "Profitability calc failed", asin=asin, error=str(exc))
            update_candidate_status(db, asin, "enrichment_failed", f"profitability_error: {exc}")

    summary = {"profiled": profiled, "below_threshold": below, "total": len(candidates)}
    log_with_context(logger, 20, "Profitability run complete", **summary)
    return summary
