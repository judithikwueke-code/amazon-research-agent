"""Tests for agents/risk.py."""
from pathlib import Path

import pytest

from agents.risk import (
    VERDICT_BLOCKED, VERDICT_CAUTION, VERDICT_CLEAR,
    _score_account_safety, _score_ip_risk, _score_market_concentration,
    _score_review_integrity, compute_risk, run_risk,
)
from core.db import (
    EnrichmentRecord, ProfitabilityRecord,
    init_db, upsert_candidate, upsert_enrichment, upsert_profitability,
)
from core.rules_loader import load_rules, RulesIntegrityError

VALID_RULES = """\
# Amazon Product Research Agent — Compliance Rules

**Version:** 1.0
**Owner:** Test

## 1. Scope & Separation

1.1. This agent performs research only.
"""


@pytest.fixture
def rules_file(tmp_path):
    p = tmp_path / "COMPLIANCE_RULES.md"
    p.write_text(VALID_RULES)
    return p


@pytest.fixture
def rules_ctx(rules_file):
    return load_rules(rules_file)


@pytest.fixture
def db(tmp_path):
    return init_db(tmp_path / "test.db")


def _enrichment(asin="B001", **kwargs) -> EnrichmentRecord:
    defaults = dict(
        asin=asin, title="Widget", brand="Acme",
        category_path="Home & Kitchen",
        current_bsr=5000,
        bsr_history_365d=list(range(5500, 4500, -10)),
        fba_seller_count=3, fbm_seller_count=1,
        amazon_is_seller=False,
        review_manipulation_risk=False,
        ip_review_required=False,
        trademark_status={"registries_checked": ["USPTO"], "registries_pending": [], "hits": []},
    )
    defaults.update(kwargs)
    return EnrichmentRecord(**defaults)


def _profitability(asin="B001") -> ProfitabilityRecord:
    return ProfitabilityRecord(asin=asin, sale_price=25.0, net_margin_midpoint=0.25)


# ---------------------------------------------------------------------------
# Dimension scores
# ---------------------------------------------------------------------------

def test_account_safety_amazon_seller_max_score() -> None:
    e = _enrichment(amazon_is_seller=True)
    score, reason = _score_account_safety(e)
    assert score == 1.0
    assert "amazon_is_seller" in reason


def test_account_safety_clean() -> None:
    e = _enrichment()
    score, _ = _score_account_safety(e)
    assert score < 0.5


def test_ip_risk_required_high_score() -> None:
    e = _enrichment(ip_review_required=True)
    score, _ = _score_ip_risk(e)
    assert score >= 0.7


def test_ip_risk_clean() -> None:
    e = _enrichment(ip_review_required=False)
    score, _ = _score_ip_risk(e)
    assert score < 0.5


def test_market_concentration_many_sellers() -> None:
    e = _enrichment(fba_seller_count=25)
    score, _ = _score_market_concentration(e)
    assert score >= 0.8


def test_review_integrity_manipulation_flagged() -> None:
    e = _enrichment(review_manipulation_risk=True)
    score, _ = _score_review_integrity(e)
    assert score >= 0.7


# ---------------------------------------------------------------------------
# compute_risk
# ---------------------------------------------------------------------------

def test_compute_risk_clear_verdict() -> None:
    e = _enrichment()
    p = _profitability()
    rec = compute_risk(e, p, {"enabled": [{"name": "Home & Kitchen"}]})
    assert rec.verdict in (VERDICT_CLEAR, VERDICT_CAUTION)
    assert rec.composite_risk_score >= 0
    assert "patent_check_reminder" in rec.risk_detail


def test_compute_risk_amazon_seller_blocked() -> None:
    e = _enrichment(amazon_is_seller=True)
    rec = compute_risk(e, None, {})
    assert rec.verdict == VERDICT_BLOCKED


def test_compute_risk_ip_hit_caution_or_blocked() -> None:
    e = _enrichment(ip_review_required=True)
    rec = compute_risk(e, None, {})
    assert rec.verdict in (VERDICT_CAUTION, VERDICT_BLOCKED)


def test_compute_risk_manipulation_caution() -> None:
    # Rule 6.4: manipulation signals → deprioritise (caution), not automatically blocked
    e = _enrichment(review_manipulation_risk=True, fba_seller_count=1)
    rec = compute_risk(e, None, {})
    assert rec.verdict in (VERDICT_CAUTION, VERDICT_BLOCKED)


# ---------------------------------------------------------------------------
# run_risk
# ---------------------------------------------------------------------------

def _setup_profiled(db, asin="B001"):
    upsert_candidate(db, asin, "amazon.co.uk", "manual_seed")
    db["candidates"].update(asin, {"status": "profiled", "updated_at": ""})
    upsert_enrichment(db, _enrichment(asin))
    upsert_profitability(db, _profitability(asin))


def test_run_risk_advances_assessed(db, rules_ctx, tmp_path) -> None:
    _setup_profiled(db)
    result = run_risk(db, rules_ctx, config_root=tmp_path)
    assert result["assessed"] + result["blocked"] == 1


def test_run_risk_blocks_amazon_seller(db, rules_ctx, tmp_path) -> None:
    upsert_candidate(db, "B001", "amazon.co.uk", "manual_seed")
    db["candidates"].update("B001", {"status": "profiled", "updated_at": ""})
    upsert_enrichment(db, _enrichment(amazon_is_seller=True))
    upsert_profitability(db, _profitability())

    result = run_risk(db, rules_ctx, config_root=tmp_path)
    assert result["blocked"] == 1
    assert db["candidates"].get("B001")["status"] == "rejected"


def test_run_risk_aborts_tampered_rules(db, rules_ctx, rules_file, tmp_path) -> None:
    rules_file.write_text(VALID_RULES + "\n# tampered\n")
    with pytest.raises(RulesIntegrityError):
        run_risk(db, rules_ctx, config_root=tmp_path)
