"""
Keepa API Client

Wraps the keepa Python library to fetch historical BSR, price, and sales
data. Rate-limited (Rule 3.2), exponential-backoff on errors (Rule 3.1),
all requests logged (Rule 3.3), responses cached 24 h (cache/).

Never contacts amazon.com — communicates with api.keepa.com only.
No Seller Central, SP-API, or MWS interaction of any kind.
"""
import os
from datetime import datetime, timezone
from typing import Optional

import keepa
import tenacity
from pydantic import BaseModel, ConfigDict

from core.cache import cache_get, cache_set
from core.logger import get_logger, log_with_context

TTL_SECONDS = 86_400        # 24 hours — product detail
TTL_BEST_SELLERS = 21_600  # 6 hours — best sellers rotate slowly
TTL_MOVERS_SHAKERS = 10_800  # 3 hours — movers change faster
CLIENT_NAME = "keepa"

logger = get_logger("keepa_client")

# Keepa domain IDs for supported marketplaces
_DOMAIN_MAP = {
    "amazon.co.uk": 2,
    "amazon.com": 1,
    "amazon.de": 3,
    "amazon.fr": 4,
    "amazon.co.jp": 5,
    "amazon.ca": 6,
    "amazon.it": 8,
    "amazon.es": 9,
}


# ---------------------------------------------------------------------------
# Output model
# ---------------------------------------------------------------------------

class KeepaProduct(BaseModel):
    """Normalised Keepa product data. All time-series are integer arrays."""
    model_config = ConfigDict(frozen=True)

    asin: str
    marketplace: str
    title: Optional[str] = None
    brand: Optional[str] = None
    category_path: Optional[str] = None
    current_bsr: Optional[int] = None
    bsr_history_90d: list[int] = []
    bsr_history_365d: list[int] = []
    price_history: list[int] = []
    sales_rank_drops_30d: Optional[int] = None
    fba_seller_count: Optional[int] = None
    fbm_seller_count: Optional[int] = None
    amazon_is_seller: bool = False
    review_count: Optional[int] = None
    review_count_history: list[int] = []
    listing_age_days: Optional[int] = None
    dimensions: Optional[dict] = None
    weight_kg: Optional[float] = None
    fetched_at: str = ""


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _domain_id(marketplace: str) -> int:
    domain = _DOMAIN_MAP.get(marketplace)
    if domain is None:
        raise ValueError(
            f"Unsupported marketplace '{marketplace}'. "
            f"Supported: {sorted(_DOMAIN_MAP)}"
        )
    return domain


def _bsr_series(product: dict, days: int) -> list[int]:
    """
    Extract the trailing `days` worth of BSR data points from a Keepa product dict.

    Keepa BSR arrays pair [unix_minutes, bsr_value, ...]. We take the value
    elements only, then return the last `days` entries.
    """
    raw = product.get("salesRanks", {})
    if not raw:
        return []
    # salesRanks is a dict keyed by category node id; pick the first available
    for v in raw.values():
        if isinstance(v, list) and len(v) >= 2:
            values = v[1::2]  # every second element starting at index 1
            return values[-days:]
    return []


def _price_series(product: dict, days: int = 365) -> list[int]:
    """Extract trailing price data points (in pence/cents) from NEW offers."""
    csv = product.get("csv", [])
    new_prices = csv[1] if len(csv) > 1 and csv[1] else []
    if not new_prices:
        return []
    values = [v for v in new_prices[1::2] if v and v > 0]
    return values[-days:]


def _review_history(product: dict, days: int = 365) -> list[int]:
    csv = product.get("csv", [])
    reviews = csv[16] if len(csv) > 16 and csv[16] else []
    if not reviews:
        return []
    return reviews[1::2][-days:]


def _listing_age_days(product: dict) -> Optional[int]:
    listed = product.get("listedSince")
    if not listed:
        return None
    try:
        listed_dt = datetime.fromtimestamp(listed * 60, tz=timezone.utc)
        return (datetime.now(tz=timezone.utc) - listed_dt).days
    except (TypeError, OSError):
        return None


def _count_rank_drops(bsr_series: list[int]) -> int:
    """Count how many times BSR improved (dropped) in the series."""
    if len(bsr_series) < 2:
        return 0
    return sum(1 for a, b in zip(bsr_series, bsr_series[1:]) if b < a)


