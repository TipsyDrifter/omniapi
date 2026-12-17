"""Qwen Code CLI harness via ``qwen -o stream-json``.

Verified on ``@qwen-code/qwen-code`` v0.30.0 (2026-12-14):
- Native Windows support; uses ``OPENAI_API_KEY`` + ``OPENAI_BASE_URL`` +
  ``OPENAI_MODEL`` so zero ``~/.qwen/settings.json`` editing is needed.
- Isolated ``QWEN_HOME`` under ``~/.omniapi/harness/qwen`` keeps the user's
  own Qwen Code configuration untouched.
- Headless streaming via ``-o stream-json`` with ``--approval-mode auto-edit``
  (or ``yolo``), ``--resume <session_id>``, ``--max-session-turns``, and
  ``--append-system-prompt``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
from pathlib import Path
from typing import Any, AsyncIterator, Optional

from ..catalog import catalog
from .base import HEADLESS_SYSTEM_APPEND, HarnessAdapter, clean_env, harness_home, which_cli
from .events import RunEvent, RunSpec

logger = logging.getLogger(__name__)

_DEFAULT_QWEN_BASE_URL = "https://dashscope-intl.aliyuncs.com/compatible-mode/v1"


def find_qwen_cli() -> Optional[str]:
    home = Path.home()
    return which_cli("qwen", extra_dirs=(home / ".qwen" / "bin", home / ".local" / "bin"))


def _extract_usage(raw: dict[str, Any]) -> dict[str, Any]:
    prompt_t = raw.get("input_tokens") or raw.get("prompt_tokens") or 0
    cache_read = raw.get("cache_read_input_tokens") or raw.get("cached_tokens") or raw.get("cached") or 0
    cache_create = raw.get("cache_creation_input_tokens") or 0
    completion_t = raw.get("output_tokens") or raw.get("completion_tokens") or 0
    return {
        "prompt_tokens": int(prompt_t) + int(cache_read) + int(cache_create),
        "completion_tokens": int(completion_t),
        "cached_tokens": int(cache_read),
        "raw": raw,
    }


def parse_qwen_event(ev: dict[str, Any], tool_names: dict[str, str]) -> tuple[list[RunEvent], dict[str, Any]]:
    """Translate one Qwen Code ``stream-json`` JSON object into canonical RunEvents.

    Supports both Claude-style envelopes (``system``/``assistant``/``user``/``result``)
    and Gemini-style envelopes (``init``/``message``/``tool_use``/``tool_result``/``result``).
    Returns ``(events, meta_updates)`` where ``meta_updates`` may hold
    ``session_id``, ``last_text``, ``usage``, ``is_error``, ``num_turns``, ``cost_usd``.
    """
    out: list[RunEvent] = []
    meta: dict[str, Any] = {}
    et = str(ev.get("type") or "")

    if et in ("system", "init"):
        subtype = ev.get("subtype")
        if et == "init" or subtype == "init":
            sid = ev.get("session_id")
            if sid:
                meta["session_id"] = sid
            out.append(
                RunEvent(
                    "session_start",
                    {
                        "session_id": sid,
                        "model": ev.get("model"),
                        "tools": ev.get("tools") or [],
                    },
                )
            )
        elif subtype:
            out.append(RunEvent("status", {"message": str(subtype)}))
        return out, meta

    if et == "assistant":
        msg = ev.get("message") if isinstance(ev.get("message"), dict) else ev
        content = msg.get("content")
        if isinstance(content, str) and content:
            meta["last_text"] = content
            out.append(RunEvent("text", {"text": content}))
        elif isinstance(content, list):
            for block in content:
                if not isinstance(block, dict):
                    continue
                bt = block.get("type")
                if bt == "text" and block.get("text"):
                    meta["last_text"] = block["text"]
                    out.append(RunEvent("text", {"text": block["text"]}))
                elif bt in ("thinking", "reasoning") and (block.get("thinking") or block.get("text")):
                    out.append(RunEvent("thinking", {"text": block.get("thinking") or block.get("text")}))
                elif bt == "tool_use":
                    tid = str(block.get("id") or "")
                    tname = str(block.get("name") or "tool")
                    if tid:
                        tool_names[tid] = tname
                    out.append(RunEvent("tool_call", {"id": tid, "name": tname, "input": block.get("input") or {}}))
        return out, meta

    if et == "user":
        msg = ev.get("message") if isinstance(ev.get("message"), dict) else ev
        content = msg.get("content")
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_result":
                    tid = str(block.get("tool_use_id") or block.get("id") or "")
                    body = block.get("content")
                    if isinstance(body, list):
                        body = "\n".join((b.get("text", "") if isinstance(b, dict) else str(b)) for b in body)
                    out.append(
                        RunEvent(
                            "tool_result",
                            {
                                "id": tid,
                                "name": tool_names.get(tid),
                                "output": HarnessAdapter.truncate(body),
                                "is_error": bool(block.get("is_error")),
                            },
                        )
                    )
        return out, meta

    if et == "message":
        role = ev.get("role")
        content = ev.get("content")
        if isinstance(content, list):
            content = "".join(c.get("text", "") if isinstance(c, dict) else str(c) for c in content)
        if role == "assistant" and content:
            meta["last_text"] = content
            out.append(RunEvent("text", {"text": content}))
        return out, meta

    if et == "tool_use":
        tid = str(ev.get("id") or ev.get("tool_id") or "")
        tname = str(ev.get("name") or ev.get("tool_name") or "tool")
        if tid:
            tool_names[tid] = tname
        out.append(RunEvent("tool_call", {"id": tid, "name": tname, "input": ev.get("input") or ev.get("args") or ev.get("parameters") or {}}))
        return out, meta

    if et == "tool_result":
        tid = str(ev.get("id") or ev.get("tool_id") or "")
        body = ev.get("output") or ev.get("result") or ev.get("content") or ""
        out.append(
            RunEvent(
                "tool_result",
                {
                    "id": tid,
                    "name": ev.get("name") or ev.get("tool_name") or tool_names.get(tid),
                    "output": HarnessAdapter.truncate(body),
                    "is_error": bool(ev.get("is_error") or ev.get("error")),
                },
            )
        )
        return out, meta

    if et == "error":
        out.append(RunEvent("error", {"message": str(ev.get("message") or ev.get("error") or json.dumps(ev)[:300])}))
        return out, meta

    if et == "result":
        text = ev.get("result") or ev.get("response") or ""
        if text:
            meta["last_text"] = text
        if ev.get("session_id"):
            meta["session_id"] = ev["session_id"]
        usage = ev.get("usage") or ev.get("stats") or {}
        if isinstance(usage, dict) and usage:
            meta["usage"] = _extract_usage(usage)
        if ev.get("num_turns") is not None:
            meta["num_turns"] = ev.get("num_turns")
        if ev.get("total_cost_usd") is not None:
            meta["cost_usd"] = ev.get("total_cost_usd")
        meta["is_error"] = bool(ev.get("is_error"))
        return out, meta

    if et:
        out.append(RunEvent("status", {"message": et}))
    return out, meta


class QwenHarness(HarnessAdapter):
    name = "qwen"
    supports_resume = True

    def __init__(self, settings: Any):
        super().__init__(settings)
        self._proc: Optional[asyncio.subprocess.Process] = None

    def build_command(self, spec: RunSpec) -> tuple[list[str], dict[str, str]]:
        cli = find_qwen_cli()
        if not cli:
            raise RuntimeError("qwen CLI not found on PATH (npm install -g @qwen-code/qwen-code)")
        model = spec.resolved_model or spec.model
        args = [
            cli,
            "-o",
            "stream-json",
            "-m",
            model,
            "--approval-mode",
            "yolo" if spec.yolo else "auto-edit",
        ]
        if spec.resume_session_id:
            args += ["--resume", spec.resume_session_id]
        if spec.max_turns:
            args += ["--max-session-turns", str(spec.max_turns)]
        append = HEADLESS_SYSTEM_APPEND + (f"\n{spec.system_append}" if spec.system_append else "")
        args += ["--append-system-prompt", append]
        args += ["-p", "Follow the task given on stdin."]

        env = clean_env()
        if spec.via_pass:
            from ..config.pass_channel import pass_route_url

            env["OPENAI_API_KEY"] = self.settings.omni_pass.code
            env["OPENAI_BASE_URL"] = (spec.pass_base_url or pass_route_url(self.settings, "dispatch_openai")).strip().rstrip("/")
            env["QWEN_HOME"] = str(harness_home("qwen", "omni_pass"))
        else:
            cfg = self.settings.providers.qwen
            base_url = (getattr(cfg, "base_url", None) or _DEFAULT_QWEN_BASE_URL).strip().rstrip("/")
            env["OPENAI_API_KEY"] = cfg.api_key
            env["OPENAI_BASE_URL"] = base_url
            env["QWEN_HOME"] = str(harness_home("qwen"))
        env["OPENAI_MODEL"] = model
        env["QWEN_CODE_SUPPRESS_YOLO_WARNING"] = "1"
        env.pop("DASHSCOPE_API_KEY", None)
        env.pop("CLAUDE_CONFIG_DIR", None)
        return args, env

    async def start(self, spec: RunSpec) -> AsyncIterator[RunEvent]:
        try:
            args, env = self.build_command(spec)
        except RuntimeError as e:
            yield RunEvent("error", {"message": str(e)})
            return

        model = spec.resolved_model or spec.model
        session_id: Optional[str] = spec.resume_session_id
        emitted_start = False
        last_text = ""
        usage: dict[str, Any] = {"prompt_tokens": 0, "completion_tokens": 0, "cached_tokens": 0, "raw": {}}
        num_turns: Optional[int] = None
        is_error_flag = False
        tool_names: dict[str, str] = {}

        kw: dict[str, Any] = {}
        if os.name == "nt":
            kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)

        try:
            self._proc = await asyncio.create_subprocess_exec(
                *args,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
                cwd=spec.cwd or None,
                **kw,
            )
            assert self._proc.stdin and self._proc.stdout
            self._proc.stdin.write(spec.prompt.encode("utf-8"))
            await self._proc.stdin.drain()
            self._proc.stdin.close()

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
                events, meta = parse_qwen_event(ev, tool_names)
                if meta.get("session_id"):
                    session_id = str(meta["session_id"])
                if meta.get("last_text"):
                    last_text = str(meta["last_text"])
                if meta.get("usage"):
                    usage = meta["usage"]
                if meta.get("num_turns") is not None:
                    num_turns = int(meta["num_turns"])
                if meta.get("is_error"):
                    is_error_flag = True
                for item in events:
                    if item.type == "session_start":
                        emitted_start = True
                    yield item

            rc = await self._proc.wait()
            stderr = (await self._proc.stderr.read()).decode("utf-8", "replace") if self._proc.stderr else ""
            if self._cancelled:
                yield RunEvent("error", {"message": "cancelled"})
                return
            if not emitted_start:
                yield RunEvent("session_start", {"session_id": session_id, "model": model})
            yield RunEvent(
                "result",
                {
                    "text": last_text,
                    "usage": usage,
                    "cost_usd": catalog.estimate_text_cost(model, usage),
                    "num_turns": num_turns,
                    "session_id": session_id,
                    "is_error": is_error_flag or rc != 0,
                    "exit_code": rc,
                    "stderr": self.truncate(stderr, 2000) if rc != 0 else None,
                },
            )
        except Exception as e:
            logger.exception("qwen harness failed")
            yield RunEvent("error", {"message": f"{type(e).__name__}: {e}"})
        finally:
            self._proc = None

    async def cancel(self) -> None:
        await super().cancel()
        if self._proc and self._proc.returncode is None:
            try:
                self._proc.kill()
            except Exception:
                pass
