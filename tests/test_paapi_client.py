"""Tests for clients/paapi_client.py — PA-API SDK calls are mocked."""
from unittest.mock import MagicMock, patch

import pytest
from amazon_paapi.errors import TooManyRequests

from clients.paapi_client import PaapiProduct, get_product_details, search_items


def _mock_item(
    asin="B08N5WRWNW",
    title="Test Widget",
    brand="Acme",
    bullets=None,
    parent_asin=None,
):
    item = MagicMock()
    item.asin = asin
    item.parent_asin = parent_asin

    item.item_info.title.display_value = title
    item.item_info.by_line_info.brand.display_value = brand
    item.item_info.features.display_values = bullets or ["Feature 1", "Feature 2"]

    item.images.primary.large.url = "https://example.com/img.jpg"
    item.images.variants = [MagicMock(), MagicMock()]

    return item


def _mock_paapi_response(item):
    resp = MagicMock()
    resp.items_result.items = [item]
    return resp


# ---------------------------------------------------------------------------
# Cache hit
# ---------------------------------------------------------------------------

def test_cache_hit_returns_product() -> None:
    payload = PaapiProduct(
        asin="B08N5WRWNW", marketplace="amazon.co.uk", title="Cached"
    ).model_dump()
    with patch("clients.paapi_client.cache_get", return_value=payload), \
         patch("clients.paapi_client._fetch_from_paapi") as mock_fetch:
        result = get_product_details("B08N5WRWNW", access_key="k", secret_key="s", partner_tag="t")
        mock_fetch.assert_not_called()
    assert result.title == "Cached"


# ---------------------------------------------------------------------------
# Cache miss → API call
# ---------------------------------------------------------------------------

def test_cache_miss_calls_api() -> None:
    item = _mock_item()
    with patch("clients.paapi_client.cache_get", return_value=None), \
         patch("clients.paapi_client.cache_set"), \
         patch("clients.paapi_client._throttle"), \
         patch("clients.paapi_client._fetch_from_paapi", return_value=item) as mock_fetch:
        result = get_product_details(
            "B08N5WRWNW", marketplace="amazon.co.uk",
            access_key="k", secret_key="s", partner_tag="t",
        )
        mock_fetch.assert_called_once()
    assert result.title == "Test Widget"
    assert result.brand == "Acme"
    assert "Feature 1" in result.bullets


# ---------------------------------------------------------------------------
# Unsupported marketplace
# ---------------------------------------------------------------------------

def test_unsupported_marketplace_raises() -> None:
    with pytest.raises(ValueError, match="Unsupported marketplace"):
        get_product_details("B08N5WRWNW", marketplace="amazon.xyz",
                            access_key="k", secret_key="s", partner_tag="t")


# ---------------------------------------------------------------------------
# Missing credentials
# ---------------------------------------------------------------------------

def test_missing_credentials_raises(monkeypatch) -> None:
    monkeypatch.delenv("PAAPI_ACCESS_KEY", raising=False)
    monkeypatch.delenv("PAAPI_SECRET_KEY", raising=False)
    monkeypatch.delenv("PAAPI_PARTNER_TAG", raising=False)
    with patch("clients.paapi_client.cache_get", return_value=None):
        with pytest.raises(EnvironmentError):
            get_product_details("B08N5WRWNW")


# ---------------------------------------------------------------------------
# Rate-limit retry
# ---------------------------------------------------------------------------

def test_too_many_requests_retried() -> None:
    item = _mock_item()
    call_count = {"n": 0}

    def flaky(*a, **kw):
        call_count["n"] += 1
        if call_count["n"] < 3:
            raise TooManyRequests("rate limit")
        return item

    with patch("clients.paapi_client.cache_get", return_value=None), \
         patch("clients.paapi_client.cache_set"), \
         patch("clients.paapi_client._throttle"), \
         patch("clients.paapi_client._fetch_from_paapi", side_effect=flaky):
        result = get_product_details(
            "B08N5WRWNW", access_key="k", secret_key="s", partner_tag="t"
        )

    assert result.title == "Test Widget"
    assert call_count["n"] == 3


