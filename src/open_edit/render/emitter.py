"""Emit clean MLT XML from a Timeline state.

No Kdenlive namespaces. The IR (edit graph) is the source of truth; the
MLT XML is a render target.
"""
from __future__ import annotations

import math
from functools import lru_cache

from lxml import etree
from pydantic import BaseModel, Field

from open_edit.ir.types import Clip, Effect, Timeline


class EmitterConfig(BaseModel):
    """Configuration for MLT XML emission."""

    profile: dict = Field(default_factory=lambda: {
        "width": 1920, "height": 1080,
        "frame_rate_num": 30, "frame_rate_den": 1,
    })
    project_meta: dict = Field(default_factory=dict)
    enable_audio_micro_fades: bool = True
    micro_fade_duration_sec: float = 0.030


def _format_timecode(seconds: float, fps_num: int, fps_den: int) -> str:
    """Convert seconds to MLT frame count (integer)."""
    return str(round(seconds * fps_num / fps_den))


def _amp_to_db(amplitude: float) -> float:
    """Convert a linear amplitude (0..1) to dBFS for MLT volume ``level``.

    MLT's volume filter interprets ``level`` in dBFS (0 dB = unity). A value
    of 0.0 amplitude maps to -80 dB (below 16-bit quantization noise) rather
    than 0 dB, which would have been a no-op.
    """
    if amplitude <= 0.0:
        return -80.0
    return 20.0 * math.log10(amplitude)


