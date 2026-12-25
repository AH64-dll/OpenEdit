"""pyagent_get_timeline_view: on-demand filmstrip+waveform+words composite PNG.

Video-use merge: the agent edits video by READING it — the packed transcript
for structure, and a timeline_view PNG at decision points (cut sanity,
retake comparison, and self-eval of rendered output at cut boundaries).
Works for the CAS asset (``asset_hash``) or any project-relative media file
(``path``, e.g. ``.open_edit/renders/project_xxx.mp4`` for self-eval of a
render) — no vision model required to make the call; a vision-capable model
(or the user) reads the returned image.
"""

from __future__ import annotations

import math
import subprocess
from pathlib import Path
from typing import Any

from open_edit.agent.tools._contract import tool_result
from open_edit.render.timeline_view import build_timeline_view, probe_media


@tool_result
def get_timeline_view(args: dict, project_path: str | Path) -> dict[str, Any]:
    """Render a timeline-view composite PNG for a media file / asset range.

    Args:
        args: {"asset_hash": str} XOR {"path": "project/relative.mp4"},
              "start_sec": float (default 0.0),
              "end_sec": float (default 10.0 or asset duration),
              "n_frames": int (default 10),
              "width": int (default 1920)}
        project_path: project root directory.

    Returns:
        {"status": "ok", "image_path": str, "start_sec", "end_sec",
         "legend": str} or a structured error.
    """
    from open_edit.storage.assets import list_assets_from_disk
    from open_edit.storage.paths import ProjectPaths

    project_root = ProjectPaths.for_project(project_path).root

    media_path: Path | None = None
    words: list[Any] | None = None
    duration_hint: float | None = None

    asset_hash = args.get("asset_hash")
    rel_path = args.get("path")
    if asset_hash and rel_path:
        return {"status": "error", "error": "provide exactly one of asset_hash or path"}
    if not asset_hash and not rel_path:
        return {"status": "error", "error": "asset_hash or path is required"}

    if asset_hash:
        for asset in list_assets_from_disk(project_root):
            if asset.asset_hash == asset_hash:
                media_path = Path(asset.stored_path or asset.original_path)
                words = asset.alignment
                duration_hint = getattr(asset, "duration_sec", None)
                break
        if media_path is None:
            return {"status": "error", "error": f"asset not found: {asset_hash}"}
    else:
        candidate = (project_root / str(rel_path)).resolve()
        if not candidate.is_relative_to(project_root.resolve()):
            return {"status": "error", "error": "path escapes project"}
        if not candidate.is_file():
            return {"status": "error", "error": f"media file not found: {rel_path}"}
        media_path = candidate

    raw_start = args.get("start_sec", 0.0)
    raw_end = args.get("end_sec", duration_hint or 10.0)
    if (
        isinstance(raw_start, bool)
        or not isinstance(raw_start, (int, float))
        or isinstance(raw_end, bool)
        or not isinstance(raw_end, (int, float))
    ):
        return {"status": "error", "error": "start_sec/end_sec must be numbers"}
    start_sec = float(raw_start)
    end_sec = float(raw_end)
    if (
        not math.isfinite(start_sec)
        or not math.isfinite(end_sec)
        or start_sec < 0
        or end_sec <= start_sec
    ):
        return {"status": "error", "error": "end_sec must be > start_sec >= 0"}
    raw_n_frames = args.get("n_frames", 10)
    raw_width = args.get("width", 1920)
    if type(raw_n_frames) is not int or not (2 <= raw_n_frames <= 20):
        return {"status": "error", "error": "n_frames must be an integer in [2, 20]"}
    if type(raw_width) is not int or not (640 <= raw_width <= 4096):
        return {"status": "error", "error": "width must be an integer in [640, 4096]"}
    n_frames = raw_n_frames
    width = raw_width

    try:
        media = probe_media(media_path)
    except subprocess.TimeoutExpired:
        return {"status": "retry", "error": "Media probe timed out."}
    except (ValueError, OSError) as exc:
        return {"status": "error", "error": str(exc)}
    if media.duration:
        end_sec = min(media.duration, end_sec)
        if start_sec >= end_sec:
            return {
                "status": "error",
                "error": f"start_sec must be before {end_sec:g}s (end of media)",
            }

    out_dir = project_root / ".open_edit" / "timeline_views"
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = (asset_hash or Path(str(rel_path)).stem).replace("/", "_")[:40]
    out_path = out_dir / f"{stem}_{start_sec:.2f}-{end_sec:.2f}.png"

    try:
        build_timeline_view(
            media_path,
            start_sec,
            end_sec,
            words=words,
            n_frames=n_frames,
            width=width,
            out_path=out_path,
            media=media,
        )
    except ValueError as exc:
        return {"status": "error", "error": str(exc)}
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"status": "retry", "error": f"timeline view render failed: {exc}"}

    return {
        "status": "ok",
        "image_path": str(out_path),
        "start_sec": start_sec,
        "end_sec": end_sec,
        "n_frames": n_frames if media.video else 0,
        "has_audio": media.audio,
        "legend": "shaded bands = silences >= 400ms; labels = word boundaries",
    }
