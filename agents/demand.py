"""
Demand Agent

Estimates real demand depth for each candidate by analysing BSR trajectory,
price history, and sales velocity signals sourced from Keepa, cross-referenced
with Google Trends search-interest data from trends_client.

Produces per-candidate signals including:
  - Estimated monthly unit sales (BSR-to-units conversion per category)
  - Market size estimate (aggregate units across top N competing listings)
  - Seasonality profile (peak months, trough months, trend direction)
  - Demand stability score (variance in BSR over trailing 12 months)

Flags thin markets where estimated demand is insufficient to support a new
entrant at the configured minimum monthly revenue threshold
(config/thresholds.yaml).

All demand estimates are clearly labelled as estimates derived from proxies,
not verified sales figures, in all output and reports.
"""
