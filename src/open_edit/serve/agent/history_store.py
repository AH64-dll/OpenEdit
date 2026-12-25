"""Conversation persistence for the agent loop.

The conversation history is persisted as JSONL at
``<project>/.open_edit/conversations/<conv_id>.jsonl`` (one JSON message
per line).

Appends write IMAGE-FREE copies: every ``type: "image"`` block (top-level
and nested inside ``tool_result`` content, i.e. verification frames) is
replaced with a bounded marker, so the durable file never carries base64
frame data. The in-memory ``conversation_history`` keeps its image-bearing
messages untouched — frames stay live until the verdict call prunes them.
``_compact_jsonl`` applies the same strip to legacy records already on
disk.
"""
from __future__ import annotations

import contextlib
import json
import re
import tempfile
import threading
import uuid
from copy import deepcopy
from pathlib import Path
from typing import Any

from open_edit.serve import agent as _agent_pkg

from .. import projects as projects_mod
from .. import visual_verify

_append_counters: dict[str, int] = {}
_COMPACTION_INTERVAL = 50
_HISTORY_LOCK = threading.RLock()


def validate_conversation_id(conv_id: str) -> None:
    """Reject path components and malformed client-supplied conversation IDs."""
    if not isinstance(conv_id, str) or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", conv_id) is None:
        raise ValueError("conv_id must contain 1-128 letters, digits, underscores or hyphens")


def _without_guidance(value: str) -> str:
    """Do not retain the text of a tool-read skill/notes as a hidden second memory."""
    if '"project_guidance"' not in value:
        return value
    try:
        result = json.loads(value)
    except (ValueError, RecursionError):
        return value
    if not isinstance(result, dict) or "project_guidance" not in result or not (
        result.get("view") == "guidance" or ("playhead_sec" in result and "graph_revision" in result)
    ):
        return value
    result.pop("project_guidance")
    result["guidance_ref"] = "Read current project guidance via get_editing_context(view='guidance')."
    return json.dumps(result, ensure_ascii=False, separators=(",", ":"))


def _strip_image_blocks(message: dict[str, Any]) -> dict[str, Any]:
    """Return an image-free copy of ``message`` for the durable JSONL.

    ``verification.frames`` stay embedded inside the canonical text summary
    (already base64-free); only ``type: "image"`` blocks get replaced with a
    bounded marker so file size stays flat while ``frame_count`` etc. still
    identify the original record. No file reads, no cache, no sidecar.
    """
    def _marker() -> dict[str, Any]:
        return {"type": "text", "text": "[Verification image omitted from durable history]"}

    stripped = deepcopy(message)
    content = stripped.get("content")
    if isinstance(content, list):
        new_content: list[Any] = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "image":
                new_content.append(_marker())
            elif isinstance(block, dict) and block.get("type") == "tool_result":
                inner = block.get("content")
                if isinstance(inner, str):
                    block = {**block, "content": _without_guidance(inner)}
                elif isinstance(inner, list):
                    images = sum(1 for b in inner if isinstance(b, dict) and b.get("type") == "image")
                    if images:
                        kept = [b for b in inner if not (isinstance(b, dict) and b.get("type") == "image")]
                        idx = next((i for i, b in enumerate(kept) if isinstance(b, dict) and b.get("type") == "text"), len(kept))
                        kept.insert(idx + 1, _marker())
                        block = {**block, "content": kept}
                new_content.append(block)
            else:
                new_content.append(block)
        stripped["content"] = new_content
    return stripped


def _read_messages(path: Path) -> list[dict[str, Any]]:
    messages = []
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            if line.strip():
                with contextlib.suppress(json.JSONDecodeError):
                    message = json.loads(line)
                    if isinstance(message, dict):
                        messages.append(message)
    return messages


def _conversations_dir(project_path: Path) -> Path:
    d = project_path / ".open_edit" / "conversations"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _resolve_project_path(project_id: str) -> Path | None:
    """Resolve a project_id to a Path. Returns None if not found."""
    # Re-use the registry's resolver (private but stable).
    return projects_mod._resolve_project_by_id(project_id)


def load_conversation(project_id: str, conv_id: str) -> list[dict[str, Any]]:
    """Load a conversation from disk. Returns ``[]`` if it doesn't exist."""
    # Look the resolver up through the package namespace: tests patch
    # ``open_edit.serve.agent._resolve_project_path`` and expect
    # conversation persistence to observe the patch.
    validate_conversation_id(conv_id)
    path = _agent_pkg._resolve_project_path(project_id)
    if path is None:
        return []
    f = _conversations_dir(path) / f"{conv_id}.jsonl"
    with _HISTORY_LOCK:
        return _read_messages(f) if f.exists() else []


def append_to_conversation(project_id: str, conv_id: str, message: dict[str, Any]) -> None:
    """Append one message to the conversation JSONL file.

    The durable record is an image-free copy: verification frames never
    reach the file, so its size does not scale with render count. The
    caller's in-memory history is not touched.
    """
    validate_conversation_id(conv_id)
    path = _agent_pkg._resolve_project_path(project_id)
    if path is None:
        return
    f = _conversations_dir(path) / f"{conv_id}.jsonl"
    with _HISTORY_LOCK:
        with f.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(_strip_image_blocks(message), sort_keys=True, default=str) + "\n")
        key = str(f.resolve())
        count = _append_counters.get(key, 0) + 1
        _append_counters[key] = count
        if count % _COMPACTION_INTERVAL == 0:
            _compact_jsonl(f)


