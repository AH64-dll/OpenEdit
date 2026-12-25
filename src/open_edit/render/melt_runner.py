"""Melt subprocess execution: command building, timeout, and cache mediation."""
from __future__ import annotations

import contextlib
import dataclasses
import os
import re
import subprocess
import sys
import threading
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from open_edit.render.cache import RenderCache
from open_edit.render.pipe_builder import PipeCommands
from open_edit.render.profiles import RenderProfile, profile_to_mlt_args
from open_edit.render.remotion.frame_feeder import FrameFeeder, FrameFeederError


class MeltTimeoutError(Exception):
    """Raised when melt exceeds its wall-clock budget."""


class MeltRunner:
    """Build and run melt commands, mediating the render cache.

    Cache lookup happens before emit (fresh hits short-circuit the render);
    ``cache_put`` stores the final MP4 after overlay burning.
    """

    def __init__(
        self,
        melt_bin: str,
        cache: RenderCache | None = None,
        nice_level: int = 10,
        encoder_backend: str | None = None,
    ):
        self.melt_bin = melt_bin
        self.cache = cache
        self.nice_level = nice_level
        self.encoder_backend = encoder_backend

    def cached(self, key: str) -> Path | None:
        """Look up a cached render for ``key`` (None if absent)."""
        if self.cache is None:
            return None
        return self.cache.get(key)

    def is_fresh(self, path: Path) -> bool:
        """True if the cached file is younger than the cache freshness window."""
        if self.cache is None:
            return False
        return self.cache.is_fresh(path)

    def cache_put(self, key: str, source_path: str | Path) -> Path:
        """Copy ``source_path`` into the cache under ``key``. Returns the cached path."""
        if self.cache is None:
            return Path(source_path)
        return self.cache.put(key, source_path)

    def build_command(
        self,
        xml_path: Path,
        output_mp4: Path,
        profile: RenderProfile,
        mode: str = "proxy",
    ) -> list[str]:
        """Build the melt command line."""
        args = [self.melt_bin, '-silent', str(xml_path), "-consumer", f"avformat:{output_mp4}"]
        args += profile_to_mlt_args(profile, backend=self.encoder_backend, mode=mode)
        if self.nice_level > 0 and os.name == "posix":
            return ["nice", "-n", str(self.nice_level), *args]
        return args

    def run(
        self,
        xml_path: Path,
        output_mp4: Path,
        profile: RenderProfile,
        mode: str,
        timeout_s: float,
    ) -> subprocess.CompletedProcess:
        """Run melt against ``xml_path``; raise MeltTimeoutError on timeout."""
        cmd = self.build_command(xml_path, output_mp4, profile, mode=mode)
        try:
            return subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout_s)
        except subprocess.TimeoutExpired as exc:
            raise MeltTimeoutError(f"melt timed out after {timeout_s:g}s") from exc


class PipeRunError(RuntimeError):
    """Raised when a frame-server pipe fails or exceeds its wall-clock budget."""


@dataclasses.dataclass
class PipeResult:
    """Outcome of a frame-server pipe run."""
    returncode: int
    melt_rc: int
    ffmpeg_rc: int
    stderr: str
    elapsed_sec: float = 0.0
    audio_elapsed_sec: float = 0.0
    melt_elapsed_sec: float = 0.0
    ffmpeg_elapsed_sec: float = 0.0
    frames_requested: int = 0
    frame_elapsed_sec: float = 0.0
    frame_error: str = ""
    # Video frames FFmpeg reported writing; None when it reported no count.
    frames_encoded: int | None = None


# Legacy private frame consumers can read fixed fd numbers instead of FFmpeg's
# explicit pipe:N arguments. Remap only in that child, never in the editor.
_FRAME_EXEC = """import fcntl, os, sys
n = int(sys.argv[1])
src = list(map(int, sys.argv[2:2+n]))
dst = list(map(int, sys.argv[2+n:2+2*n]))
cmd = sys.argv[2+2*n:]
copies = [fcntl.fcntl(fd, fcntl.F_DUPFD, max(dst + src) + 1) for fd in src]
for fd in src:
    os.close(fd)
for fd, target in zip(copies, dst):
    os.dup2(fd, target, inheritable=True)
    os.close(fd)
os.execvp(cmd[0], cmd)
"""


