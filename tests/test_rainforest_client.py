"""Tests for clients/rainforest_client.py — all HTTP calls are mocked."""
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import requests

from clients.rainforest_client import (
    _amazon_domain,
    _normalise_product,
    _parse_weight_kg,
    get_best_sellers,
    get_product_data,
)
from clients.keepa_client import KeepaProduct
from core.cache import cache_set


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------

def _best_sellers_response(asins: list[str]) -> dict:
    return {
        "request_info": {"success": True},
        "best_sellers": [{"asin": a, "title": f"Product {a}", "rank": i + 1}
                         for i, a in enumerate(asins)],
    }


def _product_response(asin: str, **overrides) -> dict:
    p = {
        "title": "Test Widget",
        "brand": "Acme",
        "asin": asin,
        "categories": [{"name": "Home & Kitchen"}, {"name": "Storage"}],
        "bestsellers_rank": [{"rank": 1234, "category": "Home & Kitchen"}],
        "ratings_total": 88,
        "buybox_winner": {"is_amazon": False, "price": {"value": 19.99}},
        "weight": "0.45 kg",
        "specifications": [],
    }
    p.update(overrides)
    return {"request_info": {"success": True}, "product": p}


# ---------------------------------------------------------------------------
# _amazon_domain
# ---------------------------------------------------------------------------

def test_amazon_domain_uk() -> None:
    assert _amazon_domain("amazon.co.uk") == "amazon.co.uk"


def test_amazon_domain_us() -> None:
    assert _amazon_domain("amazon.com") == "amazon.com"


def test_amazon_domain_invalid() -> None:
    with pytest.raises(ValueError, match="Unsupported marketplace"):
        _amazon_domain("amazon.invalid")


# ---------------------------------------------------------------------------
# _parse_weight_kg
# ---------------------------------------------------------------------------

def test_parse_weight_kg_kg() -> None:
    assert _parse_weight_kg("0.45 kg") == pytest.approx(0.45)


def test_parse_weight_kg_grams() -> None:
    assert _parse_weight_kg("450 g") == pytest.approx(0.45)


def test_parse_weight_kg_none() -> None:
    assert _parse_weight_kg(None) is None


def test_parse_weight_kg_unparseable() -> None:
    assert _parse_weight_kg("heavy") is None


# ---------------------------------------------------------------------------
# _normalise_product
# ---------------------------------------------------------------------------

def test_normalise_product_title_brand() -> None:
    data = _product_response("B000000001")
    p = _normalise_product("B000000001", "amazon.co.uk", data)
    assert p.title == "Test Widget"
    assert p.brand == "Acme"


def test_normalise_product_bsr() -> None:
    data = _product_response("B000000001")
    p = _normalise_product("B000000001", "amazon.co.uk", data)
    assert p.current_bsr == 1234


def test_normalise_product_category_path() -> None:
    data = _product_response("B000000001")
    p = _normalise_product("B000000001", "amazon.co.uk", data)
    assert p.category_path == "Home & Kitchen > Storage"


def test_normalise_product_weight_kg() -> None:
    data = _product_response("B000000001")
    p = _normalise_product("B000000001", "amazon.co.uk", data)
    assert p.weight_kg == pytest.approx(0.45)


def test_normalise_product_review_count() -> None:
    data = _product_response("B000000001")
    p = _normalise_product("B000000001", "amazon.co.uk", data)
    assert p.review_count == 88


def test_normalise_product_amazon_is_seller_false() -> None:
    data = _product_response("B000000001")
    p = _normalise_product("B000000001", "amazon.co.uk", data)
    assert p.amazon_is_seller is False


def test_normalise_product_amazon_is_seller_true() -> None:
    data = _product_response("B000000001", **{"buybox_winner": {"is_amazon": True}})
    p = _normalise_product("B000000001", "amazon.co.uk", data)
    assert p.amazon_is_seller is True


def test_normalise_product_history_arrays_empty() -> None:
    data = _product_response("B000000001")
    p = _normalise_product("B000000001", "amazon.co.uk", data)
    assert p.bsr_history_90d == []
    assert p.bsr_history_365d == []
    assert p.price_history == []
    assert p.review_count_history == []


