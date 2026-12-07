"""Remote hot-update cache for ``catalog.json`` and ``popularity.json``.

Allows installed desktop builds to receive updated curated model lists,
shutdown notices, non-text modality models and Artificial Analysis rankings
directly from the public GitHub repository without shipping a new installer.

Safety guarantees:
* Never fetches in an offline sandbox (``OMNIAPI_OFFLINE=1``).
* Validates downloaded JSON (schema version + ``validate()``) before writing.
* Only overrides bundled files when the remote copy is strictly newer, so
  upgrading to a newer app build never gets downgraded by an older cache.
"""

from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from .paths import cache_dir

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://raw.githubusercontent.com/TipsyDrifter/omniapi/main/mcp/omniapi_mcp/catalog"
ENV_BASE_URL = "OMNIAPI_CATALOG_BASE_URL"
CACHE_TTL_SECONDS = 24 * 3600
FETCH_TIMEOUT = 8.0
SUPPORTED_CATALOG_VERSION = 1


def remote_catalog_path() -> Path:
    return cache_dir() / "remote-catalog.json"


def remote_popularity_path() -> Path:
    return cache_dir() / "remote-popularity.json"


def _meta_path() -> Path:
    return cache_dir() / "remote-catalog-meta.json"


def configured_base_url(override: str | None = None) -> str | None:
    raw = os.environ.get(ENV_BASE_URL) if override is None else override
    if raw is None:
        return DEFAULT_BASE_URL
    s = raw.strip().rstrip("/")
    if not s or s.lower() in ("0", "off", "false", "none", "disabled"):
        return None
    return s


def catalog_version_key(doc: dict[str, Any]) -> tuple[str, int]:
    """Monotonic freshness key for ``catalog.json``: ``(updated_date, revision)``."""
    updated = str(doc.get("updated") or "").strip()
    rev = doc.get("revision")
    return (updated, int(rev) if isinstance(rev, int) and not isinstance(rev, bool) else 0)


def popularity_version_key(doc: dict[str, Any]) -> tuple[str, int]:
    """Monotonic freshness key for ``popularity.json``: ``(fetched_at, revision)``."""
    stamp = str(doc.get("fetched_at") or doc.get("updated") or "").strip()
    rev = doc.get("revision")
    return (stamp, int(rev) if isinstance(rev, int) and not isinstance(rev, bool) else 0)


