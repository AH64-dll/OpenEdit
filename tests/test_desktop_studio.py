from __future__ import annotations

import json
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from open_edit.agent.tools.pyagent_ingest_local import ingest_local
from open_edit.desktop import edit
from open_edit.desktop_studio import studio_request
from open_edit.integrations.diffusion.graphics import DEFAULT_SOURCE
from open_edit.kernel.edit_graph_service import open_store
from open_edit.kernel.studio_service import commit_studio
from open_edit.serve.projects import _initialise_project
from open_edit.storage.edit_graph import GraphRevisionConflict


def _make_project(tmp_path: Path, name: str = "studio-project") -> Path:
    root = tmp_path / name
    root.mkdir()
    _initialise_project(root)
    return root


def _seed_document(root: Path, doc_id: str, data: dict) -> None:
    store = open_store(root)
    with store._conn() as conn:
        conn.execute(
            "INSERT INTO studio_objects(kind, object_id, revision, data) VALUES (?, ?, ?, ?)",
            ("document", doc_id, store._revision_in(conn), json.dumps(data)),
        )


def test_studio_read_empty_project(tmp_path: Path) -> None:
    root = _make_project(tmp_path)
    result = studio_request(root, {"action": "studio_read"})
    assert result["revision"] == 0
    assert result["layers"] == []
    assert result["captions"] == []
    assert '<stage id="openedit">' in result["source"]
    assert result["document_id"] is None
    assert result["source_error"] == ""
    assert isinstance(result["worker_ready"], bool)
    assert isinstance(result["graphics_ready"], bool)


def test_studio_read_includes_media_clip_source(tmp_path: Path) -> None:
    root = _make_project(tmp_path)
    video = tmp_path / "sample.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=s=320x180:r=24:d=1",
            "-c:v",
            "libx264",
            str(video),
        ],
        check=True,
    )
    ingested = ingest_local({"paths": [str(video)], "transcribe": False}, str(root))
    assert ingested["status"] == "ok"
    from open_edit.storage.assets import list_assets_from_disk

    asset_hash = list_assets_from_disk(root)[0].asset_hash
    edit(root, {"action": "append", "id": asset_hash, "revision": 0})

    result = studio_request(root, {"action": "studio_read"})
    assert result["revision"] == 1
    assert f"asset://{asset_hash}" in result["source"]
    assert result["source_error"] == ""


def test_studio_caption_lifecycle_and_undo_redo(tmp_path: Path) -> None:
    root = _make_project(tmp_path)
    # Add two captions out of chronological order; special JSX chars must stay literal.
    res1 = studio_request(
        root,
        {
            "action": "studio_caption",
            "text": "مرحبا <script>{alert(1)}</script>",
            "time": 4.5,
            "revision": 0,
        },
    )
    assert "message" in res1 and "1" in res1["message"]
    res2 = studio_request(
        root,
        {
            "action": "studio_caption",
            "text": "First caption",
            "time": 1,
            "revision": 1,
        },
    )
    assert "message" in res2

    state = studio_request(root, {"action": "studio_read"})
    assert state["revision"] == 2
    assert [c["text"] for c in state["captions"]] == [
        "First caption",
        "مرحبا <script>{alert(1)}</script>",
    ]
    assert state["captions"][0]["start_sec"] == 1.0
    assert state["captions"][0]["end_sec"] == 3.0
    assert state["captions"][1]["start_sec"] == 4.5
    assert state["captions"][1]["end_sec"] == 6.5

    first_id = state["captions"][0]["id"]
    deleted = studio_request(
        root,
        {
            "action": "studio_delete",
            "kind": "caption",
            "id": first_id,
            "revision": 2,
        },
    )
    assert "message" in deleted
    after_delete = studio_request(root, {"action": "studio_read"})
    assert after_delete["revision"] == 3
    assert len(after_delete["captions"]) == 1

    store = open_store(root)
    store.history_step("undo", 3)
    undone = studio_request(root, {"action": "studio_read"})
    assert len(undone["captions"]) == 2
    store.history_step("redo", undone["revision"])
    redone = studio_request(root, {"action": "studio_read"})
    assert len(redone["captions"]) == 1


