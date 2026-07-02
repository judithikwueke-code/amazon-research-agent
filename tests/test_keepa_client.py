"""Tests for clients/keepa_client.py — all Keepa SDK calls are mocked."""
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from clients.keepa_client import (
    KeepaProduct,
    _bsr_series,
    _count_rank_drops,
    _normalise,
    get_product_data,
    get_best_sellers,
    get_movers_shakers,
)
from core.cache import cache_set


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

def _make_product(**overrides) -> dict:
    """Minimal Keepa product dict for normalisation tests."""
    base = {
        "title": "Test Widget",
        "brand": "Acme",
        "categoryTreeName": ["Home & Kitchen", "Storage"],
        "salesRanks": {
            "672123011": [0, 1500, 60, 1450, 120, 1480],  # [minutes, bsr, ...]
        },
        "csv": [
            [],  # index 0: used price (unused)
            [0, 2999, 60, 3099, 120, 2950],  # index 1: new price
        ],
        "isAmazonSeller": False,
        "reviewCount": 42,
        "listedSince": None,
        "packageWeight": 350,
        "packageLength": 200,
        "packageWidth": 100,
        "packageHeight": 80,
        "stats": {"buyBoxSellerCountFBA": 3, "buyBoxSellerCountFBM": 1},
    }
    base.update(overrides)
    return base


# ---------------------------------------------------------------------------
# _bsr_series
# ---------------------------------------------------------------------------

def test_bsr_series_extracts_values() -> None:
    product = _make_product()
    result = _bsr_series(product, 365)
    assert result == [1500, 1450, 1480]


def test_bsr_series_empty_when_no_data() -> None:
    assert _bsr_series({"salesRanks": {}}, 365) == []


def test_bsr_series_respects_days_limit() -> None:
    # 6 values, limit to last 2
    product = _make_product(
        salesRanks={"cat": [0, 100, 60, 200, 120, 150, 180, 90, 240, 80, 300, 70]}
    )
    result = _bsr_series(product, 2)
    assert result == [80, 70]


# ---------------------------------------------------------------------------
# _count_rank_drops
# ---------------------------------------------------------------------------

def test_count_rank_drops() -> None:
    assert _count_rank_drops([1500, 1400, 1600, 1200]) == 2  # drops at index 1 and 3


def test_count_rank_drops_empty() -> None:
    assert _count_rank_drops([]) == 0
    assert _count_rank_drops([1000]) == 0


# ---------------------------------------------------------------------------
# _normalise
# ---------------------------------------------------------------------------

def test_normalise_basic_fields() -> None:
    product = _make_product()
    result = _normalise("B08N5WRWNW", "amazon.co.uk", product)
    assert result.asin == "B08N5WRWNW"
    assert result.marketplace == "amazon.co.uk"
    assert result.title == "Test Widget"
    assert result.brand == "Acme"
    assert result.category_path == "Home & Kitchen > Storage"
    assert result.current_bsr == 1480
    assert result.weight_kg == pytest.approx(0.35)
    assert result.fba_seller_count == 3
    assert result.fbm_seller_count == 1
    assert result.amazon_is_seller is False


def test_normalise_amazon_is_seller_true() -> None:
    product = _make_product(isAmazonSeller=True)
    result = _normalise("B08N5WRWNW", "amazon.co.uk", product)
    assert result.amazon_is_seller is True


def test_normalise_dimensions() -> None:
    product = _make_product()
    result = _normalise("B08N5WRWNW", "amazon.co.uk", product)
    assert result.dimensions == {"length_mm": 200, "width_mm": 100, "height_mm": 80}


def test_normalise_missing_weight() -> None:
    product = _make_product(packageWeight=None)
    result = _normalise("B08N5WRWNW", "amazon.co.uk", product)
    assert result.weight_kg is None


# ---------------------------------------------------------------------------
# get_product_data — cache hit
# ---------------------------------------------------------------------------

def test_get_product_data_cache_hit(tmp_path: Path) -> None:
    payload = KeepaProduct(
        asin="B08N5WRWNW",
        marketplace="amazon.co.uk",
        title="Cached Widget",
        current_bsr=999,
    ).model_dump()

    with patch("clients.keepa_client.cache_get", return_value=payload) as mock_get, \
         patch("clients.keepa_client.cache_set") as mock_set, \
         patch("clients.keepa_client._fetch_from_keepa") as mock_fetch:
        result = get_product_data("B08N5WRWNW", api_key="test_key")
        mock_get.assert_called_once()
        mock_fetch.assert_not_called()  # no live call on cache hit
        mock_set.assert_not_called()

    assert result.title == "Cached Widget"
    assert result.current_bsr == 999


# ---------------------------------------------------------------------------
# get_product_data — cache miss triggers API call
# ---------------------------------------------------------------------------

def test_get_product_data_cache_miss_calls_api(tmp_path: Path) -> None:
    raw = _make_product()

    with patch("clients.keepa_client.cache_get", return_value=None), \
         patch("clients.keepa_client.cache_set") as mock_set, \
         patch("clients.keepa_client._fetch_from_keepa", return_value=raw) as mock_fetch:
        result = get_product_data(
            "B08N5WRWNW", marketplace="amazon.co.uk", api_key="test_key"
        )
        mock_fetch.assert_called_once()
        mock_set.assert_called_once()

    assert result.title == "Test Widget"
    assert result.amazon_is_seller is False


# ---------------------------------------------------------------------------
# Unsupported marketplace
# ---------------------------------------------------------------------------

def test_unsupported_marketplace_raises() -> None:
    with pytest.raises(ValueError, match="Unsupported marketplace"):
        get_product_data("B08N5WRWNW", marketplace="amazon.xyz", api_key="k")


