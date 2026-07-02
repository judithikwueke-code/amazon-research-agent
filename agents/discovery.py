"""
Discovery Agent

Four discovery modes feed candidates into the pipeline:
  - run_discovery()            — reads inputs/manual_seed.txt (manual, default)
  - run_keepa_discovery()      — pulls Best Sellers / Movers & Shakers from Keepa
  - run_rainforest_discovery() — pulls Best Sellers from Rainforest API (Keepa-free)
  - run_keyword_discovery()    — searches PA-API by keyword from search_terms.txt

All modes call verify_rules_integrity() on entry and tag the source column
for audit trail (Rule 8.1). No Amazon-domain requests are made here.
"""
import re
from pathlib import Path
from typing import Callable, Optional

import sqlite_utils
import yaml

from core.db import upsert_candidate, get_candidates_by_status, STATUS_NEW
from core.logger import get_logger, log_with_context
from core.rules_loader import RulesContext, verify_rules_integrity

SEED_FILE = Path(__file__).parent.parent / "inputs" / "manual_seed.txt"
SEARCH_TERMS_FILE = Path(__file__).parent.parent / "inputs" / "search_terms.txt"
CONFIG_ROOT = Path(__file__).parent.parent / "config"

_ASIN_BARE = re.compile(r"^[A-Z0-9]{10}$")
_ASIN_IN_URL = re.compile(r"/(?:dp|gp/product)/([A-Z0-9]{10})")

logger = get_logger("discovery")


def extract_asin(line: str) -> Optional[str]:
    """
    Extract an ASIN from a bare ASIN string or an Amazon product URL.

    Parameters:
        line: A single line from the seed file (already stripped of whitespace).

    Returns:
        10-character ASIN string, or None if no valid ASIN is found.
    """
    candidate = line.strip()

    if _ASIN_BARE.match(candidate):
        return candidate

    m = _ASIN_IN_URL.search(candidate)
    if m:
        return m.group(1)

    return None


def run_discovery(
    db: sqlite_utils.Database,
    rules_ctx: RulesContext,
    seed_file: Path | None = None,
    marketplace: str = "amazon.co.uk",
) -> dict:
    """
    Read the seed file, extract valid ASINs, and insert new candidates.

    Calls verify_rules_integrity() before doing any work. Logs every
    accepted and rejected line for full auditability (Rule 8.1).

    Parameters:
        db: Open database returned by init_db().
        rules_ctx: RulesContext from load_rules() — verified on entry.
        seed_file: Override path to the seed file. Defaults to inputs/manual_seed.txt.
        marketplace: Amazon marketplace identifier for new candidates.

    Returns:
        Dict with keys: accepted (int), rejected (int), duplicate (int),
        total_lines (int).
    """
    verify_rules_integrity(rules_ctx)

    path = (seed_file or SEED_FILE).resolve()
    if not path.exists():
        log_with_context(
            logger, 20, "Seed file not found — nothing to discover",
            path=str(path),
        )
        return {"accepted": 0, "rejected": 0, "duplicate": 0, "total_lines": 0}

    existing = {r.asin for r in get_candidates_by_status(db, STATUS_NEW)}

    accepted = rejected = duplicate = 0
    lines = path.read_text(encoding="utf-8").splitlines()

    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue

        asin = extract_asin(line)

        if asin is None:
            rejected += 1
            log_with_context(
                logger, 30, "Seed line rejected — no valid ASIN found",
                line=line,
            )
            continue

        if asin in existing or db["candidates"].count_where("asin = ?", [asin]) > 0:
            duplicate += 1
            log_with_context(
                logger, 20, "Seed ASIN already in database — skipped",
                asin=asin,
            )
            continue

        upsert_candidate(db, asin, marketplace, source="manual_seed")
        existing.add(asin)
        accepted += 1
        log_with_context(
            logger, 20, "Candidate inserted",
            asin=asin, marketplace=marketplace,
        )

    summary = {
        "accepted": accepted,
        "rejected": rejected,
        "duplicate": duplicate,
        "total_lines": len(lines),
    }
    log_with_context(logger, 20, "Discovery complete", **summary)
    return summary


