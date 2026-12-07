"""Unit tests for multi-client MCP auto-detection and wiring (mcp_clients.py & /api/mcp-clients)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from omniapi_mcp import server as srv
from omniapi_mcp.catalog import catalog
from omniapi_mcp.config import mcp_clients
from omniapi_mcp.config.settings import Settings
from omniapi_mcp.daemon import app as dapp


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    home_data = tmp_path / "omniapi-home"
    clients_root = tmp_path / "clients-root"
    home_data.mkdir()
    clients_root.mkdir()
    monkeypatch.setenv("OMNIAPI_HOME", str(home_data))
    monkeypatch.setenv("OMNIAPI_MCP_CLIENTS_ROOT", str(clients_root))
    monkeypatch.delenv("OMNIAPI_CLAUDE_CONFIG", raising=False)
    monkeypatch.setenv("OMNIAPI_DEV", "1")
    monkeypatch.setenv("OMNIAPI_OFFLINE", "1")
    return {"data_home": home_data, "root": clients_root}


def test_clean_machine_detects_nothing(isolated_env):
    res = mcp_clients.list_all("127.0.0.1", 7788)
    assert res["url"] == "http://127.0.0.1:7788/mcp"
    assert res["sandbox_isolated"] is True
    assert res["summary"] == {"total": 7, "detected": 0, "connected": 0, "actionable": 0}
    assert all(c["state"] == "not_installed" and not c["detected"] for c in res["clients"])
    assert "http://127.0.0.1:7788/mcp" in res["snippets"]["http_json"]
    assert '"command"' in res["snippets"]["stdio_json"]


def test_per_client_schema_differences_and_backups(isolated_env):
    root: Path = isolated_env["root"]

    # 1. Antigravity: ~/.gemini/antigravity exists, mcp_config.json does not exist yet -> missing (will create)
    #    Note: bare ~/.gemini must NOT falsely mark gemini_cli as detected!
    (root / ".gemini" / "antigravity").mkdir(parents=True)
    all_before = {c["id"]: c for c in mcp_clients.list_all("127.0.0.1", 7788)["clients"]}
    assert all_before["antigravity"]["detected"] is True
    assert all_before["antigravity"]["state"] == "missing"
    assert all_before["gemini_cli"]["detected"] is False
    assert all_before["gemini_cli"]["state"] == "not_installed"

    ag = mcp_clients.apply_client("antigravity", "127.0.0.1", 7788)
    assert ag["state"] == "connected" and ag["changed"] is True
    ag_json = json.loads((root / ".gemini" / "config" / "mcp_config.json").read_text(encoding="utf-8"))
    assert ag_json == {"mcpServers": {"omniapi-mcp": {"url": "http://127.0.0.1:7788/mcp"}}}

    # 2. Windsurf: uses serverUrl
    ws_dir = root / ".codeium" / "windsurf"
    ws_dir.mkdir(parents=True)
    (ws_dir / "mcp_config.json").write_text(
        json.dumps({"mcpServers": {"omniapi-mcp": {"serverUrl": "http://127.0.0.1:9999/mcp"}, "other": {"serverUrl": "https://x"}}}),
        encoding="utf-8",
    )
    assert mcp_clients.client_status("windsurf", "127.0.0.1", 7788)["state"] == "other"
    ws = mcp_clients.apply_client("windsurf", "127.0.0.1", 7788)
    assert ws["state"] == "connected" and ws["backed_up"] is True
    ws_json = json.loads((ws_dir / "mcp_config.json").read_text(encoding="utf-8"))
    assert ws_json["mcpServers"]["omniapi-mcp"] == {"serverUrl": "http://127.0.0.1:7788/mcp"}
    assert ws_json["mcpServers"]["other"] == {"serverUrl": "https://x"}

    # 3. Gemini CLI: uses httpUrl (detected via which("gemini"))
    gm = mcp_clients.apply_client("gemini_cli", "127.0.0.1", 7788, which=lambda name: "/usr/bin/gemini" if name == "gemini" else None)
    assert gm["state"] == "connected"
    gm_json = json.loads((root / ".gemini" / "settings.json").read_text(encoding="utf-8"))
    assert gm_json["mcpServers"]["omniapi-mcp"] == {"httpUrl": "http://127.0.0.1:7788/mcp"}

    # 4. VS Code: uses top-level "servers" + type="http"
    vs_dir = root / "appdata" / "Code" / "User"
    vs_dir.mkdir(parents=True)
    vs = mcp_clients.apply_client("vscode", "127.0.0.1", 7788)
    assert vs["state"] == "connected"
    vs_json = json.loads((vs_dir / "mcp.json").read_text(encoding="utf-8"))
    assert vs_json == {"servers": {"omniapi-mcp": {"type": "http", "url": "http://127.0.0.1:7788/mcp"}}}

    # 5. Claude Code: ~/.claude dir without ~/.claude.json stays no_config (never created blind)
    (root / ".claude").mkdir()
    assert mcp_clients.client_status("claude_code", "127.0.0.1", 7788)["state"] == "no_config"
    with pytest.raises(mcp_clients.McpClientError) as exc:
        mcp_clients.apply_client("claude_code", "127.0.0.1", 7788)
    assert exc.value.reason == "no_config"


def test_codex_toml_preserves_comments_and_other_tables(isolated_env):
    root: Path = isolated_env["root"]
    codex_dir = root / ".codex"
    codex_dir.mkdir()
    cfg = codex_dir / "config.toml"
    original = (
        "# User's custom comment\n"
        'model = "gpt-6-sol"\n\n'
        "[mcp_servers.other-tool]\n"
        'url = "https://other.example/mcp"\n\n'
        '[mcp_servers."omniapi-mcp"]\n'
        "# old port\n"
        'url = "http://127.0.0.1:7000/mcp"\n\n'
        "[projects]\n"
        'trust = "high"\n'
    )
    cfg.write_text(original, encoding="utf-8")

    st = mcp_clients.client_status("codex", "127.0.0.1", 7788)
    assert st["state"] == "other" and st["entry"] == {"type": "http", "url": "http://127.0.0.1:7000/mcp"}

    res = mcp_clients.apply_client("codex", "127.0.0.1", 7788)
    assert res["state"] == "connected" and res["changed"] is True and res["backed_up"] is True
    after = cfg.read_text(encoding="utf-8")
    assert "# User's custom comment" in after
    assert 'url = "https://other.example/mcp"' in after
    assert '[projects]\ntrust = "high"' in after
    assert '[mcp_servers.omniapi-mcp]\nurl = "http://127.0.0.1:7788/mcp"\n' in after
    assert "7000" not in after
    assert "7000" in mcp_clients.backup_path_for("codex").read_text(encoding="utf-8")

    # Idempotent second apply
    again = mcp_clients.apply_client("codex", "127.0.0.1", 7788)
    assert again["changed"] is False and again["state"] == "connected"


def test_unreadable_json_and_toml_are_left_untouched(isolated_env):
    root: Path = isolated_env["root"]
    cur = root / ".cursor" / "mcp.json"
    cur.parent.mkdir(parents=True)
    cur.write_text("{broken json", encoding="utf-8")
    assert mcp_clients.client_status("cursor", "127.0.0.1", 7788)["state"] == "unreadable"
    with pytest.raises(mcp_clients.McpClientError) as e1:
        mcp_clients.apply_client("cursor", "127.0.0.1", 7788)
    assert e1.value.reason == "unreadable"
    assert cur.read_text(encoding="utf-8") == "{broken json"

    cdx = root / ".codex" / "config.toml"
    cdx.parent.mkdir(parents=True)
    cdx.write_text("[unclosed_header\nurl = 1\n", encoding="utf-8")
    assert mcp_clients.client_status("codex", "127.0.0.1", 7788)["state"] == "unreadable"
    with pytest.raises(mcp_clients.McpClientError) as e2:
        mcp_clients.apply_client("codex", "127.0.0.1", 7788)
    assert e2.value.reason == "unreadable"


def test_daemon_mcp_clients_endpoints_and_batch_connect(isolated_env, monkeypatch):
    root: Path = isolated_env["root"]
    (root / ".gemini" / "antigravity").mkdir(parents=True)
    (root / ".cursor").mkdir(parents=True)
    (root / ".claude.json").write_text(json.dumps({"numStartups": 3}), encoding="utf-8")

    async def _no_discovery(*_a, **_k):
        return {}

    monkeypatch.setattr(catalog, "refresh", _no_discovery)
    monkeypatch.setattr(srv.mcp, "_session_manager", None)
    app = dapp.create_app(Settings(_env_file=None), host="127.0.0.1", port=7799)

    with TestClient(app, base_url="http://127.0.0.1:7799") as client:
        r0 = client.get("/api/mcp-clients").json()
        assert r0["summary"] == {"total": 7, "detected": 3, "connected": 0, "actionable": 3}

        # Guard blocks cross-origin POST
        assert client.post("/api/mcp-clients/connect-detected", headers={"Origin": "https://evil.example"}).status_code == 403

        # Batch connect all 3 detected clients in one click
        r_batch = client.post("/api/mcp-clients/connect-detected", headers={"Origin": "http://127.0.0.1:7799"})
        assert r_batch.status_code == 200
        body = r_batch.json()
        assert body["changed_count"] == 3
        assert set(body["changed_ids"]) == {"antigravity", "claude_code", "cursor"}
        assert body["summary"] == {"total": 7, "detected": 3, "connected": 3, "actionable": 0}

        # SPA index.html must never allow heuristic browser/WebView2 caching across upgrades
        spa_resp = client.get("/")
        if "no-store" in (spa_resp.headers.get("cache-control") or ""):
            assert "no-cache" in spa_resp.headers["cache-control"]

