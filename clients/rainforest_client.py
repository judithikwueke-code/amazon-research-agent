"""
Rainforest API Client

Wraps the Rainforest API (api.rainforestapi.com) to fetch Amazon product data
and best sellers lists — a Keepa-free alternative for pipeline bootstrapping.

Provides:
  get_best_sellers(category_id, marketplace, limit, api_key) -> list[str]
  get_product_data(asin, marketplace, api_key) -> KeepaProduct

Returns KeepaProduct objects so the enrichment agent accepts this as a
drop-in replacement for keepa_client.get_product_data via injection.
BSR/price/review history arrays will be empty (Rainforest has no historical
data); all current-state fields are populated.

Uses Amazon browse node IDs — the same values already stored as
keepa_category_id in config/approved_categories.yaml.

Never contacts amazon.com — communicates with api.rainforestapi.com only.
No Seller Central, SP-API, or MWS interaction of any kind.
"""
import os
import time
from datetime import datetime, timezone
from typing import Optional

import requests
import tenacity

from clients.keepa_client import KeepaProduct
from core.cache import cache_get, cache_set
from core.logger import get_logger, log_with_context

TTL_PRODUCT = 86_400       # 24 hours
TTL_BEST_SELLERS = 21_600  # 6 hours — same cadence as keepa_client

CLIENT_NAME = "rainforest"
_BASE_URL = "https://api.rainforestapi.com/request"
_REQ_INTERVAL = 1.2  # seconds between live requests (conservative)
_last_request_at: float = 0.0

logger = get_logger("rainforest_client")

_DOMAIN_MAP = {
    "amazon.co.uk": "amazon.co.uk",
    "amazon.com": "amazon.com",
    "amazon.de": "amazon.de",
    "amazon.fr": "amazon.fr",
    "amazon.co.jp": "amazon.co.jp",
    "amazon.ca": "amazon.ca",
    "amazon.it": "amazon.it",
    "amazon.es": "amazon.es",
}

_RETRY = tenacity.Retrying(
    retry=tenacity.retry_if_exception_type(requests.RequestException),
    wait=tenacity.wait_exponential(multiplier=1, min=4, max=60),
    stop=tenacity.stop_after_attempt(4),
    reraise=True,
)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _throttle() -> None:
    global _last_request_at
    elapsed = time.monotonic() - _last_request_at
    if elapsed < _REQ_INTERVAL:
        time.sleep(_REQ_INTERVAL - elapsed)
    _last_request_at = time.monotonic()


def _amazon_domain(marketplace: str) -> str:
    domain = _DOMAIN_MAP.get(marketplace)
    if domain is None:
        raise ValueError(
            f"Unsupported marketplace '{marketplace}'. "
            f"Supported: {sorted(_DOMAIN_MAP)}"
        )
    return domain


def _get(api_key: str, params: dict) -> dict:
    """Single throttled HTTP GET — callers apply retry logic."""
    _throttle()
    params = {**params, "api_key": api_key}
    resp = requests.get(_BASE_URL, params=params, timeout=30)
    if not resp.ok:
        raise requests.HTTPError(
            f"{resp.status_code} {resp.reason}: {resp.text[:300]}",
            response=resp,
        )
    return resp.json()


def _parse_weight_kg(raw: Optional[str]) -> Optional[float]:
    if not raw:
        return None
    try:
        parts = str(raw).strip().split()
        val = float(parts[0])
        unit = parts[1].lower() if len(parts) > 1 else "kg"
        return val if unit == "kg" else val / 1000.0
    except (ValueError, IndexError):
        return None


