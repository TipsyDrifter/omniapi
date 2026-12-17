"""Speech synthesis tool — orchestrates TTS providers.

Routes each request to the provider that owns the requested model, then saves
the audio under storage/audio/<date>/ and returns the file path. ElevenLabs is
the preferred TTS (needs its own key); OpenAI TTS reuses the existing OpenAI key
so speech works even before an ElevenLabs key is added; Gemini TTS is available
when the Gemini slot holds a Developer-API key (not a service-account file).
"""

import logging
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import aiofiles

from ..catalog import catalog
from ..capabilities.speech import (
    ElevenLabsProvider,
    GeminiSpeechProvider,
    OmniPassSpeechProvider,
    OpenAITTSProvider,
    SpeechProvider,
)
from ..config.settings import Settings
from ..providers.base import ProviderConfig

logger = logging.getLogger(__name__)

# Leading token of an output_format -> file extension.
_FORMAT_EXT = {
    "mp3": "mp3",
    "wav": "wav",
    "pcm": "pcm",
    "opus": "opus",
    "ulaw": "ulaw",
    "aac": "aac",
    "flac": "flac",
}


class SpeechTool:
    """Synthesize speech from text via a configured TTS provider."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self._providers: list[SpeechProvider] = []
        self._model_map: dict[str, SpeechProvider] = {}
        self._pass_provider: Optional[OmniPassSpeechProvider] = None
        self._init_providers()

    def _register(self, provider: SpeechProvider) -> None:
        self._providers.append(provider)
        for model_id in provider.get_supported_models():
            self._model_map[model_id] = provider
        logger.info(
            "Speech provider '%s' registered with %d models",
            provider.name,
            len(provider.get_supported_models()),
        )

    def _init_providers(self) -> None:
        # ElevenLabs first (preferred TTS; needs its own key). Listed first so
        # it becomes the default model once a key is present.
        el = getattr(self.settings.providers, "elevenlabs", None)
        if el and el.enabled and el.api_key:
            try:
                self._register(
                    ElevenLabsProvider(
                        ProviderConfig(
                            api_key=el.api_key,
                            base_url=el.base_url,
                            timeout=el.timeout,
                            max_retries=el.max_retries,
                            enabled=el.enabled,
                        )
                    )
                )
            except Exception as e:
                logger.error("Failed to init ElevenLabs provider: %s", e)

        # OpenAI TTS (reuses the OpenAI key — usable without an ElevenLabs key).
        oa = getattr(self.settings.providers, "openai", None)
        if oa and oa.enabled and oa.api_key:
            try:
                self._register(
                    OpenAITTSProvider(
                        ProviderConfig(
                            api_key=oa.api_key,
                            organization=oa.organization,
                            base_url=oa.base_url,
                            timeout=oa.timeout,
                            max_retries=oa.max_retries,
                            enabled=oa.enabled,
                        )
                    )
                )
            except Exception as e:
                logger.error("Failed to init OpenAI TTS provider: %s", e)

        # Gemini TTS (Developer API, API-key auth). Registered last so it never
        # displaces the existing default model.
        self._init_gemini_provider()

        # OmniAPI Pass speech channel (1.6-M5): kept separate for Pass-first + BYOK fallback
        pass_cfg = getattr(self.settings, "omni_pass", None)
        if pass_cfg and getattr(pass_cfg, "enabled", False) and getattr(pass_cfg, "code", ""):
            try:
                self._pass_provider = OmniPassSpeechProvider(
                    ProviderConfig(
                        api_key=pass_cfg.code,
                        base_url=pass_cfg.base_url,
                        timeout=pass_cfg.timeout,
                        max_retries=pass_cfg.max_retries,
                        enabled=pass_cfg.enabled,
                    ),
                    settings=self.settings,
                )
                logger.info("OmniAPI Pass speech channel initialized")
            except Exception as e:
                logger.error("Failed to init OmniAPI Pass speech channel: %s", e)

    @staticmethod
    def _looks_like_service_account(value: str) -> bool:
        """True when the configured secret is a credentials *file*, not a key.

        The Gemini image path authenticates to Vertex AI with a service-account
        JSON file and reuses the same settings field. Gemini TTS needs a plain
        Developer-API key, so a path-shaped value means 'no TTS key here'
        rather than 'try it and fail with a confusing 401'.
        """
        v = (value or "").strip()
        return v.lower().endswith(".json") or "/" in v or "\\" in v

    def _init_gemini_provider(self) -> None:
        gemini_cfg = getattr(self.settings.providers, "gemini", None)
        if not gemini_cfg or not getattr(gemini_cfg, "enabled", False):
            return
        # Read defensively: the Gemini settings block is shared with the image
        # path and its shape may change independently of this tool.
        api_key = (getattr(gemini_cfg, "api_key", "") or "").strip()
        if not api_key:
            return
        if self._looks_like_service_account(api_key):
            logger.info(
                "Skipping Gemini TTS: the Gemini api_key setting looks like a "
                "service-account file path, not a Developer-API key."
            )
            return
        try:
            self._register(
                GeminiSpeechProvider(
                    ProviderConfig(
                        api_key=api_key,
                        timeout=getattr(gemini_cfg, "timeout", 300.0),
                        max_retries=getattr(gemini_cfg, "max_retries", 3),
                        enabled=True,
                    )
                )
            )
        except Exception as e:
            logger.error("Failed to init Gemini TTS provider: %s", e)

    def _default_model(self) -> Optional[str]:
        from ..config.pass_channel import resolve_pass_speech_route
        from ..config.user_settings import default_model

        if self._pass_provider is not None:
            pr = resolve_pass_speech_route(None, self.settings)
            if pr:
                return pr[0]
        if not self._providers:
            return None
        preferred = default_model(self.settings, "speech")
        if preferred and preferred in self._model_map:
            return preferred
        first = self._providers[0]
        return getattr(first, "DEFAULT_MODEL", None) or next(
            iter(first.get_supported_models()), None
        )

    def available_models(self) -> list[str]:
        out = set(self._model_map)
        if self._pass_provider is not None:
            out |= self._pass_provider.get_supported_models()
        return sorted(out)

    @staticmethod
    def _ext_for(output_format: str) -> str:
        head = (output_format or "mp3").split("_")[0].lower()
        return _FORMAT_EXT.get(head, "mp3")

    async def synthesize(
        self,
        text: str,
        voice: Optional[str] = None,
        model: Optional[str] = None,
        output_format: str = "mp3_44100_128",
        instructions: Optional[str] = None,
        speed: Optional[float] = None,
        voice_settings: Optional[dict[str, Any]] = None,
        language_code: Optional[str] = None,
        seed: Optional[int] = None,
        previous_text: Optional[str] = None,
        next_text: Optional[str] = None,
        apply_text_normalization: Optional[str] = None,
        enable_logging: Optional[bool] = None,
    ) -> dict[str, Any]:
        """Synthesize speech and save it to local storage; return the path.

        Advanced params are forwarded only when set; each provider reads the
        ones it understands (OpenAI: instructions/speed; ElevenLabs:
        voice_settings/language_code/seed/previous_text/next_text/
        apply_text_normalization/enable_logging; Gemini: language_code) and
        ignores the rest.

        Gemini TTS only emits PCM, so it returns WAV (or raw PCM) regardless of
        the requested container.
        """
        from ..config.pass_channel import PassExhaustedError, publish_pass_event, resolve_pass_speech_route

        extra: dict[str, Any] = {}
        if instructions is not None:
            extra["instructions"] = instructions
        if speed is not None:
            extra["speed"] = speed
        if voice_settings is not None:
            extra["voice_settings"] = voice_settings
        if language_code is not None:
            extra["language_code"] = language_code
        if seed is not None:
            extra["seed"] = seed
        if previous_text is not None:
            extra["previous_text"] = previous_text
        if next_text is not None:
            extra["next_text"] = next_text
        if apply_text_normalization is not None:
            extra["apply_text_normalization"] = apply_text_normalization
        if enable_logging is not None:
            extra["enable_logging"] = enable_logging

        pass_route = resolve_pass_speech_route(model, self.settings) if self._pass_provider is not None else None
        using_pass = bool(pass_route and self._pass_provider is not None)
        pass_fallback = False

        if using_pass and self._pass_provider is not None and pass_route is not None:
            target_model, pass_upstream = pass_route
            provider: SpeechProvider = self._pass_provider
            try:
                result = await self._pass_provider.synthesize(
                    text,
                    voice=voice,
                    model=target_model,
                    output_format=output_format,
                    _pass_provider=pass_upstream,
                    **extra,
                )
            except PassExhaustedError:
                fb_model = model or (
                    getattr(self._providers[0], "DEFAULT_MODEL", None) if self._providers else None
                )
                fb_prov = self._model_map.get(fb_model) if fb_model else None
                if not fb_prov and self._providers:
                    fb_prov = self._providers[0]
                    fb_model = getattr(fb_prov, "DEFAULT_MODEL", None) or next(iter(fb_prov.get_supported_models()), None)
                if not fb_prov or not fb_model:
                    raise
                target_model = fb_model
                provider = fb_prov
                using_pass = False
                pass_fallback = True
                publish_pass_event(
                    self.settings,
                    "pass.fallback",
                    {"modality": "speech", "provider": provider.name, "model": target_model},
                )
                result = await provider.synthesize(
                    text,
                    voice=voice,
                    model=target_model,
                    output_format=output_format,
                    **extra,
                )
        else:
            if not self._providers:
                raise RuntimeError(
                    "No speech provider is configured. Set PROVIDERS__ELEVENLABS__API_KEY, "
                    "or use OpenAI TTS via PROVIDERS__OPENAI__API_KEY — with the matching "
                    "__ENABLED=true, or activate an OmniAPI Pass plan with speech unlocked."
                )
            target_model = model or self._default_model()
            byok_provider = self._model_map.get(target_model)
            if not byok_provider:
                raise RuntimeError(
                    f"No speech provider for model '{target_model}'. "
                    f"Available models: {self.available_models()}"
                )
            provider = byok_provider
            result = await provider.synthesize(
                text,
                voice=voice,
                model=target_model,
                output_format=output_format,
                **extra,
            )

        ext = self._ext_for(result.output_format or output_format)
        now = datetime.now(timezone.utc)
        out_dir = Path(self.settings.storage.base_path) / "audio" / now.strftime(
            "%Y-%m-%d"
        )
        out_dir.mkdir(parents=True, exist_ok=True)
        fname = f"speech_{now.strftime('%Y%m%d%H%M%S')}_{uuid.uuid4().hex[:8]}.{ext}"
        out_path = (out_dir / fname).resolve()
        # Async write so multi-MB audio never stalls the event loop.
        async with aiofiles.open(out_path, "wb") as f:
            await f.write(result.audio_data)

        used_model = result.metadata.get("model") or target_model
        # No speech vendor reports what a call cost. A model priced per character (every ElevenLabs
        # model, OpenAI tts-1 / tts-1-hd) has a bill that follows from the text, so the ledger gets that
        # amount, marked as an estimate. Token-priced ones (gpt-4o-mini-tts, Gemini) are left without a
        # cost: characters say nothing reliable about their audio tokens.
        reported = result.metadata.get("cost_usd")
        if isinstance(reported, (int, float)) and not isinstance(reported, bool):
            cost: dict[str, Any] = {"cost_usd": float(reported)}
        else:
            estimated = catalog.estimate_speech_cost(used_model, len(text))
            cost = {"cost_usd": estimated, "cost_estimated": True} if estimated is not None else {}
        return {
            "audio_path": str(out_path),
            "audio_url": f"file://{out_path}",
            "model": used_model,
            "model_status": provider.model_status(used_model),
            "model_shutdown": provider.MODEL_SHUTDOWN.get(used_model),
            "provider": result.metadata.get("provider"),
            "voice_id": result.metadata.get("voice_id"),
            "output_format": result.output_format,
            "bytes": len(result.audio_data),
            **({"via_pass": True} if using_pass else {}),
            **({"pass_fallback": True} if pass_fallback else {}),
            **cost,
        }

    async def close(self) -> None:
        for provider in self._providers:
            if hasattr(provider, "close"):
                await provider.close()
        if self._pass_provider is not None:
            await self._pass_provider.close()
