import asyncio
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from open_edit.desktop import Session
from open_edit.kernel.edit_graph_service import open_store
from open_edit.kernel.pillar_tools import dispatch_edit
from open_edit.storage.edit_graph import GraphRevisionConflict


async def project(tmp_path):
    session = Session()
    root = tmp_path / "مشروع Orca"
    result = await session.request({"action": "new", "path": root})
    assert result["project"]["revision"] == 0
    source = tmp_path / "clip.mp4"
    await asyncio.to_thread(
        subprocess.run,
        [
            "ffmpeg",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=s=320x180:r=24:d=2",
            "-c:v",
            "libx264",
            str(source),
        ],
        check=True,
    )
    result = await session.request({"action": "import", "paths": [str(source)]})
    media = result["project"]["assets"][0]["id"]
    result = await session.request({"action": "append", "id": media, "revision": 0})
    return session, root, result["project"]["tracks"][0]["clips"][0]


@pytest.mark.asyncio
async def test_guarded_editor(tmp_path):
    s, root, clip = await project(tmp_path)
    with pytest.raises(ValueError):
        await s.request({"action": "new", "path": root})
    with pytest.raises(ValueError):
        await s.request({"action": "open", "path": tmp_path})
    assert s.root == root
    with pytest.raises(GraphRevisionConflict):
        await s.request({"action": "split", "revision": 0, "id": clip["id"], "time": 1})
    store = open_store(root)
    for name, params in [
        (
            "add_clip",
            {
                "asset_hash": clip["hash"],
                "track_id": "V1",
                "position_sec": 0.5,
                "out_point_sec": 1,
            },
        ),
        ("trim_clip", {"clip_id": clip["id"], "out_point_sec": 5}),
        (
            "propose_studio_changes",
            {
                "label": "outside",
                "ops": [{"kind": "split_clip", "clip_id": clip["id"], "at_sec": 3}],
            },
        ),
        (
            "propose_studio_changes",
            {
                "label": "typo",
                "ops": [
                    {"kind": "set_clip_properties", "clip_id": clip["id"], "mute": True}
                ],
            },
        ),
        (
            "propose_studio_changes",
            {
                "label": "unknown",
                "ops": [
                    {
                        "kind": "add_clip",
                        "track_id": "V2",
                        "asset_hash": "bad",
                        "position_sec": 0,
                        "out_point_sec": 1,
                    }
                ],
            },
        ),
    ]:
        res = dispatch_edit(name, {**params, "expected_revision": 1}, root)
        assert res["status"] == "error", res
        assert store.graph_revision() == 1
    params = {
        "asset_hash": clip["hash"],
        "position_sec": 2,
        "out_point_sec": 1,
    }
    assert (
        dispatch_edit("add_clip", {**params, "expected_revision": 0}, root)[
            "error_code"
        ]
        == "stale_revision"
    )
    ok = dispatch_edit("add_clip", {**params, "expected_revision": 1}, root)
    assert ok["graph_revision"] == 2
    result = await s.request({"action": "poll", "revision": 1, "pending": []})
    assert result["project"]["duration"] == 3
    assert len(result["project"]["tracks"]) == 1
    result = await s.request({"action": "undo", "revision": 2})
    assert result["project"]["duration"] == 2
    result = await s.request({"action": "redo", "revision": 3})
    assert result["project"]["duration"] == 3


