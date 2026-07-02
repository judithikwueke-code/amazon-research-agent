#!/usr/bin/env python3
"""
Rainforest-only pipeline runner — no Keepa, no PA-API required.

Runs enrichment → profitability → risk → strategy → reporting on all
candidates already in the database (discovery must have been run first).
Uses Rainforest API for product data wherever Keepa would normally be used.
PA-API is used if credentials are present; if not, a null stub is injected
so the pipeline continues without bullet points and descriptions.

Usage:
    python scripts/run_pipeline_rainforest.py [--db PATH] [--marketplace MARKETPLACE]
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from dotenv import load_dotenv
load_dotenv()

import os

from clients.paapi_client import PaapiProduct
from clients.rainforest_client import get_product_data as rf_product_data
from core.db import init_db
from core.rules_loader import load_rules
from agents.enrichment import run_enrichment
from agents.profitability import run_profitability
from agents.risk import run_risk
from agents.strategy import run_strategy
from agents.reporting import run_reporting


def _null_paapi(asin: str, marketplace: str) -> PaapiProduct:
    """Stub used when PA-API credentials are not configured."""
    from datetime import datetime, timezone
    return PaapiProduct(
        asin=asin,
        marketplace=marketplace,
        fetched_at=datetime.now(tz=timezone.utc).isoformat(),
    )


def main() -> None:
    import argparse
    parser = argparse.ArgumentParser(description="Run pipeline using Rainforest API.")
    parser.add_argument("--marketplace", default="amazon.co.uk")
    parser.add_argument("--db", type=Path, default=None)
    args = parser.parse_args()

    has_paapi = all([
        os.environ.get("PAAPI_ACCESS_KEY"),
        os.environ.get("PAAPI_SECRET_KEY"),
        os.environ.get("PAAPI_PARTNER_TAG"),
    ])

    if has_paapi:
        from clients.paapi_client import get_product_details as paapi_fn
        print("PA-API: credentials found — using live PA-API data")
    else:
        paapi_fn = _null_paapi
        print("PA-API: no credentials — using stub (no bullets/descriptions)")

    rules_ctx = load_rules()
    db = init_db(args.db)

    print("\n=== Stage 1: Enrichment (Rainforest) ===")
    r = run_enrichment(
        db, rules_ctx,
        marketplace=args.marketplace,
        keepa_fn=rf_product_data,
        paapi_fn=paapi_fn,
    )
    print(r)

    print("\n=== Stage 2: Profitability ===")
    r = run_profitability(db, rules_ctx)
    print(r)

    print("\n=== Stage 3: Risk ===")
    r = run_risk(db, rules_ctx)
    print(r)

    print("\n=== Stage 4: Strategy ===")
    r = run_strategy(db, rules_ctx)
    print(r)

    print("\n=== Stage 5: Reporting ===")
    r = run_reporting(db, rules_ctx)
    print(f"Report written to: {r['report_dir']}")
    print(f"Shortlisted: {r['shortlisted']} of {r['total_assessed']} assessed")


if __name__ == "__main__":
    main()
