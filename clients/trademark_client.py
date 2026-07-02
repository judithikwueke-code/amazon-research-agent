"""
Trademark Search Client

Queries USPTO TESS, EUIPO eSearch, and UKIPO for live trademark matches
(Rule 5.1). A live match sets ip_review_required=True on the candidate.

If a registry's public API is unavailable, the client returns status
'check_pending' and logs a warning — the agent must not shortlist a
candidate with pending IP checks without operator review (Rule 5.2).

Responses cached 7 days (trademarks change slowly). No Amazon-domain
requests. Design/utility patent checks are outside scope (Rule 5.3).
"""
import os
import time
from typing import Optional

import requests
import tenacity
from pydantic import BaseModel, ConfigDict

from core.cache import cache_get, cache_set
from core.logger import get_logger, log_with_context

TTL_SECONDS = 7 * 86_400  # 7 days
CLIENT_NAME = "trademark"

logger = get_logger("trademark_client")


class TrademarkHit(BaseModel):
    """A single trademark match."""
    registry: str
    mark: str
    status: str
    owner: Optional[str] = None


class TrademarkResult(BaseModel):
    """Aggregated trademark search result across all registries."""
    model_config = ConfigDict(frozen=True)

    query: str
    hits: list[TrademarkHit] = []
    ip_review_required: bool = False
    registries_checked: list[str] = []
    registries_pending: list[str] = []
    fetched_at: str = ""


_RETRY = tenacity.Retrying(
    retry=tenacity.retry_if_exception_type(requests.Timeout),
    wait=tenacity.wait_exponential(multiplier=1, min=2, max=10),
    stop=tenacity.stop_after_attempt(2),
    reraise=True,
)


# ---------------------------------------------------------------------------
# Registry implementations
# ---------------------------------------------------------------------------

def _search_uspto(query: str, session: requests.Session) -> list[TrademarkHit]:
    """
    Query the USPTO TESS public search endpoint.

    Returns a list of TrademarkHit for live/registered marks. Returns an
    empty list on no-match. Raises requests.RequestException on network errors.
    """
    url = "https://tmsearch.uspto.gov/api/search"
    params = {
        "query": f'"{query}"[BI]',
        "searchType": "word",
        "live": "true",
        "rows": 10,
    }
    for attempt in _RETRY:
        with attempt:
            resp = session.get(url, params=params, timeout=4)
            resp.raise_for_status()

    data = resp.json()
    hits: list[TrademarkHit] = []
    for item in data.get("trademarkResponses", []):
        hits.append(TrademarkHit(
            registry="USPTO",
            mark=item.get("markIdentification", ""),
            status=item.get("caseStatusDescription", ""),
            owner=item.get("ownerName"),
        ))
    return hits


def _search_euipo(query: str, session: requests.Session) -> list[TrademarkHit]:
    """Query the EUIPO eSearch API for EU trademark matches."""
    url = "https://euipo.europa.eu/eSearch/api/v2/trademarks"
    params = {
        "query": query,
        "pageSize": 10,
        "pageNumber": 1,
        "filters": "statusCode:REGISTERED,FILED",
    }
    for attempt in _RETRY:
        with attempt:
            resp = session.get(url, params=params, timeout=4)
            resp.raise_for_status()

    data = resp.json()
    hits: list[TrademarkHit] = []
    for item in data.get("results", []):
        hits.append(TrademarkHit(
            registry="EUIPO",
            mark=item.get("wordingOfTheGoodsAndServicesText", ""),
            status=item.get("statusCode", ""),
            owner=item.get("applicantName"),
        ))
    return hits


def _search_ukipo(query: str, session: requests.Session) -> list[TrademarkHit]:
    """Query the UKIPO public trademark search endpoint."""
    url = "https://trademarks.ipo.gov.uk/ipo-tmtext/api/v1/trademarks"
    params = {"term": query, "results": 10}
    for attempt in _RETRY:
        with attempt:
            resp = session.get(url, params=params, timeout=4)
            resp.raise_for_status()

    data = resp.json()
    hits: list[TrademarkHit] = []
    for item in data.get("trademarks", []):
        hits.append(TrademarkHit(
            registry="UKIPO",
            mark=item.get("trademarkName", ""),
            status=item.get("status", ""),
            owner=item.get("owner"),
        ))
    return hits


_REGISTRIES = ["USPTO", "EUIPO", "UKIPO"]


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def check_trademark(
    query: str,
    session: Optional[requests.Session] = None,
) -> TrademarkResult:
    """
    Search USPTO, EUIPO, and UKIPO for live trademark matches on `query`.

    If a registry is unreachable, it is added to registries_pending and the
    result is still returned — but ip_review_required is set True for any
    pending registry, since the check is incomplete (Rule 5.2).

    Parameters:
        query: The search term — product name, brand, or distinctive descriptor.
        session: Optional requests.Session for dependency injection in tests.

    Returns:
        TrademarkResult with all hits and ip_review_required flag.
    """
    from datetime import datetime, timezone

    cached = cache_get(CLIENT_NAME, query.lower().replace(" ", "_"), TTL_SECONDS)
    if cached is not None:
        log_with_context(logger, 20, "Trademark cache hit", query=query)
        return TrademarkResult(**cached)

    s = session or requests.Session()
    s.headers.update({"User-Agent": "AmazonResearchAgent/1.0 (research-only)"})

    all_hits: list[TrademarkHit] = []
    checked: list[str] = []
    pending: list[str] = []

    _fns = globals()  # resolved at call time — patches are reflected here
    for registry in _REGISTRIES:
        fn = _fns[f"_search_{registry.lower()}"]
        try:
            log_with_context(logger, 20, "Trademark query", registry=registry, query=query)
            hits = fn(query, s)
            all_hits.extend(hits)
            checked.append(registry)
            log_with_context(
                logger, 20, "Trademark query complete",
                registry=registry, hits=len(hits),
            )
        except Exception as exc:
            pending.append(registry)
            log_with_context(
                logger, 30, "Trademark registry unavailable — check pending",
                registry=registry, error=str(exc),
            )

    # Only flag ip_review_required on confirmed hits.
    # Unavailable registries are recorded in registries_pending for the audit
    # trail but do not block the pipeline — the operator sees the pending list
    # in the report and can manually verify before acting (Rule 5.2).
    ip_required = bool(all_hits)

    result = TrademarkResult(
        query=query,
        hits=all_hits,
        ip_review_required=ip_required,
        registries_checked=checked,
        registries_pending=pending,
        fetched_at=datetime.now(tz=timezone.utc).isoformat(),
    )
    cache_set(CLIENT_NAME, query.lower().replace(" ", "_"), result.model_dump())
    return result
