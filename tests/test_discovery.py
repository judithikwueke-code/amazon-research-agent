"""Tests for agents/discovery.py."""
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from agents.discovery import (
    extract_asin,
    run_discovery,
    run_keepa_discovery,
    run_rainforest_discovery,
    run_keyword_discovery,
)
from core.db import STATUS_NEW, init_db, get_candidates_by_status
from core.rules_loader import RulesContext, RulesIntegrityError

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
    from core.rules_loader import load_rules
    return load_rules(rules_file)


@pytest.fixture
def db(tmp_path: Path):
    return init_db(tmp_path / "test.db")


# ---------------------------------------------------------------------------
# extract_asin
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("line, expected", [
    ("B08N5WRWNW", "B08N5WRWNW"),
    ("https://www.amazon.co.uk/dp/B08N5WRWNW", "B08N5WRWNW"),
    ("https://www.amazon.co.uk/Some-Title/dp/B08N5WRWNW/ref=sr_1_1", "B08N5WRWNW"),
    ("https://www.amazon.com/gp/product/B08N5WRWNW", "B08N5WRWNW"),
    ("  B08N5WRWNW  ", "B08N5WRWNW"),
])
def test_extract_asin_valid(line: str, expected: str) -> None:
    assert extract_asin(line) == expected


@pytest.mark.parametrize("line", [
    "",
    "# comment",
    "not-an-asin",
    "https://www.amazon.co.uk/",
    "B08N5WRWN",   # 9 chars — too short
    "B08N5WRWNWX",  # 11 chars — too long
    "b08n5wrwnw",  # lowercase
])
def test_extract_asin_invalid(line: str) -> None:
    assert extract_asin(line) is None


# ---------------------------------------------------------------------------
# run_discovery
# ---------------------------------------------------------------------------

def _seed(tmp_path: Path, content: str) -> Path:
    p = tmp_path / "seed.txt"
    p.write_text(content, encoding="utf-8")
    return p


def test_run_discovery_inserts_candidates(
    db, rules_ctx: RulesContext, tmp_path: Path
) -> None:
    seed = _seed(tmp_path, "B08N5WRWNW\nB07ZPKBL9V\n")
    result = run_discovery(db, rules_ctx, seed_file=seed)
    assert result["accepted"] == 2
    assert result["rejected"] == 0
    assert len(get_candidates_by_status(db, STATUS_NEW)) == 2


def test_run_discovery_skips_comments_and_blanks(
    db, rules_ctx: RulesContext, tmp_path: Path
) -> None:
    seed = _seed(tmp_path, "# a comment\n\nB08N5WRWNW\n")
    result = run_discovery(db, rules_ctx, seed_file=seed)
    assert result["accepted"] == 1


def test_run_discovery_dedup(
    db, rules_ctx: RulesContext, tmp_path: Path
) -> None:
    seed = _seed(tmp_path, "B08N5WRWNW\nB08N5WRWNW\n")
    result = run_discovery(db, rules_ctx, seed_file=seed)
    assert result["accepted"] == 1
    assert result["duplicate"] == 1
    assert db["candidates"].count == 1


def test_run_discovery_dedup_already_in_db(
    db, rules_ctx: RulesContext, tmp_path: Path
) -> None:
    seed = _seed(tmp_path, "B08N5WRWNW\n")
    run_discovery(db, rules_ctx, seed_file=seed)
    result = run_discovery(db, rules_ctx, seed_file=seed)
    assert result["duplicate"] == 1
    assert db["candidates"].count == 1


def test_run_discovery_rejects_malformed(
    db, rules_ctx: RulesContext, tmp_path: Path
) -> None:
    seed = _seed(tmp_path, "not-an-asin\nB08N5WRWNW\n")
    result = run_discovery(db, rules_ctx, seed_file=seed)
    assert result["rejected"] == 1
    assert result["accepted"] == 1


def test_run_discovery_url_extraction(
    db, rules_ctx: RulesContext, tmp_path: Path
) -> None:
    seed = _seed(
        tmp_path,
        "https://www.amazon.co.uk/Widget/dp/B08N5WRWNW/ref=sr_1_1\n",
    )
    result = run_discovery(db, rules_ctx, seed_file=seed)
    assert result["accepted"] == 1
    assert db["candidates"].get("B08N5WRWNW")["status"] == STATUS_NEW


