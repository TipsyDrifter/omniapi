"""Record every MCP tool call: a row in the store and two bus events
(``call.started`` / ``call.finished``). Installed by wrapping ``mcp.tool``
in server.py so the 14 tool handlers stay untouched.

The wrapper preserves the handler's signature (``functools.wraps`` sets
``__wrapped__``, which ``inspect.signature`` follows), so FastMCP still
derives the JSON schema from the original parameters.
"""

from __future__ import annotations

import asyncio
import contextvars
import functools
import inspect
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional

logger = logging.getLogger(__name__)


@dataclass
class CallScope:
    """Set by a caller that runs a tool handler on someone else's behalf (the
    GUI's generation jobs): names the door the call came through, and gets
    told which call row and which works it produced."""

    source: str
    call_id: Optional[str] = None
    artifacts: list[dict[str, Any]] = field(default_factory=list)
    #: where the request came from beyond the door, e.g. ``{conversation_id,
    #: message_id}`` for a generation a chat proposed (1.2-M4): the ledger row
    #: gets the conversation, the works get all of it in their ``meta``
    links: dict[str, Any] = field(default_factory=dict)


call_scope: contextvars.ContextVar[Optional[CallScope]] = contextvars.ContextVar("omniapi_call_scope", default=None)

_MAX_ARG_CHARS = 2000
_MAX_RESULT_CHARS = 1500
_MAX_TEXT_ARG_CHARS = 200_000
_MAX_TEXT_RESULT_CHARS = 200_000
_MAX_LIST_ITEMS = 50
_MAX_TEXT_LIST_ITEMS = 500
_FULL_TEXT_TOOLS = frozenset({"complete_text"})
_SECRET_KEYS = ("api_key", "token", "authorization", "password")


def _trim_value(v: Any, limit: int, *, list_limit: int = _MAX_LIST_ITEMS) -> Any:
    """Shrink base64 blobs / long strings so the DB stays small."""
    if isinstance(v, str):
        if v.startswith("data:") and ";base64," in v[:96] and len(v) > 512:
            mime = v.split(";", 1)[0]
            return f"<{mime} base64, {len(v)} chars>"
        if len(v) > limit:
            return v[:limit] + f"…[+{len(v) - limit} chars]"
        return v
    if isinstance(v, dict):
        return {k: ("***" if k.lower() in _SECRET_KEYS else _trim_value(x, limit, list_limit=list_limit)) for k, x in v.items()}
    if isinstance(v, list):
        return [_trim_value(x, limit, list_limit=list_limit) for x in v[:list_limit]]
    return v


def summarize_args(kwargs: dict[str, Any], *, tool: str | None = None) -> dict[str, Any]:
    full = tool in _FULL_TEXT_TOOLS
    limit = _MAX_TEXT_ARG_CHARS if full else _MAX_ARG_CHARS
    list_limit = _MAX_TEXT_LIST_ITEMS if full else _MAX_LIST_ITEMS
    out = {}
    for k, v in kwargs.items():
        if v is None:
            continue
        if k in ("image_data", "mask_data", "audio_data") and isinstance(v, str):
            out[k] = f"<{len(v)} chars>"
        elif k == "additional_images" and isinstance(v, list):
            out[k] = f"<{len(v)} images>"
        else:
            out[k] = _trim_value(v, limit, list_limit=list_limit)
    return out


def summarize_result(result: Any, *, tool: str | None = None) -> Any:
    full = tool in _FULL_TEXT_TOOLS
    limit = _MAX_TEXT_RESULT_CHARS if full else _MAX_RESULT_CHARS
    list_limit = _MAX_TEXT_LIST_ITEMS if full else _MAX_LIST_ITEMS
    if isinstance(result, dict):
        slim = {k: v for k, v in result.items() if k not in ("audio_base64", "image_base64", "data")}
        return _trim_value(slim, limit, list_limit=list_limit)
    return _trim_value(result, limit, list_limit=list_limit)


def extract_call_meta(result: Any) -> dict[str, Any]:
    """Pull model / provider / cost / usage / ticket-ness out of a tool result."""
    meta: dict[str, Any] = {}
    if not isinstance(result, dict):
        return meta
    meta["model"] = result.get("model") or (result.get("metadata") or {}).get("model")
    meta["provider"] = result.get("provider") or (result.get("metadata") or {}).get("provider")
    cost = result.get("cost_usd")
    if cost is None:
        ce = result.get("cost_estimate") or (result.get("metadata") or {}).get("cost_estimate")
        if isinstance(ce, dict):
            cost = ce.get("estimated_cost_usd")
        elif isinstance(ce, (int, float)):
            cost = ce
    meta["cost_usd"] = cost
    # the cost is an estimate (the vendor reported none and the catalog price was applied): the tool says so itself
    md = result.get("metadata") if isinstance(result.get("metadata"), dict) else {}
    meta["cost_estimated"] = bool(cost is not None and (result.get("cost_estimated") is True or md.get("cost_estimated") is True))
    meta["usage"] = result.get("usage")
    meta["ticket"] = result.get("status") == "running" and bool(result.get("task_id"))
    meta["error"] = result.get("error") if isinstance(result.get("error"), str) else None
    return meta


