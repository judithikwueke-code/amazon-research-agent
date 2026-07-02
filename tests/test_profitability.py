"""Tests for agents/profitability.py."""
from pathlib import Path

import pytest

from agents.profitability import (
    _classify_size_tier,
    _fba_fee,
    _referral_fee,
    _storage_fee,
    compute_profitability,
    run_profitability,
)
from core.db import (
    EnrichmentRecord, init_db, upsert_candidate, upsert_enrichment,
    get_candidates_by_status, get_profitability,
)
from core.rules_loader import load_rules, RulesIntegrityError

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

_FEE_SCHEDULE = {
    "default_referral_fee_pct": 0.15,
    "default_min_referral_fee": 0.30,
    "vat_rate": 0.20,
    "storage_fee_per_cbm_monthly": 20.0,
    "inbound_shipping_per_kg": 1.50,
    "fulfilment_fees": {
        "small_parcel": {"base_fee": 1.99, "per_kg_over_first": 0.0, "first_kg_threshold": 0.5},
        "standard_parcel": {"base_fee": 2.70, "per_kg_over_first": 0.50, "first_kg_threshold": 0.5},
        "large_parcel": {"base_fee": 4.50, "per_kg_over_first": 0.80, "first_kg_threshold": 1.0},
        "oversize": {"base_fee": 8.50, "per_kg_over_first": 1.20, "first_kg_threshold": 5.0},
    },
}

_COGS_CONFIG = {
    "default": {"cogs_as_pct_of_sale_price": 0.32},
}

_THRESHOLDS = {
    "margin_threshold": 0.20,
    "returns_buffer_default": 0.05,
    "ppc_buffer_default": 0.15,
}


@pytest.fixture
def rules_file(tmp_path: Path) -> Path:
    p = tmp_path / "COMPLIANCE_RULES.md"
    p.write_text(VALID_RULES, encoding="utf-8")
    return p


@pytest.fixture
def rules_ctx(rules_file):
    return load_rules(rules_file)


@pytest.fixture
def db(tmp_path):
    return init_db(tmp_path / "test.db")


def _enrichment(asin="B08N5WRWNW", price_hist=None, weight=0.5, dims=None):
    return EnrichmentRecord(
        asin=asin,
        title="Test Widget",
        brand="Acme",
        current_bsr=5000,
        price_history=price_hist or [2999, 3099, 2950, 2999],
        weight_kg=weight,
        dimensions=dims or {"length_mm": 200, "width_mm": 150, "height_mm": 80},
    )


# ---------------------------------------------------------------------------
# Size tier classification
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("weight,dims,expected", [
    (0.3, {"length_mm": 300, "width_mm": 200, "height_mm": 20}, "small_parcel"),
    (1.5, {"length_mm": 500, "width_mm": 300, "height_mm": 200}, "standard_parcel"),
    (10.0, {"length_mm": 800, "width_mm": 500, "height_mm": 400}, "large_parcel"),
    (25.0, {"length_mm": 1500, "width_mm": 800, "height_mm": 600}, "oversize"),
])
def test_classify_size_tier(weight, dims, expected) -> None:
    assert _classify_size_tier(weight, dims) == expected


def test_classify_size_tier_no_dims_weight_only() -> None:
    assert _classify_size_tier(0.3, None) == "small_parcel"
    assert _classify_size_tier(1.5, None) == "standard_parcel"


# ---------------------------------------------------------------------------
# Fee components
# ---------------------------------------------------------------------------

def test_referral_fee_pct_applied() -> None:
    assert _referral_fee(30.0, 0.15, 0.30) == pytest.approx(4.50)


def test_referral_fee_minimum_applied() -> None:
    assert _referral_fee(1.0, 0.15, 0.30) == pytest.approx(0.30)


def test_fba_fee_small_parcel() -> None:
    fee = _fba_fee("small_parcel", 0.3, _FEE_SCHEDULE)
    assert fee == pytest.approx(1.99)


def test_fba_fee_standard_parcel_over_threshold() -> None:
    fee = _fba_fee("standard_parcel", 1.5, _FEE_SCHEDULE)
    assert fee == pytest.approx(2.70 + (1.5 - 0.5) * 0.50)


