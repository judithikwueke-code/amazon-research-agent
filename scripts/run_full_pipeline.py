#!/usr/bin/env python3
"""
CLI entry point: run the full research pipeline end-to-end.

Stages: discovery → enrichment → profitability → risk → strategy → reporting.

Usage:
    python scripts/run_full_pipeline.py [--seed PATH] [--marketplace MARKETPLACE] [--db PATH]
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from dotenv import load_dotenv

load_dotenv()

from core.db import init_db
from core.rules_loader import load_rules
from agents.discovery import run_discovery
from agents.enrichment import run_enrichment
from agents.profitability import run_profitability
from agents.risk import run_risk
from agents.strategy import run_strategy
from agents.reporting import run_reporting


def main() -> None:
    parser = argparse.ArgumentParser(description="Run full research pipeline.")
    parser.add_argument("--seed", type=Path, default=None)
    parser.add_argument("--marketplace", default="amazon.co.uk")
    parser.add_argument("--db", type=Path, default=None)
    args = parser.parse_args()

    rules_ctx = load_rules()
    db = init_db(args.db)

    print("=== Stage 1: Discovery ===")
    r = run_discovery(db, rules_ctx, seed_file=args.seed, marketplace=args.marketplace)
    print(r)

    print("\n=== Stage 2: Enrichment ===")
    r = run_enrichment(db, rules_ctx, marketplace=args.marketplace)
    print(r)

    print("\n=== Stage 3: Profitability ===")
    r = run_profitability(db, rules_ctx)
    print(r)

    print("\n=== Stage 4: Risk ===")
    r = run_risk(db, rules_ctx)
    print(r)

    print("\n=== Stage 5: Strategy ===")
    r = run_strategy(db, rules_ctx)
    print(r)

    print("\n=== Stage 6: Reporting ===")
    r = run_reporting(db, rules_ctx)
    print(f"Report written to: {r['report_dir']}")
    print(f"Shortlisted candidates: {r['shortlisted']}")


if __name__ == "__main__":
    main()