def make_recorded(get_context: Callable[[], Any], source: str = "mcp"):
    """Return a decorator that records calls using the runtime context
    returned by ``get_context()`` (must expose ``.store`` and ``.bus``)."""

    def recorded(fn: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
        tool_name = fn.__name__

        @functools.wraps(fn)
        async def wrapper(*args: Any, **kwargs: Any) -> Any:
            from .artifacts import CallInfo, current_call, index_result
            from .artifacts.fakes import FAKEABLE, SANDBOX_PROVIDER_TOOLS, fake_generate
            from .devmode import PAID_TOOLS, dev_enabled, offline, offline_message

            ctx = None
            try:
                ctx = get_context()
            except Exception:
                ctx = None
            fake = False
            if tool_name in PAID_TOOLS and offline():
                # an offline sandbox never reaches a vendor. A development sandbox answers the
                # generation tools with stand-ins (recorded and indexed like the real thing);
                # everything else is refused, and nothing is recorded because nothing happened
                fake = dev_enabled() and tool_name in FAKEABLE and ctx is not None
                if not fake:
                    return {"error": offline_message(f"the '{tool_name}' tool"), "status": "refused"}
                if tool_name in SANDBOX_PROVIDER_TOOLS:
                    fake = False  # the tool runs as itself; its provider is the sandbox's stand-in
            store = getattr(ctx, "store", None)
            bus = getattr(ctx, "bus", None)
            scope = call_scope.get()
            door = scope.source if scope else source
            t0 = time.perf_counter()
            call_id = None
            stored_args = summarize_args(kwargs, tool=tool_name)
            bus_args = summarize_args(kwargs) if tool_name in _FULL_TEXT_TOOLS else stored_args
            if store is not None:
                try:
                    call_id = await store.call_started(tool_name, stored_args, source=door,
                                                       conversation_id=(scope.links.get("conversation_id") if scope else None))
                except Exception as e:  # never let bookkeeping break a tool
                    logger.debug("call_started failed: %s", e)
            if scope is not None:
                scope.call_id = call_id
            if bus is not None:
                await bus.publish({"type": "call.started", "call_id": call_id, "tool": tool_name, "args": bus_args})
            # who is calling: read by the works index, also from a job that outlives this call
            call_info = CallInfo(tool=tool_name, args=dict(kwargs), call_id=call_id, source=door, links=dict(scope.links) if scope else {})
            token = current_call.set(call_info)
            try:
                result = await (fake_generate(tool_name, kwargs, ctx) if fake else fn(*args, **kwargs))
            except (Exception, asyncio.CancelledError) as e:  # a cancelled call still closes its ledger row
                current_call.reset(token)
                dur = int((time.perf_counter() - t0) * 1000)
                if store is not None and call_id:
                    try:
                        await store.call_finished(call_id, status="error", duration_ms=dur, error=f"{type(e).__name__}: {e}"[:1000])
                    except Exception:
                        pass
                if bus is not None:
                    await bus.publish({"type": "call.finished", "call_id": call_id, "tool": tool_name, "status": "error", "duration_ms": dur, "error": str(e)[:300]})
                raise
            current_call.reset(token)
            dur = int((time.perf_counter() - t0) * 1000)
            indexed = await index_result(ctx, call_info, result)  # a ticket indexes nothing here; the job does when it lands
            if scope is not None:
                scope.artifacts.extend(indexed)
            meta = extract_call_meta(result)
            if tool_name == "get_job_result":
                # the cost belongs to the call that started the job (settled on its own row
                # when the job lands); counting it here too would bill the same work twice
                meta["cost_usd"] = None
                meta["cost_estimated"] = False
            status = "ticket" if meta.get("ticket") else ("error" if meta.get("error") else "ok")
            if store is not None and call_id:
                try:
                    await store.call_finished(
                        call_id,
                        status=status,
                        duration_ms=dur,
                        model=meta.get("model"),
                        provider=meta.get("provider"),
                        cost_usd=meta.get("cost_usd"),
                        cost_estimated=bool(meta.get("cost_estimated")),
                        usage=meta.get("usage"),
                        result=summarize_result(result, tool=tool_name),
                        error=meta.get("error"),
                    )
                except Exception as e:
                    logger.debug("call_finished failed: %s", e)
            if bus is not None:
                await bus.publish(
                    {
                        "type": "call.finished",
                        "call_id": call_id,
                        "tool": tool_name,
                        "status": status,
                        "duration_ms": dur,
                        "model": meta.get("model"),
                        "provider": meta.get("provider"),
                        "cost_usd": meta.get("cost_usd"),
                        "cost_estimated": bool(meta.get("cost_estimated")),
                    }
                )
            return result

        # FastMCP reads the signature to build the schema; make sure the
        # wrapper reports the original one even if something bypasses __wrapped__.
        wrapper.__signature__ = inspect.signature(fn)  # type: ignore[attr-defined]
        return wrapper

    return recorded
