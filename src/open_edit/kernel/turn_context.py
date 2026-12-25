"""Small, recoverable workspace view for a single agent decision (not an edit payload)."""
from __future__ import annotations

import json

MAX_FOCUS_BYTES = 6144


def _wire(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def brief_view(timeline, objects, revision, focus):
    """Summarise selected clips/marks, list omission counts, retain full inspection paths."""
    selected = set(focus["selected_ids"])
    marks = set(focus["annotation_ids"])
    region = focus["region"]
    when = region["playhead_sec"] if region is not None else focus["playhead_sec"]
    result = {"status": "ok", "graph_revision": revision, "playhead_sec": focus["playhead_sec"],
              "duration_sec": timeline.duration_sec, "track_count": len(timeline.tracks),
              "clip_count": sum(len(t.clips) for t in timeline.tracks)}
    if region is not None:
        result["region"] = region
    if focus["document_id"]:
        result["document_id"] = focus["document_id"]
    omitted = {}
    room = MAX_FOCUS_BYTES - _wire(result) - 768

    def add(key, values, cap):
        nonlocal room
        items, dropped = [], 0
        for item in values:
            cost = _wire(item) + 2
            if len(items) >= cap or cost > room:
                dropped += 1
            else:
                items.append(item)
                room -= cost
        if items:
            result[key] = items
        if dropped:
            omitted[key] = dropped

    def active_mark(obj):
        if obj["kind"] != "annotation":
            return False
        data = obj["data"]
        if data.get("hidden"):
            return False
        if marks:
            return obj["object_id"] in marks
        if focus["document_id"] and data.get("document_id") not in (None, focus["document_id"]):
            return False
        targets = data.get("target_ids", [])
        if targets and selected and not selected.intersection(targets):
            return False
        return (data["scope"] == "object" or
                (data["anchor_sec"] <= when < data["end_sec"] if data["scope"] == "range"
                 else abs(when - data["anchor_sec"]) <= 1/60))

    def mark_row(obj):
        data = obj["data"]
        text = data["text"]
        row = {"id": obj["object_id"], "text": text[:320], "at": data["anchor_sec"]}
        if len(text) > 320:
            row["text_chars"] = len(text)
        return row

    # Give the editor's instructions first claim on the bounded view.
    add("annotations", (mark_row(o) for o in objects if active_mark(o)), 5)
    add("annotation_ids", focus["annotation_ids"], 12)
    add("selected_ids", focus["selected_ids"], 12)
    def clip_info(c, t):
        row = {"id": c.clip_id, "track": t.track_id, "start": c.position_sec,
               "in": c.in_point_sec, "out": c.out_point_sec}
        if c.label:
            row["label"] = c.label[:160]
            if len(c.label) > 160:
                row["label_chars"] = len(c.label)
        for flag in ("locked", "muted", "hidden"):
            if getattr(c, flag) or getattr(t, flag):
                row[flag] = True
        return row

    clip_rows = (clip_info(c, t) for t in timeline.tracks for c in t.clips if c.clip_id in selected)
    add("selected_clips", clip_rows, 8)
    if region:
        add("region_clips", (clip_info(c, t)
                             for t in timeline.tracks if t.kind == "video" and not t.hidden
                             for c in t.clips if not c.hidden
                             and c.position_sec <= when < c.position_sec + c.out_point_sec - c.in_point_sec), 8)
    if omitted:
        result["omitted_counts"] = omitted
    result["inspect"] = ("get_editing_context(view='full', section=..., offset=...) for details; "
                         "get_studio(kind, object_id, include_source=true) before replacing source; list_assets and get_pending_notes on demand.")
    return result
