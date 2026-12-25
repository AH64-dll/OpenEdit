"""pyagent_add_marker: agent-initiated flag, writes to NotesStore with source=agent.

Per audit resolution: markers are notes, not IR ops. Restored from v1's drop.
"""
from __future__ import annotations

import math

from open_edit.agent.tools._contract import tool_result
from open_edit.storage.notes import (
    NoteSource,
    NotesStore,
    ReviewNote,
    TimestampAnchor,
)
from open_edit.storage.paths import ProjectPaths


@tool_result
def add_marker(args: dict, project_path: str) -> dict:
    """Append a ReviewNote with source=agent at the given timestamp."""
    if "t_start" not in args:
        return {"status": "error", "error": "t_start is required", "expected_keys": ["t_start"]}
    raw_start = args["t_start"]
    raw_end = args.get("t_end", raw_start)
    if (
        isinstance(raw_start, bool)
        or not isinstance(raw_start, (int, float))
        or isinstance(raw_end, bool)
        or not isinstance(raw_end, (int, float))
    ):
        return {"status": "error", "error": "t_start and t_end must be numbers"}
    t_start = float(raw_start)
    t_end = float(raw_end)
    if not math.isfinite(t_start) or not math.isfinite(t_end) or t_start < 0 or t_end < t_start:
        return {"status": "error", "error": "t_end must be >= t_start >= 0"}
    project_id = args.get("project_id")
    if not isinstance(project_id, str) or not project_id.strip():
        return {"status": "error", "error": "project_id is required"}
    db_path = ProjectPaths.for_project(project_path).notes_db_path
    store = NotesStore(db_path)
    note = ReviewNote(
        project_id=project_id,
        anchor=TimestampAnchor(t_start=t_start, t_end=t_end),
        text=str(args.get("text", "")),
        source=NoteSource.agent,
    )
    store.append(note)
    return {"status": "ok", "note_id": note.note_id}
