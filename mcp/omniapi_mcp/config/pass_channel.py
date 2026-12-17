"""OmniAPI Pass — universal cloud quota gateway protocol (1.5-M4 → 1.6-M5).

One single module owns the client side of the OmniAPI Pass protocol so the
settings layer, all six media/text modalities, agent harness dispatch, model
listings and REST API stay in lockstep:

* **Wire protocol** (implemented by ``worker/``):
  - ``GET  {base}/status``           (``Authorization: Bearer <code>``)
    -> Manifest v2: ``{ok, manifest_version, status, label, budget_usd,
       spent_usd, remaining_usd, modalities, providers, routes,
       dispatch_harnesses, allowed_models, default_models, expires_at}``
  - ``POST {base}/chat/completions`` (text — OpenAI-compatible + ``X-OmniAPI-Pass-Provider``)
  - ``POST {base}/images``           (image generation)
  - ``POST {base}/audio/speech``     (speech TTS)
  - ``POST {base}/audio/transcriptions`` (audio transcription STT)
  - ``POST {base}/music``            (music generation)
  - ``POST {base}/videos`` (+ status/content, video generation)
  - ``{base}/anthropic`` / ``{base}`` / ``{base}/gemini`` (harness dispatch gateways)
  - Responses carry ``X-OmniAPI-Pass-Remaining`` and ``X-OmniAPI-Pass-Spent``
    headers so the client updates its cached balance on every call without an
    extra round trip. HTTP 402 with ``code: "pass_exhausted"`` marks the pass
    exhausted immediately and lets callers fall back to BYOK.

* **Routing priority** (D87, D92):
  Pass first when active (code set, enabled, not exhausted/expired/revoked and
  modality/provider permitted by cloud manifest), automatic seamless fallback to
  personal BYOK keys when exhausted, paused, or when a requested model is outside
  Pass scope. Decoupled from OpenRouter: the cloud manifest declares which
  upstream providers (direct vendors and/or aggregators) and modalities are
  covered so new tiers unlock without shipping a new desktop build.

* **Offline sandbox** (``OMNIAPI_OFFLINE=1``):
  Never opens a network connection. Deterministic sandbox codes allow full
  end-to-end testing (including balance deduction and exhaustion handoff) with
  zero real API spend:
  - ``OMNI-BAD-*``      -> invalid code
  - ``OMNI-EXPIRED-*``  -> expired code
  - ``OMNI-ZERO-*``     -> exhausted ($0.00 / $2.00)
  - ``OMNI-LOW-*``      -> low balance ($0.0015 left; one text turn exhausts it)
  - ``OMNI-VIDEO-*``    -> active ($5.00, text + image + video unlocked)
  - ``OMNI-AUDIO-*``    -> active ($5.00, text + image + speech + transcription + music)
  - ``OMNI-DISPATCH-*`` -> active ($5.00, text + image + dispatch, all providers)
  - ``OMNI-PRO-*`` / ``OMNI-FULL-*`` -> active ($10.00, all 6 modalities + dispatch, all providers)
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
PASS_MANIFEST_VERSION = 2
PASS_MODALITIES = ("text", "image", "speech", "transcription", "music", "video", "dispatch")
PASS_MEDIA_MODALITIES = ("text", "image", "speech", "transcription", "music", "video")
DEFAULT_PASS_MODALITIES = ("text", "image")
DEFAULT_PASS_PROVIDERS = ("openrouter",)
PASS_DISPATCH_HARNESSES = ("claude", "codex", "gemini", "qwen", "kimi", "vibe", "grok")
DEFAULT_PASS_ROUTES: dict[str, str] = {
    "text": "/chat/completions",
    "image": "/images",
    "speech": "/audio/speech",
    "transcription": "/audio/transcriptions",
    "music": "/music",
    "video": "/videos",
    "dispatch_anthropic": "/anthropic",
    "dispatch_openai": "",
    "dispatch_gemini": "/gemini",
}
DEFAULT_PASS_MODELS: dict[str, str] = {
    "cheap": "deepseek/deepseek-chat",
    "standard": "google/gemini-2.5-flash",
    "strong": "anthropic/claude-sonnet-4.5",
    "image": "black-forest-labs/flux-2-pro",
    "speech": "gpt-4o-mini-tts",
    "transcription": "gpt-transcribe",
    "music": "music_v1",
}

# Vendor prefix mapping when bridging a direct-vendor model id through an OpenRouter upstream
_OPENROUTER_VENDOR_PREFIX: dict[str, str] = {
    "anthropic": "anthropic",
    "openai": "openai",
    "google": "google",
    "deepseek": "deepseek",
    "xai": "x-ai",
    "qwen": "qwen",
    "mistral": "mistralai",
    "moonshot": "moonshotai",
    "minimax": "minimax",
    "zai": "z-ai",
}

# Default upstream provider inferred for a direct-vendor modality when cloud unlocks
# the modality without listing specific vendor keys yet (e.g. legacy/minimal ticket).
_MODALITY_DEFAULT_PROVIDERS: dict[str, tuple[str, ...]] = {
    "speech": ("openai", "elevenlabs", "google"),
    "transcription": ("openai",),
    "music": ("elevenlabs", "kie", "google"),
    "video": ("openrouter", "google"),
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
        mods = [str(m).strip() for m in mods_raw if str(m).strip() in PASS_MODALITIES]
    else:
        mods = list(DEFAULT_PASS_MODALITIES)
    provs_raw = raw.get("providers")
    if isinstance(provs_raw, (list, tuple)):
        providers = [str(p).strip().lower() for p in provs_raw if str(p).strip()]
    else:
        providers = list(DEFAULT_PASS_PROVIDERS)
    if not providers:
        providers = list(DEFAULT_PASS_PROVIDERS)
    routes_raw = raw.get("routes")
    routes = dict(DEFAULT_PASS_ROUTES)
    if isinstance(routes_raw, dict):
        for k, v in routes_raw.items():
            if isinstance(k, str) and isinstance(v, str):
                routes[k.strip()] = v.strip()
    harnesses_raw = raw.get("dispatch_harnesses")
    if isinstance(harnesses_raw, (list, tuple)):
        dispatch_harnesses = [str(h).strip().lower() for h in harnesses_raw if str(h).strip().lower() in PASS_DISPATCH_HARNESSES]
    else:
        dispatch_harnesses = []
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
    mver = raw.get("manifest_version")
    try:
        manifest_version = int(mver) if mver is not None else PASS_MANIFEST_VERSION
    except (TypeError, ValueError):
        manifest_version = PASS_MANIFEST_VERSION
    return {
        "ok": bool(raw.get("ok", status not in ("invalid", "error"))),
        "manifest_version": manifest_version,
        "status": status,
        "label": str(raw.get("label") or "朋友試玩券"),
        "budget_usd": budget,
        "spent_usd": spent,
        "remaining_usd": remaining,
        "modalities": mods or list(DEFAULT_PASS_MODALITIES),
        "providers": providers,
        "routes": routes,
        "dispatch_harnesses": dispatch_harnesses,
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
    if upper.startswith("OMNI-PRO") or upper.startswith("OMNI-FULL"):
        return {
            "ok": True,
            "manifest_version": PASS_MANIFEST_VERSION,
            "status": "active",
            "label": "全通路方案（全模態＋派工）",
            "budget_usd": 10.0,
            "spent_usd": 0.0,
            "remaining_usd": 10.0,
            "modalities": list(PASS_MODALITIES),
            "providers": ["*"],
            "dispatch_harnesses": list(PASS_DISPATCH_HARNESSES),
            "allowed_models": [],
            "default_models": dict(DEFAULT_PASS_MODELS),
            "expires_at": "2027-01-31T23:59:59Z",
            "message": "離線沙盒模擬：已開通全六大模態、原廠直連與 Agent 派工",
            "simulated": True,
            "checked_at": time.time(),
        }
    if upper.startswith("OMNI-AUDIO"):
        return {
            "ok": True,
            "manifest_version": PASS_MANIFEST_VERSION,
            "status": "active",
            "label": "影音創作券（文字＋生圖＋語音＋轉錄＋音樂）",
            "budget_usd": 5.0,
            "spent_usd": 0.0,
            "remaining_usd": 5.0,
            "modalities": ["text", "image", "speech", "transcription", "music"],
            "providers": ["openrouter", "openai", "elevenlabs", "kie", "google"],
            "allowed_models": [],
            "default_models": dict(DEFAULT_PASS_MODELS),
            "expires_at": "2027-01-31T23:59:59Z",
            "message": "離線沙盒模擬：已開通文字、生圖、語音、轉錄與音樂",
            "simulated": True,
            "checked_at": time.time(),
        }
    if upper.startswith("OMNI-DISPATCH"):
        return {
            "ok": True,
            "manifest_version": PASS_MANIFEST_VERSION,
            "status": "active",
            "label": "Agent 派工測試券",
            "budget_usd": 5.0,
            "spent_usd": 0.0,
            "remaining_usd": 5.0,
            "modalities": ["text", "image", "dispatch"],
            "providers": ["*"],
            "dispatch_harnesses": list(PASS_DISPATCH_HARNESSES),
            "allowed_models": [],
            "default_models": dict(DEFAULT_PASS_MODELS),
            "expires_at": "2027-01-31T23:59:59Z",
            "message": "離線沙盒模擬：已開通文字、生圖與 Agent 派工",
            "simulated": True,
            "checked_at": time.time(),
        }
    if "VIDEO" in upper:
        return {
            "ok": True,
            "manifest_version": PASS_MANIFEST_VERSION,
            "status": "active",
            "label": "朋友試玩券（含短片解鎖）",
            "budget_usd": 5.0,
            "spent_usd": 0.0,
            "remaining_usd": 5.0,
            "modalities": ["text", "image", "video"],
            "providers": ["openrouter"],
            "allowed_models": [],
            "default_models": dict(DEFAULT_PASS_MODELS),
            "expires_at": "2027-01-31T23:59:59Z",
            "message": "離線沙盒模擬：已開通文字、生圖與短片",
            "simulated": True,
            "checked_at": time.time(),
        }
    return {
        "ok": True,
        "manifest_version": PASS_MANIFEST_VERSION,
        "status": "active",
        "label": "朋友試玩券（Beta 首波）",
        "budget_usd": 2.0,
        "spent_usd": 0.0,
        "remaining_usd": 2.0,
        "modalities": ["text", "image"],
        "providers": ["openrouter"],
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
    if model_id in allowed:
        return True
    # Also accept a match by canonical id (e.g. direct id vs vendor/id in allowed_models)
    from ..catalog.catalog import canonical_model_id

    target = canonical_model_id(model_id)
    return any(canonical_model_id(a) == target for a in allowed)


def pass_providers(state: Optional[dict[str, Any]]) -> list[str]:
    provs = (state or {}).get("providers")
    if isinstance(provs, (list, tuple)) and provs:
        return [str(p).strip().lower() for p in provs if str(p).strip()]
    return list(DEFAULT_PASS_PROVIDERS)


def pass_covers_provider(provider: Optional[str], state: Optional[dict[str, Any]], *, modality: Optional[str] = None) -> bool:
    """True when the Pass cloud manifest covers ``provider`` (directly or via wildcard ``*``)."""
    provs = pass_providers(state)
    if "*" in provs or "all" in provs:
        return True
    p = (provider or "").strip().lower()
    if p and p in provs:
        return True
    # When a ticket explicitly unlocks speech / transcription / music without enumerating
    # vendor names yet (still carrying default ["openrouter"]), allow the modality's standard vendors.
    if modality in _MODALITY_DEFAULT_PROVIDERS and provs == list(DEFAULT_PASS_PROVIDERS):
        return p in _MODALITY_DEFAULT_PROVIDERS[modality]
    return False


def pass_route_url(settings: Any, route_key: str) -> str:
    """Resolve the full gateway URL for ``route_key`` using the Pass base_url and manifest routes."""
    cfg = pass_config(settings)
    base = (getattr(cfg, "base_url", None) or DEFAULT_PASS_BASE_URL).rstrip("/")
    state = pass_state_for(settings) or {}
    routes = state.get("routes") if isinstance(state.get("routes"), dict) else {}
    sub = routes.get(route_key)
    if sub is None:
        sub = DEFAULT_PASS_ROUTES.get(route_key, "")
    sub = str(sub).strip()
    if sub.startswith(("http://", "https://")):
        return sub.rstrip("/")
    if not sub:
        return base
    return f"{base}/{sub.lstrip('/')}"


def _openrouter_twin_for(model_id: str, modality: str, provider_hint: Optional[str], state: Optional[dict[str, Any]]) -> Optional[str]:
    """Find an OpenRouter-namespaced model id equivalent to a direct-vendor model id."""
    from ..catalog import catalog
    from ..catalog.catalog import canonical_model_id

    target_canon = canonical_model_id(model_id)
    for entry in catalog.models(modality=modality, provider="openrouter", include_snapshots=True):
        if canonical_model_id(entry.id) == target_canon and _model_allowed(entry.id, state):
            return entry.id
    # Fallback: check Pass default models sharing the same canonical id
    defaults = (state or {}).get("default_models") or DEFAULT_PASS_MODELS
    for cand in defaults.values():
        if isinstance(cand, str) and "/" in cand and canonical_model_id(cand) == target_canon and _model_allowed(cand, state):
            return cand
    # Last resort for text/image when OpenRouter discovery hasn't populated the full list yet:
    # synthesize vendor/model for known direct vendors if no strict allowed_models list rejects it.
    if modality == "text" and provider_hint and provider_hint in _OPENROUTER_VENDOR_PREFIX:
        guess = f"{_OPENROUTER_VENDOR_PREFIX[provider_hint]}/{model_id}"
        if _model_allowed(guess, state):
            # Only synthesize if OpenRouter catalog has NOT been populated with live entries,
            # or if the guessed id is explicitly in allowed_models.
            or_ids = catalog.ids(provider="openrouter", modality="text", include_snapshots=True)
            allowed = (state or {}).get("allowed_models") or []
            if len(or_ids) <= 1 or guess in or_ids or guess in allowed:
                return guess
    return None


def resolve_pass_text_route(
    requested: Optional[str],
    settings: Any,
    *,
    provider_hint: Optional[str] = None,
) -> Optional[tuple[str, str]]:
    """Map a text request to ``(upstream_model_id, upstream_provider)`` for OmniAPI Pass,
    or ``None`` if Pass cannot serve it (caller falls back to BYOK).

    Decoupled from OpenRouter (D92):
    - If the Pass manifest covers the model's direct vendor (e.g. ``providers: ["*"]``
      or ``["anthropic", ...]``), keep the direct vendor model id and pass
      ``upstream_provider`` via ``X-OmniAPI-Pass-Provider``.
    - Otherwise, if the Pass manifest covers ``openrouter``, bridge direct-vendor
      catalog selections to their OpenRouter twin so Pass-only users never hit
      spurious "missing vendor key" errors when clicking a direct-vendor row.
    """
    if not is_pass_usable(settings, "text"):
        return None
    from ..catalog import catalog

    state = pass_state_for(settings)
    defaults = (state or {}).get("default_models") or DEFAULT_PASS_MODELS
    tiers = ("cheap", "standard", "strong")

    # 1) Unspecified or tier alias -> Pass's own tier mapping
    if not requested:
        from .user_settings import default_model

        def_chat = default_model(settings, "chat") or "cheap"
        if def_chat in tiers:
            cand = defaults.get(def_chat) or DEFAULT_PASS_MODELS[def_chat]
            if not _model_allowed(cand, state):
                return None
            prov = "openrouter" if "/" in cand else (catalog.provider_of(cand) or "openrouter")
            return (cand, prov)
        requested = def_chat

    if requested in tiers:
        cand = defaults.get(requested) or DEFAULT_PASS_MODELS[requested]
        if not _model_allowed(cand, state):
            return None
        prov = "openrouter" if "/" in cand else (catalog.provider_of(cand) or "openrouter")
        return (cand, prov)

    # 2) Already an OpenRouter-style namespaced id
    if "/" in requested:
        if pass_covers_provider("openrouter", state, modality="text") and _model_allowed(requested, state):
            return (requested, "openrouter")
        return None

    # 3) Direct vendor model id
    direct_provider = (provider_hint or catalog.provider_of(requested) or "").strip().lower()
    if direct_provider and pass_covers_provider(direct_provider, state, modality="text") and _model_allowed(requested, state):
        return (requested, direct_provider)

    # 4) Bridge direct vendor id to OpenRouter twin when Pass routes via OpenRouter
    if pass_covers_provider("openrouter", state, modality="text"):
        twin = _openrouter_twin_for(requested, "text", direct_provider or None, state)
        if twin:
            return (twin, "openrouter")

    return None


def resolve_pass_text_model(requested: Optional[str], settings: Any) -> Optional[str]:
    """Backwards-compatible wrapper returning only the upstream text model id."""
    route = resolve_pass_text_route(requested, settings)
    return route[0] if route else None


def resolve_pass_image_route(
    requested: Optional[str],
    settings: Any,
    *,
    provider_hint: Optional[str] = None,
) -> Optional[tuple[str, str]]:
    """Map an image request to ``(upstream_model_id, upstream_provider)`` for OmniAPI Pass."""
    if not is_pass_usable(settings, "image"):
        return None
    from ..catalog import catalog

    state = pass_state_for(settings)
    defaults = (state or {}).get("default_models") or DEFAULT_PASS_MODELS
    default_img = defaults.get("image") or DEFAULT_PASS_MODELS["image"]

    if not requested:
        if not _model_allowed(default_img, state):
            return None
        prov = "openrouter" if "/" in default_img else (catalog.provider_of(default_img, modality="image") or "openrouter")
        return (default_img, prov)

    if "/" in requested:
        if pass_covers_provider("openrouter", state, modality="image") and _model_allowed(requested, state):
            return (requested, "openrouter")
        return None

    direct_provider = (provider_hint or catalog.provider_of(requested, modality="image") or "").strip().lower()
    if direct_provider and pass_covers_provider(direct_provider, state, modality="image") and _model_allowed(requested, state):
        return (requested, direct_provider)

    if pass_covers_provider("openrouter", state, modality="image"):
        twin = _openrouter_twin_for(requested, "image", direct_provider or None, state)
        if twin:
            return (twin, "openrouter")

    return None


def resolve_pass_image_model(requested: Optional[str], settings: Any) -> Optional[str]:
    """Backwards-compatible wrapper returning only the upstream image model id."""
    route = resolve_pass_image_route(requested, settings)
    return route[0] if route else None


def _resolve_pass_direct_modality(
    modality: str,
    requested: Optional[str],
    settings: Any,
    *,
    provider_hint: Optional[str] = None,
) -> Optional[tuple[str, str]]:
    """Resolve ``speech``, ``transcription``, ``music``, or ``video`` against Pass manifest."""
    if not is_pass_usable(settings, modality):
        return None
    from ..catalog import catalog

    state = pass_state_for(settings)
    defaults = (state or {}).get("default_models") or DEFAULT_PASS_MODELS

    target = requested or defaults.get(modality) or DEFAULT_PASS_MODELS.get(modality)
    if not target:
        return None

    if "/" in target:
        if pass_covers_provider("openrouter", state, modality=modality) and _model_allowed(target, state):
            return (target, "openrouter")
        return None

    entry = catalog.get(target)
    direct_provider = (
        provider_hint
        or (entry.video_route if (entry and modality == "video" and entry.video_route) else None)
        or (entry.provider if entry else None)
        or catalog.provider_of(target, modality=modality)
        or ""
    ).strip().lower()
    if not direct_provider:
        # Unknown model id: allow if wildcard providers or modality default
        if pass_covers_provider("*", state, modality=modality) and _model_allowed(target, state):
            return (target, "omni_pass")
        return None
    if pass_covers_provider(direct_provider, state, modality=modality) and _model_allowed(target, state):
        return (target, direct_provider)
    return None


def resolve_pass_speech_route(requested: Optional[str], settings: Any, *, provider_hint: Optional[str] = None) -> Optional[tuple[str, str]]:
    return _resolve_pass_direct_modality("speech", requested, settings, provider_hint=provider_hint)


def resolve_pass_transcription_route(requested: Optional[str], settings: Any, *, provider_hint: Optional[str] = None) -> Optional[tuple[str, str]]:
    return _resolve_pass_direct_modality("transcription", requested, settings, provider_hint=provider_hint)


def resolve_pass_music_route(requested: Optional[str], settings: Any, *, provider_hint: Optional[str] = None) -> Optional[tuple[str, str]]:
    return _resolve_pass_direct_modality("music", requested, settings, provider_hint=provider_hint)


def resolve_pass_video_route(requested: Optional[str], settings: Any, *, provider_hint: Optional[str] = None) -> Optional[tuple[str, str]]:
    return _resolve_pass_direct_modality("video", requested, settings, provider_hint=provider_hint)


def pass_model_callable(entry: Any, settings: Any) -> bool:
    """Single source of truth for whether a catalog entry (ModelEntry or dict) can be called via Pass."""
    if isinstance(entry, dict):
        mid = str(entry.get("id") or "").strip()
        mod = str(entry.get("modality") or "text").strip()
        prov = str(entry.get("video_route") or entry.get("provider") or "").strip() or None
        online = entry.get("online")
        implemented = entry.get("implemented", True)
        status = entry.get("status")
    else:
        mid = str(getattr(entry, "id", "") or "").strip()
        mod = str(getattr(entry, "modality", "text") or "text").strip()
        prov = str(getattr(entry, "video_route", None) or getattr(entry, "provider", "") or "").strip() or None
        online = getattr(entry, "online", True)
        implemented = getattr(entry, "implemented", True)
        status = getattr(entry, "status", "current")

    if not mid or online is False or status == "retired":
        return False
    if mod in ("image", "video") and implemented is False:
        return False
    if not is_pass_usable(settings, mod):
        return False
    if mod == "text":
        return resolve_pass_text_route(mid, settings, provider_hint=prov) is not None
    if mod == "image":
        return resolve_pass_image_route(mid, settings, provider_hint=prov) is not None
    if mod == "speech":
        return resolve_pass_speech_route(mid, settings, provider_hint=prov) is not None
    if mod == "transcription":
        return resolve_pass_transcription_route(mid, settings, provider_hint=prov) is not None
    if mod == "music":
        return resolve_pass_music_route(mid, settings, provider_hint=prov) is not None
    if mod == "video":
        return resolve_pass_video_route(mid, settings, provider_hint=prov) is not None
    return False


def is_pass_dispatch_usable(settings: Any, harness: Optional[str] = None) -> bool:
    """True when Pass permits agent harness dispatch (and ``harness`` if given)."""
    if not is_pass_usable(settings, "dispatch"):
        return False
    if not harness:
        return True
    h = harness.strip().lower()
    if h not in PASS_DISPATCH_HARNESSES:
        return False
    state = pass_state_for(settings) or {}
    allowed_h = state.get("dispatch_harnesses") or []
    return not allowed_h or h in allowed_h


def resolve_pass_dispatch(
    harness: str,
    provider: str,
    model: str,
    settings: Any,
) -> Optional[dict[str, Any]]:
    """Compute Pass gateway injection info for an official CLI harness run, or ``None`` if not permitted.

    Never returns the raw invite code (adapters read ``settings.omni_pass.code`` directly
    at process-spawn time so credentials never touch ``RunSpec`` / SQLite).
    """
    h = (harness or "").strip().lower()
    if not is_pass_dispatch_usable(settings, h):
        return None
    state = pass_state_for(settings)
    if not _model_allowed(model, state):
        return None
    p = (provider or "").strip().lower()
    # Direct vendor coverage or OpenRouter gateway coverage (for Claude Code / OpenAI-compatible CLIs)
    covered = pass_covers_provider(p, state, modality="dispatch") or (
        h == "claude" and pass_covers_provider("openrouter", state, modality="dispatch")
    )
    if not covered:
        return None
    route_key = (
        "dispatch_anthropic"
        if h == "claude"
        else "dispatch_gemini"
        if h == "gemini"
        else "dispatch_openai"
    )
    return {
        "harness": h,
        "provider": p,
        "model": model,
        "route_key": route_key,
        "base_url": pass_route_url(settings, route_key),
    }


def pass_synthetic_models(settings: Any) -> dict[str, list[dict[str, Any]]]:
    """Minimal catalog entries for Pass default models so a brand-new user with
    zero BYOK keys still sees callable models in the UI even before live refresh."""
    out: dict[str, list[dict[str, Any]]] = {m: [] for m in PASS_MEDIA_MODALITIES}
    if not any(is_pass_usable(settings, m) for m in PASS_MEDIA_MODALITIES):
        return out
    from ..catalog.catalog import canonical_model_id, clean_model_name

    state = pass_state_for(settings)
    defaults = (state or {}).get("default_models") or DEFAULT_PASS_MODELS
    if is_pass_usable(settings, "text"):
        seen: set[str] = set()
        for tier, label in (("cheap", "體驗輕快"), ("standard", "體驗均衡"), ("strong", "體驗進階")):
            mid = defaults.get(tier) or DEFAULT_PASS_MODELS[tier]
            if mid in seen:
                continue
            seen.add(mid)
            out["text"].append({
                "id": mid,
                "canonical_id": canonical_model_id(mid),
                "provider": "openrouter" if "/" in mid else "omni_pass",
                "modality": "text",
                "name": clean_model_name(None, mid),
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
            "canonical_id": canonical_model_id(img_id),
            "provider": "openrouter" if "/" in img_id else "omni_pass",
            "modality": "image",
            "name": clean_model_name(None, img_id),
            "status": "current",
            "online": True,
            "implemented": True,
            "via_openrouter_image": "/" in img_id,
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
    usable = {mod: is_pass_usable(effective, mod) for mod in PASS_MODALITIES}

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
        "active": any(usable.values()),
        "ui_status": ui_status,
        "code": {**mask_code(code), "source": code_source if (code or code_source == "settings") else None},
        "base_url": base_url,
        "base_url_source": url_source,
        "default_base_url": DEFAULT_PASS_BASE_URL,
        "state": state,
        "usable": usable,
        "low_quota": is_low_quota(state),
    }
