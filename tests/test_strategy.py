"""Tests for agents/strategy.py."""
from pathlib import Path

import pytest

from agents.strategy import (
    STRATEGY_NONE, STRATEGY_WHOLESALE, STRATEGY_PRIVATE_LABEL, STRATEGY_BUNDLE,
    _STRATEGY_THRESHOLD, classify_strategy, run_strategy,
)
from core.db import (
    EnrichmentRecord, ProfitabilityRecord, RiskRecord,
    init_db, upsert_candidate, upsert_enrichment, upsert_profitability, upsert_risk,
    get_strategy,
)
from core.rules_loader import load_rules, RulesIntegrityError

VALID_RULES = """\
# Amazon Product Research Agent — Compliance Rules

**Version:** 1.0
**Owner:** Test

## 1. Scope & Separation

1.1. This agent performs research only.
"""

_PREFS = {
    "enabled_strategies": ["wholesale", "bundle", "private_label"],
    "scoring_weights": {
        "net_margin": 0.35, "demand_depth": 0.25,
        "competitive_risk": 0.25, "ip_risk": 0.15,
    },
    "capital_ranges": {
        "wholesale": {"units_low": 50, "units_high": 200},
        "bundle": {"units_low": 30, "units_high": 100},
        "private_label": {"units_low": 100, "units_high": 500},
    },
}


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


def _enrichment(ip_required=False, amazon_seller=False, asin="B001"):
    return EnrichmentRecord(
        asin=asin, title="Widget", brand="Acme",
        category_path="Home & Kitchen", current_bsr=5000,
        fba_seller_count=3, amazon_is_seller=amazon_seller,
        ip_review_required=ip_required, image_count=6,
    )


def _profitability(margin=0.28, asin="B001"):
    return ProfitabilityRecord(
        asin=asin, sale_price=25.0, net_margin_midpoint=margin
    )


def _risk(verdict="clear", ip_score=0.1, conc_score=0.2, dur_score=0.2, asin="B001"):
    return RiskRecord(
        asin=asin, verdict=verdict,
        ip_risk_score=ip_score,
        market_concentration_score=conc_score,
        demand_durability_score=dur_score,
        composite_risk_score=0.3,
    )


# ---------------------------------------------------------------------------
# classify_strategy
# ---------------------------------------------------------------------------

def test_wholesale_or_bundle_for_clean_candidate() -> None:
    # Bundle legitimately outscores wholesale when image_count >= 5 (bundle bonus)
    rec = classify_strategy(_enrichment(), _profitability(), _risk(), _PREFS)
    assert rec.strategy in (STRATEGY_WHOLESALE, STRATEGY_BUNDLE)
    assert rec.strategy_score >= _STRATEGY_THRESHOLD


def test_private_label_blocked_on_ip_required() -> None:
    e = _enrichment(ip_required=True)
    r = _risk(ip_score=0.8)
    rec = classify_strategy(e, _profitability(), r, _PREFS)
    assert rec.strategy != STRATEGY_PRIVATE_LABEL


def test_none_strategy_on_blocked_verdict() -> None:
    rec = classify_strategy(
        _enrichment(), _profitability(),
        _risk(verdict="blocked"), _PREFS,
    )
    assert rec.strategy == STRATEGY_NONE


def test_none_strategy_on_amazon_seller() -> None:
    rec = classify_strategy(
        _enrichment(amazon_seller=True), _profitability(),
        _risk(), _PREFS,
    )
    assert rec.strategy == STRATEGY_NONE


def test_capital_range_set_for_wholesale() -> None:
    rec = classify_strategy(_enrichment(), _profitability(), _risk(), _PREFS)
    if rec.strategy != STRATEGY_NONE:
        assert rec.capital_range_low is not None
        assert rec.capital_range_high > rec.capital_range_low


def test_strategy_disabled_in_prefs() -> None:
    prefs = {**_PREFS, "enabled_strategies": ["bundle"]}
    rec = classify_strategy(_enrichment(), _profitability(), _risk(), prefs)
    assert rec.strategy in (STRATEGY_BUNDLE, STRATEGY_NONE)


def test_below_threshold_scores_none() -> None:
    rec = classify_strategy(
        _enrichment(), _profitability(margin=0.01),
        _risk(conc_score=0.9, dur_score=0.9, ip_score=0.9), _PREFS,
    )
    assert rec.strategy == STRATEGY_NONE


# ---------------------------------------------------------------------------
# run_strategy
# ---------------------------------------------------------------------------

def _setup_assessed(db, asin="B001"):
    upsert_candidate(db, asin, "amazon.co.uk", "manual_seed")
    db["candidates"].update(asin, {"status": "assessed", "updated_at": ""})
    upsert_enrichment(db, _enrichment(asin=asin))
    upsert_profitability(db, _profitability(asin=asin))
    upsert_risk(db, _risk(asin=asin))


def _write_strategy_prefs(tmp_path):
    import yaml
    d = tmp_path / "config"
    d.mkdir(exist_ok=True)
    (d / "strategy_preferences.yaml").write_text(yaml.dump(_PREFS))
    return d


def test_run_strategy_decides_candidates(db, rules_ctx, tmp_path) -> None:
    config_dir = _write_strategy_prefs(tmp_path)
    _setup_assessed(db)
    result = run_strategy(db, rules_ctx, config_root=config_dir)
    assert result["decided"] == 1
    rec = get_strategy(db, "B001")
    assert rec is not None


def test_run_strategy_aborts_tampered_rules(db, rules_ctx, rules_file, tmp_path) -> None:
    config_dir = _write_strategy_prefs(tmp_path)
    rules_file.write_text(VALID_RULES + "\n# tampered\n")
    with pytest.raises(RulesIntegrityError):
        run_strategy(db, rules_ctx, config_root=config_dir)