def _frame_input_command(cmd, logical, actual):
    """Bind FFmpeg -i pipe:N inputs to the pipe descriptors we already own."""
    args = list(cmd)
    mapping = {f"pipe:{target}": fd for target, fd in zip(logical, actual, strict=True)}
    seen = set()
    for i in range(1, len(args)):
        if args[i - 1] == "-i" and args[i] in mapping:
            token = args[i]
            seen.add(token)
            args[i] = f"pipe:{mapping[token]}"
    if len(seen) == len(mapping):
        return args
    return [sys.executable, "-I", "-S", "-c", _FRAME_EXEC, str(len(actual)),
            *map(str, actual), *map(str, logical), *cmd]


def _terminate_process(process: Any) -> None:
    if process is None or process.poll() is not None:
        return
    with contextlib.suppress(OSError):
        process.kill()
    with contextlib.suppress(OSError, subprocess.TimeoutExpired):
        process.wait(timeout=2)


def _close_frame_clients(
    clients: Sequence[object],
    feeders: Sequence[FrameFeeder],
) -> None:
    seen: set[int] = set()
    resources: list[object] = list(clients)
    resources.extend(getattr(feeder, "client", None) for feeder in feeders)
    for resource in resources:
        if resource is None or id(resource) in seen:
            continue
        seen.add(id(resource))
        close = getattr(resource, "close", None)
        if callable(close):
            with contextlib.suppress(Exception):
                close()