def _normalise(asin: str, marketplace: str, product: dict) -> KeepaProduct:
    bsr_365 = _bsr_series(product, 365)
    bsr_90 = bsr_365[-90:] if len(bsr_365) >= 90 else bsr_365

    stats = product.get("stats", {}) or {}
    current_bsr = bsr_365[-1] if bsr_365 else None

    dims = None
    if all(k in product for k in ("packageLength", "packageWidth", "packageHeight")):
        dims = {
            "length_mm": product.get("packageLength"),
            "width_mm": product.get("packageWidth"),
            "height_mm": product.get("packageHeight"),
        }

    weight_g = product.get("packageWeight")
    weight_kg = weight_g / 1000.0 if weight_g else None

    review_history = _review_history(product)
    review_count = review_history[-1] if review_history else product.get("reviewCount")

    category_tree = product.get("categoryTreeName")
    category_path = " > ".join(category_tree) if isinstance(category_tree, list) else category_tree

    fba_count = stats.get("buyBoxSellerCountFBA")
    fbm_count = stats.get("buyBoxSellerCountFBM")
    amazon_seller = bool(product.get("isAmazonSeller"))

    return KeepaProduct(
        asin=asin,
        marketplace=marketplace,
        title=product.get("title"),
        brand=product.get("brand"),
        category_path=category_path,
        current_bsr=current_bsr,
        bsr_history_90d=bsr_90,
        bsr_history_365d=bsr_365,
        price_history=_price_series(product),
        sales_rank_drops_30d=_count_rank_drops(bsr_365[-30:]),
        fba_seller_count=fba_count,
        fbm_seller_count=fbm_count,
        amazon_is_seller=amazon_seller,
        review_count=review_count,
        review_count_history=review_history,
        listing_age_days=_listing_age_days(product),
        dimensions=dims,
        weight_kg=weight_kg,
        fetched_at=datetime.now(tz=timezone.utc).isoformat(),
    )


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def _fetch_from_keepa(api_key: str, asin: str, domain: int) -> dict:
    """Internal: bare Keepa API call — callers apply retry logic."""
    api = keepa.Keepa(api_key)
    products = api.query([asin], domain=domain, history=True, buybox=True, rating=True)
    if not products:
        raise ValueError(f"Keepa returned no data for ASIN {asin}")
    return products[0]


def _fetch_best_sellers(api_key: str, category_id: int, domain: int) -> list[str]:
    """Internal: Keepa best_sellers_query(query_type=0) — callers apply retry."""
    api = keepa.Keepa(api_key)
    result = api.best_sellers_query(category_id, domain=domain, query_type=0)
    return list(result) if result else []


def _fetch_movers_shakers(api_key: str, category_id: int, domain: int) -> list[str]:
    """Internal: Keepa best_sellers_query(query_type=1) — callers apply retry."""
    api = keepa.Keepa(api_key)
    result = api.best_sellers_query(category_id, domain=domain, query_type=1)
    return list(result) if result else []


_RETRY = tenacity.Retrying(
    retry=tenacity.retry_if_exception_type(Exception),
    wait=tenacity.wait_exponential(multiplier=1, min=4, max=60),
    stop=tenacity.stop_after_attempt(4),
    reraise=True,
)


def get_product_data(
    asin: str,
    marketplace: str = "amazon.co.uk",
    api_key: str | None = None,
) -> KeepaProduct:
    """
    Fetch normalised product data from Keepa, using the cache when available.

    Parameters:
        asin: 10-character Amazon ASIN.
        marketplace: Amazon marketplace identifier.
        api_key: Keepa API key. Defaults to KEEPA_API_KEY env var.

    Returns:
        KeepaProduct with BSR, price, review, and listing data.

    Raises:
        ValueError: Unsupported marketplace, or Keepa returned no data.
        tenacity.RetryError: All retry attempts exhausted on network/rate errors.
    """
    key = f"{asin}_{marketplace}"
    cached = cache_get(CLIENT_NAME, key, TTL_SECONDS)
    if cached is not None:
        log_with_context(
            logger, 20, "Keepa cache hit",
            asin=asin, marketplace=marketplace,
        )
        return KeepaProduct(**cached)

    resolved_key = api_key or os.environ.get("KEEPA_API_KEY", "")
    if not resolved_key:
        raise EnvironmentError(
            "KEEPA_API_KEY not set. Add it to .env and never commit the key."
        )

    domain = _domain_id(marketplace)

    log_with_context(
        logger, 20, "Keepa API request",
        asin=asin, marketplace=marketplace, domain=domain,
    )

    for attempt in _RETRY:
        with attempt:
            raw = _fetch_from_keepa(resolved_key, asin, domain)
    product = _normalise(asin, marketplace, raw)

    cache_set(CLIENT_NAME, key, product.model_dump())
    log_with_context(
        logger, 20, "Keepa API response cached",
        asin=asin, ttl_seconds=TTL_SECONDS,
    )
    return product


