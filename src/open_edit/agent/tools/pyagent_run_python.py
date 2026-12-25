"""pyagent_run_python: invokes the Phase 3 free-form Python runner.

Per phase4-design-revised.md §3.3 (T8): the agent can run arbitrary
Python inside the trusted Python subprocess. On success, validated ops are
appended to edit_graph.db (same contract as the CLI path).
"""
from __future__ import annotations

import uuid

from open_edit.agent.exceptions import FreeFormResult
from open_edit.agent.script_runner import run_free_form
from open_edit.agent.tools._contract import tool_result
from open_edit.storage.edit_graph import EditGraphStore, GraphRevisionConflict
from open_edit.storage.paths import ProjectPaths


@tool_result
def run_python(args: dict, project_path: str) -> dict:
    """Run free-form Python; persist ops; return a slim summary by default."""
    code = args.get("code")
    if not isinstance(code, str):
        return {
            "status": "error",
            "error": "code (string) is required",
            "expected_keys": ["code"],
        }
    timeout_raw = args.get("timeout_sec", 30)
    mem_raw = args.get("mem_mb", 512)
    if isinstance(timeout_raw, bool) or not isinstance(timeout_raw, int) or timeout_raw <= 0:
        return {"status": "error", "error": "timeout_sec must be a positive integer"}
    if isinstance(mem_raw, bool) or not isinstance(mem_raw, int) or mem_raw <= 0:
        return {"status": "error", "error": "mem_mb must be a positive integer"}

    paths = ProjectPaths.for_project(project_path)
    db_path = paths.db_path
    workdir = paths.workdir
    parent_op_id = args.get("parent_op_id") or f"pyagent_{uuid.uuid4().hex[:12]}"
    # Pillar-tool fix: the bridge no longer auto-injects project_id
    # for run_script (its schema has additionalProperties: false).
    # Derive it from the project_path's edit_graph.db when missing.
    project_id = args.get("project_id")
    store = EditGraphStore(db_path)
    base_revision = store.graph_revision()
    if not project_id:
        project_id = store.project_id
    result: FreeFormResult = run_free_form(
        code=code,
        workdir=workdir,
        project_id=project_id,
        parent_op_id=parent_op_id,
        timeout=timeout_raw,
        mem_mb=mem_raw,
        originating_note_id=args.get("originating_note_id"),
    )
    appended = 0
    op_summaries: list[dict] = []
    if result.success and result.ops:
        # Commit the complete script result, including reference validation.
        try:
            store.append_many(result.ops, expected_revision=base_revision)
        except GraphRevisionConflict as exc:
            return {
                "status": "error",
                "error_code": "stale_revision",
                "error": str(exc),
                "expected_revision": exc.expected,
                "graph_revision": exc.actual,
                "ops_appended": 0,
                "ops_summary": [],
            }
        appended = len(result.ops)
        for op in result.ops:
            dump = op.model_dump() if hasattr(op, "model_dump") else {}
            op_summaries.append({
                "kind": dump.get("kind") or getattr(op, "kind", type(op).__name__),
                "edit_id": dump.get("edit_id") or getattr(op, "edit_id", None),
                "clip_id": dump.get("clip_id"),
            })
    include_full = bool(args.get("include_full_ops", False))
    out = {
        "status": "ok" if result.success else "error",
        "ops_appended": appended,
        "ops_summary": op_summaries,
        "graph_revision": store.graph_revision(),
        "error": (result.reason + ": " + result.detail) if not result.success else None,
    }
    # Full dumps are huge — only when explicitly requested.
    if include_full:
        out["ops"] = [op.model_dump() for op in (result.ops or [])]
    return out


# run_script is an alias for run_python (Plan D consolidation).
run_script = run_python
