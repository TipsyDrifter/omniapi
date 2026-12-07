"""Unit tests for 1.5-M3.5:
1. Upgraded cost ledger (modalities, agent runs by model, flexible periods, /api/costs)
2. One-click outside tool installer, offline sandbox guard, live PATH sync, and ffmpeg bin fallback.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from omniapi_mcp.bus import EventBus
from omniapi_mcp.catalog import catalog
from omniapi_mcp.config.settings import Settings
from omniapi_mcp.store.db import Store


def _ts(d: date, hour: int = 12, minute: int = 0, second: int = 0) -> float:
    return datetime(d.year, d.month, d.day, hour, minute, second).timestamp()


@pytest.fixture
async def store(tmp_path):
    s = Store(tmp_path / "m35.db")
    await s.open()
    yield s
    await s.close()


async def _add_call(
    store: Store,
    *,
    tool: str,
    ts: float,
    model: str | None = "gpt-5",
    status: str = "ok",
    cost: float | None = 0.0,
    estimated: bool = False,
) -> str:
    cid = await store.call_started(tool, {})
    await store.call_finished(
        cid,
        status=status,
        duration_ms=10,
        model=model,
        provider="stub",
        cost_usd=cost,
        cost_estimated=estimated,
    )
    await store.db.execute("UPDATE calls SET ts=? WHERE id=?", (ts, cid))
    await store.db.commit()
    return cid


async def _add_run(
    store: Store,
    run_id: str,
    *,
    harness: str,
    model: str | None,
    started_at: float,
    cost: float | None,
) -> None:
    await store.create_run(
        run_id,
        harness=harness,
        model=model,
        state="done",
        started_at=started_at,
        cost_usd=cost,
    )


# ------------------------------------------------------------------ 1. Cost summary upgrades
@pytest.mark.asyncio
async def test_cost_summary_modalities_and_other_filtering(store):
    now = time.time() - 60
    # Text
    await _add_call(store, tool="chat", ts=now, model="gpt-5", cost=0.12)
    await _add_call(store, tool="complete_text", ts=now, model="gpt-5", cost=0.08)
    # Image
    await _add_call(store, tool="generate_image", ts=now, model="gpt-image-2", cost=0.20)
    await _add_call(store, tool="edit_image", ts=now, model="gpt-image-2", cost=0.05)
    # Speech (estimated)
    await _add_call(store, tool="generate_speech", ts=now, model="eleven_v3", cost=0.04, estimated=True)
    # Music
    await _add_call(store, tool="generate_music", ts=now, model="music_v2_5", cost=0.30, estimated=True)
    await _add_call(store, tool="music_lyrics", ts=now, model="suno", cost=0.01)
    # Transcription
    await _add_call(store, tool="transcribe_audio", ts=now, model="whisper-1", cost=0.02)
    # Video
    await _add_call(store, tool="generate_video", ts=now, model="veo-3", cost=0.50)
    # Ticket status counts alongside ok; error/started must be ignored
    await _add_call(store, tool="generate_video", ts=now, model="veo-3", status="ticket", cost=0.10)
    await _add_call(store, tool="generate_video", ts=now, model="veo-3", status="error", cost=9.99)
    # Free "other" tool (e.g. server_info) -> cost == 0 must be excluded from by_modality & by_modality_model
    await _add_call(store, tool="server_info", ts=now, model=None, cost=0.0)

    out = await store.cost_summary(days=30)
    assert out["days"] == 30
    assert out["period"] == "30d"
    assert out["until"] is None
    assert "by_model" in out and "by_day" in out and "total" in out

    mods = {m["modality"]: m for m in out["by_modality"]}
    assert set(mods) == {"video", "music", "image", "text", "speech", "transcription"}
    assert "other" not in mods
    assert [m["modality"] for m in out["by_modality"]] == [
        "video", "music", "image", "text", "speech", "transcription"
    ]
    assert mods["video"]["label"] == "短片"
    assert mods["video"]["n"] == 2 and mods["video"]["cost"] == pytest.approx(0.60)
    assert mods["music"]["label"] == "音樂"
    assert mods["music"]["cost"] == pytest.approx(0.31) and mods["music"]["cost_estimated"] is True
    assert mods["text"]["label"] == "文字・聊天"
    assert mods["text"]["cost"] == pytest.approx(0.20) and mods["text"]["cost_estimated"] is False
    assert mods["transcription"]["label"] == "逐字稿"

    mm = {(x["modality"], x["model"]): x for x in out["by_modality_model"]}
    assert mm[("text", "gpt-5")]["n"] == 2 and mm[("text", "gpt-5")]["cost"] == pytest.approx(0.20)
    assert mm[("speech", "eleven_v3")]["cost_estimated"] is True
    assert all(x["modality"] != "other" for x in out["by_modality_model"])

    # A paid "other" tool DOES appear while zero-cost server_info still stays out
    await _add_call(store, tool="custom_paid_tool", ts=now, model="custom-m", cost=0.07)
    out2 = await store.cost_summary(days=30)
    mods2 = {m["modality"]: m for m in out2["by_modality"]}
    assert mods2["other"]["label"] == "其他" and mods2["other"]["cost"] == pytest.approx(0.07)
    mm2 = {(x["modality"], x["model"]): x for x in out2["by_modality_model"]}
    assert ("other", "custom-m") in mm2
    assert ("other", "?") not in mm2


@pytest.mark.asyncio
async def test_cost_summary_periods_and_custom_bounds(store):
    today = date.today()
    yesterday = today - timedelta(days=1)
    old_day = today - timedelta(days=40)
    very_old = today - timedelta(days=120)

    await _add_call(store, tool="chat", ts=_ts(today, 0, 0, 5), model="m-today", cost=0.10)
    await _add_call(store, tool="chat", ts=_ts(yesterday, 23, 59, 55), model="m-yest", cost=0.20)
    await _add_call(store, tool="chat", ts=_ts(old_day, 12, 0, 0), model="m-40d", cost=0.40)
    await _add_call(store, tool="chat", ts=_ts(very_old, 12, 0, 0), model="m-120d", cost=0.80)

    # today: strictly from local midnight
    res_today = await store.cost_summary(period="today")
    assert res_today["period"] == "today"
    assert res_today["start_date"] == today.isoformat()
    assert res_today["end_date"] == today.isoformat()
    assert res_today["total"]["cost"] == pytest.approx(0.10)

    # 7d / 90d
    res_7d = await store.cost_summary(period="7d")
    assert res_7d["period"] == "7d" and res_7d["days"] == 7
    assert res_7d["total"]["cost"] == pytest.approx(0.30)

    res_90d = await store.cost_summary(period="90d")
    assert res_90d["period"] == "90d" and res_90d["days"] == 90
    assert res_90d["total"]["cost"] == pytest.approx(0.70)

    # month: since day 1 of current month
    first = today.replace(day=1)
    res_month = await store.cost_summary(period="month")
    assert res_month["period"] == "month"
    assert res_month["start_date"] == first.isoformat()
    expected_month = 0.10 + (0.20 if yesterday >= first else 0.0)
    assert res_month["total"]["cost"] == pytest.approx(expected_month)

    # all: includes everything and reports earliest date
    res_all = await store.cost_summary(period="all")
    assert res_all["period"] == "all"
    assert res_all["since"] == 0.0
    assert res_all["start_date"] == very_old.isoformat()
    assert res_all["end_date"] == today.isoformat()
    assert res_all["days"] >= 121
    assert res_all["total"]["cost"] == pytest.approx(1.50)

    # custom closed local date interval [start, end + 1 day)
    res_custom = await store.cost_summary(
        period="custom",
        start_date=yesterday.isoformat(),
        end_date=yesterday.isoformat(),
    )
    assert res_custom["period"] == "custom"
    assert res_custom["days"] == 1
    assert res_custom["until"] is not None
    assert res_custom["total"]["cost"] == pytest.approx(0.20)
    assert [m["model"] for m in res_custom["by_model"]] == ["m-yest"]

    # validation errors
    with pytest.raises(ValueError):
        await store.cost_summary(period="bad")
    with pytest.raises(ValueError):
        await store.cost_summary(period="custom", start_date="2026-13-01", end_date="2026-13-02")
    with pytest.raises(ValueError):
        await store.cost_summary(period="custom", start_date="2026-05-10", end_date="2026-05-01")
    with pytest.raises(ValueError):
        await store.cost_summary(period="custom")


@pytest.mark.asyncio
async def test_cost_summary_all_when_empty(store):
    res = await store.cost_summary(period="all")
    today_s = date.today().isoformat()
    assert res["period"] == "all"
    assert res["start_date"] == today_s and res["end_date"] == today_s
    assert res["days"] == 1
    assert res["total"]["cost"] == 0.0 and res["total"]["n"] == 0


@pytest.mark.asyncio
async def test_runs_ledger_by_model_and_until(store):
    today = date.today()
    yesterday = today - timedelta(days=1)

    await _add_run(store, "r1", harness="claude", model="claude-sonnet-4-6", started_at=_ts(yesterday, 10), cost=0.50)
    await _add_run(store, "r2", harness="claude", model="claude-sonnet-4-6", started_at=_ts(yesterday, 11), cost=0.25)
    await _add_run(store, "r3", harness="gemini", model="gemini-4-carbon", started_at=_ts(yesterday, 12), cost=0.10)
    await _add_run(store, "r4", harness="codex", model="gpt-5-codex", started_at=_ts(yesterday, 13), cost=None)
    await _add_run(store, "r5", harness="codex", model="gpt-5-codex", started_at=_ts(yesterday, 14), cost=None)
    await _add_run(store, "r6", harness="claude", model=None, started_at=_ts(today, 9), cost=1.00)

    # Full range
    all_res = await store.cost_summary(period="all")
    by_model = all_res["runs"]["by_model"]
    assert [m["model"] for m in by_model] == ["?", "claude-sonnet-4-6", "gemini-4-carbon", "gpt-5-codex"]
    m_map = {m["model"]: m for m in by_model}
    assert m_map["claude-sonnet-4-6"] == {
        "model": "claude-sonnet-4-6",
        "harness": "claude",
        "n": 2,
        "cost": pytest.approx(0.75),
        "unreported": 0,
    }
    assert m_map["gpt-5-codex"] == {
        "model": "gpt-5-codex",
        "harness": "codex",
        "n": 2,
        "cost": None,
        "unreported": 2,
    }

    # Custom range excluding today's r6 via until
    y_res = await store.cost_summary(start_date=yesterday.isoformat(), end_date=yesterday.isoformat())
    assert [m["model"] for m in y_res["runs"]["by_model"]] == ["claude-sonnet-4-6", "gemini-4-carbon", "gpt-5-codex"]
    assert y_res["runs"]["total"]["cost"] == pytest.approx(0.85)
    assert y_res["runs"]["total"]["unreported"] == 2


# ------------------------------------------------------------------ 2. REST + Tool Installer
@pytest.fixture
def sandbox_daemon(tmp_path, monkeypatch):
    from omniapi_mcp import server as srv
    from omniapi_mcp.daemon import app as dapp

    for k in list(os.environ):
        if k.upper().startswith(("PROVIDERS__", "TIERS__", "DEFAULTS__", "IMAGES__")):
            monkeypatch.delenv(k)
    home = tmp_path / "home"
    monkeypatch.setenv("OMNIAPI_HOME", str(home))
    monkeypatch.setenv("OMNIAPI_OFFLINE", "1")
    monkeypatch.setenv("OMNIAPI_DEV", "1")
    monkeypatch.setattr("omniapi_mcp.layout.env_file", lambda *a, **k: None)

    async def no_discovery(*a, **k):
        return {}

    monkeypatch.setattr(catalog, "refresh", no_discovery)
    monkeypatch.setattr(srv.mcp, "_session_manager", None)
    monkeypatch.setattr(srv, "settings", srv.settings)
    app = dapp.create_app(Settings(_env_file=None), host="127.0.0.1", port=7797)
    with TestClient(app, base_url="http://127.0.0.1:7797") as client:
        yield client, app, home


def test_http_costs_supports_periods_and_rejects_bad_params(sandbox_daemon):
    client, _app, home = sandbox_daemon
    today = date.today()
    yesterday = today - timedelta(days=1)

    async def seed():
        s = Store(home / "omniapi.db")
        await s.open()
        await _add_call(s, tool="generate_image", ts=_ts(today, 12), model="gpt-image-2", cost=0.15)
        await _add_call(s, tool="chat", ts=_ts(yesterday, 12), model="gpt-5", cost=0.05)
        await s.close()

    asyncio.run(seed())

    r = client.get("/api/costs?period=today")
    assert r.status_code == 200
    body = r.json()
    assert body["period"] == "today" and body["total"]["cost"] == pytest.approx(0.15)
    assert body["by_modality"][0]["modality"] == "image"

    r_custom = client.get(f"/api/costs?period=custom&start={yesterday.isoformat()}&end={yesterday.isoformat()}")
    assert r_custom.status_code == 200
    assert r_custom.json()["total"]["cost"] == pytest.approx(0.05)

    assert client.get("/api/costs?period=invalid").status_code == 400
    assert client.get("/api/costs?period=custom&start=2026-05-10&end=2026-05-01").status_code == 400


def test_ffmpeg_and_ffprobe_fallback_to_data_home_bin(tmp_path, monkeypatch):
    from omniapi_mcp.utils import audio
    from omniapi_mcp.video import media

    home = tmp_path / "home"
    monkeypatch.setenv("OMNIAPI_HOME", str(home))
    monkeypatch.setattr("shutil.which", lambda _name: None)

    assert audio.ffmpeg_path() is None
    assert media.ffmpeg_path() is None
    assert media.ffprobe_path() is None

    bin_dir = home / "bin"
    bin_dir.mkdir(parents=True)
    ff = bin_dir / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
    fp = bin_dir / ("ffprobe.exe" if os.name == "nt" else "ffprobe")
    ff.write_bytes(b"MZ")
    fp.write_bytes(b"MZ")

    assert audio.ffmpeg_path() == str(ff)
    assert media.ffmpeg_path() == str(ff)
    assert media.ffprobe_path() == str(fp)


def test_external_tools_detect_includes_install_action(tmp_path):
    from omniapi_mcp.utils import external_tools as X

    out = X.detect(None, which=lambda _: None, fresh_path=None, run=lambda _: None, home=tmp_path, bundled=lambda: None)
    tools = {t["id"]: t for t in out["tools"]}
    assert tools["node"]["install_action"]["kind"] == "winget"
    assert tools["ffmpeg"]["install_action"]["kind"] == "download_portable"
    assert tools["claude_code"]["install_action"]["kind"] == "script"
    assert tools["claude_login"]["install_action"]["kind"] == "terminal_login"
    assert tools["claude_login"]["install_action"]["requires_claude_code"] is True
    assert tools["codex"]["install_action"]["kind"] == "npm" and tools["codex"]["install_action"]["requires_node"] is True
    assert tools["gemini_cli"]["install_action"]["kind"] == "npm" and tools["gemini_cli"]["install_action"]["requires_node"] is True


def test_sync_process_path_merges_registry_and_data_home_bin(tmp_path, monkeypatch):
    from omniapi_mcp.utils import tool_installer as TI

    home = tmp_path / "home"
    reg_dir = tmp_path / "reg_bin"
    reg_dir.mkdir()
    monkeypatch.setenv("OMNIAPI_HOME", str(home))
    monkeypatch.setenv("PATH", str(tmp_path / "base"))
    monkeypatch.setattr(TI, "registry_path", lambda: str(reg_dir))

    res = TI.sync_process_path()
    parts = os.environ["PATH"].split(os.pathsep)
    assert str(reg_dir) in parts
    assert str(home / "bin") in parts
    assert str(home / "bin") in res["added"]

    # Second call is idempotent (no duplicates)
    res2 = TI.sync_process_path()
    assert res2["added"] == []


def test_offline_sandbox_refuses_real_tool_installs(sandbox_daemon):
    client, _app, _home = sandbox_daemon
    for tid in ("ffmpeg", "claude_code", "codex", "gemini_cli", "node", "claude_login"):
        r = client.post(f"/api/tools/{tid}/install")
        assert r.status_code == 409, (tid, r.text)
        assert r.json()["detail"]["reason"] == "offline"

    # Cross-origin POSTs remain blocked by LocalOnlyGuard
    r_evil = client.post("/api/tools/ffmpeg/install", headers={"Origin": "https://evil.example"})
    assert r_evil.status_code == 403
    r_sync_evil = client.post("/api/tools/sync-path", headers={"Origin": "https://evil.example"})
    assert r_sync_evil.status_code == 403


def test_ffmpeg_one_click_install_extracts_atomically_and_refreshes_detect(sandbox_daemon, monkeypatch):
    client, app, home = sandbox_daemon
    monkeypatch.setattr("shutil.which", lambda _name, path=None: None)
    monkeypatch.setattr("omniapi_mcp.utils.external_tools.registry_path", lambda: None)

    # Prime tools_cache when ffmpeg is still missing
    before = {t["id"]: t for t in client.get("/api/tools").json()["tools"]}
    assert not before["ffmpeg"]["found"]

    # Inject an offline zip downloader double
    async def fake_download(_url: str, dest: Path) -> None:
        with zipfile.ZipFile(dest, "w") as zf:
            zf.writestr("ffmpeg-7.1-essentials_build/bin/ffmpeg.exe", b"FAKE-FFMPEG")
            zf.writestr("ffmpeg-7.1-essentials_build/bin/ffprobe.exe", b"FAKE-FFPROBE")

    app.state.tool_installer._downloader = fake_download

    r = client.post("/api/tools/ffmpeg/install")
    assert r.status_code == 200
    assert r.json()["state"] == "running"

    # Wait briefly for background task inside TestClient portal
    for _ in range(50):
        st = client.get("/api/tools/install-status").json()["jobs"].get("ffmpeg")
        if st and st["state"] != "running":
            break
        time.sleep(0.02)

    assert st["state"] == "done"
    ff_name = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    fp_name = "ffprobe.exe" if os.name == "nt" else "ffprobe"
    assert (home / "bin" / ff_name).read_bytes() == b"FAKE-FFMPEG"
    assert (home / "bin" / fp_name).read_bytes() == b"FAKE-FFPROBE"
    assert not list((home / "bin").glob(".ffmpeg-download-*.zip"))

    # tools_cache was invalidated on completion, so GET /api/tools sees ffmpeg right away
    after = {t["id"]: t for t in client.get("/api/tools").json()["tools"]}
    assert after["ffmpeg"]["found"]
    assert after["ffmpeg"]["path"] == str(home / "bin" / ff_name)

    events = client.get("/api/events").json()
    tool_events = [e for e in events if e.get("type") == "tool.install" and e.get("tool_id") == "ffmpeg"]
    assert any(e["state"] == "running" for e in tool_events)
    assert any(e["state"] == "done" for e in tool_events)


def test_duplicate_install_returns_409_while_running(sandbox_daemon):
    client, app, _home = sandbox_daemon
    gate = asyncio.Event()

    async def slow_download(_url: str, dest: Path) -> None:
        await gate.wait()
        with zipfile.ZipFile(dest, "w") as zf:
            zf.writestr("ffmpeg/bin/ffmpeg.exe", b"MZ")

    app.state.tool_installer._downloader = slow_download
    assert client.post("/api/tools/ffmpeg/install").status_code == 200
    dup = client.post("/api/tools/ffmpeg/install")
    assert dup.status_code == 409 and dup.json()["detail"]["reason"] == "already_running"


@pytest.mark.asyncio
async def test_npm_and_claude_installers_and_claude_login(tmp_path, monkeypatch):
    from omniapi_mcp.utils import tool_installer as TI

    home = tmp_path / "home"
    monkeypatch.setenv("OMNIAPI_HOME", str(home))
    monkeypatch.setenv("OMNIAPI_OFFLINE", "1")
    monkeypatch.setattr(TI, "registry_path", lambda: None)

    bus = EventBus()
    ran_cmds: list[tuple[list[str], str]] = []
    launched_paths: list[str] = []

    async def fake_runner(args: list[str], tool_id: str) -> tuple[int, str]:
        ran_cmds.append((args, tool_id))
        if tool_id == "gemini_cli":
            return 1, "npm ERR! permission denied"
        return 0, f"ok {tool_id}"

    # 1. Missing npm blocks codex
    monkeypatch.setattr(TI, "which_cli", lambda _name: None)
    inst = TI.ToolInstaller(get_bus=lambda: bus, runner=fake_runner, terminal_launcher=launched_paths.append)
    with pytest.raises(TI.ToolInstallError) as exc:
        await inst.start_install("codex")
    assert exc.value.status == 409 and exc.value.reason == "missing_dependency"

    # 2. With npm present, codex succeeds and gemini_cli records failure cleanly
    monkeypatch.setattr(TI, "which_cli", lambda name: "C:/node/npm.cmd" if name == "npm" else None)
    await inst.start_install("codex")
    await inst.start_install("gemini_cli")
    await asyncio.gather(*inst._tasks.values(), return_exceptions=True)

    st = inst.status()
    assert st["codex"]["state"] == "done"
    assert st["gemini_cli"]["state"] == "error" and "permission denied" in st["gemini_cli"]["message"]
    assert any("@openai/codex" in " ".join(args) for args, tid in ran_cmds if tid == "codex")

    # 3. claude_code install runs PowerShell command on Windows (or bash on POSIX)
    await inst.start_install("claude_code")
    await asyncio.gather(*inst._tasks.values(), return_exceptions=True)
    assert inst.status()["claude_code"]["state"] == "done"
    assert any(tid == "claude_code" for _args, tid in ran_cmds)

    # 4. claude_login requires claude executable, then launches terminal
    monkeypatch.setattr(TI, "find_claude_cli", lambda _s: type("C", (), {"path": None})())
    with pytest.raises(TI.ToolInstallError) as exc2:
        await inst.start_install("claude_login")
    assert exc2.value.status == 409 and exc2.value.reason == "missing_dependency"

    monkeypatch.setattr(TI, "find_claude_cli", lambda _s: type("C", (), {"path": "C:/bin/claude.exe"})())
    res_login = await inst.start_install("claude_login")
    assert res_login == {
        "tool_id": "claude_login",
        "state": "launched",
        "message": "已開啟終端機視窗，請依畫面指示完成登入",
    }
    assert launched_paths == ["C:/bin/claude.exe"]
    await inst.close()


def test_sync_path_endpoint_refreshes_cache(sandbox_daemon, monkeypatch):
    client, _app, home = sandbox_daemon
    from omniapi_mcp.utils import external_tools as X

    calls = []

    def fake_detect(_settings):
        calls.append(1)
        return {"checked_at": len(calls), "platform": os.name, "tools": [], "summary": {"found": 0, "missing": 0}}

    monkeypatch.setattr(X, "detect", fake_detect)
    assert client.get("/api/tools").json()["checked_at"] == 1
    assert client.get("/api/tools").json()["checked_at"] == 1
    synced = client.post("/api/tools/sync-path")
    assert synced.status_code == 200
    assert synced.json()["checked_at"] == 2
    assert str(home / "bin") in os.environ["PATH"].split(os.pathsep)
