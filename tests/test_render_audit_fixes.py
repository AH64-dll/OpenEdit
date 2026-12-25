"""Targeted regression tests for Orca render backend audit fixes.

All media fixtures are tiny silent video/audio clips generated on the fly in
pytest's tmp_path. No user media is read or referenced.
"""
from __future__ import annotations

import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest

from open_edit.ir.types import Clip, Effect, Timeline, Track, VisualTransition
from open_edit.render.cuda_fastpath import run_cuda_fastpath
from open_edit.render.emitter import EmitterConfig, emit_timeline
from open_edit.render.encoder import (
    EncoderSpec,
    apply_overrides,
    detect_gpu_vcodec,
    select_encoder,
)
from open_edit.render.ffmpeg_probe import detect_silence_spans
from open_edit.render.layer_effects import materialize_layer
from open_edit.render.melt_runner import run_pipe
from open_edit.render.pipe_builder import (
    OverlayClip,
    build_pipe_commands,
    overlay_filter_chain,
)
from open_edit.render.preview_pipe import build_preview_pipe_commands
from open_edit.render.preview_video_renderer import HostPreviewVideoRenderer
from open_edit.render.profiles import RenderProfile
from open_edit.render.silence_compress import build_keep_ranges, compress_silence
from open_edit.render.timeline_plan import (
    _video_track_overlay_clips,
    build_render_plan,
    timeline_for_melt,
)
from open_edit.render.visual_transitions import transition_overlay
from open_edit.storage.assets import AssetStore

HAS_FFMPEG = shutil.which("ffmpeg") is not None
HAS_MELT = shutil.which("melt") is not None


def _make_color_clip(path: Path, color: str, duration: float = 2.0, size: str = "160x90", fps: int = 30) -> Path:
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-y",
            "-f", "lavfi", "-i", f"color=c={color}:s={size}:r={fps}:d={duration}",
            "-f", "lavfi", "-i", f"anullsrc=r=48000:cl=stereo:d={duration}",
            "-shortest",
            "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "64k",
            str(path),
        ],
        check=True,
    )
    return path


