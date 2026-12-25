"""Subprocess streaming and project MCP connections for CLI providers."""
from __future__ import annotations

import asyncio
import json
import os
import signal
import sys
from collections.abc import AsyncIterator
from contextlib import suppress
from pathlib import Path
from typing import Any

from ...cli_adapter import CLIAdapter
from ..dispatcher import _message_plain_text, _serialize_cli_conversation

# ---------------------------------------------------------------------------
# Generic CLI subprocess driver
# ---------------------------------------------------------------------------

def _project_agent_config(raw: str, project_path: str, system: str) -> str:
    """One project-scoped entry. Only the named MCP server and agent are replaced."""
    config = json.loads(raw)
    if not isinstance(config, dict):
        raise ValueError("invalid config")
    mcp, agents = config.setdefault('mcp', {}), config.setdefault('agent', {})
    if not isinstance(mcp, dict) or not isinstance(agents, dict):
        raise ValueError("invalid config sections")
    mcp['openedit'] = {
        'type': 'local', 'command': [sys.executable, '-I', '-X', 'utf8', '-m', 'open_edit.mcp.server', '--project', project_path],
        'enabled': True,
    }
    agents['openedit'] = {
        'description': 'Video editor', 'mode': 'primary',
        'permission': {'*': 'deny', 'openedit_*': 'allow'},
        'prompt': system,
    }
    return json.dumps(config, ensure_ascii=False, separators=(',', ':'))


async def _stream_cli(
    adapter: CLIAdapter,
    model: str,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    system: str,
    session_id: str | None,
    project_path: str | None,
) -> AsyncIterator[dict]:
    """Generic subprocess driver for any CLIAdapter.

    Builds the prompt according to the provider's ``context_strategy``:
    session-backed adapters receive only the latest user turn; others
    receive a role-separated conversation transcript.

    Enforces ``adapter.default_timeout_s`` on the subprocess lifetime
    (R4 fix). On timeout, kills the process, yields an ``error`` event
    with a clear message, then a ``done`` event with stop_reason=error.
    """
    from ...providers import PROVIDERS

    strategy = "full_history"
    spec = PROVIDERS.get(adapter.name)
    if spec is not None:
        strategy = spec.context_strategy

    user_text = ""
    if strategy in ("native_session", "stateless"):
        for m in reversed(messages):
            if m.get("role") == "user":
                user_text = _message_plain_text(m)
                break
    else:
        try:
            user_text = _serialize_cli_conversation(messages)
        except ValueError as exc:
            yield {"type": "error", "message": str(exc)}
            yield {"type": "done", "stop_reason": "error"}
            return

    if not user_text:
        yield {"type": "error", "message": f"{adapter.name} provider: no user message found"}
        yield {"type": "done", "stop_reason": "error"}
        return

    sid = session_id or f"oe-{os.getpid()}"

    cmd = adapter.build_command(
        model=model,
        user_text=user_text,
        session_id=sid,
        system_prompt=system,
        project_path=project_path,
    )

    env = dict(os.environ)
    from ...runtimes.registry import get_expanded_path_env

    env['PATH'] = get_expanded_path_env()
    import open_edit
    pkg_root = str(Path(open_edit.__file__).resolve().parents[1])
    env["PYTHONPATH"] = (
        pkg_root + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    )
    if project_path:
        env["OPEN_EDIT_PROJECT"] = str(project_path)
    if adapter.name == 'opencode' and project_path:
        try:
            env['OPENCODE_CONFIG_CONTENT'] = _project_agent_config(
                env.get('OPENCODE_CONFIG_CONTENT') or '{}', str(project_path), system
            )
        except (ValueError, TypeError):
            # Never echo the host config (it can contain provider credentials),
            # nor discard the user's settings on a parse failure.
            yield {"type": "error", "message": "Invalid OpenCode configuration. Expected JSON objects for the configuration, mcp and agent sections."}
            yield {"type": "done", "stop_reason": "error"}
            return

    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
            cwd=project_path,
            start_new_session=os.name == 'posix',
            limit=65536,
        )
    except FileNotFoundError:
        yield {"type": "error", "message": f"{adapter.name} binary not found. Check the local runtime settings."}
        yield {"type": "done", "stop_reason": "error"}
        return

    loop = asyncio.get_running_loop()
    deadline = loop.time() + adapter.default_timeout_s

    async def drain_stderr() -> None:
        if proc.stderr is None:
            return
        # Drain the child without retaining or exposing stderr (may contain secrets).
        while await proc.stderr.read(65536):
            pass

    stderr_task = asyncio.create_task(drain_stderr())

    async def read_lines() -> AsyncIterator[bytes]:
        assert proc.stdout is not None
        buf = bytearray()
        max_line_bytes = 1_048_576
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise TimeoutError
            chunk = await asyncio.wait_for(proc.stdout.read(65536), timeout=remaining)
            if not chunk:
                if buf:
                    yield bytes(buf)
                return
            buf.extend(chunk)
            while (newline := buf.find(b"\n")) != -1:
                if newline > max_line_bytes:
                    raise ValueError("CLI output line exceeds the 1 MiB limit")
                yield bytes(buf[:newline + 1])
                del buf[:newline + 1]
            if len(buf) > max_line_bytes:
                raise ValueError("CLI output line exceeds the 1 MiB limit")

    stop_reason = "end_turn"
    try:
        async for ev in adapter.stream_events(read_lines()):
            if ev.get("type") == "error":
                stop_reason = "error"
            if ev.get("type") == "done":
                if stop_reason != "error":
                    stop_reason = ev.get("stop_reason", "end_turn")
                continue
            yield ev
        remaining = deadline - loop.time()
        if remaining <= 0:
            raise TimeoutError
        await asyncio.wait_for(proc.wait(), timeout=remaining)
        await asyncio.wait_for(asyncio.shield(stderr_task), timeout=max(0.01, deadline - loop.time()))
        if adapter.check_exit_status and proc.returncode != 0:
            yield {
                "type": "error",
                "message": f"{adapter.name} exited {proc.returncode}. Check the host configuration and project history before retrying.",
            }
            stop_reason = "error"
    except TimeoutError:
        yield {
            "type": "error",
            "message": f"{adapter.name} timeout: timed out after {adapter.default_timeout_s}s",
        }
        stop_reason = "error"
    except ValueError as exc:
        yield {"type": "error", "message": str(exc)}
        stop_reason = "error"
    finally:
        stderr_task.cancel()
        with suppress(asyncio.CancelledError):
            await stderr_task
        if proc.returncode is None:
            # Give the CLI time to close and reap its MCP subprocess.
            with suppress(ProcessLookupError):
                proc.terminate()
            try:
                await asyncio.wait_for(proc.communicate(), timeout=2)
            except TimeoutError:
                with suppress(ProcessLookupError):
                    if os.name == "posix":
                        os.killpg(proc.pid, signal.SIGKILL)
                    else:
                        proc.kill()
        # Drain both pipes after killing; otherwise Process.wait can hang on
        # buffered stdout during cancellation or an oversized output line.
        with suppress(TimeoutError):
            await asyncio.wait_for(proc.communicate(), timeout=5)
    yield {"type": "done", "stop_reason": stop_reason}
