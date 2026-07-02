"""
Database Interface

SQLite via sqlite-utils. One database file in data/research.db.
All pipeline state lives here — candidates flow through it from 'new' to
'shortlisted', and every filter decision is recorded for audit (Rule 8.2).
"""
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import sqlite_utils
from pydantic import BaseModel, ConfigDict

DB_PATH = Path(__file__).parent.parent / "data" / "research.db"

# ---------------------------------------------------------------------------
# Status literals — the only valid values for candidates.status
# ---------------------------------------------------------------------------
STATUS_NEW = "new"
STATUS_ENRICHED = "enriched"
STATUS_PROFILED = "profiled"
STATUS_ASSESSED = "assessed"
STATUS_DECIDED = "decided"
STATUS_SHORTLISTED = "shortlisted"
STATUS_REJECTED = "rejected"

ALL_STATUSES = {
    STATUS_NEW, STATUS_ENRICHED, STATUS_PROFILED,
    STATUS_ASSESSED, STATUS_DECIDED, STATUS_SHORTLISTED, STATUS_REJECTED,
}

# ---------------------------------------------------------------------------
# Pydantic models (one per table)
# ---------------------------------------------------------------------------

class CandidateRecord(BaseModel):
    model_config = ConfigDict(frozen=True)

    asin: str
    marketplace: str
    status: str
    source: str
    rejection_reason: Optional[str] = None
    inserted_at: str
    updated_at: str


class EnrichmentRecord(BaseModel):
    asin: str
    title: Optional[str] = None
    brand: Optional[str] = None
    category_path: Optional[str] = None
    current_bsr: Optional[int] = None
    bsr_history_90d: Optional[list] = None
    bsr_history_365d: Optional[list] = None
    price_history: Optional[list] = None
    sales_rank_drops_30d: Optional[int] = None
    fba_seller_count: Optional[int] = None
    fbm_seller_count: Optional[int] = None
    amazon_is_seller: Optional[bool] = None
    review_count: Optional[int] = None
    review_count_history: Optional[list] = None
    listing_age_days: Optional[int] = None
    dimensions: Optional[dict] = None
    weight_kg: Optional[float] = None
    pa_api_bullets: Optional[list[str]] = None
    pa_api_description: Optional[str] = None
    image_count: Optional[int] = None
    variation_relationships: Optional[dict] = None
    google_trends_data: Optional[dict] = None
    trademark_status: Optional[dict] = None
    ip_review_required: Optional[bool] = None
    review_manipulation_risk: Optional[bool] = None
    enriched_at: Optional[str] = None


class ProfitabilityRecord(BaseModel):
    asin: str
    sale_price: Optional[float] = None
    cogs_low: Optional[float] = None
    cogs_high: Optional[float] = None
    referral_fee: Optional[float] = None
    referral_fee_pct: Optional[float] = None
    fba_fulfilment_fee: Optional[float] = None
    storage_fee_monthly: Optional[float] = None
    inbound_shipping_estimate: Optional[float] = None
    returns_buffer: Optional[float] = None
    ppc_buffer: Optional[float] = None
    vat_amount: Optional[float] = None
    net_margin_low: Optional[float] = None
    net_margin_high: Optional[float] = None
    net_margin_midpoint: Optional[float] = None
    demand_weighted_monthly_profit: Optional[float] = None
    below_margin_threshold: Optional[bool] = None
    cogs_estimated: Optional[bool] = None
    price_unknown: Optional[bool] = None
    fee_breakdown: Optional[dict] = None
    calculated_at: Optional[str] = None


class RiskRecord(BaseModel):
    asin: str
    ip_risk_score: Optional[float] = None
    regulatory_risk_score: Optional[float] = None
    account_safety_score: Optional[float] = None
    market_concentration_score: Optional[float] = None
    review_integrity_score: Optional[float] = None
    demand_durability_score: Optional[float] = None
    composite_risk_score: Optional[float] = None
    verdict: Optional[str] = None  # clear / caution / blocked
    risk_detail: Optional[dict] = None
    assessed_at: Optional[str] = None


class StrategyRecord(BaseModel):
    asin: str
    strategy: Optional[str] = None  # wholesale / bundle / private_label / none
    strategy_score: Optional[float] = None
    capital_range_low: Optional[float] = None
    capital_range_high: Optional[float] = None
    rationale: Optional[str] = None
    decided_at: Optional[str] = None


class ShortlistRecord(BaseModel):
    asin: str
    rank: Optional[int] = None
    composite_score: Optional[float] = None
    strategy: Optional[str] = None
    added_at: Optional[str] = None


# ---------------------------------------------------------------------------
# JSON field lists (serialised to TEXT in SQLite)
# ---------------------------------------------------------------------------

_ENRICHMENT_JSON_FIELDS = {
    "bsr_history_90d", "bsr_history_365d", "price_history",
    "review_count_history", "dimensions", "pa_api_bullets",
    "variation_relationships", "google_trends_data", "trademark_status",
}

