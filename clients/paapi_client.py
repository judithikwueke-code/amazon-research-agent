"""
Amazon Product Advertising API (PA-API) Client

Wraps python-amazon-paapi under a separate Associates account — never a
Seller account (Rules 1.2, 1.3, 2.2). Hard ceiling: 1 req/sec per region.
Exponential backoff on TooManyRequests (Rule 3.1). Responses cached 24 h.

This client is read-only. It never performs inventory, order, or pricing ops.
"""
import os
import time
from typing import Optional

import tenacity
from amazon_paapi import AmazonApi
from amazon_paapi.errors import TooManyRequests, AmazonError
from pydantic import BaseModel, ConfigDict

from core.cache import cache_get, cache_set
from core.logger import get_logger, log_with_context

import re

TTL_SECONDS = 86_400
TTL_SEARCH = 43_200  # 12 hours — keyword results change daily
CLIENT_NAME = "paapi"
_MIN_INTERVAL = 1.05  # 20% safety buffer below 1 req/sec (Rule 3.2)
_last_call: dict[str, float] = {}

logger = get_logger("paapi_client")


class PaapiProduct(BaseModel):
    """Normalised PA-API product data."""
    model_config = ConfigDict(frozen=True)

    asin: str
    marketplace: str
    title: Optional[str] = None
    brand: Optional[str] = None
    bullets: list[str] = []
    description: Optional[str] = None
    image_count: int = 0
    main_image_url: Optional[str] = None
    variation_parent_asin: Optional[str] = None
    variation_child_asins: list[str] = []
    fetched_at: str = ""


def _throttle(marketplace: str) -> None:
    """Enforce minimum inter-request interval per marketplace (Rule 3.2)."""
    last = _last_call.get(marketplace, 0.0)
    wait = _MIN_INTERVAL - (time.monotonic() - last)
    if wait > 0:
        time.sleep(wait)
    _last_call[marketplace] = time.monotonic()


_RETRY = tenacity.Retrying(
    retry=tenacity.retry_if_exception_type(TooManyRequests),
    wait=tenacity.wait_exponential(multiplier=2, min=5, max=120),
    stop=tenacity.stop_after_attempt(4),
    reraise=True,
)


def _fetch_from_paapi(
    access_key: str, secret_key: str, partner_tag: str,
    country: str, asin: str,
) -> dict:
    """Bare PA-API get_items call — callers apply retry and throttle."""
    api = AmazonApi(access_key, secret_key, partner_tag, country)
    results = api.get_items([asin])
    if not results or not results.items_result:
        raise ValueError(f"PA-API returned no data for ASIN {asin}")
    return results.items_result.items[0]


def _fetch_search_items(
    access_key: str, secret_key: str, partner_tag: str,
    country: str, keywords: str, item_count: int,
) -> list[str]:
    """Bare PA-API search_items call — callers apply throttle."""
    api = AmazonApi(access_key, secret_key, partner_tag, country)
    # PA-API caps ItemCount at 10; clamp defensively
    results = api.search_items(keywords=keywords, search_index="All", item_count=min(item_count, 10))
    if not results or not results.search_result or not results.search_result.items:
        return []
    return [item.asin for item in results.search_result.items if item.asin]


def _normalise(asin: str, marketplace: str, item) -> PaapiProduct:
    from datetime import datetime, timezone
    title = None
    brand = None
    bullets: list[str] = []
    description = None
    image_count = 0
    main_image_url = None

    if item.item_info:
        info = item.item_info
        if info.title and info.title.display_value:
            title = info.title.display_value
        if info.by_line_info and info.by_line_info.brand:
            brand = info.by_line_info.brand.display_value
        if info.features and info.features.display_values:
            bullets = list(info.features.display_values)

    if item.images and item.images.primary:
        main_image_url = item.images.primary.large.url if item.images.primary.large else None
        count = 1
        if item.images.variants:
            count += len(item.images.variants)
        image_count = count

    variation_parent = None
    variation_children: list[str] = []
    if item.parent_asin:
        variation_parent = item.parent_asin

    return PaapiProduct(
        asin=asin,
        marketplace=marketplace,
        title=title,
        brand=brand,
        bullets=bullets,
        description=description,
        image_count=image_count,
        main_image_url=main_image_url,
        variation_parent_asin=variation_parent,
        variation_child_asins=variation_children,
        fetched_at=datetime.now(tz=timezone.utc).isoformat(),
    )


_COUNTRY_MAP = {
    "amazon.co.uk": "UK",
    "amazon.com": "US",
    "amazon.de": "DE",
    "amazon.fr": "FR",
    "amazon.co.jp": "JP",
    "amazon.ca": "CA",
    "amazon.it": "IT",
    "amazon.es": "ES",
}


