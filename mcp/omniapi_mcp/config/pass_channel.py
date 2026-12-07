"""OmniAPI Pass — trial invite code & official cloud quota channel (1.5-M4).

One single module owns the client side of the OmniAPI Pass protocol so the
settings layer, text/image/video routing, model listings and REST API stay in
lockstep:

* **Wire protocol** (implemented by ``worker/``):
  - ``GET  {base}/status``           (``Authorization: Bearer <code>``)
    -> ``{ok, status, label, budget_usd, spent_usd, remaining_usd,
          modalities, allowed_models, default_models, expires_at}``
  - ``POST {base}/chat/completions`` (OpenAI / OpenRouter compatible)
  - ``POST {base}/images``           (OpenRouter image compatible)
  - ``POST {base}/videos`` (+ status/content, only when ``video`` is in ``modalities``)
  - Responses carry ``X-OmniAPI-Pass-Remaining`` and ``X-OmniAPI-Pass-Spent``
    headers so the client updates its cached balance on every call without an
    extra round trip. HTTP 402 with ``code: "pass_exhausted"`` marks the pass
    exhausted immediately and lets callers fall back to BYOK.

* **Routing priority** (user decision):
  Pass first when active (code set, enabled, not exhausted/expired/revoked and
  modality permitted), automatic seamless fallback to personal BYOK keys when
  exhausted, paused, or when a requested model is outside Pass scope.

* **Offline sandbox** (``OMNIAPI_OFFLINE=1``):
  Never opens a network connection. Deterministic sandbox codes allow full
  end-to-end testing (including balance deduction and exhaustion handoff) with
  zero real API spend:
  - ``OMNI-BAD-*``   -> invalid code
  - ``OMNI-ZERO-*``  -> exhausted ($0.00 / $2.00)
  - ``OMNI-LOW-*``   -> low balance ($0.0015 left; one text turn exhausts it)
  - ``OMNI-VIDEO-*`` -> active ($5.00, text + image + video unlocked)
  - any other valid-shaped code -> active ($2.00, text + image)
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import time
import uuid
from pathlib import Path
from typing import Any, Mapping, Optional

import httpx

from ..catalog.paths import data_home
from ..devmode import offline
from ..providers.base import ProviderError
from .settings import DEFAULT_PASS_BASE_URL, Settings

logger = logging.getLogger(__name__)

PASS_PROVIDER_KEY = "omni_pass"
PASS_MODALITIES = ("text", "image", "video")
DEFAULT_PASS_MODALITIES = ("text", "image")
DEFAULT_PASS_MODELS: dict[str, str] = {
    "cheap": "deepseek/deepseek-chat",
    "standard": "google/gemini-2.5-flash",
    "strong": "anthropic/claude-sonnet-4.5",
    "image": "black-forest-labs/flux-2-pro",
}

MIN_CODE_LEN = 6
MAX_CODE_LEN = 128
LOW_QUOTA_USD = 0.20
LOW_QUOTA_RATIO = 0.15

#: Statuses that mean the pass cannot currently pay for requests
INACTIVE_STATUSES = frozenset({"exhausted", "expired", "revoked", "invalid"})


class PassExhaustedError(ProviderError):
    """Raised when the OmniAPI Pass quota is exhausted (HTTP 402)."""

    def __init__(self, message: str = "OmniAPI Pass 體驗額度已用完", *, remaining_usd: float = 0.0):
        super().__init__(
            message,
            provider_name=PASS_PROVIDER_KEY,
            error_code="PASS_EXHAUSTED",
            error_kind="quota",
        )
        self.remaining_usd = remaining_usd


class PassModalityBlockedError(ProviderError):
    """Raised when the invite code does not permit the requested modality."""

    def __init__(self, modality: str, message: Optional[str] = None):
        super().__init__(
            message or f"這組試玩邀請碼尚未開放 {modality} 模態",
            provider_name=PASS_PROVIDER_KEY,
            error_code="PASS_MODALITY_BLOCKED",
            error_kind="auth",
        )
        self.modality = modality


# ---------------------------------------------------------------- code hygiene
def normalize_code(value: Any) -> str:
    return str(value or "").strip()


def code_problem(code: str) -> Optional[str]:
    """Why ``code`` cannot be an invite code, or ``None``."""
    if not code:
        return "邀請碼不能是空的"
    if any(ch.isspace() for ch in code):
        return "邀請碼裡含有空白或換行（複製時可能多帶到字元）"
    if not code.isascii() or not code.isprintable():
        return "邀請碼含有無法辨識的非 ASCII 或控制字元"
    if len(code) < MIN_CODE_LEN:
        return f"邀請碼長度過短（至少需要 {MIN_CODE_LEN} 個字元）"
    if len(code) > MAX_CODE_LEN:
        return "邀請碼長度過長"
    return None


def mask_code(code: Optional[str]) -> dict[str, Any]:
    c = normalize_code(code)
    if not c:
        return {"set": False, "last4": None, "prefix": None}
    prefix = c.split("-", 1)[0] if "-" in c and len(c.split("-", 1)[0]) <= 8 else None
    return {
        "set": True,
        "last4": c[-4:] if len(c) >= 6 else None,
        "prefix": prefix,
    }


def _fingerprint(code: str, base_url: str) -> str:
    h = hashlib.sha256(f"{base_url.rstrip('/')}\n{code}".encode("utf-8")).hexdigest()
    return h[:20]


# ---------------------------------------------------------------- cache files
def _state_path() -> Path:
    return data_home() / "cache" / "pass_state.json"


def _sandbox_path() -> Path:
    return data_home() / "cache" / "pass_sandbox.json"


def _read_json(path: Path) -> dict[str, Any]:
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw) if raw.strip() else {}
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, OSError, ValueError):
        return {}


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    body = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    try:
        tmp.write_text(body, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass


def load_cached_state(code: str, base_url: str) -> Optional[dict[str, Any]]:
    if not code:
        return None
    fp = _fingerprint(code, base_url)
    store = _read_json(_state_path())
    entry = store.get(fp)
    return dict(entry) if isinstance(entry, dict) else None


def save_cached_state(code: str, base_url: str, state: dict[str, Any]) -> dict[str, Any]:
    fp = _fingerprint(code, base_url)
    store = _read_json(_state_path())
    clean = _normalize_state(state)
    store[fp] = clean
    # Keep at most 12 recent fingerprints so the cache stays tiny
    if len(store) > 12:
        keys = sorted(store, key=lambda k: float((store.get(k) or {}).get("checked_at") or 0.0))
        for old in keys[:-12]:
            store.pop(old, None)
    _write_json(_state_path(), store)
    return clean


def clear_cached_state(code: Optional[str] = None, base_url: Optional[str] = None) -> None:
    p = _state_path()
    if code and base_url:
        store = _read_json(p)
        if store.pop(_fingerprint(code, base_url), None) is not None:
            _write_json(p, store)
        return
    try:
        p.unlink()
    except FileNotFoundError:
        pass


def _normalize_state(raw: Mapping[str, Any]) -> dict[str, Any]:
    budget = _to_float(raw.get("budget_usd"))
    spent = _to_float(raw.get("spent_usd"))
    remaining = _to_float(raw.get("remaining_usd"))
    if remaining is None and budget is not None and spent is not None:
        remaining = max(0.0, round(budget - spent, 6))
    if spent is None and budget is not None and remaining is not None:
        spent = max(0.0, round(budget - remaining, 6))
    mods_raw = raw.get("modalities")
    if isinstance(mods_raw, (list, tuple)):
        mods = [m for m in mods_raw if m in PASS_MODALITIES]
    else:
        mods = list(DEFAULT_PASS_MODALITIES)
    allowed_raw = raw.get("allowed_models")
    allowed = [str(m).strip() for m in allowed_raw if str(m).strip()] if isinstance(allowed_raw, (list, tuple)) else []
    defaults_raw = raw.get("default_models")
    defaults = dict(DEFAULT_PASS_MODELS)
    if isinstance(defaults_raw, dict):
        for k, v in defaults_raw.items():
            if isinstance(k, str) and isinstance(v, str) and v.strip():
                defaults[k] = v.strip()
    status = str(raw.get("status") or ("exhausted" if (remaining is not None and remaining <= 0) else "active"))
    if status == "active" and remaining is not None and remaining <= 0:
        status = "exhausted"
    return {
        "ok": bool(raw.get("ok", status not in ("invalid", "error"))),
        "status": status,
        "label": str(raw.get("label") or "朋友試玩券"),
        "budget_usd": budget,
        "spent_usd": spent,
        "remaining_usd": remaining,
        "modalities": mods or list(DEFAULT_PASS_MODALITIES),
        "allowed_models": allowed,
        "default_models": defaults,
        "expires_at": raw.get("expires_at"),
        "checked_at": float(raw.get("checked_at") or time.time()),
        "simulated": bool(raw.get("simulated", False)),
        "message": raw.get("message"),
        "reason": raw.get("reason"),
    }


def _to_float(v: Any) -> Optional[float]:
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
        return f if f == f else None  # drop NaN
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- sandbox simulation
def _sandbox_initial(code: str) -> dict[str, Any]:
    upper = code.upper()
    if upper.startswith("OMNI-BAD") or upper in ("INVALID", "BAD-CODE"):
        return {
            "ok": False,
            "status": "invalid",
            "reason": "invalid",
            "message": "離線沙盒：查無這組邀請碼（測試用無效碼）",
            "simulated": True,
            "checked_at": time.time(),
        }
    if upper.startswith("OMNI-EXPIRED"):
        return {
            "ok": False,
            "status": "expired",
            "reason": "expired",
            "label": "已過期體驗券",
            "budget_usd": 2.0,
            "spent_usd": 0.4,
            "remaining_usd": 0.0,
            "modalities": ["text", "image"],
            "default_models": dict(DEFAULT_PASS_MODELS),
            "expires_at": "2026-01-01T00:00:00Z",
            "message": "這組邀請碼已超過使用期限",
            "simulated": True,
            "checked_at": time.time(),
        }
    if upper.startswith("OMNI-ZERO"):
        return {
            "ok": True,
            "status": "exhausted",
            "label": "朋友試玩券（已用盡示意）",
            "budget_usd": 2.0,
            "spent_usd": 2.0,
            "remaining_usd": 0.0,
            "modalities": ["text", "image"],
            "allowed_models": [],
            "default_models": dict(DEFAULT_PASS_MODELS),
            "expires_at": "2027-01-31T23:59:59Z",
            "message": "這組邀請碼的體驗額度已用盡",
            "simulated": True,
            "checked_at": time.time(),
        }
    if upper.startswith("OMNI-LOW"):
        return {
            "ok": True,
            "status": "active",
            "label": "朋友試玩券（低額度測試）",
            "budget_usd": 2.0,
            "spent_usd": 1.9985,
            "remaining_usd": 0.0015,
            "modalities": ["text", "image"],
            "allowed_models": [],
            "default_models": dict(DEFAULT_PASS_MODELS),
            "expires_at": "2027-01-31T23:59:59Z",
            "message": "離線沙盒模擬：剩餘低額度",
            "simulated": True,
            "checked_at": time.time(),
        }
    if "VIDEO" in upper:
        return {
            "ok": True,
            "status": "active",
            "label": "朋友試玩券（含短片解鎖）",
            "budget_usd": 5.0,
            "spent_usd": 0.0,
            "remaining_usd": 5.0,
            "modalities": ["text", "image", "video"],
            "allowed_models": [],
            "default_models": dict(DEFAULT_PASS_MODELS),
            "expires_at": "2027-01-31T23:59:59Z",
            "message": "離線沙盒模擬：已開通文字、生圖與短片",
            "simulated": True,
            "checked_at": time.time(),
        }
    return {
        "ok": True,
        "status": "active",
        "label": "朋友試玩券（Beta 首波）",
        "budget_usd": 2.0,
        "spent_usd": 0.0,
        "remaining_usd": 2.0,
        "modalities": ["text", "image"],
        "allowed_models": [],
        "default_models": dict(DEFAULT_PASS_MODELS),
        "expires_at": "2027-01-31T23:59:59Z",
        "message": "離線沙盒模擬：已開通文字與生圖",
        "simulated": True,
        "checked_at": time.time(),
    }


def _sandbox_get(code: str, base_url: str) -> dict[str, Any]:
    fp = _fingerprint(code, base_url)
    store = _read_json(_sandbox_path())
    if fp in store and isinstance(store[fp], dict):
        entry = dict(store[fp])
        entry["checked_at"] = time.time()
        return _normalize_state(entry)
    init = _sandbox_initial(code)
    if init.get("ok"):
        norm = _normalize_state(init)
        store[fp] = norm
        _write_json(_sandbox_path(), store)
        return norm
    return init


def record_sandbox_spend(code: str, base_url: str, amount_usd: float) -> dict[str, Any]:
    """Deduct simulated spend in offline sandbox; raises PassExhaustedError if empty."""
    fp = _fingerprint(code, base_url)
    cur = _sandbox_get(code, base_url)
    if not cur.get("ok") or cur.get("status") in INACTIVE_STATUSES:
        raise PassExhaustedError("這組試玩邀請碼的體驗額度已用完", remaining_usd=0.0)
    rem = float(cur.get("remaining_usd") or 0.0)
    if rem <= 0:
        mark_exhausted(code, base_url)
        raise PassExhaustedError("這組試玩邀請碼的體驗額度已用完", remaining_usd=0.0)
    charge = max(0.0, float(amount_usd))
    budget = float(cur.get("budget_usd") or 2.0)
    spent = min(budget, round(float(cur.get("spent_usd") or 0.0) + charge, 6))
    new_rem = max(0.0, round(budget - spent, 6))
    cur["spent_usd"] = spent
    cur["remaining_usd"] = new_rem
    cur["status"] = "exhausted" if new_rem <= 0 else "active"
    cur["checked_at"] = time.time()
    store = _read_json(_sandbox_path())
    store[fp] = cur
    _write_json(_sandbox_path(), store)
    return save_cached_state(code, base_url, cur)


# ---------------------------------------------------------------- remote verify & sync
async def verify_pass(
    code: str,
    base_url: Optional[str] = None,
    *,
    timeout: float = 10.0,
    save_cache: bool = True,
) -> dict[str, Any]:
    """Verify an invite code against the OmniAPI Pass relay (or offline sandbox)."""
    c = normalize_code(code)
    base = (base_url or DEFAULT_PASS_BASE_URL).rstrip("/")
    out: dict[str, Any] = {"code": mask_code(c), "base_url": base, "checked_at": time.time()}
    problem = code_problem(c)
    if problem:
        return {**out, "ok": False, "status": "invalid", "reason": "format", "message": problem}
    if offline():
        sim = _sandbox_get(c, base)
        if save_cache and sim.get("ok"):
            save_cached_state(c, base, sim)
        return {**out, **sim}
    url = f"{base}/status"
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            r = await client.get(
                url,
                headers={"Authorization": f"Bearer {c}", "X-Title": "OmniAPI"},
            )
    except httpx.TimeoutException:
        return {**out, "ok": False, "status": "error", "reason": "timeout", "message": "體驗伺服器回應逾時，請稍後再試"}
    except httpx.HTTPError as e:
        return {**out, "ok": False, "status": "error", "reason": "network", "message": f"無法連線到體驗伺服器（{type(e).__name__}）"}

    body: dict[str, Any] = {}
    try:
        parsed = r.json()
        if isinstance(parsed, dict):
            body = parsed
    except ValueError:
        body = {}

    if r.status_code == 401:
        msg = _err_msg(body) or "體驗伺服器無法辨識這組邀請碼"
        return {**out, "ok": False, "status": "invalid", "reason": "invalid", "message": msg}
    if r.status_code == 402:
        state = _normalize_state({**body, "ok": True, "status": "exhausted", "remaining_usd": 0.0, "checked_at": time.time()})
        if save_cache:
            save_cached_state(c, base, state)
        return {**out, **state}
    if r.status_code == 403:
        code_name = _err_code(body)
        status = "expired" if code_name == "pass_expired" else "revoked" if code_name == "pass_revoked" else "invalid"
        msg = _err_msg(body) or "這組邀請碼目前無法使用"
        state = _normalize_state({**body, "ok": False, "status": status, "reason": status, "message": msg, "checked_at": time.time()})
        if save_cache:
            save_cached_state(c, base, state)
        return {**out, **state}
    if r.status_code >= 400:
        msg = _err_msg(body) or f"體驗伺服器回應錯誤（HTTP {r.status_code}）"
        return {**out, "ok": False, "status": "error", "reason": "http_error", "http_status": r.status_code, "message": msg}

    state = _normalize_state({**body, "ok": True, "checked_at": time.time()})
    if save_cache:
        save_cached_state(c, base, state)
    return {**out, **state}


def _err_msg(body: dict[str, Any]) -> str:
    err = body.get("error")
    if isinstance(err, dict):
        return str(err.get("message") or "").strip()
    if isinstance(err, str):
        return err.strip()
    return str(body.get("message") or "").strip()


def _err_code(body: dict[str, Any]) -> str:
    err = body.get("error")
    if isinstance(err, dict):
        return str(err.get("code") or "").strip().lower()
    return str(body.get("code") or "").strip().lower()


def sync_quota_from_headers(code: str, base_url: str, headers: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """Update cached balance from ``X-OmniAPI-Pass-Remaining`` / ``-Spent`` headers."""
    if not code or not headers:
        return None
    lower = {str(k).lower(): v for k, v in headers.items()}
    rem = _to_float(lower.get("x-omniapi-pass-remaining"))
    spent = _to_float(lower.get("x-omniapi-pass-spent"))
    budget = _to_float(lower.get("x-omniapi-pass-budget"))
    if rem is None and spent is None and budget is None:
        return None
    cur = load_cached_state(code, base_url) or _normalize_state({"ok": True, "status": "active"})
    if budget is not None:
        cur["budget_usd"] = budget
    if spent is not None:
        cur["spent_usd"] = spent
    if rem is not None:
        cur["remaining_usd"] = max(0.0, rem)
        cur["status"] = "exhausted" if rem <= 0 else "active"
    cur["checked_at"] = time.time()
    return save_cached_state(code, base_url, cur)


def mark_exhausted(code: str, base_url: str) -> dict[str, Any]:
    cur = load_cached_state(code, base_url) or _normalize_state({"ok": True, "status": "exhausted"})
    cur["status"] = "exhausted"
    cur["remaining_usd"] = 0.0
    if cur.get("budget_usd") is not None:
        cur["spent_usd"] = cur["budget_usd"]
    cur["checked_at"] = time.time()
    return save_cached_state(code, base_url, cur)


def publish_pass_event(settings: Settings, event_type: str = "pass.updated", extra: Optional[dict[str, Any]] = None) -> None:
    """Best-effort broadcast on the daemon EventBus when running inside the daemon."""
    try:
        import asyncio
        from ..runtime import runtime
        from .user_settings import normalize_overlay, read_overlay

        ctx = runtime.context
        if ctx is None or ctx.bus is None:
            return
        overlay = normalize_overlay(read_overlay())
        payload: dict[str, Any] = {
            "type": event_type,
            "pass": describe_pass(settings, settings, overlay),
        }
        if extra:
            payload.update(extra)
        loop = asyncio.get_running_loop()
        loop.create_task(ctx.bus.publish(payload))
    except Exception:  # pragma: no cover - no running loop or outside daemon
        pass


# ---------------------------------------------------------------- usability & routing
def pass_config(settings: Any) -> Optional[Any]:
    return getattr(settings, "omni_pass", None)


def pass_state_for(settings: Any) -> Optional[dict[str, Any]]:
    cfg = pass_config(settings)
    if not cfg or not getattr(cfg, "code", ""):
        return None
    cached = load_cached_state(cfg.code, cfg.base_url)
    if cached is not None:
        return cached
    if offline():
        return _sandbox_get(cfg.code, cfg.base_url)
    return None


def is_pass_usable(settings: Any, modality: str = "text") -> bool:
    """True when OmniAPI Pass is configured, enabled, not exhausted/expired,
    and permits ``modality``."""
    cfg = pass_config(settings)
    if not cfg or not getattr(cfg, "enabled", False):
        return False
    code = normalize_code(getattr(cfg, "code", ""))
    if not code or code_problem(code):
        return False
    state = pass_state_for(settings)
    if state is not None:
        if not state.get("ok", True) or state.get("status") in INACTIVE_STATUSES:
            return False
        rem = state.get("remaining_usd")
        if rem is not None and float(rem) <= 0:
            return False
        mods = state.get("modalities") or list(DEFAULT_PASS_MODALITIES)
        return modality in mods
    # Never verified yet: allow text & image optimistically, keep video locked until confirmed
    return modality in DEFAULT_PASS_MODALITIES


def is_low_quota(state: Optional[dict[str, Any]]) -> bool:
    if not state or state.get("status") != "active":
        return False
    rem = _to_float(state.get("remaining_usd"))
    budget = _to_float(state.get("budget_usd"))
    if rem is None or rem <= 0:
        return False
    if rem <= LOW_QUOTA_USD:
        return True
    if budget and budget > 0 and (rem / budget) <= LOW_QUOTA_RATIO:
        return True
    return False


def _model_allowed(model_id: str, state: Optional[dict[str, Any]]) -> bool:
    allowed = (state or {}).get("allowed_models") or []
    if not allowed:
        return True
    return model_id in allowed


def resolve_pass_text_model(requested: Optional[str], settings: Any) -> Optional[str]:
    """Map ``requested`` (None / tier / direct id / OpenRouter id) to an
    OpenRouter-shaped model id that OmniAPI Pass can serve, or ``None`` if the
    request should go straight to BYOK."""
    if not is_pass_usable(settings, "text"):
        return None
    from ..catalog import catalog
    from ..catalog.catalog import canonical_model_id

    state = pass_state_for(settings)
    defaults = (state or {}).get("default_models") or DEFAULT_PASS_MODELS
    tiers = ("cheap", "standard", "strong")

    # 1) Unspecified or tier alias -> Pass's own tier mapping
    if not requested:
        from .user_settings import default_model

        def_chat = default_model(settings, "chat") or "cheap"
        if def_chat in tiers:
            cand = defaults.get(def_chat) or DEFAULT_PASS_MODELS[def_chat]
            return cand if _model_allowed(cand, state) else None
        requested = def_chat

    if requested in tiers:
        cand = defaults.get(requested) or DEFAULT_PASS_MODELS[requested]
        return cand if _model_allowed(cand, state) else None

    # 2) Already an OpenRouter-style namespaced id
    if "/" in requested:
        return requested if _model_allowed(requested, state) else None

    # 3) Direct vendor model id -> look for an OpenRouter twin with the same canonical id
    target_canon = canonical_model_id(requested)
    for entry in catalog.models(modality="text", provider="openrouter", include_snapshots=True):
        if canonical_model_id(entry.id) == target_canon and _model_allowed(entry.id, state):
            return entry.id

    # 4) Check if any default pass model shares the same canonical id
    for cand in defaults.values():
        if "/" in cand and canonical_model_id(cand) == target_canon and _model_allowed(cand, state):
            return cand

    return None


def resolve_pass_image_model(requested: Optional[str], settings: Any) -> Optional[str]:
    """Map an image model request to a Pass-callable OpenRouter image model id,
    or ``None`` if Pass cannot serve it."""
    if not is_pass_usable(settings, "image"):
        return None
    state = pass_state_for(settings)
    defaults = (state or {}).get("default_models") or DEFAULT_PASS_MODELS
    default_img = defaults.get("image") or DEFAULT_PASS_MODELS["image"]

    if not requested:
        return default_img if _model_allowed(default_img, state) else None
    if "/" in requested:
        return requested if _model_allowed(requested, state) else None
    return None


def pass_synthetic_models(settings: Any) -> dict[str, list[dict[str, Any]]]:
    """Minimal catalog entries for Pass default models so a brand-new user with
    zero BYOK keys still sees callable text and image models in the UI."""
    if not is_pass_usable(settings, "text") and not is_pass_usable(settings, "image"):
        return {"text": [], "image": []}
    state = pass_state_for(settings)
    defaults = (state or {}).get("default_models") or DEFAULT_PASS_MODELS
    out: dict[str, list[dict[str, Any]]] = {"text": [], "image": []}
    if is_pass_usable(settings, "text"):
        seen: set[str] = set()
        for tier, label in (("cheap", "體驗輕快"), ("standard", "體驗均衡"), ("strong", "體驗進階")):
            mid = defaults.get(tier) or DEFAULT_PASS_MODELS[tier]
            if mid in seen:
                continue
            seen.add(mid)
            out["text"].append({
                "id": mid,
                "provider": "openrouter",
                "modality": "text",
                "name": f"{mid.split('/')[-1]}",
                "status": "current",
                "online": True,
                "via_pass": True,
                "pass_tier": tier,
                "note": f"OmniAPI Pass {label}推薦",
                "capabilities": {"vision": tier != "cheap", "tools": True},
                "pricing": None,
            })
    if is_pass_usable(settings, "image"):
        img_id = defaults.get("image") or DEFAULT_PASS_MODELS["image"]
        out["image"].append({
            "id": img_id,
            "provider": "openrouter",
            "modality": "image",
            "name": img_id.split("/")[-1],
            "status": "current",
            "online": True,
            "implemented": True,
            "via_openrouter_image": True,
            "via_pass": True,
            "note": "OmniAPI Pass 體驗生圖推薦",
            "image_params": {
                "resolutions": [],
                "qualities": [],
                "aspect_ratios": ["1:1", "16:9", "9:16", "4:3", "3:4"],
                "output_formats": ["png", "jpeg", "webp"],
                "backgrounds": [],
                "seed": False,
                "max_n": 1,
                "min_references": 0,
                "max_references": 0,
            },
            "pricing": {"unit": "per_image", "default": 0.04},
        })
    return out


# ---------------------------------------------------------------- describe for /api/settings
def describe_pass(effective: Settings, env_only: Settings, overlay: dict[str, Any]) -> dict[str, Any]:
    """Public view of OmniAPI Pass for ``GET /api/settings`` and WS events.
    Never exposes the full invite code."""
    eff = getattr(effective, "omni_pass", None)
    env = getattr(env_only, "omni_pass", None)
    o_pass = overlay.get("pass") or {}

    code = normalize_code(getattr(eff, "code", "") if eff else "")
    base_url = (getattr(eff, "base_url", None) or DEFAULT_PASS_BASE_URL).rstrip("/")
    enabled = bool(getattr(eff, "enabled", True)) if eff else True

    if "code" in o_pass:
        code_source: Optional[str] = "settings"
    elif env and normalize_code(getattr(env, "code", "")):
        code_source = "env"
    else:
        code_source = None

    if "base_url" in o_pass:
        url_source = "settings"
    elif env and "base_url" in env.model_fields_set:
        url_source = "env"
    else:
        url_source = "default"

    state = pass_state_for(effective) if code else None
    usable_text = is_pass_usable(effective, "text")
    usable_image = is_pass_usable(effective, "image")
    usable_video = is_pass_usable(effective, "video")

    # Derived high-level UI status: unconfigured | active | low | exhausted | paused | invalid | expired
    if not code:
        ui_status = "unconfigured"
    elif not enabled:
        ui_status = "paused"
    elif state and state.get("status") in INACTIVE_STATUSES:
        ui_status = str(state["status"])
    elif state and is_low_quota(state):
        ui_status = "low"
    else:
        ui_status = "active"

    return {
        "configured": bool(code),
        "enabled": enabled,
        "active": bool(usable_text or usable_image or usable_video),
        "ui_status": ui_status,
        "code": {**mask_code(code), "source": code_source if (code or code_source == "settings") else None},
        "base_url": base_url,
        "base_url_source": url_source,
        "default_base_url": DEFAULT_PASS_BASE_URL,
        "state": state,
        "usable": {
            "text": usable_text,
            "image": usable_image,
            "video": usable_video,
        },
        "low_quota": is_low_quota(state),
    }
