"""1.6-M1 unit tests: model name cleaning, non-interactive (:batch) variant filtering,
and cross-window favorites/recent model preferences in settings.json."""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from omniapi_mcp.catalog.catalog import (
    ModelCatalog,
    clean_model_name,
    humanize_model_id,
    is_non_interactive_variant,
    split_vendor_prefix,
)
from omniapi_mcp.catalog.discovery import DiscoveredModel, DiscoveryResult
from omniapi_mcp.config import user_settings as US
from omniapi_mcp.daemon.app import create_app


@pytest.mark.parametrize(
    "raw_name,model_id,expected",
    [
        ("Anthropic: Claude Fable 5.2", "anthropic/claude-fable-5.2", "Claude Fable 5.2"),
        ("DeepSeek: DeepSeek V4 Pro", "deepseek/deepseek-v4-pro", "DeepSeek V4 Pro"),
        ("Z.ai: GLM 5.4", "z-ai/glm-5.4", "GLM 5.4"),
        ("OpenAI: GPT-6.2 Astra Pro", "openai/gpt-6.2-astra-pro", "GPT-6.2 Astra Pro"),
        ("ScaleDown: Toolcall (free)", "scaledown/toolcall:free", "Toolcall (free)"),
        ("", "claude-fable-5-2", "Claude Fable 5.2"),
        ("claude-fable-5-2", "claude-fable-5-2", "Claude Fable 5.2"),
        ("gpt-6-sol", "gpt-6-sol", "GPT-6 Sol"),
        (None, "qwen/qwen3.6-coder-plus", "Qwen3.6 Coder Plus"),
        (None, "deepseek-v4-pro", "DeepSeek V4 Pro"),
        (None, "glm-6.1", "GLM-6.1"),
        (None, "kimi-k3.1-pro", "Kimi K3.1 Pro"),
        (None, "openai/gpt-5.4-mini", "GPT-5.4 Mini"),
        (None, "scaledown/toolcall:free", "Toolcall (Free)"),
        ("Claude Fable 5.2", "claude-fable-5-2", "Claude Fable 5.2"),
    ],
)
def test_clean_model_name_strips_vendor_prefix_and_humanizes_slugs(raw_name, model_id, expected):
    assert clean_model_name(raw_name, model_id) == expected


def test_split_vendor_prefix_handles_plain_and_prefixed():
    assert split_vendor_prefix("Anthropic: Claude Fable 5.2") == ("Anthropic", "Claude Fable 5.2")
    assert split_vendor_prefix("Claude Fable 5.2") == (None, "Claude Fable 5.2")
    assert split_vendor_prefix("") == (None, "")


def test_humanize_model_id_strips_batch_tag():
    assert humanize_model_id("anthropic/claude-fable-5.2:batch") == "Claude Fable 5.2"
    assert is_non_interactive_variant("anthropic/claude-fable-5.2:batch") is True
    assert is_non_interactive_variant("google/gemini-4-neon:BATCH") is True
    assert is_non_interactive_variant("scaledown/toolcall:free") is False
    assert is_non_interactive_variant("claude-fable-5-2") is False


def test_catalog_merge_filters_batch_variants_and_cleans_openrouter_names(tmp_path, monkeypatch):
    monkeypatch.setenv("OMNIAPI_HOME", str(tmp_path / "home"))
    cat = ModelCatalog()
    res = DiscoveryResult(
        provider="openrouter",
        models=[
            DiscoveredModel(id="anthropic/claude-fable-5.2", display_name="Anthropic: Claude Fable 5.2"),
            DiscoveredModel(id="anthropic/claude-fable-5.2:batch", display_name="Anthropic: Claude Fable 5.2 (batch)"),
            DiscoveredModel(id="deepseek/deepseek-v4-pro", display_name="DeepSeek: DeepSeek V4 Pro"),
            DiscoveredModel(id="qwen/qwen3.6-coder-plus", display_name="qwen/qwen3.6-coder-plus"),
        ],
        fetched_at=time.time(),
    )
    cat._merge("openrouter", res)

    listed_ids = cat.ids(provider="openrouter")
    assert "anthropic/claude-fable-5.2" in listed_ids
    assert "anthropic/claude-fable-5.2:batch" not in listed_ids
    assert "anthropic/claude-fable-5.2:batch" in cat.ids(provider="openrouter", include_snapshots=True)

    fable = cat.get("anthropic/claude-fable-5.2", provider="openrouter")
    assert fable is not None
    assert fable.to_dict()["name"] == "Claude Fable 5.2"
    assert fable.vendor == "anthropic"
    assert fable.vendor_label == "Anthropic"

    ds = cat.get("deepseek/deepseek-v4-pro", provider="openrouter")
    assert ds is not None and ds.to_dict()["name"] == "DeepSeek V4 Pro"

    qwen = cat.get("qwen/qwen3.6-coder-plus", provider="openrouter")
    assert qwen is not None and qwen.to_dict()["name"] == "Qwen3.6 Coder Plus"