def test_run_discovery_missing_seed_file(
    db, rules_ctx: RulesContext, tmp_path: Path
) -> None:
    result = run_discovery(db, rules_ctx, seed_file=tmp_path / "missing.txt")
    assert result["accepted"] == 0


def test_run_discovery_aborts_on_tampered_rules(
    db, rules_ctx: RulesContext, rules_file: Path, tmp_path: Path
) -> None:
    rules_file.write_text(VALID_RULES + "\n# tampered\n", encoding="utf-8")
    seed = _seed(tmp_path, "B08N5WRWNW\n")
    with pytest.raises(RulesIntegrityError):
        run_discovery(db, rules_ctx, seed_file=seed)


# ---------------------------------------------------------------------------
# run_keepa_discovery
# ---------------------------------------------------------------------------

@pytest.fixture
def categories_yaml(tmp_path: Path) -> Path:
    content = """\
enabled:
  - name: Home & Kitchen
    keepa_category_id: 11052591
  - name: Sports & Outdoors
    keepa_category_id: 318949011
  - name: No ID Category
"""
    p = tmp_path / "approved_categories.yaml"
    p.write_text(content, encoding="utf-8")
    return p


def test_run_keepa_discovery_inserts_candidates(
    db, rules_ctx: RulesContext, tmp_path: Path, categories_yaml: Path
) -> None:
    # Return unique ASINs per category so there are no cross-category duplicates
    def bs_fn(cat_id, mkt):
        return ["B000000001", "B000000002"] if cat_id == 11052591 else ["B000000004", "B000000005"]

    def ms_fn(cat_id, mkt):
        return ["B000000003"] if cat_id == 11052591 else ["B000000006"]

    result = run_keepa_discovery(
        db, rules_ctx,
        config_root=categories_yaml.parent,
        best_sellers_fn=bs_fn,
        movers_shakers_fn=ms_fn,
    )

    # 2 categories with IDs × 3 unique ASINs each = 6 total pulled, 6 inserted
    assert result["total_pulled"] == 6
    assert result["accepted"] == 6
    assert result["duplicate"] == 0
    assert db["candidates"].count == 6


def test_run_keepa_discovery_deduplicates_across_categories(
    db, rules_ctx: RulesContext, tmp_path: Path, categories_yaml: Path
) -> None:
    # Same ASIN returned from both categories
    bs_fn = lambda cat_id, mkt: ["B000000001"]
    ms_fn = lambda cat_id, mkt: []

    result = run_keepa_discovery(
        db, rules_ctx,
        config_root=categories_yaml.parent,
        best_sellers_fn=bs_fn,
        movers_shakers_fn=ms_fn,
    )

    # 2 categories, 1 ASIN each — second category hit is a duplicate
    assert result["accepted"] == 1
    assert result["duplicate"] == 1
    assert db["candidates"].count == 1


def test_run_keepa_discovery_deduplicates_within_category(
    db, rules_ctx: RulesContext, tmp_path: Path, categories_yaml: Path
) -> None:
    # Same ASIN in both best sellers and movers for one category
    bs_fn = lambda cat_id, mkt: ["B000000001"] if cat_id == 11052591 else []
    ms_fn = lambda cat_id, mkt: ["B000000001"] if cat_id == 11052591 else []

    result = run_keepa_discovery(
        db, rules_ctx,
        config_root=categories_yaml.parent,
        best_sellers_fn=bs_fn,
        movers_shakers_fn=ms_fn,
    )

    assert result["accepted"] == 1
    assert db["candidates"].count == 1


def test_run_keepa_discovery_skips_category_without_id(
    db, rules_ctx: RulesContext, tmp_path: Path, categories_yaml: Path
) -> None:
    called_ids: list[int] = []

    def bs_fn(cat_id, mkt):
        called_ids.append(cat_id)
        return [f"B{cat_id % 10**9:09d}"]  # unique ASIN per category

    ms_fn = lambda cat_id, mkt: []

    run_keepa_discovery(
        db, rules_ctx,
        config_root=categories_yaml.parent,
        best_sellers_fn=bs_fn,
        movers_shakers_fn=ms_fn,
    )

    # Only 2 of the 3 categories have keepa_category_id — third should be skipped
    assert set(called_ids) == {11052591, 318949011}


