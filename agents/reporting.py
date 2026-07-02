"""
Reporting Agent

Assembles the final shortlist with composite ranking, diversification limits
(max 5 per sub-category, max 60% per strategy), and writes markdown + CSV
output to outputs/reports/. Includes the full audit footer with config hashes.
Patent search reminder included for every private-label candidate (Rule 5.3).
Logs are written per Rule 8.1; gross margin is never labelled net (Rule 7.4).
"""
import csv
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import sqlite_utils

from core.db import (
    EnrichmentRecord, ProfitabilityRecord, RiskRecord, StrategyRecord, ShortlistRecord,
    get_candidates_by_status, get_enrichment, get_profitability, get_risk, get_strategy,
    update_candidate_status, upsert_shortlist, get_shortlist,
)
from core.logger import get_logger, log_with_context
from core.rules_loader import RulesContext, verify_rules_integrity

logger = get_logger("reporting")

_CONFIG_ROOT = Path(__file__).parent.parent / "config"
_OUTPUTS_DIR = Path(__file__).parent.parent / "outputs" / "reports"

_MAX_PER_SUBCATEGORY = 5
_MAX_STRATEGY_PCT = 0.60


def _composite_score(
    profitability: ProfitabilityRecord,
    risk: RiskRecord,
    strategy: StrategyRecord,
) -> float:
    margin = profitability.net_margin_midpoint or 0
    risk_penalty = risk.composite_risk_score or 0.5
    strat_score = strategy.strategy_score or 0
    return round((margin * 0.40 + (1 - risk_penalty) * 0.35 + strat_score * 0.25), 4)


def _config_hash(config_root: Path, filename: str) -> str:
    path = config_root / filename
    if not path.exists():
        return "file_missing"
    content = path.read_text(encoding="utf-8")
    return hashlib.sha256(content.encode()).hexdigest()[:16]


def _build_candidate_rows(
    db: sqlite_utils.Database,
    config_root: Path,
) -> list[dict]:
    """Score and collect all 'decided' candidates."""
    rows = []
    for candidate in get_candidates_by_status(db, "decided"):
        asin = candidate.asin
        enrichment = get_enrichment(db, asin)
        profitability = get_profitability(db, asin)
        risk = get_risk(db, asin)
        strategy = get_strategy(db, asin)

        if not all([enrichment, profitability, risk, strategy]):
            continue
        if strategy.strategy == "none":
            continue

        score = _composite_score(profitability, risk, strategy)
        rows.append({
            "asin": asin,
            "title": enrichment.title or "",
            "brand": enrichment.brand or "",
            "category": enrichment.category_path or "",
            "strategy": strategy.strategy,
            "composite_score": score,
            "net_margin_mid": profitability.net_margin_midpoint,
            "net_margin_low": profitability.net_margin_low,
            "net_margin_high": profitability.net_margin_high,
            "sale_price": profitability.sale_price,
            "cogs_estimated": profitability.cogs_estimated,
            "verdict": risk.verdict,
            "ip_review_required": enrichment.ip_review_required,
            "risk_score": risk.composite_risk_score,
            "strategy_score": strategy.strategy_score,
            "capital_low": strategy.capital_range_low,
            "capital_high": strategy.capital_range_high,
            "rationale": strategy.rationale,
            "below_margin_threshold": profitability.below_margin_threshold,
        })

    rows.sort(key=lambda r: r["composite_score"], reverse=True)
    return rows


def _apply_diversification(rows: list[dict]) -> list[dict]:
    """
    Enforce diversification limits:
      - No more than _MAX_PER_SUBCATEGORY candidates from the same category.
      - No more than _MAX_STRATEGY_PCT of the final list from one strategy.
    """
    cat_counts: dict[str, int] = {}
    strategy_counts: dict[str, int] = {}
    selected = []

    for row in rows:
        cat = row["category"]
        strat = row["strategy"]
        if cat_counts.get(cat, 0) >= _MAX_PER_SUBCATEGORY:
            continue
        total = len(selected)
        if total > 0 and (strategy_counts.get(strat, 0) + 1) / (total + 1) > _MAX_STRATEGY_PCT:
            continue
        cat_counts[cat] = cat_counts.get(cat, 0) + 1
        strategy_counts[strat] = strategy_counts.get(strat, 0) + 1
        selected.append(row)

    return selected


