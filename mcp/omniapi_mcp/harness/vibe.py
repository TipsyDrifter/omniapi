"""Mistral Vibe CLI harness via ``vibe --output streaming --prompt-file …``.

Verified on ``mistral-vibe`` v3.2.3 (2026-12-14):
- Native Windows support (Python launcher + prebuilt Rust ``vibe-rs``).
- Auth via ``MISTRAL_API_KEY``; custom ``base_url`` is configured via an
  isolated ``VIBE_HOME/config.toml`` under ``~/.omniapi/harness/vibe``
  (Mistral Vibe does not read ``MISTRAL_BASE_URL`` from shell env).
- ``--model`` is only valid for new sessions (rejected alongside ``--resume``).
- Permissions: ``--approval-policy accept-edits`` by default, ``--auto-approve``
  when ``spec.yolo`` is True, plus ``--trust`` for headless directories.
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

_DEFAULT_MISTRAL_BASE_URL = "https://api.mistral.ai/v1"


def find_vibe_cli() -> Optional[str]:
    home = Path.home()
    return which_cli("vibe", extra_dirs=(home / ".local" / "bin",))


def _prepare_vibe_home(base_url: str, model: str, *, subdir: Optional[str] = None) -> Path:
    """Write a minimal isolated ``config.toml`` so custom base URLs work cleanly
    without touching the user's own ``~/.vibe/config.toml``."""
    vdir = harness_home("vibe", subdir) if subdir else harness_home("vibe")
    safe_base = base_url.replace("\\", "\\\\").replace('"', '\\"')
    safe_model = model.replace("\\", "\\\\").replace('"', '\\"')
    toml_text = (
        f'active_model = "{safe_model}"\n\n'
        "[[providers]]\n"
        'name = "mistral"\n'
        f'api_base = "{safe_base}"\n'
        'api_key_env_var = "MISTRAL_API_KEY"\n'
        'api_style = "openai"\n'
        'backend = "mistral"\n\n'
        "[[models]]\n"
        f'name = "{safe_model}"\n'
        'provider = "mistral"\n'
        f'alias = "{safe_model}"\n'
    )
    (vdir / "config.toml").write_text(toml_text, encoding="utf-8")
    return vdir


def parse_vibe_event(ev: dict[str, Any], tool_names: dict[str, str]) -> tuple[list[RunEvent], dict[str, Any]]:
    """Translate one Mistral Vibe ``--output streaming`` NDJSON line into RunEvents."""
    out: list[RunEvent] = []
    meta: dict[str, Any] = {}

    if ev.get("session_id"):
        meta["session_id"] = ev["session_id"]

    role = ev.get("role")
    et = str(ev.get("type") or "")

    # Message-per-line streaming format (primary programmatic format of mistral-vibe)
    if role == "assistant":
        reasoning = ev.get("reasoning_content") or ev.get("thinking")
        if reasoning:
            out.append(RunEvent("thinking", {"text": str(reasoning)}))
        content = ev.get("content")
        if isinstance(content, list):
            content = "".join(c.get("text", "") if isinstance(c, dict) else str(c) for c in content)
        if content:
            meta["last_text"] = str(content)
            out.append(RunEvent("text", {"text": str(content)}))
        for tc in ev.get("tool_calls") or []:
            if not isinstance(tc, dict):
                continue
            fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
            tid = str(tc.get("id") or "")
            tname = str(fn.get("name") or tc.get("name") or "tool")
            raw_args = fn.get("arguments") if "arguments" in fn else tc.get("arguments") or tc.get("input")
            if isinstance(raw_args, str):
                try:
                    raw_args = json.loads(raw_args)
                except json.JSONDecodeError:
                    raw_args = {"raw": raw_args}
            if tid:
                tool_names[tid] = tname
            out.append(RunEvent("tool_call", {"id": tid, "name": tname, "input": raw_args or {}}))
        if isinstance(ev.get("usage"), dict):
            u = ev["usage"]
            meta["usage"] = {
                "prompt_tokens": int(u.get("prompt_tokens") or u.get("input_tokens") or 0),
                "completion_tokens": int(u.get("completion_tokens") or u.get("output_tokens") or 0),
                "cached_tokens": int(u.get("cached_tokens") or 0),
                "raw": u,
            }
        return out, meta

    if role == "tool":
        tid = str(ev.get("tool_call_id") or ev.get("id") or "")
        out.append(
            RunEvent(
                "tool_result",
                {
                    "id": tid,
                    "name": ev.get("name") or tool_names.get(tid),
                    "output": HarnessAdapter.truncate(ev.get("content") or ev.get("output") or ""),
                    "is_error": bool(ev.get("is_error") or ev.get("error")),
                },
            )
        )
        return out, meta

    if et == "error":
        out.append(RunEvent("error", {"message": str(ev.get("message") or ev.get("error") or json.dumps(ev)[:300])}))
        return out, meta

    if et in ("result", "done", "stats") or isinstance(ev.get("usage"), dict):
        u = ev.get("usage") or ev.get("stats")
        if isinstance(u, dict) and u:
            meta["usage"] = {
                "prompt_tokens": int(u.get("prompt_tokens") or u.get("input_tokens") or 0),
                "completion_tokens": int(u.get("completion_tokens") or u.get("output_tokens") or 0),
                "cached_tokens": int(u.get("cached_tokens") or 0),
                "raw": u,
            }
        if ev.get("text") or ev.get("result"):
            meta["last_text"] = str(ev.get("text") or ev.get("result"))
        return out, meta

    if et:
        out.append(RunEvent("status", {"message": et}))
    return out, meta