def run_keepa_discovery(
    db: sqlite_utils.Database,
    rules_ctx: RulesContext,
    config_root: Path | None = None,
    marketplace: str = "amazon.co.uk",
    best_sellers_fn: Callable | None = None,
    movers_shakers_fn: Callable | None = None,
) -> dict:
    """
    Pull Best Sellers and Movers & Shakers from Keepa for every approved
    category that has a keepa_category_id, and insert new candidates.

    Parameters:
        db: Open database from init_db().
        rules_ctx: RulesContext verified on entry (Rule 10.1).
        config_root: Override path to the config/ directory.
        marketplace: Amazon marketplace identifier.
        best_sellers_fn: Injectable — defaults to keepa_client.get_best_sellers.
        movers_shakers_fn: Injectable — defaults to keepa_client.get_movers_shakers.

    Returns:
        Dict with keys: accepted (int), duplicate (int), total_pulled (int).
    """
    from clients.keepa_client import get_best_sellers, get_movers_shakers  # noqa: PLC0415

    verify_rules_integrity(rules_ctx)

    best_sellers_fn = best_sellers_fn or get_best_sellers
    movers_shakers_fn = movers_shakers_fn or get_movers_shakers

    root = (config_root or CONFIG_ROOT).resolve()
    with open(root / "approved_categories.yaml", encoding="utf-8") as f:
        config = yaml.safe_load(f)

    accepted = duplicate = total_pulled = 0

    for entry in config.get("enabled", []):
        category_id = entry.get("keepa_category_id")
        if not category_id:
            continue

        category_name = entry.get("name", str(category_id))
        asin_source_pairs: list[tuple[str, str]] = []

        try:
            bs_asins = best_sellers_fn(category_id, marketplace)
            asin_source_pairs.extend((a, "keepa_best_sellers") for a in bs_asins)
        except Exception as exc:
            log_with_context(
                logger, 40, "Keepa best_sellers fetch failed",
                category=category_name, error=str(exc),
            )

        try:
            ms_asins = movers_shakers_fn(category_id, marketplace)
            asin_source_pairs.extend((a, "keepa_movers_shakers") for a in ms_asins)
        except Exception as exc:
            log_with_context(
                logger, 40, "Keepa movers_shakers fetch failed",
                category=category_name, error=str(exc),
            )

        seen_this_run: set[str] = set()
        for asin, source in asin_source_pairs:
            total_pulled += 1
            if asin in seen_this_run or db["candidates"].count_where("asin = ?", [asin]) > 0:
                duplicate += 1
                continue
            upsert_candidate(db, asin, marketplace, source=source)
            seen_this_run.add(asin)
            accepted += 1
            log_with_context(
                logger, 20, "Keepa candidate inserted",
                asin=asin, source=source, category=category_name,
            )

    summary = {"accepted": accepted, "duplicate": duplicate, "total_pulled": total_pulled}
    log_with_context(logger, 20, "Keepa discovery complete", **summary)
    return summary


