"""Public entry point: ``stream_chat`` (async generator) + CLI conversation
serialization helpers.

The dispatcher is provider-agnostic: every provider exposes a
``spec.stream(messages, tools, system, model, session_id=..., project_path=...)``
callable in ``providers.py`` (SDK streams take the 4 positional args; CLI
streams are name-bound closures that resolve their own adapter).  The only
transport-level distinction is SDK vs CLI, never a per-provider name.
"""
from __future__ import annotations

import asyncio
import json
import os
from collections import deque
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from .events import StreamEvent
from .keys import MissingProviderKey, _provider, turn_provider

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

_CLI_HISTORY_CHAR_BUDGET = 32_000


def _message_plain_text(message: dict[str, Any]) -> str:
    """Extract plain text from a chat message content field."""
    content = message.get("content")
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for blk in content:
            if isinstance(blk, dict) and blk.get("type") == "text":
                text = blk.get("text", "")
                if isinstance(text, str) and text.strip():
                    parts.append(text.strip())
            elif isinstance(blk, str) and blk.strip():
                parts.append(blk.strip())
        return "\n".join(parts)
    return ""


# Plateau: reuse the same clip budget the role:"tool" branch had.
_TOOL_RESULT_CLIP = 2_000


def _clip_tool_text(text: str) -> str:
    if len(text) > _TOOL_RESULT_CLIP:
        return text[:_TOOL_RESULT_CLIP] + " ... [truncated]"
    return text


def _tool_content_plain(block_content: Any) -> str:
    """Render a ``tool_result`` block's content as bounded plain text.

    The durable history stores the serialized result text (image blocks were
    already replaced by markers at append time); string or text-part content
    passes through. Result dicts — only present in live pre-append history —
    re-serialize; frame/marker lists stay textual. Nothing base64-shaped is
    ever reproduced because the serializer runs below ``_make_slim_history``.
    """
    if isinstance(block_content, str):
        return _clip_tool_text(block_content)
    if isinstance(block_content, list):
        texts: list[str] = []
        for blk in block_content:
            if isinstance(blk, dict) and blk.get("type") == "text" and isinstance(blk.get("text"), str):
                texts.append(blk["text"])
        return _clip_tool_text("\n".join(texts))
    if block_content is not None:
        return _clip_tool_text(json.dumps(block_content, default=str))
    return ""


def _tool_name_map(messages: list[dict[str, Any]]) -> dict[str, str]:
    """Build ``tool_use_id -> tool name`` from every assistant tool_use block."""
    names: dict[str, str] = {}
    for message in messages:
        if message.get("role") != "assistant":
            continue
        content = message.get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if (
                isinstance(block, dict)
                and block.get("type") == "tool_use"
                and block.get("id")
                and block.get("name")
            ):
                names[block["id"]] = block["name"]
    return names


def _serialize_cli_conversation(
    messages: list[dict[str, Any]],
    *,
    char_budget: int = _CLI_HISTORY_CHAR_BUDGET,
) -> str:
    """Serialize role-separated turns for CLI adapters without sessions.

    Oldest turns are dropped first when the transcript exceeds
    ``char_budget``. Tool activity is preserved as bounded provenance so a
    chat-only model switched mid-conversation still sees what was called,
    with what input, and what the result was:

    - ``tool_use`` blocks render as ``[assistant tool_call: <name> <json>]``
      (in block order);
    - ``tool_result`` blocks render as ``[tool result for <name> (<id>)]``
      followed by the (clipped) result text.
    """
    tool_names = _tool_name_map(messages)
    # Keep a bounded rolling suffix. Repeatedly summing a list and deleting
    # from its front made long conversations quadratic on every model turn.
    if char_budget < 1:
        raise ValueError("CLI history budget must be positive.")
    parts: deque[str] = deque()
    size = 0

    def add(text: str) -> None:
        nonlocal size
        size += len(text) + (2 if parts else 0)
        parts.append(text)
        while len(parts) > 1 and size > char_budget:
            size -= len(parts.popleft()) + 2

    for message in messages:
        role = message.get("role")
        if role == "system":
            continue
        content = message.get("content")
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    name = block.get("name") or "tool"
                    input_json = json.dumps(block.get("input", {}), default=str)
                    if len(input_json) > _TOOL_RESULT_CLIP:
                        input_json = input_json[:_TOOL_RESULT_CLIP] + " ... [truncated]"
                    add(f"[assistant tool_call: {name} {input_json}]")
                elif isinstance(block, dict) and block.get("type") == "tool_result":
                    tool_use_id = block.get("tool_use_id") or ""
                    name = tool_names.get(tool_use_id, "unknown tool")
                    result_text = _tool_content_plain(block.get("content"))
                    if result_text:
                        add(f"[tool result for {name} ({tool_use_id})]\n{result_text}")
        text = _message_plain_text(message)
        if role == "tool":
            name = message.get("name") or message.get("tool_name") or "tool"
            if not text:
                result = message.get("content") or message.get("result")
                if result is not None and not isinstance(result, (str, list)):
                    text = json.dumps(result, ensure_ascii=False)[:2_000]
            if text:
                add(f"[tool:{name}]\n{text}")
            continue
        if role not in ("user", "assistant") or not text:
            continue
        add(f"[{role}]\n{text}")

    if size > char_budget:
        # Do not silently drop the current request or act on a chopped instruction.
        raise ValueError("The latest CLI turn exceeds the conversation limit. Split the request into shorter turns.")
    return "\n\n".join(parts)


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

