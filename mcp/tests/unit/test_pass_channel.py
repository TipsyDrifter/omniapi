"""Unit tests for OmniAPI Pass channel (1.5-M4): settings overlay, sandbox verify,
Pass-first routing with BYOK fallback, image generation, and daemon REST API."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from omniapi_mcp.capabilities.text import TextProvider, TextResult
from omniapi_mcp.config import pass_channel as PC
from omniapi_mcp.config import user_settings as US
from omniapi_mcp.config.settings import PassSettings, ProvidersSettings, Settings
from omniapi_mcp.providers.base import ProviderConfig
from omniapi_mcp.tools.image_generation import ImageGenerationTool
from omniapi_mcp.tools.text import TextTool
from omniapi_mcp.storage.manager import ImageStorageManager
from omniapi_mcp.utils.cache import CacheManager


class _FakeByokTextProvider(TextProvider):
    PROVIDER_KEY = "deepseek"
    SUPPORTED_MODELS = {"deepseek-flash"}
    DEFAULT_MODEL = "deepseek-flash"

    def __init__(self):
        super().__init__(ProviderConfig(api_key="fake-byok", enabled=True))
        self.calls: list[str] = []

    async def complete(self, model: str, messages, **kwargs) -> TextResult:
        self.calls.append(model)
        return TextResult(
            text=f"byok-reply:{model}",
            model=model,
            finish_reason="stop",
            usage={"prompt_tokens": 5, "completion_tokens": 5, "total_tokens": 10},
            cost_usd=0.0005,
            metadata={"provider": "deepseek"},
        )

    async def stream(self, model: str, messages, **kwargs):
        self.calls.append(model)
        yield {"type": "text", "delta": f"byok-stream:{model}"}
        yield {
            "type": "done",
            "result": TextResult(
                text=f"byok-stream:{model}",
                model=model,
                finish_reason="stop",
                usage={"prompt_tokens": 5, "completion_tokens": 5, "total_tokens": 10},
                cost_usd=0.0005,
                metadata={"provider": "deepseek"},
            ),
        }


@pytest.fixture()
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("OMNIAPI_HOME", str(tmp_path))
    monkeypatch.setenv("OMNIAPI_OFFLINE", "1")
    monkeypatch.setenv("OMNIAPI_DEV", "1")
    # Clear any env-injected keys so tests start cleanly
    for k in list(__import__("os").environ):
        if k.startswith(("PROVIDERS__", "OMNI_PASS__")):
            monkeypatch.delenv(k, raising=False)
    return tmp_path


def test_code_hygiene_and_masking():
    assert PC.code_problem("") is not None
    assert PC.code_problem("ab") is not None
    assert PC.code_problem("OMNI BETA 1234") is not None
    assert PC.code_problem("OMNI-BETA-7F3A") is None
    masked = PC.mask_code("OMNI-BETA-7F3A")
    assert masked == {"set": True, "last4": "7F3A", "prefix": "OMNI"}


@pytest.mark.asyncio
async def test_offline_sandbox_verify_and_spend(isolated_home: Path):
    bad = await PC.verify_pass("OMNI-BAD-9999")
    assert bad["ok"] is False
    assert bad["status"] == "invalid"

    zero = await PC.verify_pass("OMNI-ZERO-0000")
    assert zero["ok"] is True
    assert zero["status"] == "exhausted"
    assert zero["remaining_usd"] == 0.0

    ok = await PC.verify_pass("OMNI-BETA-7F3A")
    assert ok["ok"] is True
    assert ok["status"] == "active"
    assert ok["remaining_usd"] == 2.0
    assert ok["modalities"] == ["text", "image"]

    vid = await PC.verify_pass("OMNI-VIDEO-9999")
    assert vid["ok"] is True
    assert "video" in vid["modalities"]

    after = PC.record_sandbox_spend("OMNI-BETA-7F3A", PC.DEFAULT_PASS_BASE_URL, 0.25)
    assert after["spent_usd"] == pytest.approx(0.25)
    assert after["remaining_usd"] == pytest.approx(1.75)


def test_user_settings_pass_overlay_and_masking(isolated_home: Path):
    overlay, changed = US.apply_patch({}, {"pass": {"code": "OMNI-BETA-7F3A", "enabled": True}})
    assert "pass.code" in changed
    eff, env_only = US.build_settings(overlay, env_file=None)
    assert eff.omni_pass.code == "OMNI-BETA-7F3A"
    assert eff.omni_pass.enabled is True

    desc = US.describe(eff, env_only, overlay)
    # Full code must never leak in API describe output
    assert "OMNI-BETA-7F3A" not in str(desc)
    assert desc["pass"]["configured"] is True
    assert desc["pass"]["active"] is True
    assert desc["pass"]["code"]["last4"] == "7F3A"
    assert desc["pass"]["usable"]["text"] is True
    assert desc["pass"]["usable"]["image"] is True
    assert desc["pass"]["usable"]["video"] is False


@pytest.mark.asyncio
async def test_text_tool_pass_first_and_byok_fallback(isolated_home: Path, monkeypatch: pytest.MonkeyPatch):
    # 1) Pure Pass (zero BYOK keys) in offline sandbox succeeds and deducts balance
    s = Settings(_env_file=None, omni_pass=PassSettings(code="OMNI-BETA-7F3A", enabled=True))
    tool = TextTool(s)
    res = await tool.complete(prompt="你好世界")
    assert res["provider"] == "omni_pass"
    assert res["via_pass"] is True
    assert "你好世界" in res["text"]
    assert res["cost_usd"] == pytest.approx(0.0020)
    await tool.close()

    # 2) Pass exhausted + BYOK configured -> seamless fallback to BYOK
    monkeypatch.setenv("OMNIAPI_OFFLINE", "0")
    s2 = Settings(_env_file=None, omni_pass=PassSettings(code="OMNI-LOW-1111", enabled=True))
    tool2 = TextTool(s2)
    byok = _FakeByokTextProvider()
    tool2._providers.append(byok)
    tool2._by_key["deepseek"] = byok

    # Force pass provider to raise PassExhaustedError (simulating HTTP 402 from Worker)
    assert tool2._pass_provider is not None
    tool2._pass_provider.complete = AsyncMock(side_effect=PC.PassExhaustedError())

    fb_res = await tool2.complete(prompt="測自動接軌", model="cheap")
    assert fb_res["provider"] == "deepseek"
    assert fb_res["pass_fallback"] is True
    assert fb_res["text"] == "byok-reply:deepseek-flash"
    assert byok.calls == ["deepseek-flash"]

    # Stream fallback too
    async def _fail_stream(*args, **kwargs):
        raise PC.PassExhaustedError()
        yield  # pragma: no cover

    tool2._pass_provider.stream = _fail_stream
    pieces = [p async for p in tool2.stream([{"role": "user", "content": "hi"}], model="cheap")]
    done = [p for p in pieces if p["type"] == "done"][0]
    assert done["provider"] == "deepseek"
    assert done["pass_fallback"] is True
    await tool2.close()


@pytest.mark.asyncio
async def test_image_tool_pass_only_offline(isolated_home: Path):
    s = Settings(_env_file=None, omni_pass=PassSettings(code="OMNI-BETA-7F3A", enabled=True))
    s.storage.base_path = str(isolated_home / "storage")
    storage = ImageStorageManager(s.storage)
    cache = CacheManager(s.cache)
    img_tool = ImageGenerationTool(storage_manager=storage, cache_manager=cache, settings=s)

    out = await img_tool.generate(prompt="一隻在窗邊打盹的橘貓")
    assert out["metadata"]["provider"] == "omni_pass"
    assert out["metadata"]["cost_estimate"] == pytest.approx(0.04)
    state = PC.load_cached_state("OMNI-BETA-7F3A", PC.DEFAULT_PASS_BASE_URL)
    assert state is not None
    assert state["spent_usd"] == pytest.approx(0.04)
    await storage.close()
    await cache.close()
    if img_tool._pass_provider:
        await img_tool._pass_provider.close()


def test_pass_rest_api_lifecycle(isolated_home: Path, monkeypatch):
    from omniapi_mcp import server as srv
    from omniapi_mcp.daemon.app import create_app

    monkeypatch.setattr(srv.mcp, "_session_manager", None)
    s = Settings(_env_file=None)
    s.storage.base_path = str(isolated_home / "storage")
    app = create_app(s, host="127.0.0.1", port=17991)
    with TestClient(app, base_url="http://127.0.0.1:17991") as client:
        # Non-loopback host is refused by daemon/guard.py
        assert client.post("/api/pass/verify", json={"code": "OMNI-BETA-7F3A"}, headers={"Host": "evil.example"}).status_code == 403
        # Initially unconfigured
        s0 = client.get("/api/settings").json()
        assert s0["pass"]["configured"] is False
        assert s0["pass"]["active"] is False

        # Verify invalid code
        v_bad = client.post("/api/pass/verify", json={"code": "OMNI-BAD-9999"}).json()
        assert v_bad["ok"] is False

        # Activate valid sandbox code
        act = client.post("/api/pass/activate", json={"code": "OMNI-BETA-7F3A"})
        assert act.status_code == 200
        body = act.json()
        assert body["ok"] is True
        assert body["pass"]["active"] is True
        assert body["pass"]["state"]["remaining_usd"] == 2.0

        # Models & generate options now expose Pass models without any BYOK key
        models = client.get("/api/models").json()
        assert models["pass"]["active"] is True
        assert any(m.get("via_pass") for m in models["models"]["text"])

        opts = client.get("/api/generate/options").json()
        assert any(m["available"] and m.get("via_pass") for m in opts["kinds"]["image"]["models"])

        # Pause pass -> active becomes False
        paused = client.patch("/api/pass", json={"enabled": False})
        assert paused.status_code == 200
        assert paused.json()["pass"]["ui_status"] == "paused"
        assert paused.json()["pass"]["active"] is False

        # Resume & refresh
        resumed = client.patch("/api/pass", json={"enabled": True})
        assert resumed.status_code == 200
        assert resumed.json()["pass"]["active"] is True

        ref = client.post("/api/pass/refresh")
        assert ref.status_code == 200
        assert ref.json()["ok"] is True

        # Delete pass -> unconfigured again
        deleted = client.delete("/api/pass")
        assert deleted.status_code == 200
        assert deleted.json()["pass"]["configured"] is False
        assert deleted.json()["pass"]["active"] is False


@pytest.mark.asyncio
async def test_pass_synthetic_image_params_contract(tmp_path, monkeypatch):
    """Ensure synthetic Pass image model includes all OrImageParams fields required by GUI ImageForm."""
    monkeypatch.setenv("OMNIAPI_HOME", str(tmp_path))
    monkeypatch.setenv("OMNIAPI_OFFLINE", "1")
    monkeypatch.setenv("OMNIAPI_DEV", "1")
    s = Settings()
    s.omni_pass.code = "OMNI-BETA-IMG1"
    s.omni_pass.enabled = True
    await PC.verify_pass("OMNI-BETA-IMG1")
    synth = PC.pass_synthetic_models(s)
    assert synth["image"], "expected synthetic image model when Pass is active"
    ip = synth["image"][0]["image_params"]
    for key in ("resolutions", "qualities", "aspect_ratios", "output_formats", "backgrounds", "seed", "max_n", "min_references", "max_references"):
        assert key in ip, f"missing required OrImageParams field: {key}"
    assert isinstance(ip["resolutions"], list)
    assert isinstance(ip["qualities"], list)
    assert isinstance(ip["aspect_ratios"], list)
    assert isinstance(ip["output_formats"], list)


def test_pass_legacy_placeholder_base_url_migrates_to_default():
    from omniapi_mcp.config.settings import DEFAULT_PASS_BASE_URL, PassSettings

    assert DEFAULT_PASS_BASE_URL == "https://omniapi-pass.tipsydrifter.workers.dev/v1"
    migrated = PassSettings(base_url="https://pass.omniapi.example/v1/")
    assert migrated.base_url == DEFAULT_PASS_BASE_URL
    custom = PassSettings(base_url="https://my-custom-pass.example.org/v1/")
    assert custom.base_url == "https://my-custom-pass.example.org/v1"