_PROFITABILITY_JSON_FIELDS = {"fee_breakdown"}
_RISK_JSON_FIELDS = {"risk_detail"}


def _to_row(model: BaseModel, json_fields: set[str]) -> dict:
    """Serialise a Pydantic model to a DB-ready dict, encoding JSON fields."""
    row = model.model_dump()
    for field in json_fields:
        if row.get(field) is not None:
            row[field] = json.dumps(row[field], default=str)
    return row


def _from_row(row: dict, json_fields: set[str]) -> dict:
    """Deserialise a raw DB row dict, decoding JSON fields."""
    result = dict(row)
    for field in json_fields:
        raw = result.get(field)
        if raw is not None:
            try:
                result[field] = json.loads(raw)
            except (json.JSONDecodeError, TypeError):
                result[field] = None
    return result


# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------

def _now() -> str:
    return datetime.now(tz=timezone.utc).isoformat()


def init_db(path: Path | None = None) -> sqlite_utils.Database:
    """
    Open (or create) the SQLite database and ensure all tables exist.

    Idempotent — safe to call on every startup.

    Parameters:
        path: Override for the database file path. Defaults to data/research.db.

    Returns:
        An open sqlite_utils.Database instance.
    """
    resolved = (path or DB_PATH).resolve()
    resolved.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite_utils.Database(resolved)

    if "candidates" not in db.table_names():
        db["candidates"].create({
            "asin": str,
            "marketplace": str,
            "status": str,
            "source": str,
            "rejection_reason": str,
            "inserted_at": str,
            "updated_at": str,
        }, pk="asin")

    if "enrichment_data" not in db.table_names():
        db["enrichment_data"].create({
            "asin": str,
            "title": str,
            "brand": str,
            "category_path": str,
            "current_bsr": int,
            "bsr_history_90d": str,
            "bsr_history_365d": str,
            "price_history": str,
            "sales_rank_drops_30d": int,
            "fba_seller_count": int,
            "fbm_seller_count": int,
            "amazon_is_seller": int,
            "review_count": int,
            "review_count_history": str,
            "listing_age_days": int,
            "dimensions": str,
            "weight_kg": float,
            "pa_api_bullets": str,
            "pa_api_description": str,
            "image_count": int,
            "variation_relationships": str,
            "google_trends_data": str,
            "trademark_status": str,
            "ip_review_required": int,
            "review_manipulation_risk": int,
            "enriched_at": str,
        }, pk="asin")

    if "profitability" not in db.table_names():
        db["profitability"].create({
            "asin": str,
            "sale_price": float,
            "cogs_low": float,
            "cogs_high": float,
            "referral_fee": float,
            "referral_fee_pct": float,
            "fba_fulfilment_fee": float,
            "storage_fee_monthly": float,
            "inbound_shipping_estimate": float,
            "returns_buffer": float,
            "ppc_buffer": float,
            "vat_amount": float,
            "net_margin_low": float,
            "net_margin_high": float,
            "net_margin_midpoint": float,
            "demand_weighted_monthly_profit": float,
            "below_margin_threshold": int,
            "cogs_estimated": int,
            "price_unknown": int,
            "fee_breakdown": str,
            "calculated_at": str,
        }, pk="asin")

    if "risk_assessments" not in db.table_names():
        db["risk_assessments"].create({
            "asin": str,
            "ip_risk_score": float,
            "regulatory_risk_score": float,
            "account_safety_score": float,
            "market_concentration_score": float,
            "review_integrity_score": float,
            "demand_durability_score": float,
            "composite_risk_score": float,
            "verdict": str,
            "risk_detail": str,
            "assessed_at": str,
        }, pk="asin")

    if "strategy_decisions" not in db.table_names():
        db["strategy_decisions"].create({
            "asin": str,
            "strategy": str,
            "strategy_score": float,
            "capital_range_low": float,
            "capital_range_high": float,
            "rationale": str,
            "decided_at": str,
        }, pk="asin")

    if "shortlist" not in db.table_names():
        db["shortlist"].create({
            "asin": str,
            "rank": int,
            "composite_score": float,
            "strategy": str,
            "added_at": str,
        }, pk="asin")

    return db


# ---------------------------------------------------------------------------
# Candidate operations
# ---------------------------------------------------------------------------

def upsert_candidate(
    db: sqlite_utils.Database,
    asin: str,
    marketplace: str,
    source: str,
) -> None:
    """
    Insert a candidate if it doesn't exist, or leave it unchanged if it does.

    New candidates start with status='new'. Existing records are not
    overwritten — status and rejection_reason are only changed via
    update_candidate_status().

    Parameters:
        db: Open database returned by init_db().
        asin: 10-character Amazon ASIN.
        marketplace: Marketplace identifier, e.g. 'amazon.co.uk'.
        source: How this ASIN was discovered, e.g. 'manual_seed'.
    """
    if db["candidates"].count_where("asin = ?", [asin]) > 0:
        return
    now = _now()
    db["candidates"].insert({
        "asin": asin,
        "marketplace": marketplace,
        "status": STATUS_NEW,
        "source": source,
        "rejection_reason": None,
        "inserted_at": now,
        "updated_at": now,
    })


