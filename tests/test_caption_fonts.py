"""Captions must not turn into empty boxes when the bundled font lacks a script."""
import os
from pathlib import Path

import pytest
from PIL import Image, features

from open_edit.ir.captions import CaptionCue
from open_edit.render import captions

ARABIC = "\u0645\u0642\u0637\u0639 \u062b\u0627\u0646\u064a"
BUNDLED = str(captions.font_path(Path(), None))


def _letters(text: str) -> str:
    return "".join(sorted(set(text) - {" "}))


def test_bundled_font_is_kept_for_text_it_covers():
    assert captions._covering_font(BUNDLED, _letters("Hello caf\u00e9")) == BUNDLED


def test_arabic_uses_a_font_that_has_it():
    letters = _letters(ARABIC)
    assert captions._missing(BUNDLED, letters)
    if not captions._system_fonts(letters):
        pytest.skip("no Arabic font on this computer")
    assert captions._missing(captions._covering_font(BUNDLED, letters), letters) == 0


def test_uncovered_text_without_system_fonts_still_renders(monkeypatch):
    monkeypatch.setattr(captions, "_system_fonts", lambda characters: [])
    captions._covering_font.cache_clear()
    assert captions._covering_font(BUNDLED, _letters(ARABIC)) == BUNDLED
    captions._covering_font.cache_clear()


@pytest.mark.skipif(os.name != "nt", reason="other platforms shape text with Raqm")
def test_windows_joins_and_reorders_arabic():
    assert not features.check("raqm")
    shown = captions._visual(ARABIC)
    assert shown != ARABIC and all(c == " " or ord(c) >= 0xFE70 for c in shown)
    assert captions._visual("Hello") == "Hello"


def test_arabic_caption_image(tmp_path):
    cue = CaptionCue(start_sec=0, end_sec=1, text=f"Hi {ARABIC} 123")
    with Image.open(captions.caption_image(tmp_path, cue, 640, 360)) as image:
        assert image.getbbox()