def test_run_keepa_discovery_source_tagged(
    db, rules_ctx: RulesContext, tmp_path: Path, categories_yaml: Path
) -> None:
    bs_fn = lambda cat_id, mkt: ["B000000001"] if cat_id == 11052591 else []
    ms_fn = lambda cat_id, mkt: ["B000000002"] if cat_id == 11052591 else []

    run_keepa_discovery(
        db, rules_ctx,
        config_root=categories_yaml.parent,
        best_sellers_fn=bs_fn,
        movers_shakers_fn=ms_fn,
    )

    bs_row = db["candidates"].get("B000000001")
    ms_row = db["candidates"].get("B000000002")
    assert bs_row["source"] == "keepa_best_sellers"
    assert ms_row["source"] == "keepa_movers_shakers"


def test_run_keepa_discovery_best_sellers_failure_nonfatal(
    db, rules_ctx: RulesContext, tmp_path: Path, categories_yaml: Path
) -> None:
    def bs_fn(cat_id, mkt):
        raise RuntimeError("API down")

    ms_fn = lambda cat_id, mkt: ["B000000001"]

    # Should not raise — logs the error and continues with movers
    result = run_keepa_discovery(
        db, rules_ctx,
        config_root=categories_yaml.parent,
        best_sellers_fn=bs_fn,
        movers_shakers_fn=ms_fn,
    )
    assert result["accepted"] >= 1


def test_run_keepa_discovery_aborts_on_tampered_rules(
    db, rules_ctx: RulesContext, rules_file: Path, tmp_path: Path, categories_yaml: Path
) -> None:
    rules_file.write_text(VALID_RULES + "\n# tampered\n", encoding="utf-8")
    with pytest.raises(RulesIntegrityError):
        run_keepa_discovery(db, rules_ctx, config_root=categories_yaml.parent)


# ---------------------------------------------------------------------------
# run_keyword_discovery
# ---------------------------------------------------------------------------

def _terms_file(tmp_path: Path, content: str) -> Path:
    p = tmp_path / "search_terms.txt"
    p.write_text(content, encoding="utf-8")
    return p


def test_run_keyword_discovery_inserts_candidates(
    db, rules_ctx: RulesContext, tmp_path: Path
) -> None:
    terms = _terms_file(tmp_path, "bamboo organiser\nfolding chair\n")
    paapi_fn = lambda kw, mkt: {"bamboo organiser": ["B000000001", "B000000002"],
                                 "folding chair": ["B000000003"]}[kw]

    result = run_keyword_discovery(db, rules_ctx, search_terms_file=terms, paapi_fn=paapi_fn)

    assert result["accepted"] == 3
    assert result["duplicate"] == 0
    assert result["rejected"] == 0
    assert result["total_terms"] == 2
    assert db["candidates"].count == 3


def test_run_keyword_discovery_skips_comments_and_blanks(
    db, rules_ctx: RulesContext, tmp_path: Path
) -> None:
    terms = _terms_file(tmp_path, "# ignored\n\nbamboo organiser\n")
    paapi_fn = lambda kw, mkt: ["B000000001"]

    result = run_keyword_discovery(db, rules_ctx, search_terms_file=terms, paapi_fn=paapi_fn)
    assert result["total_terms"] == 1
    assert result["accepted"] == 1


def test_run_keyword_discovery_dedup(
    db, rules_ctx: RulesContext, tmp_path: Path
) -> None:
    terms = _terms_file(tmp_path, "term one\nterm two\n")
    paapi_fn = lambda kw, mkt: ["B000000001"]  # same ASIN for both terms

    result = run_keyword_discovery(db, rules_ctx, search_terms_file=terms, paapi_fn=paapi_fn)
    assert result["accepted"] == 1
    assert result["duplicate"] == 1
    assert db["candidates"].count == 1


def test_run_keyword_discovery_failed_term_counted_as_rejected(
    db, rules_ctx: RulesContext, tmp_path: Path
) -> None:
    terms = _terms_file(tmp_path, "good term\nbad term\n")

    def paapi_fn(kw, mkt):
        if kw == "bad term":
            raise RuntimeError("API error")
        return ["B000000001"]

    result = run_keyword_discovery(db, rules_ctx, search_terms_file=terms, paapi_fn=paapi_fn)
    assert result["rejected"] == 1
    assert result["accepted"] == 1


