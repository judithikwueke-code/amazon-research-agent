# Amazon Product Research Agent

**Research only. No connection to any Amazon Seller account.**

This tool researches Amazon product opportunities using public and licensed
data sources. It does not list products, manage inventory, set prices, or
interact with Amazon Seller Central in any way.

## Governing document

**[COMPLIANCE_RULES.md](COMPLIANCE_RULES.md) is the constitution for this project.**
Every agent run loads and validates that file before doing anything else.
If you are unsure whether an action is permitted, the rules file is the
authoritative reference.

## Setup

```bash
cp .env.example .env
# Edit .env — use API credentials registered to accounts with NO link to your
# Seller Central account (see COMPLIANCE_RULES.md Rule 1.4)

pip install -r requirements.txt
```

## Running the pipeline

Scripts for running individual agents and the full pipeline end-to-end are
in `scripts/`. See the header comments in each script for usage.

## Seeding candidates

Add ASINs or Amazon product URLs to `inputs/manual_seed.txt`, one per line.
Lines beginning with `#` are treated as comments.

## Outputs

Reports are written to `outputs/reports/`. Run audit logs are written to
`logs/`. Both directories are excluded from source control.
