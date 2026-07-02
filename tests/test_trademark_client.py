"""Tests for clients/trademark_client.py — HTTP calls are mocked."""
from unittest.mock import MagicMock, patch

import requests
import pytest

from clients.trademark_client import (
    TrademarkHit,
    TrademarkResult,
    check_trademark,
    _search_uspto,
    _search_euipo,
    _search_ukipo,
)


def _ok_session(json_payload: dict) -> requests.Session:
    session = MagicMock(spec=requests.Session)
    session.headers = {}
    resp = MagicMock()
    resp.json.return_value = json_payload
    resp.raise_for_status = MagicMock()
    session.get.return_value = resp
    return session


# ---------------------------------------------------------------------------
# Registry-level helpers
# ---------------------------------------------------------------------------

def test_search_uspto_parses_hits() -> None:
    payload = {"trademarkResponses": [
        {"markIdentification": "WIDGET PRO", "caseStatusDescription": "REGISTERED", "ownerName": "Acme"},
    ]}
    hits = _search_uspto("widget pro", _ok_session(payload))
    assert len(hits) == 1
    assert hits[0].registry == "USPTO"
    assert hits[0].mark == "WIDGET PRO"
    assert hits[0].owner == "Acme"


def test_search_euipo_parses_hits() -> None:
    payload = {"results": [
        {"wordingOfTheGoodsAndServicesText": "WIDGET", "statusCode": "REGISTERED", "applicantName": "EU Corp"},
    ]}
    hits = _search_euipo("widget", _ok_session(payload))
    assert len(hits) == 1
    assert hits[0].registry == "EUIPO"


def test_search_ukipo_parses_hits() -> None:
    payload = {"trademarks": [
        {"trademarkName": "MY WIDGET", "status": "Registered", "owner": "UK Ltd"},
    ]}
    hits = _search_ukipo("my widget", _ok_session(payload))
    assert len(hits) == 1
    assert hits[0].registry == "UKIPO"


# ---------------------------------------------------------------------------
# check_trademark — cache hit
# ---------------------------------------------------------------------------

def test_cache_hit_returns_result() -> None:
    payload = TrademarkResult(
        query="widget", ip_review_required=True,
        registries_checked=["USPTO"],
    ).model_dump()
    with patch("clients.trademark_client.cache_get", return_value=payload):
        result = check_trademark("widget")
    assert result.ip_review_required is True


# ---------------------------------------------------------------------------
# check_trademark — no hits
# ---------------------------------------------------------------------------

def test_no_hits_no_ip_required() -> None:
    empty_session = _ok_session({})
    with patch("clients.trademark_client.cache_get", return_value=None), \
         patch("clients.trademark_client.cache_set"), \
         patch("clients.trademark_client._search_uspto", return_value=[]), \
         patch("clients.trademark_client._search_euipo", return_value=[]), \
         patch("clients.trademark_client._search_ukipo", return_value=[]):
        result = check_trademark("unique unregistered term")
    assert result.ip_review_required is False
    assert result.hits == []
    assert len(result.registries_checked) == 3


# ---------------------------------------------------------------------------
# check_trademark — hit sets ip_review_required
# ---------------------------------------------------------------------------

def test_hit_sets_ip_review_required() -> None:
    hit = TrademarkHit(registry="USPTO", mark="WIDGET", status="REGISTERED")
    with patch("clients.trademark_client.cache_get", return_value=None), \
         patch("clients.trademark_client.cache_set"), \
         patch("clients.trademark_client._search_uspto", return_value=[hit]), \
         patch("clients.trademark_client._search_euipo", return_value=[]), \
         patch("clients.trademark_client._search_ukipo", return_value=[]):
        result = check_trademark("widget")
    assert result.ip_review_required is True
    assert len(result.hits) == 1


# ---------------------------------------------------------------------------
# check_trademark — registry unavailable sets pending
# ---------------------------------------------------------------------------

def test_registry_failure_sets_pending() -> None:
    def boom(*a, **kw):
        raise requests.RequestException("connection error")

    with patch("clients.trademark_client.cache_get", return_value=None), \
         patch("clients.trademark_client.cache_set"), \
         patch("clients.trademark_client._search_uspto", side_effect=boom), \
         patch("clients.trademark_client._search_euipo", return_value=[]), \
         patch("clients.trademark_client._search_ukipo", return_value=[]):
        result = check_trademark("widget")

    assert "USPTO" in result.registries_pending
    assert result.ip_review_required is True  # pending → must review
    assert "EUIPO" in result.registries_checked