def test_studio_validation_and_guards(tmp_path: Path) -> None:
    root = _make_project(tmp_path)
    store = open_store(root)

    with pytest.raises(ValueError, match="object"):
        studio_request(root, "not-a-dict")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="Unknown studio action"):
        studio_request(root, {"action": "studio_nope"})

    for bad_rev in (-1, True, 0.5, "0", None):
        with pytest.raises(ValueError, match="revision"):
            studio_request(
                root,
                {
                    "action": "studio_caption",
                    "text": "Hi",
                    "time": 0,
                    "revision": bad_rev,
                },
            )
    for bad_time in (-0.1, True, float("nan"), float("inf"), "1"):
        with pytest.raises(ValueError, match="time"):
            studio_request(
                root,
                {
                    "action": "studio_caption",
                    "text": "Hi",
                    "time": bad_time,
                    "revision": 0,
                },
            )
    for bad_text in ("", "   ", 123, "x" * 10_001):
        with pytest.raises(ValueError, match="text"):
            studio_request(
                root,
                {
                    "action": "studio_caption",
                    "text": bad_text,
                    "time": 0,
                    "revision": 0,
                },
            )
    with pytest.raises(ValueError, match="kind"):
        studio_request(
            root, {"action": "studio_delete", "kind": "clip", "id": "x", "revision": 0}
        )
    with pytest.raises(ValueError, match="not found"):
        studio_request(
            root,
            {
                "action": "studio_delete",
                "kind": "caption",
                "id": "missing",
                "revision": 0,
            },
        )
    with pytest.raises(ValueError, match="not found"):
        studio_request(
            root,
            {
                "action": "studio_delete",
                "kind": "layer",
                "id": "missing",
                "revision": 0,
            },
        )
    assert store.graph_revision() == 0

    # Lock protection on captions.
    commit_studio(
        root,
        expected_revision=0,
        changes=[
            {
                "kind": "caption",
                "object_id": "caption-locked",
                "data": {"text": "Stay", "start_sec": 0, "end_sec": 2, "locked": True},
            }
        ],
    )
    with pytest.raises(ValueError, match="stale"):
        studio_request(
            root,
            {"action": "studio_caption", "text": "Late", "time": 0, "revision": 0},
        )
    with pytest.raises(ValueError, match="locked"):
        studio_request(
            root,
            {
                "action": "studio_delete",
                "kind": "caption",
                "id": "caption-locked",
                "revision": 1,
            },
        )
    assert store.graph_revision() == 1


def test_studio_read_filters_visual_layers_and_locks(tmp_path: Path) -> None:
    root = _make_project(tmp_path)
    _seed_document(
        root,
        "graphics-document",
        {
            "format": "diffusion-graphics-v1",
            "source": DEFAULT_SOURCE,
            "clip_id": "graphics",
            "track_id": "graphics",
            "position_sec": 0,
            "duration_sec": 3,
            "fps": 30,
            "enabled": True,
            "locked": False,
            "locked_ids": ["group-1"],
            "label": "Graphics",
            "scene": {"id": "graphics-scene", "width": 960, "height": 540},
            "elements": [
                {"id": "graphics-scene", "tag": "scene"},
                {"id": "mask-1", "tag": "rect", "clipPath": True},
                {"id": "track-1", "tag": "keyframeTrack", "parent_id": "title"},
                {"id": "group-1", "tag": "group", "parent_id": "graphics-scene"},
                {
                    "id": "title",
                    "tag": "text",
                    "parent_id": "group-1",
                    "text": "A" * 50,
                    "hidden": True,
                },
                {"id": "panel", "tag": "rect", "parent_id": "graphics-scene"},
            ],
        },
    )

    state = studio_request(root, {"action": "studio_read"})
    assert state["document_id"] == "graphics-document"
    assert [layer["id"] for layer in state["layers"]] == ["group-1", "title", "panel"]
    by_id = {layer["id"]: layer for layer in state["layers"]}
    assert by_id["title"]["name"] == "A" * 36
    assert by_id["title"]["hidden"] is True
    assert by_id["title"]["locked"] is True  # inherited from locked group-1
    assert by_id["panel"]["locked"] is False
    assert by_id["panel"]["name"] == "panel"

    # Deleting a locked layer fails before touching the compiler or graph.
    with pytest.raises(ValueError, match="Unlock"):
        studio_request(
            root,
            {"action": "studio_delete", "kind": "layer", "id": "title", "revision": 0},
        )


def test_studio_graphics_and_apply_fail_cleanly_without_workers(tmp_path: Path) -> None:
    root = _make_project(tmp_path)
    with (
        patch(
            "open_edit.integrations.diffusion.compiler.worker_ready", return_value=False
        ),
        pytest.raises(ValueError, match="Diffusion worker"),
    ):
        studio_request(
            root,
            {"action": "studio_apply", "source": "<stage />", "revision": 0},
        )
    with patch(
        "open_edit.integrations.diffusion.graphics.graphics_ready", return_value=False
    ):
        with pytest.raises(ValueError, match="Graphics worker"):
            studio_request(
                root,
                {"action": "studio_text", "text": "Hello", "time": 0, "revision": 0},
            )
        with pytest.raises(ValueError, match="Graphics worker"):
            studio_request(root, {"action": "studio_shape", "time": 0, "revision": 0})
    assert open_store(root).graph_revision() == 0


