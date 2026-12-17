"""Text completion capability — chat/text providers.

Modality: text -> text (chat completions).

Provider families:

* ``OpenAITextProvider`` and its dialect subclasses (DeepSeek, Gemini's
  OpenAI-compatible endpoint, OpenRouter) share the OpenAI wire format; each
  subclass only flips dialect flags and the base URL.
* ``AnthropicTextProvider`` speaks the Messages API natively and converts
  the OpenAI-shaped messages/tools OmniAPI uses everywhere into Anthropic
  blocks and back.

Model rosters are *dynamic*: ``get_supported_models()`` unions the static
fallback set with whatever the model catalog knows for the provider (curated
+ live discovery), so a new model a vendor ships is callable the moment the
provider lists it.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, AsyncIterator

from openai import AsyncOpenAI

from ..catalog import catalog
from ..providers.base import ProviderConfig, ProviderError

logger = logging.getLogger(__name__)


@dataclass
class TextResult:
    """Standardized text-completion response across providers."""

    text: str
    model: str
    metadata: dict[str, Any] = field(default_factory=dict)
    reasoning: str | None = None  # chain-of-thought when the provider exposes it
    finish_reason: str | None = None
    usage: dict[str, Any] | None = None
    tool_calls: list[dict[str, Any]] | None = None  # OpenAI-shaped
    cost_usd: float | None = None  # provider-reported cost (OpenRouter) if any
    provider_response: dict[str, Any] | None = None


#: message keys starting with this are OmniAPI's own (replay data one vendor
#: needs back, e.g. Anthropic's signed thinking blocks); never sent as-is
PRIVATE_KEY_PREFIX = "_"


def public_message(msg: dict[str, Any]) -> dict[str, Any]:
    """A message without OmniAPI's private replay keys."""
    if not any(isinstance(k, str) and k.startswith(PRIVATE_KEY_PREFIX) for k in msg):
        return msg
    return {k: v for k, v in msg.items() if not (isinstance(k, str) and k.startswith(PRIVATE_KEY_PREFIX))}


class ToolCallAssembler:
    """Put OpenAI-style streamed tool calls back together.

    A streamed chunk's ``delta.tool_calls`` carries fragments keyed by
    ``index``: the first names the call (``id``, ``function.name``), later
    ones append to ``function.arguments``. Some OpenAI-compatible servers send
    a whole call in one fragment, or leave ``index`` out; a fragment without
    an index joins the call with the same ``id``, else starts a new one. Any
    extra field a fragment carries (Gemini's ``extra_content`` with the thought
    signature) is kept on the call, so it goes back to the vendor unchanged.
    """

    def __init__(self) -> None:
        self._calls: dict[Any, dict[str, Any]] = {}
        self._order: list[Any] = []

    @staticmethod
    def _plain(obj: Any) -> dict[str, Any]:
        if isinstance(obj, dict):
            return obj
        if hasattr(obj, "model_dump"):
            return obj.model_dump(exclude_none=True)
        return {k: v for k, v in vars(obj).items() if not k.startswith("_") and v is not None} if hasattr(obj, "__dict__") else {}

    def add(self, fragment: Any) -> None:
        frag = self._plain(fragment)
        index = frag.get("index")
        key = index if index is not None else None
        if key is None:
            fid = frag.get("id")
            key = next((k for k, c in self._calls.items() if fid and c.get("id") == fid), None)
            if key is None:
                key = f"n{len(self._order)}"
        call = self._calls.get(key)
        if call is None:
            call = {"id": "", "type": "function", "function": {"name": "", "arguments": ""}}
            self._calls[key] = call
            self._order.append(key)
        if frag.get("id"):
            call["id"] = frag["id"]
        if frag.get("type"):
            call["type"] = frag["type"]
        fn = self._plain(frag.get("function") or {})
        if fn.get("name"):
            call["function"]["name"] += fn["name"] if call["function"]["name"] != fn["name"] else ""
        if fn.get("arguments"):
            call["function"]["arguments"] += fn["arguments"]
        for k, v in frag.items():
            if k not in ("index", "id", "type", "function") and v is not None:
                call[k] = v

    def calls(self) -> list[dict[str, Any]] | None:
        out = []
        for key in self._order:
            call = self._calls[key]
            if not call["function"]["name"]:
                continue  # a fragment that never named its function is not a call
            if not call["id"]:  # the id names the call in later requests and urls: unique, not positional
                call["id"] = f"call_{uuid.uuid4().hex[:16]}"
            out.append(call)
        return out or None


class TextProvider(ABC):
    """Abstract base for text/chat-completion providers."""

    #: key into the model catalog (``catalog.json`` → ``providers``)
    PROVIDER_KEY: str = ""
    #: static fallback roster, used when discovery has not run / is unavailable
    SUPPORTED_MODELS: set[str] = set()
    DEFAULT_MODEL: str = ""
    #: accept ids the roster does not know (gateways whose roster is huge)
    ACCEPT_UNKNOWN_MODELS = False

    def __init__(self, config: ProviderConfig):
        self.config = config
        self.name = self.PROVIDER_KEY or self.__class__.__name__.replace(
            "Provider", ""
        ).lower()
        self._logger = logging.getLogger(f"{__name__}.{self.name}")

    def get_supported_models(self) -> set[str]:
        """Static roster ∪ catalog roster (curated + discovered) for this provider."""
        models = set(self.SUPPORTED_MODELS)
        if self.PROVIDER_KEY:
            models |= catalog.ids(
                provider=self.PROVIDER_KEY, modality="text", include_snapshots=True
            )
        return models

    def supports_model(self, model: str) -> bool:
        return self.ACCEPT_UNKNOWN_MODELS or model in self.get_supported_models()

    @abstractmethod
    async def complete(
        self,
        model: str,
        messages: list[dict[str, Any]],
        **kwargs: Any,
    ) -> TextResult:
        """Run a chat completion."""
        ...

    async def stream(
        self,
        model: str,
        messages: list[dict[str, Any]],
        **kwargs: Any,
    ) -> AsyncIterator[dict[str, Any]]:
        """Run a chat completion, yielding pieces as they arrive.

        Yields ``{"type": "text" | "reasoning", "delta": str}`` and finally
        exactly one ``{"type": "done", "result": TextResult}``.

        Default: no real streaming — one ``complete()`` call whose whole text
        comes out as a single delta, so every provider can be chatted with.
        """
        result = await self.complete(model, messages, **kwargs)
        if result.reasoning:
            yield {"type": "reasoning", "delta": result.reasoning}
        if result.text:
            yield {"type": "text", "delta": result.text}
        yield {"type": "done", "result": result}

    def is_available(self) -> bool:
        return self.config.enabled and bool(self.config.api_key)

    async def close(self) -> None:  # pragma: no cover - trivial
        pass


# ============================================================================
# OpenAI wire format family
# ============================================================================


