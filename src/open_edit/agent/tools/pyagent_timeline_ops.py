"""Pillar timeline ops: everyday clip edits without run_script."""
from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from open_edit.agent.tools._contract import tool_result
from open_edit.agent.tools._helpers import load_project
from open_edit.ir.derive import derive_timeline
from open_edit.ir.types import (
    AddClipOp,
    AddEffectOp,
    AddHtmlOverlayOp,
    ChangeClipSpeedOp,
    RemoveClipOp,
    ReplaceClipSourceOp,
    SetAudioGainOp,
    TrimClipOp,
    new_id,
)
from open_edit.storage.edit_graph import EditGraphStore, GraphRevisionConflict
from open_edit.storage.paths import ProjectPaths


def _finite_number(value: Any, name: str) -> tuple[float | None, str | None]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None, f"{name} must be a number"
    num = float(value)
    if not math.isfinite(num):
        return None, f"{name} must be finite"
    return num, None


def _stale_revision_error(exc: GraphRevisionConflict) -> dict[str, Any]:
    return {
        "status": "error",
        "error_code": "stale_revision",
        "error": str(exc),
        "expected_revision": exc.expected,
        "graph_revision": exc.actual,
    }


def _commit_clip_edit(args: dict, project_path: str, op, **details) -> dict:
    """Guard both legacy single-operation calls and revision-aware clients."""
    from open_edit.kernel.edit_graph_service import open_store
    from open_edit.kernel.studio_service import commit_studio

    revision = args.get("expected_revision")
    if "expected_revision" not in args:
        revision = open_store(Path(project_path)).graph_revision()
    try:
        receipt = commit_studio(project_path, expected_revision=revision, changes=[],
                                ops=[op.model_dump(mode="json")], author="ai")
    except GraphRevisionConflict as exc:
        return _stale_revision_error(exc)
    except ValueError as exc:
        return {"status": "error", "error": str(exc), "error_code": "invalid_edit"}
    return {**receipt, "kind": op.kind, **details}


@tool_result
def add_hyperframes_overlay(args: dict, project_path: str) -> dict[str, Any]:
    """params: template_path (project-relative HTML), position_sec, duration_sec, variables?."""
    raw_template = args.get("template_path")
    template_path = raw_template.strip() if isinstance(raw_template, str) else ""
    if not template_path:
        return {
            "status": "error",
            "error": "template_path is required",
            "expected_keys": ["template_path", "position_sec", "duration_sec"],
        }
    position_sec, err = _finite_number(args.get("position_sec", 0.0), "position_sec")
    if err:
        return {"status": "error", "error": err}
    duration_sec, err = _finite_number(args.get("duration_sec", 0.0), "duration_sec")
    if err:
        return {"status": "error", "error": err}
    assert position_sec is not None and duration_sec is not None
    if position_sec < 0 or duration_sec <= 0:
        return {"status": "error", "error": "position_sec must be >= 0 and duration_sec must be > 0"}
    raw_vars = args.get("variables")
    if raw_vars is not None and not isinstance(raw_vars, dict):
        return {"status": "error", "error": "variables must be an object"}
    project_root = Path(project_path).resolve()
    template = (project_root / template_path).resolve()
    if template_path.startswith(("/", "\\")) or ".." in Path(template_path).parts:
        return {"status": "error", "error": "template_path must stay inside project"}
    if not template.is_relative_to(project_root):
        return {"status": "error", "error": "template_path escapes project"}
    if not template.is_file():
        return {"status": "error", "error": f"template not found: {template_path}"}
    overlay_id = new_id()
    op = AddHtmlOverlayOp(
        edit_id=new_id(),
        author="ai",
        overlay_id=overlay_id,
        template_path=template_path,
        variables=raw_vars if raw_vars is not None else {},
        position_sec=position_sec,
        duration_sec=duration_sec,
    )
    return _commit_clip_edit(args, project_path, op, overlay_id=overlay_id, engine="hyperframes")


