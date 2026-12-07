"""Unit tests for 1.5-M2: full text-call retention, compact call listing,
continue-in-chat seeding, auto-retirement past shutdown, models.dev enrichment,
and remote catalog/popularity hot-update safety."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from omniapi_mcp.catalog import models_dev, remote
from omniapi_mcp.catalog.catalog import ModelCatalog, is_past_shutdown
from omniapi_mcp.catalog.discovery import DiscoveredModel, DiscoveryResult
from omniapi_mcp.catalog.popularity import Popularity
from omniapi_mcp.recorder import summarize_args, summarize_result


# ---------------------------------------------------------------- recorder
def test_complete_text_keeps_long_prompt_reply_and_strips_data_urls():
    long_prompt = "A" * 12_000
    long_reply = "B" * 15_000
    long_reasoning = "R" * 8_000
    b64_img = "data:image/png;base64," + ("X" * 2000)

    args = summarize_args(
        {
            "prompt": long_prompt,
            "system": "S" * 4000,
            "messages": [
                {"role": "user", "content": [{"type": "text", "text": "look"}, {"type": "image_url", "image_url": {"url": b64_img}}]}
            ],
        },
        tool="complete_text",
    )
    assert args["prompt"] == long_prompt
    assert args["system"] == "S" * 4000
    img_url = args["messages"][0]["content"][1]["image_url"]["url"]
    assert img_url.startswith("<data:image/png base64,")

    res = summarize_result({"text": long_reply, "reasoning": long_reasoning, "model": "echo-1"}, tool="complete_text")
    assert res["text"] == long_reply
    assert res["reasoning"] == long_reasoning

    # Non-text tools keep compact caps
    other = summarize_args({"prompt": long_prompt}, tool="generate_image")
    assert len(other["prompt"]) < 2100 and "chars]" in other["prompt"]


# ---------------------------------------------------------------- store & calls API
@pytest.mark.asyncio
async def test_calls_compact_filters_and_continue_chat(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from omniapi_mcp.config.settings import Settings
    from omniapi_mcp.daemon.app import create_app

    monkeypatch.setenv("OMNIAPI_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("OMNIAPI_DEV", "1")
    monkeypatch.setenv("OMNIAPI_OFFLINE", "1")
    monkeypatch.setenv("OMNIAPI_SKIP_REPO_ENV", "1")

    app = create_app(Settings())
    with TestClient(app, base_url="http://127.0.0.1") as client:
        from omniapi_mcp.runtime import runtime

        store = runtime.context.store
        big_prompt = "Explain quantum tunneling in detail. " * 150
        big_reply = "## Quantum Tunneling\n\nDetailed answer. " * 150
        cid1 = await store.call_started(
            "complete_text",
            {"prompt": big_prompt, "system": "Be concise and clear.", "model": "echo-1"},
            source="mcp",
        )
        await store.call_finished(
            cid1,
            status="ok",
            duration_ms=420,
            model="echo-1",
            provider="echo",
            cost_usd=0.0012,
            usage={"prompt_tokens": 100, "completion_tokens": 250},
            result={"text": big_reply, "reasoning": "step-by-step thought", "model": "echo-1"},
        )
        cid2 = await store.call_started("generate_image", {"prompt": "a cat"}, source="gui")
        await store.call_finished(cid2, status="error", duration_ms=100, model="gpt-image-2", error="quota exceeded")

        # Compact listing drops heavy blobs and provides previews + flags
        rows = client.get("/api/calls", params={"compact": "true"}).json()
        by_id = {r["id"]: r for r in rows}
        r1 = by_id[cid1]
        assert "args" not in r1 and "result" not in r1
        assert r1["preview_prompt"].startswith("Explain quantum tunneling")
        assert len(r1["preview_prompt"]) <= 165
        assert r1["preview_reply"].startswith("## Quantum Tunneling")
        assert r1["has_system"] is True and r1["has_reasoning"] is True and r1["has_messages"] is False

        # Filtering by tool, status, and search q
        only_text = client.get("/api/calls", params={"tool": "complete_text", "compact": "true"}).json()
        assert [r["id"] for r in only_text] == [cid1]
        only_err = client.get("/api/calls", params={"status": "error", "compact": "true"}).json()
        assert [r["id"] for r in only_err] == [cid2]
        searched = client.get("/api/calls", params={"q": "tunneling", "compact": "true"}).json()
        assert [r["id"] for r in searched] == [cid1]

        # Full detail endpoint preserves full text and artifact_ids
        detail = client.get(f"/api/calls/{cid1}").json()
        assert detail["args"]["prompt"] == big_prompt
        assert detail["result"]["text"] == big_reply
        assert detail["artifact_ids"] == []

        # Continue in chat seeds a real conversation without re-billing calls
        before_calls = len(client.get("/api/calls").json())
        chat_res = client.post(f"/api/calls/{cid1}/continue-chat")
        assert chat_res.status_code == 200, chat_res.text
        conv = chat_res.json()
        assert conv["system_prompt"] == "Be concise and clear."
        assert conv["model"] == "echo-1"
        assert [m["role"] for m in conv["messages"]] == ["user", "assistant"]
        assert conv["messages"][0]["content"] == big_prompt.strip()
        assert conv["messages"][1]["content"] == big_reply
        assert conv["messages"][1]["reasoning"] == "step-by-step thought"
        assert len(client.get("/api/calls").json()) == before_calls  # no double-billing

        # Non-text call rejected cleanly
        bad = client.post(f"/api/calls/{cid2}/continue-chat")
        assert bad.status_code == 400


# ---------------------------------------------------------------- auto-retire past shutdown
def test_auto_retire_past_shutdown_and_restore_when_online(tmp_path):
    doc = {
        "version": 1,
        "updated": "2026-10-01",
        "tiers": {"cheap": "m-live"},
        "providers": {
            "openai": {"label": "OpenAI", "discovery": "openai_compatible", "modalities": ["text"], "discovery_modalities": ["text"]}
        },
        "models": [
            {"id": "m-live", "provider": "openai", "modality": "text", "name": "Live", "status": "current"},
            {"id": "m-past", "provider": "openai", "modality": "text", "name": "Past", "status": "deprecated", "shutdown": "2026-06-01"},
            {"id": "m-future", "provider": "openai", "modality": "text", "name": "Future", "status": "deprecated", "shutdown": "2099-01-01"},
        ],
    }
    p = tmp_path / "catalog.json"
    p.write_text(json.dumps(doc), encoding="utf-8")

    assert is_past_shutdown("2026-06-01", today="2026-12-02") is True
    assert is_past_shutdown("2099-01-01", today="2026-12-02") is False

    cat = ModelCatalog(p)
    # Past shutdown with online=None -> auto-retired
    assert cat.get("m-past").status == "retired" and cat.get("m-past").auto_retired is True
    assert "m-past" not in cat.ids()
    # Future shutdown stays deprecated even if offline
    assert cat.get("m-future").status == "deprecated"

    # Vendor postponed shutdown and still lists m-past online -> restored to deprecated
    cat._merge("openai", DiscoveryResult(provider="openai", models=[DiscoveredModel(id="m-live"), DiscoveredModel(id="m-past")], fetched_at=time.time()))
    assert cat.get("m-past").online is True
    assert cat.get("m-past").status == "deprecated" and cat.get("m-past").auto_retired is False

    # Vendor drops m-past -> auto-retired again
    cat._merge("openai", DiscoveryResult(provider="openai", models=[DiscoveredModel(id="m-live")], fetched_at=time.time()))
    assert cat.get("m-past").online is False
    assert cat.get("m-past").status == "retired" and cat.get("m-past").auto_retired is True


# ---------------------------------------------------------------- models.dev enrichment
def test_models_dev_enriches_discovered_direct_text_models_without_overwriting_curated(tmp_path):
    raw_mdev = {
        "openai": {
            "models": {
                "gpt-9-ultra": {
                    "name": "GPT-9 Ultra",
                    "cost": {"input": 5.0, "output": 20.0, "cache_read": 0.5},
                    "limit": {"context": 1_000_000, "output": 64_000},
                    "tool_call": True,
                    "reasoning": True,
                    "modalities": {"input": ["text", "image", "pdf"], "output": ["text"]},
                },
                "gpt-curated": {
                    "name": "Wrong Name",
                    "cost": {"input": 99.0, "output": 99.0},
                    "limit": {"context": 999, "output": 999},
                    "tool_call": False,
                },
                "gpt-img-x": {"type": "image", "name": "Img", "cost": {"input": 1, "output": 1}},
            }
        },
        "some-other-vendor": {"models": {"foo": {"name": "Foo"}}},
    }
    slim = models_dev.slim_document(raw_mdev)
    assert set(slim.keys()) == {"openai"}
    assert "gpt-img-x" not in slim["openai"]

    doc = {
        "version": 1,
        "updated": "2026-12-01",
        "tiers": {"cheap": "gpt-curated"},
        "providers": {"openai": {"label": "OpenAI", "modalities": ["text"], "discovery_modalities": ["text"]}},
        "id_rules": {"openai": [{"match": "^gpt-", "modality": "text"}]},
        "models": [
            {
                "id": "gpt-curated",
                "provider": "openai",
                "modality": "text",
                "name": "Curated",
                "status": "current",
                "pricing": {"input": 1.0, "output": 2.0},
                "capabilities": {"tools": True},
            }
        ],
    }
    p = tmp_path / "catalog.json"
    p.write_text(json.dumps(doc), encoding="utf-8")
    cat = ModelCatalog(p)
    cat._models_dev = models_dev.ModelsDevSnapshot(models=slim, fetched_at=time.time())
    cat._merge("openai", DiscoveryResult(provider="openai", models=[DiscoveredModel(id="gpt-curated"), DiscoveredModel(id="gpt-9-ultra")], fetched_at=time.time()))

    ultra = cat.get("gpt-9-ultra", provider="openai")
    assert ultra is not None and ultra.status == "discovered"
    assert ultra.name == "GPT-9 Ultra"
    assert ultra.pricing == {"input": 5.0, "output": 20.0, "cached_input": 0.5, "source": "models.dev"}
    assert ultra.context == 1_000_000 and ultra.max_output == 64_000
    assert ultra.vision is True and ultra.tools is True and ultra.capabilities.get("reasoning") is True

    # Curated values are never overwritten
    cur = cat.get("gpt-curated", provider="openai")
    assert cur.pricing == {"input": 1.0, "output": 2.0}
    assert cur.name == "Curated"
    assert cur.tools is True


@pytest.mark.asyncio
async def test_models_dev_and_remote_respect_offline_lock(tmp_path, monkeypatch):
    monkeypatch.setenv("OMNIAPI_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("OMNIAPI_OFFLINE", "1")
    monkeypatch.setenv("OMNIAPI_MODELS_DEV_URL", "http://127.0.0.1:1/should-not-hit")
    monkeypatch.setenv("OMNIAPI_CATALOG_BASE_URL", "http://127.0.0.1:1/should-not-hit")

    mres = await models_dev.refresh(force=True)
    assert mres.error is None and mres.count() == 0

    bundled_cat = Path(__file__).resolve().parents[2] / "omniapi_mcp" / "catalog" / "catalog.json"
    bundled_pop = Path(__file__).resolve().parents[2] / "omniapi_mcp" / "catalog" / "popularity.json"
    rres = await remote.refresh(bundled_catalog=bundled_cat, bundled_popularity=bundled_pop, force=True)
    assert rres.error is None and rres.catalog_changed is False and rres.popularity_changed is False


# ---------------------------------------------------------------- remote hot-update selection
def test_remote_catalog_and_popularity_selection_guards_against_downgrade_and_corruption(tmp_path, monkeypatch):
    monkeypatch.setenv("OMNIAPI_HOME", str(tmp_path / "home"))

    bundled_cat = tmp_path / "bundled-catalog.json"
    base_doc = {
        "version": 1,
        "updated": "2026-12-02",
        "tiers": {"cheap": "m1"},
        "providers": {"openai": {"label": "OpenAI", "modalities": ["text"]}},
        "models": [{"id": "m1", "provider": "openai", "modality": "text", "name": "M1", "status": "current"}],
    }
    bundled_cat.write_text(json.dumps(base_doc), encoding="utf-8")

    # 1) No remote cache -> bundled
    assert remote.select_catalog_path(bundled_cat) == (bundled_cat, "bundled")

    # 2) Older remote cache -> bundled wins (never downgrades a newer installer)
    older = {**base_doc, "updated": "2026-10-05"}
    remote.remote_catalog_path().write_text(json.dumps(older), encoding="utf-8")
    assert remote.select_catalog_path(bundled_cat) == (bundled_cat, "bundled")

    # 3) Newer but invalid remote cache (unsupported version) -> bundled wins
    bad_ver = {**base_doc, "version": 99, "updated": "2099-01-01"}
    remote.remote_catalog_path().write_text(json.dumps(bad_ver), encoding="utf-8")
    assert remote.select_catalog_path(bundled_cat) == (bundled_cat, "bundled")

    # 4) Newer and valid remote cache -> remote wins
    newer = {**base_doc, "updated": "2026-12-15"}
    remote.remote_catalog_path().write_text(json.dumps(newer), encoding="utf-8")
    assert remote.select_catalog_path(bundled_cat) == (remote.remote_catalog_path(), "remote")

    # Popularity follows the same freshness guard
    bundled_pop = tmp_path / "bundled-pop.json"
    pop_base = {"fetched_at": "2026-12-02T00:00Z", "boards": {"text": {"modality": "text", "rows": []}}}
    bundled_pop.write_text(json.dumps(pop_base), encoding="utf-8")
    remote.remote_popularity_path().write_text(json.dumps({**pop_base, "fetched_at": "2026-10-01T00:00Z"}), encoding="utf-8")
    assert remote.select_popularity_path(bundled_pop) == (bundled_pop, "bundled")
    remote.remote_popularity_path().write_text(json.dumps({**pop_base, "fetched_at": "2026-12-20T00:00Z"}), encoding="utf-8")
    assert remote.select_popularity_path(bundled_pop) == (remote.remote_popularity_path(), "remote")
    assert Popularity(bundled_pop).source == "bundled"  # explicit custom path ignores global cache
