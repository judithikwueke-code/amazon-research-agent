"""Tests for core/db.py."""
from pathlib import Path

import pytest
import sqlite_utils

from core.db import (
    STATUS_NEW, STATUS_ENRICHED, STATUS_REJECTED,
    CandidateRecord, EnrichmentRecord, ProfitabilityRecord,
    RiskRecord, StrategyRecord, ShortlistRecord,
    init_db,
    upsert_candidate, get_candidates_by_status, update_candidate_status,
    upsert_enrichment, get_enrichment,
    upsert_profitability, get_profitability,
    upsert_risk, get_risk,
    upsert_strategy, get_strategy,
    upsert_shortlist, get_shortlist,
)


@pytest.fixture
def db(tmp_path: Path) -> sqlite_utils.Database:
    return init_db(tmp_path / "test.db")


# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------

def test_init_db_creates_all_tables(db: sqlite_utils.Database) -> None:
    expected = {
        "candidates", "enrichment_data", "profitability",
        "risk_assessments", "strategy_decisions", "shortlist",
    }
    assert expected.issubset(set(db.table_names()))


def test_init_db_idempotent(tmp_path: Path) -> None:
    path = tmp_path / "idem.db"
    db1 = init_db(path)
    db1["candidates"].insert({
        "asin": "B000000001", "marketplace": "amazon.co.uk",
        "status": "new", "source": "manual_seed",
        "rejection_reason": None,
        "inserted_at": "2024-01-01T00:00:00+00:00",
        "updated_at": "2024-01-01T00:00:00+00:00",
    })
    db2 = init_db(path)
    assert db2["candidates"].count == 1


# ---------------------------------------------------------------------------
# Candidate CRUD
# ---------------------------------------------------------------------------

def test_upsert_candidate_inserts_new(db: sqlite_utils.Database) -> None:
    upsert_candidate(db, "B000000001", "amazon.co.uk", "manual_seed")
    assert db["candidates"].count == 1
    row = db["candidates"].get("B000000001")
    assert row["status"] == STATUS_NEW
    assert row["source"] == "manual_seed"


def test_upsert_candidate_no_duplicate(db: sqlite_utils.Database) -> None:
    upsert_candidate(db, "B000000001", "amazon.co.uk", "manual_seed")
    upsert_candidate(db, "B000000001", "amazon.co.uk", "manual_seed")
    assert db["candidates"].count == 1


def test_get_candidates_by_status(db: sqlite_utils.Database) -> None:
    upsert_candidate(db, "B000000001", "amazon.co.uk", "manual_seed")
    upsert_candidate(db, "B000000002", "amazon.co.uk", "manual_seed")
    update_candidate_status(db, "B000000002", STATUS_ENRICHED)

    new_ones = get_candidates_by_status(db, STATUS_NEW)
    assert len(new_ones) == 1
    assert new_ones[0].asin == "B000000001"

    enriched = get_candidates_by_status(db, STATUS_ENRICHED)
    assert len(enriched) == 1
    assert enriched[0].asin == "B000000002"


def test_get_candidates_by_status_empty(db: sqlite_utils.Database) -> None:
    assert get_candidates_by_status(db, STATUS_NEW) == []


def test_update_candidate_status_rejection(db: sqlite_utils.Database) -> None:
    upsert_candidate(db, "B000000001", "amazon.co.uk", "manual_seed")
    update_candidate_status(db, "B000000001", STATUS_REJECTED, "amazon_is_seller")
    row = db["candidates"].get("B000000001")
    assert row["status"] == STATUS_REJECTED
    assert row["rejection_reason"] == "amazon_is_seller"


# ---------------------------------------------------------------------------
# Enrichment
# ---------------------------------------------------------------------------

def test_upsert_and_get_enrichment(db: sqlite_utils.Database) -> None:
    upsert_candidate(db, "B000000001", "amazon.co.uk", "manual_seed")
    rec = EnrichmentRecord(
        asin="B000000001",
        title="Test Widget",
        brand="Acme",
        current_bsr=1500,
        bsr_history_90d=[1500, 1600, 1400],
        amazon_is_seller=False,
        ip_review_required=False,
        review_manipulation_risk=False,
        enriched_at="2024-01-01T00:00:00+00:00",
    )
    upsert_enrichment(db, rec)
    result = get_enrichment(db, "B000000001")
    assert result is not None
    assert result.title == "Test Widget"
    assert result.current_bsr == 1500
    assert result.bsr_history_90d == [1500, 1600, 1400]
    assert result.amazon_is_seller is False


