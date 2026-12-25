"""One cached caption raster for preview and export; source remains editable."""

from __future__ import annotations

import functools
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import unicodedata
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, features

from open_edit.ir.captions import CaptionCue
from open_edit.render.pipe_builder import OverlayClip


def font_path(root: Path, font_id: str | None) -> Path:
    if font_id is None:
        from open_edit.integrations.diffusion.graphics import browser_directory

        return browser_directory() / "fonts/OpenEditSans.woff2"
    if not re.fullmatch(r"[a-f0-9]{64}", font_id):
        raise ValueError("Invalid project font ID")
    path = root / ".open_edit/fonts" / f"{font_id}.font"
    if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != font_id:
        raise ValueError("Project font is missing or changed")
    return path


# Windows fonts by script: Latin/Arabic/Hebrew, Chinese, Japanese, Korean, Indic, Thai, symbols.
_WINDOWS_FONTS = ("segoeui.ttf", "arial.ttf", "msyh.ttc", "msgothic.ttc", "malgun.ttf",
                  "Nirmala.ttc", "Nirmala.ttf", "LeelawUI.ttf", "seguiemj.ttf", "seguisym.ttf")


@functools.lru_cache(maxsize=256)
def _missing(path: str, characters: str) -> int:
    """How many of these characters the font would draw as an empty box."""
    font = ImageFont.truetype(path, 32)

    def glyph(character: str) -> tuple:
        mask = font.getmask(character)
        return mask.size, bytes(mask)

    box = glyph("\U0010ffff")
    return sum(glyph(character) == box for character in characters)


def _system_fonts(characters: str) -> list[str]:
    if os.name == "nt":
        folders = [Path(os.environ.get("SystemRoot", r"C:\Windows")) / "Fonts"]
        return [str(folder / name) for folder in folders for name in _WINDOWS_FONTS if (folder / name).is_file()]
    fc_list = shutil.which("fc-list")
    if not fc_list:
        return []
    charset = " ".join(f"{ord(character):x}" for character in characters)
    try:
        found = subprocess.run([fc_list, f":charset={charset}:scalable=true", "file"],
                               capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    paths = sorted(line.rstrip().rstrip(":") for line in found.splitlines() if line.strip())
    return sorted(paths, key=lambda path: not re.search(r"Regular|Book|Sans\.", path))[:8]


@functools.lru_cache(maxsize=256)
def _covering_font(path: str, characters: str) -> str:
    """Keep the chosen font unless it lacks characters that a system font can draw."""
    best, fewest = path, _missing(path, characters)
    if not fewest:
        return path
    for candidate in _system_fonts(characters):
        try:
            missing = _missing(candidate, characters)
        except OSError:
            continue
        if missing < fewest:
            best, fewest = candidate, missing
        if not fewest:
            break
    return best


def _visual(line: str) -> str:
    """Join and order right-to-left text when Pillow has no Raqm to do it (Windows)."""
    if features.check("raqm") or not any(unicodedata.bidirectional(c) in ("R", "AL") for c in line):
        return line
    from arabic_reshaper import reshape
    from bidi.algorithm import get_display

    return get_display(reshape(line))


def caption_image(root: Path, cue: CaptionCue, width: int, height: int) -> Path:
    if not 16 <= width <= 7680 or not 16 <= height <= 7680:
        raise ValueError("Invalid caption canvas dimensions")
    style = cue.style
    characters = "".join(sorted({c for c in cue.text if unicodedata.category(c)[0] not in "CZ"}))
    path = Path(_covering_font(str(font_path(root, style.font_id)), characters))
    identity = hashlib.sha256(
        json.dumps(
            {
                "schema": 2,
                "text": cue.text,
                "style": style.model_dump(),
                "size": [width, height],
                "font": hashlib.sha256(path.read_bytes()).hexdigest(),
            },
            sort_keys=True,
        ).encode()
    ).hexdigest()
    cache = root / ".open_edit/cache/captions"
    cache.mkdir(parents=True, exist_ok=True)
    output = cache / f"{identity}.png"
    if output.is_file():
        return output
    scale = height / 1080
    font = ImageFont.truetype(str(path), max(1, round(style.font_size * scale)))
    stroke = round(style.stroke_width * scale)
    image = Image.new("RGBA", (width, height))
    draw = ImageDraw.Draw(image)
    padding = max(2, round(14 * scale))
    box_width = max(1, round(style.width * width) - 2 * padding)
    lines = []
    for paragraph in cue.text.split("\n"):
        line = ""
        for char in paragraph:
            if line and draw.textlength(_visual(line + char), font=font) > box_width:
                # Prefer a word boundary, while still wrapping unbroken text.
                split = line.rfind(" ")
                if split > 0:
                    lines.append(line[:split])
                    line = line[split + 1 :] + char
                else:
                    lines.append(line)
                    line = char
            else:
                line += char
        lines.append(line)
    text = "\n".join(map(_visual, lines))
    spacing = max(1, round(style.font_size * scale * 0.2))
    bounds = draw.multiline_textbbox((0, 0), text, font=font, spacing=spacing, stroke_width=stroke)
    text_width, text_height = bounds[2] - bounds[0], bounds[3] - bounds[1]
    left = style.x * width
    top = min(style.y * height, max(0, height - text_height - 2 * padding))
    box_right = min(width, left + style.width * width)
    draw.rounded_rectangle(
        (left, top, box_right, top + text_height + 2 * padding),
        radius=padding,
        fill=style.background,
    )
    x = (
        left + padding
        if style.align == "left"
        else box_right - text_width - padding
        if style.align == "right"
        else (left + box_right - text_width) / 2
    )
    draw.multiline_text(
        (x - bounds[0], top + padding - bounds[1]),
        text,
        font=font,
        fill=style.color,
        spacing=spacing,
        align=style.align,
        stroke_width=stroke,
        stroke_fill=style.stroke_color,
    )
    handle, pending = tempfile.mkstemp(suffix=".png", dir=cache)
    os.close(handle)
    try:
        image.save(pending)
        os.replace(pending, output)
    finally:
        Path(pending).unlink(missing_ok=True)
    return output


def caption_overlays(
    root: Path, captions: dict[str, CaptionCue], width: int, height: int
) -> list[OverlayClip]:
    return [
        OverlayClip(
            position_sec=c.start_sec,
            duration_sec=c.end_sec - c.start_sec,
            media_path=caption_image(root, c, width, height),
            label=f"caption:{id}",
            alpha=True,
            still=True,
            z_index=1000000,
        )
        for id, c in captions.items()
        if c.enabled
    ]
