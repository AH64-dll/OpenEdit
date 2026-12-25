"""The agent loop: ``run_agent_turn``.

Runs SDK tool loops and native CLI editing turns. Patchable seams
(``stream_chat``, ``_execute_tool``, ``effective_provider``,
``_resolve_project_path``) are looked up through the package
namespace so tests that patch ``open_edit.serve.agent`` observe
their replacements.
"""
from __future__ import annotations

import asyncio
import inspect
import json
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any, Literal, TypedDict

from open_edit.kernel.tool_executor import (
    execute_tool as _execute_agent_tool,
)
from open_edit.kernel.tool_executor import (
    execute_trigger_render as _execute_trigger_render,
)
from open_edit.kernel.tool_schemas import TOOL_BY_NAME, TOOL_SCHEMAS
from open_edit.serve import agent as _agent_pkg

from .. import visual_verify
from ..llm import _coerce_event
from ..llm.keys import turn_provider
from ..providers import resolve_provider
from ..result_capper import cap_tool_result
from ..serve_env import get_visual_verify_config
from .cost_sidecar import (
    _SOURCE_PRIORITY,
    _load_cost_state,
    accumulate_usage,
    emit_cost_update,
)
from .history_store import (
    _build_tool_result_message,
    _make_slim_history,
)
from .prompts import _build_system_prompt
from .verify_stage import _build_verification_result, _maybe_verify_render


# ---------------------------------------------------------------------------
# Event types
# ---------------------------------------------------------------------------
class AgentEvent(TypedDict, total=False):
    """One event yielded by ``run_agent_turn``.

    Variants:
    - ``{"type": "text", "text": "..."}``  — assistant text delta
    - ``{"type": "tool_start", "name": "...", "input": {...}}``
    - ``{"type": "tool_result", "name": "...", "result": {...}}``
    - ``{"type": "render", "path": "...", "mode": "proxy"|"final"}``
    - ``{"type": "error", "message": "..."}``
    - ``{"type": "done", "stop_reason": "..."}``  — terminal event
    - ``{"type": "cost_update", "turn_tokens", "turn_cost_usd",
         "session_cost_usd", "source"}``  — v1.4 P1-3, emitted
      AFTER the terminal ``done`` once per turn.
    """
    type: Literal[
        "text", "tool_start", "tool_result", "render",
        "error", "done", "cost_update",
        "verification_started", "verification_result",
    ]
# ---------------------------------------------------------------------------
# Tool execution
# ---------------------------------------------------------------------------

async def _execute_tool(
    name: str, args: dict[str, Any], project_path: Path,
    command_id: str | None = None,
) -> dict[str, Any]:
    """Dispatch a tool call. ``trigger_render`` is server-side; the rest
    live in ``open_edit.agent.tools``.
    """
    if name not in TOOL_BY_NAME:
        return {"status": "error", "error_code": "unknown_tool",
                "error": "This tool is not offered on this connection. Use query_project describe."}
    if name == "trigger_render":
        res = _execute_trigger_render(args, project_path, command_id=command_id)
        if inspect.isawaitable(res):
            return await res
        return res
    res = _execute_agent_tool(name, args, project_path, command_id=command_id)
    if inspect.isawaitable(res):
        return await res
    return res
# ---------------------------------------------------------------------------
# The agent loop
# ---------------------------------------------------------------------------

async def run_agent_turn(
    project_id: str, user_message: str, conversation_history: list[dict[str, Any]],
    conv_id: str | None = None, should_cancel: Callable[[], bool] | None = None,
) -> AsyncIterator[AgentEvent]:
    from open_edit.ir.ids import new_id
    from open_edit.storage.history import request_context

    token = request_context.set(new_id())
    provider_token = turn_provider.set(None)
    try:
        async for event in _run_agent_turn(project_id, user_message, conversation_history, conv_id, should_cancel):
            yield event
    finally:
        turn_provider.reset(provider_token)
        request_context.reset(token)