@tool_result
def add_clip(args: dict, project_path: str) -> dict[str, Any]:
    """params: asset_hash, out_point_sec; track_id defaults to the first compatible track, track_kind='video'|'audio',
    position_sec=0, in_point_sec=0. Returns the new clip_id. Times use source seconds
    for in/out and timeline seconds for position.
    """
    raw_hash = args.get("asset_hash")
    if not isinstance(raw_hash, str) or not raw_hash.strip():
        return {
            "status": "error",
            "error": "asset_hash is required (non-empty string)",
            "expected_keys": ["asset_hash", "out_point_sec"],
        }
    if args.get("out_point_sec") is None:
        return {
            "status": "error",
            "error": "out_point_sec is required (exclusive source end in seconds)",
            "expected_keys": ["asset_hash", "out_point_sec"],
        }
    asset_hash = raw_hash.strip()
    track_kind = args.get("track_kind", "video")
    if track_kind not in ("video", "audio"):
        return {
            "status": "error",
            "error": f"invalid track_kind {track_kind!r}; expected 'video' or 'audio'",
        }
    position_sec, err = _finite_number(args.get("position_sec", 0.0), "position_sec")
    if err:
        return {"status": "error", "error": err}
    in_point_sec, err = _finite_number(args.get("in_point_sec", 0.0), "in_point_sec")
    if err:
        return {"status": "error", "error": err}
    out_point_sec, err = _finite_number(args.get("out_point_sec"), "out_point_sec")
    if err:
        return {"status": "error", "error": err}
    assert position_sec is not None and in_point_sec is not None and out_point_sec is not None
    if position_sec < 0 or in_point_sec < 0:
        return {"status": "error", "error": "position_sec and in_point_sec must be >= 0"}
    if out_point_sec <= in_point_sec:
        return {"status": "error", "error": "out_point_sec must be > in_point_sec"}
    # Reject unknown/truncated hashes up front: a bad hash used to surface
    # only at render time as an opaque melt "failed to load producer" error.
    from open_edit.storage.assets import list_assets_from_disk

    project_root = ProjectPaths.for_project(project_path).root
    known = {a.asset_hash for a in list_assets_from_disk(project_root)}
    if asset_hash not in known:
        return {
            "status": "error",
            "error": f"asset not found in project: {asset_hash[:24]}... "
                     f"(get the exact hash from list_assets)",
        }
    track_id = args.get("track_id")
    if "track_id" not in args:
        tracks = derive_timeline(load_project(project_path)).tracks
        track_id = next(
            (t.track_id for t in tracks if t.kind == track_kind and t.track_id != "video_graphics"),
            "a1" if track_kind == "audio" else "v1",
        )
    if not isinstance(track_id, str) or not track_id.strip():
        return {"status": "error", "error": "track_id must be a non-empty string"}
    clip_id = new_id()
    op = AddClipOp(
        edit_id=new_id(),
        author="ai",
        parent_id=None,
        clip_id=clip_id,
        asset_hash=asset_hash,
        track_id=track_id.strip(),
        track_kind=track_kind,
        position_sec=position_sec,
        in_point_sec=in_point_sec,
        out_point_sec=out_point_sec,
    )
    return _commit_clip_edit(args, project_path, op, clip_id=op.clip_id)


@tool_result
def trim_clip(args: dict, project_path: str) -> dict[str, Any]:
    """params: clip_id, out_point_sec, in_point_sec=0 (source seconds)."""
    clip_id = args.get("clip_id")
    if not isinstance(clip_id, str) or not clip_id.strip():
        return {"status": "error", "error": "clip_id is required", "expected_keys": ["clip_id", "out_point_sec"]}
    out_raw = args.get("out_point_sec")
    if out_raw is None:
        return {"status": "error", "error": "out_point_sec is required", "expected_keys": ["clip_id", "out_point_sec"]}
    in_point_sec, err = _finite_number(args.get("in_point_sec", 0.0), "in_point_sec")
    if err:
        return {"status": "error", "error": err}
    out_point_sec, err = _finite_number(out_raw, "out_point_sec")
    if err:
        return {"status": "error", "error": err}
    assert in_point_sec is not None and out_point_sec is not None
    if in_point_sec < 0 or out_point_sec <= in_point_sec:
        return {"status": "error", "error": "out_point_sec must be > in_point_sec >= 0"}
    op = TrimClipOp(
        edit_id=new_id(),
        author="ai",
        parent_id=None,
        clip_id=clip_id.strip(),
        new_in_point_sec=in_point_sec,
        new_out_point_sec=out_point_sec,
    )
    return _commit_clip_edit(args, project_path, op, clip_id=op.clip_id)


