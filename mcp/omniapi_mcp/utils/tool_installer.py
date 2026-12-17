"""One-click external tool installer and live PATH synchronizer (1.5-M3.5).

Installs missing outside tools without requiring a daemon restart:
* ``ffmpeg``       — streams Gyan.dev essentials zip and atomically extracts
                       ``ffmpeg(.exe)`` & ``ffprobe(.exe)`` into ``OMNIAPI_HOME/bin``.
* ``claude_code``  — runs the official install script via PowerShell.
* ``codex``        — ``npm install -g @openai/codex`` (requires Node.js / npm).
* ``gemini_cli``   — ``npm install -g @google/gemini-cli`` (requires Node.js / npm).
* ``node``         — ``winget install --id OpenJS.NodeJS.LTS ...``.
* ``claude_login`` — opens a visible interactive terminal running ``claude``.

All real downloads and external commands are refused when ``OMNIAPI_OFFLINE=1``
unless a test double (``downloader`` / ``runner`` / ``terminal_launcher``) is
explicitly injected.
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import subprocess
import time
import uuid
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any, Awaitable, Callable, Optional

import httpx

from .. import devmode
from ..catalog.paths import data_home
from ..harness.base import which_cli
from ..harness.claude import find_claude_cli
from .external_tools import TOOLS, registry_path

logger = logging.getLogger(__name__)

FFMPEG_RELEASE_URL = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
_LOG_TAIL_CHARS = 4000
_INSTALL_TIMEOUT_S = 600.0

Runner = Callable[[list[str], str], Awaitable[tuple[int, str]]]
Downloader = Callable[[str, Path], Awaitable[None]]
TerminalLauncher = Callable[[str], None]


class ToolInstallError(RuntimeError):
    """Error raised when a tool install request cannot be started."""

    def __init__(self, message: str, *, status: int = 409, reason: str = "install_error") -> None:
        super().__init__(message)
        self.status = status
        self.reason = reason


def sync_process_path() -> dict[str, Any]:
    """Merge ``OMNIAPI_HOME/bin`` and the registry PATH into ``os.environ['PATH']``
    so newly installed CLIs are found without restarting the daemon."""
    current = os.environ.get("PATH", "")
    entries = [p for p in current.split(os.pathsep) if p]
    seen = {os.path.normcase(os.path.normpath(p)) for p in entries}
    added: list[str] = []

    candidates: list[str] = []
    reg = registry_path()
    if reg:
        candidates.extend(p for p in reg.split(os.pathsep) if p)
    local_bin = Path.home() / ".local" / "bin"
    if local_bin.is_dir():
        candidates.append(str(local_bin))
    for vendor_bin in (Path.home() / ".grok" / "bin", Path.home() / ".kimi-code" / "bin", Path.home() / ".qwen" / "bin"):
        if vendor_bin.is_dir():
            candidates.append(str(vendor_bin))
    candidates.append(str(data_home() / "bin"))

    for raw in candidates:
        cleaned = raw.strip().strip('"')
        if not cleaned:
            continue
        norm = os.path.normcase(os.path.normpath(cleaned))
        if norm not in seen:
            seen.add(norm)
            entries.append(cleaned)
            added.append(cleaned)

    os.environ["PATH"] = os.pathsep.join(entries)
    return {"added": added, "path": os.environ["PATH"]}


def _extract_ffmpeg_zip(zip_path: Path, bin_dir: Path) -> list[str]:
    """Extract ``ffmpeg`` and ``ffprobe`` binaries from ``zip_path`` into ``bin_dir``
    using atomic ``os.replace`` writes."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    targets = ("ffmpeg", "ffprobe")
    found: dict[str, str] = {}

    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            parts = PurePosixPath(info.filename).parts
            if len(parts) < 2 or parts[-2].lower() != "bin":
                continue
            fname = parts[-1].lower()
            for stem in targets:
                if fname in (f"{stem}.exe", stem) and stem not in found:
                    found[stem] = info.filename

        if "ffmpeg" not in found:
            raise RuntimeError("下載的壓縮檔內找不到 bin/ffmpeg 執行檔")

        extracted: list[str] = []
        for stem, member in found.items():
            target_name = f"{stem}.exe" if os.name == "nt" else stem
            target_path = bin_dir / target_name
            tmp_path = bin_dir / f".{target_name}.{uuid.uuid4().hex[:8]}.tmp"
            try:
                with zf.open(member, "r") as src, open(tmp_path, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                if os.name != "nt":
                    os.chmod(tmp_path, 0o755)
                os.replace(tmp_path, target_path)
                extracted.append(str(target_path))
            finally:
                tmp_path.unlink(missing_ok=True)

    return extracted


def _tail(text: str, limit: int = _LOG_TAIL_CHARS) -> str:
    return text[-limit:] if len(text) > limit else text


def _build_command(tool_id: str) -> list[str]:
    if tool_id == "claude_code":
        if os.name == "nt":
            return [
                "powershell.exe",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                "irm https://claude.ai/install.ps1 | iex",
            ]
        return ["bash", "-lc", "curl -fsSL https://claude.ai/install.sh | bash"]
    if tool_id == "codex":
        if os.name == "nt":
            return ["cmd", "/c", "npm", "install", "-g", "@openai/codex"]
        return ["npm", "install", "-g", "@openai/codex"]
    if tool_id == "gemini_cli":
        if os.name == "nt":
            return ["cmd", "/c", "npm", "install", "-g", "@google/gemini-cli"]
        return ["npm", "install", "-g", "@google/gemini-cli"]
    if tool_id == "qwen_cli":
        if os.name == "nt":
            return ["cmd", "/c", "npm", "install", "-g", "@qwen-code/qwen-code"]
        return ["npm", "install", "-g", "@qwen-code/qwen-code"]
    if tool_id == "kimi_cli":
        if os.name == "nt":
            return [
                "powershell.exe",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                "irm https://code.kimi.com/kimi-code/install.ps1 | iex",
            ]
        return ["bash", "-lc", "curl -fsSL https://code.kimi.com/kimi-code/install.sh | bash"]
    if tool_id == "vibe_cli":
        return ["uv", "tool", "install", "mistral-vibe"]
    if tool_id == "grok_cli":
        if os.name == "nt":
            return [
                "powershell.exe",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                "irm https://x.ai/cli/install.ps1 | iex",
            ]
        return ["bash", "-lc", "curl -fsSL https://x.ai/cli/install.sh | bash"]
    if tool_id == "node":
        return [
            "winget",
            "install",
            "--id",
            "OpenJS.NodeJS.LTS",
            "-e",
            "--accept-package-agreements",
            "--accept-source-agreements",
            "--disable-interactivity",
        ]
    raise ValueError(f"no command builder for {tool_id}")


class ToolInstaller:
    """Manages one-click background installation jobs and live EventBus updates."""

    def __init__(
        self,
        *,
        get_bus: Optional[Callable[[], Any]] = None,
        on_complete: Optional[Callable[[str], Any]] = None,
        runner: Optional[Runner] = None,
        downloader: Optional[Downloader] = None,
        terminal_launcher: Optional[TerminalLauncher] = None,
    ) -> None:
        self._get_bus = get_bus
        self._on_complete = on_complete
        self._runner = runner
        self._downloader = downloader
        self._terminal_launcher = terminal_launcher
        self._jobs: dict[str, dict[str, Any]] = {}
        self._tasks: dict[str, asyncio.Task[Any]] = {}

    def status(self) -> dict[str, dict[str, Any]]:
        """Return a snapshot of the most recent job per tool."""
        return {k: dict(v) for k, v in self._jobs.items()}

    def _has_custom_executor(self, tool_id: str) -> bool:
        if tool_id == "ffmpeg":
            return self._downloader is not None
        if tool_id == "claude_login":
            return self._terminal_launcher is not None
        return self._runner is not None

    async def _publish(self, tool_id: str, state: str, message: str, log_tail: str = "") -> None:
        bus = self._get_bus() if self._get_bus else None
        if bus is None:
            return
        try:
            await bus.publish(
                {
                    "type": "tool.install",
                    "tool_id": tool_id,
                    "state": state,
                    "message": message,
                    "log_tail": log_tail,
                }
            )
        except Exception as e:  # pragma: no cover - defensive
            logger.debug("tool.install bus publish failed: %s", e)

    async def _notify_complete(self, tool_id: str) -> None:
        if self._on_complete is None:
            return
        res = self._on_complete(tool_id)
        if asyncio.iscoroutine(res):
            await res

    def _set_job(
        self,
        tool_id: str,
        *,
        state: str,
        message: str,
        log_tail: str = "",
        started_at: Optional[float] = None,
        finished_at: Optional[float] = None,
    ) -> dict[str, Any]:
        prev = self._jobs.get(tool_id) or {}
        job = {
            "tool_id": tool_id,
            "state": state,
            "message": message,
            "log_tail": log_tail,
            "started_at": started_at if started_at is not None else prev.get("started_at", time.time()),
            "finished_at": finished_at,
        }
        self._jobs[tool_id] = job
        return dict(job)

    async def start_install(self, tool_id: str, *, settings: Any = None) -> dict[str, Any]:
        if tool_id not in TOOLS:
            raise ToolInstallError(f"未知的工具：{tool_id}", status=404, reason="unknown_tool")

        existing = self._tasks.get(tool_id)
        if existing is not None and not existing.done():
            raise ToolInstallError(f"{TOOLS[tool_id]['name']} 正在安裝中，請稍候", status=409, reason="already_running")

        if devmode.offline() and not self._has_custom_executor(tool_id):
            raise ToolInstallError(
                "目前為離線沙盒模式（OMNIAPI_OFFLINE=1），已拒絕外部下載與安裝動作。",
                status=409,
                reason="offline",
            )

        if tool_id in ("codex", "gemini_cli", "qwen_cli"):
            sync_process_path()
            if not which_cli("npm"):
                msg = "找不到 npm，請先安裝 Node.js 後再安裝此工具"
                self._set_job(tool_id, state="error", message=msg, finished_at=time.time())
                await self._publish(tool_id, "error", msg)
                raise ToolInstallError(msg, status=409, reason="missing_dependency")

        if tool_id == "vibe_cli":
            sync_process_path()
            if not which_cli("uv"):
                msg = "找不到 uv，請先安裝 uv（irm https://astral.sh/uv/install.ps1 | iex）後再安裝 Mistral Vibe"
                self._set_job(tool_id, state="error", message=msg, finished_at=time.time())
                await self._publish(tool_id, "error", msg)
                raise ToolInstallError(msg, status=409, reason="missing_dependency")

        if tool_id == "claude_login":
            return await self._launch_claude_login(settings)

        now = time.time()
        init_msg = f"正在啟動 {TOOLS[tool_id]['name']} 安裝…"
        job = self._set_job(tool_id, state="running", message=init_msg, log_tail="", started_at=now, finished_at=None)
        await self._publish(tool_id, "running", init_msg, "")
        task = asyncio.create_task(self._run_job(tool_id), name=f"tool-install-{tool_id}")
        self._tasks[tool_id] = task
        return job

    async def _launch_claude_login(self, settings: Any) -> dict[str, Any]:
        cli = find_claude_cli(settings)
        if not cli.path:
            sync_process_path()
            cli = find_claude_cli(settings)
        if not cli.path:
            msg = "找不到 Claude Code 執行檔，請先安裝 Claude Code 後再登入"
            self._set_job("claude_login", state="error", message=msg, finished_at=time.time())
            await self._publish("claude_login", "error", msg)
            raise ToolInstallError(msg, status=409, reason="missing_dependency")

        if self._terminal_launcher is not None:
            self._terminal_launcher(cli.path)
        elif os.name == "nt":
            escaped = cli.path.replace("'", "''")
            ps_cmd = f"& '{escaped}'"
            wt = shutil.which("wt.exe")
            if wt:
                subprocess.Popen([wt, "powershell.exe", "-NoExit", "-Command", ps_cmd])
            else:
                subprocess.Popen(["cmd.exe", "/c", "start", "Claude Login", "powershell.exe", "-NoExit", "-Command", ps_cmd])
        else:
            raise ToolInstallError("目前平台不支援自動開啟終端機登入視窗", status=409, reason="unsupported")

        msg = "已開啟終端機視窗，請依畫面指示完成登入"
        now = time.time()
        self._set_job("claude_login", state="launched", message=msg, log_tail="", started_at=now, finished_at=now)
        await self._publish("claude_login", "done", msg, "")
        return {"tool_id": "claude_login", "state": "launched", "message": msg}

    async def _emit_progress(self, tool_id: str, message: str, log_tail: str = "") -> None:
        prev = self._jobs.get(tool_id)
        if prev and prev.get("state") == "running":
            prev["message"] = message
            if log_tail:
                prev["log_tail"] = _tail(log_tail)
            await self._publish(tool_id, "running", message, prev["log_tail"])

    async def _run_job(self, tool_id: str) -> None:
        log_buf = ""
        try:
            if tool_id == "ffmpeg":
                log_buf = await self._install_ffmpeg()
            else:
                log_buf = await self._install_command(tool_id)
            sync_process_path()
            await self._notify_complete(tool_id)
            done_msg = f"{TOOLS[tool_id]['name']} 安裝完成"
            self._set_job(tool_id, state="done", message=done_msg, log_tail=_tail(log_buf), finished_at=time.time())
            await self._publish(tool_id, "done", done_msg, _tail(log_buf))
        except asyncio.CancelledError:
            msg = f"{TOOLS[tool_id]['name']} 安裝已取消"
            self._set_job(tool_id, state="error", message=msg, log_tail=_tail(log_buf), finished_at=time.time())
            await self._publish(tool_id, "error", msg, _tail(log_buf))
            raise
        except Exception as e:  # noqa: BLE001 — surface clear failure to GUI / caller
            logger.warning("Tool install failed for %s: %s", tool_id, e)
            msg = str(e).strip() or f"{TOOLS[tool_id]['name']} 安裝失敗"
            self._set_job(tool_id, state="error", message=msg[:400], log_tail=_tail(log_buf), finished_at=time.time())
            await self._publish(tool_id, "error", msg[:400], _tail(log_buf))

    async def _install_ffmpeg(self) -> str:
        bin_dir = data_home() / "bin"
        bin_dir.mkdir(parents=True, exist_ok=True)
        tmp_zip = bin_dir / f".ffmpeg-download-{uuid.uuid4().hex[:8]}.zip"
        try:
            await self._emit_progress("ffmpeg", "正在下載 ffmpeg 可攜版…")
            if self._downloader is not None:
                await self._downloader(FFMPEG_RELEASE_URL, tmp_zip)
            else:
                async with httpx.AsyncClient(follow_redirects=True, timeout=180.0) as client:
                    async with client.stream("GET", FFMPEG_RELEASE_URL) as resp:
                        resp.raise_for_status()
                        total = int(resp.headers.get("content-length") or 0)
                        downloaded = 0
                        last_emit = 0.0
                        with open(tmp_zip, "wb") as f:
                            async for chunk in resp.aiter_bytes(chunk_size=256 * 1024):
                                f.write(chunk)
                                downloaded += len(chunk)
                                now_t = time.monotonic()
                                if now_t - last_emit >= 1.0:
                                    last_emit = now_t
                                    mb = downloaded / (1024 * 1024)
                                    if total > 0:
                                        pct = min(99, int(downloaded * 100 / total))
                                        msg = f"正在下載 ffmpeg（{mb:.1f} MB，{pct}%）…"
                                    else:
                                        msg = f"正在下載 ffmpeg（{mb:.1f} MB）…"
                                    await self._emit_progress("ffmpeg", msg)
            await self._emit_progress("ffmpeg", "下載完成，正在解壓至 OmniAPI 工具夾…")
            extracted = await asyncio.to_thread(_extract_ffmpeg_zip, tmp_zip, bin_dir)
            return "\n".join(f"installed: {p}" for p in extracted)
        finally:
            tmp_zip.unlink(missing_ok=True)

    async def _install_command(self, tool_id: str) -> str:
        args = _build_command(tool_id)
        await self._emit_progress(tool_id, f"正在執行 {TOOLS[tool_id]['name']} 安裝指令…")
        if self._runner is not None:
            rc, output = await self._runner(args, tool_id)
            if rc != 0:
                tail = _tail(output).strip()
                raise RuntimeError(tail.splitlines()[-1] if tail else f"安裝指令失敗（exit {rc}）")
            return output

        kw: dict[str, Any] = {}
        if os.name == "nt":
            kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = await asyncio.create_subprocess_exec(
            *args,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            **kw,
        )
        chunks: list[str] = []
        last_emit = 0.0

        async def _read_stream() -> None:
            nonlocal last_emit
            assert proc.stdout is not None
            while True:
                line = await proc.stdout.readline()
                if not line:
                    break
                chunks.append(line.decode("utf-8", "replace"))
                now_t = time.monotonic()
                if now_t - last_emit >= 1.0:
                    last_emit = now_t
                    await self._emit_progress(tool_id, f"正在安裝 {TOOLS[tool_id]['name']}…", "".join(chunks))

        try:
            await asyncio.wait_for(_read_stream(), timeout=_INSTALL_TIMEOUT_S)
            rc = await asyncio.wait_for(proc.wait(), timeout=30.0)
        except asyncio.TimeoutError as e:
            proc.kill()
            raise RuntimeError(f"{TOOLS[tool_id]['name']} 安裝逾時") from e

        output = "".join(chunks)
        if rc != 0:
            lines = [ln.strip() for ln in output.splitlines() if ln.strip()]
            detail = lines[-1][:240] if lines else f"安裝指令失敗（exit {rc}）"
            raise RuntimeError(detail)
        return output

    async def close(self) -> None:
        """Cancel any in-flight install tasks on daemon shutdown."""
        pending = [t for t in self._tasks.values() if not t.done()]
        for t in pending:
            t.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        self._tasks.clear()
