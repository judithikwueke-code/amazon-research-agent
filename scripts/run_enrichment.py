#!/usr/bin/env python3
"""
CLI entry point: run the enrichment agent.

Usage:
    python scripts/run_enrichment.py [--marketplace MARKETPLACE] [--db PATH]

Requires KEEPA_API_KEY, PAAPI_ACCESS_KEY, PAAPI_SECRET_KEY, PAAPI_PARTNER_TAG in .env.
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from dotenv import load_dotenv

load_dotenv()

from core.db import init_db
from core.rules_loader import load_rules
from agents.enrichment import run_enrichment


def main() -> None:
    parser = argparse.ArgumentParser(description="Run enrichment agent.")
    parser.add_argument("--marketplace", default="amazon.co.uk")
    parser.add_argument("--db", type=Path, default=None)
    args = parser.parse_args()

    rules_ctx = load_rules()
    db = init_db(args.db)

    result = run_enrichment(db=db, rules_ctx=rules_ctx, marketplace=args.marketplace)
    print(f"Enrichment complete: {result}")


if __name__ == "__main__":
    main()
