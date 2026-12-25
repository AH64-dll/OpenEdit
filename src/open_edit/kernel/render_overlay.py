"""Kernel-side composited render trigger.

Shares the HTML/FFmpeg overlay pipeline across MCP and optional agent calls.
Rendering code remains independent of HTTP and WebSocket state.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import json
import logging
import math
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from open_edit.kernel.schema_validator import validate_or_error
from open_edit.kernel.tool_result import build_failure_tool_result
from open_edit.render import html_overlay
from open_edit.render.env import RENDER_TIMEOUT_S, get_overlay_config

_LOG = logging.getLogger("open_edit.kernel.render_overlay")


def _probe_duration(mp4_path: Path) -> float:
    """Return the duration in seconds of ``mp4_path`` using ffprobe.

    Raises ``RuntimeError`` if no video stream is found or ffprobe fails.
    """
    try:
        proc = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=codec_type:format=duration", "-of", "json", str(mp4_path)],
            capture_output=True, text=True, check=False, shell=False, timeout=30,
        )
        if proc.returncode:
            raise ValueError
        info = json.loads(proc.stdout)
        if not isinstance(info, dict) or not any(
            isinstance(row, dict) and row.get("codec_type") == "video"
            for row in info.get("streams", [])
        ):
            raise ValueError
        duration = float(info["format"]["duration"])
        if not math.isfinite(duration) or duration <= 0:
            raise ValueError
        return duration
    except (OSError, subprocess.TimeoutExpired, TypeError, KeyError, ValueError) as exc:
        raise RuntimeError("Could not verify a video stream with a positive duration.") from exc


def make_should_cancel():
    """Return a cancellation predicate for the composited render pipeline.

    Callers without a cancellation callback use this always-false predicate.
    """
    return lambda: False


def _load_timeline(project_path: Path):
    """Use the export path's full project context, including asset metadata."""
    from open_edit.ir.types import Timeline
    from open_edit.kernel.export_service import project_timeline

    if not (project_path / ".open_edit" / "edit_graph.db").is_file():
        return Timeline(overlays=[])
    return project_timeline(project_path)


def _build_render_spec(project_path: Path, mode: str, hyperframes_timeout: int, *, timeline=None) -> dict:
    """Build the compositor profile using the same snapshot as its layer list."""
    overlay_cfg = get_overlay_config()
    if timeline is None:
        timeline = _load_timeline(project_path)
    # ``overlay_cfg["hyperframes_bin"]`` is ``None`` when the env var is
    # unset (see render.env.get_overlay_config); the ``or`` short-circuit
    # falls back to the runtime resolver in that case. The contract is
    # the same as for the previous ``""`` sentinel: any falsy value
    # triggers the auto-resolve. The resolver honours env > pinned > PATH.
    return {
        "width": 1920,
        "height": 1080,
        "fps": 30,
        "duration_sec": timeline.duration_sec,
        "mode": mode,
        "hyperframes_bin": overlay_cfg["hyperframes_bin"] or html_overlay._resolve_hyperframes_bin(),
        "hyperframes_timeout_s": hyperframes_timeout,
        "tmpdir": (Path(overlay_cfg["overlay_tmpdir"]) if overlay_cfg["overlay_tmpdir"]
                   else project_path / ".open_edit" / "tmp" / "overlay"),
    }


def _run_mlt_only_render(args: dict[str, Any], project_path: Path) -> dict[str, Any]:
    """Existing v1.5 bare-MLT render path.

    Shells out to ``open_edit render`` and returns the structured result.
    The ``render_spec`` argument was dropped in v1.6 — the MLT path
    does not need overlay rendering parameters.
    """
    mode = (args.get("mode") or "proxy").lower()
    if mode not in ("proxy", "final"):
        mode = "proxy"
    render_id = f"render_{os.urandom(6).hex()}"

    try:
        proc = subprocess.run(
            [sys.executable, "-I", "-m", "open_edit.cli", "render", "--mode", mode, "--json"],
            cwd=str(project_path),
            check=False,
            capture_output=True,
            text=True,
            timeout=RENDER_TIMEOUT_S,
            shell=False,
        )
    except OSError:
        return build_failure_tool_result("render_failed", render_id, detail="Could not start the installed render worker.")
    except subprocess.TimeoutExpired as exc:
        return build_failure_tool_result("timeout", render_id, detail=f"after {exc.timeout}s")

    if proc.returncode != 0:
        return build_failure_tool_result(
            "render_failed", render_id,
            detail=f"The render worker exited with status {proc.returncode}.",
        )

    # The installed CLI emits exactly one object when --json is requested.
    # Never guess a path from diagnostic text, an earlier job, or newest mtime.
    try:
        result = json.loads(proc.stdout)
        if not isinstance(result, dict) or result.get("ok") is not True or result.get("mode") != mode:
            raise ValueError
        output_path = result.get("output_path")
        if not isinstance(output_path, str) or not output_path.strip():
            raise ValueError
        p = (project_path / output_path).resolve(strict=True)
        render_root = (project_path.resolve() / ".open_edit" / "renders")
        if not p.is_relative_to(render_root) or not p.is_file() or p.stat().st_size <= 0:
            raise ValueError
    except (ValueError, RuntimeError, OSError, TypeError):
        return build_failure_tool_result("empty_render", render_id,
                                         detail="The worker did not report a valid project render.")

    try:
        duration_s = _probe_duration(p)
    except RuntimeError as exc:
        return build_failure_tool_result("no_video_stream", render_id, detail=str(exc))

    return {
        "output_path": str(p),
        "mode": mode,
        "duration_s": duration_s,
        "render_id": render_id,
    }