def test_get_enrichment_missing(db: sqlite_utils.Database) -> None:
    assert get_enrichment(db, "B999999999") is None


def test_upsert_enrichment_overwrites(db: sqlite_utils.Database) -> None:
    upsert_candidate(db, "B000000001", "amazon.co.uk", "manual_seed")
    upsert_enrichment(db, EnrichmentRecord(asin="B000000001", title="Old"))
    upsert_enrichment(db, EnrichmentRecord(asin="B000000001", title="New"))
    assert get_enrichment(db, "B000000001").title == "New"


# ---------------------------------------------------------------------------
# Profitability
# ---------------------------------------------------------------------------

def test_upsert_and_get_profitability(db: sqlite_utils.Database) -> None:
    upsert_candidate(db, "B000000001", "amazon.co.uk", "manual_seed")
    rec = ProfitabilityRecord(
        asin="B000000001",
        sale_price=29.99,
        cogs_low=8.00,
        cogs_high=10.00,
        net_margin_low=0.21,
        net_margin_high=0.28,
        net_margin_midpoint=0.245,
        below_margin_threshold=False,
        fee_breakdown={"referral": 4.50, "fba": 3.25},
    )
    upsert_profitability(db, rec)
    result = get_profitability(db, "B000000001")
    assert result is not None
    assert result.sale_price == pytest.approx(29.99)
    assert result.fee_breakdown == {"referral": 4.50, "fba": 3.25}
    assert result.below_margin_threshold is False


def test_get_profitability_missing(db: sqlite_utils.Database) -> None:
    assert get_profitability(db, "B999999999") is None


# ---------------------------------------------------------------------------
# Risk
# ---------------------------------------------------------------------------

def test_upsert_and_get_risk(db: sqlite_utils.Database) -> None:
    upsert_candidate(db, "B000000001", "amazon.co.uk", "manual_seed")
    rec = RiskRecord(
        asin="B000000001",
        ip_risk_score=0.1,
        composite_risk_score=0.35,
        verdict="caution",
        risk_detail={"reason": "trademark_pending"},
    )
    upsert_risk(db, rec)
    result = get_risk(db, "B000000001")
    assert result is not None
    assert result.verdict == "caution"
    assert result.risk_detail == {"reason": "trademark_pending"}


def test_get_risk_missing(db: sqlite_utils.Database) -> None:
    assert get_risk(db, "B999999999") is None


# ---------------------------------------------------------------------------
# Strategy
# ---------------------------------------------------------------------------

def test_upsert_and_get_strategy(db: sqlite_utils.Database) -> None:
    upsert_candidate(db, "B000000001", "amazon.co.uk", "manual_seed")
    rec = StrategyRecord(
        asin="B000000001",
        strategy="wholesale",
        strategy_score=0.72,
        capital_range_low=500.0,
        capital_range_high=2000.0,
        rationale="Strong demand, low IP risk, proven brand",
    )
    upsert_strategy(db, rec)
    result = get_strategy(db, "B000000001")
    assert result is not None
    assert result.strategy == "wholesale"
    assert result.strategy_score == pytest.approx(0.72)


def test_get_strategy_missing(db: sqlite_utils.Database) -> None:
    assert get_strategy(db, "B999999999") is None


# ---------------------------------------------------------------------------
# Shortlist
# ---------------------------------------------------------------------------

def test_upsert_and_get_shortlist(db: sqlite_utils.Database) -> None:
    upsert_candidate(db, "B000000001", "amazon.co.uk", "manual_seed")
    upsert_candidate(db, "B000000002", "amazon.co.uk", "manual_seed")
    upsert_shortlist(db, ShortlistRecord(asin="B000000001", rank=2, composite_score=0.65))
    upsert_shortlist(db, ShortlistRecord(asin="B000000002", rank=1, composite_score=0.80))

    results = get_shortlist(db)
    assert len(results) == 2
    assert results[0].asin == "B000000002"  # rank 1 comes first
    assert results[1].asin == "B000000001"


def test_get_shortlist_empty(db: sqlite_utils.Database) -> None:
    assert get_shortlist(db) == []