def get_candidates_by_status(
    db: sqlite_utils.Database, status: str
) -> list[CandidateRecord]:
    """
    Return all candidates with the given status.

    Parameters:
        db: Open database.
        status: One of the STATUS_* constants defined in this module.

    Returns:
        List of CandidateRecord, empty if none match.
    """
    rows = db["candidates"].rows_where("status = ?", [status])
    return [CandidateRecord(**row) for row in rows]


def update_candidate_status(
    db: sqlite_utils.Database,
    asin: str,
    status: str,
    rejection_reason: str | None = None,
) -> None:
    """
    Advance or reject a candidate.

    Parameters:
        db: Open database.
        asin: ASIN to update.
        status: New status value.
        rejection_reason: Required when status='rejected'; otherwise ignored.
    """
    db["candidates"].update(asin, {
        "status": status,
        "rejection_reason": rejection_reason,
        "updated_at": _now(),
    })


# ---------------------------------------------------------------------------
# Enrichment operations
# ---------------------------------------------------------------------------

def upsert_enrichment(db: sqlite_utils.Database, record: EnrichmentRecord) -> None:
    """Insert or replace an enrichment record for the given ASIN."""
    db["enrichment_data"].upsert(_to_row(record, _ENRICHMENT_JSON_FIELDS), pk="asin")


def get_enrichment(
    db: sqlite_utils.Database, asin: str
) -> EnrichmentRecord | None:
    """Return the enrichment record for an ASIN, or None if absent."""
    try:
        row = db["enrichment_data"].get(asin)
    except sqlite_utils.db.NotFoundError:
        return None
    return EnrichmentRecord(**_from_row(dict(row), _ENRICHMENT_JSON_FIELDS))


# ---------------------------------------------------------------------------
# Profitability operations
# ---------------------------------------------------------------------------

def upsert_profitability(
    db: sqlite_utils.Database, record: ProfitabilityRecord
) -> None:
    """Insert or replace a profitability record."""
    db["profitability"].upsert(_to_row(record, _PROFITABILITY_JSON_FIELDS), pk="asin")


def get_profitability(
    db: sqlite_utils.Database, asin: str
) -> ProfitabilityRecord | None:
    """Return the profitability record for an ASIN, or None if absent."""
    try:
        row = db["profitability"].get(asin)
    except sqlite_utils.db.NotFoundError:
        return None
    return ProfitabilityRecord(**_from_row(dict(row), _PROFITABILITY_JSON_FIELDS))


# ---------------------------------------------------------------------------
# Risk operations
# ---------------------------------------------------------------------------

def upsert_risk(db: sqlite_utils.Database, record: RiskRecord) -> None:
    """Insert or replace a risk assessment record."""
    db["risk_assessments"].upsert(_to_row(record, _RISK_JSON_FIELDS), pk="asin")


def get_risk(db: sqlite_utils.Database, asin: str) -> RiskRecord | None:
    """Return the risk record for an ASIN, or None if absent."""
    try:
        row = db["risk_assessments"].get(asin)
    except sqlite_utils.db.NotFoundError:
        return None
    return RiskRecord(**_from_row(dict(row), _RISK_JSON_FIELDS))


# ---------------------------------------------------------------------------
# Strategy operations
# ---------------------------------------------------------------------------

def upsert_strategy(db: sqlite_utils.Database, record: StrategyRecord) -> None:
    """Insert or replace a strategy decision record."""
    db["strategy_decisions"].upsert(record.model_dump(), pk="asin")


def get_strategy(
    db: sqlite_utils.Database, asin: str
) -> StrategyRecord | None:
    """Return the strategy decision for an ASIN, or None if absent."""
    try:
        row = db["strategy_decisions"].get(asin)
    except sqlite_utils.db.NotFoundError:
        return None
    return StrategyRecord(**dict(row))


# ---------------------------------------------------------------------------
# Shortlist operations
# ---------------------------------------------------------------------------

def upsert_shortlist(db: sqlite_utils.Database, record: ShortlistRecord) -> None:
    """Insert or replace a shortlist entry."""
    db["shortlist"].upsert(record.model_dump(), pk="asin")


def get_shortlist(db: sqlite_utils.Database) -> list[ShortlistRecord]:
    """Return all shortlist entries ordered by rank ascending."""
    rows = db["shortlist"].rows_where(order_by="rank")
    return [ShortlistRecord(**dict(row)) for row in rows]