def _read_frames_rgb(path: Path, width: int = 160, height: int = 90) -> np.ndarray:
    raw = subprocess.check_output(
        ["ffmpeg", "-v", "error", "-i", str(path), "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    )
    return np.frombuffer(raw, dtype=np.uint8).reshape(-1, height, width, 3)


def _ingest(project_dir: Path, source: Path) -> tuple[AssetStore, str]:
    store = AssetStore(project_dir / ".open_edit" / "assets")
    asset = store.ingest(source, transcribe=False)
    return store, asset.asset_hash


# ---------------------------------------------------------------------------
# 1. Layer effect + fractional-frame position: no opaque white blank flash
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not (HAS_FFMPEG and HAS_MELT), reason="ffmpeg and melt required")
def test_v2_effect_fractional_position_has_no_white_blank_frame(tmp_path: Path) -> None:
    red = _make_color_clip(tmp_path / "red.mp4", "red", duration=2.0)
    green = _make_color_clip(tmp_path / "green.mp4", "green", duration=2.0)
    store, h_red = _ingest(tmp_path, red)
    _, h_green = _ingest(tmp_path, green)

    profile = RenderProfile(name="test", width=160, height=90, frame_rate_num=30, frame_rate_den=1)
    timeline = Timeline(
        tracks=[
            Track(
                track_id="v1",
                kind="video",
                clips=[
                    Clip(
                        clip_id="c1",
                        asset_hash=h_red,
                        track_id="v1",
                        track_kind="video",
                        position_sec=0.0,
                        in_point_sec=0.0,
                        out_point_sec=2.0,
                    )
                ],
            ),
            Track(
                track_id="v2",
                kind="video",
                clips=[
                    Clip(
                        clip_id="c2",
                        asset_hash=h_green,
                        track_id="v2",
                        track_kind="video",
                        position_sec=0.51,  # non-frame-aligned: round(0.51*30)=15
                        in_point_sec=0.0,
                        out_point_sec=1.0,
                        effects=[Effect(effect_id="e1", effect_type="brightness", params={"value": 1.0})],
                    )
                ],
            ),
        ],
        duration_sec=2.0,
    )

    plan = build_render_plan(timeline, [], store, "proxy", frame_profile=profile, enqueue_missing_proxies=False)
    assert len(plan.overlay_clips) == 1
    ov = plan.overlay_clips[0]
    assert ov.source_start_frame == 15
    assert ov.source_end_frame == 45

    xml_path = tmp_path / "plan.mlt"
    xml_path.write_text(
        emit_timeline(plan.melt_timeline, EmitterConfig(profile=profile.model_dump()), asset_paths=plan.asset_paths),
        encoding="utf-8",
    )
    out_mp4 = tmp_path / "out.mp4"
    spec = EncoderSpec(vcodec="libx264", melt_args=(), ffmpeg_args=("-preset", "veryfast", "-crf", "18"))
    cmds = build_pipe_commands("melt", xml_path, out_mp4, profile, spec, plan.overlay_clips, workdir=tmp_path)
    result = run_pipe(cmds, timeout_s=60)
    assert result.returncode == 0, result.stderr

    frames = _read_frames_rgb(out_mp4)
    assert len(frames) == 60
    # Previously frame 44 was a solid opaque white [255,255,255] flash from <blank>.
    white_frames = [i for i, frame in enumerate(frames) if frame[45, 80].mean() > 200]
    assert white_frames == []
    # Exact frame boundaries: 0..14 red, 15..44 green, 45..59 red.
    assert frames[14, 45, 80, 0] > 180 and frames[14, 45, 80, 1] < 60
    assert all(frames[i, 45, 80, 1] > 100 and frames[i, 45, 80, 0] < 60 for i in range(15, 45))
    assert frames[45, 45, 80, 0] > 180 and frames[45, 45, 80, 1] < 60


@pytest.mark.skipif(not (HAS_FFMPEG and HAS_MELT), reason="ffmpeg and melt required")
def test_v2_effect_repeating_fraction_frame_boundary(tmp_path: Path) -> None:
    """Frame 2 at 30fps (2/30 = 0.0666666...) must not miss its first frame."""
    red = _make_color_clip(tmp_path / "red.mp4", "red", duration=1.0)
    green = _make_color_clip(tmp_path / "green.mp4", "green", duration=1.0)
    store, h_red = _ingest(tmp_path, red)
    _, h_green = _ingest(tmp_path, green)

    profile = RenderProfile(name="test", width=160, height=90, frame_rate_num=30, frame_rate_den=1)
    timeline = Timeline(
        tracks=[
            Track(
                track_id="v1",
                kind="video",
                clips=[
                    Clip(
                        clip_id="c1",
                        asset_hash=h_red,
                        track_id="v1",
                        track_kind="video",
                        position_sec=0.0,
                        in_point_sec=0.0,
                        out_point_sec=1.0,
                    )
                ],
            ),
            Track(
                track_id="v2",
                kind="video",
                clips=[
                    Clip(
                        clip_id="c2",
                        asset_hash=h_green,
                        track_id="v2",
                        track_kind="video",
                        position_sec=2.0 / 30.0,
                        in_point_sec=0.0,
                        out_point_sec=0.5,
                        effects=[Effect(effect_id="e1", effect_type="brightness", params={"value": 1.0})],
                    )
                ],
            ),
        ],
        duration_sec=1.0,
    )
    plan = build_render_plan(timeline, [], store, "proxy", frame_profile=profile, enqueue_missing_proxies=False)
    xml_path = tmp_path / "plan.mlt"
    xml_path.write_text(
        emit_timeline(plan.melt_timeline, EmitterConfig(profile=profile.model_dump()), asset_paths=plan.asset_paths),
        encoding="utf-8",
    )
    out_mp4 = tmp_path / "out.mp4"
    spec = EncoderSpec(vcodec="libx264", melt_args=(), ffmpeg_args=("-preset", "veryfast", "-crf", "18"))
    result = run_pipe(
        build_pipe_commands("melt", xml_path, out_mp4, profile, spec, plan.overlay_clips, workdir=tmp_path),
        timeout_s=60,
    )
    assert result.returncode == 0, result.stderr
    frames = _read_frames_rgb(out_mp4)
    assert frames[1, 45, 80, 0] > 180
    assert frames[2, 45, 80, 1] > 100 and frames[2, 45, 80, 0] < 60
    assert frames[16, 45, 80, 1] > 100 and frames[16, 45, 80, 0] < 60
    assert frames[17, 45, 80, 0] > 180


def test_overlay_filter_chain_uses_frame_trim_when_frame_bounds_provided(tmp_path: Path) -> None:
    ov = OverlayClip(
        position_sec=0.5,
        duration_sec=1.0,
        media_path=tmp_path / "layer.mov",
        alpha=True,
        half_open=True,
        source_start_frame=15,
        source_end_frame=45,
    )
    filters = overlay_filter_chain([ov], 160, 90)
    joined = ";".join(filters)
    assert "trim=start_frame=15:end_frame=45," in joined
    assert "between(n,15,44)" in joined


# ---------------------------------------------------------------------------
# 2. Hidden base video track keeps upper visible video track as base
# ---------------------------------------------------------------------------


def test_timeline_for_melt_promotes_visible_v2_when_v1_hidden(tmp_path: Path) -> None:
    ha = "a" * 64
    hb = "b" * 64
    paths = {ha: str(tmp_path / "a.mp4"), hb: str(tmp_path / "b.mp4")}
    tl = Timeline(
        tracks=[
            Track(
                track_id="v1",
                kind="video",
                hidden=True,
                clips=[
                    Clip(
                        clip_id="c1",
                        asset_hash=ha,
                        track_id="v1",
                        track_kind="video",
                        position_sec=0.0,
                        in_point_sec=0.0,
                        out_point_sec=2.0,
                    )
                ],
            ),
            Track(
                track_id="v2",
                kind="video",
                clips=[
                    Clip(
                        clip_id="c2",
                        asset_hash=hb,
                        track_id="v2",
                        track_kind="video",
                        position_sec=0.0,
                        in_point_sec=0.0,
                        out_point_sec=2.0,
                    )
                ],
            ),
        ],
        duration_sec=2.0,
    )
    melt_tl = timeline_for_melt(tl)
    video_tracks = [t for t in melt_tl.tracks if t.kind == "video"]
    assert [t.track_id for t in video_tracks] == ["v2"]
    assert any(t.track_id == "audio:v1" for t in melt_tl.tracks)
    # v2 is now base, so it must not also be emitted as an overlay.
    assert _video_track_overlay_clips(tl, paths) == []


# ---------------------------------------------------------------------------
# 3. Preview pipe z_index ordering, scale dimensions, and hwaccel gating
# ---------------------------------------------------------------------------


def test_preview_pipe_sorts_overlays_by_z_index_and_uses_scale(tmp_path: Path) -> None:
    profile = RenderProfile(
        name="custom",
        width=640,
        height=360,
        scale="320x180",
        frame_rate_num=30,
        frame_rate_den=1,
    )
    spec = EncoderSpec(vcodec="libx264", melt_args=(), ffmpeg_args=())
    caption = OverlayClip(
        position_sec=0.0,
        duration_sec=1.0,
        media_path=tmp_path / "caption.png",
        label="caption:1",
        z_index=1000000,
    )
    hyperframes = OverlayClip(
        position_sec=0.0,
        duration_sec=1.0,
        media_path=tmp_path / "hf.mov",
        label="hyperframes",
        z_index=0,
    )
    cmds = build_preview_pipe_commands(
        melt_bin="melt",
        xml_path=tmp_path / "chunk.mlt",
        video_output=tmp_path / "video.mp4",
        audio_output=None,
        playback_output=tmp_path / "playback.mp4",
        profile=profile,
        encoder=spec,
        overlays=[caption, hyperframes],
        crop_head_frames=0,
        crop_tail_frames=0,
        core_frames=30,
        media="video",
    )
    assert cmds.video_cmd is not None
    sep = cmds.video_cmd.index("|")
    melt_cmd = cmds.video_cmd[:sep]
    ffmpeg_cmd = cmds.video_cmd[sep + 1:]
    assert "display_aspect_num=320" in melt_cmd
    assert "display_aspect_den=180" in melt_cmd
    # Lower z_index (hf.mov) must be input before higher z_index (caption.png).
    assert ffmpeg_cmd.index(str(tmp_path / "hf.mov")) < ffmpeg_cmd.index(str(tmp_path / "caption.png"))
    fc = ffmpeg_cmd[ffmpeg_cmd.index("-filter_complex") + 1]
    assert "scale=320:180" in fc


def test_pipe_builder_display_aspect_matches_scale(tmp_path: Path) -> None:
    profile = RenderProfile(
        name="custom",
        width=1920,
        height=1080,
        scale="360x640",
        frame_rate_num=30,
        frame_rate_den=1,
    )
    spec = EncoderSpec(vcodec="libx264", melt_args=(), ffmpeg_args=())
    cmds = build_pipe_commands("melt", tmp_path / "x.mlt", tmp_path / "out.mp4", profile, spec, [])
    assert "display_aspect_num=360" in cmds.melt_video_cmd
    assert "display_aspect_den=640" in cmds.melt_video_cmd


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg required")
def test_preview_video_renderer_respects_cpu_backend(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    clip = _make_color_clip(tmp_path / "src.mp4", "blue", duration=1.0)
    _, asset_hash = _ingest(tmp_path, clip)
    profile = RenderProfile(name="preview_chunk", width=640, height=360, frame_rate_num=30, frame_rate_den=1)
    timeline = Timeline(
        tracks=[
            Track(
                track_id="v1",
                kind="video",
                clips=[
                    Clip(
                        clip_id="c1",
                        asset_hash=asset_hash,
                        track_id="v1",
                        track_kind="video",
                        position_sec=0.0,
                        in_point_sec=0.0,
                        out_point_sec=1.0,
                    )
                ],
            )
        ],
        duration_sec=1.0,
    )
    monkeypatch.setenv("OPEN_EDIT_RENDER_BACKEND", "cpu")
    captured_xml: list[str] = []

    def fake_run(cmds):
        idx = cmds.video_cmd.index("|")
        xml_path = Path(cmds.video_cmd[1])
        captured_xml.append(xml_path.read_text(encoding="utf-8"))
        cmds.video_output.write_bytes(b"mp4")
        assert idx > 0

    renderer = HostPreviewVideoRenderer(tmp_path, melt_bin="melt", encoder=EncoderSpec("libx264", (), ()))
    with patch("open_edit.render.preview_chunks.run_preview_pipe", side_effect=fake_run):
        renderer.render({
            "project_dir": tmp_path,
            "timeline": timeline,
            "render_start_frame": 0,
            "render_end_frame": 30,
            "core_start_frame": 0,
            "core_end_frame": 30,
            "composition_uids": (),
            "profile": profile,
            "output_path": tmp_path / "out.mp4",
        })
    assert len(captured_xml) == 1
    assert "hwaccel" not in captured_xml[0]


# ---------------------------------------------------------------------------
# 4. encoder.detect_gpu_vcodec excludes CPU codecs & apply_overrides returns tuple
# ---------------------------------------------------------------------------


def test_detect_gpu_vcodec_returns_none_when_only_cpu_works() -> None:
    def only_cpu(vcodec: str, extra: list[str]) -> bool:
        return vcodec in ("libx264", "libx265", "libsvtav1")

    with patch("open_edit.render.encoder._probe_encoder", side_effect=only_cpu):
        for codec in ("h264", "hevc", "av1"):
            assert detect_gpu_vcodec(codec=codec) is None


def test_apply_overrides_preserves_tuple_ffmpeg_args() -> None:
    spec = select_encoder("cpu", tier="fast")
    updated = apply_overrides(spec, {"crf": 21, "preset": "superfast"})
    assert isinstance(updated.ffmpeg_args, tuple)
    assert "-crf" in updated.ffmpeg_args and "21" in updated.ffmpeg_args


# ---------------------------------------------------------------------------
# 5. emitter audio fades clamp negative durations and hit inclusive last frame
# ---------------------------------------------------------------------------


def test_audio_fade_out_hits_inclusive_last_frame_and_clamps_negative_duration() -> None:
    tl = Timeline(
        tracks=[
            Track(
                track_id="a1",
                kind="audio",
                clips=[
                    Clip(
                        clip_id="c1",
                        asset_hash="a" * 64,
                        track_id="a1",
                        track_kind="audio",
                        position_sec=0.0,
                        in_point_sec=1.0,
                        out_point_sec=2.0,
                        effects=[Effect(effect_id="f1", effect_type="audio_fade_out", params={"duration": 0.5})],
                    ),
                    Clip(
                        clip_id="c2",
                        asset_hash="a" * 64,
                        track_id="a1",
                        track_kind="audio",
                        position_sec=1.0,
                        in_point_sec=0.0,
                        out_point_sec=1.0,
                        effects=[Effect(effect_id="f2", effect_type="audio_fade_out", params={"duration": -2.0})],
                    ),
                ],
            )
        ],
        duration_sec=2.0,
    )
    xml = emit_timeline(tl, EmitterConfig(profile={"width": 160, "height": 90, "frame_rate_num": 30, "frame_rate_den": 1}))
    root = ET.fromstring(xml)
    f1 = root.find(".//filter[@id='f1']/property[@name='level']")
    f2 = root.find(".//filter[@id='f2']/property[@name='level']")
    assert f1 is not None and f1.text == "30=0;44=0;59=-80"
    assert f2 is not None and f2.text == "0=0;29=-80"


# ---------------------------------------------------------------------------
# 6. layer_effects tolerates None duration_sec from probe
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not (HAS_FFMPEG and HAS_MELT), reason="ffmpeg and melt required")
def test_materialize_layer_handles_none_duration_in_probe(tmp_path: Path) -> None:
    clip = _make_color_clip(tmp_path / "src.mp4", "green", duration=1.0)
    ha = "a" * 64
    profile = RenderProfile(name="test", width=160, height=90, frame_rate_num=30, frame_rate_den=1)
    track = Track(
        track_id="v2",
        kind="video",
        clips=[Clip(clip_id="c1", asset_hash=ha, track_id="v2", track_kind="video", position_sec=0.0, in_point_sec=0.0, out_point_sec=1.0)],
    )
    with patch("open_edit.storage.assets._probe_media", return_value={"width": 160, "height": 90, "duration_sec": None, "has_alpha": True}):
        with pytest.raises(ValueError, match="incomplete or opaque"):
            materialize_layer(track, 1.0, {ha: str(clip)}, tmp_path / "layers", profile)


# ---------------------------------------------------------------------------
# 7. silence_compress: unsorted gaps, apostrophe paths, same-path copy, empty keep
# ---------------------------------------------------------------------------


def test_build_keep_ranges_sorts_unsorted_gaps() -> None:
    # Unsorted silences used to jump cursor to 8.0 and silently drop [2.0, 5.0].
    keep = build_keep_ranges(10.0, [(6.0, 8.0), (1.0, 3.0)], max_silence_s=0.2)
    assert keep == [(0.0, 1.2), (3.0, 6.2), (8.0, 10.0)]


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg required")
def test_compress_silence_handles_apostrophe_path_and_same_file_noop(tmp_path: Path) -> None:
    folder = tmp_path / "bob's folder"
    folder.mkdir()
    src = folder / "talk's.wav"
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-y",
            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono:d=3.0",
            "-c:a", "pcm_s16le", str(src),
        ],
        check=True,
    )
    out = folder / "out.wav"
    result = compress_silence(src, out, max_silence_s=0.2, audio_only=True, gaps=[(0.0, 2.0)])
    assert result["ok"] is True
    assert result["changed"] is True
    assert out.is_file() and out.stat().st_size > 0
    # No stray .ffconcat temp files left behind.
    assert not list(folder.glob(".ffconcat*"))

    # No-op compression with input_path == output_path must not raise SameFileError.
    noop = compress_silence(out, out, max_silence_s=5.0, audio_only=True, gaps=[])
    assert noop["ok"] is True and noop["changed"] is False