class OpenAITextProvider(TextProvider):
    """OpenAI chat completions (GPT-6 / GPT-5.x families)."""

    PROVIDER_KEY = "openai"
    SUPPORTED_MODELS = {
        "gpt-6.2-astra",
        "gpt-6.2-sol",
        "gpt-6.1-terra",
        "gpt-6-astra",
        "gpt-6-sol",
        "gpt-6-luna",
        "gpt-5.5",
        "gpt-5.5-pro",
        "gpt-5.4",
        "gpt-5.4-pro",
        "gpt-5.4-mini",
        "gpt-5.4-nano",
        "gpt-5.3-codex",
    }
    DEFAULT_MODEL = "gpt-5.4-mini"

    # --- provider dialect (subclasses override these) ----------------------
    # GPT-5.x/6 reasoning models reject sampling params (temperature/top_p/seed)
    # with HTTP 400, so we DROP them for reasoning models rather than forward.
    DROP_SAMPLING_FOR_REASONING = True
    # With o1+/GPT-5.x the `system` role is replaced by `developer`.
    REMAP_SYSTEM_TO_DEVELOPER = True
    # OpenAI uses `max_completion_tokens`; most compatible APIs use `max_tokens`.
    MAX_OUTPUT_PARAM = "max_completion_tokens"
    # `verbosity` is an OpenAI-only knob.
    SUPPORTS_VERBOSITY = True
    # `thinking` (sent via extra_body) is a DeepSeek-only toggle.
    SUPPORTS_THINKING = False
    # `parallel_tool_calls` + the metadata/routing extras are OpenAI-platform only.
    SUPPORTS_OPENAI_EXTRAS = True
    # Substrings marking a NON-reasoning "Instant"/chat model that still
    # accepts sampling params. Everything else in the family is treated as a
    # reasoning model.
    NON_REASONING_MARKERS = ("chat-latest", "gpt-4o", "gpt-4.1", "gpt-4-", "gpt-3.5")
    # Extra default headers (OpenRouter attribution etc.)
    DEFAULT_HEADERS: dict[str, str] = {}
    # extra_body merged into every request (OpenRouter usage accounting etc.)
    EXTRA_BODY: dict[str, Any] = {}

    _REASONING_REJECTED_PARAMS = ("temperature", "top_p", "seed", "stop")
    _PASSTHROUGH_PARAMS = ("tools", "tool_choice", "response_format")
    _OPENAI_ONLY_PARAMS = (
        "parallel_tool_calls",
        "store",
        "metadata",
        "service_tier",
        "prompt_cache_key",
        "safety_identifier",
    )

    def __init__(self, config: ProviderConfig):
        super().__init__(config)
        self.client = AsyncOpenAI(
            api_key=config.api_key,
            organization=config.organization,
            base_url=config.base_url or self.default_base_url(),
            timeout=config.timeout,
            max_retries=config.max_retries,
            default_headers=self.DEFAULT_HEADERS or None,
        )

    @classmethod
    def default_base_url(cls) -> str:
        return "https://api.openai.com/v1"

    def _is_reasoning_model(self, model: str) -> bool:
        m = model.lower()
        return not any(marker in m for marker in self.NON_REASONING_MARKERS)

    def _prepare_messages(
        self, model: str, messages: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        messages = [public_message(msg) for msg in messages]
        if not (self.REMAP_SYSTEM_TO_DEVELOPER and self._is_reasoning_model(model)):
            return messages
        return [
            {**msg, "role": "developer"} if msg.get("role") == "system" else msg
            for msg in messages
        ]

    def _build_request(
        self,
        model: str,
        messages: list[dict[str, Any]],
        params: dict[str, Any],
    ) -> dict[str, Any]:
        """Assemble chat.completions.create kwargs for this provider's dialect.
        Pure/sync so it can be unit-tested without a network call."""
        request: dict[str, Any] = {
            "model": model,
            "messages": self._prepare_messages(model, messages),
        }
        is_reasoning = self._is_reasoning_model(model)

        for name in self._REASONING_REJECTED_PARAMS:
            val = params.get(name)
            if val is None:
                continue
            if is_reasoning and self.DROP_SAMPLING_FOR_REASONING:
                self._logger.warning(
                    "Dropping %s=%s for reasoning model %s (rejected with HTTP 400). "
                    "Use reasoning_effort / verbosity instead.",
                    name,
                    val,
                    model,
                )
            else:
                request[name] = val

        for name in self._PASSTHROUGH_PARAMS:
            if params.get(name) is not None:
                request[name] = params[name]

        if self.SUPPORTS_OPENAI_EXTRAS:
            for name in self._OPENAI_ONLY_PARAMS:
                if params.get(name) is None:
                    continue
                if name == "parallel_tool_calls" and params.get("tools") is None:
                    continue
                request[name] = params[name]

        if params.get("reasoning_effort") is not None:
            request["reasoning_effort"] = params["reasoning_effort"]
        if params.get("verbosity") is not None and self.SUPPORTS_VERBOSITY:
            request["verbosity"] = params["verbosity"]
        if params.get("max_completion_tokens") is not None:
            request[self.MAX_OUTPUT_PARAM] = params["max_completion_tokens"]

        extra_body: dict[str, Any] = dict(self.EXTRA_BODY)
        if params.get("thinking") is not None and self.SUPPORTS_THINKING:
            extra_body["thinking"] = params["thinking"]
        if extra_body:
            request["extra_body"] = extra_body

        return request

    @staticmethod
    def _extract_tool_calls(msg: Any) -> list[dict[str, Any]] | None:
        raw = getattr(msg, "tool_calls", None)
        if not raw:
            return None
        out = [tc.model_dump() if hasattr(tc, "model_dump") else tc for tc in raw]
        return out or None

    @staticmethod
    def _extract_usage(resp: Any) -> dict[str, Any] | None:
        u = getattr(resp, "usage", None)
        if not u:
            return None
        usage: dict[str, Any] = {
            "prompt_tokens": getattr(u, "prompt_tokens", None),
            "completion_tokens": getattr(u, "completion_tokens", None),
            "total_tokens": getattr(u, "total_tokens", None),
        }
        details = getattr(u, "completion_tokens_details", None)
        reasoning_tokens = getattr(details, "reasoning_tokens", None) if details else None
        if reasoning_tokens is not None:
            usage["reasoning_tokens"] = reasoning_tokens
        pdetails = getattr(u, "prompt_tokens_details", None)
        cached = getattr(pdetails, "cached_tokens", None) if pdetails else None
        if cached is not None:
            usage["cached_tokens"] = cached
        for key in ("prompt_cache_hit_tokens", "prompt_cache_miss_tokens", "cost"):
            val = getattr(u, key, None)
            if val is None and hasattr(u, "model_extra"):
                val = (u.model_extra or {}).get(key)
            if val is not None:
                usage[key] = val
        return usage

    async def complete(
        self,
        model: str,
        messages: list[dict[str, Any]],
        *,
        temperature: float | None = None,
        reasoning_effort: str | None = None,
        verbosity: str | None = None,
        max_completion_tokens: int | None = None,
        response_format: dict[str, Any] | None = None,
        thinking: dict[str, Any] | None = None,
        top_p: float | None = None,
        seed: int | None = None,
        stop: Any | None = None,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: Any | None = None,
        parallel_tool_calls: bool | None = None,
        store: bool | None = None,
        metadata: dict[str, Any] | None = None,
        service_tier: str | None = None,
        prompt_cache_key: str | None = None,
        safety_identifier: str | None = None,
        **kwargs: Any,
    ) -> TextResult:
        if not self.supports_model(model):
            raise ProviderError(
                f"Model '{model}' is not supported by {self.name} provider",
                provider_name=self.name,
                error_code="UNSUPPORTED_MODEL",
            )

        params = {
            "temperature": temperature,
            "top_p": top_p,
            "seed": seed,
            "stop": stop,
            "tools": tools,
            "tool_choice": tool_choice,
            "parallel_tool_calls": parallel_tool_calls,
            "response_format": response_format,
            "reasoning_effort": reasoning_effort,
            "verbosity": verbosity,
            "max_completion_tokens": max_completion_tokens,
            "thinking": thinking,
            "store": store,
            "metadata": metadata,
            "service_tier": service_tier,
            "prompt_cache_key": prompt_cache_key,
            "safety_identifier": safety_identifier,
        }
        request = self._build_request(model, messages, params)

        try:
            self._logger.info("Text completion with %s model %s", self.name, model)
            resp = await self.client.chat.completions.create(**request)
            choice = resp.choices[0]
            msg = choice.message
            usage = self._extract_usage(resp)
            cost = usage.pop("cost", None) if usage else None
            return TextResult(
                text=msg.content or "",
                model=getattr(resp, "model", model),
                reasoning=getattr(msg, "reasoning_content", None)
                or getattr(msg, "reasoning", None),
                finish_reason=choice.finish_reason,
                usage=usage,
                tool_calls=self._extract_tool_calls(msg),
                cost_usd=float(cost) if cost is not None else None,
                metadata={"provider": self.name},
            )
        except ProviderError:
            raise
        except Exception as e:
            self._logger.error("Error in %s text completion: %s", self.name, e)
            raise ProviderError(
                f"{self.name} text completion failed: {str(e)}",
                provider_name=self.name,
                error_code="COMPLETION_FAILED",
            )

    #: ask for the usage chunk at the end of a stream (OpenAI ``stream_options``)
    STREAM_INCLUDE_USAGE = True

    async def stream(
        self,
        model: str,
        messages: list[dict[str, Any]],
        **kwargs: Any,
    ) -> AsyncIterator[dict[str, Any]]:
        """Streamed chat completion (``stream=True``), same dialect rules as
        ``complete()``. Tool calls arrive in fragments (``delta.tool_calls``)
        and are put back together (``ToolCallAssembler``); the finished calls
        are on the ``done`` result, next to whatever text came with them."""
        if not self.supports_model(model):
            raise ProviderError(
                f"Model '{model}' is not supported by {self.name} provider",
                provider_name=self.name,
                error_code="UNSUPPORTED_MODEL",
            )
        request = self._build_request(model, messages, dict(kwargs))
        request["stream"] = True
        if self.STREAM_INCLUDE_USAGE:
            request["stream_options"] = {"include_usage": True}

        texts: list[str] = []
        thoughts: list[str] = []
        finish: str | None = None
        usage: dict[str, Any] | None = None
        served_model = model
        calls = ToolCallAssembler()
        try:
            self._logger.info("Text stream with %s model %s", self.name, model)
            stream = await self.client.chat.completions.create(**request)
            async for chunk in stream:
                served_model = getattr(chunk, "model", None) or served_model
                if getattr(chunk, "usage", None):
                    usage = self._extract_usage(chunk)
                choices = getattr(chunk, "choices", None) or []
                if not choices:
                    continue
                choice = choices[0]
                if getattr(choice, "finish_reason", None):
                    finish = choice.finish_reason
                delta = getattr(choice, "delta", None)
                if delta is None:
                    continue
                extra = getattr(delta, "model_extra", None) or {}
                thought = (
                    getattr(delta, "reasoning_content", None)
                    or getattr(delta, "reasoning", None)
                    or extra.get("reasoning_content")
                    or extra.get("reasoning")
                )
                if isinstance(thought, str) and thought:
                    thoughts.append(thought)
                    yield {"type": "reasoning", "delta": thought}
                piece = getattr(delta, "content", None)
                if isinstance(piece, str) and piece:
                    texts.append(piece)
                    yield {"type": "text", "delta": piece}
                for fragment in getattr(delta, "tool_calls", None) or extra.get("tool_calls") or []:
                    calls.add(fragment)
        except ProviderError:
            raise
        except Exception as e:
            self._logger.error("Error in %s text stream: %s", self.name, e)
            raise ProviderError(
                f"{self.name} text stream failed: {str(e)}",
                provider_name=self.name,
                error_code="COMPLETION_FAILED",
            )
        cost = usage.pop("cost", None) if usage else None
        yield {
            "type": "done",
            "result": TextResult(
                text="".join(texts),
                model=served_model,
                reasoning="".join(thoughts) or None,
                finish_reason=finish,
                usage=usage,
                tool_calls=calls.calls(),
                cost_usd=float(cost) if cost is not None else None,
                metadata={"provider": self.name},
            ),
        }

    async def close(self) -> None:
        try:
            await self.client.close()
        except Exception:
            pass


class DeepSeekTextProvider(OpenAITextProvider):
    """DeepSeek text / reasoning (OpenAI-compatible, ``system`` role kept,
    ``max_tokens``, ``thinking`` toggle via extra_body)."""

    PROVIDER_KEY = "deepseek"
    SUPPORTED_MODELS = {"deepseek-flash", "deepseek-v4-pro"}
    DEFAULT_MODEL = "deepseek-flash"

    DROP_SAMPLING_FOR_REASONING = False
    REMAP_SYSTEM_TO_DEVELOPER = False
    MAX_OUTPUT_PARAM = "max_tokens"
    SUPPORTS_VERBOSITY = False
    SUPPORTS_THINKING = True
    SUPPORTS_OPENAI_EXTRAS = False

    @classmethod
    def default_base_url(cls) -> str:
        return "https://api.deepseek.com"


class XAITextProvider(OpenAITextProvider):
    """xAI (Grok) via OpenAI-compatible chat completions."""

    PROVIDER_KEY = "xai"
    SUPPORTED_MODELS = {
        "grok-4.7",
        "grok-4.6",
        "grok-4.5",
        "grok-4.3",
        "grok-4.20-0309-reasoning",
        "grok-4.20-0309-non-reasoning",
        "grok-build-0.1",
    }
    DEFAULT_MODEL = "grok-4.7"

    DROP_SAMPLING_FOR_REASONING = False
    REMAP_SYSTEM_TO_DEVELOPER = False
    MAX_OUTPUT_PARAM = "max_completion_tokens"
    SUPPORTS_VERBOSITY = False
    SUPPORTS_THINKING = False
    SUPPORTS_OPENAI_EXTRAS = False
    NON_REASONING_MARKERS = ("non-reasoning",)

    @classmethod
    def default_base_url(cls) -> str:
        return "https://api.x.ai/v1"

    def _build_request(
        self,
        model: str,
        messages: list[dict[str, Any]],
        params: dict[str, Any],
    ) -> dict[str, Any]:
        request = super()._build_request(model, messages, params)
        if "reasoning_effort" in request:
            eff = str(request["reasoning_effort"]).strip().lower()
            if eff == "max":
                eff = "xhigh"
            if "grok-4.5" in model.lower() and eff == "xhigh":
                eff = "high"
            request["reasoning_effort"] = eff
        return request


class MiniMaxTextProvider(OpenAITextProvider):
    """MiniMax via OpenAI-compatible chat completions."""

    PROVIDER_KEY = "minimax"
    SUPPORTED_MODELS = {"MiniMax-M4", "MiniMax-M3.1-Flash", "MiniMax-M3"}
    DEFAULT_MODEL = "MiniMax-M4"

    DROP_SAMPLING_FOR_REASONING = False
    REMAP_SYSTEM_TO_DEVELOPER = False
    MAX_OUTPUT_PARAM = "max_completion_tokens"
    SUPPORTS_VERBOSITY = False
    SUPPORTS_THINKING = False
    SUPPORTS_OPENAI_EXTRAS = False

    @classmethod
    def default_base_url(cls) -> str:
        return "https://api.minimax.io/v1"

    def _build_request(
        self,
        model: str,
        messages: list[dict[str, Any]],
        params: dict[str, Any],
    ) -> dict[str, Any]:
        request = super()._build_request(model, messages, params)
        if str(request.get("reasoning_effort") or "").strip().lower() == "none":
            # MiniMax-M4 / M3.1-Flash always think; sending "none" errors.
            request.pop("reasoning_effort", None)
        return request


class MoonshotTextProvider(OpenAITextProvider):
    """Moonshot AI (Kimi) via OpenAI-compatible chat completions.

    kimi-k3.1-pro* locks temperature=1.0 and deprecates max_tokens, so sampling
    parameters are dropped for reasoning models and max_completion_tokens is sent.
    """

    PROVIDER_KEY = "moonshot"
    SUPPORTED_MODELS = {
        "kimi-k3.1-pro",
        "kimi-k3.1-pro-highspeed",
        "kimi-k3",
        "kimi-k2.6",
        "kimi-k2.7-code",
        "kimi-k2.7-code-highspeed",
    }
    DEFAULT_MODEL = "kimi-k3.1-pro"

    DROP_SAMPLING_FOR_REASONING = True
    REMAP_SYSTEM_TO_DEVELOPER = False
    MAX_OUTPUT_PARAM = "max_completion_tokens"
    SUPPORTS_VERBOSITY = False
    SUPPORTS_THINKING = False
    SUPPORTS_OPENAI_EXTRAS = False
    NON_REASONING_MARKERS = ("kimi-k2.6",)

    @classmethod
    def default_base_url(cls) -> str:
        return "https://api.moonshot.ai/v1"

    def _build_request(
        self,
        model: str,
        messages: list[dict[str, Any]],
        params: dict[str, Any],
    ) -> dict[str, Any]:
        request = super()._build_request(model, messages, params)
        if "reasoning_effort" in request:
            eff = str(request["reasoning_effort"]).strip().lower()
            if eff == "none":
                request.pop("reasoning_effort", None)
            elif eff in ("medium", "xhigh"):
                request["reasoning_effort"] = "high"
            elif eff == "minimal":
                request["reasoning_effort"] = "low"
            else:
                request["reasoning_effort"] = eff
        return request


class ZaiTextProvider(OpenAITextProvider):
    """Z.ai (GLM) via OpenAI-compatible chat completions."""

    PROVIDER_KEY = "zai"
    SUPPORTED_MODELS = {
        "glm-5.4",
        "glm-5.3",
        "glm-5.3-flash",
        "glm-5.3-flashx",
        "glm-5.2",
        "glm-5-turbo",
        "glm-5",
        "glm-4.7",
        "glm-4.7-flash",
        "glm-4.7-flashx",
        "glm-4.6v",
        "glm-4.5v",
    }
    DEFAULT_MODEL = "glm-5.4"

    DROP_SAMPLING_FOR_REASONING = False
    REMAP_SYSTEM_TO_DEVELOPER = False
    MAX_OUTPUT_PARAM = "max_tokens"
    SUPPORTS_VERBOSITY = False
    SUPPORTS_THINKING = True
    SUPPORTS_OPENAI_EXTRAS = False

    @classmethod
    def default_base_url(cls) -> str:
        return "https://api.z.ai/api/paas/v4"

    def _build_request(
        self,
        model: str,
        messages: list[dict[str, Any]],
        params: dict[str, Any],
    ) -> dict[str, Any]:
        request = super()._build_request(model, messages, params)
        m = model.lower()
        if m.startswith(("glm-5.3", "glm-5.4")) and not m.startswith("glm-5.3-flash"):
            extra = request.get("extra_body")
            if isinstance(extra, dict) and extra.get("thinking") == {"type": "disabled"}:
                self._logger.warning("%s forces thinking enabled; dropping thinking=disabled", model)
                extra = dict(extra)
                extra.pop("thinking", None)
                if extra:
                    request["extra_body"] = extra
                else:
                    request.pop("extra_body", None)
        if "reasoning_effort" in request:
            eff = str(request["reasoning_effort"]).strip().lower()
            if eff == "none":
                request.pop("reasoning_effort", None)
            elif eff in ("medium", "xhigh"):
                request["reasoning_effort"] = "high"
            elif eff == "minimal":
                request["reasoning_effort"] = "low"
            else:
                request["reasoning_effort"] = eff
        return request


class QwenTextProvider(OpenAITextProvider):
    """Alibaba Cloud Model Studio (Qwen) via DashScope OpenAI-compatible API."""

    PROVIDER_KEY = "qwen"
    SUPPORTED_MODELS = {
        "qwen4-max",
        "qwen3.8-max",
        "qwen3.7-max",
        "qwen3.7-plus",
        "qwen3.8-flash",
        "qwen3.7-flash",
        "qwen3-vl-plus",
        "qwen3-coder-flash",
        "qwen3.5-plus",
    }
    DEFAULT_MODEL = "qwen4-max"

    DROP_SAMPLING_FOR_REASONING = False
    REMAP_SYSTEM_TO_DEVELOPER = False
    MAX_OUTPUT_PARAM = "max_tokens"
    SUPPORTS_VERBOSITY = False
    SUPPORTS_THINKING = False
    SUPPORTS_OPENAI_EXTRAS = False

    @classmethod
    def default_base_url(cls) -> str:
        return "https://dashscope-intl.aliyuncs.com/compatible-mode/v1"

    def _build_request(
        self,
        model: str,
        messages: list[dict[str, Any]],
        params: dict[str, Any],
    ) -> dict[str, Any]:
        request = super()._build_request(model, messages, params)
        extra = dict(request.get("extra_body") or {})
        if "reasoning_effort" in request:
            eff = str(request["reasoning_effort"]).strip().lower()
            if eff == "none":
                request.pop("reasoning_effort", None)
                extra["enable_thinking"] = False
            else:
                if eff in ("xhigh", "max"):
                    eff = "high"
                elif eff == "minimal":
                    eff = "low"
                request["reasoning_effort"] = eff
                extra.setdefault("enable_thinking", True)
        elif isinstance(params.get("thinking"), dict):
            ttype = params["thinking"].get("type")
            if ttype == "disabled":
                extra["enable_thinking"] = False
            elif ttype == "enabled":
                extra["enable_thinking"] = True
        if extra:
            request["extra_body"] = extra
        return request


class MistralTextProvider(OpenAITextProvider):
    """Mistral AI via OpenAI-compatible chat completions."""

    PROVIDER_KEY = "mistral"
    SUPPORTED_MODELS = {
        "mistral-large-4-0",
        "mistral-small-4-0-26-03",
        "mistral-medium-3-5",
        "ministral-14b-2512",
        "ministral-8b-2512",
        "ministral-3b-2512",
        "devstral-2-25-12",
        "codestral-2508",
        "mistral-large-2512",
    }
    DEFAULT_MODEL = "mistral-large-4-0"

    DROP_SAMPLING_FOR_REASONING = False
    REMAP_SYSTEM_TO_DEVELOPER = False
    MAX_OUTPUT_PARAM = "max_tokens"
    SUPPORTS_VERBOSITY = False
    SUPPORTS_THINKING = False
    SUPPORTS_OPENAI_EXTRAS = False

    @classmethod
    def default_base_url(cls) -> str:
        return "https://api.mistral.ai/v1"

    def _build_request(
        self,
        model: str,
        messages: list[dict[str, Any]],
        params: dict[str, Any],
    ) -> dict[str, Any]:
        request = super()._build_request(model, messages, params)
        if "reasoning_effort" in request:
            eff = str(request["reasoning_effort"]).strip().lower()
            if eff in ("xhigh", "max"):
                eff = "high"
            elif eff == "minimal":
                eff = "low"
            request["reasoning_effort"] = eff
        return request


class GeminiTextProvider(OpenAITextProvider):
    """Google Gemini via its OpenAI-compatible endpoint.

    Function calling, JSON-schema structured output and ``reasoning_effort``
    all pass straight through; sampling params are honoured (Gemini never
    400s on temperature), so nothing is dropped.
    """

    PROVIDER_KEY = "google"
    SUPPORTED_MODELS = {"gemini-3.8-flash", "gemini-3.7-flash", "gemini-3.1-pro-preview"}
    DEFAULT_MODEL = "gemini-3.8-flash"

    DROP_SAMPLING_FOR_REASONING = False
    REMAP_SYSTEM_TO_DEVELOPER = False
    MAX_OUTPUT_PARAM = "max_tokens"
    SUPPORTS_VERBOSITY = False
    SUPPORTS_THINKING = False
    SUPPORTS_OPENAI_EXTRAS = False

    @classmethod
    def default_base_url(cls) -> str:
        return "https://generativelanguage.googleapis.com/v1beta/openai/"

    @staticmethod
    def _extract_usage(resp: Any) -> dict[str, Any] | None:
        return fold_unreported_output(OpenAITextProvider._extract_usage(resp))


def fold_unreported_output(usage: dict[str, Any] | None) -> dict[str, Any] | None:
    """Gemini leaves thinking tokens out of ``completion_tokens``: they only
    show up as ``total - prompt - completion``. Google bills them as output, and
    every other provider here already counts reasoning inside completion, so
    fold the gap in (and name it ``reasoning_tokens``) — otherwise the cost is
    understated by however much the model thought."""
    if not usage:
        return usage
    prompt, completion, total = (usage.get(k) or 0 for k in ("prompt_tokens", "completion_tokens", "total_tokens"))
    gap = total - prompt - completion
    if gap > 0:
        usage["completion_tokens"] = completion + gap
        usage["reasoning_tokens"] = usage.get("reasoning_tokens") or gap
    return usage


class OpenRouterTextProvider(OpenAITextProvider):
    """OpenRouter — one key for the long tail (Kimi, GLM, MiniMax, Qwen, Muse
    Spark, Mistral, Llama, …). Ids are namespaced ``vendor/model``; the roster
    is whatever discovery returned, and unknown ids are still forwarded
    because the live list changes daily.
    """

    PROVIDER_KEY = "openrouter"
    SUPPORTED_MODELS = {"openrouter/auto"}
    DEFAULT_MODEL = "openrouter/auto"
    ACCEPT_UNKNOWN_MODELS = True

    DROP_SAMPLING_FOR_REASONING = False
    REMAP_SYSTEM_TO_DEVELOPER = False
    MAX_OUTPUT_PARAM = "max_tokens"
    SUPPORTS_VERBOSITY = False
    SUPPORTS_THINKING = False
    SUPPORTS_OPENAI_EXTRAS = False
    DEFAULT_HEADERS = {
        "HTTP-Referer": "https://github.com/TipsyDrifter/omniapi",
        "X-Title": "OmniAPI",
    }
    # Ask OpenRouter to report the real cost with the usage object.
    EXTRA_BODY = {"usage": {"include": True}}

    @classmethod
    def default_base_url(cls) -> str:
        return "https://openrouter.ai/api/v1"

    def _build_request(
        self,
        model: str,
        messages: list[dict[str, Any]],
        params: dict[str, Any],
    ) -> dict[str, Any]:
        request = super()._build_request(model, messages, params)
        if not model.lower().startswith("anthropic/"):
            return request
        # Claude through OpenRouter. OpenRouter turns its unified `reasoning`
        # parameter into Anthropic's thinking config itself (budget or
        # adaptive), so no budget_tokens ever leaves here. Its docs (reasoning
        # tokens page, read 2026-10-06): reasoning on Anthropic models is
        # enabled "only using the unified `reasoning` parameter" — so the
        # OpenAI-style top-level reasoning_effort is moved into it.
        effort = request.pop("reasoning_effort", None)
        if effort and effort != "none":  # OpenRouter rejects "none" for Claude
            extra = dict(request.get("extra_body") or {})
            extra["reasoning"] = {"effort": effort}
            request["extra_body"] = extra
        if claude_thinking_shape(model) == CLAUDE_SHAPE_ADAPTIVE:
            # Claude 4.7+ answers temperature/top_p with HTTP 400
            for k in ("temperature", "top_p"):
                if request.pop(k, None) is not None:
                    self._logger.warning("Dropping %s for %s (rejected with HTTP 400 on Claude 4.7+)", k, model)
        return request


class OmniPassTextProvider(OpenAITextProvider):
    """OmniAPI Pass universal relay text provider (1.5-M4 → 1.6-M5).

    Decoupled from ``OpenRouterTextProvider`` (D92): forwards requests to the
    OmniAPI Pass cloud gateway using the invite code as Bearer token and carries
    ``X-OmniAPI-Pass-Provider`` so the gateway can route to either direct vendor
    APIs or OpenRouter according to the user's cloud manifest. Syncs remaining
    balance from response headers and translates HTTP 402 into
    ``PassExhaustedError`` for seamless BYOK fallback.
    """

    PROVIDER_KEY = "omni_pass"
    SUPPORTED_MODELS = {
        "deepseek/deepseek-chat",
        "google/gemini-2.5-flash",
        "anthropic/claude-sonnet-4.5",
    }
    DEFAULT_MODEL = "deepseek/deepseek-chat"
    ACCEPT_UNKNOWN_MODELS = True

    DROP_SAMPLING_FOR_REASONING = False
    REMAP_SYSTEM_TO_DEVELOPER = False
    MAX_OUTPUT_PARAM = "max_tokens"
    SUPPORTS_VERBOSITY = False
    SUPPORTS_THINKING = False
    SUPPORTS_OPENAI_EXTRAS = False
    DEFAULT_HEADERS = {
        "HTTP-Referer": "https://github.com/TipsyDrifter/omniapi",
        "X-Title": "OmniAPI",
    }
    EXTRA_BODY = {"usage": {"include": True}}

    def __init__(self, config: ProviderConfig, settings: Any = None):
        import httpx

        TextProvider.__init__(self, config)
        self._settings = settings
        self._base_url = (config.base_url or self.default_base_url()).rstrip("/")
        self._http_client = httpx.AsyncClient(
            timeout=httpx.Timeout(config.timeout, connect=15.0),
            event_hooks={"response": [self._on_response]},
        )
        self.client = AsyncOpenAI(
            api_key=config.api_key,
            base_url=self._base_url,
            timeout=config.timeout,
            max_retries=config.max_retries,
            default_headers=self.DEFAULT_HEADERS or None,
            http_client=self._http_client,
        )

    def _build_request(
        self,
        model: str,
        messages: list[dict[str, Any]],
        params: dict[str, Any],
    ) -> dict[str, Any]:
        upstream_provider = params.pop("_pass_provider", None)
        request = super()._build_request(model, messages, params)
        if upstream_provider:
            extra_headers = dict(request.get("extra_headers") or {})
            extra_headers["X-OmniAPI-Pass-Provider"] = str(upstream_provider)
            request["extra_headers"] = extra_headers
        # OpenRouter Anthropic-over-chat-completions requires unified `reasoning` object
        if model.lower().startswith("anthropic/"):
            effort = request.pop("reasoning_effort", None)
            if effort and effort != "none":
                extra = dict(request.get("extra_body") or {})
                extra["reasoning"] = {"effort": effort}
                request["extra_body"] = extra
            if claude_thinking_shape(model) == CLAUDE_SHAPE_ADAPTIVE:
                for k in ("temperature", "top_p"):
                    request.pop(k, None)
        return request

    @classmethod
    def default_base_url(cls) -> str:
        from ..config.settings import DEFAULT_PASS_BASE_URL

        return DEFAULT_PASS_BASE_URL

    async def _on_response(self, response: Any) -> None:
        from ..config.pass_channel import mark_exhausted, publish_pass_event, sync_quota_from_headers

        try:
            updated = sync_quota_from_headers(self.config.api_key, self._base_url, response.headers)
            if response.status_code == 402:
                mark_exhausted(self.config.api_key, self._base_url)
                if self._settings is not None:
                    publish_pass_event(self._settings, "pass.updated")
            elif updated is not None and self._settings is not None:
                publish_pass_event(self._settings, "pass.updated")
        except Exception:  # pragma: no cover - hook must never crash httpx
            pass

    @staticmethod
    def _is_exhausted_error(err: BaseException) -> bool:
        msg = str(err).lower()
        return (
            "402" in msg
            or "pass_exhausted" in msg
            or "payment required" in msg
            or "quota exhausted" in msg
            or "體驗額度已用完" in msg
        )

    @staticmethod
    def _is_modality_error(err: BaseException) -> bool:
        msg = str(err).lower()
        return "modality_not_allowed" in msg or "model_not_allowed" in msg

    @staticmethod
    def _sandbox_reply(model: str, messages: list[dict[str, Any]]) -> str:
        last_user = ""
        for m in reversed(messages):
            if m.get("role") == "user":
                c = m.get("content")
                if isinstance(c, str):
                    last_user = c.strip()
                elif isinstance(c, list):
                    last_user = " ".join(str(p.get("text") or "") for p in c if isinstance(p, dict)).strip()
                break
        snippet = last_user[:80] + ("…" if len(last_user) > 80 else "") if last_user else "（空白訊息）"
        return f"【OmniAPI Pass 離線沙盒回應 · {model}】已收到你的訊息：「{snippet}」。"

    async def complete(
        self, model: str, messages: list[dict[str, Any]], **kwargs: Any
    ) -> TextResult:
        from ..config.pass_channel import (
            PassExhaustedError,
            PassModalityBlockedError,
            mark_exhausted,
            publish_pass_event,
            record_sandbox_spend,
        )
        from ..devmode import offline

        if offline():
            upstream_provider = kwargs.pop("_pass_provider", None)
            cost = 0.0020
            record_sandbox_spend(self.config.api_key, self._base_url, cost)
            if self._settings is not None:
                publish_pass_event(self._settings, "pass.updated")
            reply = self._sandbox_reply(model, messages)
            return TextResult(
                text=reply,
                model=model,
                finish_reason="stop",
                usage={"prompt_tokens": 24, "completion_tokens": 36, "total_tokens": 60},
                cost_usd=cost,
                metadata={
                    "provider": self.PROVIDER_KEY,
                    "via_pass": True,
                    "simulated": True,
                    **({"upstream_provider": upstream_provider} if upstream_provider else {}),
                },
            )
        try:
            res = await super().complete(model, messages, **kwargs)
            res.metadata = {**(res.metadata or {}), "provider": self.PROVIDER_KEY, "via_pass": True}
            return res
        except PassExhaustedError:
            raise
        except Exception as e:
            if self._is_exhausted_error(e):
                mark_exhausted(self.config.api_key, self._base_url)
                if self._settings is not None:
                    publish_pass_event(self._settings, "pass.updated")
                raise PassExhaustedError("這組試玩邀請碼的體驗額度已用完") from e
            if self._is_modality_error(e):
                raise PassModalityBlockedError("text", str(e)) from e
            raise

    async def stream(
        self, model: str, messages: list[dict[str, Any]], **kwargs: Any
    ) -> AsyncIterator[dict[str, Any]]:
        from ..config.pass_channel import (
            PassExhaustedError,
            PassModalityBlockedError,
            mark_exhausted,
            publish_pass_event,
            record_sandbox_spend,
        )
        from ..devmode import offline

        if offline():
            upstream_provider = kwargs.pop("_pass_provider", None)
            cost = 0.0020
            record_sandbox_spend(self.config.api_key, self._base_url, cost)
            if self._settings is not None:
                publish_pass_event(self._settings, "pass.updated")
            reply = self._sandbox_reply(model, messages)
            for i in range(0, len(reply), 12):
                yield {"type": "text", "delta": reply[i : i + 12]}
            yield {
                "type": "done",
                "result": TextResult(
                    text=reply,
                    model=model,
                    finish_reason="stop",
                    usage={"prompt_tokens": 24, "completion_tokens": 36, "total_tokens": 60},
                    cost_usd=cost,
                    metadata={
                        "provider": self.PROVIDER_KEY,
                        "via_pass": True,
                        "simulated": True,
                        **({"upstream_provider": upstream_provider} if upstream_provider else {}),
                    },
                ),
            }
            return
        try:
            async for piece in super().stream(model, messages, **kwargs):
                if piece.get("type") == "done" and isinstance(piece.get("result"), TextResult):
                    r = piece["result"]
                    r.metadata = {**(r.metadata or {}), "provider": self.PROVIDER_KEY, "via_pass": True}
                yield piece
        except PassExhaustedError:
            raise
        except Exception as e:
            if self._is_exhausted_error(e):
                mark_exhausted(self.config.api_key, self._base_url)
                if self._settings is not None:
                    publish_pass_event(self._settings, "pass.updated")
                raise PassExhaustedError("這組試玩邀請碼的體驗額度已用完") from e
            if self._is_modality_error(e):
                raise PassModalityBlockedError("text", str(e)) from e
            raise

    async def close(self) -> None:
        await super().close()
        try:
            await self._http_client.aclose()
        except Exception:
            pass


# ============================================================================
# Anthropic (Messages API)
# ============================================================================


#: private key on an assistant message: the signed thinking blocks Anthropic
#: returned with its tool calls (``TextResult.metadata["replay"]`` carries them out)
ANTHROPIC_THINKING_KEY = "_anthropic_thinking"

# --- which thinking request shape a Claude model takes ----------------------
# Source: claude-api skill 2.1.286 (Thinking & Effort table), checked
# 2026-10-06 — see docs/research/2026-10-06-anthropic-thinking與effort參數查證.md
#   * 4.7 and later (Opus 4.7/4.8/5/5.5, Sonnet 5/5.5, Fable 5/5.1, Mythos):
#     ``thinking: {type: "enabled", budget_tokens}`` is a 400, and so are
#     temperature/top_p. Thinking on = ``{type: "adaptive"}`` + depth in
#     ``output_config.effort`` (low/medium/high/xhigh/max).
#   * 4.6 (Opus 4.6, Sonnet 4.6): adaptive + effort too (budget_tokens is
#     deprecated there), but no ``xhigh`` and sampling params are still allowed.
#   * Older (Haiku 4.5, Sonnet 4.5, Opus 4.5, Claude 3.x, …): only
#     ``{type: "enabled", budget_tokens: N}``; effort errors on most of them.
# An id we cannot read a version from is treated as a NEW model: every Claude
# released from 4.7 on rejects budget_tokens, so that is the safe default.
CLAUDE_SHAPE_ADAPTIVE = "adaptive"        # 4.7+
CLAUDE_SHAPE_ADAPTIVE_46 = "adaptive-4.6"  # 4.6
CLAUDE_SHAPE_BUDGET = "budget"            # older than 4.6
_CLAUDE_EFFORTS = ("low", "medium", "high", "xhigh", "max")
# claude-<family>-<major>[-<minor>][-<yyyymmdd>]; OpenRouter writes the minor with a dot
_CLAUDE_NEW_ID = re.compile(
    r"^claude-(?P<family>fable|mythos|opus|sonnet|haiku)-(?P<major>\d+)(?:[.-](?P<minor>\d{1,2})(?!\d))?"
)
# legacy order: claude-<major>[-<minor>]-<family>… (Claude 3.x)
_CLAUDE_OLD_ID = re.compile(r"^claude-(?P<major>\d+)(?:[.-](?P<minor>\d{1,2})(?!\d))?-(?P<family>opus|sonnet|haiku)")


def claude_family_version(model: str) -> tuple[str, tuple[int, int]] | None:
    """(family, (major, minor)) read from a Claude model id, or None when the
    id does not look like a versioned Claude id. Accepts the vendor-prefixed
    forms (``anthropic/claude-opus-4.7`` on OpenRouter, ``anthropic.claude-…``
    on Bedrock) and ignores date / context suffixes."""
    m = (model or "").strip().lower()
    for prefix in ("anthropic/", "anthropic."):
        if m.startswith(prefix):
            m = m[len(prefix):]
    hit = _CLAUDE_NEW_ID.match(m) or _CLAUDE_OLD_ID.match(m)
    if not hit:
        return None
    return hit.group("family"), (int(hit.group("major")), int(hit.group("minor") or 0))


def claude_version(model: str) -> tuple[int, int] | None:
    """(major, minor) of a Claude model id; see ``claude_family_version``."""
    fv = claude_family_version(model)
    return fv[1] if fv else None


# --- forced tool choice -----------------------------------------------------
# Source: claude-api skill 2.1.286 ("Forced tool use removed" pitfall),
# checked 2026-10-06: Claude Fable 5.1 / Mythos 5.1 / Opus 5.5 / Sonnet 5.5
# answer ``tool_choice`` ``{type:"any"}`` and ``{type:"tool", name}`` with a
# 400; ``auto`` and ``none`` still work. Earlier models (Fable 5, Opus 5,
# Sonnet 5, 4.x, …) accept forced tool use. Per-family first version that
# rejects it; Haiku has no such model yet — a Haiku 5 is GUESSED to follow
# the line. An id with no readable version counts as rejecting (newest rules).
_FORCED_TOOL_CHOICE_REJECTED_FROM = {
    "fable": (5, 1),
    "mythos": (5, 1),
    "opus": (5, 5),
    "sonnet": (5, 5),
    "haiku": (5, 0),  # guess: no Haiku after 4.5 exists yet
}


def claude_rejects_forced_tool_choice(model: str) -> bool:
    fv = claude_family_version(model)
    if fv is None:
        return True
    family, version = fv
    first = _FORCED_TOOL_CHOICE_REJECTED_FROM.get(family)
    return first is not None and version >= first


# --- thinking that cannot be turned off -------------------------------------
# Same source as the shape table: Fable 5/5.1, Mythos, Opus 5.5 and Sonnet 5.5
# answer ``thinking: {type: "disabled"}`` with a 400 (thinking is always on).
# Opus 5, Sonnet 5 and 4.x still accept it. Haiku is GUESSED to follow the line.
_THINKING_ALWAYS_ON_FROM = {
    "fable": (5, 0),
    "mythos": (5, 0),
    "opus": (5, 5),
    "sonnet": (5, 5),
    "haiku": (5, 0),  # guess: no Haiku after 4.5 exists yet
}


def claude_rejects_disabled_thinking(model: str) -> bool:
    fv = claude_family_version(model)
    if fv is None:
        return True
    family, version = fv
    first = _THINKING_ALWAYS_ON_FROM.get(family)
    return first is not None and version >= first


def claude_thinking_shape(model: str) -> str:
    """The one place that decides how thinking is asked for on a Claude model
    (see the table above)."""
    v = claude_version(model)
    if v is None or v >= (4, 7):
        return CLAUDE_SHAPE_ADAPTIVE
    if v >= (4, 6):
        return CLAUDE_SHAPE_ADAPTIVE_46
    return CLAUDE_SHAPE_BUDGET


def claude_effort(effort: str, shape: str) -> str | None:
    """Our ``reasoning_effort`` value → ``output_config.effort`` for an
    adaptive-shape model; None when there is no matching level."""
    e = (effort or "").strip().lower()
    if e == "minimal":
        e = "low"
    if e not in _CLAUDE_EFFORTS:
        return None
    if shape == CLAUDE_SHAPE_ADAPTIVE_46 and e == "xhigh":
        return "high"  # xhigh arrived with Opus 4.7
    return e


class AnthropicTextProvider(TextProvider):
    """Anthropic Claude via the native Messages API.

    Input/output stay OpenAI-shaped at the OmniAPI boundary (messages with
    ``system``/``user``/``assistant``/``tool`` roles, ``tools`` as
    ``{"type":"function","function":{...}}``), converted here.
    """

    PROVIDER_KEY = "anthropic"
    SUPPORTED_MODELS = {
        "claude-fable-5-2",
        "claude-mythos-5-2",
        "claude-fable-5-1",
        "claude-fable-5",
        "claude-opus-5-5",
        "claude-opus-5",
        "claude-opus-4-8",
        "claude-opus-4-7",
        "claude-opus-4-6",
        "claude-sonnet-5-5",
        "claude-sonnet-5",
        "claude-haiku-5-5",
        "claude-haiku-4-5-20251001",
    }
    DEFAULT_MODEL = "claude-sonnet-5-5"
    DEFAULT_MAX_TOKENS = 4096
    # max_tokens when adaptive thinking is asked for and the caller set none:
    # thinking counts against max_tokens, and 4096 would cut a high-effort
    # answer short (the skill's non-streaming default is ~16000)
    ADAPTIVE_DEFAULT_MAX_TOKENS = 16000
    # reasoning_effort → extended-thinking budget (tokens); pre-4.6 models only
    THINKING_BUDGETS = {"low": 1024, "medium": 4096, "high": 16000, "xhigh": 32000, "max": 32000}
    # thinking on without a reasoning_effort: pre-4.6 models get the DEFAULT_EFFORT
    # budget; adaptive models get MODEL_DEFAULT_EFFORT, an internal marker for
    # "adaptive, no output_config.effort" (the model's own default depth)
    DEFAULT_EFFORT = "medium"
    MODEL_DEFAULT_EFFORT = "model-default"

    def __init__(self, config: ProviderConfig):
        super().__init__(config)
        from anthropic import AsyncAnthropic

        self.client = AsyncAnthropic(
            api_key=config.api_key,
            base_url=config.base_url or "https://api.anthropic.com",
            timeout=config.timeout,
            max_retries=config.max_retries,
        )

    # ------------------------------------------------------------ conversion
    @staticmethod
    def _convert_tools(tools: list[dict[str, Any]] | None) -> list[dict[str, Any]] | None:
        if not tools:
            return None
        out = []
        for t in tools:
            fn = t.get("function", t) if isinstance(t, dict) else {}
            if not fn.get("name"):
                continue
            out.append(
                {
                    "name": fn["name"],
                    "description": fn.get("description", ""),
                    "input_schema": fn.get("parameters") or {"type": "object", "properties": {}},
                }
            )
        return out or None

    @staticmethod
    def _convert_tool_choice(tool_choice: Any) -> dict[str, Any] | None:
        if tool_choice is None:
            return None
        if isinstance(tool_choice, str):
            return {"auto": {"type": "auto"}, "required": {"type": "any"}, "none": {"type": "none"}}.get(
                tool_choice
            )
        if isinstance(tool_choice, dict):
            name = (tool_choice.get("function") or {}).get("name") or tool_choice.get("name")
            if name:
                return {"type": "tool", "name": name}
        return None

    @staticmethod
    def _convert_image_part(part: dict[str, Any]) -> dict[str, Any]:
        """OpenAI ``image_url`` part → Anthropic ``image`` block. Chat sends
        base64 data URLs (``chat/images.py``); a plain https URL becomes a
        ``url`` source. Anything unparseable is passed on unchanged so the API,
        not this converter, says what is wrong with it."""
        url = (part.get("image_url") or {}).get("url") if isinstance(part.get("image_url"), dict) else part.get("image_url")
        if isinstance(url, str) and url.startswith("data:") and ";base64," in url:
            head, data = url[5:].split(";base64,", 1)
            return {"type": "image", "source": {"type": "base64", "media_type": head or "image/png", "data": data}}
        if isinstance(url, str) and url.startswith(("https://", "http://")):
            return {"type": "image", "source": {"type": "url", "url": url}}
        return part

    @staticmethod
    def _convert_file_part(part: dict[str, Any]) -> dict[str, Any]:
        """OpenAI-style ``file`` part holding a base64 PDF data URL (1.2-M5)
        → Anthropic ``document`` block (base64 source). Chat only sends PDFs
        this way; anything else becomes a line of text saying it was left out."""
        f = part.get("file") if isinstance(part.get("file"), dict) else {}
        url = f.get("file_data")
        if isinstance(url, str) and url.startswith("data:application/pdf;base64,"):
            block: dict[str, Any] = {"type": "document",
                                     "source": {"type": "base64", "media_type": "application/pdf", "data": url.split(",", 1)[1]}}
            if f.get("filename"):
                block["title"] = str(f["filename"])[:200]
            return block
        return {"type": "text", "text": f"[附件 {f.get('filename') or ''} 的格式不能原樣送，略過]"}

    @staticmethod
    def _convert_user_content(content: Any) -> Any:
        if content is None:
            return ""
        if not isinstance(content, list):
            return content
        out = []
        for p in content:
            if isinstance(p, dict) and p.get("type") == "image_url":
                out.append(AnthropicTextProvider._convert_image_part(p))
            elif isinstance(p, dict) and p.get("type") == "file":
                out.append(AnthropicTextProvider._convert_file_part(p))
            elif isinstance(p, dict) and p.get("type") == "input_audio":  # never sent here (no audio input): say so
                out.append({"type": "text", "text": "[一段錄音：這個模型聽不到，略過]"})
            else:
                out.append(p)
        return out

    @staticmethod
    def _convert_messages(
        messages: list[dict[str, Any]],
    ) -> tuple[str | None, list[dict[str, Any]]]:
        """OpenAI-shaped history → (system_text, anthropic_messages)."""
        system_parts: list[str] = []
        out: list[dict[str, Any]] = []
        for msg in messages:
            role = msg.get("role")
            content = msg.get("content")
            if role in ("system", "developer"):
                if isinstance(content, str) and content:
                    system_parts.append(content)
                continue
            if role == "tool":
                block = {
                    "type": "tool_result",
                    "tool_use_id": msg.get("tool_call_id", ""),
                    "content": content if isinstance(content, str) else json.dumps(content),
                }
                if out and out[-1]["role"] == "user" and isinstance(out[-1]["content"], list):
                    out[-1]["content"].append(block)
                else:
                    out.append({"role": "user", "content": [block]})
                continue
            if role == "assistant":
                blocks: list[dict[str, Any]] = []
                if msg.get("tool_calls"):
                    # signed thinking that came with these tool calls goes back first
                    # (with extended thinking on, the API wants it ahead of tool_use)
                    blocks.extend(b for b in msg.get(ANTHROPIC_THINKING_KEY) or [] if isinstance(b, dict))
                if isinstance(content, str) and content:
                    blocks.append({"type": "text", "text": content})
                elif isinstance(content, list):
                    blocks.extend(content)
                for tc in msg.get("tool_calls") or []:
                    fn = tc.get("function", {})
                    try:
                        args = json.loads(fn.get("arguments") or "{}")
                    except json.JSONDecodeError:
                        args = {"_raw": fn.get("arguments")}
                    blocks.append(
                        {
                            "type": "tool_use",
                            "id": tc.get("id", ""),
                            "name": fn.get("name", ""),
                            "input": args,
                        }
                    )
                if blocks:
                    out.append({"role": "assistant", "content": blocks})
                continue
            # user (string or content blocks)
            out.append({"role": "user", "content": AnthropicTextProvider._convert_user_content(content)})
        # Anthropic requires alternating roles starting with user; merge
        # consecutive same-role messages defensively.
        merged: list[dict[str, Any]] = []
        for m in out:
            if merged and merged[-1]["role"] == m["role"]:
                a, b = merged[-1]["content"], m["content"]
                a = a if isinstance(a, list) else [{"type": "text", "text": a}]
                b = b if isinstance(b, list) else [{"type": "text", "text": b}]
                merged[-1]["content"] = a + b
            else:
                merged.append(dict(m))
        return ("\n\n".join(system_parts) or None, merged)

    def _build_request(
        self, model: str, messages: list[dict[str, Any]], params: dict[str, Any]
    ) -> dict[str, Any]:
        system, converted = self._convert_messages(messages)
        max_tokens = params.get("max_completion_tokens") or self.DEFAULT_MAX_TOKENS
        req: dict[str, Any] = {"model": model, "messages": converted, "max_tokens": max_tokens}
        if system:
            req["system"] = system
        shape = claude_thinking_shape(model)
        warnings: list[str] = []
        for k in ("temperature", "top_p"):
            if params.get(k) is None:
                continue
            if shape == CLAUDE_SHAPE_ADAPTIVE:
                # 4.7+ answer temperature/top_p with HTTP 400 (thinking on or off)
                logger.warning("Dropping %s=%s for %s (rejected with HTTP 400 on Claude 4.7+); "
                               "use reasoning_effort instead.", k, params[k], model)
                continue
            req[k] = params[k]
        if params.get("stop") is not None:
            stop = params["stop"]
            req["stop_sequences"] = [stop] if isinstance(stop, str) else list(stop)
        tools = self._convert_tools(params.get("tools"))
        if tools:
            req["tools"] = tools
            tc = self._convert_tool_choice(params.get("tool_choice"))
            if tc and tc.get("type") in ("any", "tool") and claude_rejects_forced_tool_choice(model):
                what = f"tool {tc['name']!r}" if tc.get("type") == "tool" else "a tool (required)"
                note = (f"{model} rejects a forced tool_choice (HTTP 400); asked with tool_choice=auto instead "
                        f"of forcing {what}, so the model may answer without calling it.")
                logger.warning(note)
                warnings.append(note)
                tc = {"type": "auto"}
            if tc:
                req["tool_choice"] = tc
        if shape == CLAUDE_SHAPE_ADAPTIVE and not params.get("max_completion_tokens"):
            # 4.7+ may think even without reasoning_effort (always on for Fable /
            # Opus 5.5, default on for Opus 5 / Sonnet 5 / 5.5), and thinking
            # counts against max_tokens — 4096 would cut answers short
            req["max_tokens"] = max(req["max_tokens"], self.ADAPTIVE_DEFAULT_MAX_TOKENS)
        # output_config goes out via extra_body so an older SDK does not choke on it
        output_config: dict[str, Any] = {}
        thinking = params.get("thinking")
        effort = params.get("reasoning_effort")
        if effort == "none":
            effort = None
        if thinking == {"type": "enabled"}:
            # complete_text(thinking=true) — DeepSeek's switch. Claude needs
            # budget_tokens with "enabled" (and 4.7+ refuse it outright), so it
            # means "think": at the caller's reasoning_effort, else the model's
            # default depth (a medium budget on pre-4.6 models).
            thinking = None
            effort = effort or (self.DEFAULT_EFFORT if shape == CLAUDE_SHAPE_BUDGET else self.MODEL_DEFAULT_EFFORT)
        elif thinking == {"type": "disabled"} and claude_rejects_disabled_thinking(model):
            note = f"{model} always thinks and rejects thinking=disabled (HTTP 400); sent without it."
            logger.warning(note)
            warnings.append(note)
            thinking = None
        if isinstance(thinking, dict) and thinking.get("type"):
            req["thinking"] = thinking  # caller's own thinking config: sent as given
        elif effort:
            if shape == CLAUDE_SHAPE_BUDGET:
                budget = self.THINKING_BUDGETS.get(effort, self.THINKING_BUDGETS["medium"])
                req["thinking"] = {"type": "enabled", "budget_tokens": budget}
                if req["max_tokens"] <= budget:
                    req["max_tokens"] = budget + self.DEFAULT_MAX_TOKENS
                # extended thinking forbids temperature/top_p tweaks
                req.pop("temperature", None)
                req.pop("top_p", None)
            else:
                # 4.6+: adaptive thinking, depth via output_config.effort. Sent
                # explicitly: on Opus 4.7/4.8 (and 4.6) omitting it means no thinking.
                req["thinking"] = {"type": "adaptive"}
                level = claude_effort(effort, shape)
                if level:
                    output_config["effort"] = level
                elif effort != self.MODEL_DEFAULT_EFFORT:
                    logger.warning("reasoning_effort=%r has no Claude effort level; %s runs at its default effort",
                                   effort, model)
                if not params.get("max_completion_tokens"):
                    req["max_tokens"] = max(req["max_tokens"], self.ADAPTIVE_DEFAULT_MAX_TOKENS)
        rf = params.get("response_format")
        if isinstance(rf, dict) and rf.get("type") == "json_schema":
            schema = (rf.get("json_schema") or {}).get("schema") or rf.get("schema")
            if schema:
                # Structured outputs: output_config.format (platform docs 2026-09).
                output_config["format"] = {"type": "json_schema", "schema": schema}
        if output_config:
            req["extra_body"] = {"output_config": output_config}
        if warnings:
            req[self._REQUEST_WARNINGS] = warnings  # popped before sending; ends up in metadata["warnings"]
        return req

    #: private request key carrying what _build_request changed on the caller;
    #: never sent (complete/stream pop it) — lands in TextResult.metadata["warnings"]
    _REQUEST_WARNINGS = "_omniapi_warnings"

    @staticmethod
    def _parse_response(resp: Any, model: str, provider: str) -> TextResult:
        texts: list[str] = []
        thoughts: list[str] = []
        tool_calls: list[dict[str, Any]] = []
        signed: list[dict[str, Any]] = []
        for block in getattr(resp, "content", []) or []:
            btype = getattr(block, "type", None)
            if btype == "text":
                texts.append(getattr(block, "text", ""))
            elif btype == "thinking":
                thoughts.append(getattr(block, "thinking", ""))
                signed.append({"type": "thinking", "thinking": getattr(block, "thinking", "") or "",
                               "signature": getattr(block, "signature", "") or ""})
            elif btype == "redacted_thinking":
                signed.append({"type": "redacted_thinking", "data": getattr(block, "data", "") or ""})
            elif btype == "tool_use":
                tool_calls.append(
                    {
                        "id": getattr(block, "id", ""),
                        "type": "function",
                        "function": {
                            "name": getattr(block, "name", ""),
                            "arguments": json.dumps(getattr(block, "input", {}) or {}),
                        },
                    }
                )
        u = getattr(resp, "usage", None)
        usage = None
        if u:
            usage = {
                "prompt_tokens": getattr(u, "input_tokens", None),
                "completion_tokens": getattr(u, "output_tokens", None),
            }
            cached = getattr(u, "cache_read_input_tokens", None)
            if cached is not None:
                usage["cached_tokens"] = cached
            if usage["prompt_tokens"] is not None and usage["completion_tokens"] is not None:
                usage["total_tokens"] = usage["prompt_tokens"] + usage["completion_tokens"]
        stop = getattr(resp, "stop_reason", None)
        finish = {"end_turn": "stop", "max_tokens": "length", "tool_use": "tool_calls",
                  "stop_sequence": "stop"}.get(stop, stop)
        return TextResult(
            text="".join(texts),
            model=getattr(resp, "model", model),
            reasoning="\n".join(thoughts) or None,
            finish_reason=finish,
            usage=usage,
            tool_calls=tool_calls or None,
            metadata=AnthropicTextProvider._metadata(provider, tool_calls, signed),
        )

    @staticmethod
    def _metadata(provider: str, tool_calls: list[dict[str, Any]], signed: list[dict[str, Any]]) -> dict[str, Any]:
        """Result metadata; with tool calls, the signed thinking that came with
        them (``replay``) so a later request can send it back."""
        md: dict[str, Any] = {"provider": provider}
        if tool_calls and signed:
            md["replay"] = {ANTHROPIC_THINKING_KEY: signed}
        return md

    async def complete(
        self, model: str, messages: list[dict[str, Any]], **kwargs: Any
    ) -> TextResult:
        if not self.supports_model(model):
            raise ProviderError(
                f"Model '{model}' is not supported by {self.name} provider",
                provider_name=self.name,
                error_code="UNSUPPORTED_MODEL",
            )
        request = self._build_request(model, messages, kwargs)
        warnings = request.pop(self._REQUEST_WARNINGS, None)
        try:
            self._logger.info("Text completion with %s model %s", self.name, model)
            resp = await self.client.messages.create(**request)
            result = self._parse_response(resp, model, self.name)
            if warnings:
                result.metadata["warnings"] = warnings
            return result
        except ProviderError:
            raise
        except Exception as e:
            self._logger.error("Error in %s text completion: %s", self.name, e)
            raise ProviderError(
                f"{self.name} text completion failed: {str(e)}",
                provider_name=self.name,
                error_code="COMPLETION_FAILED",
            )

    _STOP_MAP = {"end_turn": "stop", "max_tokens": "length", "tool_use": "tool_calls", "stop_sequence": "stop"}

    async def stream(
        self, model: str, messages: list[dict[str, Any]], **kwargs: Any
    ) -> AsyncIterator[dict[str, Any]]:
        """Streamed Messages API call, read from the raw server-sent events
        (``message_start`` → ``content_block_start`` / ``content_block_delta``…
        → ``message_delta``). A ``tool_use`` block's input arrives as
        ``input_json_delta`` fragments, joined and parsed when the stream ends;
        thinking blocks keep their ``signature_delta`` for replay."""
        if not self.supports_model(model):
            raise ProviderError(
                f"Model '{model}' is not supported by {self.name} provider",
                provider_name=self.name,
                error_code="UNSUPPORTED_MODEL",
            )
        request = self._build_request(model, messages, kwargs)
        warnings = request.pop(self._REQUEST_WARNINGS, None)
        request["stream"] = True
        texts: list[str] = []
        thoughts: list[str] = []
        usage: dict[str, Any] = {}
        stop: str | None = None
        served_model = model
        blocks: dict[int, dict[str, Any]] = {}  # content block index -> what it holds so far
        try:
            self._logger.info("Text stream with %s model %s", self.name, model)
            stream = await self.client.messages.create(**request)
            async for event in stream:
                etype = getattr(event, "type", None)
                if etype == "content_block_start":
                    cb = getattr(event, "content_block", None)
                    ctype = getattr(cb, "type", None)
                    idx = getattr(event, "index", len(blocks))
                    if ctype == "tool_use":
                        blocks[idx] = {"type": "tool_use", "id": getattr(cb, "id", "") or "", "name": getattr(cb, "name", "") or "",
                                       "json": "", "input": getattr(cb, "input", None)}
                    elif ctype == "thinking":
                        blocks[idx] = {"type": "thinking", "thinking": "", "signature": getattr(cb, "signature", "") or ""}
                    elif ctype == "redacted_thinking":
                        blocks[idx] = {"type": "redacted_thinking", "data": getattr(cb, "data", "") or ""}
                    continue
                if etype == "message_start":
                    msg = getattr(event, "message", None)
                    served_model = getattr(msg, "model", None) or served_model
                    u = getattr(msg, "usage", None)
                    if u is not None:
                        usage["prompt_tokens"] = getattr(u, "input_tokens", None)
                        cached = getattr(u, "cache_read_input_tokens", None)
                        if cached is not None:
                            usage["cached_tokens"] = cached
                elif etype == "content_block_delta":
                    delta = getattr(event, "delta", None)
                    dtype = getattr(delta, "type", None)
                    if dtype == "text_delta":
                        piece = getattr(delta, "text", "") or ""
                        if piece:
                            texts.append(piece)
                            yield {"type": "text", "delta": piece}
                    elif dtype == "thinking_delta":
                        piece = getattr(delta, "thinking", "") or ""
                        if piece:
                            thoughts.append(piece)
                            block = blocks.get(getattr(event, "index", -1))
                            if block is not None and block["type"] == "thinking":
                                block["thinking"] += piece
                            yield {"type": "reasoning", "delta": piece}
                    elif dtype == "signature_delta":
                        block = blocks.get(getattr(event, "index", -1))
                        if block is not None and block["type"] == "thinking":
                            block["signature"] += getattr(delta, "signature", "") or ""
                    elif dtype == "input_json_delta":
                        block = blocks.get(getattr(event, "index", -1))
                        if block is not None and block["type"] == "tool_use":
                            block["json"] += getattr(delta, "partial_json", "") or ""
                elif etype == "message_delta":
                    delta = getattr(event, "delta", None)
                    stop = getattr(delta, "stop_reason", None) or stop
                    u = getattr(event, "usage", None)
                    if u is not None and getattr(u, "output_tokens", None) is not None:
                        usage["completion_tokens"] = u.output_tokens
        except ProviderError:
            raise
        except Exception as e:
            self._logger.error("Error in %s text stream: %s", self.name, e)
            raise ProviderError(
                f"{self.name} text stream failed: {str(e)}",
                provider_name=self.name,
                error_code="COMPLETION_FAILED",
            )
        if usage.get("prompt_tokens") is not None and usage.get("completion_tokens") is not None:
            usage["total_tokens"] = usage["prompt_tokens"] + usage["completion_tokens"]
        tool_calls, signed = self._finish_blocks(blocks)
        yield {
            "type": "done",
            "result": TextResult(
                text="".join(texts),
                model=served_model,
                reasoning="".join(thoughts) or None,
                finish_reason=self._STOP_MAP.get(stop or "", stop),
                usage=usage or None,
                tool_calls=tool_calls or None,
                metadata={**self._metadata(self.name, tool_calls, signed), **({"warnings": warnings} if warnings else {})},
            ),
        }

    @staticmethod
    def _finish_blocks(blocks: dict[int, dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Streamed blocks → (OpenAI-shaped tool calls, signed thinking blocks).
        The same shapes ``_parse_response`` gives for a non-streamed reply."""
        tool_calls: list[dict[str, Any]] = []
        signed: list[dict[str, Any]] = []
        for _, b in sorted(blocks.items()):
            if b["type"] == "tool_use":
                raw = b["json"].strip()
                if raw:
                    try:
                        args = json.loads(raw)
                    except json.JSONDecodeError:
                        args = {"_raw": raw}
                else:
                    args = b.get("input") or {}
                tool_calls.append({"id": b["id"], "type": "function",
                                   "function": {"name": b["name"], "arguments": json.dumps(args, ensure_ascii=False)}})
            elif b["type"] == "thinking":
                signed.append({"type": "thinking", "thinking": b["thinking"], "signature": b["signature"]})
            elif b["type"] == "redacted_thinking":
                signed.append({"type": "redacted_thinking", "data": b["data"]})
        return tool_calls, signed

    async def close(self) -> None:
        try:
            await self.client.close()
        except Exception:
            pass