def test_studio_graphics_edits_use_safe_canonical_pipeline(tmp_path: Path) -> None:
    root = _make_project(tmp_path)
    seen_compile: list[dict] = []
    seen_commit: list[dict] = []

    def fake_compile(project_path, *, source, expected_revision, edits=None):
        seen_compile.append(
            {
                "project_path": project_path,
                "source": source,
                "expected_revision": expected_revision,
                "edits": edits,
            }
        )
        return {"status": "ok", "source": source + "\n// compiled", "elements": []}

    def fake_commit(project_path, *, expected_revision, changes, author, label):
        seen_commit.append(
            {
                "expected_revision": expected_revision,
                "changes": changes,
                "author": author,
                "label": label,
            }
        )
        return {"status": "ok", "graph_revision": expected_revision + 1}

    malicious_text = '</text>{process.exit(1)}<text id="evil">'
    with (
        patch("open_edit.desktop_studio.compile_editor", side_effect=fake_compile),
        patch("open_edit.desktop_studio.commit_studio", side_effect=fake_commit),
    ):
        res_text = studio_request(
            root,
            {
                "action": "studio_text",
                "text": malicious_text,
                "time": 1.25,
                "revision": 0,
            },
        )
        res_shape = studio_request(
            root, {"action": "studio_shape", "time": 2.0, "revision": 0}
        )

    assert "message" in res_text and "message" in res_shape
    # User text must NOT appear inside the inserted JSX string; it goes through
    # a separate literal {'kind': 'text', ...} edit.
    assert "Your title" not in seen_compile[0]["source"]
    text_edits = seen_compile[0]["edits"]
    assert len(text_edits) == 2
    assert text_edits[0]["kind"] == "insert"
    assert malicious_text not in text_edits[0]["jsx"]
    assert text_edits[1]["kind"] == "text"
    assert text_edits[1]["text"] == malicious_text
    assert seen_commit[0]["changes"][0]["kind"] == "document"
    assert seen_commit[0]["changes"][0]["data"]["position_sec"] == 1.25
    assert seen_commit[0]["author"] == "user"

    shape_edits = seen_compile[1]["edits"]
    assert len(shape_edits) == 1
    assert shape_edits[0]["kind"] == "insert"
    assert "<rect " in shape_edits[0]["jsx"]
    assert seen_commit[1]["label"] == "Add shape"

    # Layer delete routes through remove edit on the owning document.
    _seed_document(
        root,
        "doc-a",
        {
            "format": "diffusion-graphics-v1",
            "source": DEFAULT_SOURCE,
            "clip_id": "graphics-a",
            "track_id": "graphics",
            "position_sec": 0,
            "duration_sec": 3,
            "fps": 30,
            "enabled": True,
            "locked": False,
            "locked_ids": [],
            "label": "Graphics",
            "scene": {"id": "graphics-scene", "width": 960, "height": 540},
            "elements": [{"id": "panel", "tag": "rect", "parent_id": "graphics-scene"}],
        },
    )
    with (
        patch("open_edit.desktop_studio.compile_editor", side_effect=fake_compile),
        patch("open_edit.desktop_studio.commit_studio", side_effect=fake_commit),
    ):
        res_del = studio_request(
            root,
            {"action": "studio_delete", "kind": "layer", "id": "panel", "revision": 0},
        )
    assert "message" in res_del
    assert seen_compile[2]["edits"] == [{"kind": "remove", "source": "index.tsx:panel"}]
    assert seen_commit[2]["changes"][0]["object_id"] == "doc-a"

    # studio_apply converts GraphRevisionConflict to ValueError.
    with (
        patch(
            "open_edit.desktop_studio.apply_authoring_edit",
            side_effect=GraphRevisionConflict(0, 2),
        ),
        pytest.raises(ValueError, match="stale graph revision"),
    ):
        studio_request(
            root,
            {"action": "studio_apply", "source": DEFAULT_SOURCE, "revision": 0},
        )

    # studio_apply forwards source/revision/author on success.
    with patch(
        "open_edit.desktop_studio.apply_authoring_edit",
        return_value={"status": "ok", "graph_revision": 1},
    ) as mock_apply:
        res_apply = studio_request(
            root,
            {"action": "studio_apply", "source": DEFAULT_SOURCE, "revision": 0},
        )
    assert res_apply == {"message": "Applied source (revision 1)"}
    mock_apply.assert_called_once_with(
        root, expected_revision=0, source=DEFAULT_SOURCE, author="user"
    )


def test_studio_read_survives_authoring_view_error(tmp_path: Path) -> None:
    root = _make_project(tmp_path)
    studio_request(
        root,
        {"action": "studio_caption", "text": "Still visible", "time": 0, "revision": 0},
    )
    with patch(
        "open_edit.desktop_studio.get_authoring_view",
        side_effect=ValueError("legacy speed effect unsupported"),
    ):
        state = studio_request(root, {"action": "studio_read"})
    assert state["source"] == ""
    assert "legacy speed effect" in state["source_error"]
    assert state["revision"] == 1
    assert state["captions"][0]["text"] == "Still visible"