def test_storage_fee_calculated() -> None:
    dims = {"length_mm": 300, "width_mm": 200, "height_mm": 100}
    fee = _storage_fee(dims, 20.0)
    assert fee == pytest.approx(0.3 * 0.2 * 0.1 * 20.0, rel=1e-3)


def test_storage_fee_no_dims() -> None:
    assert _storage_fee(None, 20.0) == 0.0


# ---------------------------------------------------------------------------
# compute_profitability
# ---------------------------------------------------------------------------

def test_compute_profitability_returns_record() -> None:
    record = compute_profitability(
        _enrichment(), _FEE_SCHEDULE, _COGS_CONFIG, _THRESHOLDS
    )
    assert record.asin == "B08N5WRWNW"
    assert record.sale_price == pytest.approx(29.99, rel=0.1)
    assert record.net_margin_low is not None
    assert record.net_margin_high is not None
    assert record.net_margin_high >= record.net_margin_low
    assert record.fee_breakdown is not None


def test_compute_profitability_never_gross_is_net() -> None:
    """Net margin must include all fee components — not just COGS."""
    record = compute_profitability(
        _enrichment(), _FEE_SCHEDULE, _COGS_CONFIG, _THRESHOLDS
    )
    breakdown = record.fee_breakdown["low_cogs_scenario"]
    assert breakdown["referral_fee"] > 0
    assert breakdown["fba_fulfilment_fee"] > 0
    assert breakdown["vat"] > 0
    assert breakdown["ppc_buffer"] > 0


def test_compute_profitability_operator_cogs_override() -> None:
    record = compute_profitability(
        _enrichment(), _FEE_SCHEDULE, _COGS_CONFIG, _THRESHOLDS,
        cogs_low_override=5.0, cogs_high_override=7.0,
    )
    assert record.cogs_low == pytest.approx(5.0)
    assert record.cogs_high == pytest.approx(7.0)
    assert record.cogs_estimated is False


def test_compute_profitability_heuristic_cogs_flags_estimated() -> None:
    record = compute_profitability(
        _enrichment(), _FEE_SCHEDULE, _COGS_CONFIG, _THRESHOLDS
    )
    assert record.cogs_estimated is True


def test_below_margin_threshold_flagged() -> None:
    record = compute_profitability(
        _enrichment(price_hist=[500, 500, 500]),  # very low price → thin margin
        _FEE_SCHEDULE, _COGS_CONFIG, _THRESHOLDS,
        cogs_low_override=4.50, cogs_high_override=4.80,
    )
    assert record.below_margin_threshold is True


# ---------------------------------------------------------------------------
# run_profitability
# ---------------------------------------------------------------------------

def _setup_enriched_candidate(db, asin="B08N5WRWNW"):
    upsert_candidate(db, asin, "amazon.co.uk", "manual_seed")
    db["candidates"].update(asin, {"status": "enriched", "updated_at": ""})
    upsert_enrichment(db, _enrichment(asin))


def _write_yaml_configs(tmp_path: Path) -> Path:
    import yaml
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "fba_fees.yaml").write_text(yaml.dump(_FEE_SCHEDULE))
    (config_dir / "cogs_heuristics.yaml").write_text(yaml.dump(_COGS_CONFIG))
    (config_dir / "thresholds.yaml").write_text(yaml.dump(_THRESHOLDS))
    return config_dir


def test_run_profitability_profiles_enriched(db, rules_ctx, tmp_path) -> None:
    config_dir = _write_yaml_configs(tmp_path)
    _setup_enriched_candidate(db)

    result = run_profitability(db, rules_ctx, config_root=config_dir)

    assert result["profiled"] == 1
    rec = get_profitability(db, "B08N5WRWNW")
    assert rec is not None
    assert rec.net_margin_midpoint is not None
    assert get_candidates_by_status(db, "profiled")[0].asin == "B08N5WRWNW"


def test_run_profitability_aborts_tampered_rules(db, rules_ctx, rules_file, tmp_path) -> None:
    config_dir = _write_yaml_configs(tmp_path)
    _setup_enriched_candidate(db)
    rules_file.write_text(VALID_RULES + "\n# tampered\n")
    with pytest.raises(RulesIntegrityError):
        run_profitability(db, rules_ctx, config_root=config_dir)