def run_rainforest_discovery(
    db: sqlite_utils.Database,
    rules_ctx: RulesContext,
    config_root: Path | None = None,
    marketplace: str = "amazon.co.uk",
    best_sellers_fn: Callable | None = None,
) -> dict:
    """
    Pull Best Sellers from Rainforest API for every approved category that has
    a keepa_category_id (Amazon browse node ID), and insert new candidates.

    Rainforest uses the same Amazon browse node IDs already stored as
    keepa_category_id in config/approved_categories.yaml — no config change
    needed. Requires RAINFOREST_API_KEY in .env instead of KEEPA_API_KEY.

    Parameters:
        db: Open database from init_db().
        rules_ctx: RulesContext verified on entry (Rule 10.1).
        config_root: Override path to the config/ directory.
        marketplace: Amazon marketplace identifier.
        best_sellers_fn: Injectable — defaults to rainforest_client.get_best_sellers.

    Returns:
        Dict with keys: accepted (int), duplicate (int), total_pulled (int).
    """
    from clients.rainforest_client import get_best_sellers as rf_best_sellers  # noqa: PLC0415

    verify_rules_integrity(rules_ctx)

    best_sellers_fn = best_sellers_fn or rf_best_sellers

    root = (config_root or CONFIG_ROOT).resolve()
    with open(root / "approved_categories.yaml", encoding="utf-8") as f:
        config = yaml.safe_load(f)

    accepted = duplicate = total_pulled = 0

    for entry in config.get("enabled", []):
        rf_url = entry.get("rainforest_url")
        if not rf_url:
            continue

        category_name = entry.get("name", rf_url)

        try:
            asins = best_sellers_fn(rf_url)
        except Exception as exc:
            log_with_context(
                logger, 40, "Rainforest best_sellers fetch failed",
                category=category_name, error=str(exc),
            )
            continue

        seen_this_run: set[str] = set()
        for asin in asins:
            total_pulled += 1
            if asin in seen_this_run or db["candidates"].count_where("asin = ?", [asin]) > 0:
                duplicate += 1
                continue
            upsert_candidate(db, asin, marketplace, source="rainforest_best_sellers")
            seen_this_run.add(asin)
            accepted += 1
            log_with_context(
                logger, 20, "Rainforest candidate inserted",
                asin=asin, category=category_name,
            )

    summary = {"accepted": accepted, "duplicate": duplicate, "total_pulled": total_pulled}
    log_with_context(logger, 20, "Rainforest discovery complete", **summary)
    return summary


def run_keyword_discovery(
    db: sqlite_utils.Database,
    rules_ctx: RulesContext,
    search_terms_file: Path | None = None,
    marketplace: str = "amazon.co.uk",
    paapi_fn: Callable | None = None,
) -> dict:
    """
    Read inputs/search_terms.txt, call PA-API search for each term, and
    insert candidate ASINs into the database.

    Parameters:
        db: Open database from init_db().
        rules_ctx: RulesContext verified on entry (Rule 10.1).
        search_terms_file: Override path to the search terms file.
        marketplace: Amazon marketplace identifier.
        paapi_fn: Injectable — defaults to paapi_client.search_items.

    Returns:
        Dict with keys: accepted (int), duplicate (int), rejected (int),
        total_terms (int).
    """
    from clients.paapi_client import search_items  # noqa: PLC0415

    verify_rules_integrity(rules_ctx)

    paapi_fn = paapi_fn or search_items

    path = (search_terms_file or SEARCH_TERMS_FILE).resolve()
    if not path.exists():
        log_with_context(
            logger, 20, "Search terms file not found — nothing to discover",
            path=str(path),
        )
        return {"accepted": 0, "duplicate": 0, "rejected": 0, "total_terms": 0}

    lines = path.read_text(encoding="utf-8").splitlines()
    terms = [ln.strip() for ln in lines if ln.strip() and not ln.strip().startswith("#")]

    accepted = duplicate = rejected = 0

    for term in terms:
        try:
            asins = paapi_fn(term, marketplace)
        except Exception as exc:
            rejected += 1
            log_with_context(
                logger, 40, "PA-API search failed",
                term=term, error=str(exc),
            )
            continue

        for asin in asins:
            if db["candidates"].count_where("asin = ?", [asin]) > 0:
                duplicate += 1
                continue
            upsert_candidate(db, asin, marketplace, source="paapi_keyword_search")
            accepted += 1
            log_with_context(
                logger, 20, "Keyword candidate inserted",
                asin=asin, term=term,
            )

    summary = {
        "accepted": accepted,
        "duplicate": duplicate,
        "rejected": rejected,
        "total_terms": len(terms),
    }
    log_with_context(logger, 20, "Keyword discovery complete", **summary)
    return summary