def _emit_audio_micro_fade(
    parent: etree._Element,
    clip_id: str,
    clip_dur_sec: float,
    fps_num: int,
    fps_den: int,
    micro_fade_dur_sec: float = 0.030,
    clip_in_sec: float = 0.0,
    *,
    frame_count: int | None = None,
    fade_in: bool = True,
    fade_out: bool = True,
) -> None:
    """Inject 30ms audio micro-fade-in and fade-out filter into clip entry.

    Resolves keyframe collisions cleanly so short clips (<60ms) and 1-frame clips
    are never muted and always contain peak volume (1.0).
    """
    # Use the same volume-processing path at unity on seamless interior
    # pieces; dropping the filter there can change PCM rounding by one bit.
    start = round(clip_in_sec * fps_num / fps_den)
    frames = frame_count if frame_count is not None else round(clip_dur_sec * fps_num / fps_den)
    last = max(0, frames - 1)
    if last == 0:
        deduped = [(start, 1.0)]
    else:
        width = max(1, round(micro_fade_dur_sec * fps_num / fps_den))
        width = min(width, max(1, last // 2))
        points = {start: 0.0 if fade_in else 1.0, start + last: 0.0 if fade_out else 1.0}
        if fade_in:
            points[start + width] = 1.0
        if fade_out and (not fade_in or last > 1):
            points[start + last - width] = 1.0
        deduped = sorted(points.items())

    filter_el = etree.SubElement(parent, "filter", attrib={
        "id": f"microfade_{clip_id}",
        "service": "volume",
        "mlt_service": "volume",
    })
    # MLT >= 7.22 volume "level" is in dBFS (0 dB = unity) and keyframes are
    # serialized as an animated property string "frame=value; ..." (the legacy
    # <kf> element is not parsed by producer_xml and amplitude 0..1 values are
    # interpreted as dB, silently rendering the fade a no-op).
    level_parts = [
        f"{frame}={_amp_to_db(val):.1f}" for frame, val in deduped
    ]
    etree.SubElement(
        filter_el, "property", attrib={"name": "level"}
    ).text = ";".join(level_parts)


def _emit_filter(
    parent: etree._Element,
    effect: Effect,
    fps_num: int,
    fps_den: int,
    *, clip_in: float = 0, clip_duration: float | None = None,
) -> None:
    """Emit a regular Effect as an MLT <filter> element."""
    if not effect.enabled:
        return
    mlt_service = _mlt_service_name(effect.effect_type)
    filter_el = etree.SubElement(parent, "filter", attrib={
        "id": effect.effect_id,
        "service": mlt_service,
        "mlt_service": mlt_service,
    })
    prop_names = _catalog_property_names(effect.effect_type)
    if effect.effect_type in ('audio_fade_in', 'audio_fade_out'):
        if clip_duration is None:
            raise ValueError('Audio fades require a clip duration')
        fade = max(0.0, min(float(effect.params.get('duration', 0.5)), clip_duration))
        # Match MLT's inclusive clip "out" frame so fade_out hits -80 dB on
        # the final audible frame instead of one frame past the clip end.
        start_frame = round(clip_in * fps_num / fps_den)
        end_frame = max(start_frame, round((clip_in + clip_duration) * fps_num / fps_den) - 1)
        fade_frames = round(fade * fps_num / fps_den)
        if effect.effect_type == 'audio_fade_in':
            values = {start_frame: -80, min(end_frame, start_frame + fade_frames): 0}
        else:
            values = {start_frame: 0, max(start_frame, end_frame - fade_frames): 0, end_frame: -80}
        etree.SubElement(filter_el, 'property', name='level').text = ';'.join(f'{t}={v}' for t, v in sorted(values.items()))
        return
    if effect.effect_type == 'panner':
        etree.SubElement(filter_el, 'property', name='channel').text = '-1'
    if effect.effect_type in ('volume', 'gain'):
        prop_names['gain'] = 'level'
    for key, value in effect.params.items():
        if key == "service":
            continue
        prop = etree.SubElement(filter_el, "property", attrib={"name": prop_names.get(key, key)})
        if effect.effect_type == 'volume' and key == 'gain':
            prop.text = f'{_amp_to_db(float(value)):.6f}'
        elif effect.effect_type == 'panner' and key in ('start', 'end'):
            prop.text = str((float(value) + 1) / 2)
        elif isinstance(value, bool):
            prop.text = "1" if value else "0"
        else:
            prop.text = str(value)
    for param, kfs in effect.keyframes.items():
        prop = etree.SubElement(
            filter_el, "property", attrib={"name": prop_names.get(param, param)}
        )
        parts: list[str] = []
        for time_sec, value, interp in kfs:
            marker = "!" if interp == "discrete" else ("~" if interp == "smooth" else "")
            serialized = _amp_to_db(value) if effect.effect_type == 'volume' and param == 'gain' else value
            if effect.effect_type == 'panner' and param in ('start', 'end'):
                serialized = (value + 1) / 2
            parts.append(f"{marker}{_format_timecode(time_sec, fps_num, fps_den)}={serialized}")
        prop.text = ";".join(parts)


@lru_cache(maxsize=1)
def _effect_catalog():
    # Built-in package definitions do not change during an editing session.
    from pathlib import Path
    from open_edit.ir.catalog.loader import EffectCatalog
    return EffectCatalog(Path(__file__).resolve().parent.parent / "ir" / "catalog")


def _catalog_spec(effect_type: str):
    """Look up an effect without reparsing every catalog YAML per keyframe."""
    try:
        return _effect_catalog().get(effect_type)
    except Exception:
        return None


def _mlt_service_name(effect_type: str) -> str:
    """Resolve the MLT filter/transition service for an effect type.

    The catalog YAML declares the real MLT service (e.g. catalog effect
    ``contrast`` -> MLT service ``avfilter.eq``). Effect types without a
    catalog entry (e.g. raw ``transition_*`` or legacy effects) pass through
    unchanged.
    """
    spec = _catalog_spec(effect_type)
    if spec is not None and spec.mlt_service:
        return spec.mlt_service
    return effect_type


def _catalog_property_names(effect_type: str) -> dict[str, str]:
    """Map agent-facing effect param names to MLT filter property names.

    The YAML catalog (``ir/catalog/effects/*.yaml``) may declare an optional
    ``property`` per param (e.g. brightness ``value`` -> MLT ``level``).
    Unknown effect types and params pass through unchanged.
    """
    spec = _catalog_spec(effect_type)
    if spec is None:
        return {}
    out: dict[str, str] = {}
    for name, param in spec.params.items():
        out[name] = param.property or name
    return out


def _emit_transition(
    parent: etree._Element,
    effect: Effect,
) -> None:
    """Emit a transition Effect (effect_type starts with 'transition_') as an MLT <transition> element."""
    service_name = effect.effect_type[len("transition_"):]
    trans = etree.SubElement(parent, "transition", attrib={
        "id": effect.effect_id,
        "service": service_name,
        "mlt_service": service_name,
    })
    for key, value in effect.params.items():
        if key == "service":
            continue
        prop = etree.SubElement(trans, "property", attrib={"name": key})
        if isinstance(value, bool):
            prop.text = "1" if value else "0"
        else:
            prop.text = str(value)


def _continuous_audio(left: Clip, right: Clip) -> bool:
    """A frame split in unchanged media is not an audible edit."""
    return (
        left.asset_hash == right.asset_hash and left.muted == right.muted
        and abs(left.out_point_sec - right.in_point_sec) < 1e-7
        and abs(left.position_sec + left.out_point_sec - left.in_point_sec - right.position_sec) < 1e-7
        and [e.model_dump(exclude={'effect_id'}) for e in left.effects if e.enabled]
        == [e.model_dump(exclude={'effect_id'}) for e in right.effects if e.enabled]
    )


_BACKGROUND_ID = "timeline_background"


def _emit_gap(playlist: etree._Element, frames: int, *, black: bool) -> None:
    if black:
        etree.SubElement(playlist, "entry", attrib={
            "producer": _BACKGROUND_ID, "in": "0", "out": str(frames - 1),
        })
    else:
        etree.SubElement(playlist, "blank", attrib={"length": str(frames)})


def emit_timeline(
    timeline: Timeline,
    config: EmitterConfig | None = None,
    asset_paths: dict[str, str] | None = None,
    *,
    hwaccel: bool = False,
    background: bool = True,
) -> str:
    """Emit a Timeline as MLT XML.

    Pure function. Returns a complete MLT document string.

    The timeline is emitted in its supplied coordinate system.  A preview
    range should therefore be passed in after ``slice_timeline`` has rebased
    it to local frame zero; this function does not restore a project offset.

    The optional ``asset_paths`` parameter maps asset_hash -> filesystem
    path. With no map, inspection XML retains symbolic keys. An execution
    caller that supplies a map must resolve every emitted clip: a missing
    key must not become an arbitrary MLT resource or silently blank media.

    MLT draws a white or gray test frame wherever no track supplies a picture.
    ``background`` therefore fills gaps on the lowest visible video track with
    black. Disable it only for layer passes that must keep their alpha.
    """
    if config is None:
        config = EmitterConfig()

    fps_num = config.profile.get("frame_rate_num", 30)
    fps_den = config.profile.get("frame_rate_den", 1)
    width = config.profile.get("width", 1920)
    height = config.profile.get("height", 1080)

    root = etree.Element(
        "mlt",
        attrib={
            "LC_NUMERIC": "C",
            "version": "7.22.0",
            # Must name the tractor: with multiple playlists, an absent
            # producer attribute makes melt pick the LAST playlist (an audio
            # track) as main_bin, rendering a white/static video.
            "producer": "tractor0",
        },
    )

    etree.SubElement(root, "profile", attrib={
        "width": str(width),
        "height": str(height),
        "frame_rate_num": str(fps_num),
        "frame_rate_den": str(fps_den),
        "progressive": "1",
        "sample_aspect_num": "1",
        "sample_aspect_den": "1",
        "display_aspect_num": str(width),
        "display_aspect_den": str(height),
        "colorspace": "709",
    })

    used_hashes: set[str] = set()
    for track in timeline.tracks:
        for clip in sorted(track.clips, key=lambda c: c.position_sec):
            used_hashes.add(clip.asset_hash)

    for asset_hash in sorted(used_hashes):
        resource = asset_hash if asset_paths is None else asset_paths.get(asset_hash)
        if not resource:
            raise ValueError(f"Unresolved media for timeline producer: {asset_hash!r}")
        producer = etree.SubElement(root, "producer", attrib={
            "id": f"producer_{asset_hash}",
            "resource": resource,
        })
        if hwaccel:
            etree.SubElement(producer, "property", attrib={"name": "hwaccel"}).text = "cuda"
            etree.SubElement(producer, "property", attrib={"name": "hwaccel_device"}).text = "0"

    total_frames = round(timeline.duration_sec * fps_num / fps_den)
    video_track_indices = [
        i for i, track in enumerate(timeline.tracks)
        if track.kind == "video" and not track.hidden
    ]
    base_index = video_track_indices[0] if background and video_track_indices else None
    if background:
        black = etree.SubElement(root, "producer", attrib={"id": _BACKGROUND_ID})
        # Color producers default to 15000 frames, which would truncate long gaps.
        for name, value in (
            ("length", str(max(1, total_frames))),
            ("mlt_service", "color"),
            ("resource", "black"),
        ):
            etree.SubElement(black, "property", attrib={"name": name}).text = value

    playlist_track_ids: list[str] = []
    for track_index, track in enumerate(timeline.tracks):
        playlist = etree.SubElement(root, "playlist", attrib={
            "id": f"playlist_{track.track_id}",
        })

        current_frame = 0
        ordered = sorted(track.clips, key=lambda c: c.position_sec)
        for index, clip in enumerate(ordered):
            # The IR uses half-open intervals; MLT entry/tractor "out" is
            # inclusive. Quantize shared edit boundaries, not each duration
            # independently, so fractional-frame positions do not accumulate drift.
            start_frame = round(clip.position_sec * fps_num / fps_den)
            clip_dur = clip.out_point_sec - clip.in_point_sec
            end_frame = round((clip.position_sec + clip_dur) * fps_num / fps_den)
            count = max(1, end_frame - start_frame)
            if start_frame > current_frame:
                _emit_gap(playlist, start_frame - current_frame, black=track_index == base_index)
            source_in = round(clip.in_point_sec * fps_num / fps_den)
            entry = etree.SubElement(playlist, "entry", attrib={
                "producer": f"producer_{clip.asset_hash}",
                "in": str(source_in),
                "out": str(source_in + count - 1),
            })
            if config.enable_audio_micro_fades:
                _emit_audio_micro_fade(
                    entry,
                    clip.clip_id,
                    clip_dur,
                    fps_num,
                    fps_den,
                    config.micro_fade_duration_sec,
                    clip_in_sec=clip.in_point_sec,
                    frame_count=count,
                    fade_in=index == 0 or not _continuous_audio(ordered[index - 1], clip),
                    fade_out=index == len(ordered) - 1 or not _continuous_audio(clip, ordered[index + 1]),
                )
            for effect in clip.effects:
                if not effect.enabled:
                    continue
                if effect.effect_type.startswith("transition_"):
                    if effect.params.get('layout') != 'centered':
                        _emit_transition(entry, effect)
                else:
                    _emit_filter(entry, effect, fps_num, fps_den, clip_in=clip.in_point_sec, clip_duration=clip_dur)
            current_frame = max(start_frame, current_frame) + count

        trailing = total_frames - current_frame
        if trailing > 0:
            _emit_gap(playlist, trailing, black=track_index == base_index)

        for effect in track.effects:
            if not effect.enabled:
                continue
            if effect.effect_type.startswith("transition_"):
                _emit_transition(playlist, effect)
            else:
                _emit_filter(playlist, effect, fps_num, fps_den)

        playlist_track_ids.append(track.track_id)

    background_only = background and base_index is None and total_frames > 0
    if background_only:
        playlist = etree.SubElement(root, "playlist", attrib={"id": f"playlist_{_BACKGROUND_ID}"})
        _emit_gap(playlist, total_frames, black=True)

    # The tractor must come AFTER the playlists: MLT's XML parser resolves
    # <track producer="..."> references at parse time, so a tractor emitted
    # first silently gets unresolved (empty) tracks.
    tractor = etree.SubElement(root, "tractor", attrib={
        "id": "tractor0",
        "out": str(max(0, total_frames - 1)),
    })

    multitrack = etree.SubElement(tractor, "multitrack")
    solo = any(t.solo for t in timeline.tracks)
    for track_id, track in zip(playlist_track_ids, timeline.tracks, strict=True):
        muted = track.muted or (solo and not track.solo)
        hidden = track.hidden or track.kind == 'audio'
        etree.SubElement(multitrack, "track", attrib={
            "producer": f"playlist_{track_id}",
            **({'hide': 'both' if hidden and muted else 'video' if hidden else 'audio'} if hidden or muted else {}),
        })

    if background_only:
        # Last, so the audio track indices used by the mix below stay unchanged.
        etree.SubElement(multitrack, "track", attrib={
            "producer": f"playlist_{_BACKGROUND_ID}", "hide": "audio",
        })

    # Sum audible tracks rather than relying on multitrack's frame choice.
    for upper in range(1, len(timeline.tracks)):
        trans = etree.SubElement(tractor, 'transition', attrib={'id': f'audio_mix_{upper}', 'mlt_service': 'mix'})
        for name, value in [('a_track', '0'), ('b_track', str(upper)), ('always_active', '1'), ('sum', '1')]:
            etree.SubElement(trans, 'property', attrib={'name': name}).text = value

    # Composite higher video tracks over lower ones. Without this, melt's
    # multitrack can render blank/silent when more than one video track exists
    # (e.g. Remotion graphics on video_graphics over v1 talk footage).
    for upper in video_track_indices[1:]:
        lower = video_track_indices[0]
        trans = etree.SubElement(tractor, "transition", attrib={
            "id": f"composite_{lower}_{upper}",
            "service": "composite",
        })
        for name, value in (
            ("a_track", str(lower)),
            ("b_track", str(upper)),
            ("progressive", "1"),
            ("operator", "over"),
        ):
            prop = etree.SubElement(trans, "property", attrib={"name": name})
            prop.text = value

    xml_bytes = etree.tostring(
        root, pretty_print=True, xml_declaration=True, encoding="UTF-8",
    )
    return xml_bytes.decode("utf-8")
