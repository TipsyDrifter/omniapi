"""Text completion tool — orchestrates the text providers (OpenAI, DeepSeek,
xAI, MiniMax, Moonshot, Z.ai, Qwen, Mistral, Anthropic, Gemini, OpenRouter).

Reads settings, initializes every configured provider, resolves tier aliases
(``cheap`` / ``standard`` / ``strong``) through the model catalog and routes
each request to the provider that owns the requested model. Routing is
dynamic: a model discovered at startup is callable without a code change.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from ..capabilities.text import (
    AnthropicTextProvider,
    DeepSeekTextProvider,
    GeminiTextProvider,
    MiniMaxTextProvider,
    MistralTextProvider,
    MoonshotTextProvider,
    OmniPassTextProvider,
    OpenAITextProvider,
    OpenRouterTextProvider,
    QwenTextProvider,
    TextProvider,
    XAITextProvider,
    ZaiTextProvider,
)
from ..catalog import catalog
from ..config.settings import Settings
from ..providers.base import ProviderConfig

logger = logging.getLogger(__name__)

# settings.providers.<key> → provider class
_PROVIDER_CLASSES: dict[str, type[TextProvider]] = {
    "openai": OpenAITextProvider,
    "deepseek": DeepSeekTextProvider,
    "xai": XAITextProvider,
    "minimax": MiniMaxTextProvider,
    "moonshot": MoonshotTextProvider,
    "zai": ZaiTextProvider,
    "qwen": QwenTextProvider,
    "mistral": MistralTextProvider,
    "anthropic": AnthropicTextProvider,
    "gemini": GeminiTextProvider,
    "openrouter": OpenRouterTextProvider,
}


class TextTool:
    """Complete text/chat prompts via a configured text provider."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self._providers: list[TextProvider] = []
        self._by_key: dict[str, TextProvider] = {}
        self._pass_provider: Optional[OmniPassTextProvider] = None
        self._init_providers()

    def _register(self, provider: TextProvider) -> None:
        self._providers.append(provider)
        self._by_key[provider.PROVIDER_KEY] = provider
        logger.info(
            "Text provider '%s' registered (%d static models)",
            provider.name,
            len(provider.SUPPORTED_MODELS),
        )

    def _init_providers(self) -> None:
        for key, cls in _PROVIDER_CLASSES.items():
            cfg = getattr(self.settings.providers, key, None)
            if not (cfg and cfg.enabled and cfg.api_key):
                continue
            try:
                self._register(
                    cls(
                        ProviderConfig(
                            api_key=cfg.api_key,
                            organization=getattr(cfg, "organization", None),
                            base_url=getattr(cfg, "base_url", None)
                            if key != "gemini"
                            else None,  # Gemini text uses the OpenAI-compat URL
                            timeout=cfg.timeout,
                            max_retries=cfg.max_retries,
                            enabled=cfg.enabled,
                        )
                    )
                )
            except Exception as e:
                logger.error("Failed to init %s text provider: %s", key, e)
        pass_cfg = getattr(self.settings, "omni_pass", None)
        if pass_cfg and getattr(pass_cfg, "enabled", False) and getattr(pass_cfg, "code", ""):
            try:
                self._pass_provider = OmniPassTextProvider(
                    ProviderConfig(
                        api_key=pass_cfg.code,
                        base_url=pass_cfg.base_url,
                        timeout=pass_cfg.timeout,
                        max_retries=pass_cfg.max_retries,
                        enabled=pass_cfg.enabled,
                    ),
                    settings=self.settings,
                )
                logger.info("OmniAPI Pass text channel initialized")
            except Exception as e:
                logger.error("Failed to init OmniAPI Pass text channel: %s", e)

    # ------------------------------------------------------------ routing
    def _provider_for(self, model: str) -> Optional[TextProvider]:
        # 1) catalog knows the provider (curated or discovered)
        key = catalog.provider_of(model)
        if key and key in self._by_key:
            return self._by_key[key]
        # 2) static rosters
        for p in self._providers:
            if model in p.SUPPORTED_MODELS:
                return p
        # 3) namespaced ids → OpenRouter (accepts unknown ids)
        if "/" in model and "openrouter" in self._by_key:
            return self._by_key["openrouter"]
        # 4) any provider that claims it dynamically
        for p in self._providers:
            if p.supports_model(model) and not p.ACCEPT_UNKNOWN_MODELS:
                return p
        return None

    def _default_model(self) -> Optional[str]:
        """The configured chat default (``cheap`` unless the settings say
        otherwise) when its provider is configured, else the first registered
        provider's default."""
        from ..config.user_settings import default_model

        preferred = catalog.resolve(default_model(self.settings, "chat"))
        if preferred and self._provider_for(preferred):
            return preferred
        if not self._providers:
            return None
        return self._providers[0].DEFAULT_MODEL

    def available_models(self) -> list[str]:
        from ..config.pass_channel import DEFAULT_PASS_MODELS, is_pass_usable, pass_model_callable, pass_state_for

        out: set[str] = set()
        for p in self._providers:
            out |= p.get_supported_models()
        if self._pass_provider is not None and is_pass_usable(self.settings, "text"):
            state = pass_state_for(self.settings) or {}
            defs = state.get("default_models") or DEFAULT_PASS_MODELS
            for tier in ("cheap", "standard", "strong"):
                if defs.get(tier):
                    out.add(defs[tier])
            for m in state.get("allowed_models") or []:
                out.add(m)
            for entry in catalog.models(modality="text", include_snapshots=False):
                if pass_model_callable(entry, self.settings):
                    out.add(entry.id)
        return sorted(out)

    def available_providers(self) -> list[str]:
        from ..config.pass_channel import is_pass_usable

        out = [p.PROVIDER_KEY for p in self._providers]
        if self._pass_provider is not None and is_pass_usable(self.settings, "text"):
            out.insert(0, self._pass_provider.PROVIDER_KEY)
        return out

    def _pass_route(self, model: Optional[str]) -> Optional[tuple[str, str]]:
        from ..config.pass_channel import resolve_pass_text_route

        if self._pass_provider is None:
            return None
        return resolve_pass_text_route(model, self.settings)

    def _pass_target(self, model: Optional[str]) -> Optional[str]:
        r = self._pass_route(model)
        return r[0] if r else None

    def _byok_route_optional(self, model: Optional[str], *, strict: bool) -> Optional[tuple[str, TextProvider]]:
        """Resolve ``model`` against BYOK providers only, returning None if unavailable."""
        if not self._providers:
            return None
        if strict:
            target = (catalog.resolve(model) or model) if model else self._default_model()
        else:
            target = catalog.resolve(model) or self._default_model()
        provider = self._provider_for(target) if target else None
        if not provider:
            return None
        return str(target), provider

    def _is_pass_configured_exhausted(self) -> bool:
        from ..config.pass_channel import pass_state_for

        if self._pass_provider is None:
            return False
        st = pass_state_for(self.settings)
        return bool(st and st.get("status") == "exhausted")

    # ------------------------------------------------------------ complete
    async def complete(
        self,
        prompt: Optional[str] = None,
        messages: Optional[list[dict[str, Any]]] = None,
        model: Optional[str] = None,
        system: Optional[str] = None,
        **params: Any,
    ) -> dict[str, Any]:
        """Complete a prompt (or a full messages list) with the chosen model.

        ``model`` may be a tier (``cheap``/``standard``/``strong``), an alias
        or a provider model id. Advanced params are forwarded only when set;
        each provider drops the ones it does not understand.
        """
        from ..capabilities.echo import is_echo_model
        from ..config.pass_channel import PassExhaustedError, publish_pass_event
        from ..devmode import offline, refuse_if_offline

        if is_echo_model(model):  # development stand-in: no vendor call
            echo_model, echo = self.route(model)
            if messages is None:
                messages = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt or ""}]
            r = await echo.complete(echo_model, messages)
            return {"text": r.text, "model": r.model, "requested_model": model, "provider": "echo", "reasoning": r.reasoning,
                    "finish_reason": r.finish_reason, "tool_calls": None, "usage": r.usage, "cost_usd": 0.0, "deprecated": None}

        requested = model
        if messages is None:
            messages = []
            if system:
                messages.append({"role": "system", "content": system})
            messages.append({"role": "user", "content": prompt or ""})
        clean = {k: v for k, v in params.items() if v is not None}

        # Pass-first routing (1.5-M4 → 1.6-M5): use OmniAPI Pass whenever usable; on 402 fall back to BYOK
        pass_route = self._pass_route(model)
        pass_model = pass_route[0] if pass_route else None
        pass_upstream = pass_route[1] if pass_route else None
        pass_fallback = False
        if pass_model and self._pass_provider is not None:
            try:
                pass_params = {**clean, **({"_pass_provider": pass_upstream} if pass_upstream else {})}
                result = await self._pass_provider.complete(pass_model, messages, **pass_params)
                cost = result.cost_usd
                if cost is None:
                    cost = catalog.estimate_text_cost(pass_model, result.usage)
                return {
                    "text": result.text,
                    "model": result.model,
                    "requested_model": requested,
                    "provider": result.metadata.get("provider") or self._pass_provider.PROVIDER_KEY,
                    "reasoning": result.reasoning,
                    "finish_reason": result.finish_reason,
                    "tool_calls": result.tool_calls,
                    "usage": result.usage,
                    "cost_usd": cost,
                    "deprecated": None,
                    "via_pass": True,
                }
            except PassExhaustedError:
                byok = self._byok_route_optional(model, strict=False)
                if not byok or offline():
                    raise
                pass_fallback = True
                publish_pass_event(
                    self.settings,
                    "pass.fallback",
                    {"modality": "text", "provider": byok[1].PROVIDER_KEY, "model": byok[0]},
                )
        elif self._is_pass_configured_exhausted() and not self._providers:
            raise PassExhaustedError("這組試玩邀請碼的體驗額度已用完，請至設定頁補上個人 API Key 或更換邀請碼。")

        refuse_if_offline(f"text model '{model or 'default'}'")

        if not self._providers:
            raise RuntimeError(
                "No text provider is configured. Set a provider API key or activate an OmniAPI Pass invite code."
            )

        target_model = catalog.resolve(model) or self._default_model()
        provider = self._provider_for(target_model) if target_model else None
        if not provider:
            raise RuntimeError(
                f"No text provider for model '{requested or target_model}'. "
                f"Configured providers: {self.available_providers()}. "
                "Use list_available_models to see what is online."
            )

        entry = catalog.get(target_model)
        if entry and entry.status == "deprecated":
            logger.warning(
                "Model %s is deprecated%s%s",
                target_model,
                f" (shutdown {entry.shutdown})" if entry.shutdown else "",
                f"; use {entry.replacement}" if entry.replacement else "",
            )

        result = await provider.complete(target_model, messages, **clean)

        cost = result.cost_usd
        if cost is None:
            cost = catalog.estimate_text_cost(target_model, result.usage)

        return {
            "text": result.text,
            "model": result.model,
            "requested_model": requested,
            "provider": result.metadata.get("provider"),
            "reasoning": result.reasoning,
            "finish_reason": result.finish_reason,
            "tool_calls": result.tool_calls,
            "usage": result.usage,
            "cost_usd": cost,
            "deprecated": bool(entry and entry.status == "deprecated") or None,
            **({"pass_fallback": True} if pass_fallback else {}),
        }

    # ------------------------------------------------------------ stream (chat)
    def route(self, model: Optional[str]) -> tuple[str, TextProvider]:
        """Resolve ``model`` (tier / alias / id) to ``(model id, provider)``.

        Stricter than ``complete()``: a model the catalog does not know is
        passed on as typed (a provider may still claim it) instead of being
        quietly swapped for the default — in a chat the owner picked the
        model on purpose, answering with another one would be a lie.
        """
        from ..capabilities.echo import EchoTextProvider, echo_enabled, is_echo_model
        from ..config.pass_channel import PassExhaustedError

        if is_echo_model(model):
            if not echo_enabled():
                raise RuntimeError("The echo model is for development only (start the daemon with OMNIAPI_DEV=1).")
            if "echo" not in self._by_key:
                self._by_key["echo"] = EchoTextProvider()
            return str(model), self._by_key["echo"]

        pass_model = self._pass_target(model)
        if pass_model and self._pass_provider is not None:
            return pass_model, self._pass_provider

        if self._is_pass_configured_exhausted() and not self._providers:
            raise PassExhaustedError("這組試玩邀請碼的體驗額度已用完，請至設定頁補上個人 API Key 或更換邀請碼。")

        from ..devmode import refuse_if_offline

        refuse_if_offline(f"text model '{model or 'default'}'")
        if not self._providers:
            raise RuntimeError("No text provider is configured (set a provider API key or activate OmniAPI Pass).")
        target = (catalog.resolve(model) or model) if model else self._default_model()
        provider = self._provider_for(target) if target else None
        if not provider:
            raise RuntimeError(
                f"No text provider for model '{model or target}'. "
                f"Configured providers: {self.available_providers()}."
            )
        return str(target), provider

    async def stream(
        self,
        messages: list[dict[str, Any]],
        model: Optional[str] = None,
        **params: Any,
    ):
        """Async generator: ``{"type": "text"|"reasoning", "delta"}`` pieces,
        then one ``{"type": "done", ...}`` shaped like ``complete()``'s return.

        ``tools`` (OpenAI-shaped function tools) go to the provider when given;
        the tool calls of the reply — text and calls may come together — are
        on ``done`` as ``tool_calls`` (OpenAI-shaped, arguments a JSON string).
        ``replay`` is what the vendor needs back with them on a later request
        (Anthropic's signed thinking), private keys to merge into the stored
        assistant message's provider form; ``None`` when there is nothing."""
        from ..config.pass_channel import PassExhaustedError, publish_pass_event
        from ..devmode import offline

        target_model, provider = self.route(model)
        clean = {k: v for k, v in params.items() if v is not None}
        if provider is self._pass_provider:
            pr = self._pass_route(model)
            if pr and pr[1]:
                clean["_pass_provider"] = pr[1]
        pass_fallback = False
        emitted = False

        async def _consume(t_model: str, prov: TextProvider, call_params: dict[str, Any]):
            nonlocal emitted
            async for piece in prov.stream(t_model, messages, **call_params):
                if piece.get("type") != "done":
                    emitted = True
                    yield piece
                    continue
                result = piece["result"]
                cost = result.cost_usd
                if cost is None:
                    cost = catalog.estimate_text_cost(t_model, result.usage)
                yield {
                    "type": "done",
                    "text": result.text,
                    "model": result.model or t_model,
                    "requested_model": model,
                    "provider": result.metadata.get("provider") or prov.PROVIDER_KEY,
                    "reasoning": result.reasoning,
                    "finish_reason": result.finish_reason,
                    "usage": result.usage,
                    "cost_usd": cost,
                    "tool_calls": result.tool_calls,
                    "replay": (result.metadata or {}).get("replay"),
                    **({"via_pass": True} if prov is self._pass_provider else {}),
                    **({"pass_fallback": True} if pass_fallback else {}),
                }

        try:
            async for item in _consume(target_model, provider, clean):
                yield item
        except PassExhaustedError:
            if emitted or provider is not self._pass_provider:
                raise
            byok = self._byok_route_optional(model, strict=False)
            if not byok or offline():
                raise
            pass_fallback = True
            publish_pass_event(
                self.settings,
                "pass.fallback",
                {"modality": "text", "provider": byok[1].PROVIDER_KEY, "model": byok[0]},
            )
            byok_params = {k: v for k, v in clean.items() if k != "_pass_provider"}
            async for item in _consume(byok[0], byok[1], byok_params):
                yield item

    async def close(self) -> None:
        for provider in self._providers:
            if hasattr(provider, "close"):
                await provider.close()
        if self._pass_provider is not None:
            await self._pass_provider.close()
