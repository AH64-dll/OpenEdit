"""Synchronous backend for the native Rune Graphics, Captions, and Code workspaces.

Reuses the engine's canonical studio/authoring APIs with strict revision checks
and atomic commits. No shell commands or dynamic code evaluation are ever run
on user-supplied content:

- Captions read and write `studio_objects` (`kind='caption'`) directly through
  `get_studio` / `commit_studio` (works with no optional Node worker).
- Code (`studio_read` / `studio_apply`) delegates to
  `open_edit.integrations.diffusion.authoring` (`get_authoring_view` /
  `apply_authoring_edit`). Applying JSX edits requires the optional Diffusion
  worker (`ts-morph` literal JSX parser).
- Graphics (`studio_text`, `studio_shape`, `studio_delete` with `kind='layer'`)
  delegate to `compile_editor` + `commit_studio` (`kind='document'`). Mutating
  graphics documents requires the optional Diffusion graphics worker
  (Playwright/Babel literal JSX compiler).

User text for `studio_text` is never interpolated into JSX markup; a static
placeholder element is inserted and its content is set via a separate literal
`{'kind': 'text', ...}` structural edit.
"""

from __future__ import annotations

import math
import uuid
from pathlib import Path
from typing import Any

from open_edit.integrations.diffusion.authoring import (
    apply_authoring_edit,
    get_authoring_view,
)
from open_edit.integrations.diffusion.compiler import MAX_SOURCE_BYTES, worker_ready
from open_edit.integrations.diffusion.graphics import (
    compile_editor,
    get_graphics_view,
    graphics_ready,
)
from open_edit.ir.captions import CaptionCue
from open_edit.kernel.studio_service import commit_studio, get_studio
from open_edit.storage.edit_graph import GraphRevisionConflict

_VISUAL_TAGS = frozenset({"rect", "text", "image", "group"})
_DEFAULT_DOC_ID = "graphics-document"
_DEFAULT_CLIP_ID = "graphics"
_DEFAULT_TRACK_ID = "graphics"
_DEFAULT_SCENE_ID = "graphics-scene"
_DEFAULT_CAPTION_DURATION_SEC = 2.0
_DEFAULT_GRAPHICS_DURATION_SEC = 3.0
_DEFAULT_GRAPHICS_FPS = 30
_MAX_TEXT_LEN = 10_000
_MAX_ID_LEN = 128


def _validate_revision(value: Any) -> int:
    if type(value) is not int or value < 0:
        raise ValueError("revision must be a nonnegative integer")
    return value


