"""Auto-detect local AI coding agents / MCP clients and wire them to OmniAPI.

Inspired by Unity MCP's client integration hub: scan the machine
for installed MCP-capable clients, report whether each one already points at
this daemon's ``/mcp`` Streamable HTTP endpoint, and safely write/update just
the ``omniapi-mcp`` entry on click (single client or all detected clients).

Supported clients and their verified Streamable HTTP formats:
- ``claude_code`` : ``~/.claude.json``                   -> ``mcpServers.omniapi-mcp = {"type": "http", "url": ...}``
- ``antigravity`` : ``~/.gemini/config/mcp_config.json`` -> ``mcpServers.omniapi-mcp = {"url": ...}``
- ``cursor``      : ``~/.cursor/mcp.json``               -> ``mcpServers.omniapi-mcp = {"url": ...}``
- ``windsurf``    : ``~/.codeium/windsurf/mcp_config.json`` -> ``mcpServers.omniapi-mcp = {"serverUrl": ...}``
- ``codex``       : ``~/.codex/config.toml``             -> ``[mcp_servers.omniapi-mcp] url = "..."``
- ``gemini_cli``  : ``~/.gemini/settings.json``          -> ``mcpServers.omniapi-mcp = {"httpUrl": ...}``
- ``vscode``      : ``%APPDATA%/Code/User/mcp.json``     -> ``servers.omniapi-mcp = {"type": "http", "url": ...}``

Safety & sandbox isolation:
- Only the ``omniapi-mcp`` key/section is touched; every other key, server, and
  TOML comment is preserved. Writes use same-directory temp files + ``os.replace``.
- Any pre-existing ``omniapi-mcp`` entry that pointed elsewhere is backed up
  under ``<data_home>/mcp-backups/`` (``claude_code`` keeps its historical
  ``claude-mcp-entry.backup.json`` path).
- Corrupt JSON / TOML files report ``state="unreadable"`` and are never overwritten.
- In dev/offline sandboxes (or when ``OMNIAPI_MCP_CLIENTS_ROOT`` is set), paths
  resolve inside an isolated root so tests and sandboxes never touch real user
  configs on port 7788.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

from .. import devmode, layout
from ..catalog.paths import data_home
from . import claude_mcp

ENTRY_NAME = claude_mcp.ENTRY_NAME
CLIENTS_ROOT_ENV = "OMNIAPI_MCP_CLIENTS_ROOT"
BACKUP_DIR_NAME = "mcp-backups"

WhichFn = Callable[[str], Optional[str]]


class McpClientError(Exception):
    """Raised when a client config cannot be safely written."""

    def __init__(self, message: str, reason: str, status: int = 409):
        super().__init__(message)
        self.reason = reason
        self.status = status


@dataclass(frozen=True)
class ClientSpec:
    id: str
    name: str
    kind: str  # "json" | "toml"
    root_key: str  # "mcpServers" | "servers" | "mcp_servers"
    url_field: str  # "url" | "serverUrl" | "httpUrl"
    include_type_http: bool
    can_create_file: bool
    reload_hint: str
    note: str


CLIENT_SPECS: tuple[ClientSpec, ...] = (
    ClientSpec(
        id="antigravity",
        name="Antigravity",
        kind="json",
        root_key="mcpServers",
        url_field="url",
        include_type_http=False,
        can_create_file=True,
        reload_hint="開新對話，或到 Additional Options (…) › MCP Servers 重新整理後生效。",
        note="Google Antigravity 全域 MCP 設定",
    ),
    ClientSpec(
        id="claude_code",
        name="Claude Code",
        kind="json",
        root_key="mcpServers",
        url_field="url",
        include_type_http=True,
        can_create_file=False,
        reload_hint="下次啟動 Claude Code 對話時生效。",
        note="Anthropic 終端機與 IDE 代理工具",
    ),
    ClientSpec(
        id="cursor",
        name="Cursor",
        kind="json",
        root_key="mcpServers",
        url_field="url",
        include_type_http=False,
        can_create_file=True,
        reload_hint="到 Cursor Settings › MCP 重新整理或重開視窗後生效。",
        note="Cursor 全域 MCP 設定",
    ),
    ClientSpec(
        id="windsurf",
        name="Windsurf",
        kind="json",
        root_key="mcpServers",
        url_field="serverUrl",
        include_type_http=False,
        can_create_file=True,
        reload_hint="在 Cascade 面板打開 MCP 設定按 Refresh 後生效。",
        note="Windsurf Cascade 全域 MCP 設定",
    ),
    ClientSpec(
        id="codex",
        name="Codex CLI",
        kind="toml",
        root_key="mcp_servers",
        url_field="url",
        include_type_http=False,
        can_create_file=True,
        reload_hint="下次啟動 Codex CLI 時生效（輸入 /mcp 可確認）。",
        note="OpenAI Codex 終端機代理工具",
    ),
    ClientSpec(
        id="gemini_cli",
        name="Gemini CLI",
        kind="json",
        root_key="mcpServers",
        url_field="httpUrl",
        include_type_http=False,
        can_create_file=True,
        reload_hint="下次啟動 Gemini CLI 時生效。",
        note="Google 終端機代理工具（Streamable HTTP 使用 httpUrl）",
    ),
    ClientSpec(
        id="vscode",
        name="VS Code（Copilot）",
        kind="json",
        root_key="servers",
        url_field="url",
        include_type_http=True,
        can_create_file=True,
        reload_hint="VS Code 會自動讀取，或由命令列執行 MCP: List Servers 確認。",
        note="VS Code 使用者層級 MCP 設定",
    ),
)

SPEC_BY_ID: dict[str, ClientSpec] = {s.id: s for s in CLIENT_SPECS}


def mcp_url(host: str, port: int) -> str:
    return f"http://{host}:{port}/mcp"


def expected_entry(spec: ClientSpec, host: str, port: int) -> dict[str, Any]:
    url = mcp_url(host, port)
    if spec.include_type_http:
        return {"type": "http", spec.url_field: url}
    return {spec.url_field: url}


def _roots() -> tuple[Path, Path, bool]:
    """Return ``(home_dir, appdata_dir, sandbox_isolated)``."""
    raw = os.environ.get(CLIENTS_ROOT_ENV, "").strip()
    if raw:
        root = Path(raw).expanduser()
        return root, root / "appdata", True
    if devmode.dev_enabled() or devmode.offline():
        root = data_home() / "sandbox-clients"
        return root, root / "appdata", True
    home = Path.home()
    if os.name == "nt":
        appdata = Path(os.environ.get("APPDATA") or (home / "AppData" / "Roaming"))
    elif sys.platform == "darwin":
        appdata = home / "Library" / "Application Support"
    else:
        appdata = Path(os.environ.get("XDG_CONFIG_HOME") or (home / ".config"))
    return home, appdata, False


def _default_which(sandbox_isolated: bool) -> WhichFn:
    if sandbox_isolated:
        return lambda _name: None
    from ..harness.base import which_cli

    return which_cli


def _resolve_client_location(spec: ClientSpec, home: Path, appdata: Path, which: WhichFn) -> tuple[Path, bool]:
    """Return ``(config_file_path, is_client_detected_on_machine)``."""
    cid = spec.id
    if cid == "claude_code":
        explicit = os.environ.get(claude_mcp.CONFIG_ENV, "").strip()
        cfg = Path(explicit).expanduser() if explicit else (home / ".claude.json")
        detected = cfg.is_file() or (home / ".claude").is_dir() or (which("claude") is not None)
        return cfg, detected
    if cid == "antigravity":
        cfg = home / ".gemini" / "config" / "mcp_config.json"
        detected = cfg.is_file() or (home / ".gemini" / "antigravity").is_dir() or (which("agy") is not None)
        return cfg, detected
    if cid == "cursor":
        cfg = home / ".cursor" / "mcp.json"
        detected = cfg.is_file() or (home / ".cursor").is_dir() or (which("cursor") is not None)
        return cfg, detected
    if cid == "windsurf":
        cfg = home / ".codeium" / "windsurf" / "mcp_config.json"
        detected = cfg.is_file() or (home / ".codeium" / "windsurf").is_dir() or (which("windsurf") is not None)
        return cfg, detected
    if cid == "codex":
        cfg = home / ".codex" / "config.toml"
        detected = cfg.is_file() or (home / ".codex").is_dir() or (which("codex") is not None)
        return cfg, detected
    if cid == "gemini_cli":
        cfg = home / ".gemini" / "settings.json"
        # Do NOT treat bare ~/.gemini as Gemini CLI because Antigravity also lives under ~/.gemini/
        detected = cfg.is_file() or (which("gemini") is not None)
        return cfg, detected
    if cid == "vscode":
        cfg = appdata / "Code" / "User" / "mcp.json"
        detected = cfg.is_file() or cfg.parent.is_dir()
        return cfg, detected
    raise KeyError(f"unknown client id: {cid}")


def backup_path_for(client_id: str) -> Path:
    if client_id == "claude_code":
        return claude_mcp.backup_path()
    ext = "toml" if SPEC_BY_ID[client_id].kind == "toml" else "json"
    d = data_home() / BACKUP_DIR_NAME
    return d / f"{client_id}-mcp-entry.backup.{ext}"


def _write_atomic_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.omniapi.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        tmp.write_text(content, encoding="utf-8")
        for attempt in range(20):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if attempt == 19:
                    raise
                time.sleep(0.05 * (attempt + 1))
    finally:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass


def _describe_entry(e: Any) -> Optional[dict[str, Any]]:
    """Safe summary of an existing entry (never echoes env / headers secrets)."""
    if not isinstance(e, dict):
        return None if e is None else {"type": "unknown"}
    url = e.get("url") or e.get("serverUrl") or e.get("httpUrl")
    kind = e.get("type") or ("stdio" if e.get("command") else ("http" if url else "unknown"))
    out: dict[str, Any] = {"type": str(kind)}
    if isinstance(url, str) and url:
        out["url"] = url
    if isinstance(e.get("command"), str) and e["command"]:
        out["command"] = e["command"]
    return out


# ---------------------------------------------------------------- JSON helpers
def _load_json_object(path: Path) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        raise McpClientError(f"無法讀取 {path}：{e.__class__.__name__}", "unreadable") from None
    try:
        data = json.loads(text) if text.strip() else {}
    except json.JSONDecodeError:
        raise McpClientError(f"{path} 不是合法的 JSON，已保留原狀未改動", "unreadable") from None
    if not isinstance(data, dict):
        raise McpClientError(f"{path} 頂層不是 JSON 物件，已保留原狀未改動", "unreadable")
    return data


# ---------------------------------------------------------------- TOML helpers (Codex config.toml)
_TOML_TABLE_RE = re.compile(r"^\s*\[([^\[\]]+)\]\s*(?:#.*)?$")
_TOML_ARR_TABLE_RE = re.compile(r"^\s*\[\[([^\[\]]+)\]\]\s*(?:#.*)?$")
_TOML_KV_STR_RE = re.compile(r'^\s*([A-Za-z0-9_-]+)\s*=\s*(?:"([^"\\]*(?:\\.[^"\\]*)*)"|\'([^\']*)\')\s*(?:#.*)?$')


def _is_target_toml_header(header_inner: str, root_key: str, entry_name: str) -> bool:
    parts = [p.strip().strip('"').strip("'") for p in header_inner.split(".")]
    return parts == [root_key, entry_name]


def _parse_codex_toml(text: str, root_key: str = "mcp_servers", entry_name: str = ENTRY_NAME) -> tuple[Optional[tuple[int, int]], Optional[dict[str, Any]]]:
    """Locate ``[mcp_servers.omniapi-mcp]`` line span and extract safe summary keys.
    Raises :class:`McpClientError` (``unreadable``) if obvious syntax corruption is detected."""
    if "\x00" in text:
        raise McpClientError("TOML 檔案含異常二進位字元，已保留原狀未改動", "unreadable")
    lines = text.splitlines(keepends=True)
    span_start: Optional[int] = None
    span_end: Optional[int] = None
    for idx, raw_line in enumerate(lines):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("[") and not (_TOML_TABLE_RE.match(raw_line) or _TOML_ARR_TABLE_RE.match(raw_line)):
            raise McpClientError("TOML 表頭語法不完整，已保留原狀未改動", "unreadable")
        m = _TOML_TABLE_RE.match(raw_line)
        is_arr = _TOML_ARR_TABLE_RE.match(raw_line)
        if m or is_arr:
            if span_start is not None and span_end is None:
                span_end = idx
                break
            if m and _is_target_toml_header(m.group(1), root_key, entry_name):
                span_start = idx
    if span_start is None:
        return None, None
    if span_end is None:
        span_end = len(lines)

    parsed: dict[str, Any] = {}
    for raw_line in lines[span_start + 1 : span_end]:
        s = raw_line.strip()
        if not s or s.startswith("#"):
            continue
        if "=" not in s:
            raise McpClientError("TOML 段落內含無法解析的行，已保留原狀未改動", "unreadable")
        kv = _TOML_KV_STR_RE.match(raw_line)
        if kv:
            key = kv.group(1)
            val = kv.group(2) if kv.group(2) is not None else kv.group(3)
            parsed[key] = val
        else:
            key = s.split("=", 1)[0].strip()
            parsed[key] = "<non-string>"
    return (span_start, span_end), parsed


def _render_codex_block(url: str) -> str:
    return f"[{SPEC_BY_ID['codex'].root_key}.{ENTRY_NAME}]\nurl = \"{url}\"\n"


# ---------------------------------------------------------------- per-client status & apply
def client_status(
    client_id: str,
    host: str,
    port: int,
    *,
    home: Optional[Path] = None,
    appdata: Optional[Path] = None,
    which: Optional[WhichFn] = None,
) -> dict[str, Any]:
    if client_id not in SPEC_BY_ID:
        raise McpClientError(f"不支援的客戶端代號：{client_id}", "unknown_client", status=404)
    spec = SPEC_BY_ID[client_id]
    r_home, r_appdata, isolated = _roots()
    use_home = home or r_home
    use_appdata = appdata or r_appdata
    use_which = which or _default_which(isolated if home is None else True)

    path, detected = _resolve_client_location(spec, use_home, use_appdata, use_which)
    want = expected_entry(spec, host, port)
    bkp = backup_path_for(client_id)
    base: dict[str, Any] = {
        "id": spec.id,
        "name": spec.name,
        "note": spec.note,
        "kind": spec.kind,
        "path": str(path),
        "detected": detected,
        "can_create_file": spec.can_create_file,
        "entry_name": ENTRY_NAME,
        "expected": want,
        "entry": None,
        "backup": str(bkp) if bkp.is_file() else None,
        "reload_hint": spec.reload_hint,
    }

    if not path.exists():
        if not detected:
            return {**base, "state": "not_installed"}
        if spec.can_create_file:
            return {**base, "state": "missing", "will_create_file": True}
        return {**base, "state": "no_config"}

    if spec.kind == "json":
        try:
            data = _load_json_object(path)
        except McpClientError as e:
            return {**base, "state": e.reason, "message": str(e)}
        servers = data.get(spec.root_key)
        if servers is not None and not isinstance(servers, dict):
            return {**base, "state": "unreadable", "message": f"{path} 的 {spec.root_key} 不是物件"}
        current = servers.get(ENTRY_NAME) if isinstance(servers, dict) else None
        base["entry"] = _describe_entry(current)
        if current is None:
            return {**base, "state": "missing"}
        if current == want:
            return {**base, "state": "connected"}
        return {**base, "state": "other"}

    # TOML (Codex)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        return {**base, "state": "unreadable", "message": f"無法讀取 {path}：{e.__class__.__name__}"}
    try:
        span, current = _parse_codex_toml(text, spec.root_key, ENTRY_NAME)
    except McpClientError as e:
        return {**base, "state": e.reason, "message": str(e)}
    if span is None or current is None:
        return {**base, "state": "missing"}
    base["entry"] = _describe_entry(current)
    if current == want:
        return {**base, "state": "connected"}
    return {**base, "state": "other"}


def apply_client(
    client_id: str,
    host: str,
    port: int,
    *,
    home: Optional[Path] = None,
    appdata: Optional[Path] = None,
    which: Optional[WhichFn] = None,
) -> dict[str, Any]:
    """Write or update ``omniapi-mcp`` for one client. Returns ``client_status`` + ``changed`` + ``backed_up``."""
    if client_id not in SPEC_BY_ID:
        raise McpClientError(f"不支援的客戶端代號：{client_id}", "unknown_client", status=404)
    spec = SPEC_BY_ID[client_id]
    r_home, r_appdata, isolated = _roots()
    use_home = home or r_home
    use_appdata = appdata or r_appdata
    use_which = which or _default_which(isolated if home is None else True)

    path, detected = _resolve_client_location(spec, use_home, use_appdata, use_which)
    want = expected_entry(spec, host, port)
    bkp = backup_path_for(client_id)

    if not path.exists():
        if not detected:
            raise McpClientError(f"這台電腦上尚未偵測到 {spec.name}（{path}）", "not_installed", status=409)
        if not spec.can_create_file:
            raise McpClientError(f"找不到 {path}（請先開啟一次 {spec.name} 讓它建立初始設定檔）", "no_config", status=409)

    if spec.kind == "json":
        data = _load_json_object(path) if path.exists() else {}
        servers = data.get(spec.root_key)
        if servers is None:
            servers = data[spec.root_key] = {}
        elif not isinstance(servers, dict):
            raise McpClientError(f"{path} 的 {spec.root_key} 不是物件，已保留原狀未改動", "unreadable", status=409)
        old = servers.get(ENTRY_NAME)
        if old == want:
            st = client_status(client_id, host, port, home=use_home, appdata=use_appdata, which=use_which)
            return {**st, "changed": False, "backed_up": False}
        backed_up = False
        if old is not None:
            bkp.parent.mkdir(parents=True, exist_ok=True)
            bkp.write_text(json.dumps(old, ensure_ascii=False, indent=2), encoding="utf-8")
            backed_up = True
        servers[ENTRY_NAME] = want
        try:
            _write_atomic_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
        except OSError as e:
            raise McpClientError(f"無法寫入 {path}：{e.__class__.__name__}", "write_failed", status=500) from None
        st = client_status(client_id, host, port, home=use_home, appdata=use_appdata, which=use_which)
        return {**st, "changed": True, "backed_up": backed_up}

    # TOML (Codex)
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    span, old_parsed = _parse_codex_toml(text, spec.root_key, ENTRY_NAME)
    if old_parsed == want:
        st = client_status(client_id, host, port, home=use_home, appdata=use_appdata, which=use_which)
        return {**st, "changed": False, "backed_up": False}
    lines = text.splitlines(keepends=True)
    new_block = _render_codex_block(mcp_url(host, port))
    backed_up = False
    if span is not None:
        old_raw = "".join(lines[span[0] : span[1]])
        bkp.parent.mkdir(parents=True, exist_ok=True)
        bkp.write_text(old_raw, encoding="utf-8")
        backed_up = True
        # Keep a trailing blank line if the replaced section had one
        suffix = "\n" if (span[1] < len(lines) and old_raw.endswith("\n\n")) else ""
        updated = "".join(lines[: span[0]]) + new_block + suffix + "".join(lines[span[1] :])
    else:
        sep = "" if (not text or text.endswith("\n\n")) else ("\n" if text.endswith("\n") else "\n\n")
        updated = text + sep + new_block
    try:
        _write_atomic_text(path, updated)
    except OSError as e:
        raise McpClientError(f"無法寫入 {path}：{e.__class__.__name__}", "write_failed", status=500) from None
    st = client_status(client_id, host, port, home=use_home, appdata=use_appdata, which=use_which)
    return {**st, "changed": True, "backed_up": backed_up}


def stdio_snippet() -> dict[str, Any]:
    """Stdio fallback config matching this installation layout (repo vs desktop install)."""
    proj = layout.project_dir()
    if proj is not None:
        return {
            "command": "uv",
            "args": ["--directory", str(proj), "run", "omniapi-mcp"],
        }
    py = Path(sys.executable)
    if py.name.lower() == "pythonw.exe":
        cand = py.with_name("python.exe")
        if cand.exists():
            py = cand
    return {
        "command": str(py),
        "args": ["-I", "-m", "omniapi_mcp.server"],
    }


def snippets(host: str, port: int) -> dict[str, str]:
    """Ready-to-copy config snippets for any MCP client."""
    url = mcp_url(host, port)
    return {
        "url": url,
        "http_json": json.dumps({"mcpServers": {ENTRY_NAME: {"url": url}}}, ensure_ascii=False, indent=2),
        "http_type_json": json.dumps({"mcpServers": {ENTRY_NAME: {"type": "http", "url": url}}}, ensure_ascii=False, indent=2),
        "stdio_json": json.dumps({"mcpServers": {ENTRY_NAME: stdio_snippet()}}, ensure_ascii=False, indent=2),
    }


def list_all(
    host: str,
    port: int,
    *,
    home: Optional[Path] = None,
    appdata: Optional[Path] = None,
    which: Optional[WhichFn] = None,
) -> dict[str, Any]:
    r_home, r_appdata, isolated = _roots()
    use_home = home or r_home
    use_appdata = appdata or r_appdata
    use_which = which or _default_which(isolated if home is None else True)

    items = [
        client_status(spec.id, host, port, home=use_home, appdata=use_appdata, which=use_which)
        for spec in CLIENT_SPECS
    ]
    detected_items = [c for c in items if c["detected"]]
    connected = sum(1 for c in detected_items if c["state"] == "connected")
    actionable = sum(1 for c in detected_items if c["state"] in ("missing", "other"))
    return {
        "url": mcp_url(host, port),
        "entry_name": ENTRY_NAME,
        "sandbox_isolated": isolated if home is None else True,
        "clients": items,
        "summary": {
            "total": len(items),
            "detected": len(detected_items),
            "connected": connected,
            "actionable": actionable,
        },
        "snippets": snippets(host, port),
    }


def apply_all_detected(
    host: str,
    port: int,
    *,
    home: Optional[Path] = None,
    appdata: Optional[Path] = None,
    which: Optional[WhichFn] = None,
) -> dict[str, Any]:
    """Connect every detected client currently in ``missing`` or ``other`` state."""
    r_home, r_appdata, isolated = _roots()
    use_home = home or r_home
    use_appdata = appdata or r_appdata
    use_which = which or _default_which(isolated if home is None else True)

    before = list_all(host, port, home=use_home, appdata=use_appdata, which=use_which)
    results: list[dict[str, Any]] = []
    changed_ids: list[str] = []
    for c in before["clients"]:
        if not c["detected"] or c["state"] not in ("missing", "other"):
            continue
        try:
            res = apply_client(c["id"], host, port, home=use_home, appdata=use_appdata, which=use_which)
            results.append({"id": c["id"], "name": c["name"], "ok": True, "changed": res["changed"], "backed_up": res["backed_up"], "state": res["state"]})
            if res["changed"]:
                changed_ids.append(c["id"])
        except McpClientError as e:
            results.append({"id": c["id"], "name": c["name"], "ok": False, "reason": e.reason, "message": str(e)})

    after = list_all(host, port, home=use_home, appdata=use_appdata, which=use_which)
    return {
        **after,
        "results": results,
        "changed_ids": changed_ids,
        "changed_count": len(changed_ids),
    }