@tool_result
def replace_clip_source(args: dict, project_path: str) -> dict[str, Any]:
    """params: clip_id, new_asset_hash. Replace source while retaining placement."""
    clip_id = args.get("clip_id")
    new_hash = args.get("new_asset_hash")
    missing = [
        key for key, value in (("clip_id", clip_id), ("new_asset_hash", new_hash))
        if not isinstance(value, str) or not value.strip()
    ]
    if missing:
        return {
            "status": "error",
            "error": f"missing required args: {', '.join(missing)}",
            "expected_keys": ["clip_id", "new_asset_hash"],
        }
    from open_edit.storage.assets import list_assets_from_disk

    project_root = ProjectPaths.for_project(project_path).root
    known = {a.asset_hash for a in list_assets_from_disk(project_root)}
    cleaned_hash = new_hash.strip()
    if cleaned_hash not in known:
        return {
            "status": "error",
            "error": f"asset not found in project: {cleaned_hash[:24]}... (get the exact hash from list_assets)",
        }
    op = ReplaceClipSourceOp(
        edit_id=new_id(),
        author="ai",
        parent_id=None,
        clip_id=clip_id.strip(),
        new_asset_hash=cleaned_hash,
    )
    return _commit_clip_edit(args, project_path, op, clip_id=op.clip_id)


@tool_result
def change_clip_speed(args: dict, project_path: str) -> dict[str, Any]:
    """params: clip_id, rate=1 (positive playback multiplier)."""
    clip_id = args.get("clip_id")
    if not isinstance(clip_id, str) or not clip_id.strip():
        return {"status": "error", "error": "clip_id is required", "expected_keys": ["clip_id"]}
    rate, err = _finite_number(args.get("rate", 1.0), "rate")
    if err:
        return {"status": "error", "error": err}
    assert rate is not None
    if rate <= 0:
        return {"status": "error", "error": "rate must be > 0"}
    op = ChangeClipSpeedOp(
        edit_id=new_id(),
        author="ai",
        parent_id=None,
        clip_id=clip_id.strip(),
        rate=rate,
    )
    return _commit_clip_edit(args, project_path, op, clip_id=op.clip_id, rate=rate)


@tool_result
def remove_clip(args: dict, project_path: str) -> dict[str, Any]:
    """params: clip_id. Removes a clip; history retains the source and placement."""
    clip_id = args.get("clip_id")
    if not isinstance(clip_id, str) or not clip_id.strip():
        return {"status": "error", "error": "clip_id is required", "expected_keys": ["clip_id"]}
    op = RemoveClipOp(
        edit_id=new_id(),
        author="ai",
        parent_id=None,
        clip_id=clip_id.strip(),
    )
    return _commit_clip_edit(args, project_path, op, clip_id=op.clip_id)


@tool_result
def set_audio_gain(args: dict, project_path: str) -> dict[str, Any]:
    """Set clip gain. Prefer ``gain_db``; ``gain`` is linear (0.0 = mute)."""
    clip_id = args.get("clip_id")
    if not isinstance(clip_id, str) or not clip_id.strip():
        return {"status": "error", "error": "clip_id is required", "expected_keys": ["clip_id"]}
    if args.get("gain_db") is not None:
        gain_db, err = _finite_number(args["gain_db"], "gain_db")
        if err:
            return {"status": "error", "error": err}
        assert gain_db is not None
    elif args.get("gain") is not None:
        gain, err = _finite_number(args["gain"], "gain")
        if err:
            return {"status": "error", "error": err}
        assert gain is not None
        if gain < 0:
            return {
                "status": "error",
                "error": "linear gain must be >= 0 (use gain_db for negative dB values)",
            }
        gain_db = -120.0 if gain == 0.0 else 20.0 * math.log10(gain)
    else:
        return {"status": "error", "error": "gain or gain_db is required", "expected_keys": ["clip_id", "gain_db"]}
    op = SetAudioGainOp(
        edit_id=new_id(),
        author="ai",
        parent_id=None,
        clip_id=clip_id.strip(),
        gain_db=gain_db,
    )
    return _commit_clip_edit(args, project_path, op, clip_id=op.clip_id, gain_db=gain_db)


def _normalize_gaps(raw_gaps: Any) -> list[tuple[float, float]]:
    gaps: list[tuple[float, float]] = []
    if not isinstance(raw_gaps, list):
        return gaps
    for g in raw_gaps:
        if isinstance(g, (list, tuple)) and len(g) >= 2:
            s_raw, e_raw = g[0], g[1]
        elif isinstance(g, dict):
            s_raw = g.get("t_start", g.get("start_sec", g.get("start", 0)))
            e_raw = g.get("t_end", g.get("end_sec", g.get("end", 0)))
        else:
            continue
        start, s_err = _finite_number(s_raw, "gap.start")
        end, e_err = _finite_number(e_raw, "gap.end")
        if s_err or e_err or start is None or end is None:
            continue
        if end > start:
            gaps.append((start, end))
    gaps.sort(key=lambda x: x[0])
    return gaps