def _compact_jsonl(path: Path) -> None:
    from ..context_budget import compact_history as _compact_history
    try:
        messages = _read_messages(path)
        if not messages:
            return
        # Legacy records may still carry embedded base64 image blocks.
        messages = [_strip_image_blocks(msg) for msg in messages]
        compacted = _compact_history(messages)
        tmp = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as fh:
                tmp = Path(fh.name)
                for msg in compacted:
                    fh.write(json.dumps(msg, sort_keys=True, default=str) + "\n")
            tmp.replace(path)
        finally:
            if tmp is not None:
                tmp.unlink(missing_ok=True)
    except OSError:
        pass


def new_conversation_id() -> str:
    return uuid.uuid4().hex
def _build_tool_result_message(
    tu_id: str,
    result: dict[str, Any],
    image: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the ``tool_result`` message for the conversation history.

    When the result carries verification frames, the content is a list
    of content blocks (text summary + image blocks) so the LLM can
    actually see the frames.

    The text summary uses ``_strip_verification_frames`` to remove
    embedded base64 data — frame data is already in the separate
    ``type: "image"`` blocks.
    """
    from ..visual_verify import _strip_verification_frames

    verification = result.get("verification") or {}
    frames = verification.get("frames") or []
    if frames or image:
        text_summary = json.dumps(_strip_verification_frames(result), default=str)
        blocks: list[dict[str, Any]] = [{"type": "text", "text": text_summary}]
        for frame in frames:
            blocks.append({
                "type": "image",
                "data": frame["data"],
                "mimeType": frame.get("mimeType", "image/jpeg"),
            })
        if image:
            blocks.append(image)
        content: Any = blocks
    else:
        content = json.dumps(result, default=str)
    return {
        "role": "user",
        "content": [
            {
                "type": "tool_result",
                "tool_use_id": tu_id,
                "content": content,
            }
        ],
    }


def _make_slim_history(
    history: list[dict[str, Any]],
    pending: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """Build the slim LLM-facing view of ``history``."""
    from ..context_budget import ContextBudget, compact_history
    from ..result_capper import cap_tool_result

    budget = ContextBudget()

    slimmed = compact_history(list(history))

    # Anchor for the pending verdict call: locate the newest frame-bearing
    # tool_result by parsing its canonical text summary (existing format,
    # before any truncation) so prune_images can keep exactly its frames.
    keep_render_id = None
    if pending is not None:
        keep_render_id = pending.get("render_id")

    if pending is None:
        slimmed = visual_verify.prune_images(slimmed)
    else:
        slimmed = visual_verify.prune_images(
            slimmed,
            last_verdict=(
                pending["render_id"],
                pending.get("verdict", "unknown"),
                pending.get("supports_images", False),
                pending.get("notes", ""),
            ),
            keep_render_id=keep_render_id,
        )

    # A new user turn should not replay an obsolete skill, nor resend identical
    # large reads. Preserve each call/result ID and all mutations/errors/verification.
    # Replacements are made on compact_history's private copy, never in the record.
    last_request = max((i for i,m in enumerate(slimmed) if m.get("role") == "user" and
                        (isinstance(m.get("content"), str) or
                         any(isinstance(b, dict) and b.get("type") == "text" for b in (m.get("content") or [])))),
                       default=-1)
    query_by_id = {
        b.get("id"): (b.get("input") or {})
        for m in slimmed if m.get("role") == "assistant" and isinstance(m.get("content"), list)
        for b in m["content"] if isinstance(b, dict) and b.get("type") == "tool_use"
        and b.get("name") == "query_project" and isinstance(b.get("input"), dict)
    }
    from hashlib import sha256
    latest_reads = {}
    for i in range(len(slimmed) - 1, -1, -1):
        blocks = slimmed[i].get("content")
        if not isinstance(blocks, list):
            continue
        for block in reversed(blocks):
            if not isinstance(block, dict) or block.get("type") != "tool_result" or not isinstance(block.get("content"), str):
                continue
            uid, text = block.get("tool_use_id"), block["content"]
            if i < last_request:
                text = _without_guidance(text)
                block["content"] = text
            query = query_by_id.get(uid)
            if not query or len(text) < 768 or block.get("is_error"):
                continue
            try:
                obj = json.loads(text)
            except (ValueError, RecursionError):
                continue
            if not isinstance(obj, dict) or obj.get("status") == "error" or obj.get("error") or obj.get("verification"):
                continue
            key = (json.dumps(query, sort_keys=True, separators=(",", ":")), sha256(text.encode()).digest())
            if key in latest_reads:
                block["content"] = json.dumps({"same_read_as": latest_reads[key], "query": query.get("query"),
                                               "hint": "Identical read; inspect the later result or repeat this query."})
            else:
                latest_reads[key] = uid

    for msg in slimmed:
        content = msg.get("content")
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_result":
                    if keep_render_id is not None and visual_verify._summary_render_id_from_tool_result(block) == keep_render_id:
                        # The pending render's summary anchors its frames on
                        # the verdict call; never amputate it with the inner
                        # display cap below.
                        continue
                    inner = block.get("content")
                    if isinstance(inner, str) and len(inner) > 2000:
                        try:
                            parsed = json.loads(inner)
                            if isinstance(parsed, dict) and parsed.get("view") == "guidance" and parsed.get("project_guidance"):
                                # A requested, size-bounded skill must be readable in full.
                                continue
                            if isinstance(parsed, dict):
                                block["content"] = json.dumps(cap_tool_result(parsed, max_chars=1000), default=str)
                        except (json.JSONDecodeError, TypeError):
                            pass

    return budget.truncate(slimmed, required_render_id=keep_render_id)
