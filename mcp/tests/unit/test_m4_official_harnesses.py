"""Unit tests for 1.6-M4:
1. Qwen DashScope Anthropic-compatible endpoint in ClaudeHarness
2. Four verified official CLI adapters (Qwen Code, Kimi Code, Mistral Vibe, Grok Build)
   — command shapes, env isolation, custom base_url wiring, and NDJSON event translation
3. Smart routing in HarnessRegistry (native preferred + Claude Code fallback + manual switch)
4. /api/harnesses availability + external_tools & ToolInstaller one-click install for new CLIs
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from omniapi_mcp.bus import EventBus
from omniapi_mcp.harness import claude as hc
from omniapi_mcp.harness.events import RunSpec
from omniapi_mcp.harness.grok import GrokHarness, parse_grok_event
from omniapi_mcp.harness.kimi import KimiHarness, parse_kimi_event
from omniapi_mcp.harness.qwen import QwenHarness, parse_qwen_event
from omniapi_mcp.harness.registry import HarnessRegistry
from omniapi_mcp.harness.vibe import VibeHarness, parse_vibe_event


def _settings(**enabled_or_urls):
    provs = {}
    defaults = {
        "qwen": "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
        "moonshot": "https://api.moonshot.ai/v1",
        "mistral": "https://api.mistral.ai/v1",
        "xai": "https://api.x.ai/v1",
    }
    for name in (
        "openai", "gemini", "deepseek", "xai", "minimax", "moonshot",
        "zai", "qwen", "mistral", "anthropic", "openrouter", "elevenlabs", "kie",
    ):
        val = enabled_or_urls.get(name, False)
        is_on = bool(val)
        base_url = val if isinstance(val, str) else defaults.get(name, "")
        provs[name] = SimpleNamespace(
            enabled=is_on,
            api_key=f"k-{name}" if is_on else "",
            base_url=base_url,
        )
    return SimpleNamespace(providers=SimpleNamespace(**provs), search=SimpleNamespace(tavily_api_key="", enabled=True))


@pytest.fixture(autouse=True)
def _clean_offline_env(monkeypatch):
    monkeypatch.delenv("OMNIAPI_OFFLINE", raising=False)


# --------------------------------------------------------------------------- 1. Qwen DashScope endpoint in ClaudeHarness


def test_claude_harness_qwen_anthropic_endpoint_derivation(monkeypatch, tmp_path):
    monkeypatch.setenv("OMNIAPI_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(hc, "find_claude_cli", lambda settings=None, **kw: hc.ClaudeCli("claude.exe", "path"))

    # Default international DashScope URL
    ch_intl = hc.ClaudeHarness(_settings(qwen=True))
    opts_intl = ch_intl.build_options(RunSpec(prompt="hi", model="qwen4-max", resolved_model="qwen4-max", endpoint="qwen"))
    assert opts_intl.env["ANTHROPIC_BASE_URL"] == "https://dashscope-intl.aliyuncs.com/apps/anthropic"
    assert opts_intl.env["ANTHROPIC_AUTH_TOKEN"] == "k-qwen"
    assert opts_intl.env["ANTHROPIC_API_KEY"] == ""

    # China Beijing DashScope URL
    ch_cn = hc.ClaudeHarness(_settings(qwen="https://dashscope.aliyuncs.com/compatible-mode/v1"))
    opts_cn = ch_cn.build_options(RunSpec(prompt="hi", model="qwen4-max", resolved_model="qwen4-max", endpoint="qwen"))
    assert opts_cn.env["ANTHROPIC_BASE_URL"] == "https://dashscope.aliyuncs.com/apps/anthropic"

    # Workspace-dedicated domain
    ch_ws = hc.ClaudeHarness(_settings(qwen="https://ws-abc.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1"))
    opts_ws = ch_ws.build_options(RunSpec(prompt="hi", model="qwen4-max", resolved_model="qwen4-max", endpoint="qwen"))
    assert opts_ws.env["ANTHROPIC_BASE_URL"] == "https://ws-abc.ap-southeast-1.maas.aliyuncs.com/apps/anthropic"


# --------------------------------------------------------------------------- 2. Four official CLI command builders


def test_qwen_harness_command_and_events(monkeypatch, tmp_path):
    monkeypatch.setenv("OMNIAPI_HOME", str(tmp_path / "home"))
    monkeypatch.setattr("omniapi_mcp.harness.qwen.find_qwen_cli", lambda: "qwen.cmd")
    h = QwenHarness(_settings(qwen="https://dashscope-intl.aliyuncs.com/compatible-mode/v1"))

    args, env = h.build_command(RunSpec(prompt="fix tests", model="qwen4-max", resolved_model="qwen4-max", max_turns=5))
    assert args[0] == "qwen.cmd" and "-o" in args and "stream-json" in args
    assert "--approval-mode" in args and "auto-edit" in args
    assert "--max-session-turns" in args and "5" in args
    assert env["OPENAI_API_KEY"] == "k-qwen"
    assert env["OPENAI_BASE_URL"] == "https://dashscope-intl.aliyuncs.com/compatible-mode/v1"
    assert env["OPENAI_MODEL"] == "qwen4-max"
    assert "QWEN_HOME" in env and "DASHSCOPE_API_KEY" not in env

    args_y, _ = h.build_command(RunSpec(prompt="x", model="qwen4-max", resolved_model="qwen4-max", yolo=True, resume_session_id="sess-q1"))
    assert "yolo" in args_y and "--resume" in args_y and "sess-q1" in args_y

    # Event translation
    tn: dict[str, str] = {}
    evs, meta = parse_qwen_event({"type": "system", "subtype": "init", "session_id": "qs-1", "model": "qwen4-max"}, tn)
    assert evs[0].type == "session_start" and meta["session_id"] == "qs-1"

    evs, meta = parse_qwen_event(
        {
            "type": "assistant",
            "message": {
                "content": [
                    {"type": "thinking", "thinking": "plan"},
                    {"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": "a.py"}},
                    {"type": "text", "text": "done"},
                ]
            },
        },
        tn,
    )
    assert [e.type for e in evs] == ["thinking", "tool_call", "text"] and tn["t1"] == "Read" and meta["last_text"] == "done"

    evs, _ = parse_qwen_event(
        {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}]}},
        tn,
    )
    assert evs[0].type == "tool_result" and evs[0].payload["name"] == "Read" and evs[0].payload["output"] == "ok"

    _, meta = parse_qwen_event(
        {"type": "result", "result": "final", "session_id": "qs-1", "usage": {"input_tokens": 100, "output_tokens": 25}},
        tn,
    )
    assert meta["last_text"] == "final" and meta["usage"]["prompt_tokens"] == 100 and meta["usage"]["completion_tokens"] == 25


def test_kimi_harness_command_and_events(monkeypatch, tmp_path):
    monkeypatch.setenv("OMNIAPI_HOME", str(tmp_path / "home"))
    monkeypatch.setattr("omniapi_mcp.harness.kimi.find_kimi_cli", lambda: "kimi.exe")
    h = KimiHarness(_settings(moonshot="https://api.moonshot.ai/v1"))

    # Even with yolo=True, kimi -p MUST NOT receive --yolo or --auto
    args, env = h.build_command(RunSpec(prompt="inspect", model="kimi-k3.1-pro", resolved_model="kimi-k3.1-pro", yolo=True, resume_session_id="ks-1"))
    assert args[0] == "kimi.exe" and "--output-format" in args and "stream-json" in args
    assert "-S" in args and "ks-1" in args
    assert "--yolo" not in args and "--auto" not in args and "--work-dir" not in args
    assert env["KIMI_MODEL_NAME"] == "kimi-k3.1-pro"
    assert env["KIMI_MODEL_API_KEY"] == "k-moonshot"
    assert env["KIMI_MODEL_BASE_URL"] == "https://api.moonshot.ai/v1"
    assert env["KIMI_MODEL_PROVIDER_TYPE"] == "kimi"
    assert "KIMI_CODE_HOME" in env

    tn: dict[str, str] = {}
    evs, meta = parse_kimi_event({"type": "init", "session": {"id": "ks-9"}, "model": "kimi-k3.1-pro"}, tn)
    assert evs[0].type == "session_start" and meta["session_id"] == "ks-9"
    evs, _ = parse_kimi_event(
        {
            "type": "assistant",
            "reasoning_content": "thinking deeply",
            "tool_calls": [{"id": "c1", "function": {"name": "Bash", "arguments": '{"command":"ls"}'}}],
        },
        tn,
    )
    assert [e.type for e in evs] == ["thinking", "tool_call"] and evs[1].payload["input"] == {"command": "ls"}
    evs, _ = parse_kimi_event({"type": "message", "role": "tool", "tool_call_id": "c1", "content": "file.txt"}, tn)
    assert evs[0].type == "tool_result" and evs[0].payload["name"] == "Bash"


def test_vibe_harness_command_isolation_and_events(monkeypatch, tmp_path):
    monkeypatch.setenv("OMNIAPI_HOME", str(tmp_path / "home"))
    monkeypatch.setattr("omniapi_mcp.harness.vibe.find_vibe_cli", lambda: "vibe.exe")
    h = VibeHarness(_settings(mistral="https://custom.mistral.example/v1"))

    args, env, sid = h.build_command(
        RunSpec(prompt="refactor", model="mistral-large-4-0", resolved_model="mistral-large-4-0", cwd="C:/proj", max_turns=4),
        prompt_file="C:/tmp/p.txt",
    )
    assert "--output" in args and "streaming" in args and "--trust" in args
    assert "--approval-policy" in args and "accept-edits" in args
    assert "--workdir" in args and "C:/proj" in args
    assert "--model" in args and "mistral-large-4-0" in args and "--session-id" in args and sid in args
    assert env["MISTRAL_API_KEY"] == "k-mistral"
    cfg_toml = (tmp_path / "home" / "harness" / "vibe" / "config.toml").read_text(encoding="utf-8")
    assert 'api_base = "https://custom.mistral.example/v1"' in cfg_toml

    # Resume MUST omit --model (mistral-vibe rejects --model + --resume)
    args_r, _, sid_r = h.build_command(
        RunSpec(prompt="follow up", model="mistral-large-4-0", resolved_model="mistral-large-4-0", yolo=True, resume_session_id="vs-7"),
        prompt_file="C:/tmp/p2.txt",
    )
    assert sid_r == "vs-7" and "--resume" in args_r and "--model" not in args_r and "--auto-approve" in args_r

    tn: dict[str, str] = {}
    evs, meta = parse_vibe_event(
        {
            "role": "assistant",
            "reasoning_content": "step 1",
            "content": "editing now",
            "tool_calls": [{"id": "vt1", "function": {"name": "Edit", "arguments": '{"path":"a.py"}'}}],
            "usage": {"prompt_tokens": 50, "completion_tokens": 12},
        },
        tn,
    )
    assert [e.type for e in evs] == ["thinking", "text", "tool_call"]
    assert meta["usage"]["prompt_tokens"] == 50 and tn["vt1"] == "Edit"
    evs, _ = parse_vibe_event({"role": "tool", "tool_call_id": "vt1", "content": "updated"}, tn)
    assert evs[0].type == "tool_result" and evs[0].payload["name"] == "Edit"


def test_grok_harness_command_and_events(monkeypatch, tmp_path):
    monkeypatch.setenv("OMNIAPI_HOME", str(tmp_path / "home"))
    monkeypatch.setattr("omniapi_mcp.harness.grok.find_grok_cli", lambda: "grok.exe")

    # Default xAI endpoint does not set proxy env var
    h_def = GrokHarness(_settings(xai=True))
    args, env, sid = h_def.build_command(
        RunSpec(prompt="check", model="grok-4.7", resolved_model="grok-4.7", cwd="C:/proj"),
        prompt_file="C:/tmp/g.txt",
    )
    assert "--output-format" in args and "streaming-json" in args and "--no-auto-update" in args
    assert "--permission-mode" in args and "acceptEdits" in args
    assert "--cwd" in args and "C:/proj" in args and "--prompt-file" in args and "-s" in args and sid in args
    assert env["XAI_API_KEY"] == "k-xai" and "GROK_HOME" in env and "GROK_CLI_CHAT_PROXY_BASE_URL" not in env

    # Custom endpoint (e.g. OmniAPI Pass) sets GROK_CLI_CHAT_PROXY_BASE_URL
    h_proxy = GrokHarness(_settings(xai="https://pass.example.com/xai/v1"))
    args_r, env_r, _ = h_proxy.build_command(
        RunSpec(prompt="more", model="grok-4.7", resolved_model="grok-4.7", yolo=True, resume_session_id="gs-42"),
        prompt_file="C:/tmp/g2.txt",
    )
    assert "--always-approve" in args_r and "-r" in args_r and "gs-42" in args_r
    assert env_r["GROK_CLI_CHAT_PROXY_BASE_URL"] == "https://pass.example.com/xai/v1"

    tn: dict[str, str] = {}
    evs, _ = parse_grok_event({"type": "thought", "text": "hmm"}, tn)
    assert evs[0].type == "thinking"
    evs, _ = parse_grok_event({"type": "tool_call", "id": "gc1", "name": "Bash", "input": {"command": "pytest"}}, tn)
    assert evs[0].type == "tool_call" and tn["gc1"] == "Bash"
    evs, _ = parse_grok_event({"type": "tool_call_update", "id": "gc1", "status": "completed", "output": "5 passed"}, tn)
    assert evs[0].type == "tool_result" and evs[0].payload["name"] == "Bash" and evs[0].payload["is_error"] is False
    _, meta = parse_grok_event(
        {"type": "end", "sessionId": "gs-99", "text": "all green", "usage": {"inputTokens": 80, "outputTokens": 20}, "total_cost_usd": 0.0042},
        tn,
    )
    assert meta["session_id"] == "gs-99" and meta["last_text"] == "all green" and meta["cost_usd"] == pytest.approx(0.0042)


# --------------------------------------------------------------------------- 3. Smart routing & Claude Code fallback


def test_smart_routing_native_priority_and_claude_fallback(monkeypatch):
    monkeypatch.setattr(hc, "find_claude_cli", lambda settings=None, **kw: hc.ClaudeCli("claude.exe", "path"))
    reg = HarnessRegistry(_settings(qwen=True, moonshot=True, mistral=True, xai=True, deepseek=True, openrouter=True))

    # Case A: Native CLIs NOT installed -> Qwen & Moonshot seamlessly fall back to Claude Code direct endpoints!
    monkeypatch.setattr(reg, "native_cli_path", lambda h: "claude.exe" if h == "claude" else None)

    s_qwen = reg.resolve(RunSpec(prompt="x", model="qwen4-max"))
    assert (s_qwen.harness, s_qwen.endpoint, s_qwen.provider, s_qwen.resolved_model) == ("claude", "qwen", "qwen", "qwen4-max")

    s_kimi = reg.resolve(RunSpec(prompt="x", model="kimi-k3.1-pro"))
    assert (s_kimi.harness, s_kimi.endpoint, s_kimi.provider, s_kimi.resolved_model) == ("claude", "moonshot", "moonshot", "kimi-k3.1-pro")

    # Mistral & xAI have no Anthropic direct endpoint -> route natively to vibe & grok
    s_vibe = reg.resolve(RunSpec(prompt="x", model="mistral-large-4-0"))
    assert (s_vibe.harness, s_vibe.endpoint, s_vibe.provider) == ("vibe", None, "mistral")

    s_grok = reg.resolve(RunSpec(prompt="x", model="grok-4.7"))
    assert (s_grok.harness, s_grok.endpoint, s_grok.provider) == ("grok", None, "xai")

    # DeepSeek stays on Claude Code direct endpoint (dsh excluded per probe)
    s_ds = reg.resolve(RunSpec(prompt="x", model="deepseek-flash"))
    assert (s_ds.harness, s_ds.endpoint) == ("claude", "deepseek")

    # Case B: Native Qwen & Kimi CLIs ARE installed -> native preferred!
    monkeypatch.setattr(reg, "native_cli_path", lambda h: f"{h}.exe")
    assert (reg.resolve(RunSpec(prompt="x", model="qwen4-max")).harness, reg.resolve(RunSpec(prompt="x", model="qwen4-max")).endpoint) == ("qwen", None)
    assert (reg.resolve(RunSpec(prompt="x", model="kimi-k3.1-pro")).harness, reg.resolve(RunSpec(prompt="x", model="kimi-k3.1-pro")).endpoint) == ("kimi", None)

    # Manual override to Claude Code while native CLI is installed -> still uses direct vendor endpoint!
    s_qwen_manual = reg.resolve(RunSpec(prompt="x", model="qwen4-max", harness="claude"))
    assert (s_qwen_manual.harness, s_qwen_manual.endpoint, s_qwen_manual.provider) == ("claude", "qwen", "qwen")

    # Adapters resolve cleanly
    for hname in ("qwen", "kimi", "vibe", "grok"):
        assert reg.adapter(hname).name == hname


def test_harnesses_availability_reports_new_vendors_and_fallback(monkeypatch):
    monkeypatch.setattr(hc, "find_claude_cli", lambda settings=None, **kw: hc.ClaudeCli("claude.exe", "path"))
    reg = HarnessRegistry(_settings(qwen=True, moonshot=True, mistral=True, xai=True))
    monkeypatch.setattr(reg, "native_cli_path", lambda h: "grok.exe" if h == "grok" else None)

    avail = reg.all_availability()
    assert set(avail) == {"claude", "codex", "gemini", "qwen", "kimi", "vibe", "grok"}
    assert avail["claude"]["endpoints"]["qwen"] is True
    assert avail["qwen"]["cli"] is False and avail["qwen"]["fallback_harness"] == "claude" and avail["qwen"]["fallback_ready"] is True
    assert avail["qwen"]["tool_id"] == "qwen_cli"
    assert avail["kimi"]["fallback_harness"] == "claude" and avail["kimi"]["fallback_ready"] is True
    assert avail["vibe"]["cli"] is False and "fallback_harness" not in avail["vibe"] and avail["vibe"]["tool_id"] == "vibe_cli"
    assert avail["grok"]["available"] is True and avail["grok"]["cli"] is True


# --------------------------------------------------------------------------- 4. External tools & one-click installer


def test_external_tools_detect_and_installer_cover_four_new_clis(tmp_path, monkeypatch):
    from omniapi_mcp.utils import external_tools as X
    from omniapi_mcp.utils import tool_installer as TI

    out = X.detect(None, which=lambda _: None, fresh_path=None, run=lambda _: None, home=tmp_path, bundled=lambda: None)
    tools = {t["id"]: t for t in out["tools"]}
    assert {"qwen_cli", "kimi_cli", "vibe_cli", "grok_cli"} <= set(tools)
    assert tools["qwen_cli"]["install_action"]["kind"] == "npm" and tools["qwen_cli"]["install_action"]["requires_node"] is True
    assert tools["kimi_cli"]["install_action"]["kind"] == "script"
    assert tools["vibe_cli"]["install_action"]["kind"] == "uv"
    assert tools["grok_cli"]["install_action"]["kind"] == "script"

    # Command builders & uv dependency check
    assert "@qwen-code/qwen-code" in " ".join(TI._build_command("qwen_cli"))
    assert "code.kimi.com" in " ".join(TI._build_command("kimi_cli"))
    assert TI._build_command("vibe_cli") == ["uv", "tool", "install", "mistral-vibe"]
    assert "x.ai/cli" in " ".join(TI._build_command("grok_cli"))

    monkeypatch.setenv("OMNIAPI_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("OMNIAPI_OFFLINE", "1")
    monkeypatch.setattr(TI, "registry_path", lambda: None)

    ran: list[str] = []

    async def fake_runner(args: list[str], tid: str) -> tuple[int, str]:
        ran.append(tid)
        return 0, f"installed {tid}"

    async def _run():
        bus = EventBus()
        inst = TI.ToolInstaller(get_bus=lambda: bus, runner=fake_runner)
        # Missing uv blocks vibe_cli
        monkeypatch.setattr(TI, "which_cli", lambda _n: None)
        with pytest.raises(TI.ToolInstallError) as exc:
            await inst.start_install("vibe_cli")
        assert exc.value.reason == "missing_dependency"

        # With npm & uv present, all four new CLIs install cleanly via fake runner
        monkeypatch.setattr(TI, "which_cli", lambda n: f"C:/bin/{n}.exe" if n in ("npm", "uv") else None)
        for tid in ("qwen_cli", "kimi_cli", "vibe_cli", "grok_cli"):
            await inst.start_install(tid)
        await asyncio.gather(*inst._tasks.values(), return_exceptions=True)
        for tid in ("qwen_cli", "kimi_cli", "vibe_cli", "grok_cli"):
            assert inst.status()[tid]["state"] == "done"
        await inst.close()

    asyncio.run(_run())
    assert set(ran) == {"qwen_cli", "kimi_cli", "vibe_cli", "grok_cli"}