def _keep_ranges(
    in_point: float, out_point: float, gaps: list[tuple[float, float]]
) -> list[tuple[float, float]]:
    """Invert silence gaps into keep ranges inside [in_point, out_point]."""
    keeps: list[tuple[float, float]] = []
    cursor = in_point
    for start, end in gaps:
        g0 = max(start, in_point)
        g1 = min(end, out_point)
        if g1 <= g0:
            continue
        if g0 > cursor:
            keeps.append((cursor, g0))
        cursor = max(cursor, g1)
    if cursor < out_point:
        keeps.append((cursor, out_point))
    return [(a, b) for a, b in keeps if b - a > 1e-4]


def _snap_edge_to_word(
    alignment: list[Any],
    edge: float,
    *,
    direction: str,
    tolerance_s: float,
    clamp_low: float,
    clamp_high: float,
) -> float:
    """Snap a keep-range edge to the nearest word boundary (video-use rule 6).

    "Never cut inside a word": a start edge snaps DOWN to the nearest word
    start within tolerance (keeps the whole word), an end edge snaps UP to the
    nearest word end within tolerance. Edges already in silence snap to the
    nearest boundary in the outward direction; if nothing is within tolerance
    the edge is returned unchanged.
    """
    best: float | None = None
    best_delta: float = float("inf")
    for w in alignment:
        boundary = float(w.t_start if direction == "start" else w.t_end)
        distance = edge - boundary if direction == "start" else boundary - edge
        if 0 <= distance <= tolerance_s and distance < best_delta:
            best_delta = distance
            best = boundary
    if best is None:
        return edge
    return max(clamp_low, min(clamp_high, best))


def _pad_and_snap_keeps(
    keeps: list[tuple[float, float]],
    in_point: float,
    out_point: float,
    alignment: list[Any] | None,
    padding_ms: int,
    snap_to_words: bool,
    snap_tolerance_ms: int = 60,
) -> list[tuple[float, float]]:
    """Apply video-use cut-craft: word-boundary snapping + 30-200ms padding.

    Snapping runs first (on the raw keep edges), then padding expands each
    keep outward by ``padding_ms`` so every cut carries a little air, then
    overlaps are merged and everything is clamped to the clip range.
    """
    if not keeps:
        return keeps
    pad_s = padding_ms / 1000.0
    tol_s = snap_tolerance_ms / 1000.0
    snapped: list[tuple[float, float]] = []
    for a, b in keeps:
        a2, b2 = a, b
        if alignment and snap_to_words:
            a2 = _snap_edge_to_word(alignment, a, direction="start", tolerance_s=tol_s,
                                    clamp_low=in_point, clamp_high=b)
            b2 = _snap_edge_to_word(alignment, b, direction="end", tolerance_s=tol_s,
                                    clamp_low=a2, clamp_high=out_point)
        a2 = max(in_point, a2 - pad_s)
        b2 = min(out_point, b2 + pad_s)
        snapped.append((a2, b2))
    snapped.sort()
    merged: list[tuple[float, float]] = []
    for a, b in snapped:
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return merged


