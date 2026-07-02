"""Tests for agents/enrichment.py — all four clients are mocked."""
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from agents.enrichment import _detect_review_manipulation, run_enrichment
from clients.keepa_client import KeepaProduct
from clients.paapi_client import PaapiProduct
from clients.trademark_client import TrademarkHit, TrademarkResult
from clients.trends_client import TrendsSignal
from core.db import init_db, upsert_candidate, get_candidates_by_status, get_enrichment
from core.rules_loader import RulesContext, load_rules, RulesIntegrityError

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

VALID_RULES = """\
# Amazon Product Research Agent — Compliance Rules

**Version:** 1.0
**Owner:** Test

## 1. Scope & Separation

1.1. This agent performs research only.
"""


@pytest.fixture
def rules_file(tmp_path: Path) -> Path:
    p = tmp_path / "COMPLIANCE_RULES.md"
    p.write_text(VALID_RULES, encoding="utf-8")
    return p


@pytest.fixture
def rules_ctx(rules_file: Path) -> RulesContext:
    return load_rules(rules_file)


@pytest.fixture
def db(tmp_path: Path):
    return init_db(tmp_path / "test.db")


def _keepa(asin="B08N5WRWNW", amazon_seller=False, review_hist=None) -> KeepaProduct:
    return KeepaProduct(
        asin=asin, marketplace="amazon.co.uk",
        title="Test Widget", brand="Acme",
        current_bsr=1500, bsr_history_90d=[1500, 1400, 1450],
        amazon_is_seller=amazon_seller,
        review_count=42,
        review_count_history=review_hist or [30, 35, 38, 42],
    )


def _paapi(asin="B08N5WRWNW") -> PaapiProduct:
    return PaapiProduct(
        asin=asin, marketplace="amazon.co.uk",
        title="Test Widget", brand="Acme",
        bullets=["Feature 1"], image_count=3,
    )


def _trends() -> TrendsSignal:
    return TrendsSignal(
        search_terms=["Test Widget"], geo="GB",
        interest_over_time=[50, 55, 60],
    )


def _trademark(ip_required=False) -> TrademarkResult:
    hits = []
    if ip_required:
        hits = [TrademarkHit(registry="USPTO", mark="WIDGET", status="REGISTERED")]
    return TrademarkResult(
        query="Acme", hits=hits, ip_review_required=ip_required,
        registries_checked=["USPTO", "EUIPO", "UKIPO"],
    )


# ---------------------------------------------------------------------------
# _detect_review_manipulation
# ---------------------------------------------------------------------------

def test_no_manipulation_normal_growth() -> None:
    k = _keepa(review_hist=[30, 35, 38, 42, 45])
    assert _detect_review_manipulation(k) is False


def test_manipulation_spike_detected() -> None:
    k = _keepa(review_hist=[30, 35, 38, 42, 500])  # sudden spike
    assert _detect_review_manipulation(k) is True


def test_manipulation_too_few_data_points() -> None:
    k = _keepa(review_hist=[30, 35])  # < 4 points — not enough to judge
    assert _detect_review_manipulation(k) is False


# ---------------------------------------------------------------------------
# run_enrichment — happy path
# ---------------------------------------------------------------------------

def test_enrichment_happy_path(db, rules_ctx) -> None:
    upsert_candidate(db, "B08N5WRWNW", "amazon.co.uk", "manual_seed")

    result = run_enrichment(
        db, rules_ctx,
        keepa_fn=lambda a, m: _keepa(a),
        paapi_fn=lambda a, m: _paapi(a),
        trends_fn=lambda terms, **kw: _trends(),
        trademark_fn=lambda q: _trademark(ip_required=False),
    )

    assert result["enriched"] == 1
    assert result["ip_review_required"] == 0
    assert result["failed"] == 0

    rec = get_enrichment(db, "B08N5WRWNW")
    assert rec is not None
    assert rec.title == "Test Widget"
    assert get_candidates_by_status(db, "enriched")[0].asin == "B08N5WRWNW"


# ---------------------------------------------------------------------------
# run_enrichment — IP review required
# ---------------------------------------------------------------------------

def test_enrichment_ip_review_flag(db, rules_ctx) -> None:
    upsert_candidate(db, "B08N5WRWNW", "amazon.co.uk", "manual_seed")

    result = run_enrichment(
        db, rules_ctx,
        keepa_fn=lambda a, m: _keepa(a),
        paapi_fn=lambda a, m: _paapi(a),
        trends_fn=lambda terms, **kw: _trends(),
        trademark_fn=lambda q: _trademark(ip_required=True),
    )

    assert result["ip_review_required"] == 1
    rec = get_enrichment(db, "B08N5WRWNW")
    assert rec.ip_review_required is True
    candidates = get_candidates_by_status(db, "ip_review_required")
    assert candidates[0].asin == "B08N5WRWNW"


# ---------------------------------------------------------------------------
# run_enrichment — client failure
# ---------------------------------------------------------------------------

def test_enrichment_failure_marks_failed(db, rules_ctx) -> None:
    upsert_candidate(db, "B08N5WRWNW", "amazon.co.uk", "manual_seed")

    def boom(a, m):
        raise RuntimeError("Keepa API down")

    result = run_enrichment(
        db, rules_ctx,
        keepa_fn=boom,
        paapi_fn=lambda a, m: _paapi(a),
        trends_fn=lambda terms, **kw: _trends(),
        trademark_fn=lambda q: _trademark(),
    )

    assert result["failed"] == 1
    row = db["candidates"].get("B08N5WRWNW")
    assert row["status"] == "enrichment_failed"


# ---------------------------------------------------------------------------
# run_enrichment — trends/trademark failure doesn't abort
# ---------------------------------------------------------------------------

def test_enrichment_tolerates_trends_failure(db, rules_ctx) -> None:
    upsert_candidate(db, "B08N5WRWNW", "amazon.co.uk", "manual_seed")

    def boom_trends(*a, **kw):
        raise RuntimeError("trends down")

    result = run_enrichment(
        db, rules_ctx,
        keepa_fn=lambda a, m: _keepa(a),
        paapi_fn=lambda a, m: _paapi(a),
        trends_fn=boom_trends,
        trademark_fn=lambda q: _trademark(),
    )

    assert result["enriched"] == 1
    rec = get_enrichment(db, "B08N5WRWNW")
    assert rec.google_trends_data is None


# ---------------------------------------------------------------------------
# run_enrichment — multiple candidates
# ---------------------------------------------------------------------------

def test_enrichment_multiple_candidates(db, rules_ctx) -> None:
    for asin in ["B000000001", "B000000002", "B000000003"]:
        upsert_candidate(db, asin, "amazon.co.uk", "manual_seed")

    result = run_enrichment(
        db, rules_ctx,
        keepa_fn=lambda a, m: _keepa(a),
        paapi_fn=lambda a, m: _paapi(a),
        trends_fn=lambda terms, **kw: _trends(),
        trademark_fn=lambda q: _trademark(),
    )

    assert result["enriched"] == 3
    assert result["total"] == 3


# ---------------------------------------------------------------------------
# run_enrichment — tampered rules abort
# ---------------------------------------------------------------------------

def test_enrichment_aborts_on_tampered_rules(db, rules_ctx, rules_file) -> None:
    upsert_candidate(db, "B08N5WRWNW", "amazon.co.uk", "manual_seed")
    rules_file.write_text(VALID_RULES + "\n# tampered\n", encoding="utf-8")
    with pytest.raises(RulesIntegrityError):
        run_enrichment(db, rules_ctx)
