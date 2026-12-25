"""timeline_view: filmstrip + waveform + word-label composite PNG for a time range.

Ported from browser-use/video-use ``helpers/timeline_view.py`` (MIT) and
adapted to OpenEdit's data model (``WordAlignment`` instead of Scribe JSON).

This is the on-demand visual layer of the transcript-first editing
mechanism: the editing agent reads the *packed transcript* for structure and
drills into a ``timeline_view`` PNG only at decision points (ambiguous
pauses, retake comparisons, cut sanity checks, and self-eval of rendered
output). It lets non-vision models delegate a single image to a vision model
instead of dumping frames.

Layout (mirrors video-use):
    header          "{name}  {start}s -> {end}s  (duration, N frames)"
    filmstrip       10 frames, 180px tall, LANCZOS, scaled to fit
    waveform        ffmpeg showwavespic (blue), silence bands shaded
    word labels     above waveform with 4px ticks
    time ruler      6 ticks with seconds
"""

from __future__ import annotations

import io
import itertools
import json
import math
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# ---- layout constants (from video-use) ----
FRAME_H = 180
FILMSTRIP_Y = 50
WAVE_Y = 250
WAVE_H = 220
LABEL_Y = 480
CANVAS_MIN_W = 1920
BG = (18, 18, 22)
FG = (235, 235, 235)
DIM = (110, 110, 120)
WAVE_COLOR = (140, 180, 255)
SILENCE_SHADE = (50, 80, 120, 120)
SILENCE_THRESHOLD_S = 0.4
TICK_MIN_SPACING_PX = 28
N_TICKS = 6


@dataclass(frozen=True)
class MediaInfo:
    duration: float | None
    video: bool
    audio: bool


def probe_media(path: Path) -> MediaInfo:
    result = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration:stream=codec_type:stream_disposition=attached_pic",
            "-of",
            "json",
            str(path),
        ],
        check=False,
        capture_output=True,
        timeout=15,
    )
    if result.returncode:
        raise ValueError(
            "Cannot read media. Check that the project file exists and is playable."
        )
    info = json.loads(result.stdout)
    streams = {
        s["codec_type"]
        for s in info.get("streams", [])
        if not s.get("disposition", {}).get("attached_pic")
    }
    if not streams.intersection({"video", "audio"}):
        raise ValueError("No video or audio stream found.")
    duration = info.get("format", {}).get("duration")
    seconds = float(duration) if duration and duration != "N/A" else 0.0
    return MediaInfo(
        seconds if math.isfinite(seconds) and seconds > 0 else None,
        "video" in streams,
        "audio" in streams,
    )


def _image(*args: str):
    """Read a single decoded image through a pipe, leaving no temporary files."""
    from PIL import Image

    result = subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            *args,
            "-frames:v",
            "1",
            "-f",
            "image2pipe",
            "-c:v",
            "png",
            "pipe:1",
        ],
        check=False,
        capture_output=True,
        timeout=30,
    )
    if result.returncode:
        raise ValueError(
            result.stderr.decode(errors="replace")[-500:] or "Media decode failed"
        )
    if not result.stdout:
        return None
    with Image.open(io.BytesIO(result.stdout)) as frame:
        return frame.convert("RGB")


def extract_frames(video: Path, start: float, end: float, n_frames: int = 10):
    """Sample [start, end). A seek after the final frame can return no image."""
    frames = []
    for i in range(n_frames):
        t = start + i * (end - start) / n_frames
        args = (
            "-i",
            str(video),
            "-map",
            "0:V:0",
            "-vf",
            "scale=320:180:force_original_aspect_ratio=decrease",
        )
        frame = _image("-ss", f"{t:.6f}", *args)
        if frame is None and not frames:
            # An interval wholly inside the last frame has no subsequent timestamp.
            frame = _image("-ss", f"{max(0.0, t - 0.1):.6f}", *args)
        if frame is None and not frames:
            raise ValueError(
                "No video frames in this range. Choose an earlier start time."
            )
        frames.append(frame if frame is not None else frames[-1])
    return frames


def render_waveform(video: Path, start: float, end: float, width: int, height: int):
    # Limit the input. An output -t after showwavespic still reads the whole file.
    return _image(
        "-ss",
        f"{start:.6f}",
        "-t",
        f"{end - start:.6f}",
        "-i",
        str(video),
        "-filter_complex",
        f"[0:a:0]aformat=channel_layouts=mono,showwavespic=s={width}x{height}:colors=#8CB4FF",
    )


def find_silences(
    words: list[Any], start: float, end: float, threshold_s: float = SILENCE_THRESHOLD_S
) -> list[tuple[float, float]]:
    """Find gaps >= threshold between words overlapping [start, end]."""
    gaps: list[tuple[float, float]] = []
    kept = [w for w in words if w.t_end >= start and w.t_start <= end]
    if not kept:
        return gaps
    # lead-in gap
    if kept[0].t_start - start >= threshold_s:
        gaps.append((start, kept[0].t_start))
    for prev, curr in itertools.pairwise(kept):
        gap = curr.t_start - prev.t_end
        if gap >= threshold_s:
            gaps.append((prev.t_end, curr.t_start))
    if end - kept[-1].t_end >= threshold_s:
        gaps.append((kept[-1].t_end, end))
    return gaps


