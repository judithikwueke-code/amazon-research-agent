"""Tests for agents/reporting.py."""
from pathlib import Path

import pytest

from agents.reporting import (
    _apply_diversification, _composite_score, run_reporting,
)
from core.db import (
    EnrichmentRecord, ProfitabilityRecord, RiskRecord, StrategyRecord,
    init_db, upsert_candidate, upsert_enrichment, upsert_profitability,
    upsert_risk, upsert_strategy, get_shortlist,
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


def _make_candidate(db, asin, strategy="wholesale", margin=0.25):
    upsert_candidate(db, asin, "amazon.co.uk", "manual_seed")
    db["candidates"].update(asin, {"status": "decided", "updated_at": ""})
    upsert_enrichment(db, EnrichmentRecord(
        asin=asin, title=f"Widget {asin}", brand="Acme",
        category_path="Home & Kitchen",
        current_bsr=5000, ip_review_required=False,
        review_manipulation_risk=False,
    ))
    upsert_profitability(db, ProfitabilityRecord(
        asin=asin, sale_price=25.0,
        net_margin_low=margin - 0.05, net_margin_high=margin + 0.05,
        net_margin_midpoint=margin, cogs_estimated=True,
        below_margin_threshold=(margin < 0.20),
    ))
    upsert_risk(db, RiskRecord(
        asin=asin, verdict="clear", composite_risk_score=0.25,
    ))
    upsert_strategy(db, StrategyRecord(
        asin=asin, strategy=strategy, strategy_score=0.70,
        capital_range_low=500, capital_range_high=2000,
        rationale="test rationale",
    ))


# ---------------------------------------------------------------------------
# _composite_score
# ---------------------------------------------------------------------------

def test_composite_score_higher_for_better_candidate() -> None:
    p_good = ProfitabilityRecord(asin="X", sale_price=30.0, net_margin_midpoint=0.30)
    p_bad = ProfitabilityRecord(asin="X", sale_price=30.0, net_margin_midpoint=0.10)
    r = RiskRecord(asin="X", composite_risk_score=0.2)
    s = StrategyRecord(asin="X", strategy="wholesale", strategy_score=0.75)
    assert _composite_score(p_good, r, s) > _composite_score(p_bad, r, s)


# ---------------------------------------------------------------------------
# _apply_diversification
# ---------------------------------------------------------------------------

def test_diversification_limits_per_category() -> None:
    rows = [
        {"asin": f"B{i:09}", "category": "Home & Kitchen", "strategy": "wholesale", "composite_score": 0.8 - i * 0.01}
        for i in range(8)
    ]
    selected = _apply_diversification(rows)
    cat_count = sum(1 for r in selected if r["category"] == "Home & Kitchen")
    assert cat_count <= 5


def test_diversification_limits_strategy_pct() -> None:
    rows = (
        [{"asin": f"B{i:09}", "category": f"cat_{i}", "strategy": "wholesale", "composite_score": 0.9} for i in range(8)]
        + [{"asin": f"C{i:09}", "category": f"dcat_{i}", "strategy": "bundle", "composite_score": 0.8} for i in range(5)]
    )
    selected = _apply_diversification(rows)
    total = len(selected)
    wholesale_count = sum(1 for r in selected if r["strategy"] == "wholesale")
    if total > 0:
        assert wholesale_count / total <= 0.65  # allow small float tolerance


# ---------------------------------------------------------------------------
# run_reporting
# ---------------------------------------------------------------------------

def test_run_reporting_creates_files(db, rules_ctx, tmp_path) -> None:
    _make_candidate(db, "B000000001")
    _make_candidate(db, "B000000002")
    output_dir = tmp_path / "reports"

    result = run_reporting(db, rules_ctx, output_dir=output_dir)

    report_dir = Path(result["report_dir"])
    assert (report_dir / "shortlist.md").exists()
    assert (report_dir / "shortlist.csv").exists()
    assert result["shortlisted"] >= 1


def test_run_reporting_markdown_contains_net_margin_disclaimer(db, rules_ctx, tmp_path) -> None:
    _make_candidate(db, "B000000001")
    output_dir = tmp_path / "reports"
    run_reporting(db, rules_ctx, output_dir=output_dir)

    report_dir = sorted(output_dir.iterdir())[-1]
    md = (report_dir / "shortlist.md").read_text()
    assert "NOT gross margin" in md


def test_run_reporting_includes_patent_reminder_for_pl(db, rules_ctx, tmp_path) -> None:
    _make_candidate(db, "B000000001", strategy="private_label")
    output_dir = tmp_path / "reports"
    run_reporting(db, rules_ctx, output_dir=output_dir)

    report_dir = sorted(output_dir.iterdir())[-1]
    md = (report_dir / "shortlist.md").read_text()
    assert "patent" in md.lower()


def test_run_reporting_audit_footer_present(db, rules_ctx, tmp_path) -> None:
    _make_candidate(db, "B000000001")
    output_dir = tmp_path / "reports"
    run_reporting(db, rules_ctx, output_dir=output_dir)

    report_dir = sorted(output_dir.iterdir())[-1]
    md = (report_dir / "shortlist.md").read_text()
    assert "Audit Footer" in md
    assert rules_ctx.version in md


def test_run_reporting_shortlists_in_db(db, rules_ctx, tmp_path) -> None:
    _make_candidate(db, "B000000001")
    _make_candidate(db, "B000000002")
    run_reporting(db, rules_ctx, output_dir=tmp_path / "r")

    shortlist = get_shortlist(db)
    assert len(shortlist) >= 1
    assert all(s.rank is not None for s in shortlist)


def test_run_reporting_aborts_tampered_rules(db, rules_ctx, rules_file, tmp_path) -> None:
    rules_file.write_text(VALID_RULES + "\n# tampered\n")
    with pytest.raises(RulesIntegrityError):
        run_reporting(db, rules_ctx, output_dir=tmp_path / "r")
