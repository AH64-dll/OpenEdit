"""Rendered-frame checks for timeline gaps and still images on upper tracks."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from open_edit.ir.types import Clip, Timeline, Track
from open_edit.render.emitter import EmitterConfig, emit_timeline
from open_edit.render.encoder import EncoderSpec
from open_edit.render.melt_runner import run_pipe
from open_edit.render.pipe_builder import build_pipe_commands
from open_edit.render.profiles import RenderProfile
from open_edit.render.timeline_plan import build_render_plan
from open_edit.storage.assets import AssetStore

pytestmark = pytest.mark.skipif(
    not (shutil.which("ffmpeg") and shutil.which("melt")), reason="ffmpeg and melt required"
)
FPS = 25
PROFILE = RenderProfile(name="test", width=160, height=90, frame_rate_num=FPS, frame_rate_den=1)


@pytest.fixture
def media(tmp_path: Path) -> tuple[AssetStore, dict[str, str]]:
    def ffmpeg(*args: str) -> None:
        subprocess.run(["ffmpeg", "-v", "error", "-y", *args], check=True)

    blue, tone, half = tmp_path / "blue.mp4", tmp_path / "tone.wav", tmp_path / "half.png"
    ffmpeg("-f", "lavfi", "-i", f"color=blue:s=160x90:r={FPS}:d=2", "-pix_fmt", "yuv420p", str(blue))
    ffmpeg("-f", "lavfi", "-i", "sine=300:d=3", str(tone))
    # Left half fully transparent, right half 50% red.
    image = Image.new("RGBA", (160, 90), (255, 0, 0, 128))
    image.paste((255, 0, 0, 0), (0, 0, 80, 90))
    image.save(half)
    store = AssetStore(tmp_path / ".open_edit" / "assets")
    return store, {p.stem: store.ingest(p, transcribe=False).asset_hash for p in (blue, tone, half)}


def _clip(asset_hash: str, start: float, length: float, *, kind: str = "video", source: float = 0.0) -> Clip:
    return Clip(clip_id=f"{asset_hash[:6]}-{start}", asset_hash=asset_hash, track_id="t", track_kind=kind,
                position_sec=start, in_point_sec=source, out_point_sec=source + length)


def _render(tmp_path: Path, store: AssetStore, tracks: list[Track], duration: float) -> np.ndarray:
    plan = build_render_plan(Timeline(tracks=tracks, duration_sec=duration), [], store, "final",
                             frame_profile=PROFILE, enqueue_missing_proxies=False)
    xml, output = tmp_path / "plan.mlt", tmp_path / "out.mp4"
    xml.write_text(emit_timeline(plan.melt_timeline, EmitterConfig(profile=PROFILE.model_dump()),
                                 asset_paths=plan.asset_paths), encoding="utf-8")
    spec = EncoderSpec(vcodec="libx264", melt_args=(), ffmpeg_args=("-crf", "12"))
    result = run_pipe(build_pipe_commands("melt", xml, output, PROFILE, spec, plan.overlay_clips,
                                          workdir=tmp_path), timeout_s=60)
    assert result.returncode == 0, result.stderr
    raw = subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(output), "-f", "rawvideo",
                                   "-pix_fmt", "rgb24", "-"])
    frames = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 90, 160, 3)
    assert len(frames) == round(duration * FPS)
    return frames


def test_gaps_and_audio_tail_render_black(tmp_path: Path, media) -> None:
    store, ids = media
    frames = _render(tmp_path, store, [
        Track(track_id="V1", kind="video", clips=[_clip(ids["blue"], 0.4, 0.4), _clip(ids["blue"], 1.2, 0.4)]),
        Track(track_id="A1", kind="audio", clips=[_clip(ids["tone"], 0, 2, kind="audio")]),
    ], 2.0)
    for i, frame in enumerate(frames):
        shown = 10 <= i < 20 or 30 <= i < 40
        assert (frame[45, 80, 2] > 200) == shown, i
        assert shown or frame.max() < 30, i


def test_audio_only_timeline_renders_black(tmp_path: Path, media) -> None:
    store, ids = media
    frames = _render(tmp_path, store, [
        Track(track_id="A1", kind="audio", clips=[_clip(ids["tone"], 0, 1, kind="audio")]),
    ], 1.0)
    assert frames.max() < 30


@pytest.mark.parametrize("source", [0.0, 1.0])
def test_upper_track_image_lasts_and_keeps_alpha(tmp_path: Path, media, source: float) -> None:
    store, ids = media
    frames = _render(tmp_path, store, [
        Track(track_id="V1", kind="video", clips=[_clip(ids["blue"], 0, 2)]),
        Track(track_id="V2", kind="video", clips=[_clip(ids["half"], 0.4, 1.2, source=source)]),
    ], 2.0)
    for i, frame in enumerate(frames):
        left, right = frame[45, 30], frame[45, 130]
        assert left[0] < 40 and left[2] > 200, i
        assert (90 < right[0] < 165) == (10 <= i < 40), i


def test_layer_pass_can_keep_transparent_gaps(media) -> None:
    _, ids = media
    timeline = Timeline(tracks=[Track(track_id="V2", kind="video", clips=[_clip(ids["blue"], 1, 1)])], duration_sec=3)
    assert "<blank" not in emit_timeline(timeline)
    xml = emit_timeline(timeline, background=False)
    assert xml.count("<blank") == 2 and "timeline_background" not in xml
