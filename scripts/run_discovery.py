#!/usr/bin/env python3
"""
CLI entry point: run the discovery agent.

Modes
-----
  manual      Read inputs/manual_seed.txt and insert ASINs (default).
  keepa       Pull Best Sellers + Movers & Shakers from Keepa for every
              approved category that has a keepa_category_id.
  rainforest  Pull Best Sellers from Rainforest API (no Keepa account needed).
              Uses the same keepa_category_id browse node IDs from config.
  keyword     Search PA-API for each term in inputs/search_terms.txt.
  all         Run manual + rainforest + keyword in sequence (Keepa-free default).
  all-keepa   Run manual + keepa + keyword in sequence.

Usage:
    python scripts/run_discovery.py [--mode MODE] [--marketplace MARKETPLACE] [--db PATH]
    python scripts/run_discovery.py --mode manual [--seed PATH]
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from dotenv import load_dotenv
load_dotenv()

from core.db import init_db
from core.rules_loader import load_rules
from agents.discovery import (
    run_discovery,
    run_keepa_discovery,
    run_rainforest_discovery,
    run_keyword_discovery,
)

VALID_MODES = ("manual", "keepa", "rainforest", "keyword", "all", "all-keepa")


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the discovery agent.")
    parser.add_argument(
        "--mode",
        choices=VALID_MODES,
        default="manual",
        help="Discovery mode (default: manual)",
    )
    parser.add_argument(
        "--seed",
        type=Path,
        default=None,
        help="Path to seed file — only used in 'manual' and 'all' modes",
    )
    parser.add_argument(
        "--terms",
        type=Path,
        default=None,
        help="Path to search terms file — only used in 'keyword' and 'all' modes",
    )
    parser.add_argument(
        "--marketplace",
        default="amazon.co.uk",
        help="Amazon marketplace identifier (default: amazon.co.uk)",
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=None,
        help="Override database path",
    )
    args = parser.parse_args()

    rules_ctx = load_rules()  # aborts if file missing or tampered
    db = init_db(args.db)

    run_manual = args.mode in ("manual", "all", "all-keepa")
    run_keepa = args.mode in ("keepa", "all-keepa")
    run_rainforest = args.mode in ("rainforest", "all")
    run_keyword = args.mode in ("keyword", "all", "all-keepa")

    if run_manual:
        result = run_discovery(
            db=db,
            rules_ctx=rules_ctx,
            seed_file=args.seed,
            marketplace=args.marketplace,
        )
        print(f"Manual discovery:      {result}")

    if run_rainforest:
        result = run_rainforest_discovery(
            db=db,
            rules_ctx=rules_ctx,
            marketplace=args.marketplace,
        )
        print(f"Rainforest discovery:  {result}")

    if run_keepa:
        result = run_keepa_discovery(
            db=db,
            rules_ctx=rules_ctx,
            marketplace=args.marketplace,
        )
        print(f"Keepa discovery:       {result}")

    if run_keyword:
        result = run_keyword_discovery(
            db=db,
            rules_ctx=rules_ctx,
            search_terms_file=args.terms,
            marketplace=args.marketplace,
        )
        print(f"Keyword discovery:     {result}")


if __name__ == "__main__":
    main()