@pytest.mark.asyncio
async def test_real_mcp_review(tmp_path):
    s, root, clip = await project(tmp_path)
    await s.request({"action": "focus", "time": 0.5, "revision": 1, "id": clip["id"]})
    await s.request(
        {
            "action": "guidance",
            "guidance_revision": 0,
            "skill": "qc-standards",
            "memory": "Keep titles short",
        }
    )
    await s.request(
        {"action": "note", "text": "Check this cut", "time": 0.5, "revision": 1}
    )
    cfg = await s.request({"action": "config", "format": "mcp"})
    server = json.loads(cfg["config"])["mcpServers"]["openedit"]
    async with (
        stdio_client(StdioServerParameters(**server)) as streams,
        ClientSession(*streams) as mcp,
    ):
        init = await mcp.initialize()
        assert "propose_studio_changes" in init.instructions
        assert {t.name for t in (await mcp.list_tools()).tools} == {
            "query_project",
            "edit_project",
        }

        async def query(name, /, **params):
            r = await mcp.call_tool("query_project", {"query": name, "params": params})
            assert not r.isError, r.content
            return json.loads(r.content[0].text)

        image = await mcp.call_tool(
            "query_project",
            {
                "query": "inspect_media",
                "params": {"asset_hash": clip["hash"], "start_sec": 1.99, "frames": 1},
            },
        )
        assert not image.isError and image.content[1].type == "image", image.content[:1]
        notes = await query("get_pending_notes")
        assert notes["notes"][0]["text"] == "Check this cut"
        assert notes["notes"][0]["anchor"]["t_start"] == 0.5
        brief = await query("get_editing_context", view="brief")
        assert brief["graph_revision"] == 1 and clip["id"] in str(brief)
        assert "Keep titles short" in str(
            await query("get_editing_context", view="guidance")
        )
        card = await query("describe", name="propose_studio_changes")
        assert card["examples"][2]["kind"] == "split_clip"
        args = {
            "operation": "propose_studio_changes",
            "params": {
                "label": "Split at 1 second",
                "expected_revision": 1,
                "ops": [{"kind": "split_clip", "clip_id": clip["id"], "at_sec": 1}],
            },
        }
        assert (
            await mcp.call_tool(
                "edit_project", {**args, "operation": "apply_studio_changes"}
            )
        ).isError
        r = await mcp.call_tool("edit_project", args)
        assert not r.isError, r.content
        pid = json.loads(r.content[0].text)["proposal_id"]
        state = await s.request({"action": "poll", "revision": 1, "pending": []})
        assert state["project"]["revision"] == 1
        assert state["project"]["proposals"][0]["proposal_id"] == pid
        assert (await s.request({"action": "detail", "id": pid}))["proposal"][
            "ops"
        ] == args["params"]["ops"]
        updated = await s.request({"action": "approve", "id": pid, "revision": 1})
        assert len(updated["project"]["tracks"][0]["clips"]) == 2
        assert (await query("get_edit_proposals", proposal_id=pid))["proposal"][
            "state"
        ] == "approved"
        assert (await mcp.call_tool("edit_project", args)).isError
        assert open_store(root).graph_revision() == 2


@pytest.mark.asyncio
@pytest.mark.skipif(not shutil.which("melt"), reason="requires MLT")
async def test_native_render_preview_export_reopen(tmp_path):
    s, root, clip = await project(tmp_path)
    edit = await s.request(
        {"action": "split", "revision": 1, "id": clip["id"], "time": 1}
    )
    clips = edit["project"]["tracks"][0]["clips"]
    assert len(clips) == 2
    reopened = await Session().request({"action": "open", "path": root})
    assert reopened["project"]["tracks"][0]["clips"] == clips
    outputs = []
    for mode in ["preview", "export", "export"]:
        result = await s.request(
            {"action": mode, "revision": 2, "path": str(tmp_path / "نسخة 1.mp4")}
        )
        assert result["rendering"] == mode
        await asyncio.wait_for(s.service.wait(root, s.job.job_id), 90)
        result = await s.request({"action": "poll"})
        path = Path(result[mode])
        assert path.exists() and path not in outputs
        outputs.append(path)
        probe = await asyncio.to_thread(
            subprocess.check_output,
            ["ffprobe", "-v", "error", "-of", "json", "-show_streams", str(path)],
        )
        stream = next(
            i for i in json.loads(probe)["streams"] if i["codec_type"] == "video"
        )
        assert abs(float(stream["duration"]) - 2) < 0.05
        assert stream["avg_frame_rate"] == "24/1"
        if mode == "export":
            assert (stream["width"], stream["height"], stream["nb_frames"]) == (
                320,
                180,
                "48",
            )


@pytest.mark.asyncio
async def test_agent_timeline_view(tmp_path):
    import wave

    from PIL import Image

    from open_edit.agent.tools.pyagent_get_timeline_view import get_timeline_view

    _, root, clip = await project(tmp_path)
    view = get_timeline_view({"asset_hash": clip["hash"]}, root)
    assert view["status"] == "ok", view
    assert view["n_frames"] == 10 and not view["has_audio"]
    with Image.open(view["image_path"]) as image:
        assert image.width == 1920
        image.verify()
    shutil.copy(tmp_path / "clip.mp4", root / "short.mp4")
    view = get_timeline_view(
        {"path": "short.mp4", "start_sec": 1.99, "n_frames": 2}, root
    )
    assert view["status"] == "ok" and view["end_sec"] == 2, view
    view = get_timeline_view({"path": "short.mp4", "start_sec": 2}, root)
    assert view["status"] == "error" and "end of media" in view["error"]
    with wave.open(str(root / "silent.wav"), "wb") as f:
        f.setparams((1, 2, 16000, 0, "NONE", ""))
        f.writeframes(bytes(32000))
    view = get_timeline_view({"path": "silent.wav"}, root)
    assert view["status"] == "ok" and view["has_audio"], view
    assert view["n_frames"] == 0 and view["end_sec"] == 1