@tool_result
def apply_silence_gaps(args: dict, project_path: str) -> dict[str, Any]:
    """Replace a clip with keep-segments after removing silence gaps.

    Gaps are source-time intervals (same as ``generate=silence_cuts``).
    """
    clip_id = args.get("clip_id")
    if not clip_id:
        return {"status": "error", "error": "clip_id is required"}
    gaps = _normalize_gaps(args.get("gaps"))
    if not gaps:
        return {"status": "error", "error": "gaps must be a non-empty list"}

    store = EditGraphStore(ProjectPaths.for_project(project_path).db_path)
    base_revision = store.graph_revision()
    project = load_project(project_path)
    timeline = derive_timeline(project)
    track = None
    clip = None
    for t in timeline.tracks:
        for c in t.clips:
            if c.clip_id == clip_id:
                track, clip = t, c
                break
        if clip is not None:
            break
    if clip is None or track is None:
        return {"status": "error", "error": f"clip_id {clip_id!r} not found"}

    if (clip.locked or track.locked or clip.effects or clip.document_id or clip.label or clip.muted or clip.hidden
            or any(t.clip_id == clip.clip_id for t in timeline.object_tracks.values())
            or any(clip.clip_id in (t.clip_a.clip_id, t.clip_b.clip_id) for t in timeline.visual_transitions)):
        return {"status": "error", "error": "Silence splitting would discard clip properties or linked edits; original clip retained."}

    # video-use merge: optional word-boundary snapping + cut-edge padding
    raw_padding = args.get("padding_ms", 0)
    raw_tol = args.get("snap_tolerance_ms", 60)
    if raw_padding is None:
        raw_padding = 0
    if isinstance(raw_padding, bool) or not isinstance(raw_padding, int):
        return {"status": "error", "error": "padding_ms must be an integer in [0, 500]"}
    if isinstance(raw_tol, bool) or not isinstance(raw_tol, int):
        return {"status": "error", "error": "snap_tolerance_ms must be an integer in [0, 1000]"}
    padding_ms = raw_padding
    snap_to_words = bool(args.get("snap_to_words", False))
    snap_tolerance_ms = raw_tol
    if not 0 <= snap_tolerance_ms <= 1000:
        return {"status": "error", "error": "snap_tolerance_ms must be in [0, 1000]"}
    if padding_ms < 0 or padding_ms > 500:
        return {"status": "error", "error": "padding_ms must be in [0, 500]"}
    alignment: list[Any] | None = None
    if snap_to_words or padding_ms:
        from open_edit.storage.assets import list_assets_from_disk

        project_root = ProjectPaths.for_project(project_path).root
        for asset in list_assets_from_disk(project_root):
            if asset.asset_hash == clip.asset_hash:
                alignment = asset.alignment
                break

    keeps = _keep_ranges(clip.in_point_sec, clip.out_point_sec, gaps)
    if not keeps:
        return {"status": "error", "error": "gaps remove the entire clip; refusing"}
    keeps = _pad_and_snap_keeps(
        keeps,
        in_point=clip.in_point_sec,
        out_point=clip.out_point_sec,
        alignment=alignment,
        padding_ms=padding_ms,
        snap_to_words=snap_to_words,
        snap_tolerance_ms=snap_tolerance_ms,
    )
    if not keeps:
        return {"status": "error", "error": "gaps remove the entire clip; refusing"}

    if keeps == [(clip.in_point_sec, clip.out_point_sec)]:
        return {"status": "ok", "kind": "apply_silence_gaps", "changed": False,
                "clip_id": clip_id, "new_clip_ids": [], "keep_count": 1}

    ops = [
        RemoveClipOp(
            edit_id=new_id(),
            author="ai",
            parent_id=None,
            clip_id=str(clip_id),
        )
    ]

    new_ids: list[str] = []
    pos = float(clip.position_sec)
    for inn, outt in keeps:
        nid = new_id()
        new_ids.append(nid)
        ops.append(
            AddClipOp(
                edit_id=new_id(),
                author="ai",
                parent_id=None,
                clip_id=nid,
                asset_hash=str(clip.asset_hash),
                track_id=str(track.track_id),
                track_kind=track.kind,
                position_sec=pos,
                in_point_sec=float(inn),
                out_point_sec=float(outt),
            )
        )
        pos += float(outt) - float(inn)
    try:
        store.append_many(ops, expected_revision=base_revision)
    except GraphRevisionConflict as exc:
        return _stale_revision_error(exc)
    return {
        "status": "ok",
        "kind": "apply_silence_gaps",
        "removed_clip_id": clip_id,
        "new_clip_ids": new_ids,
        "keep_count": len(keeps),
    }


