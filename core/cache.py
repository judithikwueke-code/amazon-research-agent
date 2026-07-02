"""
Response Cache

File-based JSON cache for API responses. Prevents redundant calls, reduces
token spend, and supports the 20% rate-limit safety buffer (Rule 3.2) by
letting re-runs skip live API hits entirely.

Layout: cache/<client_name>/<safe_key>.json
Each file stores {"cached_at": unix_timestamp, "payload": <any JSON-serialisable value>}.
"""
import json
import time
from pathlib import Path
from typing import Any

CACHE_DIR = Path(__file__).parent.parent / "cache"


class CacheCorruptError(Exception):
    """Cache file exists but cannot be parsed as JSON."""


def _entry_path(client_name: str, key: str, base_dir: Path) -> Path:
    client_dir = base_dir / client_name
    client_dir.mkdir(parents=True, exist_ok=True)
    safe = key.replace("/", "_").replace(":", "_").replace(" ", "_")
    return client_dir / f"{safe}.json"


def cache_get(
    client_name: str,
    key: str,
    ttl_seconds: int,
    base_dir: Path | None = None,
) -> Any | None:
    """
    Return a cached value if it exists and has not expired.

    Parameters:
        client_name: API client identifier, used as a subdirectory (e.g. "keepa").
        key: Normalised request fingerprint.
        ttl_seconds: Maximum age in seconds before the entry is treated as a miss.
        base_dir: Override for the cache root. Defaults to cache/.

    Returns:
        The cached payload, or None on miss or expired entry.

    Raises:
        CacheCorruptError: The file exists but contains invalid JSON.
    """
    path = _entry_path(client_name, key, base_dir or CACHE_DIR)
    if not path.exists():
        return None

    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        raise CacheCorruptError(f"Corrupt cache file at {path}: {exc}") from exc

    if time.time() - doc.get("cached_at", 0) > ttl_seconds:
        path.unlink(missing_ok=True)
        return None

    return doc.get("payload")


def cache_set(
    client_name: str,
    key: str,
    payload: Any,
    base_dir: Path | None = None,
) -> None:
    """
    Write a value into the cache.

    Parameters:
        client_name: API client identifier.
        key: Normalised request fingerprint.
        payload: JSON-serialisable value to cache.
        base_dir: Override for the cache root. Defaults to cache/.
    """
    path = _entry_path(client_name, key, base_dir or CACHE_DIR)
    doc = {"cached_at": time.time(), "payload": payload}
    path.write_text(json.dumps(doc, default=str), encoding="utf-8")
