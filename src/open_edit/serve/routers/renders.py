"""Render routes: trigger, poll, cancel, and file streaming."""
from __future__ import annotations

import asyncio
import logging
import sqlite3
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from open_edit.kernel.render_jobs import DEFAULT_RENDER_JOB_SERVICE
from open_edit.kernel.tool_executor import MAX_PREVIEW_RANGES, preview_chunks_enabled
from open_edit.render.preview_manifest import PreviewRange

from .. import projects as projects_mod
from ..auth import _check_rate_limit
from .projects import _require_project

router = APIRouter()

_LOG = logging.getLogger("open_edit.serve.routers.renders")


class RenderRequest(BaseModel):
    mode: str = "proxy"  # "proxy" | "final" | "overlay" | "preview-chunks"
    expected_revision: int | None = None
    encoder: str | None = None  # "gpu" (default) | "cpu"
    ranges: list[PreviewRange] = Field(default_factory=list)
    media: str = "both"
    priority: str = "interactive"
    profile: str | None = None
    quality: str | None = None
    crf: int | None = None
    vb: str | None = None
    preset: str | None = None
    scale: str | None = None
    codec: str | None = None
    graphics: dict | None = None
    preview_owner: str | None = Field(default=None, pattern=r'^[a-zA-Z0-9_-]{8,64}$')


class RenderJobResponse(BaseModel):
    job_id: str
    project_id: str
    mode: str
    status: str  # RenderJobService JobStatus: "queued" | "running" | "succeeded" | "failed" | ...
    output_path: str | None = None
    error: str | None = None
    # Set when the job is persisted by the durable RenderJobService.
    # Not part of the public API contract — kept on the model so the
    # field survives Pydantic serialization roundtrips in tests.
    created_at: float = Field(default_factory=time.time)
    graph_revision: int | None = None
    edit_graph_hash: str | None = None
    result: dict[str, Any] | None = None


@router.post("/api/projects/{project_id}/render", status_code=202)
async def post_render(project_id: str, req: RenderRequest) -> RenderJobResponse:
    """Trigger a render in the background. Returns the job immediately."""
    _check_rate_limit(f"render:{project_id}", max_requests=60 if req.mode in ('graphics', 'preview-chunks') else 5, window_sec=300)
    state = await _require_project(project_id)
    if req.mode not in ("proxy", "final", "overlay", "preview-chunks", "graphics"):
        raise HTTPException(
            status_code=400,
            detail="mode must be 'proxy', 'final', 'overlay', 'preview-chunks', or 'graphics'",
        )

    project_path = Path(state.path)
    from open_edit.kernel.render_jobs import RenderEnqueueError

    encoder = (req.encoder or "").strip().lower() or None
    if encoder == 'auto':
        encoder = None
    if encoder not in (None, "gpu", "cpu"):
        raise HTTPException(status_code=400, detail="encoder must be 'auto', 'gpu' or 'cpu'")
    quality = (req.quality or "").strip().lower() or None
    if quality is not None and quality not in ("fast", "standard", "high", "archival"):
        raise HTTPException(status_code=400, detail="quality must be fast|standard|high|archival")
    codec = (req.codec or "").strip().lower() or None
    if codec is not None and codec not in ("h264", "hevc", "av1"):
        raise HTTPException(status_code=400, detail="codec must be h264|hevc|av1")
    preview_params: dict[str, Any] = {}
    if req.mode == "preview-chunks":
        if not preview_chunks_enabled():
            raise HTTPException(
                status_code=409,
                detail=(
                    "preview-chunks is disabled; remove "
                    "OPEN_EDIT_PREVIEW_CHUNKS=0 (or set it to 1)"
                ),
            )
        media = (req.media or "").strip().lower()
        if media not in ("video", "audio", "both"):
            raise HTTPException(status_code=400, detail="media must be video|audio|both")
        priority = (req.priority or "").strip().lower()
        if priority not in ("interactive", "background"):
            raise HTTPException(
                status_code=400,
                detail="priority must be interactive|background",
            )
        if len(req.ranges) > MAX_PREVIEW_RANGES:
            raise HTTPException(
                status_code=400,
                detail=f"preview requests support at most {MAX_PREVIEW_RANGES} ranges",
            )
        preview_params = {
            "ranges": [
                item.model_dump(mode="json")
                for item in sorted(req.ranges, key=lambda item: (item.start_sec, item.end_sec))
            ],
            "media": media,
            "priority": priority,
        }
        if req.preview_owner:
            # Distinguish UI sessions during job coalescing so a superseded
            # automatic update cannot cancel an external client's render.
            preview_params['preview_owner'] = req.preview_owner
    params = {k: v for k, v in (
        ("profile", req.profile), ("quality", quality), ("crf", req.crf),
        ("vb", req.vb), ("preset", req.preset), ("scale", req.scale), ("codec", codec),
    ) if v is not None}
    params.update(preview_params)
    if req.mode == 'graphics':
        from open_edit.integrations.diffusion.graphics import validate_params

        try:
            params = validate_params(req.graphics)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    try:
        job = DEFAULT_RENDER_JOB_SERVICE.enqueue(
            project_id,
            project_path,
            req.mode,
            expected_revision=req.expected_revision,
            encoder_backend=encoder,
            params=params or None,
        )
    except RenderEnqueueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return RenderJobResponse(
        job_id=job.job_id, project_id=job.project_id, mode=job.mode,
        status=job.status, output_path=job.output_path, error=job.error,
        created_at=job.created_at, graph_revision=job.graph_revision,
        edit_graph_hash=job.edit_graph_hash, result=job.result,
    )


