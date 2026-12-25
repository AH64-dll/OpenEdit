"""Shared tool execution for MCP and the optional built-in agent.

Owns argument validation, idempotency, pillar dispatch, and render-job
execution. All callers use this implementation and the same result envelopes.
Rendering is asynchronous so cancellation and other requests stay responsive.
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import inspect
import json
import os
from pathlib import Path
from typing import Any

# NOTE: kernel must not import the serve package (layering invariant).
from open_edit.ir.hash import compute_edit_graph_hash
from open_edit.ir.ids import now_iso8601
from open_edit.kernel.schema_validator import validate_or_error
from open_edit.kernel.tool_schemas import TOOL_SCHEMAS
from open_edit.storage.edit_graph import EditGraphStore
from open_edit.storage.paths import ProjectPaths

# Tools whose argument schemas come from the registry (TOOL_SCHEMAS).
# These declare no ``project_id`` field, but the agent loop injects it
# into every tool call; it must be stripped before schema validation.
# Derived from TOOL_SCHEMAS so the list can never drift from the registry.
_REGISTRY_TOOL_NAMES = frozenset(t["name"] for t in TOOL_SCHEMAS)

# Every TOOL_SCHEMAS name that is NOT a plain callable in TOOL_TABLE.
# These are handled by kernel branches in this module (or by the
# adjacent ``execute_trigger_render`` virtual-tool path) and must never
# be added to ``open_edit.agent.tools.TOOL_TABLE`` — the completeness
# test (tests/test_tool_registry.py) pins this set against the table.
_KERNEL_HANDLED_TOOLS = frozenset(
    {
        "query_project",      # pillar routing: dispatch_query
        "edit_project",       # pillar routing: dispatch_edit / dispatch_generate
        "get_render_job",     # kernel render-service branch
        "cancel_render_job",  # kernel render-service branch
        "trigger_render",     # virtual tool: execute_trigger_render
    }
)


def _strip_injected_project_id(
    name: str, args: dict[str, Any],
) -> dict[str, Any]:
    """Drop the agent-loop-injected ``project_id`` for registry tools.

    Non-registry tools (the ``TOOL_TABLE`` lookup in ``_run_tool``) keep
    receiving the injected field — their callables may rely on it.
    """
    if name in _REGISTRY_TOOL_NAMES:
        return {k: v for k, v in args.items() if k != "project_id"}
    return args


def _canonicalize_project_id(
    name: str, args: dict[str, Any], project_path: Path,
) -> dict[str, Any]:
    """Use the graph's stable id for project-scoped TOOL_TABLE calls.

    The serve API's public project id is path-derived, but notes and markers
    are stored with ``EditGraphStore.project_id``. Direct agent-loop calls
    currently inject the former, so normalize it at the shared executor
    boundary. Keep the original arguments for uninitialised projects.
    """
    if name in {"search_assets", "query_project", "edit_project"}:
        return args
    if not isinstance(args, dict) or "project_id" not in args:
        return args
    try:
        db_path = ProjectPaths.for_project(project_path).db_path
        if not db_path.exists():
            return args
        canonical_id = EditGraphStore(db_path).project_id
    except Exception:
        return args
    normalized = dict(args)
    normalized["project_id"] = canonical_id
    return normalized


def _payload_hash(args: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(args, sort_keys=True, default=str).encode()
    ).hexdigest()


def _is_error_result(result: Any) -> bool:
    """True for error-shaped results that must never be cached as done.

    Matches the canonical ``{"status": "error"}`` contract plus the
    MCP-parity ``{"ok": False, ...}`` and ``{"error": ...}`` envelopes
    used by the render-job helpers and ``trigger_render`` (an error
    cached as ``done`` would turn a retried failure into a success hit).
    """
    if not isinstance(result, dict):
        return False
    if result.get("status") in ("error", "retry"):
        return True
    if result.get("ok") is False:
        return True
    # ``public_job`` carries ``error: None`` on success, so only a
    # non-None ``error`` value marks a failure.
    return "error" in result and result.get("error") is not None


def _reserve_command(project_path: Path, command_id: str, name: str, args: dict[str, Any]):
    """Reserve before effects. A crash leaves an uncertain receipt, never an automatic replay."""
    def refuse(code, text):
        return None, {"ok": False, "status": "error", "error_code": code, "error": text}, True

    if not isinstance(command_id, str) or not command_id.strip() or len(command_id) > 512:
        return refuse("invalid_command_id", "A nonempty tool call ID (up to 512 characters) is required.")
    store = EditGraphStore(ProjectPaths.for_project(project_path).db_path)
    project_id = store.project_id
    digest = _payload_hash(args)
    with store._conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        inserted = conn.execute(
            "INSERT OR IGNORE INTO commands "
            "(command_id, project_id, tool_name, status, created_at, payload_hash) "
            "VALUES (?, ?, ?, 'pending', ?, ?)", (command_id, project_id, name, now_iso8601(), digest),
        ).rowcount
        if inserted:
            return store, None, False
        row = conn.execute("SELECT project_id,tool_name,payload_hash,status,result_json FROM commands "
                           "WHERE command_id=?", (command_id,)).fetchone()
        if not row or (row[0], row[1], row[2]) != (project_id, name, digest):
            return refuse("command_id_conflict", "This tool call ID belongs to a different request.")
        if row[3] in ("done", "failed") and row[4] is not None:
            try:
                return store, json.loads(row[4]), True
            except (ValueError, TypeError):
                pass
        return refuse("command_unconfirmed", "This request is in progress or its outcome is unknown. "
                      "Inspect project history before submitting another edit.")


def _complete_command(store, command_id, name, result):
    if store is None:
        return result
    if _is_error_result(result):
        if name not in ("query_project", "get_render_job") and result.get("error_code") != "schema_validation_failed":
            # A mutator can fail after partial effects (e.g. a media import).
            # Replay the same failure receipt; do not repeat uncertain writes.
            store.finish_command(command_id, status="failed", result_json=json.dumps(result, default=str))
        else:
            with store._conn() as conn:
                conn.execute("DELETE FROM commands WHERE command_id=? AND status='pending'", (command_id,))
    else:
        store.finish_command(command_id, status="done", result_json=json.dumps(result, default=str))
        if name not in ("query_project", "get_render_job", "cancel_render_job", "trigger_render"):
            # Preserve the legacy metadata mirror after potential graph writes.
            # A pure read has no reason to load/hash every operation. Never
            # let a delayed writer overwrite a newer commit's metadata.
            with contextlib.suppress(Exception):
                revision, ops = store.read_snapshot()
                digest = compute_edit_graph_hash(ops)
                with store._conn() as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    if store._revision_in(conn) == revision:
                        conn.execute("INSERT INTO project_meta(key,value) VALUES('edit_graph_hash',?) "
                                     "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (digest,))
    return result


class ToolNotFound(LookupError):  # noqa: N818 - public compatibility name
    """Raised by :func:`execute_tool` when the named tool is not
    registered in ``open_edit.agent.tools.TOOL_TABLE``."""


MAX_PREVIEW_RANGES = 64


def preview_chunks_enabled() -> bool:
    """Return whether manifest-backed preview-chunk jobs are enabled.

    Default **on** after M3 smoke. Set ``OPEN_EDIT_PREVIEW_CHUNKS=0`` (or
    ``false``/``no``/``off``) to disable without touching proxy/final.
    """
    raw = os.environ.get("OPEN_EDIT_PREVIEW_CHUNKS")
    if raw is None or not str(raw).strip():
        return True
    return str(raw).strip().lower() not in ("0", "false", "no", "off")


def _normalise_preview_params(args: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    """Validate and JSON-normalise the range-specific render parameters."""
    from open_edit.render.preview_manifest import PreviewRange

    media = str(args.get("media", "both")).strip().lower()
    if media not in ("video", "audio", "both"):
        return None, f"invalid preview media {media!r}; expected video|audio|both"
    priority = str(args.get("priority", "interactive")).strip().lower()
    if priority not in ("interactive", "background"):
        return None, (
            f"invalid preview priority {priority!r}; "
            "expected interactive|background"
        )

    raw_ranges = args.get("ranges", [])
    if raw_ranges is None:
        raw_ranges = []
    if not isinstance(raw_ranges, list):
        return None, "preview ranges must be a list"
    if len(raw_ranges) > MAX_PREVIEW_RANGES:
        return None, f"preview requests support at most {MAX_PREVIEW_RANGES} ranges"

    ranges: list[dict[str, float]] = []
    try:
        for raw_range in raw_ranges:
            parsed = (
                raw_range
                if isinstance(raw_range, PreviewRange)
                else PreviewRange.model_validate(raw_range)
            )
            ranges.append(parsed.model_dump(mode="json"))
    except (TypeError, ValueError) as exc:
        return None, f"invalid preview range: {exc}"

    ranges.sort(key=lambda item: (item["start_sec"], item["end_sec"]))
    return {"ranges": ranges, "media": media, "priority": priority}, None


def execute_tool(
    name: str, args: dict[str, Any], project_path: Path,
    command_id: str | None = None,
) -> dict[str, Any]:
    """Run a tool by name, dispatching through
    ``open_edit.agent.tools.TOOL_TABLE`` (plus the kernel branches in
    this module for render-job helpers and pillar routing).

    The tool signature is ``fn(args: dict, project_path: str) -> dict``.
    Raises :class:`ToolNotFound` if the tool module/function is missing
    or not callable.

    When ``command_id`` is given, a re-delivered call that previously
    succeeded is short-circuited to its cached result (idempotency).
    """
    store: EditGraphStore | None = None
    if command_id is not None:
        store, cached, hit = _reserve_command(project_path, command_id, name, args)
        if hit:
            return cached

    result = _run_tool(name, args, project_path)

    if store is not None and inspect.isawaitable(result):
        async def completed():
            return _complete_command(store, command_id, name, await result)
        return completed()
    return _complete_command(store, command_id, name, result)


def _run_tool(name: str, args: dict[str, Any], project_path: Path) -> dict[str, Any]:
    args = _strip_injected_project_id(name, args)
    args = _canonicalize_project_id(name, args, project_path)

    err = validate_or_error(name, args)
    if err is not None:
        return err

    # Render-job helpers share validation and result envelopes across callers.
    if name == "get_render_job":
        job_id = args.get("job_id")
        if not job_id or not isinstance(job_id, str):
            return {
                "ok": False,
                "error": "job_id is required",
                "expected_keys": ["job_id"],
            }
        from open_edit.kernel.render_jobs import (
            DEFAULT_RENDER_JOB_SERVICE,
            public_job,
        )

        job = DEFAULT_RENDER_JOB_SERVICE.get(project_path, job_id)
        if job is None:
            return {"ok": False, "error": f"render job not found: {job_id}"}
        return {"ok": True, **public_job(job, include_details=args.get("include_details", False))}

    if name == "cancel_render_job":
        job_id = args.get("job_id")
        if not job_id or not isinstance(job_id, str):
            return {
                "ok": False,
                "error": "job_id is required",
                "expected_keys": ["job_id"],
            }
        from open_edit.kernel.render_jobs import (
            DEFAULT_RENDER_JOB_SERVICE,
            public_job,
        )

        async def _do_cancel() -> dict[str, Any]:
            job = await DEFAULT_RENDER_JOB_SERVICE.cancel(project_path, job_id)
            if job is None:
                return {"ok": False, "error": f"render job not found: {job_id}"}
            return {"ok": True, **public_job(job, include_details=False)}

        try:
            asyncio.get_running_loop()
        except RuntimeError:
            # Synchronous caller: no loop to await on.
            return asyncio.run(_do_cancel())
        # Async caller (agent loop): hand back the awaitable; the loop
        # awaits it (see loop.py ``_execute_tool``).
        return _do_cancel()

    # Pillar tool routing (Plan D).
    if name == "query_project":
        from open_edit.kernel.pillar_tools import dispatch_query

        return dispatch_query(args.get("query", ""), args.get("params", {}), project_path)

    if name == "edit_project":
        from open_edit.kernel.pillar_tools import dispatch_edit, dispatch_generate

        generate = args.get("generate")
        if generate:
            return dispatch_generate(generate, args.get("generate_params", {}), project_path)
        return dispatch_edit(args.get("operation", ""), args.get("params", {}), project_path)

    from open_edit.agent.tools import TOOL_TABLE

    fn = TOOL_TABLE.get(name)
    if fn is None:
        raise ToolNotFound(f"tool not found in open_edit.agent.tools: {name!r}")

    return fn(args, str(project_path))

async def execute_trigger_render(
    args: dict[str, Any], project_path: Path, command_id: str | None = None,
) -> dict[str, Any]:
    """Server-side virtual tool: shell out to ``open_edit render``.

    v1.6: ``mode=="overlay"`` is the composited HTML-overlay path. We
    delegate to ``kernel.render_overlay.run_trigger_render`` so the
    MCP client and optional agent loop see identical behavior.

    v1.6 V4: the returned dict must use the same structured shape as
    the shared render contract (``{output_path, mode, duration_s, render_id}``)
    so the verification stage's ``result.get("render_id", ...)`` always
    sees a real render id (not "render_unknown") regardless of which
    path was taken.

    v1.7: async + ``asyncio.create_subprocess_exec`` so the event loop
    stays responsive. The function is now an awaitable; callers must
    ``await`` it. Cancellation propagates via ``asyncio.CancelledError``
    and the subprocess is killed before re-raising.
    """
    store: EditGraphStore | None = None
    if command_id is not None:
        store, cached, hit = _reserve_command(project_path, command_id, "trigger_render", args)
        if hit:
            return cached

    result = await _run_trigger_render(args, project_path)

    return _complete_command(store, command_id, "trigger_render", result)


async def _run_trigger_render(args: dict[str, Any], project_path: Path) -> dict[str, Any]:
    args = _strip_injected_project_id("trigger_render", args)
    err = validate_or_error("trigger_render", args)
    if err is not None:
        return err

    mode = (args.get("mode") or "proxy").lower()
    if mode not in ("proxy", "final", "overlay", "preview-chunks", "graphics"):
        return {
            "ok": False,
            "error": (
                f"invalid mode {mode!r}; "
                "expected proxy|final|overlay|preview-chunks|graphics"
            ),
            "error_code": "schema_validation_failed",
        }

    encoder = args.get("encoder")
    if encoder is not None and str(encoder).lower() not in ("gpu", "cpu"):
        encoder = None

    quality = args.get("quality")
    if quality is not None and str(quality).lower() not in ("fast", "standard", "high", "archival"):
        return {"ok": False, "error": f"invalid quality {quality!r}", "error_code": "schema_validation_failed"}
    codec = args.get("codec")
    if codec is not None and str(codec).lower() not in ("h264", "hevc", "av1"):
        return {"ok": False, "error": f"invalid codec {codec!r}", "error_code": "schema_validation_failed"}
    params = {k: v for k, v in (
        ("profile", args.get("profile")), ("quality", str(quality).lower() if quality else None),
        ("crf", args.get("crf")), ("vb", args.get("vb")), ("preset", args.get("preset")),
        ("scale", args.get("scale")), ("codec", str(codec).lower() if codec else None),
    ) if v is not None}
    if mode == 'graphics':
        from open_edit.integrations.diffusion.graphics import validate_params

        try:
            params = validate_params(args.get('graphics'))
        except ValueError as exc:
            return {'ok': False, 'error': str(exc), 'error_code': 'schema_validation_failed'}
    if mode == "preview-chunks":
        preview_params, preview_error = _normalise_preview_params(args)
        if preview_error is not None:
            return {
                "ok": False,
                "error": preview_error,
                "error_code": "schema_validation_failed",
            }
        if not preview_chunks_enabled():
            return {
                "ok": False,
                "error": (
                    "preview-chunks is disabled; remove "
                    "OPEN_EDIT_PREVIEW_CHUNKS=0 (or set it to 1)"
                ),
                "error_code": "feature_disabled",
            }
        assert preview_params is not None
        params.update(preview_params)

    wait = args.get("wait", False)
    if isinstance(wait, str):
        wait = wait.lower() not in ("false", "0", "no")
    # Explicit None / missing → non-blocking for agent token efficiency.
    if args.get("wait") is None and "wait" not in args:
        wait = False


    from open_edit.kernel.render_jobs import DEFAULT_RENDER_JOB_SERVICE, RenderEnqueueError

    # The agent waits for the same durable job REST clients poll. This keeps
    # queueing, timeout, cancellation, output contracts, and audit history
    # identical across both entry points — including overlay.
    try:
        job = DEFAULT_RENDER_JOB_SERVICE.enqueue(
            project_path.name, project_path, mode, encoder_backend=encoder, params=params or None,
            expected_revision=args.get('expected_revision'),
        )
    except RenderEnqueueError as exc:
        return {"ok": False, "error": str(exc), "error_code": "render_enqueue_rejected"}
    if not wait:
        return {
            "ok": True,
            "job_id": job.job_id,
            "status": job.status,
            "mode": mode,
            "message": "Render queued. Poll get_render_job with job_id.",
        }
    completed = await DEFAULT_RENDER_JOB_SERVICE.wait(project_path, job.job_id)
    if completed.status != "succeeded" or completed.result is None:
        raise RuntimeError(completed.error or f"render ended as {completed.status}")
    result = dict(completed.result)
    result["render_id"] = completed.job_id
    result["duration_s"] = result.get("duration_sec", 0.0)
    return result