def test_normalise_product_empty_product_dict() -> None:
    p = _normalise_product("B000000001", "amazon.co.uk", {"product": {}})
    assert p.asin == "B000000001"
    assert p.title is None
    assert p.current_bsr is None


# ---------------------------------------------------------------------------
# get_best_sellers
# ---------------------------------------------------------------------------

def test_get_best_sellers_returns_asins(tmp_path: Path) -> None:
    expected = ["B000000001", "B000000002", "B000000003"]
    with patch("clients.rainforest_client._get",
               return_value=_best_sellers_response(expected)):
        with patch.dict("os.environ", {"RAINFOREST_API_KEY": "test_key"}):
            result = get_best_sellers(11052591, "amazon.co.uk",
                                      api_key="test_key",
                                      limit=10)
    assert result == expected


def test_get_best_sellers_respects_limit(tmp_path: Path) -> None:
    asins = [f"B{i:09d}" for i in range(1, 11)]
    with patch("clients.rainforest_client._get",
               return_value=_best_sellers_response(asins)):
        result = get_best_sellers(11052591, api_key="test_key", limit=3)
    assert len(result) == 3


def test_get_best_sellers_uses_cache(tmp_path: Path) -> None:
    cached_asins = ["B000CACHED1", "B000CACHED2"]
    with patch("clients.rainforest_client.CACHE_DIR" if False else "core.cache.CACHE_DIR",
               tmp_path):
        cache_set("rainforest", "best_sellers_11052591_amazon.co.uk", cached_asins,
                  base_dir=tmp_path)
        with patch("clients.rainforest_client.cache_get",
                   return_value=cached_asins):
            with patch("clients.rainforest_client._get") as mock_get:
                result = get_best_sellers(11052591, api_key="test_key")
                mock_get.assert_not_called()
    assert result == cached_asins


def test_get_best_sellers_missing_key_raises() -> None:
    with patch.dict("os.environ", {}, clear=True):
        with pytest.raises(EnvironmentError, match="RAINFOREST_API_KEY"):
            get_best_sellers(11052591)


def test_get_best_sellers_invalid_marketplace() -> None:
    with pytest.raises(ValueError, match="Unsupported marketplace"):
        get_best_sellers(11052591, marketplace="amazon.invalid", api_key="k")


def test_get_best_sellers_api_error_raises() -> None:
    with patch("clients.rainforest_client._get",
               side_effect=requests.HTTPError("429")):
        with pytest.raises(Exception):
            get_best_sellers(11052591, api_key="test_key")


# ---------------------------------------------------------------------------
# get_product_data
# ---------------------------------------------------------------------------

def test_get_product_data_returns_keepa_product() -> None:
    data = _product_response("B000000001")
    with patch("clients.rainforest_client._get", return_value=data):
        result = get_product_data("B000000001", api_key="test_key")
    assert isinstance(result, KeepaProduct)
    assert result.asin == "B000000001"
    assert result.title == "Test Widget"
    assert result.current_bsr == 1234


def test_get_product_data_uses_cache() -> None:
    cached = KeepaProduct(
        asin="B000000001", marketplace="amazon.co.uk", title="Cached Product",
    ).model_dump()
    with patch("clients.rainforest_client.cache_get", return_value=cached):
        with patch("clients.rainforest_client._get") as mock_get:
            result = get_product_data("B000000001", api_key="test_key")
            mock_get.assert_not_called()
    assert result.title == "Cached Product"


def test_get_product_data_missing_key_raises() -> None:
    with patch.dict("os.environ", {}, clear=True):
        with pytest.raises(EnvironmentError, match="RAINFOREST_API_KEY"):
            get_product_data("B000000001")


def test_get_product_data_invalid_marketplace() -> None:
    with pytest.raises(ValueError, match="Unsupported marketplace"):
        get_product_data("B000000001", marketplace="amazon.invalid", api_key="k")
