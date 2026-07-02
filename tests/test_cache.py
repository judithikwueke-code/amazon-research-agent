"""Tests for core/cache.py."""
import json
import time
from pathlib import Path

import pytest

from core.cache import CacheCorruptError, cache_get, cache_set


def test_cache_miss_returns_none(tmp_path: Path) -> None:
    result = cache_get("keepa", "asin_X", ttl_seconds=3600, base_dir=tmp_path)
    assert result is None


def test_cache_hit_returns_payload(tmp_path: Path) -> None:
    cache_set("keepa", "asin_A", {"title": "Widget"}, base_dir=tmp_path)
    result = cache_get("keepa", "asin_A", ttl_seconds=3600, base_dir=tmp_path)
    assert result == {"title": "Widget"}


def test_cache_expired_returns_none(tmp_path: Path) -> None:
    cache_set("keepa", "asin_old", {"title": "Old"}, base_dir=tmp_path)
    path = tmp_path / "keepa" / "asin_old.json"
    doc = json.loads(path.read_text())
    doc["cached_at"] = time.time() - 7200  # 2 hours ago
    path.write_text(json.dumps(doc))

    result = cache_get("keepa", "asin_old", ttl_seconds=3600, base_dir=tmp_path)
    assert result is None


def test_expired_entry_is_deleted(tmp_path: Path) -> None:
    cache_set("keepa", "asin_del", {"x": 1}, base_dir=tmp_path)
    path = tmp_path / "keepa" / "asin_del.json"
    doc = json.loads(path.read_text())
    doc["cached_at"] = time.time() - 9999
    path.write_text(json.dumps(doc))

    cache_get("keepa", "asin_del", ttl_seconds=3600, base_dir=tmp_path)
    assert not path.exists()


def test_corrupt_cache_raises(tmp_path: Path) -> None:
    (tmp_path / "keepa").mkdir()
    (tmp_path / "keepa" / "bad_key.json").write_text("not json", encoding="utf-8")
    with pytest.raises(CacheCorruptError):
        cache_get("keepa", "bad_key", ttl_seconds=3600, base_dir=tmp_path)


def test_different_clients_isolated(tmp_path: Path) -> None:
    cache_set("keepa", "asin_1", {"src": "keepa"}, base_dir=tmp_path)
    cache_set("paapi", "asin_1", {"src": "paapi"}, base_dir=tmp_path)

    assert cache_get("keepa", "asin_1", 3600, base_dir=tmp_path) == {"src": "keepa"}
    assert cache_get("paapi", "asin_1", 3600, base_dir=tmp_path) == {"src": "paapi"}


def test_overwrite_updates_payload(tmp_path: Path) -> None:
    cache_set("keepa", "asin_B", {"v": 1}, base_dir=tmp_path)
    cache_set("keepa", "asin_B", {"v": 2}, base_dir=tmp_path)
    assert cache_get("keepa", "asin_B", 3600, base_dir=tmp_path) == {"v": 2}


def test_key_with_slashes_safe(tmp_path: Path) -> None:
    cache_set("trends", "uk/widgets/monthly", [1, 2, 3], base_dir=tmp_path)
    result = cache_get("trends", "uk/widgets/monthly", 3600, base_dir=tmp_path)
    assert result == [1, 2, 3]
