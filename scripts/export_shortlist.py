#!/usr/bin/env python3
"""
CLI entry point: export the current shortlist from the database to CSV/JSON.

Usage:
    python scripts/export_shortlist.py [--db PATH] [--format csv|json] [--out PATH]
"""
import argparse
import csv
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from core.db import init_db, get_shortlist
from core.rules_loader import load_rules


def main() -> None:
    parser = argparse.ArgumentParser(description="Export shortlist from database.")
    parser.add_argument("--db", type=Path, default=None)
    parser.add_argument("--format", choices=["csv", "json"], default="csv")
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args()

    load_rules()  # abort if rules file missing

    db = init_db(args.db)
    records = get_shortlist(db)

    if not records:
        print("No shortlisted candidates found.")
        return

    rows = [r.model_dump() for r in records]

    if args.format == "json":
        output = json.dumps(rows, indent=2, default=str)
        if args.out:
            args.out.write_text(output, encoding="utf-8")
            print(f"Exported {len(rows)} records to {args.out}")
        else:
            print(output)
    else:
        if args.out:
            with open(args.out, "w", newline="", encoding="utf-8") as f:
                writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
                writer.writeheader()
                writer.writerows(rows)
            print(f"Exported {len(rows)} records to {args.out}")
        else:
            writer = csv.DictWriter(sys.stdout, fieldnames=list(rows[0].keys()))
            writer.writeheader()
            writer.writerows(rows)


if __name__ == "__main__":
    main()
