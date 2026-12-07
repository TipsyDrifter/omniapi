"""Community text-model metadata from ``models.dev`` (public, no API key).

Direct providers' ``/models`` endpoints (OpenAI, Anthropic, Google, DeepSeek)
report which ids are online, not their per-token pricing or capabilities.
This module caches a slimmed projection of ``https://models.dev/api.json``
covering only those four direct providers so newly released text models get
pricing, context window and capability flags automatically without waiting for
a new app build.

In an offline sandbox (``OMNIAPI_OFFLINE=1``) no network call ever leaves.
"""

from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from .paths import cache_dir

logger = logging.getLogger(__name__)

MODELS_DEV_URL = "https://models.dev/api.json"
ENV_URL = "OMNIAPI_MODELS_DEV_URL"
DIRECT_PROVIDERS = (
    "openai",
    "anthropic",
    "google",
    "deepseek",
    "xai",
    "minimax",
    "moonshot",
    "zai",
    "qwen",
    "mistral",
)

#: models.dev top-level vendor keys -> our catalog provider keys
VENDOR_ALIASES: dict[str, str] = {
    "openai": "openai",
    "anthropic": "anthropic",
    "google": "google",
    "deepseek": "deepseek",
    "xai": "xai",
    "x-ai": "xai",
    "minimax": "minimax",
    "moonshot": "moonshot",
    "moonshotai": "moonshot",
    "zai": "zai",
    "zhipuai": "zai",
    "z-ai": "zai",
    "qwen": "qwen",
    "alibaba": "qwen",
    "mistral": "mistral",
    "mistralai": "mistral",
}
CACHE_TTL_SECONDS = 24 * 3600
FETCH_TIMEOUT = 10.0

_NON_TEXT_TYPES = frozenset({"image", "embedding", "audio", "video", "speech", "transcription", "music", "rerank"})


def _norm_id(model_id: str) -> str:
    return model_id.strip().lower().replace(".", "-")


def _cache_path() -> Path:
    return cache_dir() / "models-dev.json"


def _configured_url(override: str | None = None) -> str | None:
    raw = os.environ.get(ENV_URL) if override is None else override
    if raw is None:
        return MODELS_DEV_URL
    s = raw.strip()
    if not s or s.lower() in ("0", "off", "false", "none", "disabled"):
        return None
    return s


@dataclass
class ModelsDevSnapshot:
    #: provider -> {model_id -> slimmed models.dev entry}
    models: dict[str, dict[str, dict[str, Any]]] = field(default_factory=dict)
    fetched_at: float = 0.0
    from_cache: bool = False
    error: str | None = None
    _norm_index: dict[str, dict[str, dict[str, Any]]] = field(default_factory=dict, repr=False, compare=False)

    def __post_init__(self) -> None:
        self._rebuild_index()

    def _rebuild_index(self) -> None:
        idx: dict[str, dict[str, dict[str, Any]]] = {}
        for prov, entries in self.models.items():
            if not isinstance(entries, dict):
                continue
            pidx: dict[str, dict[str, Any]] = {}
            for mid, item in entries.items():
                if isinstance(item, dict):
                    pidx[_norm_id(mid)] = item
            idx[prov] = pidx
        self._norm_index = idx

    def lookup(self, provider: str, model_id: str) -> dict[str, Any] | None:
        """Find a direct provider's model entry by exact id, falling back to
        dot-vs-dash normalised spelling within the same provider."""
        entries = self.models.get(provider)
        if not entries:
            return None
        hit = entries.get(model_id)
        if hit is not None:
            return hit
        return (self._norm_index.get(provider) or {}).get(_norm_id(model_id))

    def count(self) -> int:
        return sum(len(v) for v in self.models.values() if isinstance(v, dict))


def slim_document(raw: dict[str, Any]) -> dict[str, dict[str, dict[str, Any]]]:
    """Keep only direct-provider text models and the fields OmniAPI uses."""
    out: dict[str, dict[str, dict[str, Any]]] = {}
    if not isinstance(raw, dict):
        return out
    # Process canonical provider keys before secondary vendor aliases so
    # primary entries win if models.dev lists both (e.g. zai & zhipuai).
    ordered_keys = sorted(
        (k for k in raw if k in VENDOR_ALIASES),
        key=lambda k: (0 if k in DIRECT_PROVIDERS else 1, k),
    )
    for raw_prov in ordered_keys:
        prov = VENDOR_ALIASES[raw_prov]
        pdoc = raw.get(raw_prov)
        if not isinstance(pdoc, dict):
            continue
        raw_models = pdoc.get("models")
        if not isinstance(raw_models, dict):
            continue
        kept = out.setdefault(prov, {})
        for mid, item in raw_models.items():
            if not isinstance(mid, str) or not isinstance(item, dict) or mid in kept:
                continue
            mtype = str(item.get("type") or "").lower()
            if mtype in _NON_TEXT_TYPES:
                continue
            mods = item.get("modalities")
            if isinstance(mods, dict):
                outputs = mods.get("output")
                if isinstance(outputs, list) and outputs and "text" not in [str(x).lower() for x in outputs]:
                    continue
            slim: dict[str, Any] = {}
            for k in ("name", "cost", "limit", "tool_call", "reasoning", "modalities", "status"):
                if k in item and item[k] is not None:
                    slim[k] = item[k]
            if slim:
                kept[mid] = slim
        if not kept:
            out.pop(prov, None)
    return out