def _write_markdown(rows: list[dict], run_ts: str, config_root: Path, rules_ctx: RulesContext) -> str:
    lines = [
        f"# Amazon Research Report — {run_ts}",
        "",
        "> **Research only.** This report does not represent a go/no-go decision.",
        "> The operator must review and approve each candidate before taking any action.",
        "> Final decisions, supplier outreach, and listing actions are the operator's responsibility.",
        "",
        "---",
        "",
        f"## Shortlist ({len(rows)} candidates)",
        "",
    ]

    for i, row in enumerate(rows, 1):
        margin_pct = f"{row['net_margin_mid'] * 100:.1f}%" if row["net_margin_mid"] else "n/a"
        low = f"{row['net_margin_low'] * 100:.1f}%" if row["net_margin_low"] else "n/a"
        high = f"{row['net_margin_high'] * 100:.1f}%" if row["net_margin_high"] else "n/a"
        lines += [
            f"### {i}. {row['title'] or row['asin']}",
            f"**ASIN:** {row['asin']} | **Brand:** {row['brand']} | **Category:** {row['category']}",
            f"**Strategy:** {row['strategy'].replace('_', ' ').title()} | "
            f"**Score:** {row['composite_score']:.3f} | **Verdict:** {row['verdict']}",
            f"**Net margin (midpoint):** {margin_pct} (range: {low}–{high})",
            f"> *Net margin includes: COGS, referral fee, FBA fee, storage, "
            f"shipping, returns buffer, PPC buffer, VAT. This is NOT gross margin.*",
            f"**Capital range:** £{row['capital_low']:,.0f}–£{row['capital_high']:,.0f}",
            "",
        ]

        if row.get("cogs_estimated"):
            lines.append("⚠️ **COGS estimated** — verify actual supplier cost before acting on margin figures.")
            lines.append("")

        if row.get("ip_review_required"):
            lines.append("🔴 **IP REVIEW REQUIRED** — live trademark match detected. "
                         "Operator must confirm authorisation before shortlisting (Rule 5.2).")
            lines.append("")

        if row["strategy"] == "private_label":
            lines.append("📋 **Patent search reminder** — manual design and utility patent search "
                         "required before proceeding with any private-label candidate (Rule 5.3).")
            lines.append("")

        if row.get("below_margin_threshold"):
            lines.append("⚠️ Below margin threshold — deprioritised.")
            lines.append("")

        lines.append(f"**Rationale:** {row['rationale']}")
        lines.append("")
        lines.append("---")
        lines.append("")

    # Audit footer
    fee_hash = _config_hash(config_root, "fba_fees.yaml")
    thresh_hash = _config_hash(config_root, "thresholds.yaml")
    cat_hash = _config_hash(config_root, "approved_categories.yaml")
    strat_hash = _config_hash(config_root, "strategy_preferences.yaml")

    lines += [
        "## Audit Footer",
        "",
        f"| Item | Value |",
        f"|------|-------|",
        f"| Run timestamp | {run_ts} |",
        f"| Rules version | {rules_ctx.version} |",
        f"| Rules hash | {rules_ctx.content_hash[:16]}… |",
        f"| fba_fees.yaml hash | {fee_hash} |",
        f"| thresholds.yaml hash | {thresh_hash} |",
        f"| approved_categories.yaml hash | {cat_hash} |",
        f"| strategy_preferences.yaml hash | {strat_hash} |",
        "",
        "> Logs retained 12 months in logs/ to demonstrate research was decoupled from seller account (Rule 8.3).",
        "",
    ]

    return "\n".join(lines)


def _write_csv(rows: list[dict], path: Path) -> None:
    if not rows:
        return
    fields = list(rows[0].keys())
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def run_reporting(
    db: sqlite_utils.Database,
    rules_ctx: RulesContext,
    config_root: Path | None = None,
    output_dir: Path | None = None,
) -> dict:
    """
    Rank, diversify, and write the final shortlist report.

    Writes to outputs/reports/<YYYYMMDD_HHMM>/:
      - shortlist.md — ranked markdown report with audit footer
      - shortlist.csv — machine-readable CSV

    Advances shortlisted candidates to 'shortlisted' status.

    Returns:
        Dict with keys: shortlisted, total_assessed, report_dir.
    """
    verify_rules_integrity(rules_ctx)

    root = config_root or _CONFIG_ROOT
    out_base = output_dir or _OUTPUTS_DIR
    run_ts = datetime.now(tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    report_dir = out_base / run_ts.replace(":", "").replace("-", "")[:13]
    report_dir.mkdir(parents=True, exist_ok=True)

    all_rows = _build_candidate_rows(db, root)
    selected = _apply_diversification(all_rows)

    for rank, row in enumerate(selected, 1):
        rec = ShortlistRecord(
            asin=row["asin"],
            rank=rank,
            composite_score=row["composite_score"],
            strategy=row["strategy"],
            added_at=datetime.now(tz=timezone.utc).isoformat(),
        )
        upsert_shortlist(db, rec)
        update_candidate_status(db, row["asin"], "shortlisted")

    md = _write_markdown(selected, run_ts, root, rules_ctx)
    (report_dir / "shortlist.md").write_text(md, encoding="utf-8")
    _write_csv(selected, report_dir / "shortlist.csv")

    log_with_context(
        logger, 20, "Report written",
        shortlisted=len(selected), total_assessed=len(all_rows),
        report_dir=str(report_dir),
    )

    summary = {
        "shortlisted": len(selected),
        "total_assessed": len(all_rows),
        "report_dir": str(report_dir),
    }
    return summary