@router.get("/api/projects/{project_id}/renders")
async def get_renders(project_id: str) -> list[dict[str, Any]]:
    await _require_project(project_id)
    return await projects_mod.list_renders(project_id)


@router.post("/api/projects/{project_id}/render_jobs/{job_id}/cancel")
async def cancel_render_job(project_id: str, job_id: str) -> dict:
    """Cancel a running render job."""
    state = await _require_project(project_id)
    path = Path(state.path)
    previous = DEFAULT_RENDER_JOB_SERVICE.get(path, job_id)
    if previous is None or previous.project_id != project_id:
        raise HTTPException(status_code=404, detail=f"render job not found: {job_id}")
    if previous.status not in ("queued", "running", "cancelling"):
        return {"status": "already_terminal", "job_status": previous.status}
    job = await DEFAULT_RENDER_JOB_SERVICE.cancel(path, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"render job not found: {job_id}")
    if job.status == "cancelled":
        return {"status": "cancelled"}
    return {"status": "already_terminal", "job_status": job.status}



@router.get("/api/projects/{project_id}/render_jobs/{job_id}")
async def get_render_job(project_id: str, job_id: str) -> RenderJobResponse:
    """Poll a background render job's status."""
    state = await _require_project(project_id)
    job = DEFAULT_RENDER_JOB_SERVICE.get(Path(state.path), job_id)
    if job is None or job.project_id != project_id:
        raise HTTPException(status_code=404, detail=f"render job not found: {job_id}")
    return RenderJobResponse(
        job_id=job.job_id, project_id=job.project_id, mode=job.mode,
        status=job.status, output_path=job.output_path, error=job.error,
        created_at=job.created_at, graph_revision=job.graph_revision,
        edit_graph_hash=job.edit_graph_hash, result=job.result,
    )


@router.get("/api/projects/{project_id}/renders/{render_id}/file")
async def get_render_file(project_id: str, render_id: str) -> FileResponse:
    """Stream a rendered MP4 for in-browser preview (HTTP Range supported)."""
    state = await _require_project(project_id)
    project_path = Path(state.path)
    try:
        job = DEFAULT_RENDER_JOB_SERVICE.get(project_path, render_id)
    except (sqlite3.DatabaseError, sqlite3.OperationalError, OSError):
        # Corrupt/locked render_jobs.db must not strand files that live on
        # disk: treat the job row as unknown and resolve by path below.
        _LOG.warning(
            "render job lookup unreadable for %s/%s, resolving by path",
            project_id, render_id, exc_info=True,
        )
        job = None
    if job and (job.result or {}).get('export_verification',{}).get('passed'):
        from .exports import get_export_file
        return await get_export_file(project_id,render_id)
    mp4_path = await asyncio.to_thread(_resolve_render_mp4, project_path, render_id)
    if mp4_path is None:
        raise HTTPException(status_code=404, detail=f"render not found: {render_id}")
    return FileResponse(
        str(mp4_path),
        media_type="video/mp4",
        headers={"Accept-Ranges": "bytes"},
    )


def _resolve_render_mp4(project_path: Path, render_id: str) -> Path | None:
    """Locate a render MP4 under the project; reject path escape."""
    if not render_id or ".." in render_id or "/" in render_id or "\\" in render_id:
        return None
    if ".melt" in render_id.lower():
        return None
    try:
        job = DEFAULT_RENDER_JOB_SERVICE.get(project_path, render_id)
    except (sqlite3.DatabaseError, sqlite3.OperationalError, OSError):
        _LOG.warning(
            "render job lookup unreadable for %s, resolving by path", render_id,
            exc_info=True,
        )
        job = None
    if job is not None:
        if job.mode == "preview-chunks" or job.status != "succeeded" or not job.output_path:
            return None
        candidate = Path(job.output_path).resolve()
    elif render_id.startswith("v_") and (project_path / ".open_edit" / projects_mod._SNAPSHOT_DB_NAME).is_file():
        # Historical rows have a distinct version id; it is not a filename.
        # The CLI records the project folder name; the server also accepts its
        # canonical id. Only ready rows in this project's database qualify.
        db = project_path / ".open_edit" / projects_mod._SNAPSHOT_DB_NAME
        if db.is_symlink():
            return None
        from contextlib import closing
        try:
            with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
                row = conn.execute(
                    "SELECT render_path FROM render_snapshots WHERE version_id = ? AND project_id IN (?, ?) AND status = 'ready'",
                    (render_id, projects_mod._project_id_from_path(project_path), project_path.name),
                ).fetchone()
        except (sqlite3.Error, OSError):
            return None
        if not row or not isinstance(row[0], str) or not row[0]:
            return None
        candidate = (project_path / row[0]).resolve()
    else:
        # Disk-only rows from projects.list_renders use the exact file stem.
        # A substring or wildcard must never silently select another edit.
        candidate = (project_path / ".open_edit" / "renders" / f"{render_id}.mp4").resolve()
    if (_path_under_project(candidate, project_path) and candidate.is_file()
            and projects_mod._is_complete_render_mp4(candidate)):
        return candidate
    return None


def _path_under_project(path: Path, project_path: Path) -> bool:
    try:
        path.resolve().relative_to(project_path.resolve())
        return True
    except ValueError:
        return False