# ---------------------------------------------------------------------------
# Variation parent
# ---------------------------------------------------------------------------

def test_variation_parent_captured() -> None:
    item = _mock_item(parent_asin="B000PARENT0")
    with patch("clients.paapi_client.cache_get", return_value=None), \
         patch("clients.paapi_client.cache_set"), \
         patch("clients.paapi_client._throttle"), \
         patch("clients.paapi_client._fetch_from_paapi", return_value=item):
        result = get_product_details(
            "B08N5WRWNW", access_key="k", secret_key="s", partner_tag="t"
        )
    assert result.variation_parent_asin == "B000PARENT0"


# ---------------------------------------------------------------------------
# search_items
# ---------------------------------------------------------------------------

_SEARCH_ASINS = ["B000000001", "B000000002", "B000000003"]


def test_search_items_cache_hit() -> None:
    with patch("clients.paapi_client.cache_get", return_value=_SEARCH_ASINS) as mock_get, \
         patch("clients.paapi_client._fetch_search_items") as mock_fetch:
        result = search_items("bamboo kitchen organiser", access_key="k", secret_key="s", partner_tag="t")
        mock_get.assert_called_once()
        mock_fetch.assert_not_called()
    assert result == _SEARCH_ASINS


def test_search_items_cache_miss_calls_api() -> None:
    with patch("clients.paapi_client.cache_get", return_value=None), \
         patch("clients.paapi_client.cache_set") as mock_set, \
         patch("clients.paapi_client._throttle"), \
         patch("clients.paapi_client._fetch_search_items", return_value=_SEARCH_ASINS) as mock_fetch:
        result = search_items(
            "bamboo kitchen organiser", marketplace="amazon.co.uk",
            access_key="k", secret_key="s", partner_tag="t",
        )
        mock_fetch.assert_called_once_with("k", "s", "t", "UK", "bamboo kitchen organiser", 10)
        mock_set.assert_called_once()
    assert result == _SEARCH_ASINS


def test_search_items_limit_from_cache() -> None:
    long_list = [f"B{i:09d}" for i in range(10)]
    with patch("clients.paapi_client.cache_get", return_value=long_list):
        result = search_items("test term", max_results=3,
                              access_key="k", secret_key="s", partner_tag="t")
    assert result == long_list[:3]


def test_search_items_unsupported_marketplace() -> None:
    with pytest.raises(ValueError, match="Unsupported marketplace"):
        search_items("test", marketplace="amazon.xyz",
                     access_key="k", secret_key="s", partner_tag="t")


def test_search_items_missing_credentials(monkeypatch) -> None:
    monkeypatch.delenv("PAAPI_ACCESS_KEY", raising=False)
    monkeypatch.delenv("PAAPI_SECRET_KEY", raising=False)
    monkeypatch.delenv("PAAPI_PARTNER_TAG", raising=False)
    with patch("clients.paapi_client.cache_get", return_value=None):
        with pytest.raises(EnvironmentError):
            search_items("test term")


def test_search_items_rate_limit_retried() -> None:
    call_count = {"n": 0}

    def flaky(*a, **kw):
        call_count["n"] += 1
        if call_count["n"] < 3:
            raise TooManyRequests("rate limit")
        return _SEARCH_ASINS

    with patch("clients.paapi_client.cache_get", return_value=None), \
         patch("clients.paapi_client.cache_set"), \
         patch("clients.paapi_client._throttle"), \
         patch("clients.paapi_client._fetch_search_items", side_effect=flaky):
        result = search_items("test term", access_key="k", secret_key="s", partner_tag="t")

    assert result == _SEARCH_ASINS
    assert call_count["n"] == 3


def test_search_items_empty_results() -> None:
    with patch("clients.paapi_client.cache_get", return_value=None), \
         patch("clients.paapi_client.cache_set"), \
         patch("clients.paapi_client._throttle"), \
         patch("clients.paapi_client._fetch_search_items", return_value=[]):
        result = search_items("obscure product xyz123", access_key="k", secret_key="s", partner_tag="t")
    assert result == []