def get_best_sellers(
    category_id: int,
    marketplace: str = "amazon.co.uk",
    limit: int = 100,
    api_key: str | None = None,
) -> list[str]:
    """
    Return up to `limit` ASINs from Keepa Best Sellers for a category.

    Cached for 6 hours (best sellers rotate slowly). Source tagged
    'keepa_best_sellers' by the discovery agent (Rule 8.1).

    Parameters:
        category_id: Keepa category node ID (see config/approved_categories.yaml).
        marketplace: Amazon marketplace identifier.
        limit: Maximum number of ASINs to return.
        api_key: Keepa API key; defaults to KEEPA_API_KEY env var.
    """
    key = f"best_sellers_{category_id}_{marketplace}"
    cached = cache_get(CLIENT_NAME, key, TTL_BEST_SELLERS)
    if cached is not None:
        log_with_context(
            logger, 20, "Keepa best_sellers cache hit",
            category_id=category_id, marketplace=marketplace,
        )
        return cached[:limit]

    resolved_key = api_key or os.environ.get("KEEPA_API_KEY", "")
    if not resolved_key:
        raise EnvironmentError(
            "KEEPA_API_KEY not set. Add it to .env and never commit the key."
        )

    domain = _domain_id(marketplace)
    log_with_context(
        logger, 20, "Keepa best_sellers API request",
        category_id=category_id, marketplace=marketplace,
    )

    for attempt in _RETRY:
        with attempt:
            asins = _fetch_best_sellers(resolved_key, category_id, domain)

    cache_set(CLIENT_NAME, key, asins)
    log_with_context(
        logger, 20, "Keepa best_sellers cached",
        category_id=category_id, count=len(asins),
    )
    return asins[:limit]


def get_movers_shakers(
    category_id: int,
    marketplace: str = "amazon.co.uk",
    limit: int = 50,
    api_key: str | None = None,
) -> list[str]:
    """
    Return up to `limit` ASINs from Keepa Movers & Shakers for a category.

    Cached for 3 hours (movers change faster than best sellers). Source
    tagged 'keepa_movers_shakers' by the discovery agent (Rule 8.1).

    Parameters:
        category_id: Keepa category node ID (see config/approved_categories.yaml).
        marketplace: Amazon marketplace identifier.
        limit: Maximum number of ASINs to return.
        api_key: Keepa API key; defaults to KEEPA_API_KEY env var.
    """
    key = f"movers_shakers_{category_id}_{marketplace}"
    cached = cache_get(CLIENT_NAME, key, TTL_MOVERS_SHAKERS)
    if cached is not None:
        log_with_context(
            logger, 20, "Keepa movers_shakers cache hit",
            category_id=category_id, marketplace=marketplace,
        )
        return cached[:limit]

    resolved_key = api_key or os.environ.get("KEEPA_API_KEY", "")
    if not resolved_key:
        raise EnvironmentError(
            "KEEPA_API_KEY not set. Add it to .env and never commit the key."
        )

    domain = _domain_id(marketplace)
    log_with_context(
        logger, 20, "Keepa movers_shakers API request",
        category_id=category_id, marketplace=marketplace,
    )

    for attempt in _RETRY:
        with attempt:
            asins = _fetch_movers_shakers(resolved_key, category_id, domain)

    cache_set(CLIENT_NAME, key, asins)
    log_with_context(
        logger, 20, "Keepa movers_shakers cached",
        category_id=category_id, count=len(asins),
    )
    return asins[:limit]