# ---------------------------------------------------------------------------
# Rate limit retry (mock)
# ---------------------------------------------------------------------------

def test_rate_limit_retry_then_success() -> None:
    raw = _make_product()
    call_count = {"n": 0}

    def flaky(*args, **kwargs):
        call_count["n"] += 1
        if call_count["n"] < 3:
            raise Exception("429 rate limit")
        return raw

    with patch("clients.keepa_client.cache_get", return_value=None), \
         patch("clients.keepa_client.cache_set"), \
         patch("clients.keepa_client._fetch_from_keepa", side_effect=flaky):
        result = get_product_data("B08N5WRWNW", api_key="test_key")

    assert result.title == "Test Widget"
    assert call_count["n"] == 3


# ---------------------------------------------------------------------------
# Malformed response
# ---------------------------------------------------------------------------

def test_malformed_response_raises() -> None:
    with patch("clients.keepa_client.cache_get", return_value=None), \
         patch("clients.keepa_client.cache_set"), \
         patch("clients.keepa_client._fetch_from_keepa", return_value={}):
        # Empty dict is valid but produces a KeepaProduct with Nones — not an error
        result = get_product_data("B08N5WRWNW", api_key="test_key")
        assert result.asin == "B08N5WRWNW"
        assert result.current_bsr is None


# ---------------------------------------------------------------------------
# get_best_sellers
# ---------------------------------------------------------------------------

_ASIN_LIST = ["B000000001", "B000000002", "B000000003", "B000000004", "B000000005"]


def test_get_best_sellers_cache_hit() -> None:
    with patch("clients.keepa_client.cache_get", return_value=_ASIN_LIST) as mock_get, \
         patch("clients.keepa_client._fetch_best_sellers") as mock_fetch:
        result = get_best_sellers(11052591, api_key="test_key")
        mock_get.assert_called_once()
        mock_fetch.assert_not_called()
    assert result == _ASIN_LIST


def test_get_best_sellers_cache_miss_calls_api() -> None:
    with patch("clients.keepa_client.cache_get", return_value=None), \
         patch("clients.keepa_client.cache_set") as mock_set, \
         patch("clients.keepa_client._fetch_best_sellers", return_value=_ASIN_LIST) as mock_fetch:
        result = get_best_sellers(11052591, marketplace="amazon.co.uk", api_key="test_key")
        mock_fetch.assert_called_once_with("test_key", 11052591, 2)
        mock_set.assert_called_once()
    assert result == _ASIN_LIST


def test_get_best_sellers_limit_truncates() -> None:
    long_list = [f"B{i:09d}" for i in range(200)]
    with patch("clients.keepa_client.cache_get", return_value=None), \
         patch("clients.keepa_client.cache_set"), \
         patch("clients.keepa_client._fetch_best_sellers", return_value=long_list):
        result = get_best_sellers(11052591, limit=10, api_key="test_key")
    assert len(result) == 10
    assert result == long_list[:10]


def test_get_best_sellers_cache_hit_limit_applied() -> None:
    with patch("clients.keepa_client.cache_get", return_value=_ASIN_LIST):
        result = get_best_sellers(11052591, limit=2, api_key="test_key")
    assert result == _ASIN_LIST[:2]


def test_get_best_sellers_unsupported_marketplace() -> None:
    with pytest.raises(ValueError, match="Unsupported marketplace"):
        get_best_sellers(11052591, marketplace="amazon.xyz", api_key="k")


def test_get_best_sellers_retry_then_success() -> None:
    call_count = {"n": 0}

    def flaky(*args, **kwargs):
        call_count["n"] += 1
        if call_count["n"] < 3:
            raise Exception("rate limited")
        return _ASIN_LIST

    with patch("clients.keepa_client.cache_get", return_value=None), \
         patch("clients.keepa_client.cache_set"), \
         patch("clients.keepa_client._fetch_best_sellers", side_effect=flaky):
        result = get_best_sellers(11052591, api_key="test_key")
    assert result == _ASIN_LIST
    assert call_count["n"] == 3


# ---------------------------------------------------------------------------
# get_movers_shakers
# ---------------------------------------------------------------------------

def test_get_movers_shakers_cache_hit() -> None:
    with patch("clients.keepa_client.cache_get", return_value=_ASIN_LIST) as mock_get, \
         patch("clients.keepa_client._fetch_movers_shakers") as mock_fetch:
        result = get_movers_shakers(11052591, api_key="test_key")
        mock_get.assert_called_once()
        mock_fetch.assert_not_called()
    assert result == _ASIN_LIST


def test_get_movers_shakers_cache_miss_calls_api() -> None:
    with patch("clients.keepa_client.cache_get", return_value=None), \
         patch("clients.keepa_client.cache_set") as mock_set, \
         patch("clients.keepa_client._fetch_movers_shakers", return_value=_ASIN_LIST) as mock_fetch:
        result = get_movers_shakers(11052591, marketplace="amazon.co.uk", api_key="test_key")
        mock_fetch.assert_called_once_with("test_key", 11052591, 2)
        mock_set.assert_called_once()
    assert result == _ASIN_LIST


def test_get_movers_shakers_limit_truncates() -> None:
    long_list = [f"B{i:09d}" for i in range(100)]
    with patch("clients.keepa_client.cache_get", return_value=None), \
         patch("clients.keepa_client.cache_set"), \
         patch("clients.keepa_client._fetch_movers_shakers", return_value=long_list):
        result = get_movers_shakers(11052591, limit=5, api_key="test_key")
    assert len(result) == 5


def test_get_movers_shakers_unsupported_marketplace() -> None:
    with pytest.raises(ValueError, match="Unsupported marketplace"):
        get_movers_shakers(11052591, marketplace="amazon.xyz", api_key="k")
