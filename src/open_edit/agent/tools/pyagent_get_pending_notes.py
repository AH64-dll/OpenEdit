"""pyagent_get_pending_notes: returns pending notes for the project.

Per audit H3: supports summary_only parameter for token budget.
The first 10 are returned in full; the rest are summarized as a count.
"""
from __future__ import annotations

from open_edit.agent.tools._contract import tool_result
from open_edit.agent.tools._helpers import page_window
from open_edit.storage.notes import NotesStore
from open_edit.storage.paths import ProjectPaths


@tool_result
def get_pending_notes(args: dict, project_path: str) -> dict:
    """Page pending notes: offset/limit, 10 full notes (max 20) or 50 summaries (max 100)."""
    db_path = ProjectPaths.for_project(project_path).notes_db_path
    store = NotesStore(db_path)
    pending = store.list_pending(args["project_id"])
    summary = args.get("summary_only", False)
    offset, limit = page_window(args, default_limit=50 if summary else 10, max_limit=100 if summary else 20)
    page = pending[offset:offset + limit]
    paging = {"total": len(pending), "offset": offset,
              "remaining_count": max(0, len(pending) - offset - limit),
              "next_offset": offset + limit if offset + limit < len(pending) else None}
    if summary:
        return {
            "status": "ok",
            "notes": [
                {
                    "note_id": n.note_id,
                    "anchor": n.anchor.model_dump(),
                    "text_preview": n.text[:80],
                }
                for n in page
            ],
            **paging,
        }
    return {
        "status": "ok",
        "notes": [n.model_dump(mode="json") for n in page],
        **paging,
    }
