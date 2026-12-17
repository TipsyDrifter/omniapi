"""1.5-M3.5 unit tests: 6 new direct providers (13 slots total), API dialect
adapters, harness routing + effort pipeline, models.dev 10-vendor mapping,
canonical_id / efforts normalization, 2026-12-05 deprecations, and AA v5.0.2
multi-dimensional leaderboards with Pareto frontier calculation."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace as NS

import httpx
import pytest

from omniapi_mcp.bus import EventBus
from omniapi_mcp.capabilities.text import (
    AnthropicTextProvider,
    MiniMaxTextProvider,
    MistralTextProvider,
    MoonshotTextProvider,
    QwenTextProvider,
    XAITextProvider,
    ZaiTextProvider,
)
from omniapi_mcp.catalog import models_dev
from omniapi_mcp.catalog.catalog import ModelCatalog, canonical_model_id
from omniapi_mcp.catalog.popularity import Popularity, compute_pareto_flags, popularity, validate as validate_popularity
from omniapi_mcp.config import user_settings as US
from omniapi_mcp.config.settings import Settings
from omniapi_mcp.harness import claude as hc
from omniapi_mcp.harness.codex import CodexHarness
from omniapi_mcp.harness.events import RunEvent, RunSpec
from omniapi_mcp.harness.registry import HarnessRegistry
from omniapi_mcp.providers.base import ProviderConfig
from omniapi_mcp.runs.manager import RunManager
from omniapi_mcp.store.db import Store
from omniapi_mcp.tools.text import TextTool

CFG = ProviderConfig(api_key="test-key-0123456789abcdef", enabled=True)
KEY = "test-m35-key-0123456789abcdef"


def _settings(**enabled):
    provs = {
        n: NS(
            enabled=enabled.get(n, False),
            api_key="k-" + n if enabled.get(n) else "",
            base_url=None,
            organization=None,
            timeout=30.0,
            max_retries=0,
        )
        for n in (
            "openai", "gemini", "deepseek", "xai", "minimax", "moonshot",
            "zai", "qwen", "mistral", "anthropic", "openrouter", "elevenlabs", "kie",
        )
    }
    return NS(
        providers=NS(**provs),
        search=NS(tavily_api_key="", enabled=False),
        harness=NS(claude_cli=""),
    )


# ---------------------------------------------------------------- settings & test_key (13 slots)
def test_all_13_provider_slots_exist_and_auto_enable():
    assert len(US.PROVIDERS) == 13
    assert {"xai", "minimax", "moonshot", "zai", "qwen", "mistral"} <= set(US.PROVIDERS)
    eff, _ = US.build_settings({
        "providers": {
            "xai": {"api_key": KEY},
            "minimax": {"api_key": KEY},
            "moonshot": {"api_key": KEY},
            "zai": {"api_key": KEY},
            "qwen": {"api_key": KEY},
            "mistral": {"api_key": KEY},
        }
    })
    for slot in ("xai", "minimax", "moonshot", "zai", "qwen", "mistral"):
        assert slot in eff.providers.enabled_providers
        assert getattr(eff.providers, slot).enabled is True


@pytest.mark.parametrize(
    "slot,expected_url",
    [
        ("xai", "https://api.x.ai/v1/models"),
        ("minimax", "https://api.minimax.io/v1/models"),
        ("moonshot", "https://api.moonshot.ai/v1/models"),
        ("zai", "https://api.z.ai/api/paas/v4/models"),
        ("qwen", "https://dashscope-intl.aliyuncs.com/compatible-mode/v1/models"),
        ("mistral", "https://api.mistral.ai/v1/models"),
    ],
)
def test_new_six_providers_test_key_uses_free_models_endpoint(monkeypatch, slot, expected_url):
    monkeypatch.delenv("OMNIAPI_OFFLINE", raising=False)
    seen = []

    async def fake_send(self, request, *a, **k):
        seen.append(str(request.url))
        return httpx.Response(200, json={"data": [{"id": "m1"}]}, request=request)

    monkeypatch.setattr(httpx.AsyncClient, "send", fake_send)
    res = asyncio.run(US.test_key(slot, KEY, Settings(_env_file=None)))
    assert res["ok"] is True and res["models"] == 1
    assert seen == [expected_url]


# ---------------------------------------------------------------- text provider dialects & routing
def test_text_tool_routes_all_six_new_providers(monkeypatch):
    monkeypatch.delenv("OMNIAPI_OFFLINE", raising=False)
    s = _settings(xai=True, minimax=True, moonshot=True, zai=True, qwen=True, mistral=True)
    tool = TextTool(s)
    for model, expected in (
        ("grok-4.7", "xai"),
        ("MiniMax-M4", "minimax"),
        ("kimi-k3.1-pro", "moonshot"),
        ("glm-5.4", "zai"),
        ("qwen4-max", "qwen"),
        ("mistral-large-4-0", "mistral"),
    ):
        resolved, prov = tool.route(model)
        assert resolved == model and prov.PROVIDER_KEY == expected


def test_xai_dialect_effort_and_params():
    p = XAITextProvider(CFG)
    req = p._build_request("grok-4.7", [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}],
                           {"reasoning_effort": "max", "max_completion_tokens": 200, "temperature": 0.4})
    assert req["messages"][0]["role"] == "system"
    assert req["max_completion_tokens"] == 200 and "max_tokens" not in req
    assert req["reasoning_effort"] == "xhigh" and req["temperature"] == 0.4

    req45 = p._build_request("grok-4.5", [{"role": "user", "content": "u"}], {"reasoning_effort": "xhigh"})
    assert req45["reasoning_effort"] == "high"
    req45_max = p._build_request("grok-4.5", [{"role": "user", "content": "u"}], {"reasoning_effort": "max"})
    assert req45_max["reasoning_effort"] == "high"


def test_minimax_dialect_drops_none_effort():
    p = MiniMaxTextProvider(CFG)
    req_none = p._build_request("MiniMax-M4", [{"role": "user", "content": "u"}],
                                {"reasoning_effort": "none", "max_completion_tokens": 500})
    assert "reasoning_effort" not in req_none and req_none["max_completion_tokens"] == 500
    req_max = p._build_request("MiniMax-M4", [{"role": "user", "content": "u"}], {"reasoning_effort": "max"})
    assert req_max["reasoning_effort"] == "max"


def test_moonshot_dialect_drops_sampling_and_maps_effort():
    p = MoonshotTextProvider(CFG)
    req = p._build_request(
        "kimi-k3.1-pro",
        [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}],
        {"temperature": 0.5, "top_p": 0.8, "max_completion_tokens": 300, "reasoning_effort": "medium"},
    )
    assert req["messages"][0]["role"] == "system"
    assert "temperature" not in req and "top_p" not in req
    assert req["max_completion_tokens"] == 300 and "max_tokens" not in req
    assert req["reasoning_effort"] == "high"
    req_none = p._build_request("kimi-k3.1-pro", [{"role": "user", "content": "u"}], {"reasoning_effort": "none"})
    assert "reasoning_effort" not in req_none


def test_zai_dialect_thinking_and_effort():
    p = ZaiTextProvider(CFG)
    req = p._build_request(
        "glm-5.4",
        [{"role": "user", "content": "u"}],
        {"thinking": {"type": "disabled"}, "reasoning_effort": "xhigh", "max_completion_tokens": 400},
    )
    assert "extra_body" not in req  # thinking=disabled dropped on glm-5.4
    assert req["reasoning_effort"] == "high"
    assert req["max_tokens"] == 400 and "max_completion_tokens" not in req
    req_none = p._build_request("glm-5.3", [{"role": "user", "content": "u"}], {"reasoning_effort": "none"})
    assert "reasoning_effort" not in req_none


def test_qwen_dialect_enable_thinking_and_effort():
    p = QwenTextProvider(CFG)
    req_off = p._build_request("qwen4-max", [{"role": "user", "content": "u"}],
                               {"reasoning_effort": "none", "max_completion_tokens": 100})
    assert "reasoning_effort" not in req_off
    assert req_off["extra_body"]["enable_thinking"] is False
    assert req_off["max_tokens"] == 100

    req_on = p._build_request("qwen4-max", [{"role": "user", "content": "u"}], {"reasoning_effort": "max"})
    assert req_on["reasoning_effort"] == "high"
    assert req_on["extra_body"]["enable_thinking"] is True


def test_mistral_dialect_clamps_effort():
    p = MistralTextProvider(CFG)
    req = p._build_request("mistral-large-4-0", [{"role": "user", "content": "u"}],
                           {"reasoning_effort": "xhigh", "max_completion_tokens": 250})
    assert req["reasoning_effort"] == "high" and req["max_tokens"] == 250
    req_none = p._build_request("mistral-large-4-0", [{"role": "user", "content": "u"}], {"reasoning_effort": "none"})
    assert req_none["reasoning_effort"] == "none"


def test_anthropic_new_5_2_and_haiku_5_5_dialect():
    p = AnthropicTextProvider(CFG)
    for model in ("claude-fable-5-2", "claude-mythos-5-2", "claude-haiku-5-5"):
        req = p._build_request(
            model,
            [{"role": "user", "content": "go"}],
            {
                "temperature": 0.4,
                "top_p": 0.9,
                "reasoning_effort": "xhigh",
                "tools": [{"type": "function", "function": {"name": "f", "parameters": {"type": "object"}}}],
                "tool_choice": "required",
            },
        )
        assert "temperature" not in req and "top_p" not in req
        assert req["thinking"] == {"type": "adaptive"}
        assert req["extra_body"]["output_config"]["effort"] == "xhigh"
        assert req["tool_choice"] == {"type": "auto"}


# ---------------------------------------------------------------- harness routing & effort
def test_harness_routing_for_six_new_providers(monkeypatch, tmp_path):
    monkeypatch.delenv("OMNIAPI_OFFLINE", raising=False)
    monkeypatch.setattr(hc, "find_claude_cli", lambda settings=None, **kw: hc.ClaudeCli("claude.exe", "path"))
    monkeypatch.setenv("OMNIAPI_HOME", str(tmp_path / "home"))

    r = HarnessRegistry(_settings(minimax=True, moonshot=True, zai=True, openrouter=True))
    for model, ep in (("MiniMax-M4", "minimax"), ("kimi-k3.1-pro", "moonshot"), ("glm-5.4", "zai")):
        spec = r.resolve(RunSpec(prompt="x", model=model, effort="high"))
        assert (spec.harness, spec.endpoint, spec.effort) == ("claude", ep, "high")

    # Z.ai uses bearer auth on its Anthropic endpoint; MiniMax/Moonshot use x-api-key
    ch = hc.ClaudeHarness(_settings(zai=True, minimax=True))
    opts_zai = ch.build_options(RunSpec(prompt="x", model="glm-5.4", resolved_model="glm-5.4", endpoint="zai", effort="max"))
    assert opts_zai.env["ANTHROPIC_BASE_URL"] == "https://api.z.ai/api/anthropic"
    assert opts_zai.env["ANTHROPIC_AUTH_TOKEN"] == "k-zai" and opts_zai.env["ANTHROPIC_API_KEY"] == ""
    assert opts_zai.env["CLAUDE_CODE_EFFORT_LEVEL"] == "max"

    opts_mm = ch.build_options(RunSpec(prompt="x", model="MiniMax-M4", resolved_model="MiniMax-M4", endpoint="minimax"))
    assert opts_mm.env["ANTHROPIC_BASE_URL"] == "https://api.minimax.io/anthropic"
    assert opts_mm.env["ANTHROPIC_API_KEY"] == "k-minimax"
    assert "CLAUDE_CODE_EFFORT_LEVEL" not in opts_mm.env

    # xAI / Mistral have native harnesses (1.6-M4) and never silently rewrite to OpenRouter when harness="claude" is forced;
    # callers must either use their native harness or explicitly pick an OpenRouter vendor/model id.
    with pytest.raises(ValueError, match="PROVIDERS__XAI__API_KEY"):
        r.resolve(RunSpec(prompt="x", model="grok-4.7"))
    for model, expected_or in (
        ("grok-4.7", "x-ai/grok-4.7"),
        ("mistral-large-4-0", "mistralai/mistral-large-4-0"),
    ):
        with pytest.raises(ValueError, match="without changing its billing provider"):
            r.resolve(RunSpec(prompt="x", model=model, harness="claude"))
        spec = r.resolve(RunSpec(prompt="x", model=expected_or, harness="claude"))
        assert (spec.harness, spec.endpoint, spec.resolved_model) == ("claude", "openrouter", expected_or)
    # Qwen has its own official Anthropic-compatible direct endpoint, so forcing harness="claude" asks for qwen key (not OpenRouter)
    with pytest.raises(ValueError, match="Provider 'qwen' is not configured"):
        r.resolve(RunSpec(prompt="x", model="qwen4-max", harness="claude"))


def test_effort_validation_codex_clamp_and_run_manager_meta(monkeypatch, tmp_path):
    monkeypatch.delenv("OMNIAPI_OFFLINE", raising=False)
    monkeypatch.setenv("OMNIAPI_HOME", str(tmp_path / "home"))
    monkeypatch.setattr("omniapi_mcp.harness.codex.which_cli", lambda n: "codex.cmd")
    monkeypatch.setattr(hc, "find_claude_cli", lambda settings=None, **kw: hc.ClaudeCli("claude.exe", "path"))

    r = HarnessRegistry(_settings(openai=True, deepseek=True))
    with pytest.raises(ValueError, match="Unknown effort"):
        r.resolve(RunSpec(prompt="x", model="gpt-6.2-sol", effort="ultra"))

    codex = CodexHarness(_settings(openai=True))
    args, _ = codex.build_command(RunSpec(prompt="x", model="gpt-6.2-sol", resolved_model="gpt-6.2-sol", effort="max"))
    assert "-c" in args and 'model_reasoning_effort="xhigh"' in args

    async def _run():
        store = Store(tmp_path / "r.db")
        await store.open()
        try:
            mgr = RunManager(store, EventBus(), _settings(deepseek=True))

            class FakeAdapter:
                supports_resume = True

                async def start(self, spec):
                    yield RunEvent("result", {"text": "ok", "usage": {}, "is_error": False})

                async def cancel(self):
                    pass

            monkeypatch.setattr(mgr.registry, "adapter", lambda h: FakeAdapter())
            ticket = await mgr.start(RunSpec(prompt="x", model="deepseek-flash", effort="high"))
            for _ in range(30):
                await asyncio.sleep(0.01)
                if mgr.live_count == 0:
                    break
            row = await store.run(ticket["run_id"])
            assert row["meta"]["effort"] == "high"
        finally:
            await store.close()

    asyncio.run(_run())


# ---------------------------------------------------------------- models.dev, canonical_id, efforts, deprecations
def test_models_dev_maps_all_10_direct_providers():
    raw = {
        "xai": {"models": {"grok-5": {"name": "Grok 5", "cost": {"input": 1, "output": 2}}}},
        "minimax": {"models": {"MiniMax-M5": {"name": "MiniMax M5", "cost": {"input": 1, "output": 2}}}},
        "moonshotai": {"models": {"kimi-k4": {"name": "Kimi K4", "cost": {"input": 1, "output": 2}}}},
        "zhipuai": {"models": {"glm-6": {"name": "GLM 6", "cost": {"input": 1, "output": 2}}}},
        "alibaba": {"models": {"qwen5": {"name": "Qwen 5", "cost": {"input": 1, "output": 2}}}},
        "mistral": {"models": {"mistral-large-5": {"name": "Mistral 5", "cost": {"input": 1, "output": 2}}}},
    }
    slim = models_dev.slim_document(raw)
    assert set(slim) == {"xai", "minimax", "moonshot", "zai", "qwen", "mistral"}
    assert "grok-5" in slim["xai"] and "kimi-k4" in slim["moonshot"]
    assert "glm-6" in slim["zai"] and "qwen5" in slim["qwen"]


def test_catalog_canonical_id_efforts_and_deprecations():
    assert canonical_model_id("anthropic/claude-fable-5.2") == canonical_model_id("claude-fable-5-2") == "claude-fable-5-2"
    assert canonical_model_id("openai/gpt-6.2-astra") == canonical_model_id("gpt-6.2-astra") == "gpt-6-2-astra"
    assert canonical_model_id("minimax/minimax-m4:thinking") == canonical_model_id("MiniMax-M4") == "minimax-m4"
    assert canonical_model_id("qwen/qwen3.8-flash:free") == "qwen3-8-flash"

    cat = ModelCatalog()
    assert cat.problems == []

    m4 = cat.get("MiniMax-M4").to_dict()
    assert m4["canonical_id"] == "minimax-m4"
    assert m4["capabilities"]["reasoning"] is True
    assert m4["capabilities"]["efforts"] == ["low", "medium", "high", "xhigh", "max"]

    ds = cat.get("deepseek-flash").to_dict()
    assert ds["capabilities"]["reasoning"] is True
    assert ds["capabilities"]["efforts"] == ["low", "medium", "high"]

    g_non = cat.get("grok-4.20-0309-non-reasoning").to_dict()
    assert g_non["capabilities"]["reasoning"] is False
    assert "efforts" not in g_non["capabilities"]

    for mid, day in (
        ("gpt-4o", "2027-01-14"),
        ("gpt-4.1", "2027-01-14"),
        ("gpt-5", "2026-12-11"),
        ("claude-opus-4-5-20251101", "2027-01-22"),
        ("gemini-4-argon", "2026-12-15"),
        ("kimi-k2.6", "2026-12-31"),
        ("qwen3.5-plus", "2027-01-19"),
        ("codestral-2508", "2026-12-31"),
        ("mistral-large-2512", "2027-04-30"),
    ):
        e = cat.get(mid)
        assert e is not None and (e.base_status or e.status) == "deprecated" and e.shutdown == day, mid

    snap = cat.snapshot(modality="text")
    assert "leaderboards" in snap
    text_board = snap["leaderboards"]["boards"]["text"]
    assert text_board["version"] == "Intelligence Index v5.0.2"
    assert len(text_board["rows"]) == 40


# ---------------------------------------------------------------- AA v5.0.2 & Pareto frontier
def test_aa_v502_metrics_and_pareto_frontier():
    rows = [
        {"rank": 1, "score": 60.0, "cost_per_task": 10.0, "time_per_task_min": 20.0},
        {"rank": 2, "score": 55.0, "cost_per_task": 2.0, "time_per_task_min": 5.0},
        {"rank": 3, "score": 50.0, "cost_per_task": 4.0, "time_per_task_min": 10.0},  # dominated by #2
        {"rank": 4, "score": 40.0, "cost_per_task": 1.0, "time_per_task_min": 15.0},  # cost Pareto, not time
    ]
    compute_pareto_flags(rows)
    assert [r["pareto_cost"] for r in rows] == [True, True, False, True]
    assert [r["pareto_time"] for r in rows] == [True, True, False, False]

    m4 = popularity.lookup("MiniMax-M4", "text")
    assert m4["rank"] == 12 and m4["rank_badge"]["score"] == 46.7
    assert m4["aa_metrics"]["cost_per_task"] == 1.74
    assert m4["aa_metrics"]["speed_tps"] == 149.3
    assert m4["aa_metrics"]["coding_tb"] == 56.1

    sol = popularity.lookup("gpt-6.2-sol", "text")
    assert sol["aa_metrics"]["pareto_cost"] is True
    assert sol["aa_metrics"]["pareto_time"] is True

    # validation catches malformed extended AA metrics
    bad_doc = {
        "boards": {
            "text": {
                "modality": "text",
                "rows": [
                    {
                        "rank": 1,
                        "score": 50.0,
                        "cost_per_task": -1.0,
                        "pareto_cost": "yes",
                        "effort_curve": [{"score": 50}],
                        "ids": [],
                    }
                ],
            }
        }
    }
    probs = "\n".join(validate_popularity(bad_doc))
    assert "cost_per_task" in probs and "pareto_cost" in probs and "effort_curve" in probs