async def stream_chat(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    system: str,
    session_id: str | None = None,
    project_path: str | None = None,
) -> AsyncIterator[StreamEvent]:
    """Stream an LLM response as a sequence of :class:`StreamEvent`.

    ``messages`` is the standard Anthropic messages list. ``tools`` is the
    Anthropic tools spec (list of ``{"name", "description", "input_schema"}``
    dicts). ``system`` is the system prompt. ``session_id`` identifies the
    conversation; ``project_path`` resolves optional per-project chat settings.

    The function is an async generator — callers iterate it with
    ``async for event in stream_chat(...):``.

    Tool inputs are accumulated from ``input_json_delta`` events and only
    emitted once the block is closed (so callers receive one fully-formed
    ``tool_use`` event per tool call, not a stream of partial JSON).

    v1.7: when ``project_path`` is provided and contains a
    ``.open_edit/config.toml`` with an ``[llm]`` table, the per-project
    provider + model override the env vars (``OPEN_EDIT_LLM_PROVIDER``
    and ``OPEN_EDIT_LLM_MODEL``) for the duration of this call. This is
    what makes the provider+model selection bar in the chat UI
    functional: the PUT endpoint writes to the per-project config and
    the next chat turn picks up the change.

    Provider-level misconfiguration (missing API key, unknown provider,
    missing SDK) is caught here and surfaced as a single
    ``{"type": "error", "message": "..."}`` event so the user sees the
    real cause, not a wrapped ``RuntimeError`` or ``ModuleNotFoundError``.
    """
    # Resolve the pair once, rather than reading the file once for the
    # provider and again for the model. Never silently switch destinations
    # after the loop has selected its chat-only/native/SDK permissions.
    provider = _provider()
    project_model = None
    if project_path is not None and (Path(project_path) / ".open_edit" / "config.toml").is_file():
        try:
            from ..llm_config import load_llm_config
            config = load_llm_config(Path(project_path))
            provider, project_model = config.provider, config.model
        except Exception:
            yield {"type": "error", "message": "Invalid project provider configuration. Update it before sending chat."}
            return
    if turn_provider.get() not in (None, provider):
        yield {"type": "error", "message": "The project provider changed during this turn. Start a new turn to use it."}
        return
    try:
        from ..providers import resolve_provider
        spec = resolve_provider(provider)
    except KeyError as exc:
        yield {"type": "error", "message": str(exc)}
        return

    model = project_model or os.environ.get("OPEN_EDIT_LLM_MODEL", "").strip() or spec.default_model

    # A native host can already have changed the project before its first stdout event.
    max_retries = 0 if spec.transport == "cli" else 2
    for attempt in range(max_retries + 1):
        events_yielded = 0
        try:
            if spec.transport == "cli":
                # CLI streams are name-bound closures from providers.py;
                # the adapter is resolved there.
                async for ev in spec.stream(
                    messages, tools, system, model,
                    session_id=session_id, project_path=project_path,
                ):
                    events_yielded += 1
                    yield ev
            else:
                async for ev in spec.stream(
                    messages, tools, system, model,
                ):
                    events_yielded += 1
                    yield ev
            break
        except (ConnectionError, TimeoutError, OSError):
            if attempt < max_retries and events_yielded == 0:
                await asyncio.sleep(0.2 * (2 ** attempt))
                continue
            yield {"type": "error", "message": f"{spec.name} connection failed. Check network availability and the last project revision before retrying."}
            return
        except MissingProviderKey as exc:
            yield {"type": "error", "message": str(exc)}
            return
        except ImportError:
            msg = getattr(spec, "missing_error", None) or "The optional provider dependency is missing."
            yield {"type": "error", "message": msg}
            return
        except Exception as exc:
            exc_str = str(exc).lower()
            is_transient = (
                "connection" in exc_str or "timeout" in exc_str or "network" in exc_str or
                exc.__class__.__name__ in ("APIConnectionError", "NetworkError", "TimeoutException", "ConnectTimeout", "ReadTimeout")
            )
            if is_transient and attempt < max_retries and events_yielded == 0:
                await asyncio.sleep(0.2 * (2 ** attempt))
                continue

            # SDK/CLI exception text and raw tracebacks may include request
            # bodies and credential-bearing headers. Report a safe category.
            status = getattr(exc, "status_code", None)
            hint = {401: "authentication failed", 403: "permission denied",
                    429: "rate or usage limit reached"}.get(status) if type(status) is int else None
            yield {"type": "error", "message": f"{spec.name}: {hint or 'provider request failed'}. Check provider settings before retrying."}
            return
