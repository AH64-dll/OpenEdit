"""System prompt construction (DETERMINISTIC — see hard requirement #5)."""
from __future__ import annotations

from open_edit.agent_contract import instructions

from .. import projects as projects_mod


def _build_state_summary(state: projects_mod.ProjectState) -> str:
    """Return a brief summary of the project state (under 1KB)."""
    name = getattr(state, "name", "untitled")
    assets = getattr(state, "assets", []) or []
    timeline = getattr(state, "timeline", None)
    num_tracks = timeline.num_tracks if timeline and hasattr(timeline, "num_tracks") else 0
    notes = getattr(state, "notes", []) or []
    lines = [
        f"Project: {name}",
        f"Asset count: {len(assets)}",
        f"Track count: {num_tracks}",
        f"Pending notes: {getattr(state, 'pending_notes_count', len(notes))}",
        f"Timeline status: {getattr(state, 'timeline_status', 'valid')}",
    ]
    if notes:
        last = notes[-1]
        if isinstance(last, dict):
            lines.append(f"Last pending note: {last.get('text', '')[:80]}")
        else:
            lines.append(f"Last pending note: {str(last)[:80]}")
    return "\n".join(lines)


def _build_system_prompt(state: projects_mod.ProjectState, supports_tools: bool = True, state_summary_only: bool = False) -> str:
    """Return only the stable connection policy; project context is user-level data.

    Keep the historical signature for integrations. Neither the mutable project
    nor the client-specific schema list belongs in this cacheable policy.
    """
    del state, state_summary_only
    return instructions('direct' if supports_tools else 'chat')