@tool_result
def auto_color_grade(args: dict, project_path: str) -> dict[str, Any]:
    """Analyze video clip(s) and append per-clip ``color_grade`` effects.

    Ported from browser-use/video-use ``helpers/grade.py`` auto mode: samples
    ~10 frames of each clip's source range with ffmpeg ``signalstats`` and
    emits a bounded eq correction (contrast/gamma/saturation, each clamped to
    +/-8%) as an ``AddEffectOp`` (MLT ``avfilter.eq``).

    Args:
        clip_ids: optional list (or single string) of clip ids. Defaults to
            ALL video clips in the timeline.
        preset: "auto" (default, per-clip analysis) | "subtle" |
            "neutral_punch" | "warm_cinematic" | "none". Creative presets only
            apply their eq components; curves/colorbalance extras are skipped.
        params: optional explicit {contrast, gamma, saturation} overrides
            (only honored with preset="auto", merged over the analysis).

    Returns per-clip applied effect ids + params.
    """
    from open_edit.render.color_grade import (
        auto_grade_params,
        known_presets,
        preset_eq_params,
    )

    preset = str(args.get("preset") or "auto").strip()
    explicit = args.get("params")
    explicit_clean: dict[str, float] = {}
    if explicit is not None:
        if not isinstance(explicit, dict):
            return {"status": "error", "error": "params must be a dict {contrast, gamma, saturation}"}
        for key in ("contrast", "gamma", "saturation"):
            if key in explicit:
                val, num_err = _finite_number(explicit[key], f"params.{key}")
                if num_err or val is None:
                    return {"status": "error", "error": f"params.{key} must be a finite number"}
                explicit_clean[key] = val

    raw_ids = args.get("clip_ids")
    clip_ids: list[str] | None
    if raw_ids is None:
        clip_ids = None  # Omission selects all; an explicit selection never widens.
    elif isinstance(raw_ids, str) and raw_ids.strip():
        clip_ids = [raw_ids]
    elif isinstance(raw_ids, list) and raw_ids and all(isinstance(x, str) and x.strip() for x in raw_ids):
        clip_ids = raw_ids
    else:
        return {"status": "error", "error": "clip_ids must be a nonempty clip ID or list of clip IDs"}

    if preset != "auto" and preset not in known_presets():
        return {
            "status": "error",
            "error": f"unknown preset {preset!r}; use 'auto' or one of {known_presets()}",
        }

    store = EditGraphStore(ProjectPaths.for_project(project_path).db_path)
    base_revision = store.graph_revision()
    project = load_project(project_path)
    timeline = derive_timeline(project)

    # load_project deliberately keeps assets empty; pull the CAS index here.
    from open_edit.storage.assets import list_assets_from_disk

    project_root = ProjectPaths.for_project(project_path).root
    asset_index = {a.asset_hash: a for a in list_assets_from_disk(project_root)}

    targets: list[Any] = []
    for t in timeline.tracks:
        for c in t.clips:
            if c.track_kind != "video":
                continue
            if clip_ids is None or c.clip_id in clip_ids:
                targets.append((t, c))
    if not targets:
        return {"status": "error", "error": "no matching video clips in timeline"}

    ops = []
    applied: list[dict[str, Any]] = []
    for _track, clip in targets:
        asset = asset_index.get(clip.asset_hash)
        if asset is None or not (asset.stored_path or asset.original_path):
            continue
        src = Path(asset.stored_path or asset.original_path)
        if not Path(src).is_file():
            continue

        if explicit:
            # Merge explicit overrides over auto analysis
            params = auto_grade_params(
                Path(src),
                start=float(clip.in_point_sec),
                duration=max(float(clip.out_point_sec) - float(clip.in_point_sec), 0.1),
            )
            params.update(explicit_clean)
        elif preset == "auto":
            params = auto_grade_params(
                Path(src),
                start=float(clip.in_point_sec),
                duration=max(float(clip.out_point_sec) - float(clip.in_point_sec), 0.1),
            )
        else:
            params = preset_eq_params(preset)
        if not params:
            continue  # preset "none" (skip)

        effect_id = new_id()
        ops.append(
            AddEffectOp(
                edit_id=new_id(),
                author="ai",
                parent_id=None,
                effect_id=effect_id,
                target_kind="clip",
                target_id=clip.clip_id,
                effect_type="color_grade",
                params=params,
            )
        )
        applied.append({
            "clip_id": clip.clip_id,
            "effect_id": effect_id,
            "params": params,
        })

    if not applied:
        return {"status": "error", "error": "no gradeable clips found (missing asset paths)"}
    try:
        store.append_many(ops, expected_revision=base_revision)
    except GraphRevisionConflict as exc:
        return _stale_revision_error(exc)
    out: dict[str, Any] = {"status": "ok", "kind": "auto_color_grade", "applied": applied, "preset": preset}
    if clip_ids is not None:
        matched = {item["clip_id"] for item in applied}
        missing_ids = [cid for cid in clip_ids if cid not in matched]
        if missing_ids:
            out["missing_clip_ids"] = missing_ids
    return out
