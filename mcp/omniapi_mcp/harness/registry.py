"""Model → harness routing, smart Claude Code fallback, and harness availability.

Routing rule (D18, D91):
- Each vendor prefers its own official CLI harness when installed
  (openai→codex, google→gemini, qwen→qwen, moonshot→kimi, mistral→vibe,
  xai→grok, anthropic/deepseek/minimax/zai/openrouter→claude).
- Smart fallback: if a vendor's dedicated CLI (``qwen``, ``kimi``) is not
  installed locally, but the vendor exposes an official Anthropic-compatible
  direct endpoint AND ``Claude Code`` is available, auto-routing falls back
  seamlessly to ``claude`` using the user's direct vendor key (no OpenRouter
  hop required).
- A caller may still force ``harness=`` explicitly.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from ..catalog import catalog
from .base import which_cli
from .events import RunSpec

logger = logging.getLogger(__name__)

VALID_EFFORTS = ("low", "medium", "high", "xhigh", "max")
VALID_HARNESSES = ("claude", "codex", "gemini", "qwen", "kimi", "vibe", "grok")

# provider → (preferred_native_harness, direct_claude_endpoint)
_PROVIDER_ROUTE: dict[str, tuple[Optional[str], Optional[str]]] = {
    "anthropic": ("claude", "anthropic"),
    "deepseek": ("claude", "deepseek"),
    "minimax": ("claude", "minimax"),
    "moonshot": ("kimi", "moonshot"),
    "zai": ("claude", "zai"),
    "qwen": ("qwen", "qwen"),
    "openrouter": ("claude", "openrouter"),
    "openai": ("codex", None),
    "google": ("gemini", None),
    "xai": ("grok", None),
    "mistral": ("vibe", None),
}

# Non-claude harness metadata: key → (display_name, cli_name, provider_key, env_key, label_zh, tool_id, fallback_endpoint)
NATIVE_HARNESS_META: dict[str, dict[str, Any]] = {
    "codex": {
        "name": "Codex",
        "cli": "codex",
        "provider": "openai",
        "env_key": "OPENAI",
        "key_label": "OpenAI",
        "tool_id": "codex",
        "fallback_claude_endpoint": None,
    },
    "gemini": {
        "name": "Gemini CLI",
        "cli": "gemini",
        "provider": "google",
        "env_key": "GEMINI",
        "key_label": "Gemini",
        "tool_id": "gemini_cli",
        "fallback_claude_endpoint": None,
    },
    "qwen": {
        "name": "Qwen Code",
        "cli": "qwen",
        "provider": "qwen",
        "env_key": "QWEN",
        "key_label": "Qwen",
        "tool_id": "qwen_cli",
        "fallback_claude_endpoint": "qwen",
    },
    "kimi": {
        "name": "Kimi Code",
        "cli": "kimi",
        "provider": "moonshot",
        "env_key": "MOONSHOT",
        "key_label": "Moonshot",
        "tool_id": "kimi_cli",
        "fallback_claude_endpoint": "moonshot",
    },
    "vibe": {
        "name": "Mistral Vibe",
        "cli": "vibe",
        "provider": "mistral",
        "env_key": "MISTRAL",
        "key_label": "Mistral",
        "tool_id": "vibe_cli",
        "fallback_claude_endpoint": None,
    },
    "grok": {
        "name": "Grok Build",
        "cli": "grok",
        "provider": "xai",
        "env_key": "XAI",
        "key_label": "xAI",
        "tool_id": "grok_cli",
        "fallback_claude_endpoint": None,
    },
}

# our provider key → the vendor prefix OpenRouter uses for the same model (openai/gpt-6-sol)
_OPENROUTER_VENDOR = {
    "openai": "openai",
    "google": "google",
    "xai": "x-ai",
    "qwen": "qwen",
    "mistral": "mistralai",
    "moonshot": "moonshotai",
}

# DeepSeek's Anthropic endpoint maps claude aliases to its models (official):
# claude-haiku/sonnet → deepseek-flash, claude-opus → deepseek-v4-pro.
DEEPSEEK_CLI_ALIAS = {"deepseek-flash": "claude-sonnet-5", "deepseek-v4-pro": "claude-opus-5"}


class HarnessRegistry:
    def __init__(self, settings: Any, store: Any = None):
        self.settings = settings
        self.store = store  # only the replay harness needs it

    def _provider_configured(self, key: str) -> bool:
        if key == "anthropic":
            # subscription endpoint: the owner's Claude Code login is enough
            from pathlib import Path

            return (Path.home() / ".claude" / ".credentials.json").exists() or self._provider_configured("anthropic-api")
        if key == "anthropic-api":
            key = "anthropic"
        cfg = getattr(self.settings.providers, "gemini" if key == "google" else key, None)
        return bool(cfg and getattr(cfg, "enabled", False) and getattr(cfg, "api_key", ""))

    def claude_cli(self):
        """Where the Claude Code executable is (``harness.claude.find_claude_cli``); every
        Claude run needs one, whichever endpoint it talks to."""
        from .claude import find_claude_cli

        return find_claude_cli(self.settings)

    def native_cli_path(self, harness: str) -> Optional[str]:
        """Locate the CLI executable for a non-Claude harness."""
        if harness == "claude":
            return self.claude_cli().path
        if harness == "qwen":
            from .qwen import find_qwen_cli

            return find_qwen_cli()
        if harness == "kimi":
            from .kimi import find_kimi_cli

            return find_kimi_cli()
        if harness == "vibe":
            from .vibe import find_vibe_cli

            return find_vibe_cli()
        if harness == "grok":
            from .grok import find_grok_cli

            return find_grok_cli()
        meta = NATIVE_HARNESS_META.get(harness)
        return which_cli(meta["cli"]) if meta else None

    def claude_availability(self) -> dict[str, Any]:
        """The claude entry of ``/api/harnesses``: usable only when the CLI is found AND at
        least one endpoint has credentials (or OmniAPI Pass unlocks dispatch)."""
        from ..config.pass_channel import is_pass_dispatch_usable

        endpoints = {
            k: self._provider_configured(k)
            for k in ("anthropic", "anthropic-api", "deepseek", "minimax", "moonshot", "zai", "qwen", "openrouter")
        }
        pass_ok = is_pass_dispatch_usable(self.settings, "claude")
        if pass_ok:
            endpoints["omni_pass"] = True
        cli = self.claude_cli()
        out: dict[str, Any] = {
            "name": "Claude Code",
            "available": cli.path is not None and any(endpoints.values()),
            "cli": cli.path is not None,
            "cli_path": cli.path,
            "cli_source": cli.source,
            "endpoints": endpoints,
            "resume": True,
            "tool_id": "claude_code",
            **({"via_pass": True} if pass_ok else {}),
        }
        if cli.path is None:
            out["reason"] = "沒有裝 Claude Code（找不到 claude.exe）"
            out["cli_reason"] = cli.reason
        elif not any(endpoints.values()):
            out["reason"] = "沒有登入 Claude Code，也沒有設定 Anthropic／DeepSeek／MiniMax／Moonshot／Z.ai／Qwen／OpenRouter 的 key"
        return out

    def all_availability(self, *, include_replay: bool = False) -> dict[str, Any]:
        """Availability map for ``GET /api/harnesses``."""
        from ..config.pass_channel import is_pass_dispatch_usable, pass_covers_provider, pass_state_for

        claude_info = self.claude_availability()
        p_state = pass_state_for(self.settings)
        out: dict[str, Any] = {"claude": claude_info}
        for key, meta in NATIVE_HARNESS_META.items():
            cli_path = self.native_cli_path(key)
            has_cli = bool(cli_path)
            has_key = self._provider_configured(meta["provider"])
            via_pass = is_pass_dispatch_usable(self.settings, key) and pass_covers_provider(
                meta["provider"], p_state, modality="dispatch"
            )
            has_cred = has_key or via_pass
            fb_ep = meta["fallback_claude_endpoint"]
            fb_pass = bool(fb_ep and is_pass_dispatch_usable(self.settings, "claude") and pass_covers_provider(meta["provider"], p_state, modality="dispatch"))
            can_fallback = bool(fb_ep and claude_info.get("cli") and (has_key or fb_pass))
            entry: dict[str, Any] = {
                "name": meta["name"],
                "available": has_cli and has_cred,
                "cli": has_cli,
                "cli_path": cli_path,
                "resume": True,
                "provider": meta["provider"],
                "tool_id": meta["tool_id"],
                **({"via_pass": True} if via_pass else {}),
                **({"fallback_harness": "claude", "fallback_ready": can_fallback} if fb_ep else {}),
            }
            if not has_cli:
                entry["reason"] = f"沒有裝 {meta['name']}（找不到 {meta['cli']}）"
            elif not has_cred:
                entry["reason"] = f"沒有設定 {meta['key_label']} 的 key"
            out[key] = entry
        if include_replay:
            out["replay"] = {"name": "重播（開發用）", "available": True, "resume": True}
        return out

    def resolve(self, spec: RunSpec) -> RunSpec:
        """Fill resolved_model / provider / harness / endpoint on the spec."""
        if spec.effort is not None:
            eff = str(spec.effort).strip().lower()
            if eff not in VALID_EFFORTS:
                raise ValueError(f"Unknown effort '{spec.effort}' ({' | '.join(VALID_EFFORTS)})")
            spec.effort = eff
        if spec.harness == "replay" or (spec.model or "").startswith("replay"):
            # development-only: re-emit a stored run, no model call, no billing
            from .replay import replay_enabled

            if not replay_enabled():
                raise ValueError("The replay harness is for development only (start the daemon with OMNIAPI_DEV=1).")
            spec.resolved_model = spec.model if (spec.model or "").startswith("replay") else "replay"
            spec.provider = "replay"
            spec.harness = "replay"
            spec.endpoint = None
            return spec
        from ..devmode import offline, offline_message

        if offline():
            raise ValueError(offline_message(f"an agent run on '{spec.model}'"))
        model = catalog.resolve(spec.model) or spec.model
        provider = catalog.provider_of(model)
        if provider is None and "/" in model:
            provider = "openrouter"
        if provider is None:
            raise ValueError(
                f"Unknown model '{spec.model}'. Use a tier (cheap/standard/strong), a catalog id, "
                "or an OpenRouter 'vendor/model' id — see list_available_models(modality='text')."
            )
        native_harness, direct_claude_ep = _PROVIDER_ROUTE.get(provider, ("claude", "openrouter"))
        harness = native_harness
        endpoint = direct_claude_ep if native_harness == "claude" else None

        if spec.harness:
            if spec.harness not in VALID_HARNESSES:
                raise ValueError(f"Unknown harness '{spec.harness}' ({' | '.join(VALID_HARNESSES)})")
            if spec.harness == "claude":
                if direct_claude_ep is not None:
                    harness = "claude"
                    endpoint = direct_claude_ep
                else:
                    # Never silently rewrite a direct-vendor model to OpenRouter billing when
                    # switching harness — vendor & billing channel must be chosen explicitly.
                    or_prefix = _OPENROUTER_VENDOR.get(provider)
                    or_hint = f" or explicitly select OpenRouter model '{or_prefix}/{model}'" if or_prefix else ""
                    raise ValueError(
                        f"The claude harness cannot run direct {provider} model '{model}' without changing its billing provider. "
                        f"Use its native harness ('{native_harness}'){or_hint}."
                    )
            elif spec.harness != native_harness:
                # Vendor-specific CLIs only talk to their own provider.
                hint = (
                    f"Use '{native_harness}' or 'claude'."
                    if native_harness and native_harness != "claude" and direct_claude_ep is not None
                    else f"Use '{native_harness}'."
                    if native_harness
                    else "Pick a model supported by that harness."
                )
                raise ValueError(
                    f"The {spec.harness} harness cannot run '{model}' (a {provider} model). {hint}"
                )
            else:
                harness = spec.harness
                endpoint = direct_claude_ep if harness == "claude" else None
        else:
            # Auto-routing (D91): prefer native official CLI when installed;
            # seamlessly fall back to Claude Code direct Anthropic endpoint when
            # the native CLI is missing but Claude Code is available.
            if native_harness is None:
                raise ValueError(
                    f"'{model}' ({provider}) has no native agent harness; "
                    "pick an OpenRouter 'vendor/model' id to run via Claude Code."
                )
            if native_harness != "claude" and direct_claude_ep is not None:
                if self.native_cli_path(native_harness):
                    harness = native_harness
                    endpoint = None
                elif self.claude_cli().path:
                    harness = "claude"
                    endpoint = direct_claude_ep
                else:
                    harness = native_harness
                    endpoint = None

        if endpoint == "anthropic" and (spec.auth or "").lower() == "api":
            endpoint = "anthropic-api"

        # OmniAPI Pass dispatch gateway injection (D92):
        # Preserve local free Claude subscription login when present and auth != "api";
        # otherwise use Pass gateway whenever Pass unlocks dispatch for this harness & provider.
        from pathlib import Path
        from ..config.pass_channel import resolve_pass_dispatch

        has_claude_sub = (
            harness == "claude"
            and endpoint == "anthropic"
            and (spec.auth or "").lower() != "api"
            and (Path.home() / ".claude" / ".credentials.json").exists()
        )
        pass_dispatch = None if has_claude_sub else resolve_pass_dispatch(harness, provider, model, self.settings)

        if harness == "claude":
            cli = self.claude_cli()
            if cli.path is None:
                raise ValueError(f"Cannot run '{model}' on the claude harness: {cli.reason}")
            if pass_dispatch:
                spec.via_pass = True
                spec.pass_base_url = pass_dispatch["base_url"]
                endpoint = "omni_pass"
            elif endpoint and not self._provider_configured(endpoint):
                raise ValueError(f"Provider '{endpoint}' is not configured (needed to run '{model}' on the claude harness).")
        elif harness in NATIVE_HARNESS_META:
            meta = NATIVE_HARNESS_META[harness]
            if pass_dispatch:
                spec.via_pass = True
                spec.pass_base_url = pass_dispatch["base_url"]
            elif not self._provider_configured(meta["provider"]):
                raise ValueError(f"{meta['name']} harness needs PROVIDERS__{meta['env_key']}__API_KEY.")
        spec.resolved_model = model
        spec.provider = provider
        spec.harness = harness
        spec.endpoint = endpoint
        return spec

    def adapter(self, harness: str):
        if harness == "claude":
            from .claude import ClaudeHarness

            return ClaudeHarness(self.settings)
        if harness == "codex":
            from .codex import CodexHarness

            return CodexHarness(self.settings)
        if harness == "gemini":
            from .gemini import GeminiHarness

            return GeminiHarness(self.settings)
        if harness == "qwen":
            from .qwen import QwenHarness

            return QwenHarness(self.settings)
        if harness == "kimi":
            from .kimi import KimiHarness

            return KimiHarness(self.settings)
        if harness == "vibe":
            from .vibe import VibeHarness

            return VibeHarness(self.settings)
        if harness == "grok":
            from .grok import GrokHarness

            return GrokHarness(self.settings)
        if harness == "replay":
            from .replay import ReplayHarness

            return ReplayHarness(self.settings, store=self.store)
        raise ValueError(f"Unknown harness '{harness}'")
