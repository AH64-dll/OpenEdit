"""Timeline derivation: replay the edit graph into a Timeline. Pure functions."""
from __future__ import annotations

from collections.abc import Iterator, Sequence

from open_edit.ir.apply import _apply_to_owned_timeline
from open_edit.ir.apply_common import ApplyError
from open_edit.ir.types import OperationUnion, Project, Timeline


def iter_applied_operations(
    ops: Sequence[OperationUnion], *, reject_cycles: bool = True,
) -> Iterator[OperationUnion]:
    """Yield the visible branch in log order; a reverted ancestor hides its children."""
    op_by_id = {op.edit_id: op for op in ops}

    # Cache ancestor eligibility only for this immutable view of the edit log.
    # A reverted ancestor suppresses descendants; missing parents retain the
    # historical permissive behavior. Don't recurse on long editing sessions.
    ancestry: dict[str, bool] = {}
    for op in ops:
        if op.status != "applied":
            continue
        parent = op.parent_id
        walk: set[str] = set()
        eligible = True
        while parent:
            if parent in ancestry:
                eligible = ancestry[parent]
                break
            if parent in walk:
                if not reject_cycles:
                    eligible = False
                    break
                raise ApplyError(
                    f"derive_timeline: parent_id cycle detected starting from "
                    f"op.edit_id={op.edit_id!r} (parent_id={op.parent_id!r})"
                )
            walk.add(parent)
            ancestor = op_by_id.get(parent)
            if ancestor is None:
                break
            if ancestor.status != "applied":
                eligible = False
                break
            parent = ancestor.parent_id
        for visited in walk:
            ancestry[visited] = eligible
        if eligible:
            yield op


def derive_timeline(project: Project, strict: bool = False) -> Timeline:
    """Replay all non-reverted, applied operations in sequence order.

    When ``strict=True``, raise TimelineValidationError if the resulting
    timeline has overlaps or non-positive-duration clips.
    """
    timeline = Timeline()
    if not project.edit_graph:
        return timeline

    for op in iter_applied_operations(project.edit_graph):
        # Only this call can observe the accumulator. Detach the incoming
        # payload, not every earlier clip, so mutable nested effect/overlay
        # data can never alias the project graph or another derived result.
        timeline = _apply_to_owned_timeline(timeline, op.model_copy(deep=True))

    max_end = 0.0
    for track in timeline.tracks:
        for clip in track.clips:
            end = clip.position_sec + (clip.out_point_sec - clip.in_point_sec)
            if end > max_end:
                max_end = end
    for overlay in timeline.overlays:
        end = overlay.position_sec + overlay.duration_sec
        if end > max_end:
            max_end = end
    for composition in timeline.remotion_compositions:
        end = composition.position_sec + composition.duration_sec
        if end > max_end:
            max_end = end
    timeline.duration_sec = max(max_end, max((c.end_sec for c in timeline.captions.values() if c.enabled), default=0))
    from open_edit.ir.visual_transitions import resolve_transitions

    timeline.visual_transitions = resolve_transitions(timeline)
    if strict:
        from open_edit.ir.validate import TimelineValidationError, validate_timeline
        errs = validate_timeline(timeline)
        if errs:
            raise TimelineValidationError("; ".join(errs))
    return timeline
