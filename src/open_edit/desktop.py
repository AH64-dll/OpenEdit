"""Private, newline-delimited stdio bridge for the Rune process.

One session owns one selected project. Mutations, proposals and exports use
the same transactions and worker processes as MCP. No HTTP server is started.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import sys
from pathlib import Path

from open_edit.agent.tools.pyagent_ingest_local import ingest_local
from open_edit.kernel.edit_graph_service import open_store
from open_edit.kernel.edit_proposals import decide_proposal, get_edit_proposals
from open_edit.kernel.export_service import (
    ExportSettings,
    _project_snapshot,
    capture_export,
    export_defaults,
)
from open_edit.kernel.project_guidance import Guidance, read_guidance, save_guidance
from open_edit.kernel.render_jobs import RenderJobService
from open_edit.kernel.studio_service import commit_studio, save_editing_selection
from open_edit.mcp.config import host_config
from open_edit.serve.projects import _initialise_project
from open_edit.storage.edit_graph import GraphRevisionConflict


def project_state(root: Path) -> dict:
    store = open_store(root)
    try:
        revision, timeline, assets = _project_snapshot(root)
    except ValueError as exc:
        # An earlier client may have committed an invalid timeline. Keep Undo
        # and the review inbox available without presenting a partial edit.
        from open_edit.ir.types import Timeline
        from open_edit.storage.assets import list_assets_from_disk

        revision = store.graph_revision()
        timeline, assets = (
            Timeline(),
            {a.asset_hash: a for a in list_assets_from_disk(root)},
        )
        problem = str(exc)
    else:
        problem = ""
    history = store.history()
    media = [
        {
            "id": a.asset_hash,
            "name": Path(a.original_path).name,
            "kind": a.type,
            "length": a.duration_sec,
            "width": a.width,
            "height": a.height,
            "fps": a.fps,
        }
        for a in assets.values()
    ]
    tracks = []
    for t in timeline.tracks:
        clips = []
        for c in sorted(t.clips, key=lambda clip: clip.position_sec):
            asset = assets.get(c.asset_hash)
            clips.append(
                {
                    "id": c.clip_id,
                    "name": c.label
                    or (Path(asset.original_path).name if asset else "Graphics"),
                    "start": c.position_sec,
                    "length": c.out_point_sec - c.in_point_sec,
                    "source": c.in_point_sec,
                    "hash": c.asset_hash,
                    "locked": c.locked or t.locked,
                    "muted": c.muted,
                    "hidden": c.hidden,
                    "effects": len(c.effects),
                }
            )
        tracks.append({"id": t.track_id, "kind": t.kind, "clips": clips})
    video = next(
        (
            assets.get(c.asset_hash)
            for t in timeline.tracks
            if t.kind == "video"
            for c in t.clips
            if c.asset_hash in assets
        ),
        None,
    )
    return {
        "path": str(root),
        "name": root.name,
        "revision": revision,
        "problem": problem,
        "duration": timeline.duration_sec,
        "fps": (video and video.fps) or 30,
        "assets": sorted(media, key=lambda a: a["name"].casefold()),
        "tracks": tracks,
        "undo": bool(history["undo"]),
        "redo": bool(history["redo"]),
        "history": history["actions"][-100:],
        "proposals": get_edit_proposals(root)["proposals"],
        "guidance": read_guidance(root).model_dump(mode="json"),
    }


def edit(root: Path, req: dict) -> None:
    rev, timeline, assets = _project_snapshot(root)
    if rev != req["revision"]:
        raise GraphRevisionConflict(req["revision"], rev)
    action = req["action"]
    if action == "append":
        asset = assets.get(req["id"])
        if asset is None:
            raise ValueError(
                "Media unavailable. Refresh the project and import the file again."
            )
        kind = "audio" if asset.type == "audio" else "video"
        track = next(
            (
                t
                for t in timeline.tracks
                if t.kind == kind and t.track_id != "video_graphics"
            ),
            None,
        )
        end = (
            max(
                (
                    c.position_sec + c.out_point_sec - c.in_point_sec
                    for c in track.clips
                ),
                default=0,
            )
            if track
            else 0
        )
        op = {
            "kind": "add_clip",
            "asset_hash": asset.asset_hash,
            "position_sec": end,
            "out_point_sec": 5.0 if asset.type == "image" else asset.duration_sec,
            "track_kind": kind,
            "track_id": track.track_id
            if track
            else ("A1" if kind == "audio" else "V1"),
        }
    else:
        clip = next(
            (c for t in timeline.tracks for c in t.clips if c.clip_id == req["id"]),
            None,
        )
        if not clip:
            raise ValueError("Select a clip on the timeline first.")
        op = {"clip_id": clip.clip_id}
        if action in ("split", "trim in", "trim out"):
            at = req["time"]
            point = clip.in_point_sec + (at - clip.position_sec)
            if not clip.in_point_sec < point < clip.out_point_sec:
                raise ValueError("Move the playhead inside the selected clip.")
            if action == "split":
                op.update(kind="split_clip", at_sec=at)
            else:
                op.update(
                    kind="trim_clip",
                    new_in_point_sec=point
                    if action == "trim in"
                    else clip.in_point_sec,
                    new_out_point_sec=point
                    if action == "trim out"
                    else clip.out_point_sec,
                )
        elif action == "move":
            op.update(
                kind="move_clip",
                new_track_id=clip.track_id,
                new_position_sec=req["time"],
            )
        elif action == "mute":
            op.update(kind="set_clip_properties", muted=not clip.muted)
        elif action in ("remove", "ripple"):
            op.update(
                kind="remove_clip" if action == "remove" else "ripple_delete_clip"
            )
        else:
            raise ValueError("Unknown timeline command")
    commit_studio(
        root,
        expected_revision=rev,
        changes=[],
        ops=[op],
        label=action.capitalize() + " clip",
    )


class Session:
    def __init__(self):
        self.root = None
        self.service = RenderJobService()
        self.job = None

    async def request(self, req: dict) -> dict:
        action = req["action"]
        if self.job and action not in ("poll", "cancel"):
            raise ValueError("Finish or cancel the render first.")
        if action in ("open", "new"):
            path = Path(req["path"]).expanduser().resolve()
            if action == "new":
                if path.exists() and (not path.is_dir() or any(path.iterdir())):
                    raise ValueError("Choose a new name or an empty project folder.")
                path.mkdir(exist_ok=True)
                _initialise_project(path)
            if (path / "edit_graph.db").exists():
                raise ValueError(
                    "Legacy or ambiguous project. Open a migrated copy instead."
                )
            if not (path / ".open_edit/edit_graph.db").is_file():
                raise ValueError(
                    "Choose the project folder containing .open_edit/edit_graph.db."
                )
            state = project_state(path)
            self.root = path
            return {"project": state, "message": "Project opened"}
        root = self.root
        if root is None:
            raise ValueError("Open a project first.")
        rev = req.get("revision")
        if action in ("preview", "export"):
            settings = export_defaults(root)["settings"]
            if action == "preview":
                # Keep the sequence's aspect ratio and exact frame timebase.
                width, height = settings["width"], settings["height"]
                scale = min(1.0, 800 / max(width, height))
                size = [max(16, 2 * round(d * scale / 2)) for d in (width, height)]
                params = {
                    "encoder_backend": "cpu",
                    "scale": f"{size[0]}x{size[1]}",
                    "frame_rate_num": settings["fps_num"],
                    "frame_rate_den": settings["fps_den"],
                }
            else:
                path = Path(req["path"])
                settings.update(
                    filename=path.name,
                    folder=str(path.parent),
                    encoder="cpu",
                    quality=req.get("quality", "standard"),
                )
                params = {
                    "export": capture_export(root, rev, ExportSettings(**settings))
                }
            try:
                self.job = self.service.enqueue(
                    root.name,
                    root,
                    "proxy" if action == "preview" else "final",
                    expected_revision=rev,
                    params=params,
                )
            except Exception:
                if "export" in params:
                    shutil.rmtree(
                        root / ".open_edit/exports" / params["export"]["snapshot"],
                        ignore_errors=True,
                    )
                raise
            return {"rendering": action}
        if action in ("poll", "cancel") and self.job:
            job_id = self.job.job_id
            if action == "cancel":
                await self.service.cancel(root, job_id)
            job = self.service.get(root, job_id)
            if job and job.status in ("running", "queued", "cancelling"):
                return {"rendering": "preview" if job.mode == "proxy" else "export"}
            self.job = None
            if job and job.status == "cancelled":
                return {"message": "Render cancelled"}
            if (
                not job
                or job.status != "succeeded"
                or not job.output_path
                or not Path(job.output_path).is_file()
            ):
                raise ValueError(
                    (job and job.error) or "Render did not produce a playable file."
                )
            if job.mode == "final":
                if not (job.result or {}).get("export_verification", {}).get("passed"):
                    raise ValueError("Export verification failed.")
                return {
                    "export": job.output_path,
                    "message": "Verified export saved to " + job.output_path,
                }
            if open_store(root).graph_revision() != job.graph_revision:
                raise ValueError(
                    "Timeline changed during preview. Refresh and render again."
                )
            return {"preview": job.output_path, "message": "Preview ready"}
        if action == "poll":
            inbox = get_edit_proposals(root)
            if inbox["graph_revision"] == rev and req.get("pending") == [
                p["proposal_id"] for p in inbox["proposals"]
            ]:
                return {}
            return {"project": project_state(root), "message": "Project updated"}
        if action.startswith("studio_"):
            from open_edit.desktop_studio import studio_request

            result = studio_request(root, req)
            if action == "studio_read":
                return {"studio": result}
            return {"project": project_state(root), "message": result["message"]}
        if action == "note":
            from open_edit.storage.notes import (
                NoteSource,
                NotesStore,
                ReviewNote,
                TimestampAnchor,
            )
            from open_edit.storage.paths import ProjectPaths

            text = req["text"].strip()
            if not text or len(text) > 4000:
                raise ValueError("Enter an instruction between 1 and 4000 characters.")
            store = open_store(root)
            actual = store.graph_revision()
            if rev != actual:
                raise GraphRevisionConflict(rev, actual)
            anchor = TimestampAnchor(t_start=req["time"], t_end=req["time"])
            notes = NotesStore(ProjectPaths.for_project(root).notes_db_path)
            notes.append(
                ReviewNote(
                    project_id=store.project_id,
                    anchor=anchor,
                    text=text,
                    source=NoteSource.typed,
                )
            )
            return {"message": "Saved instruction for the agent"}
        if action == "config":
            return {
                "config": host_config(
                    root, req["format"], review_first=True, bundled_skills=True
                )
            }
        if action == "detail":
            return get_edit_proposals(root, proposal_id=req["id"])
        if action == "focus":
            save_editing_selection(
                root,
                expected_revision=rev,
                selected_ids=[req["id"]] if req.get("id") else [],
                annotation_ids=[],
                document_id=None,
                playhead_sec=req["time"],
            )
            return {"message": "Selection and playhead shared with the project agent"}
        message = "Saved"
        if action == "import":
            result = ingest_local(
                {"paths": req["paths"], "transcribe": False}, str(root)
            )
            if result["status"] != "ok":
                message = f"Imported {result.get('count', 0)}. " + str(
                    result.get("errors") or result.get("error")
                )
            else:
                message = f"Imported {result['count']} files"
        elif action in ("approve", "reject"):
            decide_proposal(
                root, proposal_id=req["id"], decision=action, expected_revision=rev
            )
            message = (
                "Proposal approved" if action == "approve" else "Proposal rejected"
            )
        elif action in ("undo", "redo"):
            open_store(root).history_step(action, rev)
        elif action == "guidance":
            saved = read_guidance(root).guidance.model_dump()
            saved.update(memory=req["memory"], remember=bool(req["memory"].strip()))
            if not saved["remember"]:
                saved["memory"] = ""
            if req.get("skill") and req["skill"] != "custom":
                saved.update(skill=req["skill"], markdown="", filename="")
            save_guidance(root, req["guidance_revision"], Guidance(**saved))
        elif action != "refresh":
            edit(root, req)
        return {"project": project_state(root), "message": message}


async def serve():
    from open_edit.runtime import activate

    activate()
    session = Session()
    output = sys.stdout
    sys.stdout = sys.stderr
    try:
        while line := await asyncio.to_thread(sys.stdin.readline):
            try:
                response = await session.request(json.loads(line))
                data = json.dumps(response, allow_nan=False)
            except Exception as exc:  # noqa: BLE001 - isolate malformed bridge requests
                data = json.dumps({"error": str(exc)[:2000] or type(exc).__name__})
            print(data, file=output, flush=True)
    finally:
        await session.service.shutdown()


if __name__ == "__main__":
    asyncio.run(serve())