def _read_json(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        return doc if isinstance(doc, dict) else None
    except Exception:
        return None


def _write_json_atomic(path: Path, doc: dict[str, Any]) -> None:
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def read_meta() -> dict[str, Any]:
    return _read_json(_meta_path()) or {}


def _write_meta(meta: dict[str, Any]) -> None:
    try:
        _write_json_atomic(_meta_path(), meta)
    except Exception as e:
        logger.warning("Could not write remote catalog meta: %s", e)


def _curated_ids(doc: dict[str, Any]) -> dict[str, set[str]]:
    curated: dict[str, set[str]] = {}
    for m in doc.get("models") or []:
        if isinstance(m, dict) and m.get("modality") and m.get("id"):
            curated.setdefault(str(m["modality"]), set()).update([str(m["id"]), *map(str, m.get("aliases") or [])])
    return curated


def select_catalog_path(bundled: Path) -> tuple[Path, str]:
    """Return ``(active_path, source)`` where ``source`` is ``'remote'`` only
    when the cached remote catalog is valid and strictly newer than ``bundled``."""
    from .catalog import validate

    rc = remote_catalog_path()
    remote_doc = _read_json(rc)
    bundled_doc = _read_json(bundled)
    if (
        remote_doc is not None
        and remote_doc.get("version") == SUPPORTED_CATALOG_VERSION
        and not validate(remote_doc)
        and (bundled_doc is None or catalog_version_key(remote_doc) > catalog_version_key(bundled_doc))
    ):
        return rc, "remote"
    return bundled, "bundled"


def select_popularity_path(bundled: Path) -> tuple[Path, str]:
    """Return ``(active_path, source)`` where ``source`` is ``'remote'`` only
    when the cached remote popularity file is valid and strictly newer than ``bundled``."""
    from .popularity import validate as validate_popularity

    rp = remote_popularity_path()
    remote_doc = _read_json(rp)
    bundled_doc = _read_json(bundled)
    if (
        remote_doc is not None
        and not validate_popularity(remote_doc)
        and (bundled_doc is None or popularity_version_key(remote_doc) > popularity_version_key(bundled_doc))
    ):
        return rp, "remote"
    return bundled, "bundled"


@dataclass
class RemoteRefreshResult:
    checked_at: float = 0.0
    from_cache: bool = False
    catalog_changed: bool = False
    popularity_changed: bool = False
    catalog_updated: str | None = None
    popularity_updated: str | None = None
    error: str | None = None


async def _fetch_file(
    client: httpx.AsyncClient,
    url: str,
    *,
    etag: str | None = None,
) -> tuple[dict[str, Any] | None, str | None, bool]:
    """Return ``(doc_or_none, new_etag, not_modified)``."""
    headers = {"Accept": "application/json", "User-Agent": "OmniAPI"}
    if etag:
        headers["If-None-Match"] = etag
    resp = await client.get(url, headers=headers)
    if resp.status_code == 304:
        return None, etag, True
    resp.raise_for_status()
    doc = resp.json()
    if not isinstance(doc, dict):
        raise ValueError(f"{url} did not return a JSON object")
    return doc, resp.headers.get("etag") or etag, False


async def refresh(
    *,
    bundled_catalog: Path,
    bundled_popularity: Path,
    force: bool = False,
    ttl: float = CACHE_TTL_SECONDS,
    base_url: str | None = None,
    timeout: float = FETCH_TIMEOUT,
) -> RemoteRefreshResult:
    """Fetch remote ``catalog.json`` and ``popularity.json`` if due, validate
    them, and save to cache. Never raises; never hits the network offline."""
    from ..devmode import offline
    from .catalog import validate
    from .popularity import validate as validate_popularity

    meta = read_meta()
    now = time.time()
    last_checked = float(meta.get("checked_at") or 0.0)
    if not force and last_checked and now - last_checked < ttl:
        return RemoteRefreshResult(
            checked_at=last_checked,
            from_cache=True,
            catalog_updated=meta.get("catalog_updated"),
            popularity_updated=meta.get("popularity_updated"),
        )
    base = configured_base_url(base_url)
    if offline() or not base:
        return RemoteRefreshResult(
            checked_at=last_checked,
            from_cache=True,
            catalog_updated=meta.get("catalog_updated"),
            popularity_updated=meta.get("popularity_updated"),
        )

    etags: dict[str, str] = dict(meta.get("etags") or {})
    errors: list[str] = []
    cat_changed = False
    pop_changed = False
    bundled_cat = _read_json(bundled_catalog) or {}
    bundled_pop = _read_json(bundled_popularity) or {}
    active_cat_doc = _read_json(remote_catalog_path()) or bundled_cat

    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
        # 1) catalog.json
        try:
            doc, new_etag, not_mod = await _fetch_file(
                client,
                f"{base}/catalog.json",
                etag=None if force else etags.get("catalog"),
            )
            if new_etag:
                etags["catalog"] = new_etag
            if not not_mod and doc is not None:
                if doc.get("version") != SUPPORTED_CATALOG_VERSION:
                    errors.append(f"catalog.json: unsupported version {doc.get('version')!r}")
                else:
                    problems = validate(doc)
                    if problems:
                        errors.append(f"catalog.json validation failed ({len(problems)} issues)")
                    elif catalog_version_key(doc) > catalog_version_key(bundled_cat):
                        prev = _read_json(remote_catalog_path())
                        if prev != doc:
                            _write_json_atomic(remote_catalog_path(), doc)
                            cat_changed = True
                        active_cat_doc = doc
                    meta["catalog_updated"] = doc.get("updated")
        except Exception as e:
            errors.append(f"catalog.json: {type(e).__name__}: {e}")

        # 2) popularity.json
        try:
            pdoc, new_etag, not_mod = await _fetch_file(
                client,
                f"{base}/popularity.json",
                etag=None if force else etags.get("popularity"),
            )
            if new_etag:
                etags["popularity"] = new_etag
            if not not_mod and pdoc is not None:
                problems = validate_popularity(pdoc, _curated_ids(active_cat_doc))
                if problems:
                    errors.append(f"popularity.json validation failed ({len(problems)} issues)")
                elif popularity_version_key(pdoc) > popularity_version_key(bundled_pop):
                    prev = _read_json(remote_popularity_path())
                    if prev != pdoc:
                        _write_json_atomic(remote_popularity_path(), pdoc)
                        pop_changed = True
                meta["popularity_updated"] = pdoc.get("fetched_at") or pdoc.get("updated")
        except Exception as e:
            errors.append(f"popularity.json: {type(e).__name__}: {e}")

    meta["checked_at"] = now
    meta["etags"] = etags
    meta["error"] = "; ".join(errors) if errors else None
    _write_meta(meta)
    if errors:
        logger.warning("Remote catalog refresh partial/failed: %s", meta["error"])
    elif cat_changed or pop_changed:
        logger.info("Remote catalog updated (catalog=%s, popularity=%s)", cat_changed, pop_changed)

    return RemoteRefreshResult(
        checked_at=now,
        from_cache=False,
        catalog_changed=cat_changed,
        popularity_changed=pop_changed,
        catalog_updated=meta.get("catalog_updated"),
        popularity_updated=meta.get("popularity_updated"),
        error=meta.get("error"),
    )
