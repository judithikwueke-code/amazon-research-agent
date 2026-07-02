"""
Google Trends Client

Wraps pytrends to fetch 12-month search interest, geographic spread, and
rising related queries (Rule 2.5). Communicates only with trends.google.com.
Responses cached 24 h. No Amazon-domain requests.
"""
import time
from typing import Optional

from pytrends.request import TrendReq
from pydantic import BaseModel, ConfigDict

from core.cache import cache_get, cache_set
from core.logger import get_logger, log_with_context

TTL_SECONDS = 86_400
CLIENT_NAME = "trends"
_POLITE_DELAY = 1.5  # seconds between requests to avoid Google rate limits

logger = get_logger("trends_client")


class TrendsSignal(BaseModel):
    """Google Trends demand signal for a set of search terms."""
    model_config = ConfigDict(frozen=True)

    search_terms: list[str]
    geo: str
    interest_over_time: list[int]
    peak_month_index: Optional[int] = None
    trough_month_index: Optional[int] = None
    geographic_spread: dict[str, int] = {}
    rising_related_queries: list[str] = []
    fetched_at: str = ""


def _cache_key(search_terms: list[str], geo: str) -> str:
    normalised = "_".join(sorted(t.lower().replace(" ", "+") for t in search_terms))
    return f"{geo}_{normalised}"


def _build_signal(search_terms: list[str], geo: str, pytrends: TrendReq) -> TrendsSignal:
    from datetime import datetime, timezone

    pytrends.build_payload(search_terms, timeframe="today 12-m", geo=geo)
    time.sleep(_POLITE_DELAY)

    interest_df = pytrends.interest_over_time()
    if interest_df is not None and not interest_df.empty:
        col = search_terms[0]
        if col in interest_df.columns:
            series = interest_df[col].tolist()
        else:
            series = interest_df.iloc[:, 0].tolist()
    else:
        series = []

    peak_idx = series.index(max(series)) if series else None
    trough_idx = series.index(min(series)) if series else None

    geo_df = pytrends.interest_by_region(resolution="COUNTRY", inc_low_vol=False)
    geo_spread: dict[str, int] = {}
    if geo_df is not None and not geo_df.empty:
        col = search_terms[0] if search_terms[0] in geo_df.columns else geo_df.columns[0]
        geo_spread = geo_df[col].to_dict()

    rising: list[str] = []
    try:
        related = pytrends.related_queries()
        if related and search_terms[0] in related:
            rising_df = related[search_terms[0]].get("rising")
            if rising_df is not None and not rising_df.empty:
                rising = rising_df["query"].tolist()[:10]
    except Exception:
        pass

    return TrendsSignal(
        search_terms=search_terms,
        geo=geo,
        interest_over_time=series,
        peak_month_index=peak_idx,
        trough_month_index=trough_idx,
        geographic_spread={str(k): int(v) for k, v in geo_spread.items()},
        rising_related_queries=rising,
        fetched_at=datetime.now(tz=timezone.utc).isoformat(),
    )


def get_demand_signal(
    search_terms: list[str],
    geo: str = "GB",
    pytrends_instance: Optional[TrendReq] = None,
) -> TrendsSignal:
    """
    Return 12-month Google Trends interest, geographic spread, and rising queries.

    Parameters:
        search_terms: Up to 5 search terms (Google Trends limit).
        geo: ISO country code, e.g. 'GB', 'US'.
        pytrends_instance: Override for dependency injection in tests.

    Returns:
        TrendsSignal with interest series, peaks, and related rising queries.
    """
    if not search_terms:
        raise ValueError("At least one search term is required.")
    if len(search_terms) > 5:
        raise ValueError("Google Trends accepts at most 5 search terms.")

    key = _cache_key(search_terms, geo)
    cached = cache_get(CLIENT_NAME, key, TTL_SECONDS)
    if cached is not None:
        log_with_context(logger, 20, "Trends cache hit", terms=search_terms, geo=geo)
        return TrendsSignal(**cached)

    pt = pytrends_instance or TrendReq(hl="en-GB", tz=0)
    log_with_context(logger, 20, "Trends API request", terms=search_terms, geo=geo)

    signal = _build_signal(search_terms, geo, pt)
    cache_set(CLIENT_NAME, key, signal.model_dump())
    log_with_context(logger, 20, "Trends response cached", terms=search_terms)
    return signal