def test_run_keyword_discovery_missing_file(
    db, rules_ctx: RulesContext, tmp_path: Path
) -> None:
    result = run_keyword_discovery(
        db, rules_ctx, search_terms_file=tmp_path / "missing.txt"
    )
    assert result["total_terms"] == 0
    assert result["accepted"] == 0


def test_run_keyword_discovery_source_tagged(
    db, rules_ctx: RulesContext, tmp_path: Path
) -> None:
    terms = _terms_file(tmp_path, "bamboo organiser\n")
    paapi_fn = lambda kw, mkt: ["B000000001"]

    run_keyword_discovery(db, rules_ctx, search_terms_file=terms, paapi_fn=paapi_fn)
    row = db["candidates"].get("B000000001")
    assert row["source"] == "paapi_keyword_search"


def test_run_keyword_discovery_aborts_on_tampered_rules(
    db, rules_ctx: RulesContext, rules_file: Path, tmp_path: Path
) -> None:
    rules_file.write_text(VALID_RULES + "\n# tampered\n", encoding="utf-8")
    terms = _terms_file(tmp_path, "bamboo organiser\n")
    with pytest.raises(RulesIntegrityError):
        run_keyword_discovery(db, rules_ctx, search_terms_file=terms)


# ---------------------------------------------------------------------------
# run_rainforest_discovery
# ---------------------------------------------------------------------------

def test_run_rainforest_discovery_inserts_candidates(
    db, rules_ctx: RulesContext, categories_yaml: Path
) -> None:
    def bs_fn(cat_id, mkt):
        return ["B000000001", "B000000002"] if cat_id == 11052591 else ["B000000004", "B000000005"]

    result = run_rainforest_discovery(
        db, rules_ctx,
        config_root=categories_yaml.parent,
        best_sellers_fn=bs_fn,
    )

    assert result["total_pulled"] == 4
    assert result["accepted"] == 4
    assert result["duplicate"] == 0
    assert db["candidates"].count == 4


def test_run_rainforest_discovery_deduplicates_across_categories(
    db, rules_ctx: RulesContext, categories_yaml: Path
) -> None:
    bs_fn = lambda cat_id, mkt: ["B000000001"]

    result = run_rainforest_discovery(
        db, rules_ctx,
        config_root=categories_yaml.parent,
        best_sellers_fn=bs_fn,
    )

    assert result["accepted"] == 1
    assert result["duplicate"] == 1
    assert db["candidates"].count == 1


def test_run_rainforest_discovery_skips_category_without_id(
    db, rules_ctx: RulesContext, categories_yaml: Path
) -> None:
    called_ids: list[int] = []

    def bs_fn(cat_id, mkt):
        called_ids.append(cat_id)
        return [f"B{cat_id % 10**9:09d}"]

    run_rainforest_discovery(
        db, rules_ctx,
        config_root=categories_yaml.parent,
        best_sellers_fn=bs_fn,
    )

    # Only the two categories with keepa_category_id should be called
    assert set(called_ids) == {11052591, 318949011}


def test_run_rainforest_discovery_source_tagged(
    db, rules_ctx: RulesContext, categories_yaml: Path
) -> None:
    bs_fn = lambda cat_id, mkt: ["B000000001"] if cat_id == 11052591 else []

    run_rainforest_discovery(
        db, rules_ctx,
        config_root=categories_yaml.parent,
        best_sellers_fn=bs_fn,
    )

    row = db["candidates"].get("B000000001")
    assert row["source"] == "rainforest_best_sellers"


def test_run_rainforest_discovery_api_failure_nonfatal(
    db, rules_ctx: RulesContext, categories_yaml: Path
) -> None:
    def bs_fn(cat_id, mkt):
        raise RuntimeError("API down")

    result = run_rainforest_discovery(
        db, rules_ctx,
        config_root=categories_yaml.parent,
        best_sellers_fn=bs_fn,
    )

    assert result["accepted"] == 0
    assert db["candidates"].count == 0


def test_run_rainforest_discovery_aborts_on_tampered_rules(
    db, rules_ctx: RulesContext, rules_file: Path, categories_yaml: Path
) -> None:
    rules_file.write_text(VALID_RULES + "\n# tampered\n", encoding="utf-8")
    with pytest.raises(RulesIntegrityError):
        run_rainforest_discovery(db, rules_ctx, config_root=categories_yaml.parent)
