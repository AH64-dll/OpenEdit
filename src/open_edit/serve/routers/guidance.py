"""Read and explicitly save the editor's project brief. Never sync it to a remote service."""
from pathlib import Path

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from open_edit.kernel.project_guidance import (
    Guidance,
    GuidanceConflictError,
    catalog,
    read_guidance,
    save_guidance,
)
from open_edit.serve import projects

router = APIRouter()


class GuidanceUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    expected_revision: int = Field(ge=0)
    guidance: Guidance


def _selected(project_id: str) -> Path:
    # Resolve only the registered project identity; don't load all media/notes.
    path = projects._resolve_project_by_id(project_id)
    if path is None:
        raise HTTPException(404, "Project not found")
    return path


@router.get("/api/projects/{project_id}/guidance")
def get_guidance(project_id: str):
    state = read_guidance(_selected(project_id))
    return {**state.model_dump(), "skills": catalog()}


@router.put("/api/projects/{project_id}/guidance")
def put_guidance(project_id: str, update: GuidanceUpdate):
    try:
        return save_guidance(_selected(project_id), update.expected_revision, update.guidance)
    except GuidanceConflictError as exc:
        raise HTTPException(409, str(exc)) from exc
