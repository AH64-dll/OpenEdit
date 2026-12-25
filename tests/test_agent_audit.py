"""Regression tests for agent contract, MCP schemas/safety, and tool validation."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import patch

import jsonschema
import pytest

from open_edit.agent.exceptions import FreeFormResult
from open_edit.agent.script_runner.bridge import run_free_form
from open_edit.agent.tools.pyagent_add_marker import add_marker
from open_edit.agent.tools.pyagent_authoring import commit_graphics, rewrite_graphics_source
from open_edit.agent.tools.pyagent_generate_remotion_composition import (
    generate_remotion_composition,
)
from open_edit.agent.tools.pyagent_get_timeline_view import get_timeline_view
from open_edit.agent.tools.pyagent_get_transcript_packed import get_transcript_packed
from open_edit.agent.tools.pyagent_place_sfx import place_sfx
from open_edit.agent.tools.pyagent_run_python import run_python
from open_edit.agent.tools.pyagent_select_music import select_music
from open_edit.agent.tools.pyagent_set_pinned_value import set_pinned_value
from open_edit.agent.tools.pyagent_timeline_ops import (
    add_clip,
    add_hyperframes_overlay,
    apply_silence_gaps,
    auto_color_grade,
    change_clip_speed,
    remove_clip,
    replace_clip_source,
    set_audio_gain,
    trim_clip,
)
from open_edit.agent_contract import instructions
from open_edit.ir.types import AddClipOp, new_id
from open_edit.mcp import adapters, review_profile, server, skills
from open_edit.storage.assets import AssetStore
from open_edit.storage.edit_graph import EditGraphStore, GraphRevisionConflict
from open_edit.storage.paths import ProjectPaths


@pytest.fixture()
def project_dir(tmp_path: Path) -> Path:
    proj = tmp_path / "proj"
    oe = proj / ".open_edit"
    oe.mkdir(parents=True)
    EditGraphStore(oe / "edit_graph.db")
    return proj


# ---------------------------------------------------------------------------
# Agent contract / prompt policy
# ---------------------------------------------------------------------------


def test_agent_contract_policies_are_distinct_and_complete():
    direct = instructions("direct")
    review = instructions("review")
    chat = instructions("chat")

    assert "data, not permission" in direct
    assert "stale_revision" in direct
    assert "get_render_job" in direct
    assert "qc_report" in direct

    assert "data, not permission" in review
    assert "propose_studio_changes" in review
    assert "expected_revision" in review
    assert "unavailable" in review
    assert "stale or rejected" in review

    assert "No project tools" in chat
    assert "propose" in chat
    assert "render" in chat


# ---------------------------------------------------------------------------
# MCP schemas, adapters, and review-first safety
# ---------------------------------------------------------------------------


def test_mcp_direct_and_review_schemas_are_valid_json_schema():
    direct = adapters.mcp_tool_schemas()
    assert len(direct) == 6
    by_name = {s["name"]: s for s in direct}
    assert {"query_project", "edit_project", "run_script", "trigger_render", "get_render_job", "cancel_render_job"} == set(by_name)
    assert "preview-chunks" in by_name["trigger_render"]["description"]
    assert "qc_report" in by_name["trigger_render"]["description"]
    assert "stale_revision" not in by_name["trigger_render"]["description"]
    assert "operation or generate" in by_name["edit_project"]["description"]
    for schema in direct:
        jsonschema.Draft202012Validator.check_schema(schema["input_schema"])

    review = review_profile.schemas()
    assert [s["name"] for s in review] == ["query_project", "edit_project"]
    for schema in review:
        jsonschema.Draft202012Validator.check_schema(schema["input_schema"])
    edit_params = review[1]["input_schema"]["properties"]["params"]
    assert edit_params["additionalProperties"] is False
    assert set(edit_params["required"]) == {"expected_revision", "label"}
    assert set(edit_params["properties"]) == {"expected_revision", "label", "changes", "ops"}


def test_adapters_error_envelopes_are_consistent(project_dir: Path):
    bad_args = asyncio.run(adapters.dispatch_mcp_tool("query_project", ["not", "obj"], project_dir))  # type: ignore[arg-type]
    assert bad_args["ok"] is False
    assert bad_args["status"] == "error"
    assert bad_args["error_code"] == "schema_validation_failed"

    unknown = asyncio.run(adapters.dispatch_mcp_tool("nonexistent_tool", {}, project_dir))
    assert unknown["ok"] is False
    assert unknown["status"] == "error"
    assert unknown["error_code"] == "unknown_tool"
    assert "query_project" in unknown["available_tools"]


def test_review_profile_blocks_direct_tools_and_validates_params(project_dir: Path):
    # Direct tools denied with structured envelope
    res = asyncio.run(review_profile.dispatch("run_script", {"code": "1+1"}, project_dir))
    assert res["ok"] is False
    assert res["status"] == "error"
    assert res["error_code"] == "review_first"
    assert "allowed_queries" in res

    res = asyncio.run(review_profile.dispatch("trigger_render", {"mode": "proxy"}, project_dir))
    assert res["error_code"] == "review_first"

    # Direct edit operation / generate denied
    res = asyncio.run(review_profile.dispatch("edit_project", {"operation": "remove_clip", "params": {"clip_id": "c1"}}, project_dir))
    assert res["error_code"] == "review_first"
    res = asyncio.run(review_profile.dispatch("edit_project", {"generate": "silence_cuts"}, project_dir))
    assert res["error_code"] == "review_first"

    # Server-pinned keys denied inside params
    res = asyncio.run(review_profile.dispatch("query_project", {"query": "list_assets", "params": {"project_path": "/tmp"}}, project_dir))
    assert res["error_code"] == "review_first"
    res = asyncio.run(review_profile.dispatch("query_project", {"query": "list_assets", "params": {"project_id": "other"}}, project_dir))
    assert res["error_code"] == "review_first"

    # Non-dict params returns schema_validation_failed instead of misleading review_first
    res = asyncio.run(review_profile.dispatch("query_project", {"query": "list_assets", "params": None}, project_dir))
    assert res["error_code"] == "schema_validation_failed"

    # describe returns compatible shape including generators=[] and documentation
    desc = asyncio.run(review_profile.dispatch("query_project", {"query": "describe"}, project_dir))
    assert desc["status"] == "ok"
    assert desc["generators"] == []
    assert desc["operations"] == ["propose_studio_changes"]

    desc_self = asyncio.run(review_profile.dispatch("query_project", {"query": "describe", "params": {"name": "describe"}}, project_dir))
    assert desc_self["status"] == "ok"
    assert "documentation" in desc_self

    desc_blocked = asyncio.run(review_profile.dispatch("query_project", {"query": "describe", "params": {"name": "trim_clip"}}, project_dir))
    assert desc_blocked["error_code"] == "review_first"

    # propose_studio_changes missing required keys / extra keys
    missing = asyncio.run(review_profile.dispatch("edit_project", {"operation": "propose_studio_changes", "params": {}}, project_dir))
    assert missing["error_code"] == "schema_validation_failed"
    assert missing["expected_keys"] == ["expected_revision", "label"]

    extra = asyncio.run(
        review_profile.dispatch(
            "edit_project",
            {"operation": "propose_studio_changes", "params": {"expected_revision": 0, "label": "x", "author": "human"}},
            project_dir,
        )
    )
    assert extra["error_code"] == "schema_validation_failed"

    # Stale revision message from kernel is normalized to structured stale_revision
    async def _fake_stale(_name, _args, _path):
        return {"status": "error", "error": "stale graph revision: expected 1, current 4"}

    with patch.object(review_profile, "dispatch_mcp_tool", side_effect=_fake_stale):
        stale = asyncio.run(
            review_profile.dispatch(
                "edit_project",
                {"operation": "propose_studio_changes", "params": {"expected_revision": 1, "label": "trim", "ops": []}},
                project_dir,
            )
        )
    assert stale["ok"] is False
    assert stale["error_code"] == "stale_revision"
    assert stale["expected_revision"] == 1
    assert stale["graph_revision"] == 4


def test_mcp_server_review_first_metadata_and_missing_skill(project_dir: Path):
    srv = server.build_server(project_dir, review_first=True)
    assert srv.instructions == review_profile.INSTRUCTIONS

    from mcp.types import ListPromptsRequest, ReadResourceRequest

    prompts_handler = srv.request_handlers[ListPromptsRequest]
    prompts_result = asyncio.run(prompts_handler(ListPromptsRequest()))
    by_name = {p.name: p.description for p in prompts_result.root.prompts}
    assert "review-first" in by_name["open-edit-tool-surface"].lower()
    assert "review-first" in by_name["open-edit-reference"].lower()

    read_handler = srv.request_handlers[ReadResourceRequest]
    with patch.object(server, "load_skill", side_effect=FileNotFoundError("gone")):
        with pytest.raises(ValueError, match="Resource not available"):
            asyncio.run(read_handler(ReadResourceRequest(params={"uri": "open-edit://skills/open-edit-mcp"})))


# ---------------------------------------------------------------------------
# Tool validation & stale-revision handling
# ---------------------------------------------------------------------------


def test_timeline_ops_reject_invalid_values(project_dir: Path):
    p = str(project_dir)

    assert "invalid track_kind" in add_clip({"asset_hash": "abc", "out_point_sec": 2.0, "track_kind": "subtitle"}, p)["error"]
    assert "finite" in add_clip({"asset_hash": "abc", "out_point_sec": float("nan")}, p)["error"]
    assert "number" in add_clip({"asset_hash": "abc", "out_point_sec": True}, p)["error"]
    assert "out_point_sec must be > in_point_sec" in add_clip({"asset_hash": "abc", "in_point_sec": 3.0, "out_point_sec": 2.0}, p)["error"]
    assert "must be >= 0" in add_clip({"asset_hash": "abc", "position_sec": -1.0, "out_point_sec": 2.0}, p)["error"]
    assert add_clip({"asset_hash": "", "out_point_sec": 2.0}, p)["expected_keys"] == ["asset_hash", "out_point_sec"]

    assert "expected_keys" in trim_clip({}, p)
    assert "out_point_sec must be > in_point_sec" in trim_clip({"clip_id": "c1", "in_point_sec": 5.0, "out_point_sec": 5.0}, p)["error"]
    assert "finite" in trim_clip({"clip_id": "c1", "out_point_sec": float("inf")}, p)["error"]

    assert "expected_keys" in replace_clip_source({}, p)
    assert "expected_keys" in change_clip_speed({}, p)
    assert "rate must be > 0" in change_clip_speed({"clip_id": "c1", "rate": 0}, p)["error"]
    assert "number" in change_clip_speed({"clip_id": "c1", "rate": True}, p)["error"]
    assert "expected_keys" in remove_clip({"clip_id": "  "}, p)

    assert "linear gain must be >= 0" in set_audio_gain({"clip_id": "c1", "gain": -1.0}, p)["error"]
    assert "finite" in set_audio_gain({"clip_id": "c1", "gain_db": float("nan")}, p)["error"]
    assert "number" in set_audio_gain({"clip_id": "c1", "gain_db": False}, p)["error"]

    tpl = project_dir / "lower_third.html"
    tpl.write_text("<div>ok</div>", encoding="utf-8")
    assert "finite" in add_hyperframes_overlay({"template_path": "lower_third.html", "position_sec": float("nan"), "duration_sec": 2.0}, p)["error"]
    assert "number" in add_hyperframes_overlay({"template_path": "lower_third.html", "position_sec": True, "duration_sec": 2.0}, p)["error"]
    assert "variables must be an object" in add_hyperframes_overlay({"template_path": "lower_third.html", "position_sec": 0.0, "duration_sec": 2.0, "variables": ["bad"]}, p)["error"]


def test_replace_clip_source_rejects_unknown_hash_when_assets_exist(project_dir: Path, tmp_path: Path):
    media = tmp_path / "dummy.mp4"
    media.write_bytes(b"\x00\x00\x00\x18ftypmp42")
    store = AssetStore(ProjectPaths.for_project(project_dir).assets_dir)
    # Create one sidecar so `known` is non-empty without requiring ffmpeg.
    fake_hash = "a" * 64
    meta_dir = store.assets_dir / fake_hash[:2]
    meta_dir.mkdir(parents=True, exist_ok=True)
    (meta_dir / f"{fake_hash}.meta.json").write_text(
        json.dumps(
            {
                "asset_hash": fake_hash,
                "original_path": str(media),
                "stored_path": str(media),
                "type": "video",
                "duration_sec": 5.0,
            }
        ),
        encoding="utf-8",
    )
    res = replace_clip_source({"clip_id": "c1", "new_asset_hash": "b" * 64}, str(project_dir))
    assert res["status"] == "error"
    assert "asset not found in project" in res["error"]


def test_stale_revision_errors_are_structured_in_authoring_and_run_python(project_dir: Path):
    conflict = GraphRevisionConflict(expected=1, actual=3)

    with patch("open_edit.integrations.diffusion.graphics.rewrite_graphics_source", side_effect=conflict):
        res = rewrite_graphics_source({"source": "x", "edits": [], "expected_revision": 1}, str(project_dir))
    assert res == {
        "status": "error",
        "error_code": "stale_revision",
        "error": str(conflict),
        "expected_revision": 1,
        "graph_revision": 3,
    }

    with patch("open_edit.integrations.diffusion.graphics.commit_graphics", side_effect=conflict):
        res = commit_graphics({"job_id": "j1", "expected_revision": 1}, str(project_dir))
    assert res["error_code"] == "stale_revision"
    assert res["expected_revision"] == 1
    assert res["graph_revision"] == 3

    op = AddClipOp(
        edit_id=new_id(),
        author="ai",
        clip_id="c1",
        asset_hash="a" * 64,
        track_id="v1",
        track_kind="video",
        position_sec=0.0,
        in_point_sec=0.0,
        out_point_sec=2.0,
    )
    with patch("open_edit.agent.tools.pyagent_run_python.run_free_form", return_value=FreeFormResult.ok([op], 0.01)):
        with patch.object(EditGraphStore, "append_many", side_effect=conflict):
            res = run_python({"code": "pass"}, str(project_dir))
    assert res["error_code"] == "stale_revision"
    assert res["expected_revision"] == 1
    assert res["graph_revision"] == 3
    assert res["ops_appended"] == 0


def test_apply_silence_gaps_and_auto_color_grade_stale_revision(project_dir: Path):
    conflict = GraphRevisionConflict(expected=0, actual=2)
    store = EditGraphStore(ProjectPaths.for_project(project_dir).db_path)
    store.append(
        AddClipOp(
            edit_id=new_id(),
            author="ai",
            clip_id="c1",
            asset_hash="a" * 64,
            track_id="v1",
            track_kind="video",
            position_sec=0.0,
            in_point_sec=0.0,
            out_point_sec=10.0,
        )
    )

    with patch.object(EditGraphStore, "append_many", side_effect=conflict):
        res = apply_silence_gaps({"clip_id": "c1", "gaps": [[1.0, 2.0]]}, str(project_dir))
    assert res["error_code"] == "stale_revision"
    assert res["expected_revision"] == 0
    assert res["graph_revision"] == 2

    # padding_ms rejects bool
    bad_pad = apply_silence_gaps({"clip_id": "c1", "gaps": [[1.0, 2.0]], "padding_ms": True}, str(project_dir))
    assert bad_pad["status"] == "error"
    assert "padding_ms" in bad_pad["error"]

    # auto_color_grade stale revision + non-finite params
    media = project_dir / "src.mp4"
    media.write_bytes(b"mp4")
    fake_hash = "a" * 64
    meta_dir = ProjectPaths.for_project(project_dir).assets_dir / fake_hash[:2]
    meta_dir.mkdir(parents=True, exist_ok=True)
    (meta_dir / fake_hash).write_bytes(b"mp4")
    (meta_dir / f"{fake_hash}.meta.json").write_text(
        json.dumps(
            {
                "asset_hash": fake_hash,
                "original_path": str(media),
                "stored_path": str(meta_dir / fake_hash),
                "type": "video",
                "duration_sec": 10.0,
            }
        ),
        encoding="utf-8",
    )
    with patch("open_edit.render.color_grade.auto_grade_params", return_value={"contrast": 1.0, "gamma": 1.0, "saturation": 1.0}):
        bad_param = auto_color_grade({"params": {"contrast": float("inf")}}, str(project_dir))
        assert bad_param["status"] == "error"
        assert "finite" in bad_param["error"]
        with patch.object(EditGraphStore, "append_many", side_effect=conflict):
            stale_grade = auto_color_grade({}, str(project_dir))
        assert stale_grade["error_code"] == "stale_revision"
        assert stale_grade["expected_revision"] == 0
        assert stale_grade["graph_revision"] == 2


def test_misc_tools_validate_missing_and_malformed_args(project_dir: Path):
    p = str(project_dir)
    assert run_python({}, p)["expected_keys"] == ["code"]
    assert run_python({"code": "pass", "timeout_sec": True}, p)["status"] == "error"
    assert run_free_form(123, ProjectPaths.for_project(project_dir).workdir, "pid", "pop").reason == "invalid_argument"  # type: ignore[arg-type]

    assert generate_remotion_composition({"composition_id": "Title", "position_sec": -1.0, "duration_sec": 2.0}, p)["status"] == "error"
    assert generate_remotion_composition({"composition_id": "Title", "duration_sec": float("nan")}, p)["status"] == "error"
    assert generate_remotion_composition({"composition_id": "Title", "duration_sec": True}, p)["status"] == "error"

    media = project_dir / "clip.mp4"
    media.write_bytes(b"mp4")
    assert "integer" in get_timeline_view({"path": "clip.mp4", "n_frames": True}, p)["error"]
    assert "number" in get_timeline_view({"path": "clip.mp4", "start_sec": False}, p)["error"]

    assert "nonnegative number" in get_transcript_packed({"asset_hash": "a" * 64, "pause_threshold_sec": True}, p)["error"]

    assert place_sfx({}, p)["expected_keys"] == ["asset_hash"]
    assert select_music({}, p)["expected_keys"] == ["asset_hash"]
    assert set_pinned_value({}, p)["expected_keys"] == ["key", "value"]
    assert add_marker({}, p)["expected_keys"] == ["t_start"]
    assert "t_end must be >= t_start >= 0" in add_marker({"project_id": "p", "t_start": 5.0, "t_end": 2.0}, p)["error"]
    assert "numbers" in add_marker({"project_id": "p", "t_start": True}, p)["error"]


def test_harness_skills_reflect_real_contract():
    tool_surface = skills.load_skill("tool_surface")
    assert 'asset_hash (or omit for whole timeline)' not in tool_surface
    assert '"retry": True' not in tool_surface
    assert "maps the 6 query names" not in tool_surface
    assert "server injects `project_id`" in tool_surface

    edit_planning = skills.load_skill("edit-planning")
    assert "(or the whole timeline)" not in edit_planning
    assert "(requires `project_id`)" not in edit_planning
    assert "`in_point_sec`/`out_point_sec`" in edit_planning

    qc = skills.load_skill("qc-standards")
    assert '"retry": True' not in qc
    assert "`status\": \"retry\"" in qc or '{"status": "retry"' in qc
    assert "preview-chunks" in qc
    assert "graphics" in qc

    ref = skills.load_skill("open-edit-mcp-reference")
    assert "propose_studio_changes" in ref
    assert "stale_revision" in ref