def test_compress_silence_rejects_empty_keep(tmp_path: Path) -> None:
    wav = tmp_path / "all_silence.wav"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono:d=1.0", str(wav)],
        check=True,
    )
    with pytest.raises(ValueError, match="all media removed"):
        compress_silence(wav, tmp_path / "out.wav", max_silence_s=0.0, gaps=[(0.0, 1.0)])


# ---------------------------------------------------------------------------
# 8. visual_transitions clamps short clips instead of producing negative in-point
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not (HAS_FFMPEG and HAS_MELT), reason="ffmpeg and melt required")
def test_visual_transition_clamps_short_clip_in_and_out(tmp_path: Path) -> None:
    red = _make_color_clip(tmp_path / "red.mp4", "red", duration=1.0)
    green = _make_color_clip(tmp_path / "green.mp4", "green", duration=1.0)
    ha, hb = "a" * 64, "b" * 64
    profile = RenderProfile(name="test", width=160, height=90, frame_rate_num=30, frame_rate_den=1)
    spec = VisualTransition(
        transition_id="tr_short",
        kind="dissolve",
        clip_a=Clip(clip_id="ca", asset_hash=ha, track_id="v1", track_kind="video", position_sec=0.0, in_point_sec=0.0, out_point_sec=0.3),
        clip_b=Clip(clip_id="cb", asset_hash=hb, track_id="v1", track_kind="video", position_sec=0.3, in_point_sec=0.0, out_point_sec=0.3),
        track_effects=[Effect(effect_id="ignored", effect_type="transition_dissolve", params={})],
        z_index=0,
        duration_sec=1.0,  # half=0.5 > 0.3 clip duration
        position_sec=0.0,
        visible_duration_sec=1.0,
    )
    ov = transition_overlay(spec, {ha: str(red), hb: str(green)}, tmp_path / "tr", profile)
    assert ov.media_path.is_file() and ov.media_path.stat().st_size > 0