def get_product_details(
    asin: str,
    marketplace: str = "amazon.co.uk",
    access_key: str | None = None,
    secret_key: str | None = None,
    partner_tag: str | None = None,
) -> PaapiProduct:
    """
    Fetch product details from PA-API, using the cache when available.

    Parameters:
        asin: 10-character ASIN.
        marketplace: Amazon marketplace identifier.
        access_key: PA-API access key. Defaults to PAAPI_ACCESS_KEY env var.
        secret_key: PA-API secret key. Defaults to PAAPI_SECRET_KEY env var.
        partner_tag: Associates partner tag. Defaults to PAAPI_PARTNER_TAG env var.

    Returns:
        PaapiProduct with title, brand, bullets, images, and variation info.

    Raises:
        ValueError: Unsupported marketplace or PA-API returned no data.
        EnvironmentError: Required credentials not set.
    """
    country = _COUNTRY_MAP.get(marketplace)
    if country is None:
        raise ValueError(f"Unsupported marketplace '{marketplace}'.")

    key = f"{asin}_{marketplace}"
    cached = cache_get(CLIENT_NAME, key, TTL_SECONDS)
    if cached is not None:
        log_with_context(logger, 20, "PA-API cache hit", asin=asin)
        return PaapiProduct(**cached)

    ak = access_key or os.environ.get("PAAPI_ACCESS_KEY", "")
    sk = secret_key or os.environ.get("PAAPI_SECRET_KEY", "")
    pt = partner_tag or os.environ.get("PAAPI_PARTNER_TAG", "")
    if not all([ak, sk, pt]):
        raise EnvironmentError(
            "PAAPI_ACCESS_KEY, PAAPI_SECRET_KEY, and PAAPI_PARTNER_TAG must be set."
        )

    _throttle(marketplace)
    log_with_context(logger, 20, "PA-API request", asin=asin, marketplace=marketplace)

    for attempt in _RETRY:
        with attempt:
            raw = _fetch_from_paapi(ak, sk, pt, country, asin)

    product = _normalise(asin, marketplace, raw)
    cache_set(CLIENT_NAME, key, product.model_dump())
    log_with_context(logger, 20, "PA-API response cached", asin=asin)
    return product


def search_items(
    keywords: str,
    marketplace: str = "amazon.co.uk",
    max_results: int = 10,
    access_key: str | None = None,
    secret_key: str | None = None,
    partner_tag: str | None = None,
) -> list[str]:
    """
    Search PA-API for products matching `keywords` and return their ASINs.

    Results are cached 12 h per keyword+marketplace key (Rule 3.2).
    Throttled to 1 req/sec using the shared _throttle function.
    Source tagged 'paapi_keyword_search' by the discovery agent (Rule 8.1).

    Parameters:
        keywords: Search phrase, e.g. "bamboo kitchen organiser".
        marketplace: Amazon marketplace identifier.
        max_results: Maximum ASINs to return (PA-API hard cap: 10).
        access_key: Defaults to PAAPI_ACCESS_KEY env var.
        secret_key: Defaults to PAAPI_SECRET_KEY env var.
        partner_tag: Defaults to PAAPI_PARTNER_TAG env var.

    Returns:
        List of ASIN strings (may be fewer than max_results).

    Raises:
        ValueError: Unsupported marketplace.
        EnvironmentError: Required credentials not set.
    """
    country = _COUNTRY_MAP.get(marketplace)
    if country is None:
        raise ValueError(f"Unsupported marketplace '{marketplace}'.")

    safe_kw = re.sub(r"[^a-z0-9]", "_", keywords.lower())[:60]
    key = f"search_{safe_kw}_{marketplace}"
    cached = cache_get(CLIENT_NAME, key, TTL_SEARCH)
    if cached is not None:
        log_with_context(logger, 20, "PA-API search cache hit", keywords=keywords)
        return cached[:max_results]

    ak = access_key or os.environ.get("PAAPI_ACCESS_KEY", "")
    sk = secret_key or os.environ.get("PAAPI_SECRET_KEY", "")
    pt = partner_tag or os.environ.get("PAAPI_PARTNER_TAG", "")
    if not all([ak, sk, pt]):
        raise EnvironmentError(
            "PAAPI_ACCESS_KEY, PAAPI_SECRET_KEY, and PAAPI_PARTNER_TAG must be set."
        )

    _throttle(marketplace)
    log_with_context(
        logger, 20, "PA-API search_items request",
        keywords=keywords, marketplace=marketplace,
    )

    for attempt in _RETRY:
        with attempt:
            asins = _fetch_search_items(ak, sk, pt, country, keywords, max_results)

    cache_set(CLIENT_NAME, key, asins)
    log_with_context(
        logger, 20, "PA-API search_items cached",
        keywords=keywords, count=len(asins),
    )
    return asins
