"""Grok Build CLI harness via ``grok --output-format streaming-json --prompt-file …``.

Verified on official ``xai-org/grok-build`` / ``@xai-official/grok`` v1.0.112 (2026-12-14):
- Precompiled native Windows Rust binary (``~/.grok/bin/grok.exe`` or npm wrapper).
- Auth via ``XAI_API_KEY`` with isolated ``GROK_HOME = ~/.omniapi/harness/grok``
  so any local ``~/.grok/auth.json`` OAuth session cannot override the API key.
- Custom base URL (e.g. OmniAPI Pass gateway) via ``GROK_CLI_CHAT_PROXY_BASE_URL``.
- Headless does not read piped stdin; prompt is passed safely via ``--prompt-file``.
- Native ``streaming-json`` NDJSON events: ``thought``, ``tool_call``,
  ``tool_call_update``, ``text``, ``usage``, ``end``, ``error``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import tempfile
import uuid
from pathlib import Path
from typing import Any, AsyncIterator, Optional

from ..catalog import catalog
from .base import HEADLESS_SYSTEM_APPEND, HarnessAdapter, clean_env, harness_home, which_cli
from .events import RunEvent, RunSpec

logger = logging.getLogger(__name__)

_DEFAULT_XAI_BASE_URL = "https://api.x.ai/v1"


def find_grok_cli() -> Optional[str]:
    home = Path.home()
    return which_cli("grok", extra_dirs=(home / ".grok" / "bin", home / ".local" / "bin"))


def _norm_usage(raw: dict[str, Any]) -> dict[str, Any]:
    prompt_t = raw.get("input_tokens") or raw.get("prompt_tokens") or raw.get("inputTokens") or 0
    completion_t = raw.get("output_tokens") or raw.get("completion_tokens") or raw.get("outputTokens") or 0
    cached_t = raw.get("cached_tokens") or raw.get("cache_read_input_tokens") or raw.get("cachedTokens") or 0
    return {
        "prompt_tokens": int(prompt_t),
        "completion_tokens": int(completion_t),
        "cached_tokens": int(cached_t),
        "raw": raw,
    }


def parse_grok_event(ev: dict[str, Any], tool_names: dict[str, str]) -> tuple[list[RunEvent], dict[str, Any]]:
    """Translate one Grok Build ``streaming-json`` NDJSON event into canonical RunEvents."""
    out: list[RunEvent] = []
    meta: dict[str, Any] = {}
    et = str(ev.get("type") or "")

    sid = ev.get("sessionId") or ev.get("session_id")
    if sid:
        meta["session_id"] = str(sid)

    if et == "thought":
        txt = str(ev.get("text") or ev.get("content") or "")
        if txt:
            out.append(RunEvent("thinking", {"text": txt}))
        return out, meta

    if et == "text":
        txt = str(ev.get("text") or ev.get("content") or "")
        if txt:
            meta["last_text"] = txt
            out.append(RunEvent("text", {"text": txt}))
        return out, meta

    if et == "tool_call":
        tid = str(ev.get("id") or ev.get("call_id") or ev.get("callId") or "")
        tname = str(ev.get("name") or ev.get("tool") or "tool")
        if tid:
            tool_names[tid] = tname
        inp = ev.get("input") or ev.get("arguments") or ev.get("args") or {}
        if isinstance(inp, str):
            try:
                inp = json.loads(inp)
            except json.JSONDecodeError:
                inp = {"raw": inp}
        out.append(RunEvent("tool_call", {"id": tid, "name": tname, "input": inp}))
        return out, meta

    if et in ("tool_call_update", "tool_result"):
        status = str(ev.get("status") or "").lower()
        has_output = any(k in ev for k in ("output", "result", "error", "content"))
        if et == "tool_call_update" and status not in ("completed", "failed", "error", "done") and not has_output:
            return out, meta
        tid = str(ev.get("id") or ev.get("call_id") or ev.get("callId") or "")
        body = ev.get("output") if "output" in ev else ev.get("result") if "result" in ev else ev.get("content") if "content" in ev else ev.get("error") or ""
        out.append(
            RunEvent(
                "tool_result",
                {
                    "id": tid,
                    "name": ev.get("name") or ev.get("tool") or tool_names.get(tid),
                    "output": HarnessAdapter.truncate(body),
                    "is_error": bool(ev.get("is_error") or ev.get("isError") or status in ("failed", "error")),
                },
            )
        )
        return out, meta

    if et == "usage":
        u = ev.get("usage") if isinstance(ev.get("usage"), dict) else ev
        meta["usage"] = _norm_usage(u)
        return out, meta

    if et in ("end", "result"):
        if ev.get("text") or ev.get("result"):
            meta["last_text"] = str(ev.get("text") or ev.get("result"))
        u = ev.get("usage")
        if isinstance(u, dict) and u:
            meta["usage"] = _norm_usage(u)
        if ev.get("total_cost_usd") is not None:
            meta["cost_usd"] = float(ev["total_cost_usd"])
        elif ev.get("totalCostUsd") is not None:
            meta["cost_usd"] = float(ev["totalCostUsd"])
        if ev.get("is_error") or ev.get("stopReason") == "error":
            meta["is_error"] = True
        return out, meta

    if et == "error":
        out.append(RunEvent("error", {"message": str(ev.get("message") or ev.get("error") or json.dumps(ev)[:300])}))
        return out, meta

    if et:
        out.append(RunEvent("status", {"message": et}))
    return out, meta


class GrokHarness(HarnessAdapter):
    name = "grok"
    supports_resume = True

    def __init__(self, settings: Any):
        super().__init__(settings)
        self._proc: Optional[asyncio.subprocess.Process] = None

    def build_command(self, spec: RunSpec, *, prompt_file: str) -> tuple[list[str], dict[str, str], str]:
        cli = find_grok_cli()
        if not cli:
            raise RuntimeError("grok CLI not found on PATH (irm https://x.ai/cli/install.ps1 | iex)")
        model = spec.resolved_model or spec.model
        session_id = spec.resume_session_id or str(uuid.uuid4())
        args = [cli, "--output-format", "streaming-json", "-m", model, "--no-auto-update"]
        if spec.yolo:
            args += ["--always-approve"]
        else:
            args += ["--permission-mode", "acceptEdits"]
        if spec.cwd:
            args += ["--cwd", spec.cwd]
        if spec.resume_session_id:
            args += ["-r", spec.resume_session_id]
        else:
            args += ["-s", session_id]
        args += ["--prompt-file", prompt_file]

        env = clean_env()
        if spec.via_pass:
            from ..config.pass_channel import pass_route_url

            base_url = (spec.pass_base_url or pass_route_url(self.settings, "dispatch_openai")).strip().rstrip("/")
            env["XAI_API_KEY"] = self.settings.omni_pass.code
            env["GROK_HOME"] = str(harness_home("grok", "omni_pass"))
            env["GROK_CLI_CHAT_PROXY_BASE_URL"] = base_url
        else:
            cfg = self.settings.providers.xai
            base_url = (getattr(cfg, "base_url", None) or _DEFAULT_XAI_BASE_URL).strip().rstrip("/")
            env["XAI_API_KEY"] = cfg.api_key
            env["GROK_HOME"] = str(harness_home("grok"))
            if base_url and base_url != _DEFAULT_XAI_BASE_URL:
                env["GROK_CLI_CHAT_PROXY_BASE_URL"] = base_url
        env["GROK_DISABLE_AUTOUPDATER"] = "1"
        env.pop("CLAUDE_CONFIG_DIR", None)
        return args, env, session_id

    async def start(self, spec: RunSpec) -> AsyncIterator[RunEvent]:
        prompt = spec.prompt
        if spec.system_append or not spec.resume_session_id:
            prompt = f"{HEADLESS_SYSTEM_APPEND}\n{spec.system_append or ''}\n\n任務：\n{spec.prompt}"

        tmp_path: Optional[Path] = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                suffix=".txt",
                prefix="omniapi-grok-",
                dir=str(harness_home("grok")),
                delete=False,
            ) as tf:
                tf.write(prompt)
                tmp_path = Path(tf.name)
            args, env, session_id = self.build_command(spec, prompt_file=str(tmp_path))
        except Exception as e:
            if tmp_path:
                tmp_path.unlink(missing_ok=True)
            yield RunEvent("error", {"message": str(e)})
            return

        model = spec.resolved_model or spec.model
        last_text = ""
        usage: dict[str, Any] = {"prompt_tokens": 0, "completion_tokens": 0, "cached_tokens": 0, "raw": {}}
        reported_cost: Optional[float] = None
        is_error_flag = False
        tool_names: dict[str, str] = {}

        kw: dict[str, Any] = {}
        if os.name == "nt":
            kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)

        try:
            self._proc = await asyncio.create_subprocess_exec(
                *args,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
                cwd=spec.cwd or None,
                **kw,
            )
            assert self._proc.stdout
            yield RunEvent("session_start", {"session_id": session_id, "model": model})

            async for raw in self._proc.stdout:
                if self._cancelled:
                    break
                line = raw.decode("utf-8", "replace").strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    yield RunEvent("status", {"message": line[:300]})
                    continue
                if not isinstance(ev, dict):
                    continue
                events, meta = parse_grok_event(ev, tool_names)
                if meta.get("session_id"):
                    session_id = str(meta["session_id"])
                if meta.get("last_text"):
                    last_text = str(meta["last_text"])
                if meta.get("usage"):
                    usage = meta["usage"]
                if meta.get("cost_usd") is not None:
                    reported_cost = float(meta["cost_usd"])
                if meta.get("is_error"):
                    is_error_flag = True
                for item in events:
                    yield item

            rc = await self._proc.wait()
            stderr = (await self._proc.stderr.read()).decode("utf-8", "replace") if self._proc.stderr else ""
            if self._cancelled:
                yield RunEvent("error", {"message": "cancelled"})
                return
            cost = reported_cost if reported_cost is not None else catalog.estimate_text_cost(model, usage)
            yield RunEvent(
                "result",
                {
                    "text": last_text,
                    "usage": usage,
                    "cost_usd": cost,
                    "session_id": session_id,
                    "is_error": is_error_flag or rc != 0,
                    "exit_code": rc,
                    "stderr": self.truncate(stderr, 2000) if rc != 0 else None,
                },
            )
        except Exception as e:
            logger.exception("grok harness failed")
            yield RunEvent("error", {"message": f"{type(e).__name__}: {e}"})
        finally:
            self._proc = None
            if tmp_path:
                tmp_path.unlink(missing_ok=True)

    async def cancel(self) -> None:
        await super().cancel()
        if self._proc and self._proc.returncode is None:
            try:
                self._proc.kill()
            except Exception:
                pass