class VibeHarness(HarnessAdapter):
    name = "vibe"
    supports_resume = True

    def __init__(self, settings: Any):
        super().__init__(settings)
        self._proc: Optional[asyncio.subprocess.Process] = None

    def build_command(self, spec: RunSpec, *, prompt_file: str) -> tuple[list[str], dict[str, str], str]:
        cli = find_vibe_cli()
        if not cli:
            raise RuntimeError("vibe CLI not found on PATH (uv tool install mistral-vibe)")
        model = spec.resolved_model or spec.model
        session_id = spec.resume_session_id or str(uuid.uuid4())
        args = [cli, "--output", "streaming", "--trust"]
        if spec.yolo:
            args += ["--auto-approve"]
        else:
            args += ["--approval-policy", "accept-edits"]
        if spec.cwd:
            args += ["--workdir", spec.cwd]
        if spec.resume_session_id:
            # --model cannot be combined with --resume in mistral-vibe
            args += ["--resume", spec.resume_session_id]
        else:
            args += ["--session-id", session_id, "--model", model]
        if spec.max_turns:
            args += ["--max-turns", str(spec.max_turns)]
        args += ["--prompt-file", prompt_file]

        if spec.via_pass:
            from ..config.pass_channel import pass_route_url

            base_url = (spec.pass_base_url or pass_route_url(self.settings, "dispatch_openai")).strip().rstrip("/")
            vibe_home = _prepare_vibe_home(base_url, model, subdir="omni_pass")
            api_key = self.settings.omni_pass.code
        else:
            cfg = self.settings.providers.mistral
            base_url = (getattr(cfg, "base_url", None) or _DEFAULT_MISTRAL_BASE_URL).strip().rstrip("/")
            vibe_home = _prepare_vibe_home(base_url, model)
            api_key = cfg.api_key
        env = clean_env()
        env["MISTRAL_API_KEY"] = api_key
        env["VIBE_HOME"] = str(vibe_home)
        if spec.cwd:
            env["VIBE_CWD"] = spec.cwd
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
                prefix="omniapi-vibe-",
                dir=str(harness_home("vibe")),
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
                events, meta = parse_vibe_event(ev, tool_names)
                if meta.get("session_id"):
                    session_id = str(meta["session_id"])
                if meta.get("last_text"):
                    last_text = str(meta["last_text"])
                if meta.get("usage"):
                    u = meta["usage"]
                    usage["prompt_tokens"] += int(u.get("prompt_tokens") or 0)
                    usage["completion_tokens"] += int(u.get("completion_tokens") or 0)
                    usage["cached_tokens"] += int(u.get("cached_tokens") or 0)
                    usage["raw"] = u.get("raw") or u
                for item in events:
                    yield item

            rc = await self._proc.wait()
            stderr = (await self._proc.stderr.read()).decode("utf-8", "replace") if self._proc.stderr else ""
            if self._cancelled:
                yield RunEvent("error", {"message": "cancelled"})
                return
            yield RunEvent(
                "result",
                {
                    "text": last_text,
                    "usage": usage,
                    "cost_usd": catalog.estimate_text_cost(model, usage),
                    "session_id": session_id,
                    "is_error": rc != 0,
                    "exit_code": rc,
                    "stderr": self.truncate(stderr, 2000) if rc != 0 else None,
                },
            )
        except Exception as e:
            logger.exception("vibe harness failed")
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