def _normalise_product(asin: str, marketplace: str, data: dict) -> KeepaProduct:
    """Map a Rainforest product response to a KeepaProduct."""
    p = data.get("product", {}) or {}

    # BSR — take the rank from the first bestsellers_rank entry
    bsr = None
    bsr_list = p.get("bestsellers_rank") or []
    if bsr_list:
        bsr = bsr_list[0].get("rank")

    # Category path from categories breadcrumb
    cats = p.get("categories") or []
    category_path = (
        " > ".join(c.get("name", "") for c in cats if c.get("name")) or None
    )

    # Weight from the top-level weight field
    weight_kg = _parse_weight_kg(p.get("weight"))

    # Dimensions from specifications (best-effort)
    dims: Optional[dict] = None
    specs = p.get("specifications") or []
    spec_map = {s["name"]: s["value"] for s in specs if "name" in s and "value" in s}
    if {"Item Length", "Item Width", "Item Height"}.issubset(spec_map):
        dims = {
            "length_mm": spec_map.get("Item Length"),
            "width_mm": spec_map.get("Item Width"),
            "height_mm": spec_map.get("Item Height"),
        }

    # Amazon seller flag and current price from buybox_winner
    buybox = p.get("buybox_winner") or {}
    amazon_is_seller = bool(buybox.get("is_amazon", False))

    # Current price in pence — Rainforest returns a float in the local currency
    price_pence: list[int] = []
    raw_price = buybox.get("price", {}) or {}
    price_val = raw_price.get("value")
    if price_val and price_val > 0:
        price_pence = [int(round(price_val * 100))]

    review_count = p.get("ratings_total")

    return KeepaProduct(
        asin=asin,
        marketplace=marketplace,
        title=p.get("title"),
        brand=p.get("brand"),
        category_path=category_path,
        current_bsr=bsr,
        bsr_history_90d=[],
        bsr_history_365d=[],
        price_history=price_pence,
        sales_rank_drops_30d=None,
        fba_seller_count=None,   # not available without offers endpoint
        fbm_seller_count=None,
        amazon_is_seller=amazon_is_seller,
        review_count=review_count,
        review_count_history=[],
        listing_age_days=None,
        dimensions=dims,
        weight_kg=weight_kg,
        fetched_at=datetime.now(tz=timezone.utc).isoformat(),
    )


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def get_best_sellers(
    url: str,
    limit: int = 100,
    api_key: str | None = None,
) -> list[str]:
    """
    Return up to `limit` ASINs from an Amazon best sellers page via Rainforest API.

    Uses Rainforest API — no Keepa account required. The URL for each category
    is stored as `rainforest_url` in config/approved_categories.yaml. Cached
    for 6 hours. Source tagged 'rainforest_best_sellers' by the discovery
    agent (Rule 8.1).

    Parameters:
        url: Amazon best sellers page URL, e.g.
             "https://www.amazon.co.uk/gp/bestsellers/kitchen/"
        limit: Maximum number of ASINs to return.
        api_key: Rainforest API key; defaults to RAINFOREST_API_KEY env var.
    """
    import re as _re
    safe_key = _re.sub(r"[^a-z0-9]", "_", url.lower())[:80]
    cache_key = f"best_sellers_{safe_key}"
    cached = cache_get(CLIENT_NAME, cache_key, TTL_BEST_SELLERS)
    if cached is not None:
        log_with_context(logger, 20, "Rainforest best_sellers cache hit", url=url)
        return cached[:limit]

    resolved_key = api_key or os.environ.get("RAINFOREST_API_KEY", "")
    if not resolved_key:
        raise EnvironmentError(
            "RAINFOREST_API_KEY not set. Add it to .env and never commit the key."
        )

    log_with_context(logger, 20, "Rainforest best_sellers request", url=url)

    params = {"type": "bestsellers", "url": url}
    for attempt in _RETRY:
        with attempt:
            data = _get(resolved_key, params)

    asins = [
        item["asin"]
        for item in (data.get("bestsellers") or [])
        if item.get("asin")
    ]

    cache_set(CLIENT_NAME, cache_key, asins)
    log_with_context(
        logger, 20, "Rainforest best_sellers cached", url=url, count=len(asins),
    )
    return asins[:limit]


def get_product_data(
    asin: str,
    marketplace: str = "amazon.co.uk",
    api_key: str | None = None,
) -> KeepaProduct:
    """
    Fetch product data from Rainforest API, returning a KeepaProduct.

    Drop-in replacement for keepa_client.get_product_data — inject this into
    run_enrichment() as the keepa_fn parameter to run the pipeline without a
    Keepa subscription. BSR/price/review history arrays will be empty; all
    current-state fields are populated where the API provides them.

    Cached for 24 hours.

    Parameters:
        asin: 10-character Amazon ASIN.
        marketplace: Amazon marketplace identifier.
        api_key: Rainforest API key; defaults to RAINFOREST_API_KEY env var.

    Returns:
        KeepaProduct with current-state fields populated, history arrays empty.

    Raises:
        ValueError: Unsupported marketplace.
        EnvironmentError: RAINFOREST_API_KEY not set.
        tenacity.RetryError: All retry attempts exhausted.
    """
    key = f"{asin}_{marketplace}"
    cached = cache_get(CLIENT_NAME, key, TTL_PRODUCT)
    if cached is not None:
        log_with_context(
            logger, 20, "Rainforest product cache hit",
            asin=asin, marketplace=marketplace,
        )
        # Cache stores raw API response; re-normalise on every load so fixes
        # to _normalise_product() take effect without busting the cache.
        if "product" in cached:
            return _normalise_product(asin, marketplace, cached)
        # Legacy cache entries stored the normalised KeepaProduct — fall through
        # to re-fetch only if price_history is empty (indicates old format).
        kp = KeepaProduct(**cached)
        if kp.price_history:
            return kp
        # Old entry has no price — fall through to re-fetch below.
        log_with_context(
            logger, 20, "Stale cache (no price) — re-fetching",
            asin=asin,
        )

    resolved_key = api_key or os.environ.get("RAINFOREST_API_KEY", "")
    if not resolved_key:
        raise EnvironmentError(
            "RAINFOREST_API_KEY not set. Add it to .env and never commit the key."
        )

    domain = _amazon_domain(marketplace)
    log_with_context(
        logger, 20, "Rainforest product request",
        asin=asin, marketplace=marketplace,
    )

    params = {
        "type": "product",
        "amazon_domain": domain,
        "asin": asin,
    }
    for attempt in _RETRY:
        with attempt:
            data = _get(resolved_key, params)

    # Store raw API response so _normalise_product() can be re-run on load.
    cache_set(CLIENT_NAME, key, data)
    log_with_context(
        logger, 20, "Rainforest product cached",
        asin=asin, ttl_seconds=TTL_PRODUCT,
    )
    return _normalise_product(asin, marketplace, data)