def _load_font(size: int):
    from PIL import ImageFont

    for name in (
        "DejaVuSansMono.ttf",
        "LiberationMono-Regular.ttf",
        "Menlo.ttc",
        "Helvetica.ttc",
        "SFNSMono.ttf",
    ):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            pass
    return ImageFont.load_default()


def build_timeline_view(
    video: Path,
    start: float,
    end: float,
    words: list[Any] | None = None,
    n_frames: int = 10,
    width: int = CANVAS_MIN_W,
    out_path: Path | None = None,
    media: MediaInfo | None = None,
) -> Path:
    """Build the composite PNG. Returns the output path."""
    from PIL import Image, ImageDraw

    media = media or probe_media(video)
    if media.duration:
        end = min(end, media.duration)
    if not 0 <= start < end:
        raise ValueError("The requested range is outside the media duration.")
    duration = end - start
    strips = extract_frames(video, start, end, n_frames) if media.video else []
    wave = (
        render_waveform(video, start, end, width - 32, WAVE_H) if media.audio else None
    )

    strip_w = sum(im.width for im in strips) + 4 * (len(strips) - 1)
    scale = 1.0
    if strip_w > width - 100:
        scale = (width - 100) / strip_w
        strip_w = width - 100
    gap = max(2, int(4 * scale))
    canvas_h = LABEL_Y + 100
    canvas = Image.new("RGB", (width, canvas_h), BG)
    draw = ImageDraw.Draw(canvas, "RGBA")

    # header
    header_font = _load_font(22)
    draw.text(
        (16, 12),
        f"{Path(video).name}   {start:.2f}s -> {end:.2f}s   ({duration:.2f}s, {len(strips)} frames)",
        fill=FG,
        font=header_font,
    )

    # paste scaled filmstrip
    x = 16
    for im in strips:
        h = int(im.height * scale)
        w = int(im.width * scale)
        im2 = im.resize((max(w, 1), max(h, 1)), Image.LANCZOS)
        canvas.paste(im2, (x, FILMSTRIP_Y))
        x += w + gap

    # waveform
    if not strips:
        draw.text((16, FILMSTRIP_Y + 55), "Audio only", fill=FG, font=header_font)
    if wave is not None:
        canvas.paste(wave, (16, WAVE_Y))
    else:
        draw.text(
            (16, WAVE_Y + 90), "No audio in this range", fill=FG, font=header_font
        )

    # silence shading (video-use: translucent bands under the waveform)
    if words:
        for g0, g1 in find_silences(words, start, end):
            x0 = 16 + int((g0 - start) / duration * (width - 32))
            x1 = 16 + int((g1 - start) / duration * (width - 32))
            if x1 - x0 >= 2:
                draw.rectangle([x0, WAVE_Y, x1, WAVE_Y + WAVE_H], fill=SILENCE_SHADE)

    # word labels + ticks
    label_font = _load_font(18)
    words_in = [w for w in (words or []) if w.t_end >= start and w.t_start <= end]
    last_x: float = -1e9
    for w in words_in:
        cx = 16 + (w.t_start + (w.t_end - w.t_start) / 2 - start) / duration * (
            width - 32
        )
        if cx - last_x < TICK_MIN_SPACING_PX:
            continue
        if (w.t_end - w.t_start) < 0.05:
            continue
        label = str(w.word)
        bb = draw.textbbox((0, 0), label, font=label_font)
        tw, _th = bb[2] - bb[0], bb[3] - bb[1]
        tx = min(max(cx - tw / 2, 16), width - 16 - tw)
        draw.line(
            [cx, WAVE_Y + WAVE_H, cx, WAVE_Y + WAVE_H + 8], fill=WAVE_COLOR, width=2
        )
        draw.text((tx, LABEL_Y), label, fill=FG, font=label_font)
        last_x = cx

    # ruler
    ruler_font = _load_font(16)
    for i in range(N_TICKS):
        t = start + i * duration / (N_TICKS - 1)
        rx = 16 + int(i / (N_TICKS - 1) * (width - 32))
        draw.line([rx, LABEL_Y + 34, rx, LABEL_Y + 44], fill=DIM, width=1)
        draw.text((rx - 20, LABEL_Y + 46), f"{t:.2f}s", fill=DIM, font=ruler_font)

    silences = find_silences(words or [], start, end)
    if silences:
        draw.text(
            (16, canvas_h - 24),
            f"shaded bands = silences >= {int(SILENCE_THRESHOLD_S * 1000)}ms ({len(silences)} gap(s))",
            fill=DIM,
            font=ruler_font,
        )

    if out_path:
        out_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=out_path.parent if out_path else None,
        suffix=".png",
        prefix="tlv_view_",
        delete=False,
    ) as handle:
        temp = Path(handle.name)
    try:
        canvas.save(temp, optimize=True)
        return temp.replace(out_path) if out_path else temp
    except BaseException:
        temp.unlink(missing_ok=True)
        raise