def test_user_settings_models_favorites_and_recent_overlay():
    ov, changed = US.apply_patch(
        {},
        {"models": {"favorites": ["claude-fable-5-2", "gpt-6-sol", "CLAUDE-FABLE-5-2"], "recent": ["gemini-3.8-flash"]}},
    )
    assert changed == ["models.favorites", "models.recent"]
    assert ov["models"]["favorites"] == ["claude-fable-5-2", "gpt-6-sol"]
    assert ov["models"]["recent"] == ["gemini-3.8-flash"]

    # Clearing favorites leaves recent intact
    ov2, changed2 = US.apply_patch(ov, {"models": {"favorites": []}})
    assert changed2 == ["models.favorites"]
    assert "favorites" not in ov2["models"]
    assert ov2["models"]["recent"] == ["gemini-3.8-flash"]

    # Null removes entire models section
    ov3, changed3 = US.apply_patch(ov2, {"models": None})
    assert changed3 == ["models.recent"]
    assert "models" not in ov3

    # Unknown subfield raises SettingsError
    with pytest.raises(US.SettingsError):
        US.apply_patch({}, {"models": {"unknown": ["x"]}})


def test_settings_api_persists_favorites_and_recent_without_provider_refresh(tmp_path, monkeypatch):
    from omniapi_mcp import server as srv
    from omniapi_mcp.catalog import catalog
    from omniapi_mcp.config.settings import Settings

    monkeypatch.setenv("OMNIAPI_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("OMNIAPI_DEV", "1")
    monkeypatch.setenv("OMNIAPI_OFFLINE", "1")
    monkeypatch.setattr("omniapi_mcp.layout.env_file", lambda *a, **k: None)
    monkeypatch.setattr(srv.mcp, "_session_manager", None)

    async def _no_discovery(*a, **k):
        return {}

    monkeypatch.setattr(catalog, "refresh", _no_discovery)
    app = create_app(Settings(_env_file=None), host="127.0.0.1", port=7799)
    with TestClient(app, base_url="http://127.0.0.1:7799") as client:
        r0 = client.get("/api/settings")
        assert r0.status_code == 200
        assert r0.json()["models"] == {"favorites": [], "recent": []}

        r1 = client.patch(
            "/api/settings",
            json={"models": {"favorites": ["claude-fable-5-2", "gpt-6-sol"], "recent": ["gemini-3.8-flash"]}},
        )
        assert r1.status_code == 200
        body = r1.json()
        assert body["changed"] == ["models.favorites", "models.recent"]
        assert body["providers_changed"] == []
        assert body["models"] == {"favorites": ["claude-fable-5-2", "gpt-6-sol"], "recent": ["gemini-3.8-flash"]}

        r2 = client.get("/api/settings")
        assert r2.status_code == 200
        assert r2.json()["models"] == {"favorites": ["claude-fable-5-2", "gpt-6-sol"], "recent": ["gemini-3.8-flash"]}


def test_read_overlay_accepts_utf8_bom_file(tmp_path):
    p = tmp_path / "settings.json"
    p.write_text('{"version": 1, "models": {"favorites": ["gpt-6-sol"]}}', encoding="utf-8-sig")
    data = US.read_overlay(p)
    assert data["models"]["favorites"] == ["gpt-6-sol"]