# ---------------------------------------------------------------------------
# 9. ffmpeg_probe rejects inverted time window
# ---------------------------------------------------------------------------


def test_detect_silence_spans_rejects_inverted_window(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="end_sec must be greater than start_sec"):
        detect_silence_spans(tmp_path / "dummy.wav", start_sec=5.0, end_sec=2.0)


# ---------------------------------------------------------------------------
# 10. cuda_fastpath cleans up raw_output on failure
# ---------------------------------------------------------------------------


def test_run_cuda_fastpath_cleans_up_raw_output_on_failure(tmp_path: Path) -> None:
    out_mp4 = tmp_path / "final.mp4"
    raw_mp4 = tmp_path / "final.video.mp4"

    def fake_run(cmd, **_kwargs):
        raw_mp4.write_bytes(b"partial")
        return subprocess.CompletedProcess(cmd, returncode=1, stdout="", stderr="boom")

    with (
        patch("open_edit.render.cuda_fastpath._cuda_probe", return_value=True),
        patch("open_edit.render.cuda_fastpath.build_cuda_fastpath_command", return_value=["ffmpeg", "-o", str(out_mp4)]),
        patch("open_edit.render.cuda_fastpath.subprocess.run", side_effect=fake_run),
    ):
        res = run_cuda_fastpath(
            Timeline(tracks=[], duration_sec=1.0),
            {},
            out_mp4,
            RenderProfile(name="test", width=160, height=90, frame_rate_num=30, frame_rate_den=1),
            EncoderSpec("h264_nvenc", (), ()),
        )
    assert res.used is True and res.returncode == 1
    assert not raw_mp4.exists()


