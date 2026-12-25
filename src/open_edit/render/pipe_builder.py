"""Frame-server pipe: melt -> rawvideo stdout -> ffmpeg single encode.

melt composes the timeline and streams raw frames; ffmpeg applies the
Remotion overlays and performs the single final encode. Audio comes from a
separate cheap melt pass (``video_off=1``) muxed by ffmpeg.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TypeAlias

from open_edit.render.encoder import EncoderSpec
from open_edit.render.profiles import RenderProfile
from open_edit.render.remotion.frame_feeder import FrameOverlaySpec


@dataclass(frozen=True)
class OverlayClip:
    position_sec: float
    duration_sec: float
    media_path: Path
    label: str = ""
    # When True, blur the base talk plate under this overlay window so
    # sharp Remotion cards read as the in-focus subject.
    blur_under: bool = False
    # ProRes/Remotion overlays carry alpha; opaque MP4 screen recordings do not.
    alpha: bool = True
    in_point_sec: float = 0.0
    z_index: int = 0
    still: bool = False
    region_effect: str | None = None
    region_strength: float = 20
    half_open: bool = False
    # Exact frame-aligned trim bounds for full-timeline derived layers (e.g.
    # materialize_layer), avoiding float-trim drift into opaque blank frames.
    source_start_frame: int | None = None
    source_end_frame: int | None = None


OverlayInput: TypeAlias = OverlayClip | FrameOverlaySpec

# Rawvideo carries no frame metadata. Match MLT's Rec.709/limited consumer
# on both the input and encoded output instead of letting SD decoders guess 601.
REC709_TAGS = (
    "-color_range", "tv", "-colorspace", "bt709",
    "-color_primaries", "bt709", "-color_trc", "bt709",
)


@dataclass(frozen=True)
class PipeCommands:
    """The three subprocess commands of one frame-server render."""
    melt_video_cmd: list[str]
    melt_audio_cmd: list[str]
    ffmpeg_cmd: list[str]
    audio_wav: Path
    frame_overlays: list[FrameOverlaySpec] = field(default_factory=list)
    frame_pipe_fds: tuple[int, ...] = ()


def _fps_string(profile: RenderProfile) -> str:
    if profile.frame_rate_den == 1:
        return str(profile.frame_rate_num)
    return f"{profile.frame_rate_num}/{profile.frame_rate_den}"


def _size(profile: RenderProfile) -> str:
    scale = getattr(profile, "scale", None)
    if scale:
        return scale
    return f"{profile.width}x{profile.height}"


def overlay_filter_chain(
    overlays: list[OverlayInput], width: int, height: int,
    *, first_overlay_input: int = 2, fps: float | None = None,
) -> list[str]:
    """Filter-graph fragments for the overlay burn (pure; formerly the
    ``burn_overlays`` helper). Returns one filter per overlay
    window; the caller joins with ``;`` and maps the last label ``[vout]``."""
    filters: list[str] = []
    blur_windows = [
        (ov.position_sec, ov.position_sec + ov.duration_sec)
        for ov in overlays
        if getattr(ov, "blur_under", False)
    ]
    if blur_windows:
        # Blur base only during focus windows; sharp elsewhere.
        enable = "+".join(
            f"between(t\\,{start:.3f}\\,{end:.3f})" for start, end in blur_windows
        )
        filters.append(
            f"[0:v]split=2[sharp][toblur];"
            f"[toblur]boxblur=20:10[blurred];"
            f"[sharp][blurred]overlay=0:0:enable='{enable}'[base]"
        )
    last = "[base]" if blur_windows else "[0:v]"
    for i, ov in enumerate(overlays, start=1):
        end = ov.position_sec + ov.duration_sec
        # A rounded decimal timestamp can skip the first frame at 2/30 s.
        # Preserve half-open windows even at fractional output frame rates.
        if fps:
            first = math.ceil(ov.position_sec * fps - 1e-8)
            stop = math.ceil(end * fps - 1e-8)
            window = f"gte(n,{first})*lt(n,{stop})"
        else:
            window = f"gte(t,{ov.position_sec})*lt(t,{end})"
        out_label = f"[v{i}]" if i < len(overlays) else "[vout]"
        ov_input = first_overlay_input + i - 1
        source_in = getattr(ov, 'in_point_sec', 0.0)
        source_start_frame = getattr(ov, 'source_start_frame', None)
        source_end_frame = getattr(ov, 'source_end_frame', None)
        if source_start_frame is not None and source_end_frame is not None:
            trim = f'trim=start_frame={source_start_frame}:end_frame={source_end_frame},'
        else:
            trim = f'trim=start={source_in}:duration={ov.duration_sec},' if source_in else ''
        if getattr(ov, 'region_effect', None):
            # The mask follows source-time keyframes; filtering uses the actual
            # composited image, including prior color/effect corrections.
            filters.append(f'{last}format=gbrp,split=2[sharp{i}][filter{i}]')
            strength = max(1, min(round(ov.region_strength), min(width, height)//4))
            filtered = f'boxblur={strength}:2' if ov.region_effect == 'blur' else (
                f'scale={max(1, width//strength)}:{max(1, height//strength)}:flags=neighbor,'
                f'scale={width}:{height}:flags=neighbor')
            filters.append(f'[filter{i}]{filtered}[changed{i}]')
            filters.append(f'[{ov_input}:v]{trim}scale={width}:{height},format=gbrp,'
                           f'setpts=PTS-STARTPTS,tpad=start_duration={ov.position_sec}:start_mode=add:color=black[mask{i}]')
            filters.append(f"[sharp{i}][changed{i}][mask{i}]maskedmerge=enable='{window}'{out_label}")
            last = f'[v{i}]'
            continue
        if ov.alpha:
            filters.append(
                f"[{ov_input}:v]{trim}scale={width}:{height},"
                f"format=rgba,"
                f"setpts=PTS-STARTPTS+{ov.position_sec}/TB[ov{i}]"
            )
        else:
            filters.append(
                f"[{ov_input}:v]{trim}scale={width}:{height},"
                f"setpts=PTS-STARTPTS+{ov.position_sec}/TB[ov{i}]"
            )
        if source_start_frame is not None and source_end_frame is not None:
            enable = f'between(n,{source_start_frame},{source_end_frame - 1})'
        elif getattr(ov, 'still', False) or getattr(ov, 'half_open', False):
            enable = window
        else:
            enable = f'between(t,{ov.position_sec:.3f},{end:.3f})'
        filters.append(
            f"{last}[ov{i}]overlay=0:0:format=auto:eof_action=pass:"
            f"enable='{enable}'"
            f"{out_label}"
        )
        last = f"[v{i}]"
    if filters:
        # Alpha overlays leave the composited frame in rgba (4:4:4), which
        # libx264 -profile:v high cannot encode (verified with real
        # HyperFrames ProRes-4444 overlay renders: x264 "high profile
        # doesn't support 4:4:4" -> rc -22). Rename the last overlay's
        # output to [vfin] and force 4:2:0 on [vout], which callers map.
        filters[-1] = filters[-1].replace("[vout]", "[vfin]", 1)
        # RGB/alpha composition needs an actual 709 conversion, not only tags.
        # format=yuv420p alone lets swscale select 601 for small canvases.
        filters.append("[vfin]scale=out_color_matrix=bt709:out_range=tv,format=yuv420p[vout]")
    return filters


def build_pipe_commands(
    melt_bin: str,
    xml_path: Path,
    output_mp4: Path,
    profile: RenderProfile,
    spec: EncoderSpec,
    overlays: list[OverlayInput],
    *,
    audio_bitrate: str = "192k",
    workdir: Path | None = None,
    frame_engine: str = "materialize",
    frame_overlays: list[FrameOverlaySpec] | None = None,
) -> PipeCommands:
    """Build melt-video, melt-audio, and ffmpeg commands for one render."""
    if frame_engine not in {"materialize", "pull"}:
        raise ValueError("frame_engine must be materialize or pull")
    size = _size(profile)
    size_w, size_h = map(int, size.split("x"))
    fps = _fps_string(profile)
    audio_wav = (workdir or output_mp4.parent) / f"{output_mp4.stem}.audio.wav"
    requested_overlays: list[OverlayInput] = list(overlays)
    if frame_overlays:
        requested_overlays.extend(frame_overlays)
    ordered_overlays = [
        overlay
        for _index, overlay in sorted(
            enumerate(requested_overlays),
            key=lambda item: (getattr(item[1], 'z_index', 0), item[0]),
        )
    ]
    normalized_overlays: list[OverlayInput] = []
    normalized_frame_overlays: list[FrameOverlaySpec] = []
    frame_pipe_fds: list[int] = []
    next_frame_fd = 3
    for overlay in ordered_overlays:
        if isinstance(overlay, FrameOverlaySpec):
            if frame_engine != "pull":
                raise ValueError("frame overlays require frame_engine='pull'")
            normalized = replace(overlay, pipe_fd=next_frame_fd)
            next_frame_fd += 1
            normalized_frame_overlays.append(normalized)
            frame_pipe_fds.append(normalized.pipe_fd)
            normalized_overlays.append(normalized)
        else:
            normalized_overlays.append(overlay)

    # IMPORTANT: use ``f=rawvideo`` (muxer), not ``format=rawvideo``.
    # ``format=`` leaves avformat on the default MPEG-PS muxer while still
    # labeling the codec rawvideo; ffmpeg ``-f rawvideo`` then misreads the
    # stream and produces green/corrupt frames (see debug session c7c4ca).
    melt_video_cmd = [
        melt_bin, '-silent', str(xml_path),
        "-consumer", "avformat:pipe:",
        "f=rawvideo",
        "vcodec=rawvideo",
        "pix_fmt=nv12",
        f"s={size}",
        f"frame_rate_num={profile.frame_rate_num}",
        f"frame_rate_den={profile.frame_rate_den}",
        # avformat consumers otherwise retain MLT's PAL pixel aspect (16:15),
        # squeezing square-pixel graphics even when s= and the XML match.
        "sample_aspect_num=1",
        "sample_aspect_den=1",
        f"display_aspect_num={size_w}",
        f"display_aspect_den={size_h}",
        "progressive=1",
        "colorspace=709",
        "color_range=tv",
    ]

    melt_audio_cmd = [
        melt_bin, '-silent', str(xml_path),
        "-consumer", f"avformat:{audio_wav}",
        "video_off=1",
        "format=wav",
    ]

    video_inputs = ["-f", "rawvideo", "-pix_fmt", "nv12", "-s", size, "-framerate", fps, *REC709_TAGS, "-i", "-"]
    audio_inputs = ["-i", str(audio_wav)]
    overlay_inputs: list[str] = []
    for ov in normalized_overlays:
        if isinstance(ov, FrameOverlaySpec):
            overlay_inputs += [
                "-thread_queue_size", "8",
                "-f", "image2pipe",
                "-vcodec", "png",
                "-framerate", str(float(ov.fps)),
                "-i", f"pipe:{ov.pipe_fd}",
            ]
        else:
            if ov.still:
                overlay_inputs += ['-loop', '1', '-framerate', fps, '-t', str(ov.duration_sec)]
            overlay_inputs += ["-i", str(ov.media_path)]

    if normalized_overlays:
        filters = overlay_filter_chain(
            normalized_overlays,
            *map(int, size.split("x")),
            fps=profile.frame_rate_num / profile.frame_rate_den,
        )
        ffmpeg_cmd = [
            "ffmpeg", "-y",
            *video_inputs, *audio_inputs, *overlay_inputs,
            "-filter_complex", ";".join(filters),
            "-map", "[vout]", "-map", "1:a?",
            "-c:v", spec.vcodec, *spec.ffmpeg_args, *REC709_TAGS,
            "-c:a", profile.acodec, "-b:a", audio_bitrate,
            str(output_mp4),
        ]
    else:
        ffmpeg_cmd = [
            "ffmpeg", "-y",
            *video_inputs, *audio_inputs,
            "-map", "0:v", "-map", "1:a?",
            "-c:v", spec.vcodec, *spec.ffmpeg_args, *REC709_TAGS,
            "-c:a", profile.acodec, "-b:a", audio_bitrate,
            str(output_mp4),
        ]

    return PipeCommands(
        melt_video_cmd=melt_video_cmd,
        melt_audio_cmd=melt_audio_cmd,
        ffmpeg_cmd=ffmpeg_cmd,
        audio_wav=audio_wav,
        frame_overlays=normalized_frame_overlays,
        frame_pipe_fds=tuple(frame_pipe_fds),
    )
