"""Tests for clients/trends_client.py — pytrends is mocked."""
from unittest.mock import MagicMock, patch

import pandas as pd
import pytest

from clients.trends_client import TrendsSignal, _cache_key, get_demand_signal


def _mock_pytrends(interest_values=None, geo_data=None, rising_data=None):
    pt = MagicMock()

    if interest_values is not None:
        df = pd.DataFrame({"widget": interest_values})
        pt.interest_over_time.return_value = df
    else:
        pt.interest_over_time.return_value = pd.DataFrame()

    if geo_data is not None:
        pt.interest_by_region.return_value = pd.DataFrame(
            {"widget": geo_data}, index=list(geo_data.keys())
        )
    else:
        pt.interest_by_region.return_value = pd.DataFrame()

    if rising_data is not None:
        rising_df = pd.DataFrame({"query": rising_data})
        pt.related_queries.return_value = {"widget": {"rising": rising_df}}
    else:
        pt.related_queries.return_value = {}

    return pt


# ---------------------------------------------------------------------------
# _cache_key
# ---------------------------------------------------------------------------

def test_cache_key_deterministic() -> None:
    k1 = _cache_key(["widget", "gadget"], "GB")
    k2 = _cache_key(["gadget", "widget"], "GB")
    assert k1 == k2


# ---------------------------------------------------------------------------
# Input validation
# ---------------------------------------------------------------------------

def test_no_search_terms_raises() -> None:
    with pytest.raises(ValueError, match="At least one"):
        get_demand_signal([])


def test_too_many_search_terms_raises() -> None:
    with pytest.raises(ValueError, match="at most 5"):
        get_demand_signal(["a", "b", "c", "d", "e", "f"])


# ---------------------------------------------------------------------------
# Cache hit
# ---------------------------------------------------------------------------

def test_cache_hit_returns_signal() -> None:
    payload = TrendsSignal(
        search_terms=["widget"], geo="GB", interest_over_time=[50, 60]
    ).model_dump()
    with patch("clients.trends_client.cache_get", return_value=payload), \
         patch("clients.trends_client.cache_set") as mock_set:
        result = get_demand_signal(["widget"], pytrends_instance=MagicMock())
        mock_set.assert_not_called()
    assert result.interest_over_time == [50, 60]


# ---------------------------------------------------------------------------
# Cache miss → live fetch
# ---------------------------------------------------------------------------

def test_cache_miss_fetches_and_caches() -> None:
    pt = _mock_pytrends(
        interest_values=[40, 50, 60, 55, 70],
        geo_data={"GB": 80, "US": 60},
        rising_data=["widget pro", "best widget"],
    )
    with patch("clients.trends_client.cache_get", return_value=None), \
         patch("clients.trends_client.cache_set") as mock_set, \
         patch("clients.trends_client.time") as mock_time:
        mock_time.sleep = MagicMock()
        result = get_demand_signal(["widget"], geo="GB", pytrends_instance=pt)
        mock_set.assert_called_once()

    assert result.interest_over_time == [40, 50, 60, 55, 70]
    assert result.peak_month_index == 4
    assert "widget pro" in result.rising_related_queries


# ---------------------------------------------------------------------------
# Empty interest series
# ---------------------------------------------------------------------------

def test_empty_interest_series() -> None:
    pt = _mock_pytrends()
    with patch("clients.trends_client.cache_get", return_value=None), \
         patch("clients.trends_client.cache_set"), \
         patch("clients.trends_client.time"):
        result = get_demand_signal(["obscure term"], pytrends_instance=pt)
    assert result.interest_over_time == []
    assert result.peak_month_index is None