def extract_fields(item: dict[str, Any]) -> dict[str, Any]:
    """Convert one slimmed models.dev entry into OmniAPI ModelEntry fields."""
    out: dict[str, Any] = {}
    if isinstance(item.get("name"), str) and item["name"].strip():
        out["name"] = item["name"].strip()

    cost = item.get("cost")
    if isinstance(cost, dict):
        inp = cost.get("input")
        outp = cost.get("output")
        if (
            isinstance(inp, (int, float))
            and not isinstance(inp, bool)
            and isinstance(outp, (int, float))
            and not isinstance(outp, bool)
            and inp >= 0
            and outp >= 0
        ):
            pricing: dict[str, Any] = {"input": float(inp), "output": float(outp), "source": "models.dev"}
            cr = cost.get("cache_read")
            if isinstance(cr, (int, float)) and not isinstance(cr, bool) and cr >= 0:
                pricing["cached_input"] = float(cr)
            out["pricing"] = pricing

    limit = item.get("limit")
    if isinstance(limit, dict):
        ctx = limit.get("context")
        if isinstance(ctx, int) and not isinstance(ctx, bool) and ctx > 0:
            out["context"] = ctx
        max_out = limit.get("output")
        if isinstance(max_out, int) and not isinstance(max_out, bool) and max_out > 0:
            out["max_output"] = max_out

    caps: dict[str, Any] = {}
    if isinstance(item.get("tool_call"), bool):
        caps["tools"] = item["tool_call"]
    if isinstance(item.get("reasoning"), bool):
        caps["reasoning"] = item["reasoning"]
    mods = item.get("modalities")
    if isinstance(mods, dict) and isinstance(mods.get("input"), list):
        inputs = {str(x).lower() for x in mods["input"]}
        caps["vision"] = "image" in inputs
        if "audio" in inputs:
            caps["audio_input"] = True
        if "pdf" in inputs:
            caps["files"] = True
    if caps:
        out["capabilities"] = caps
    return out


def load_cached() -> ModelsDevSnapshot | None:
    p = _cache_path()
    if not p.exists():
        return None
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        models = raw.get("models")
        if not isinstance(models, dict):
            return None
        return ModelsDevSnapshot(
            models=models,
            fetched_at=float(raw.get("fetched_at", 0.0)),
            from_cache=True,
        )
    except Exception as e:
        logger.warning("Ignoring corrupt models.dev cache: %s", e)
        return None


def save_cached(snap: ModelsDevSnapshot) -> None:
    try:
        p = _cache_path()
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps({"fetched_at": snap.fetched_at, "models": snap.models}, ensure_ascii=False),
            encoding="utf-8",
        )
        tmp.replace(p)
    except Exception as e:
        logger.warning("Could not write models.dev cache: %s", e)


async def fetch_models_dev(url: str = MODELS_DEV_URL, *, timeout: float = FETCH_TIMEOUT) -> dict[str, dict[str, dict[str, Any]]]:
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
        resp = await client.get(url, headers={"Accept": "application/json", "User-Agent": "OmniAPI"})
        resp.raise_for_status()
        data = resp.json()
    return slim_document(data)


async def refresh(
    *,
    force: bool = False,
    ttl: float = CACHE_TTL_SECONDS,
    url: str | None = None,
    timeout: float = FETCH_TIMEOUT,
) -> ModelsDevSnapshot:
    """Cache-first fetch of ``models.dev/api.json``; never raises, never hits
    the network in an offline sandbox."""
    from ..devmode import offline

    cached = load_cached()
    now = time.time()
    if cached and not force and now - cached.fetched_at < ttl:
        return cached
    target = _configured_url(url)
    if offline() or not target:
        return cached or ModelsDevSnapshot()
    try:
        models = await fetch_models_dev(target, timeout=timeout)
        snap = ModelsDevSnapshot(models=models, fetched_at=now, from_cache=False)
        save_cached(snap)
        logger.info("Refreshed models.dev index (%d direct-provider text models)", snap.count())
        return snap
    except Exception as e:
        msg = f"{type(e).__name__}: {e}"
        logger.warning("models.dev refresh failed (%s); using cache=%s", msg, bool(cached))
        if cached:
            cached.error = msg
            return cached
        return ModelsDevSnapshot(error=msg)
