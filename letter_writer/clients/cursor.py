"""Cursor agent CLI (``cursor-agent -p``) running Grok, billed to the host user's Cursor subscription.

Like :mod:`claude_code`, only the opportunity batch uses it, from an empty temp directory, without
``--force`` (the agent cannot change files). The CLI has no system-prompt or JSON-schema flag: the
system prompt heads the prompt, and a schema becomes an instruction whose JSON answer is cut out
of the reply. Prices in ``cursor.json`` are 0: this is not API spend.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from .base import BaseClient, ModelRole, merge_system_cache_prefix_into_system
from .claude_code import Runner, parse_result, run_cli, schema_from_response_format, subprocess_env
from .model_override import apply_model_override_thinking

logger = logging.getLogger(__name__)


class CursorError(RuntimeError):
    """``cursor-agent -p`` failed, timed out, or returned no usable output."""


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name) or default)
    except ValueError:
        return default


TIMEOUT_S = _env_float("LW_CURSOR_TIMEOUT_S", 300.0)
UNAVAILABLE_RETRY_S = 30.0
# Written as the temp workspace's .cursor/cli.json: deny beats any allow in ~/.cursor/cli-config.json,
# so a prompt-injected job text cannot run commands, touch files, fetch URLs or call MCP servers.
LOCKDOWN = {"permissions": {"allow": [], "deny": ["Shell(*)", "Read(**)", "Write(**)", "WebFetch(*)", "Mcp(*:*)"]}}
_SEMAPHORE = threading.BoundedSemaphore(max(1, int(_env_float("LW_CURSOR_CONCURRENCY", 2))))


def cursor_binary() -> Optional[str]:
    """Path of the Cursor agent CLI (``LW_CURSOR_BIN`` overrides; it installs as ``cursor-agent``
    and newer versions also as ``agent``), or None when it is not installed."""
    explicit = os.environ.get("LW_CURSOR_BIN")
    if explicit:
        return shutil.which(explicit)
    return shutil.which("cursor-agent") or shutil.which("agent")


def build_prompt(system: str, user_messages: List[str], schema: Optional[Dict[str, Any]]) -> str:
    parts = [f"<instructions>\n{system}\n</instructions>"] if system.strip() else []
    parts += [m for m in user_messages if m]
    if schema is not None:
        parts.append(
            "Answer with only one JSON object matching this JSON Schema, no other text:\n"
            + json.dumps(schema, ensure_ascii=False)
        )
    return "\n\n".join(parts)


def json_answer(text: str) -> str:
    """The JSON object in a reply that may wrap it in prose or a code fence."""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise CursorError(f"cursor-agent returned no JSON object: {text[:300]!r}")
    return text[start : end + 1]


class CursorClient(BaseClient):
    def __init__(self, runner: Optional[Runner] = None) -> None:
        super().__init__()
        self._runner: Runner = runner or run_cli

    def _run_once(self, binary: str, model: str, prompt: str):
        with tempfile.TemporaryDirectory(prefix="lw-cursor-") as cwd, _SEMAPHORE:
            Path(cwd, ".cursor").mkdir()
            Path(cwd, ".cursor", "cli.json").write_text(json.dumps(LOCKDOWN), encoding="utf-8")
            # ask = read-only mode; --trust only trusts this empty temp dir (else "Workspace Trust Required").
            argv = [binary, "-p", "--output-format", "json", "--model", model, "--mode", "ask", "--trust", "--workspace", cwd]
            if os.name != "nt":  # the sandbox exists only on macOS and Linux; Windows relies on LOCKDOWN
                argv += ["--sandbox", "enabled"]
            return self._runner(argv, prompt, TIMEOUT_S, cwd, subprocess_env())

    def call(
        self,
        model_role: ModelRole | str,
        system: str,
        user_messages: List[str],
        search: bool = False,
        response_format: Optional[Dict[str, Any]] = None,
        cache_prefix: Optional[str] = None,
        system_cache_prefix: Optional[str] = None,
        prompt_cache_key: Optional[str] = None,
    ) -> str:
        _ = prompt_cache_key, search  # shortcut: no web search through the CLI; the batch researches with an API vendor
        model_role = self.resolve_effective_model_role(model_role)
        if isinstance(model_role, str):
            model, _cfg = apply_model_override_thinking("cursor", model_role)
        else:
            model = self.get_model_for_role(model_role)
        system_prompt = merge_system_cache_prefix_into_system(system, system_cache_prefix)
        schema = schema_from_response_format(response_format)
        # shortcut: the prompt goes in on stdin (argv is capped at 32K chars on Windows); check
        # this against the installed CLI if it ever answers as if it got no prompt.
        prompt = build_prompt(system_prompt, [cache_prefix or ""] + list(user_messages or []), schema)
        binary = cursor_binary()
        if not binary:
            raise CursorError("The Cursor agent CLI is not installed on this machine (set LW_CURSOR_BIN or install cursor-agent).")
        logger.info("[cursor] model=%s schema=%s", model, schema is not None)
        try:
            code, out, err = self._run_once(binary, model, prompt)
            if code != 0 and not (out or "").strip() and "[unavailable]" in (err or ""):
                # Cursor's server is briefly unavailable (seen on parallel jobs): one more try.
                logger.warning("[cursor] %s unavailable; retrying in %ss", model, UNAVAILABLE_RETRY_S)
                time.sleep(UNAVAILABLE_RETRY_S)
                code, out, err = self._run_once(binary, model, prompt)
            fallback =((self.config.get("models") or {}).get(model) or {}).get("fallback")
            if code != 0 and not (out or "").strip() and "resource_exhausted" in (err or "") and fallback:
                logger.warning("[cursor] %s is exhausted on this plan; falling back to %s", model, fallback)
                model = fallback
                code, out, err = self._run_once(binary, model, prompt)
            if code != 0 and not (out or "").strip():
                raise CursorError(f"cursor-agent exited with {code}: {(err or '').strip()[:500]}")
            text, _result = parse_result(out, structured=False)
            if schema is not None:
                text = json_answer(text)
        except Exception as exc:
            self._record_llm_io(model=model, system=system_prompt, user_messages=user_messages, search=search, response_format=response_format, error=str(exc))
            if isinstance(exc, CursorError):
                raise
            # parse_result is shared with Claude Code and names its CLI in the message.
            raise CursorError(str(exc).replace("claude -p", "cursor-agent")) from exc
        self.track_cost(model, 0, 0)
        self._record_llm_io(model=model, system=system_prompt, user_messages=user_messages, search=search, response_format=response_format, output_text=text)
        return text
