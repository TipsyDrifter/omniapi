"""Kimi Code CLI harness via ``kimi --output-format stream-json -p …``.

Verified on ``@moonshot-ai/kimi-code`` v2.10.0 (2026-12-14):
- Auth MUST use the ``KIMI_MODEL_*`` env family (``KIMI_MODEL_NAME``,
  ``KIMI_MODEL_API_KEY``, ``KIMI_MODEL_BASE_URL``, ``KIMI_MODEL_PROVIDER_TYPE``);
  plain ``KIMI_API_KEY`` in shell env is ignored by Kimi Code CLI v2.
- ``-p`` / ``--prompt`` already runs in ``auto`` permission mode and MUST NOT
  be combined with ``--yolo``, ``--auto``, or ``--plan``.
- Working directory is passed via subprocess ``cwd`` (v2 has no ``--work-dir``).
- Session resume uses ``-S <session_id>``; config is isolated under
  ``KIMI_CODE_HOME = ~/.omniapi/harness/kimi``.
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

_DEFAULT_MOONSHOT_BASE_URL = "https://api.moonshot.ai/v1"


def find_kimi_cli() -> Optional[str]:
    home = Path.home()
    return which_cli("kimi", extra_dirs=(home / ".kimi-code" / "bin", home / ".local" / "bin"))


def _norm_usage(raw: dict[str, Any]) -> dict[str, Any]:
    prompt_t = raw.get("input_tokens") or raw.get("prompt_tokens") or 0
    cached_t = raw.get("cached_tokens") or raw.get("cache_read_input_tokens") or 0
    completion_t = raw.get("output_tokens") or raw.get("completion_tokens") or 0
    return {
        "prompt_tokens": int(prompt_t),
        "completion_tokens": int(completion_t),
        "cached_tokens": int(cached_t),
        "raw": raw,
    }


def parse_kimi_event(ev: dict[str, Any], tool_names: dict[str, str]) -> tuple[list[RunEvent], dict[str, Any]]:
    """Translate one Kimi Code ``stream-json`` JSONL event into canonical RunEvents."""
    out: list[RunEvent] = []
    meta: dict[str, Any] = {}
    et = str(ev.get("type") or "")

    # Session metadata can live on a top-level `session` object or `session_id` field
    sess = ev.get("session")
    if isinstance(sess, dict) and (sess.get("id") or sess.get("session_id")):
        meta["session_id"] = sess.get("id") or sess.get("session_id")
    elif ev.get("session_id"):
        meta["session_id"] = ev["session_id"]

    if et in ("init", "session", "session_start", "system"):
        if et != "system" or ev.get("subtype") == "init":
            out.append(RunEvent("session_start", {"session_id": meta.get("session_id"), "model": ev.get("model")}))
        elif ev.get("subtype"):
            out.append(RunEvent("status", {"message": str(ev.get("subtype"))}))
        return out, meta

    if et in ("text", "assistant_text"):
        txt = str(ev.get("text") or ev.get("content") or "")
        if txt:
            meta["last_text"] = txt
            out.append(RunEvent("text", {"text": txt}))
        return out, meta

    if et in ("thinking", "reasoning"):
        txt = str(ev.get("thinking") or ev.get("text") or ev.get("content") or "")
        if txt:
            out.append(RunEvent("thinking", {"text": txt}))
        return out, meta

    if et in ("assistant", "message"):
        msg = ev.get("message") if isinstance(ev.get("message"), dict) else ev
        role = msg.get("role") or ("assistant" if et == "assistant" else None)
        if role == "tool":
            tid = str(msg.get("tool_call_id") or msg.get("id") or "")
            out.append(
                RunEvent(
                    "tool_result",
                    {
                        "id": tid,
                        "name": msg.get("name") or tool_names.get(tid),
                        "output": HarnessAdapter.truncate(msg.get("content") or msg.get("output") or ""),
                        "is_error": bool(msg.get("is_error") or msg.get("error")),
                    },
                )
            )
            return out, meta
        if msg.get("reasoning_content"):
            out.append(RunEvent("thinking", {"text": str(msg["reasoning_content"])}))
        content = msg.get("content")
        if isinstance(content, str) and content and role in (None, "assistant"):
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
                elif bt in ("tool_use", "tool_call"):
                    tid = str(block.get("id") or "")
                    tname = str(block.get("name") or "tool")
                    if tid:
                        tool_names[tid] = tname
                    out.append(RunEvent("tool_call", {"id": tid, "name": tname, "input": block.get("input") or block.get("arguments") or {}}))
        for tc in msg.get("tool_calls") or []:
            if not isinstance(tc, dict):
                continue
            fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
            tid = str(tc.get("id") or "")
            tname = str(fn.get("name") or tc.get("name") or "tool")
            raw_args = fn.get("arguments") if "arguments" in fn else tc.get("input")
            if isinstance(raw_args, str):
                try:
                    raw_args = json.loads(raw_args)
                except json.JSONDecodeError:
                    raw_args = {"raw": raw_args}
            if tid:
                tool_names[tid] = tname
            out.append(RunEvent("tool_call", {"id": tid, "name": tname, "input": raw_args or {}}))
        return out, meta

    if et in ("tool_call", "tool_use"):
        tid = str(ev.get("id") or ev.get("tool_call_id") or "")
        tname = str(ev.get("name") or ev.get("tool_name") or "tool")
        if tid:
            tool_names[tid] = tname
        out.append(RunEvent("tool_call", {"id": tid, "name": tname, "input": ev.get("input") or ev.get("arguments") or {}}))
        return out, meta

    if et == "tool_result":
        tid = str(ev.get("id") or ev.get("tool_call_id") or ev.get("tool_use_id") or "")
        body = ev.get("output") or ev.get("result") or ev.get("content") or ""
        out.append(
            RunEvent(
                "tool_result",
                {
                    "id": tid,
                    "name": ev.get("name") or tool_names.get(tid),
                    "output": HarnessAdapter.truncate(body),
                    "is_error": bool(ev.get("is_error") or ev.get("error")),
                },
            )
        )
        return out, meta

    if et == "usage":
        u = ev.get("usage") if isinstance(ev.get("usage"), dict) else ev
        meta["usage"] = _norm_usage(u)
        return out, meta

    if et in ("result", "done", "end"):
        txt = ev.get("result") or ev.get("text") or ev.get("response") or ""
        if txt:
            meta["last_text"] = str(txt)
        u = ev.get("usage") or ev.get("stats")
        if isinstance(u, dict) and u:
            meta["usage"] = _norm_usage(u)
        if ev.get("is_error"):
            meta["is_error"] = True
        return out, meta

    if et == "error":
        out.append(RunEvent("error", {"message": str(ev.get("message") or ev.get("error") or json.dumps(ev)[:300])}))
        return out, meta

    if et:
        out.append(RunEvent("status", {"message": et}))
    return out, meta


class KimiHarness(HarnessAdapter):
    name = "kimi"
    supports_resume = True

    def __init__(self, settings: Any):
        super().__init__(settings)
        self._proc: Optional[asyncio.subprocess.Process] = None

    def build_command(self, spec: RunSpec) -> tuple[list[str], dict[str, str]]:
        cli = find_kimi_cli()
        if not cli:
            raise RuntimeError("kimi CLI not found on PATH (irm https://code.kimi.com/kimi-code/install.ps1 | iex)")
        model = spec.resolved_model or spec.model
        prompt = spec.prompt
        if spec.system_append or not spec.resume_session_id:
            prompt = f"{HEADLESS_SYSTEM_APPEND}\n{spec.system_append or ''}\n\n任務：\n{spec.prompt}"

        # Note: -p already runs in auto mode; passing --yolo / --auto with -p is rejected by kimi v2.
        args = [cli, "--output-format", "stream-json", "-m", model]
        if spec.resume_session_id:
            args += ["-S", spec.resume_session_id]
        args += ["-p", prompt]

        env = clean_env()
        env["KIMI_MODEL_NAME"] = model
        if spec.via_pass:
            from ..config.pass_channel import pass_route_url

            env["KIMI_MODEL_API_KEY"] = self.settings.omni_pass.code
            env["KIMI_MODEL_BASE_URL"] = (spec.pass_base_url or pass_route_url(self.settings, "dispatch_openai")).strip().rstrip("/")
            env["KIMI_MODEL_PROVIDER_TYPE"] = "openai_legacy"
            env["KIMI_CODE_HOME"] = str(harness_home("kimi", "omni_pass"))
        else:
            cfg = self.settings.providers.moonshot
            base_url = (getattr(cfg, "base_url", None) or _DEFAULT_MOONSHOT_BASE_URL).strip().rstrip("/")
            env["KIMI_MODEL_API_KEY"] = cfg.api_key
            env["KIMI_MODEL_BASE_URL"] = base_url
            env["KIMI_MODEL_PROVIDER_TYPE"] = "kimi"
            env["KIMI_CODE_HOME"] = str(harness_home("kimi"))
        env["KIMI_CODE_TRUST_WORKSPACE"] = "1"
        env["KIMI_CODE_NO_AUTO_UPDATE"] = "1"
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
                events, meta = parse_kimi_event(ev, tool_names)
                if meta.get("session_id"):
                    session_id = str(meta["session_id"])
                if meta.get("last_text"):
                    last_text = str(meta["last_text"])
                if meta.get("usage"):
                    usage = meta["usage"]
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
                    "session_id": session_id,
                    "is_error": is_error_flag or rc != 0,
                    "exit_code": rc,
                    "stderr": self.truncate(stderr, 2000) if rc != 0 else None,
                },
            )
        except Exception as e:
            logger.exception("kimi harness failed")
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