def run_trigger_render(args: dict[str, Any], project_path: Path) -> dict[str, Any]:
    """Server-side virtual tool: shell out to ``open_edit render``.

    Use the composited pipeline for explicit overlay requests; never label a
    plain background as a successful overlay.

    When invoked from the in-process agent loop (a running event loop),
    we can't call ``asyncio.run`` directly; the bug it would raise is
    ``RuntimeError: asyncio.run() cannot be called from a running
    event loop``. We detect the running loop and dispatch the coroutine
    to a worker thread so it blocks waiting for its result.
    """
    err = validate_or_error("trigger_render", args)
    if err is not None:
        return err

    mode = (args.get("mode") or "proxy").lower()
    if mode not in ("proxy", "final", "overlay"):
        mode = "proxy"
    if mode != "overlay":
        return _run_mlt_only_render(args, project_path)

    render_id = f"render_{os.urandom(6).hex()}"
    try:
        timeline = _load_timeline(project_path)
        if not timeline.overlays:
            return build_failure_tool_result("no_overlay", render_id,
                                             detail="No HTML overlays are present. Choose proxy or final for plain video.")
        render_spec = _build_render_spec(project_path, mode, get_overlay_config()["hyperframes_timeout_s"],
                                         timeline=timeline)
        # Fixed names inside html_overlay are safe only within one invocation's
        # private scratch directory. Publish final media under the project, not
        # a shared tmpdir that a later job can replace.
        scratch_root = Path(render_spec["tmpdir"])
        output_root = project_path.resolve() / ".open_edit" / "renders"
        if output_root.resolve() != output_root:
            raise ValueError("The project render directory must not be a symbolic link.")
        default_scratch = project_path.resolve() / ".open_edit" / "tmp" / "overlay"
        if scratch_root.absolute() == default_scratch and default_scratch.resolve() != default_scratch:
            raise ValueError("The project scratch directory must not be a symbolic link.")
        output_root.mkdir(parents=True, exist_ok=True)
        scratch_root.mkdir(parents=True, exist_ok=True)
    except Exception:
        _LOG.warning("Could not prepare the overlay timeline or render configuration.")
        return build_failure_tool_result("overlay_setup_failed", render_id,
                                         detail="Check the project timeline, render directories and HyperFrames setup.")

    def render_background() -> str:
        result = _run_mlt_only_render({"mode": "proxy"}, project_path)
        if not result.get("output_path") or result.get("error"):
            raise html_overlay.OverlayRenderError("Background render failed.", bg_path=None)
        return result["output_path"]

    try:
        asyncio.get_running_loop()
        in_loop = True
    except RuntimeError:
        in_loop = False

    try:
        with tempfile.TemporaryDirectory(prefix="overlay-", dir=scratch_root) as scratch:
            render_spec["tmpdir"] = Path(scratch)
            coro = html_overlay.render_composited(
                timeline=timeline, project_workdir=project_path, render_spec=render_spec,
                bg_renderer=render_background, should_cancel=make_should_cancel(),
            )
            if in_loop:
                with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
                    composite = Path(executor.submit(asyncio.run, coro).result())
            else:
                composite = Path(asyncio.run(coro))
            duration = _probe_duration(composite)
            # scratch may be on another volume; only expose a completed file.
            with tempfile.NamedTemporaryFile(dir=output_root, suffix=".partial", delete=False) as stage:
                pending = Path(stage.name)
            target = output_root / f"{render_id}.mp4"
            try:
                shutil.copyfile(composite, pending)
                os.replace(pending, target)
            finally:
                pending.unlink(missing_ok=True)
    except (html_overlay.OverlayRenderError, OSError, RuntimeError, ValueError):
        _LOG.warning("Overlay render did not produce a verified composite.")
        return build_failure_tool_result("overlay_render_failed", render_id,
                                         detail="The composite was not completed. A plain background is not an overlay.")
    return {"output_path": str(target), "mode": mode, "duration_s": duration, "render_id": render_id}


def main() -> int:
    """Run legacy overlay jobs in a cancellable process group."""
    import argparse

    parser = argparse.ArgumentParser(description="OpenEdit overlay render worker")
    parser.add_argument("--project", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = run_trigger_render({"mode": "overlay"}, args.project.resolve())
        output_path = result.get("output_path") or result.get("path")
        result = {**result, "ok": bool(output_path) and not result.get("error"), "mode": "overlay"}
        if output_path:
            result["output_path"] = str(output_path)
    except Exception as exc:
        result = {"ok": False, "mode": "overlay", "error": str(exc)}
    print(json.dumps(result, default=str))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
