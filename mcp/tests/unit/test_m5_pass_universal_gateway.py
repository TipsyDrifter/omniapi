"""Unit tests for 1.6-M5: OmniAPI Pass universal gateway (Manifest v2, all 6
modalities + Harness dispatch injection, Pass-only direct-vendor model resolution,
and strict no-silent-OpenRouter-rewrite harness boundary)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from omniapi_mcp.capabilities.music import MusicProvider, MusicResult
from omniapi_mcp.capabilities.speech import SpeechProvider, SpeechResult
from omniapi_mcp.capabilities.transcription import TranscriptionProvider, TranscriptionResult
from omniapi_mcp.config import pass_channel as PC
from omniapi_mcp.config.settings import PassSettings, Settings
from omniapi_mcp.harness.claude import ClaudeCli, ClaudeHarness
from omniapi_mcp.harness.codex import CodexHarness
from omniapi_mcp.harness.events import RunSpec
from omniapi_mcp.harness.gemini import GeminiHarness
from omniapi_mcp.harness.grok import GrokHarness
from omniapi_mcp.harness.kimi import KimiHarness
from omniapi_mcp.harness.qwen import QwenHarness
from omniapi_mcp.harness.registry import HarnessRegistry
from omniapi_mcp.harness.vibe import VibeHarness
from omniapi_mcp.providers.base import ProviderConfig
from omniapi_mcp.tools.music_generation import MusicGenerationTool
from omniapi_mcp.tools.speech import SpeechTool
from omniapi_mcp.tools.text import TextTool
from omniapi_mcp.tools.transcription import TranscriptionTool


@pytest.fixture()
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("OMNIAPI_HOME", str(tmp_path))
    monkeypatch.setenv("OMNIAPI_OFFLINE", "1")
    monkeypatch.setenv("OMNIAPI_DEV", "1")
    for k in list(__import__("os").environ):
        if k.startswith(("PROVIDERS__", "OMNI_PASS__")):
            monkeypatch.delenv(k, raising=False)
    return tmp_path


class _FakeByokSpeech(SpeechProvider):
    DEFAULT_MODEL = "tts-1"

    def __init__(self):
        super().__init__(ProviderConfig(api_key="byok-oa", enabled=True))
        self.name = "openai"

    def get_supported_models(self) -> set[str]:
        return {"tts-1", "gpt-4o-mini-tts"}

    async def synthesize(self, text: str, *, voice=None, model=None, output_format="mp3", **kwargs) -> SpeechResult:
        return SpeechResult(audio_data=b"BYOK-AUDIO", output_format="mp3", metadata={"provider": "openai", "model": model or "tts-1"})


class _FakeByokTranscription(TranscriptionProvider):
    DEFAULT_MODEL = "gpt-transcribe"

    def __init__(self):
        super().__init__(ProviderConfig(api_key="byok-oa", enabled=True))
        self.name = "openai"

    def get_supported_models(self) -> set[str]:
        return {"gpt-transcribe", "whisper-1"}

    async def transcribe(self, model: str, audio_bytes: bytes, filename: str = "audio.mp3", **kwargs) -> TranscriptionResult:
        return TranscriptionResult(text=f"byok-stt:{model}", metadata={"provider": "openai", "model": model})


class _FakeByokMusic(MusicProvider):
    DEFAULT_MODEL = "music_v1"

    def __init__(self):
        super().__init__(ProviderConfig(api_key="byok-el", enabled=True))
        self.name = "elevenlabs"

    def get_supported_models(self) -> set[str]:
        return {"music_v1"}

    async def generate(self, prompt: str, *, model=None, instrumental=False, output_format="mp3", **kwargs) -> MusicResult:
        return MusicResult(audio_data=b"BYOK-MUSIC", output_format="mp3", metadata={"provider": "elevenlabs", "model": model or "music_v1", "operation": "generate"})


@pytest.mark.asyncio
async def test_manifest_v2_sandbox_codes_and_direct_vendor_resolution(isolated_home: Path):
    # Pro code unlocks all 6 modalities + dispatch + wildcard direct providers
    pro = await PC.verify_pass("OMNI-PRO-9999")
    assert pro["ok"] is True
    assert pro["manifest_version"] == 2
    assert pro["providers"] == ["*"]
    assert set(pro["modalities"]) == set(PC.PASS_MODALITIES)

    s_pro = Settings(_env_file=None, omni_pass=PassSettings(code="OMNI-PRO-9999", enabled=True))
    # Direct vendor model resolves directly without forcing OpenRouter id rewrite
    route = PC.resolve_pass_text_route("claude-sonnet-4-6", s_pro)
    assert route is not None
    assert route == ("claude-sonnet-4-6", "anthropic")

    # Even a basic trial code (providers=["openrouter"]) bridges direct vendor selection cleanly
    # instead of failing with "missing vendor key"
    s_trial = Settings(_env_file=None, omni_pass=PassSettings(code="OMNI-BETA-7F3A", enabled=True))
    trial_route = PC.resolve_pass_text_route("deepseek-chat", s_trial)
    assert trial_route is not None
    assert trial_route[1] == "openrouter"
    assert "/" in trial_route[0]

    # TextTool routes direct vendor model through Pass when zero BYOK keys exist
    tool = TextTool(s_pro)
    res = await tool.complete(prompt="直連測試", model="claude-sonnet-4-6")
    assert res["via_pass"] is True
    assert res["provider"] == "omni_pass"
    assert res["model"] == "claude-sonnet-4-6"
    await tool.close()


@pytest.mark.asyncio
async def test_pass_speech_transcription_music_and_402_byok_fallback(isolated_home: Path, monkeypatch: pytest.MonkeyPatch):
    # 1) Offline sandbox with OMNI-AUDIO unlocks speech, transcription, music without any BYOK keys
    s = Settings(_env_file=None, omni_pass=PassSettings(code="OMNI-AUDIO-1234", enabled=True))
    s.storage.base_path = str(isolated_home / "storage")

    sp = SpeechTool(s)
    assert "gpt-4o-mini-tts" in sp.available_models()
    sp_out = await sp.synthesize("你好世界")
    assert sp_out["provider"] == "omni_pass"
    assert sp_out["via_pass"] is True
    assert Path(sp_out["audio_path"]).is_file()

    tr = TranscriptionTool(s)
    assert "gpt-transcribe" in tr.available_models()
    tr_out = await tr.transcribe(audio_path=sp_out["audio_path"])
    assert tr_out["provider"] == "omni_pass"
    assert tr_out["via_pass"] is True
    assert "離線沙盒轉錄" in tr_out["text"]

    mu = MusicGenerationTool(s)
    assert "music_v1" in mu.available_models()
    mu_out = await mu.generate("午後爵士鋼琴")
    assert mu_out["provider"] == "omni_pass"
    assert mu_out["via_pass"] is True
    assert Path(mu_out["audio_path"]).is_file()

    # 2) HTTP 402 PassExhaustedError falls back seamlessly to personal BYOK for all 3 modalities
    monkeypatch.setenv("OMNIAPI_OFFLINE", "0")
    byok_sp = _FakeByokSpeech()
    sp._register(byok_sp)
    assert sp._pass_provider is not None
    sp._pass_provider.synthesize = AsyncMock(side_effect=PC.PassExhaustedError())
    sp_fb = await sp.synthesize("接軌測試", model="gpt-4o-mini-tts")
    assert sp_fb["provider"] == "openai"
    assert sp_fb["pass_fallback"] is True

    tr._provider = _FakeByokTranscription()
    assert tr._pass_provider is not None
    tr._pass_provider.transcribe = AsyncMock(side_effect=PC.PassExhaustedError())
    tr_fb = await tr.transcribe(audio_path=sp_out["audio_path"], model="gpt-transcribe")
    assert tr_fb["provider"] == "openai"
    assert tr_fb["pass_fallback"] is True

    byok_mu = _FakeByokMusic()
    mu._register(byok_mu)
    assert mu._pass_provider is not None
    mu._pass_provider.generate = AsyncMock(side_effect=PC.PassExhaustedError())
    mu_fb = await mu.generate("接軌配樂", model="music_v1")
    assert mu_fb["provider"] == "elevenlabs"
    assert mu_fb["pass_fallback"] is True

    await sp.close()
    await tr.close()
    await mu.close()


def test_harness_pass_dispatch_injection_all_seven_clis(isolated_home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("OMNIAPI_OFFLINE", "0")
    s = Settings(_env_file=None, omni_pass=PassSettings(code="OMNI-PRO-9999", base_url="https://pass.example/v1", enabled=True))
    # Pre-seed Pro state in cache so resolve_pass_dispatch sees dispatch + providers=["*"]
    PC.save_cached_state(
        "OMNI-PRO-9999",
        "https://pass.example/v1",
        {
            "ok": True,
            "status": "active",
            "budget_usd": 10.0,
            "spent_usd": 0.0,
            "remaining_usd": 10.0,
            "modalities": list(PC.PASS_MODALITIES),
            "providers": ["*"],
            "dispatch_harnesses": list(PC.PASS_DISPATCH_HARNESSES),
        },
    )

    reg = HarnessRegistry(s)
    # Stub CLI presence & prevent touching real ~/.claude/.credentials.json
    monkeypatch.setattr(reg, "claude_cli", lambda: ClaudeCli("/usr/bin/claude", "path"))
    monkeypatch.setattr(reg, "native_cli_path", lambda h: f"/usr/bin/{h}")
    monkeypatch.setattr(Path, "exists", lambda self: False if ".credentials.json" in str(self) else Path.is_file(self) or Path.is_dir(self))

    # 1) Registry resolves every harness with zero personal BYOK keys when Pass unlocks dispatch
    avail = reg.all_availability()
    for h in ("claude", "codex", "gemini", "qwen", "kimi", "vibe", "grok"):
        assert avail[h]["available"] is True, f"{h} should be available via Pass"
        assert avail[h]["via_pass"] is True

    # 2) Strict boundary: switching direct OpenAI/xAI model to claude harness must NOT silently rewrite to OpenRouter
    with pytest.raises(ValueError, match="without changing its billing provider"):
        reg.resolve(RunSpec(prompt="hi", model="gpt-5.2", harness="claude"))

    # 3) Claude Code Pass injection
    sp_claude = reg.resolve(RunSpec(prompt="hi", model="claude-sonnet-4-6"))
    assert sp_claude.via_pass is True
    assert sp_claude.endpoint == "omni_pass"
    assert sp_claude.pass_base_url == "https://pass.example/v1/anthropic"
    monkeypatch.setattr("omniapi_mcp.harness.claude.find_claude_cli", lambda _s: ClaudeCli("/usr/bin/claude", "path"))
    opts = ClaudeHarness(s).build_options(sp_claude)
    assert opts.env["ANTHROPIC_BASE_URL"] == "https://pass.example/v1/anthropic"
    assert opts.env["ANTHROPIC_AUTH_TOKEN"] == "OMNI-PRO-9999"
    assert opts.env["ANTHROPIC_API_KEY"] == ""

    # 4) Codex CLI Pass injection
    sp_codex = reg.resolve(RunSpec(prompt="hi", model="gpt-5.2"))
    assert sp_codex.via_pass is True
    assert sp_codex.harness == "codex"
    monkeypatch.setattr("omniapi_mcp.harness.codex.which_cli", lambda _n: "/usr/bin/codex")
    _, env_codex = CodexHarness(s).build_command(sp_codex)
    assert env_codex["OPENAI_API_KEY"] == "OMNI-PRO-9999"
    assert env_codex["OPENAI_BASE_URL"] == "https://pass.example/v1"
    assert "omni_pass" in env_codex["CODEX_HOME"]

    # 5) Gemini CLI Pass injection
    sp_gem = reg.resolve(RunSpec(prompt="hi", model="gemini-2.5-flash"))
    assert sp_gem.via_pass is True
    assert sp_gem.harness == "gemini"
    monkeypatch.setattr("omniapi_mcp.harness.gemini.which_cli", lambda _n: "/usr/bin/gemini")
    _, env_gem, _ = GeminiHarness(s).build_command(sp_gem)
    assert env_gem["GEMINI_API_KEY"] == "OMNI-PRO-9999"
    assert env_gem["GOOGLE_GEMINI_BASE_URL"] == "https://pass.example/v1/gemini"

    # 6) Qwen / Kimi / Vibe / Grok Pass injection
    sp_qwen = reg.resolve(RunSpec(prompt="hi", model="qwen3.5-plus"))
    assert sp_qwen.via_pass is True and sp_qwen.harness == "qwen"
    monkeypatch.setattr("omniapi_mcp.harness.qwen.find_qwen_cli", lambda: "/usr/bin/qwen")
    _, env_qwen = QwenHarness(s).build_command(sp_qwen)
    assert env_qwen["OPENAI_API_KEY"] == "OMNI-PRO-9999"
    assert env_qwen["OPENAI_BASE_URL"] == "https://pass.example/v1"

    sp_kimi = reg.resolve(RunSpec(prompt="hi", model="kimi-k2.5"))
    assert sp_kimi.via_pass is True and sp_kimi.harness == "kimi"
    monkeypatch.setattr("omniapi_mcp.harness.kimi.find_kimi_cli", lambda: "/usr/bin/kimi")
    _, env_kimi = KimiHarness(s).build_command(sp_kimi)
    assert env_kimi["KIMI_MODEL_API_KEY"] == "OMNI-PRO-9999"
    assert env_kimi["KIMI_MODEL_BASE_URL"] == "https://pass.example/v1"

    sp_vibe = reg.resolve(RunSpec(prompt="hi", model="mistral-large-4-0"))
    assert sp_vibe.via_pass is True and sp_vibe.harness == "vibe"
    monkeypatch.setattr("omniapi_mcp.harness.vibe.find_vibe_cli", lambda: "/usr/bin/vibe")
    _, env_vibe, _ = VibeHarness(s).build_command(sp_vibe, prompt_file=str(tmp_path / "p.txt"))
    assert env_vibe["MISTRAL_API_KEY"] == "OMNI-PRO-9999"
    assert "https://pass.example/v1" in (Path(env_vibe["VIBE_HOME"]) / "config.toml").read_text(encoding="utf-8")

    sp_grok = reg.resolve(RunSpec(prompt="hi", model="grok-4.7"))
    assert sp_grok.via_pass is True and sp_grok.harness == "grok"
    monkeypatch.setattr("omniapi_mcp.harness.grok.find_grok_cli", lambda: "/usr/bin/grok")
    _, env_grok, _ = GrokHarness(s).build_command(sp_grok, prompt_file=str(tmp_path / "p.txt"))
    assert env_grok["XAI_API_KEY"] == "OMNI-PRO-9999"
    assert env_grok["GROK_CLI_CHAT_PROXY_BASE_URL"] == "https://pass.example/v1"


def test_pass_only_api_models_lights_up_direct_vendor_models(isolated_home: Path, monkeypatch: pytest.MonkeyPatch):
    """Regression test for the M5 Pass-only bug: with ZERO personal BYOK keys and an active Pass,
    `/api/models` must mark covered direct-vendor models as `via_pass=True` across modalities."""
    from omniapi_mcp import server as srv
    from omniapi_mcp.daemon.app import create_app

    monkeypatch.setattr(srv.mcp, "_session_manager", None)
    s = Settings(_env_file=None)
    s.storage.base_path = str(isolated_home / "storage")
    app = create_app(s, host="127.0.0.1", port=17992)
    with TestClient(app, base_url="http://127.0.0.1:17992") as client:
        act = client.post("/api/pass/activate", json={"code": "OMNI-PRO-9999"})
        assert act.status_code == 200
        body = act.json()
        assert body["pass"]["usable"]["speech"] is True
        assert body["pass"]["usable"]["transcription"] is True
        assert body["pass"]["usable"]["music"] is True
        assert body["pass"]["usable"]["dispatch"] is True

        models = client.get("/api/models").json()
        text_models = models["models"]["text"]
        # Direct vendor models (Anthropic, OpenAI, Google, DeepSeek, Qwen, etc.) must have via_pass=True
        direct_via_pass = [m for m in text_models if m.get("provider") != "openrouter" and m.get("via_pass")]
        assert len(direct_via_pass) >= 5
        assert any(m.get("via_pass") for m in models["models"]["speech"])
        assert any(m.get("via_pass") for m in models["models"]["transcription"])
        assert any(m.get("via_pass") for m in models["models"]["music"])