def _validate_time(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("time must be a nonnegative finite number")  # noqa: TRY004 - bridge validation contract
    result = float(value)
    if not math.isfinite(result) or result < 0:
        raise ValueError("time must be a nonnegative finite number")
    return result


def _validate_text(value: Any, *, field: str = "text") -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a nonempty string")
    if len(value) > _MAX_TEXT_LEN:
        raise ValueError(f"{field} must be at most {_MAX_TEXT_LEN} characters")
    return value


def _validate_id(value: Any, *, field: str = "id") -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= _MAX_ID_LEN:
        raise ValueError(
            f"{field} must be a nonempty string of at most {_MAX_ID_LEN} characters"
        )
    return value


def _check_revision(expected: int, actual: int) -> None:
    if actual != expected:
        raise ValueError(str(GraphRevisionConflict(expected, actual)))


def _is_visual_element(element: dict[str, Any]) -> bool:
    return element.get("tag") in _VISUAL_TAGS and not element.get("clipPath")


def _layer_locked(
    element_id: str,
    by_id: dict[str, dict[str, Any]],
    locked_ids: set[str],
    doc_locked: bool,
) -> bool:
    """Mirror studio-geometry.js: ancestors and document locks protect layers."""
    if doc_locked:
        return True
    seen: set[str] = set()
    current: str | None = element_id
    while current and current not in seen:
        if current in locked_ids:
            return True
        seen.add(current)
        node = by_id.get(current)
        current = node.get("parent_id") if node else None
    return False


def _extract_layers(documents: list[dict[str, Any]]) -> list[dict[str, Any]]:
    layers: list[dict[str, Any]] = []
    for doc in documents:
        doc_id = doc["object_id"]
        data = doc.get("data") or {}
        elements = data.get("elements")
        if not isinstance(elements, list):
            continue
        by_id = {
            e["id"]: e
            for e in elements
            if isinstance(e, dict) and isinstance(e.get("id"), str)
        }
        doc_locked = bool(data.get("locked", False))
        locked_ids = {
            item for item in (data.get("locked_ids") or []) if isinstance(item, str)
        }
        for element in elements:
            if not isinstance(element, dict) or not _is_visual_element(element):
                continue
            element_id = element.get("id")
            if not isinstance(element_id, str) or not element_id:
                continue
            tag = element.get("tag", "")
            text = element.get("text") if tag == "text" else None
            name = (text or element_id)[:36] if tag == "text" else element_id
            layers.append(
                {
                    "id": element_id,
                    "name": name,
                    "tag": tag,
                    "document_id": doc_id,
                    "text": text,
                    "hidden": bool(element.get("hidden", False)),
                    "locked": _layer_locked(element_id, by_id, locked_ids, doc_locked),
                }
            )
    return layers


def _extract_captions(objects: list[dict[str, Any]]) -> list[dict[str, Any]]:
    captions = []
    for obj in objects:
        if obj.get("kind") != "caption":
            continue
        data = obj.get("data") or {}
        captions.append(
            {
                "id": obj["object_id"],
                "text": data["text"],
                "start_sec": data["start_sec"],
                "end_sec": data["end_sec"],
                "enabled": bool(data.get("enabled", True)),
                "locked": bool(data.get("locked", False)),
            }
        )
    captions.sort(key=lambda c: (c["start_sec"], c["end_sec"], c["id"]))
    return captions


def _studio_read(root: Path) -> dict[str, Any]:
    # Read studio objects and authoring JSX view; tolerate transient revision
    # skew once so returned state describes one revision when idle.
    for _ in range(2):
        snapshot = get_studio(root, include_source=True)
        revision = snapshot["graph_revision"]
        source_error = ""
        try:
            authoring = get_authoring_view(root, include_source=True)
        except ValueError as exc:
            source = ""
            source_error = str(exc)
            break
        if authoring["graph_revision"] == revision:
            source = authoring["source"]
            break
    else:
        raise ValueError("Project changed while reading studio state. Try again.")

    objects = snapshot["objects"]
    documents = [obj for obj in objects if obj.get("kind") == "document"]
    return {
        "source": source,
        "layers": _extract_layers(documents),
        "captions": _extract_captions(objects),
        "revision": revision,
        "document_id": documents[0]["object_id"] if documents else None,
        "worker_ready": worker_ready(),
        "graphics_ready": graphics_ready(),
        "source_error": source_error,
    }


def _active_document_draft(
    root: Path, *, revision: int, start_sec: float
) -> tuple[str, dict[str, Any], str]:
    snapshot = get_studio(root, kind="document", include_source=True)
    _check_revision(revision, snapshot["graph_revision"])
    docs = snapshot["objects"]
    if docs:
        doc = docs[0]
        data = dict(doc["data"])
        if data.get("locked"):
            raise ValueError("Unlock the graphics document before editing it")
        scene = data.get("scene")
        scene_id = (
            scene.get("id")
            if isinstance(scene, dict) and scene.get("id")
            else _DEFAULT_SCENE_ID
        )
        return doc["object_id"], data, str(scene_id)

    legacy = get_graphics_view(root, clip_id=_DEFAULT_CLIP_ID, include_source=True)
    data = {
        "format": "diffusion-graphics-v1",
        # Keep legacy project layers, but never insert the web gallery's
        # example panel and "Your title" into a user's first composition.
        "source": legacy["source"]
        if legacy["existing"]
        else (
            'export default function Graphics() { return <stage id="graphics-stage">'
            '<scene id="graphics-scene" width={960} height={540} active></scene>'
            "</stage>; }"
        ),
        "clip_id": _DEFAULT_CLIP_ID,
        "track_id": _DEFAULT_TRACK_ID,
        "position_sec": start_sec,
        "duration_sec": _DEFAULT_GRAPHICS_DURATION_SEC,
        "fps": _DEFAULT_GRAPHICS_FPS,
        "enabled": True,
        "locked": False,
        "locked_ids": [],
        "label": "Graphics",
    }
    return _DEFAULT_DOC_ID, data, _DEFAULT_SCENE_ID


def _commit_graphics_edits(
    root: Path,
    *,
    doc_id: str,
    doc_data: dict[str, Any],
    edits: list[dict[str, Any]],
    revision: int,
    label: str,
) -> dict[str, Any]:
    try:
        compiled = compile_editor(
            root,
            source=doc_data["source"],
            edits=edits,
            expected_revision=revision,
        )
        updated = {**doc_data, "source": compiled["source"]}
        return commit_studio(
            root,
            expected_revision=revision,
            changes=[{"kind": "document", "object_id": doc_id, "data": updated}],
            author="user",
            label=label,
        )
    except GraphRevisionConflict as exc:
        raise ValueError(str(exc)) from exc


def _studio_apply(root: Path, req: dict[str, Any]) -> dict[str, Any]:
    revision = _validate_revision(req.get("revision"))
    source = req.get("source")
    if not isinstance(source, str) or not source.strip():
        raise ValueError("source must be a nonempty JSX string")
    if len(source.encode("utf-8")) > MAX_SOURCE_BYTES:
        raise ValueError("source exceeds 512 KiB")
    try:
        result = apply_authoring_edit(
            root,
            expected_revision=revision,
            source=source,
            author="user",
        )
    except GraphRevisionConflict as exc:
        raise ValueError(str(exc)) from exc
    return {"message": f"Applied source (revision {result['graph_revision']})"}


def _studio_text(root: Path, req: dict[str, Any]) -> dict[str, Any]:
    revision = _validate_revision(req.get("revision"))
    text = _validate_text(req.get("text"))
    start_sec = _validate_time(req.get("time"))
    doc_id, doc_data, scene_id = _active_document_draft(
        root, revision=revision, start_sec=start_sec
    )
    layer_id = f"text-{uuid.uuid4().hex}"
    # Insert a constant placeholder element, then set the literal text via the
    # AST editor so arbitrary user text can never inject JSX or expressions.
    row = sum(e["tag"] == "text" for e in doc_data.get("elements", [])) % 5
    y = 42 + row * 87
    placeholder_jsx = (
        f'<text id="{layer_id}" x={{48}} y={{{y}}} width={{600}} height={{80}} '
        f'fontFamily="OpenEdit Sans" fontSize={{48}} color="#ffffff">New text</text>'
    )
    edits = [
        {"kind": "insert", "parent": f"index.tsx:{scene_id}", "jsx": placeholder_jsx},
        {"kind": "text", "source": f"index.tsx:{layer_id}", "text": text},
    ]
    result = _commit_graphics_edits(
        root,
        doc_id=doc_id,
        doc_data=doc_data,
        edits=edits,
        revision=revision,
        label="Add text",
    )
    return {"message": f"Text layer added (revision {result['graph_revision']})"}


def _studio_shape(root: Path, req: dict[str, Any]) -> dict[str, Any]:
    revision = _validate_revision(req.get("revision"))
    start_sec = _validate_time(req.get("time"))
    doc_id, doc_data, scene_id = _active_document_draft(
        root, revision=revision, start_sec=start_sec
    )
    layer_id = f"rect-{uuid.uuid4().hex}"
    row = sum(e["tag"] == "rect" for e in doc_data.get("elements", [])) % 3
    y = 42 + row * 152
    rect_jsx = (
        f'<rect id="{layer_id}" x={{702}} y={{{y}}} width={{200}} height={{140}} '
        f'fill="#579bdf" />'
    )
    edits = [
        {"kind": "insert", "parent": f"index.tsx:{scene_id}", "jsx": rect_jsx},
    ]
    result = _commit_graphics_edits(
        root,
        doc_id=doc_id,
        doc_data=doc_data,
        edits=edits,
        revision=revision,
        label="Add shape",
    )
    return {"message": f"Shape layer added (revision {result['graph_revision']})"}


def _studio_caption(root: Path, req: dict[str, Any]) -> dict[str, Any]:
    revision = _validate_revision(req.get("revision"))
    text = _validate_text(req.get("text"))
    start_sec = _validate_time(req.get("time"))
    cue = CaptionCue(
        text=text,
        start_sec=start_sec,
        end_sec=start_sec + _DEFAULT_CAPTION_DURATION_SEC,
    )
    caption_id = f"caption-{uuid.uuid4().hex}"
    try:
        result = commit_studio(
            root,
            expected_revision=revision,
            changes=[
                {
                    "kind": "caption",
                    "object_id": caption_id,
                    "data": cue.model_dump(mode="json"),
                }
            ],
            author="user",
            label="Add caption",
        )
    except GraphRevisionConflict as exc:
        raise ValueError(str(exc)) from exc
    return {"message": f"Caption added (revision {result['graph_revision']})"}


def _studio_delete(root: Path, req: dict[str, Any]) -> dict[str, Any]:
    revision = _validate_revision(req.get("revision"))
    target_id = _validate_id(req.get("id"))
    kind = req.get("kind")
    if kind not in ("caption", "layer"):
        raise ValueError("kind must be 'caption' or 'layer'")

    if kind == "caption":
        snapshot = get_studio(root, kind="caption")
        _check_revision(revision, snapshot["graph_revision"])
        existing = next(
            (obj for obj in snapshot["objects"] if obj["object_id"] == target_id),
            None,
        )
        if existing is None:
            raise ValueError("Caption not found")
        try:
            result = commit_studio(
                root,
                expected_revision=revision,
                changes=[{"kind": "caption", "object_id": target_id, "data": None}],
                author="user",
                label="Delete caption",
            )
        except GraphRevisionConflict as exc:
            raise ValueError(str(exc)) from exc
        return {"message": f"Caption deleted (revision {result['graph_revision']})"}

    snapshot = get_studio(root, kind="document", include_source=True)
    _check_revision(revision, snapshot["graph_revision"])
    owner = None
    target_element = None
    for doc in snapshot["objects"]:
        elements = (doc.get("data") or {}).get("elements")
        if not isinstance(elements, list):
            continue
        match = next(
            (
                el
                for el in elements
                if isinstance(el, dict)
                and el.get("id") == target_id
                and _is_visual_element(el)
            ),
            None,
        )
        if match is not None:
            owner = doc
            target_element = match
            break
    if owner is None or target_element is None:
        raise ValueError("Graphics layer not found")

    doc_data = dict(owner["data"])
    elements = doc_data["elements"]
    by_id = {
        el["id"]: el
        for el in elements
        if isinstance(el, dict) and isinstance(el.get("id"), str)
    }
    locked_ids = {
        item for item in (doc_data.get("locked_ids") or []) if isinstance(item, str)
    }
    if _layer_locked(target_id, by_id, locked_ids, bool(doc_data.get("locked", False))):
        raise ValueError("Unlock the affected layer before deleting it")

    result = _commit_graphics_edits(
        root,
        doc_id=owner["object_id"],
        doc_data=doc_data,
        edits=[{"kind": "remove", "source": f"index.tsx:{target_id}"}],
        revision=revision,
        label="Delete layer",
    )
    return {"message": f"Layer deleted (revision {result['graph_revision']})"}


def studio_request(root: Path, req: dict[str, Any]) -> dict[str, Any]:
    """Dispatch a single synchronous studio workspace request for `root`."""
    if not isinstance(req, dict):
        raise ValueError("Studio request must be a JSON object")  # noqa: TRY004 - bridge validation contract
    project_root = Path(root)
    action = req.get("action")
    if action == "studio_read":
        return _studio_read(project_root)
    if action == "studio_apply":
        return _studio_apply(project_root, req)
    if action == "studio_text":
        return _studio_text(project_root, req)
    if action == "studio_shape":
        return _studio_shape(project_root, req)
    if action == "studio_caption":
        return _studio_caption(project_root, req)
    if action == "studio_delete":
        return _studio_delete(project_root, req)
    raise ValueError(f"Unknown studio action: {action!r}")
