"""pyagent_set_pinned_value: writes a pinned value to the style profile.

Per phase4-design-revised.md §3.2 (T3): the user can pin a preference
(e.g. 'aspect_ratio': '9:16') that overrides the agent's defaults.
"""
from __future__ import annotations

from open_edit.agent.tools._contract import tool_result
from open_edit.style.aggregate import set_pinned


@tool_result
def set_pinned_value(args: dict, project_path: str) -> dict:
    """Set pinned key=value in the global style profile."""
    del project_path
    key = args.get("key")
    if not isinstance(key, str) or not key.strip() or "value" not in args:
        return {
            "status": "error",
            "error": "key (non-empty string) and value are required",
            "expected_keys": ["key", "value"],
        }
    set_pinned(key.strip(), args["value"])
    return {"status": "ok"}