async def _run_agent_turn(
    project_id: str,
    user_message: str,
    conversation_history: list[dict[str, Any]],
    conv_id: str | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> AsyncIterator[AgentEvent]:
    """Run one full agent turn (user message -> final assistant text).

    Yields :class:`AgentEvent` dicts as the turn progresses. The caller
    is expected to iterate this generator and forward events to the
    client (e.g. over a WebSocket).

    The ``conversation_history`` list is mutated in place — the user
    message and the assistant's response (including tool calls and tool
    results) are appended. If ``conv_id`` is provided, each new message
    is also appended to ``.open_edit/conversations/<conv_id>.jsonl``.

    ``should_cancel`` is an optional callback used by the verification
    stage to abort in-flight ffmpeg work when the WebSocket disconnects.

    The loop continues until the LLM returns ``end_turn`` or hits a
    safety cap (``MAX_AGENT_ITERATIONS``).
    """
    # The trusted policy is invariant; edits, notes and filenames are user-level data.
    project_path = _agent_pkg._resolve_project_path(project_id)
    if project_path is None:
        yield {"type": "error", "message": f"project not found: {project_id}"}
        yield {"type": "done", "stop_reason": "error"}
        return

    try:
        provider_name = _agent_pkg.effective_provider(str(project_path))
        provider_spec = resolve_provider(provider_name)
        turn_provider.set(provider_name)
        chat_only_provider = provider_spec.agent_mode == "chat_only"
        native_cli_provider = provider_spec.agent_mode == "native_cli"
    except (KeyError, ValueError):
        yield {"type": "error", "message": "Invalid project provider configuration. Update it before sending chat."}
        yield {"type": "done", "stop_reason": "error"}
        return
    system_prompt = _build_system_prompt(None, supports_tools=not chat_only_provider)

    from open_edit.kernel.project_guidance import model_history
    from open_edit.kernel.studio_service import get_editing_context
    from open_edit.storage.history import request_context

    def read_workspace():
        if not (project_path / ".open_edit/edit_graph.db").is_file():
            return None, None
        try:
            ctx = get_editing_context(project_path, view="brief")
            if not chat_only_provider:
                ctx["request_id"] = request_context.get()
            ctx["project_name"] = project_path.name[:128]
            guide = ctx.pop("project_guidance", None)
            if chat_only_provider and guide and "read" in guide.get("skill", {}):
                # This adapter cannot follow a tool reference; preserve explicit opt-ins.
                guide = get_editing_context(project_path, view="guidance")["project_guidance"]
            return ctx, guide
        except ValueError:
            return {"status": "unavailable", "detail": "Workspace snapshot could not be read."}, None

    context, project_guidance = await asyncio.to_thread(read_workspace)

    # Append the user message to history
    user_msg: dict[str, Any] = {"role": "user", "content": user_message}
    conversation_history.append(user_msg)
    if conv_id:
        _agent_pkg.append_to_conversation(project_id, conv_id, user_msg)

    # v1.4 P1-3: cost tracking. The previous session cumulative
    # cost is loaded from the sidecar JSON once at turn start.
    # The agent loop aggregates per-call ``usage`` events into a
    # turn total and emits a single ``cost_update`` after the
    # final ``done``. Persistence happens off-loop via
    # ``asyncio.to_thread`` so the WS stays responsive.
    cost_state = _load_cost_state(project_path) if conv_id else {}
    previous_session_cost = 0.0
    if conv_id and conv_id in cost_state:
        try:
            previous_session_cost = float(
                cost_state[conv_id].get("session_cost_usd", 0.0)
            )
        except (TypeError, ValueError):
            previous_session_cost = 0.0
    # Per-turn cost accumulation — the single state dict shared by
    # ``accumulate_usage`` (merges ``usage`` events) and
    # ``emit_cost_update`` (terminal cost_update event + sidecar
    # persistence). The CLI-owned turn receives the same dict as its
    # ``cost_ctx`` so both loops aggregate cost identically.
    turn_cost = {
        "cost_state": cost_state,
        "project_path": project_path,
        "conv_id": conv_id,
        "previous_session_cost": previous_session_cost,
        "turn_tokens": 0,
        "turn_cost_usd": 0.0,
        "best_source_priority": _SOURCE_PRIORITY["unavailable"],
        "best_source": "unavailable",
    }

    cfg = get_visual_verify_config()
    verify_active = cfg["enabled"] and not _agent_pkg.is_verify_disabled(project_path)
    turn_render_count = 0
    pending_verification: dict[str, Any] | None = None

    def _is_cancelled() -> bool:
        if should_cancel and should_cancel():
            return True
        try:
            task = asyncio.current_task()
            if task and hasattr(task, "cancelling") and task.cancelling() > 0:
                return True
        except Exception:
            pass
        return False

    # Circuit breaker (v1.9): track consecutive failures per (tool, args)
    # pair. If the LLM retries the IDENTICAL failing call, we warn it in
    # the error result; after the third identical failure we terminate the
    # turn instead of burning the remaining iterations in a retry loop.
    failure_counts: dict[str, int] = {}

    # Main loop
    for _ in range(_agent_pkg.MAX_AGENT_ITERATIONS):
        if _is_cancelled():
            yield {"type": "done", "stop_reason": "cancelled"}
            return

        # Stream the LLM
        current_text_parts: list[str] = []
        tool_use_blocks: list[dict[str, Any]] = []
        native_started: set[str] = set()
        stop_reason = "end_turn"
        stream_failed = False
        completed_stream = False
        sdk_ids: set[str] = set()

        try:
            async for raw_event in _agent_pkg.stream_chat(
                messages=_make_slim_history(model_history(conversation_history, user_msg, project_guidance, context),
                                            pending_verification),
                tools=[] if chat_only_provider else TOOL_SCHEMAS,
                system=system_prompt,
                session_id=conv_id,
                project_path=str(project_path),
            ):
                if _is_cancelled():
                    yield {"type": "done", "stop_reason": "cancelled"}
                    return
                # Wave 3.3: normalize through the StreamEvent contract so
                # every consumer below can rely on ``event["type"]`` being
                # present and the variant payload fields having safe
                # defaults. ``_coerce_event`` raises on events missing
                # ``type``; everything else is filled in.
                event = _coerce_event(raw_event)
                etype = event["type"]
                if etype == "text_delta":
                    text = event.get("text", "")
                    if text:
                        current_text_parts.append(text)
                        yield {"type": "text", "text": text}
                elif etype == "tool_use":
                    if chat_only_provider:
                        yield {
                            "type": "error",
                            "message": "This provider is chat-only and cannot apply project edits.",
                        }
                        continue
                    if native_cli_provider:
                        # The CLI executes through this project's MCP server.
                        # Relay progress; executing again would duplicate edits.
                        if event["id"] in native_started:
                            continue
                        native_started.add(event["id"])
                        native_message = {"role": "assistant", "content": [{
                            "type": "tool_use", "id": event["id"], "name": event["name"],
                            "input": event.get("input", {})}]}
                        conversation_history.append(native_message)
                        if conv_id:
                            _agent_pkg.append_to_conversation(project_id, conv_id, native_message)
                        yield {"type": "tool_start", "id": event["id"], "name": event["name"],
                               "input": event.get("input", {})}
                        continue
                    call_id = event["id"]
                    if (not isinstance(call_id, str) or not call_id.strip() or len(call_id) > 512
                            or call_id in sdk_ids or not isinstance(event["name"], str)
                            or not event["name"] or not isinstance(event.get("input"), dict)):
                        raise ValueError("Malformed or duplicate provider tool call. This batch was not applied.")
                    sdk_ids.add(call_id)
                    tool_use_blocks.append({
                        "type": "tool_use",
                        "id": event["id"],
                        "name": event["name"],
                        "input": event.get("input", {}),
                    })
                elif etype == "tool_result":
                    if native_cli_provider:
                        native_result = cap_tool_result(event.get("result", {}))
                        native_message = {"role": "user", "content": [{
                            "type": "tool_result", "tool_use_id": event["id"],
                            "content": json.dumps(native_result, ensure_ascii=False)}]}
                        conversation_history.append(native_message)
                        if conv_id:
                            _agent_pkg.append_to_conversation(project_id, conv_id, native_message)
                        yield {"type": "tool_result", "id": event["id"], "name": event["name"],
                               "result": native_result}
                    # SDK providers still execute through the kernel below.
                elif etype == "usage":
                    # v1.4 P1-3: aggregate per-call cost data into
                    # the turn total. ``accumulate_usage`` owns the
                    # source-priority ranking so the SDK and CLI
                    # loops cannot drift.
                    accumulate_usage(event, turn_cost)
                elif etype == "error":
                    stream_failed = True
                    yield event
                elif etype == "done":
                    completed_stream = True
                    stop_reason = event.get("stop_reason", "end_turn")
        except asyncio.CancelledError:
            raise
        except Exception:
            # LLM/streaming failure — surface and abort. Emit a
            # cost_update with whatever we've accumulated so the
            # UI doesn't get stuck on a missing event.
            yield {"type": "error", "message": "The provider stream failed. Check its configuration and project history before retrying."}
            yield {"type": "done", "stop_reason": "error"}
            yield emit_cost_update(turn_cost)
            return

        # Do not execute a partial provider batch or persist orphaned tool IDs.
        # Some adapters emit an error and then close ordinarily.
        if stream_failed or (tool_use_blocks and (not completed_stream or stop_reason in {
            "error", "cancelled", "max_tokens", "length"
        })):
            if not stream_failed:
                yield {"type": "error", "message": "Provider stopped before completing its tool request. No queued calls were applied."}
            yield {"type": "done", "stop_reason": "error"}
            yield emit_cost_update(turn_cost)
            return

        if pending_verification is not None:
            verdict = visual_verify.parse_verdict("".join(current_text_parts))
            if tool_use_blocks:
                outcome = "iterate"
            elif verdict["verdict"] == "pass":
                outcome = "pass"
            else:
                outcome = "uncertain"
            yield _build_verification_result(
                render_id=pending_verification["render_id"],
                render_path=pending_verification["output_path"],
                outcome=outcome,
                verdict_source=verdict["source"],
                render_count=pending_verification["render_count"],
                max_renders=pending_verification["max_renders"],
            )
            pending_verification = None

        # Build the assistant message
        assistant_content: list[dict[str, Any]] = []
        if current_text_parts:
            assistant_content.append({
                "type": "text",
                "text": "".join(current_text_parts),
            })
        assistant_content.extend(tool_use_blocks)

        assistant_msg: dict[str, Any] = {
            "role": "assistant",
            "content": assistant_content,
        }
        conversation_history.append(assistant_msg)
        if conv_id:
            _agent_pkg.append_to_conversation(project_id, conv_id, assistant_msg)

        # No tool calls -> turn is done. Emit the cost_update
        # AFTER ``done`` (per the brief) and persist the new
        # session cumulative to the sidecar JSON (off-loop).
        if not tool_use_blocks:
            yield {"type": "done", "stop_reason": stop_reason}
            # The sidecar write is fire-and-forget inside the helper;
            # the cost_update has already been yielded so the user
            # sees the number immediately, and a failed write
            # reconciles from the in-memory state next turn.
            yield emit_cost_update(turn_cost)
            return

        # Execute tool calls. v1.5: reorder so mutations run before
        # ``trigger_render``, and only the last ``trigger_render`` in a
        # batch is executed (a model may request several in one turn; the
        # first ones are short-circuited).
        tool_result_messages: list[dict[str, Any]] = []
        mutations = [tu for tu in tool_use_blocks if tu["name"] != "trigger_render"]
        trigger_renders = [tu for tu in tool_use_blocks if tu["name"] == "trigger_render"]

        for tu in mutations:
            if _is_cancelled():
                yield {"type": "done", "stop_reason": "cancelled"}
                return
            tool_name = tu["name"]
            tool_input = dict(tu.get("input", {}))
            if "project_id" not in tool_input and tool_name != "search_assets":
                tool_input["project_id"] = project_id

            # Circuit breaker: has this EXACT call (name + args) failed
            # repeatedly? Terminate instead of burning iterations in a
            # retry loop.
            fail_key = f"{tool_name}:{json.dumps(tool_input, sort_keys=True, default=str)}"
            if failure_counts.get(fail_key, 0) >= 3:
                yield {
                    "type": "error",
                    "message": (
                        f"tool '{tool_name}' failed 3 times with identical "
                        f"arguments; aborting the turn instead of looping."
                    ),
                }
                yield {"type": "done", "stop_reason": "tool_loop_detected"}
                tool_result_messages.append({
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": tu["id"],
                            "content": json.dumps({
                                "error": (
                                    f"tool '{tool_name}' aborted: same call "
                                    f"failed 3 times. STOP retrying it."
                                )
                            }),
                        }
                    ],
                })
                for trm in tool_result_messages:
                    conversation_history.append(trm)
                    if conv_id:
                        _agent_pkg.append_to_conversation(project_id, conv_id, trm)
                return

            yield {"type": "tool_start", "id": tu["id"], "name": tool_name, "input": tool_input}
            try:
                res = _agent_pkg._execute_tool(tool_name, tool_input, project_path, command_id=tu["id"])
                if inspect.isawaitable(res):
                    result = await res
                else:
                    result = res
                # A selected guidance response is already size-validated upstream.
                # Preserve the complete requested skill on this turn, not a generic preview.
                guidance_read = (tool_name == "query_project" and tool_input.get("query") == "get_editing_context"
                                 and (tool_input.get("params") or {}).get("view") == "guidance")
                result = cap_tool_result(result, max_chars=16384) if guidance_read else cap_tool_result(result)
                # A tool-level error payload (status: error) counts as a
                # failure for the circuit breaker even though the call
                # didn't raise.
                if isinstance(result, dict) and (result.get("status") in ("error", "retry")
                                                  or result.get("ok") is False or result.get("error")):
                    failure_counts[fail_key] = failure_counts.get(fail_key, 0) + 1
                else:
                    failure_counts.pop(fail_key, None)
                yield {"type": "tool_result", "id": tu["id"], "name": tool_name, "result": result}
                image = None
                if tool_name == 'query_project' and tool_input.get('query') in {'inspect_media', 'get_timeline_view'}:
                    from open_edit.kernel.media_context import query_image
                    image = query_image(result, tool_input, Path(project_path))
                tool_result_messages.append(_build_tool_result_message(tu["id"], result, image))
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                failure_counts[fail_key] = failure_counts.get(fail_key, 0) + 1
                err_msg = f"tool '{tool_name}' failed: {exc}"
                if failure_counts[fail_key] >= 2:
                    err_msg += (
                        " [circuit-breaker: this exact call has failed "
                        f"{failure_counts[fail_key]} times — DO NOT retry it "
                        "with the same arguments; change your approach or "
                        "explain the blocker to the user]"
                    )
                # Complete the tool card with the error (a bare ``error``
                # event left the card's spinner running forever) and echo
                # it to the chat log for visibility.
                yield {
                    "type": "tool_result",
                    "id": tu["id"],
                    "name": tool_name,
                    "result": {"error": err_msg},
                    "is_error": True,
                }
                yield {"type": "error", "message": err_msg}
                tool_result_messages.append({
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": tu["id"],
                            "content": json.dumps({"error": err_msg}),
                        }
                    ],
                })

        if trigger_renders:
            if _is_cancelled():
                yield {"type": "done", "stop_reason": "cancelled"}
                return
            # Only the LAST trigger_render in a batch executes; every
            # earlier one gets a synthesized "skipped" tool_result so the
            # conversation history never contains an orphaned tool_use
            # block (Anthropic rejects those with a 400 on the next call).
            for skipped_tu in trigger_renders[:-1]:
                tool_result_messages.append({
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": skipped_tu["id"],
                            "content": json.dumps({
                                "status": "skipped",
                                "reason": "superseded by a later trigger_render in the same turn",
                            }),
                        }
                    ],
                })
            tu = trigger_renders[-1]
            tool_name = tu["name"]
            tool_input = dict(tu.get("input", {}))
            if "project_id" not in tool_input and tool_name != "search_assets":
                tool_input["project_id"] = project_id
            yield {"type": "tool_start", "id": tu["id"], "name": tool_name, "input": tool_input}
            try:
                res = _agent_pkg._execute_tool(tool_name, tool_input, project_path, command_id=tu["id"])
                if inspect.isawaitable(res):
                    result = await res
                else:
                    result = res
                result = cap_tool_result(result)
                yield {"type": "tool_result", "id": tu["id"], "name": tool_name, "result": result}
                if isinstance(result, dict):
                    output_path = result.get("output_path", "")
                    mode = result.get("mode", "proxy")
                    if output_path:
                        yield {"type": "render", "path": output_path, "mode": mode}

                if verify_active and output_path:
                    turn_render_count += 1
                    if turn_render_count > cfg["max_renders"]:
                        capped = visual_verify.build_failure_tool_result(
                            "render_capped",
                            render_id=result.get("render_id", "render_unknown"),
                            cap=cfg["max_renders"],
                            render_count=turn_render_count,
                        )
                        yield _build_verification_result(
                            render_id=result.get("render_id", "render_unknown"),
                            render_path=output_path,
                            outcome="capped",
                            verdict_source="cap_reached",
                            render_count=turn_render_count,
                            max_renders=cfg["max_renders"],
                        )
                        tool_result_messages.append(
                            _build_tool_result_message(tu["id"], capped)
                        )
                    else:
                        try:
                            v_events, augmented_result, vstate = await _maybe_verify_render(
                                result, project_path, turn_render_count, cfg, should_cancel,
                            )
                        except asyncio.CancelledError:
                            raise
                        except Exception as exc:
                            v_events = [_build_verification_result(
                                render_id=result.get("render_id", "render_unknown"),
                                render_path=output_path,
                                outcome="failed",
                                verdict_source="frame_extraction_failed",
                                render_count=turn_render_count,
                                max_renders=cfg["max_renders"],
                            )]
                            augmented_result = visual_verify.build_failure_tool_result(
                                "frame_extraction_failed",
                                render_id=result.get("render_id", "render_unknown"),
                                detail=str(exc),
                            )
                            vstate = None
                        for ev in v_events:
                            yield ev
                        if vstate is not None:
                            pending_verification = vstate
                        tool_result_messages.append(
                            _build_tool_result_message(tu["id"], augmented_result)
                        )
                else:
                    tool_result_messages.append(
                        _build_tool_result_message(tu["id"], result)
                    )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                fail_key = f"{tool_name}:{json.dumps(tool_input, sort_keys=True, default=str)}"
                failure_counts[fail_key] = failure_counts.get(fail_key, 0) + 1
                err_msg = f"tool '{tool_name}' failed: {exc}"
                if failure_counts[fail_key] >= 2:
                    err_msg += (
                        " [circuit-breaker: this exact call has failed "
                        f"{failure_counts[fail_key]} times — DO NOT retry it "
                        "with the same arguments; change your approach or "
                        "explain the blocker to the user]"
                    )
                yield {
                    "type": "tool_result",
                    "id": tu["id"],
                    "name": tool_name,
                    "result": {"error": err_msg},
                    "is_error": True,
                }
                yield {"type": "error", "message": err_msg}
                tool_result_messages.append({
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": tu["id"],
                            "content": json.dumps({"error": err_msg}),
                        }
                    ],
                })

        # Append all tool_result messages in order
        for trm in tool_result_messages:
            conversation_history.append(trm)
            if conv_id:
                _agent_pkg.append_to_conversation(project_id, conv_id, trm)

        # Refresh only after possible mutations; pure reads don't change the timeline.
        # The next request must use the new revision, not the snapshot from turn start.
        if any(tu["name"] not in {"query_project", "list_assets", "search_assets", "inspect_media",
                                  "get_timeline_view"} for tu in tool_use_blocks):
            context, project_guidance = await asyncio.to_thread(read_workspace)

    # Hit the iteration cap — surface a soft error and stop.
    # Also emit the cost_update so the user sees how much this
    # runaway turn cost; persist the cumulative as usual.
    yield {
        "type": "error",
        "message": f"agent hit the {_agent_pkg.MAX_AGENT_ITERATIONS}-iteration cap without finishing.",
    }
    yield {"type": "done", "stop_reason": "max_iterations"}
    yield emit_cost_update(turn_cost)