def _run_pipe_with_frame_feeders(
    cmds: PipeCommands,
    *,
    timeout_s: float,
    frame_clients: Sequence[object],
    supplied_feeders: Sequence[FrameFeeder],
    active_feeders: list[FrameFeeder],
) -> PipeResult:
    """Run the audio/video pipe and optional same-pass frame feeders."""
    import tempfile

    overall_t0 = time.monotonic()
    audio_t0 = time.monotonic()
    if not cmds.melt_audio_cmd:
        # Audio was satisfied from the wav cache (orchestrator) — skip the
        # melt-audio pass entirely and mux the cached mix below.
        audio_rc = 0
        audio_err = ""
        audio_elapsed = 0.0
    else:
        try:
            audio_proc = subprocess.run(
                cmds.melt_audio_cmd,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=timeout_s,
            )
        except subprocess.TimeoutExpired:
            raise PipeRunError(f"melt-audio timed out after {timeout_s:g}s") from None
        audio_rc = audio_proc.returncode
        audio_err = audio_proc.stderr or ""
        if audio_rc != 0:
            return PipeResult(
                audio_rc,
                audio_rc,
                -1,
                f"melt-audio failed:\n{audio_err.strip()}",
                elapsed_sec=time.monotonic() - overall_t0,
                audio_elapsed_sec=time.monotonic() - audio_t0,
            )
        audio_elapsed = time.monotonic() - audio_t0

    frame_overlays = list(cmds.frame_overlays)
    if frame_overlays and os.name != "posix":
        raise PipeRunError("same-pass frame feeding requires POSIX inherited descriptors")
    if frame_overlays:
        if supplied_feeders:
            if len(supplied_feeders) != len(frame_overlays):
                raise PipeRunError("frame feeder count does not match frame overlay count")
            feeders = list(supplied_feeders)
        else:
            if len(frame_clients) != len(frame_overlays):
                raise PipeRunError("frame client count does not match frame overlay count")
            feeders = [
                FrameFeeder(client, overlay)
                for client, overlay in zip(frame_clients, frame_overlays, strict=True)
            ]
        active_feeders.extend(feeders)
        frame_pipe_fds = tuple(cmds.frame_pipe_fds)
        if not frame_pipe_fds:
            frame_pipe_fds = tuple(
                overlay.pipe_fd
                for overlay in frame_overlays
                if overlay.pipe_fd is not None
            )
        if len(frame_pipe_fds) != len(frame_overlays) or any(
            fd is None or fd < 3 for fd in frame_pipe_fds
        ):
            raise PipeRunError("frame overlay descriptors are incomplete")
        if len(set(frame_pipe_fds)) != len(frame_pipe_fds):
            raise PipeRunError("frame overlay descriptors must be unique")
    else:
        feeders = []
        frame_pipe_fds = ()

    deadline = time.monotonic() + timeout_s
    with tempfile.TemporaryFile() as melt_err_f, tempfile.TemporaryFile() as ff_err_f:
        melt = None
        ffmpeg = None
        frame_pipes: list[tuple[int, int]] = []
        parent_writes: set[int] = set()
        feeder_errors: list[str] = []
        feeder_threads: list[threading.Thread] = []
        melt_failed_early = False
        try:
            for _ in frame_pipe_fds:
                pair = os.pipe()
                frame_pipes.append(pair)
                parent_writes.add(pair[1])
            melt = subprocess.Popen(
                cmds.melt_video_cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=melt_err_f,
            )
            ffmpeg_kwargs: dict[str, object] = {
                "stdin": melt.stdout,
                "stderr": ff_err_f,
            }
            actual = tuple(read_fd for read_fd, _ in frame_pipes)
            if actual:
                ffmpeg_kwargs["pass_fds"] = actual
            command = _frame_input_command(cmds.ffmpeg_cmd, frame_pipe_fds, actual)
            ffmpeg = subprocess.Popen(command, **ffmpeg_kwargs)
        except (OSError, ValueError) as exc:
            _terminate_process(melt)
            _terminate_process(ffmpeg)
            if melt is not None and melt.stdout is not None:
                melt.stdout.close()
            for fd in parent_writes:
                os.close(fd)
            raise PipeRunError(f"pipe spawn failed: {exc}") from None
        finally:
            # Popen duplicates these into the child. No later cleanup may touch
            # these parent fd numbers: another concurrent render can reuse them.
            for read_fd, _ in frame_pipes:
                os.close(read_fd)

        assert melt is not None
        assert ffmpeg is not None
        assert melt.stdout is not None
        melt.stdout.close()

        def _feed(feeder: FrameFeeder, write_fd: int) -> None:
            try:
                with os.fdopen(write_fd, "wb", buffering=0) as output:
                    feeder.write_frames(output, output_fps=feeder.overlay.fps)
            except FrameFeederError as exc:
                feeder_errors.append(exc.detail)
            except (BrokenPipeError, OSError) as exc:
                feeder_errors.append(str(exc)[:512])
            except Exception as exc:
                feeder_errors.append(str(exc)[:512])

        ffmpeg_wait_t0 = time.monotonic()
        try:
            for index, (feeder, (_read_fd, write_fd)) in enumerate(
                zip(feeders, frame_pipes, strict=True)
            ):
                thread = threading.Thread(
                    target=_feed, args=(feeder, write_fd),
                    name=f"open-edit-frame-feeder-{index}", daemon=True,
                )
                thread.start()
                parent_writes.discard(write_fd)  # fdopen in the feeder owns it.
                feeder_threads.append(thread)
            while ffmpeg.poll() is None:
                if feeder_errors:
                    _terminate_process(melt)
                    _terminate_process(ffmpeg)
                    raise PipeRunError(
                        f"frame feeder failed: {feeder_errors[0][:512]}"
                    )
                if melt.poll() is not None and melt.returncode != 0:
                    melt_failed_early = True
                    _terminate_process(ffmpeg)
                    break
                if time.monotonic() >= deadline:
                    _terminate_process(melt)
                    _terminate_process(ffmpeg)
                    raise PipeRunError(
                        f"render pipe timed out after {timeout_s:g}s"
                    )
                time.sleep(0.01)
            ffmpeg_rc = ffmpeg.wait(timeout=2)
        except subprocess.TimeoutExpired:
            _terminate_process(melt)
            _terminate_process(ffmpeg)
            raise PipeRunError(f"render pipe timed out after {timeout_s:g}s") from None
        except BaseException:
            _terminate_process(melt)
            _terminate_process(ffmpeg)
            raise
        finally:
            for fd in parent_writes:
                os.close(fd)
            for feeder in feeders:
                feeder.stop()
            for thread in feeder_threads:
                thread.join(timeout=2)

        if feeder_errors:
            _terminate_process(melt)
            raise PipeRunError(f"frame feeder failed: {feeder_errors[0][:512]}")
        ffmpeg_elapsed = time.monotonic() - ffmpeg_wait_t0
        melt_wait_t0 = time.monotonic()
        try:
            melt_rc = melt.wait(timeout=30)
        except subprocess.TimeoutExpired:
            _terminate_process(melt)
            melt_rc = melt.wait()
        melt_elapsed = time.monotonic() - melt_wait_t0
        def error_tail(file, size=2048):
            file.seek(0, os.SEEK_END)
            file.seek(max(0, file.tell() - size))
            return file.read().decode("utf-8", errors="replace").strip()

        melt_err = error_tail(melt_err_f)
        ff_err = error_tail(ff_err_f)
        counts = re.findall(r"frame=\s*(\d+)", error_tail(ff_err_f, 16384))

    stderr = "\n".join(
        part
        for part in (
            f"melt (rc={melt_rc}): {melt_err[-400:]}" if melt_err else "",
            f"ffmpeg (rc={ffmpeg_rc}): {ff_err[-400:]}" if ff_err else "",
        )
        if part
    )
    frame_count = sum(feeder.frames_requested for feeder in feeders)
    frame_elapsed = max(
        (feeder.elapsed_sec for feeder in feeders),
        default=0.0,
    )
    if ffmpeg_rc != 0 and not melt_failed_early:
        return PipeResult(
            ffmpeg_rc,
            melt_rc,
            ffmpeg_rc,
            stderr,
            elapsed_sec=time.monotonic() - overall_t0,
            audio_elapsed_sec=audio_elapsed,
            melt_elapsed_sec=melt_elapsed,
            ffmpeg_elapsed_sec=ffmpeg_elapsed,
            frames_requested=frame_count,
            frame_elapsed_sec=frame_elapsed,
        )
    if melt_rc != 0:
        return PipeResult(
            melt_rc,
            melt_rc,
            ffmpeg_rc,
            stderr,
            elapsed_sec=time.monotonic() - overall_t0,
            audio_elapsed_sec=audio_elapsed,
            melt_elapsed_sec=melt_elapsed,
            ffmpeg_elapsed_sec=ffmpeg_elapsed,
            frames_requested=frame_count,
            frame_elapsed_sec=frame_elapsed,
        )
    return PipeResult(
        0,
        0,
        0,
        stderr,
        elapsed_sec=time.monotonic() - overall_t0,
        audio_elapsed_sec=audio_elapsed,
        melt_elapsed_sec=melt_elapsed,
        ffmpeg_elapsed_sec=ffmpeg_elapsed,
        frames_requested=frame_count,
        frame_elapsed_sec=frame_elapsed,
        frames_encoded=int(counts[-1]) if counts else None,
    )


def run_pipe(
    cmds: PipeCommands,
    *,
    timeout_s: float,
    frame_clients: Sequence[object] = (),
    frame_feeders: Sequence[FrameFeeder] = (),
) -> PipeResult:
    """Run melt, ffmpeg, and optional same-pass Remotion frame feeders."""
    clients = list(frame_clients)
    active_feeders: list[FrameFeeder] = list(frame_feeders)
    try:
        # melt can rarely exit with success without sending one frame. FFmpeg then
        # also succeeds and writes a file that has sound but no picture.
        attempts = 1 if cmds.frame_overlays else 2
        for _ in range(attempts):
            result = _run_pipe_with_frame_feeders(
                cmds,
                timeout_s=timeout_s,
                frame_clients=clients,
                supplied_feeders=frame_feeders,
                active_feeders=active_feeders,
            )
            if result.returncode != 0 or result.frames_encoded != 0:
                return result
        raise PipeRunError(
            "The video engine produced no picture. Close other heavy programs and try again. "
            + result.stderr[-400:]
        )
    finally:
        for feeder in active_feeders:
            feeder.stop()
        _close_frame_clients(clients, active_feeders)