@pytest.mark.skipif(not (HAS_FFMPEG and HAS_MELT), reason="requires FFmpeg and MLT")
def test_brightness_keeps_translucent_layer_edges(tmp_path):
    source = tmp_path / "layer.mov"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
         "color=red@0.25:s=160x90:r=30:d=0.5,format=argb", "-c:v", "qtrle", str(source)],
        check=True,
    )
    clip = Clip(clip_id="c1", asset_hash="a", track_id="v2", track_kind="video",
                position_sec=0, in_point_sec=0, out_point_sec=0.5,
                effects=[Effect(effect_id="b", effect_type="brightness", params={"value": 0.7})])
    result = materialize_layer(
        Track(track_id="v2", kind="video", clips=[clip]), 0.5, {"a": str(source)}, tmp_path,
        RenderProfile(name="test", width=160, height=90, frame_rate_num=30, frame_rate_den=1),
    )
    frame = subprocess.check_output(
        ["ffmpeg", "-v", "error", "-i", str(result), "-frames:v", "1",
         "-pix_fmt", "rgba", "-f", "rawvideo", "-"]
    )
    assert len(frame) == 160 * 90 * 4
    assert 170 <= frame[0] <= 185
    assert 62 <= min(frame[3::4]) <= max(frame[3::4]) <= 65


def test_caption_bounds_at_repeating_fraction(tmp_path):
    ov = OverlayClip(position_sec=2/30, duration_sec=3/30, media_path=tmp_path/"title.png", still=True)
    filters = overlay_filter_chain([ov], 160, 90, fps=30)
    assert "gte(n,2)*lt(n,5)" in ";".join(filters)


@pytest.mark.skipif(not HAS_FFMPEG, reason="requires FFmpeg")
def test_packaged_decode_probe_uses_temporary_video(tmp_path):
    from open_edit.render.cuda_fastpath import make_decode_probe
    video = make_decode_probe(tmp_path)
    assert video is not None and video.parent == tmp_path
    codec = subprocess.check_output(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=codec_name", "-of", "csv=p=0", str(video)]
    )
    assert codec.strip() == b"h264"
