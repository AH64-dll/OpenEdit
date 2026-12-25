/* Manual timeline and effect tools write the same revision-checked IR as AI. */
import { state, normalizeAssets, timelineFrameSeconds, editCursorSeconds } from './state.js';
import { studio, commitStudio, selectObjects, loadStudio } from './studio-state.js';
import { showToast, keepDrafts } from './dom.js';
const area = document.getElementById('timeline-tracks-area');
const labels = document.getElementById('timeline-track-labels');
const uid = prefix => `${prefix}-${crypto.randomUUID()}`;
const timeline = () => state.currentProjectState?.timeline_full || state.currentProjectState?.timeline || {
  tracks: []
};
const tracks = () => timeline().tracks || [];
// Snapshot track arrays are replaced by loadProjectState, not mutated in-place.
let indexedTracks, clipIndex = new Map(), trackIndex = new Map();
function indexTimeline() {
  const rows = tracks();
  if (rows === indexedTracks) return;
  indexedTracks = rows;
  clipIndex = new Map();
  trackIndex = new Map();
  for (const row of rows) {
    trackIndex.set(row.track_id, row);
    for (const clip of row.clips || []) clipIndex.set(clip.clip_id, clip);
  }
}
const clipById = id => { indexTimeline(); return clipIndex.get(id); };
const trackById = id => { indexTimeline(); return trackIndex.get(id); };
const clips = () => { indexTimeline(); return Array.from(clipIndex.values()); };
const frame = timelineFrameSeconds;
const round = value => Math.round(value / frame()) * frame();
const isLocked = clip => clip.locked || trackById(clip.track_id)?.locked || studio.objects.some(o => o.kind === 'document' && o.object_id === clip.document_id && o.data.locked);
let owner = null,
  drag = null,
  capabilities = [],
  saving = false,
  suppressClick = false;
const safe = fn => async (...args) => {
  try {
    await fn(...args);
  } catch (error) {
    showToast(error.message, 'error');
  }
};
async function commit(ops, label) {
  saving = true;
  syncCutControl();
  renderInspector();
  try {
    return await commitStudio([], label, ops);
  } finally {
    saving = false;
    syncCutControl();
    renderInspector();
  }
}
function node(tag, text, attrs = {}) {
  const element = document.createElement(tag);
  if (text !== undefined) element.textContent = text;
  for (const [name, value] of Object.entries(attrs)) element.setAttribute(name, value);
  return element;
}
function button(text, action, disabled = false, variant = 'btn-secondary') {
  const element = node('button', text, {
    type: 'button',
    class: `btn ${variant} btn-xs`
  });
  element.disabled = disabled;
  element.addEventListener('click', safe(action));
  return element;
}
function input(label, value, options = {}) {
  const wrap = node('label', label),
    field = node('input', undefined, {
      ...options
    });
  field.value = value ?? '';
  wrap.append(field);
  return {
    wrap,
    field
  };
}
function draftForm(key) {
  const form = node('form', undefined, {
    class: 'studio-control-form',
    'data-draft-key': key
  });
  form.addEventListener('submit', event => event.preventDefault());
  return form;
}
function selectClip(id, additive = false) {
  owner = {
    kind: 'clip',
    id
  };
  selectObjects(additive ? studio.selectedIds.includes(id) ? studio.selectedIds.filter(x => x !== id) : [...studio.selectedIds.filter(clipById), id] : [id], null);
  decorateSelection();
  renderInspector();
}
function decorateSelection() {
  const selected = new Set(studio.selectedIds);
  for (const el of area.querySelectorAll('[data-clip-id]')) el.classList.toggle('studio-selected', selected.has(el.dataset.clipId));
}
function decorateTimeline() {
  for (const el of area.querySelectorAll('.timeline-clip')) {
    const clip = clipById(el.dataset.clipId);
    if (!clip) continue;
    el.classList.toggle('studio-locked', !!isLocked(clip));
    el.classList.toggle('studio-muted', !!clip.muted);
    if (!el.querySelector('.clip-trim')) for (const edge of ['in', 'out']) {
      const handle = node('span', '', {
        class: `clip-trim clip-trim-${edge}`,
        'data-trim': edge,
        'aria-label': `Trim ${edge}`
      });
      el.append(handle);
    }
  }
  for (const row of labels.querySelectorAll('[data-track-id]')) {
    const track = trackById(row.dataset.trackId);
    if (!track) continue;
    const actions = node('span', undefined, {
      class: 'track-actions'
    });
    for (const [key, text, title] of [['muted', 'M', 'Mute audio'], ['solo', 'S', 'Solo track audio'], ['hidden', 'H', 'Hide track picture'], ['locked', 'L', 'Lock track']]) {
      const b = button(text, async () => commit([{
        kind: 'set_track_properties',
        track_id: track.track_id,
        [key]: !track[key]
      }], `Change track ${key}`), saving || track.locked && key !== 'locked', 'btn-ghost');
      b.title = title;
      b.setAttribute('aria-pressed', String(!!track[key]));
      b.addEventListener('click', event => event.stopPropagation());
      actions.append(b);
    }
    row.append(actions);
    row.tabIndex = 0;
    row.addEventListener('keydown', event => {
      if (event.target === row && !event.isComposing && !event.defaultPrevented && (event.key === 'Enter' || event.key === ' ')) {
        event.preventDefault(); row.click();
      }
    });
    row.addEventListener('click', () => {
      owner = {
        kind: 'track',
        id: track.track_id
      };
      selectObjects([track.track_id], null);
      renderInspector();
    });
  }
  decorateSelection();
}
// Precompute ordered snap edges once per gesture, not once per pointer event.
function snapTo(points, value, radius) {
  let lo = 0, hi = points.length;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    if (points[mid] < value) lo = mid + 1;
    else hi = mid;
  }
  const left = points[lo - 1] ?? -Infinity, right = points[lo] ?? Infinity;
  const nearest = value - left <= right - value ? left : right;
  return Math.abs(nearest - value) < radius ? nearest : value;
}
function cancelDrag() {
  if (!drag) return;
  if (drag.raf) cancelAnimationFrame(drag.raf);
  for (const {el, left, width, title, transform} of drag.views) {
    Object.assign(el.style, {left, width, transform});
    el.title = title;
  }
  drag = null;
}
area.addEventListener('pointerdown', event => {
  if (drag) return;
  suppressClick = false;
  const el = event.target.closest('.timeline-clip'), clip = clipById(el?.dataset.clipId);
  if (!clip || event.button !== 0 || studio.busy || saving) return;
  const seenRevision = state.currentProjectState?.graph_revision;
  if (Number.isInteger(seenRevision) && seenRevision !== studio.revision) return;
  if (!studio.selectedIds.includes(clip.clip_id) || event.shiftKey) selectClip(clip.clip_id, event.shiftKey);
  if (!studio.selectedIds.includes(clip.clip_id) || isLocked(clip)) return;
  const selected = studio.selectedIds.map(clipById).filter(Boolean);
  if (selected.some(isLocked)) return;
  const edge = event.target.closest('[data-trim]')?.dataset.trim;
  const movingIds = new Set((edge ? [clip] : selected).map(c => c.clip_id));
  const points = [state.playheadSec || 0];
  for (const c of clips()) if (!movingIds.has(c.clip_id))
    points.push(c.position_sec, c.position_sec + c.out_point_sec - c.in_point_sec);
  const views = [];
  for (const el of area.querySelectorAll('.timeline-clip')) {
    if (movingIds.has(el.dataset.clipId)) views.push({
      el, clip: clipById(el.dataset.clipId), left: el.style.left, width: el.style.width,
      transform: el.style.transform, title: el.title,
    });
  }
  const rows = new Map(Array.from(area.querySelectorAll('.timeline-track-row'), row => [row.dataset.trackId, row]));
  drag = {
    el, clip, selected, edge, views, rows, pointerId: event.pointerId,
    projectId: state.currentProjectId, revision: studio.revision,
    x: event.clientX, y: event.clientY, startScroll: area.parentElement.scrollLeft,
    active: false, raf: 0, frame: frame(), points: points.sort((a, b) => a - b),
    earliest: selected.reduce((min, c) => Math.min(min, c.position_sec), Infinity),
    position: clip.position_sec, sourceIn: clip.in_point_sec, sourceOut: clip.out_point_sec,
    trackId: clip.track_id, pps: Number(area.dataset.pixelsPerSecond) || 60,
  };
  el.setPointerCapture(event.pointerId);
  event.stopPropagation();
}, true);

function updateDrag(d, event) {
  const dx = event.clientX - d.x + area.parentElement.scrollLeft - d.startScroll;
  if (!d.active && Math.hypot(dx, event.clientY - d.y) < 4) return;
  d.active = true;
  const end = d.clip.position_sec + d.clip.out_point_sec - d.clip.in_point_sec;
  const origin = d.edge === 'out' ? end : d.clip.position_sec;
  const raw = Math.max(0, origin + dx / d.pps);
  const snapped = event.altKey ? raw : snapTo(d.points, raw, 8 / d.pps);
  const position = Math.round(snapped / d.frame) * d.frame;
  if (d.edge === 'in') {
    const delta = Math.max(-d.clip.in_point_sec, Math.min(d.clip.out_point_sec - d.clip.in_point_sec - d.frame, position - d.clip.position_sec));
    d.position = d.clip.position_sec + delta;
    d.sourceIn = d.clip.in_point_sec + delta;
  } else if (d.edge === 'out') {
    d.sourceOut = Math.max(d.clip.in_point_sec + d.frame, d.clip.out_point_sec + position - end);
  } else {
    d.position = Math.max(position, d.clip.position_sec - d.earliest);
    const row = document.elementsFromPoint(event.clientX, event.clientY).find(el => el.classList.contains('timeline-track-row'));
    const target = trackById(row?.dataset.trackId);
    d.trackId = target?.kind === d.clip.track_kind && !target.locked ? target.track_id : d.clip.track_id;
  }
  const delta = d.position - d.clip.position_sec;
  const dy = d.trackId === d.clip.track_id ? 0 :
    d.rows.get(d.trackId).getBoundingClientRect().top - d.rows.get(d.clip.track_id).getBoundingClientRect().top;
  for (const view of d.views) {
    if (!d.edge) {
      view.el.style.transform = `translate(${delta * d.pps}px, ${view.clip.track_id === d.clip.track_id ? dy : 0}px)`;
    } else {
      view.el.style.left = `${d.position * d.pps}px`;
      view.el.style.width = `${Math.max(4, (d.sourceOut - d.sourceIn) * d.pps)}px`;
    }
  }
}
area.addEventListener('pointermove', event => {
  const d = drag;
  if (!d || event.pointerId !== d.pointerId) return;
  d.latest = event;
  if (!d.raf) d.raf = requestAnimationFrame(() => {
    d.raf = 0;
    if (drag === d) updateDrag(d, d.latest);
  });
});
area.addEventListener('pointerup', safe(async event => {
  const d = drag;
  if (!d || event.pointerId !== d.pointerId) return;
  if (d.raf) cancelAnimationFrame(d.raf);
  if (d.projectId !== state.currentProjectId || d.revision !== studio.revision || !d.el.isConnected) {
    cancelDrag();
    return;
  }
  updateDrag(d, event); // The release coordinate is authoritative even before the next frame.
  drag = null;
  if (!d.active) return;
  suppressClick = true;
  event.preventDefault();
  event.stopPropagation();
  const delta = d.position - d.clip.position_sec;
  const ops = [];
  if (d.edge) {
    if (Math.abs(d.sourceIn - d.clip.in_point_sec) > 1e-8 || Math.abs(d.sourceOut - d.clip.out_point_sec) > 1e-8)
      ops.push({kind:'trim_clip', clip_id:d.clip.clip_id, new_in_point_sec:d.sourceIn, new_out_point_sec:d.sourceOut});
    if (Math.abs(delta) > 1e-8)
      ops.push({kind:'move_clip', clip_id:d.clip.clip_id, new_track_id:d.clip.track_id, new_position_sec:d.position});
  } else for (const c of d.selected) {
    const target = c.track_id === d.clip.track_id ? d.trackId : c.track_id;
    if (target !== c.track_id || Math.abs(delta) > 1e-8)
      ops.push({kind:'move_clip', clip_id:c.clip_id, new_track_id:target, new_position_sec:c.position_sec + delta});
  }
  let saved = false;
  try {
    if (ops.length) saved = (await commit(ops, d.edge ? 'Trim clip' : 'Move selected clips')).changed;
  } finally {
    // Avoid snapping back to the old position between a confirmed write and its snapshot.
    if (!saved) for (const {el, left, width, transform} of d.views) Object.assign(el.style, {left, width, transform});
  }
}), true);
for (const type of ['pointercancel', 'lostpointercapture']) area.addEventListener(type, event => {
  if (drag?.pointerId === event.pointerId) cancelDrag();
});
window.addEventListener('blur', cancelDrag);
window.addEventListener('openedit:project-selected', cancelDrag);
window.addEventListener('openedit:timeline-rendered', cancelDrag);
area.addEventListener('click', event => {
  if (suppressClick) {
    suppressClick = false;
    event.preventDefault();
    event.stopImmediatePropagation();
    return;
  }
  const el = event.target.closest('[data-clip-id]');
  if (el && !event.shiftKey) selectClip(el.dataset.clipId);
}, true);
const inspector = node('section', undefined, {
  id: 'timeline-inspector',
  class: 'panel-section inspector'
});
document.getElementById('clip-inspector').after(inspector);
async function removeSelected(ripple = false) {
  const selected = studio.selectedIds.map(clipById).filter(Boolean).sort((a, b) => b.position_sec - a.position_sec);
  if (!selected.length) return;
  await commit(selected.map(c => ({
    kind: ripple ? 'ripple_delete_clip' : 'remove_clip',
    clip_id: c.clip_id
  })), ripple ? 'Ripple delete clips' : 'Delete clips');
  selectObjects([], null);
  owner = null;
}
const splitButton = document.getElementById('btn-timeline-split');
const cutPanel = document.getElementById('timeline-panel');
function syncCutControl() {
  indexTimeline();
  splitButton.disabled = saving || studio.busy || !clipIndex.size || !state.currentProjectId ||
    studio.projectId !== state.currentProjectId || !Number.isInteger(studio.revision) ||
    studio.revision !== state.currentProjectState?.graph_revision;
}
function cutTargets(sec, explicit) {
  const selected = explicit ? [explicit] : studio.selectedIds.map(clipById).filter(Boolean);
  const interior = c => sec > c.position_sec + 1e-7 && sec < c.position_sec + c.out_point_sec - c.in_point_sec - 1e-7;
  const focusTrack = studio.selectedIds.length === 1 ? trackById(studio.selectedIds[0]) : null;
  const candidates = selected.length ? selected : focusTrack ? (focusTrack.clips || []) : clips();
  const hit = candidates.filter(interior);
  if (!hit.length) throw Error(selected.length ? 'Move the playhead inside a selected clip to split.' : 'No clip to split here. Move the playhead inside a clip.');
  if (!selected.length && hit.length !== 1) throw Error('Several clips cross the playhead. Select the clip or clips to split.');
  if (hit.some(isLocked)) throw Error('A clip at this cut is locked. Unlock it or select only unlocked clips.');
  const ids = new Set(hit.map(c => c.clip_id));
  if ((timeline().visual_transitions || []).some(t => ids.has(t.clip_a?.clip_id) || ids.has(t.clip_b?.clip_id)))
    throw Error('Remove the attached transition before splitting this clip.');
  return hit;
}
async function splitAtCursor(explicit) {
  syncCutControl();
  if (splitButton.disabled || drag) return;
  const player = document.getElementById('preview-player');
  const at = round(editCursorSeconds(player));
  const targets = cutTargets(at, explicit);
  const projectId = state.currentProjectId;
  const ops = targets.map(c => ({
    kind:'split_clip', clip_id:c.clip_id, at_sec:at,
    left_clip_id:uid('clip'), right_clip_id:uid('clip'),
  }));
  player?.pause();
  window.dispatchEvent(new CustomEvent('openedit:seek', {detail:at}));
  const result = await commit(ops, targets.length === 1 ? 'Split clip' : 'Split selected clips');
  if (projectId !== state.currentProjectId || !result.changed) return;
  // Stay on the material ahead of the playhead for the next cut.
  owner = {kind:'clip', id:ops[0].right_clip_id};
  selectObjects(ops.map(o => o.right_clip_id), null);
  cutPanel.focus({preventScroll:true});
  showToast(targets.length === 1 ? 'Clip split at playhead.' : `Split ${targets.length} selected clips.`, 'info');
}
splitButton.addEventListener('click', safe(() => splitAtCursor()));
for (const name of ['timeline-rendered','studio-loaded','studio-busy','snapshot','project-selected'])
  window.addEventListener('openedit:' + name, syncCutControl);
document.addEventListener('keydown', safe(async event => {
  if (event.key.toLowerCase() !== 's' || event.repeat || event.isComposing || event.defaultPrevented ||
      event.ctrlKey || event.metaKey || event.altKey || event.shiftKey ||
      event.target.closest('input, textarea, select, [contenteditable]:not([contenteditable="false"]), [role="dialog"]') ||
      document.querySelector('[role="dialog"]:not(.hidden):not([hidden])') ||
      !event.target.closest('#timeline-panel, #preview-panel')) return;
  event.preventDefault();
  const focused = event.target.closest('.timeline-clip')?.dataset.clipId;
  await splitAtCursor(focused && !studio.selectedIds.includes(focused) ? clipById(focused) : undefined);
}));
function renderInspector() {
  keepDrafts(inspector, paintInspector);
}
function paintInspector() {
  inspector.replaceChildren(node('h3', owner?.kind === 'track' ? 'Track & effects' : 'Timeline & effects'));
  const target = owner?.kind === 'clip' ? clipById(owner.id) : owner?.kind === 'track' ? trackById(owner.id) : null;
  if (!target) {
    inspector.append(node('p', 'Select a clip or track to edit.', {
      class: 'muted small'
    }));
    return;
  }
  const disabled = saving || studio.busy || (owner.kind === 'clip' ? isLocked(target) : target.locked);
  const props = draftForm(`${owner.kind}:${owner.id}`);
  const asset = normalizeAssets(state.currentProjectState?.assets).find(a => a.hash === target.asset_hash);
  const name = input('Name', target.label, {
    name: 'label',
    maxlength: 256,
    placeholder: owner.kind === 'clip' ? asset?.filename || target.clip_id : target.track_id
  });
  props.append(name.wrap);
  if (owner.kind === 'clip') {
    const start = input('Start (seconds)', target.position_sec, {
        name: 'start',
        type: 'number',
        min: 0,
        step: 'any'
      }),
      sourceIn = input('Source in (seconds)', target.in_point_sec, {
        name: 'source_in',
        type: 'number',
        min: 0,
        step: 'any'
      }),
      sourceOut = input('Source out (seconds)', target.out_point_sec, {
        name: 'source_out',
        type: 'number',
        min: 0,
        step: 'any'
      });
    props.append(start.wrap, sourceIn.wrap, sourceOut.wrap, button('Apply timing', () => commit([{
      kind: 'trim_clip',
      clip_id: target.clip_id,
      new_in_point_sec: Number(sourceIn.field.value),
      new_out_point_sec: Number(sourceOut.field.value)
    }, {
      kind: 'move_clip',
      clip_id: target.clip_id,
      new_track_id: target.track_id,
      new_position_sec: Number(start.field.value)
    }], 'Edit clip timing'), disabled, 'btn-primary'));
  }
  const flags = {};
  for (const key of ['locked', 'muted', 'hidden']) {
    const f = input(key[0].toUpperCase() + key.slice(1), '', {
      name: key,
      type: 'checkbox'
    });
    f.field.checked = !!target[key];
    f.field.disabled = disabled && key !== 'locked';
    flags[key] = f.field;
    props.append(f.wrap);
  }
  props.append(button('Apply properties', () => {
    const op = {
      kind: owner.kind === 'clip' ? 'set_clip_properties' : 'set_track_properties',
      [`${owner.kind}_id`]: owner.id
    };
    if (target.locked && !flags.locked.checked) op.locked = false;else {
      op.label = name.field.value;
      for (const [key, field] of Object.entries(flags)) op[key] = field.checked;
    }
    return commit([op], `Edit ${owner.kind} properties`);
  }, saving || studio.busy, 'btn-primary'));
  inspector.append(props);
  const actions = node('div', undefined, {
    class: 'studio-layer-actions'
  });
  if (owner.kind === 'clip') {
    actions.append(button('Split at playhead', () => splitAtCursor(target), disabled), button('Duplicate', async () => {
      const id = uid('clip');
      await commit([{
        kind: 'duplicate_clip',
        clip_id: target.clip_id,
        new_clip_id: id,
        position_sec: target.position_sec + target.out_point_sec - target.in_point_sec,
        effect_ids: Object.fromEntries(target.effects.map(e => [e.effect_id, uid('effect')]))
      }], 'Duplicate clip');
      owner = {
        kind: 'clip',
        id
      };
      selectObjects([id], null);
    }, disabled), button('Delete', () => removeSelected(false), disabled, 'btn-danger'), button('Ripple delete', () => removeSelected(true), disabled, 'btn-danger'));
  } else {
    const index = tracks().findIndex(t => t.track_id === target.track_id);
    for (const [text, next] of [['Lower layer', index - 1], ['Raise layer', index + 1]]) actions.append(button(text, () => commit([{
      kind: 'set_track_properties',
      track_id: target.track_id,
      index: next
    }], 'Reorder track'), disabled || next < 0 || next >= tracks().length));
    actions.append(button('Remove empty track', () => commit([{
      kind: 'remove_track',
      track_id: target.track_id
    }], 'Remove track'), disabled || target.clips.length > 0 || target.effects.length > 0));
  }
  inspector.append(actions);
  if (owner.kind === 'clip' && target.track_kind === 'video' && !target.document_id) {
    const next = tracks().find(t => t.track_id === target.track_id)?.clips.find(c => c.clip_id !== target.clip_id && !c.document_id && Math.abs(c.position_sec - target.position_sec - target.out_point_sec + target.in_point_sec) < .000001);
    if (next && !target.effects.some(e => e.params.layout === 'centered')) {
      const form = draftForm(`transition:${target.clip_id}:${next.clip_id}`);
      const kind = node('select', undefined, {
        'aria-label': 'New visual transition',
        name: 'transition_kind'
      });
      for (const value of ['dissolve', 'wipe', 'cut']) kind.append(node('option', value, {
        value
      }));
      const duration = input('Transition duration (seconds)', Math.min(.5, target.out_point_sec - target.in_point_sec, next.out_point_sec - next.in_point_sec), {
        name: 'transition_duration',
        type: 'number',
        min: .01,
        max: 30,
        step: 'any'
      });
      form.append(kind, duration.wrap, button('Add visual transition', () => commit([{
        kind: 'add_transition',
        edit_id: uid('cut'),
        clip_a_id: target.clip_id,
        clip_b_id: next.clip_id,
        transition_type: kind.value,
        duration_sec: Number(duration.field.value),
        layout: 'centered'
      }], 'Add visual transition'), disabled || isLocked(next)));
      inspector.append(form);
    }
  }
  const add = node('select', undefined, {
    'aria-label': 'Add effect'
  });
  add.append(node('option', 'Choose an effect', {
    value: ''
  }));
  for (const spec of capabilities.filter(s => s.target_kind.includes(owner.kind))) add.append(node('option', spec.name === 'eq' && state.capabilities.audio_eq === false ? 'eq · setup needed' : spec.name, {
    value: spec.name
  }));
  add.disabled = disabled;
  add.addEventListener('change', safe(async () => {
    const spec = capabilities.find(s => s.name === add.value);
    if (!spec) return;
    await commit([{
      kind: 'add_effect',
      effect_id: uid('effect'),
      effect_type: spec.name,
      target_kind: owner.kind,
      target_id: owner.id,
      params: Object.fromEntries(Object.entries(spec.params).filter(([, p]) => p.default !== null).map(([k, p]) => [k, p.default]))
    }], `Add ${spec.name}`);
  }));
  inspector.append(add);
  target.effects.forEach((effect, index) => renderEffect(effect, index, target.effects.length, disabled));
}
function renderEffect(effect, index, count, disabled) {
  const spec = capabilities.find(s => s.name === effect.effect_type),
    box = node('details', undefined, {
      class: 'effect-card',
      'data-effect-id': effect.effect_id
    });
  box.open = true;
  box.append(node('summary', `${index + 1}. ${effect.effect_type}${effect.enabled === false ? ' · bypassed' : ''}`));
  if (effect.effect_type === 'eq' && state.capabilities.audio_eq === false) box.append(node('p',
    'EQ is saved and editable, but this renderer cannot apply it to preview or export. Install MLT 7.28 or newer, then open Setup and check again.', {
      class: 'muted small', role: 'status', 'data-eq-warning': ''
    }));
  if (effect.effect_type.startsWith('transition_')) {
    if (effect.params.layout === 'centered') {
      const form = draftForm(`effect:${effect.effect_id}`);
      const type = node('select', undefined, {
        'aria-label': 'Visual transition type',
        name: 'transition_type'
      });
      for (const value of ['dissolve', 'wipe', 'fade', 'luma', 'cut']) type.append(node('option', value, {
        value
      }));
      type.value = effect.effect_type.slice('transition_'.length);
      const duration = input('Duration (seconds)', effect.params.duration_sec, {
        name: 'duration_sec',
        type: 'number',
        min: .01,
        max: 30,
        step: 'any'
      });
      form.append(type, duration.wrap, button('Update transition', () => commit([{
        kind: 'set_transition_property',
        transition_id: effect.effect_id,
        prop_name: 'type',
        value: type.value
      }, {
        kind: 'set_transition_property',
        transition_id: effect.effect_id,
        prop_name: 'duration_sec',
        value: duration.field.value
      }], 'Edit visual transition'), disabled), button(effect.enabled === false ? 'Enable transition' : 'Bypass transition', () => commit([{
        kind: 'set_transition_property',
        transition_id: effect.effect_id,
        prop_name: 'enabled',
        value: String(effect.enabled === false)
      }], 'Toggle visual transition'), disabled));
      box.append(form, node('p', 'Keeps the cut and trims. Boundary frames freeze through the blend; audio keeps its own fades.', {
        class: 'muted small'
      }));
    }
    box.append(node('p', 'Transition between clips', {
      class: 'muted small'
    }), button('Remove transition', () => commit([{
      kind: 'remove_transition',
      transition_id: effect.effect_id
    }], 'Remove transition'), disabled, 'btn-danger'));
    inspector.append(box);
    return;
  }
  const op = extras => ({
    kind: 'control_effect',
    target_kind: owner.kind,
    target_id: owner.id,
    effect_id: effect.effect_id,
    ...extras
  });
  const actions = node('div', undefined, {
    class: 'effect-actions'
  });
  actions.append(button(effect.enabled === false ? 'Enable' : 'Bypass', () => commit([op({
    enabled: effect.enabled === false
  })], 'Toggle effect'), disabled), button('↑', () => commit([op({
    action: 'move',
    index: index - 1
  })], 'Reorder effect'), disabled || index === 0), button('↓', () => commit([op({
    action: 'move',
    index: index + 1
  })], 'Reorder effect'), disabled || index === count - 1), button('Duplicate', () => commit([op({
    action: 'duplicate',
    new_effect_id: uid('effect')
  })], 'Duplicate effect'), disabled), button('Reset', () => commit([op({
    action: 'reset'
  })], 'Reset effect'), disabled || !spec), button('Delete', () => commit([op({
    action: 'remove'
  })], 'Delete effect'), disabled, 'btn-danger'));
  box.append(actions);
  if (!spec) box.append(node('p', 'Advanced effect: parameter source is retained.', {
    class: 'muted small'
  }));else {
    const fields = {},
      form = draftForm(`effect:${effect.effect_id}`);
    for (const [key, p] of Object.entries(spec.params)) {
      const f = input(`${key}${p.unit ? ` (${p.unit})` : ''}`, effect.params[key] ?? p.default, {
        name: key,
        type: p.type === 'bool' ? 'checkbox' : p.type === 'str' ? 'text' : 'number',
        ...(p.type === 'float' ? {
          step: 'any'
        } : p.type === 'int' ? {
          step: 1
        } : {}),
        ...(p.range ? {
          min: p.range[0],
          max: p.range[1]
        } : {})
      });
      if (p.type === 'bool') f.field.checked = !!(effect.params[key] ?? p.default);
      f.field.disabled = disabled;
      fields[key] = f.field;
      form.append(f.wrap);
    }
    form.append(button('Update effect', () => {
      if (!form.reportValidity()) return;
      const params = Object.fromEntries(Object.entries(fields).map(([k, f]) => [k, spec.params[k].type === 'bool' ? f.checked : spec.params[k].type === 'str' ? f.value : Number(f.value)]));
      return commit([op({
        params
      })], `Edit ${effect.effect_type}`);
    }, disabled));
    box.append(form);
  }
  if (spec?.keyframe_params?.length) renderEffectKeyframes(box, effect, spec, disabled);
  inspector.append(box);
}
function renderEffectKeyframes(box, effect, spec, disabled) {
  const target = owner.kind === 'clip' ? clipById(owner.id) : trackById(owner.id);
  const origin = owner.kind === 'clip' ? target.in_point_sec : 0;
  const end = owner.kind === 'clip' ? target.out_point_sec : timeline().duration_sec;
  const section = node('details', undefined, {
    class: 'effect-keyframes'
  });
  section.append(node('summary', 'Parameter animation'));
  const select = node('select', undefined, {
    'aria-label': 'Animated effect parameter'
  });
  for (const param of spec.keyframe_params) select.append(node('option', param, {
    value: param
  }));
  section.append(select);
  const content = node('div');
  section.append(content);
  box.append(section);
  function paint() {
    keepDrafts(content, paintRows);
  }
  function paintRows() {
    const param = select.value,
      model = spec.params[param],
      keys = effect.keyframes[param] || [];
    content.replaceChildren();
    const write = (next, label) => commit([{
      kind: 'set_keyframe',
      effect_id: effect.effect_id,
      param,
      keyframes: next.sort((a, b) => a[0] - b[0])
    }], label);
    const row = (key, index) => {
      const form = draftForm(`keyframe:${effect.effect_id}:${param}:${index}`);
      const time = input('Time in owner (s)', key[0] - origin, {
        name: 'time',
        type: 'number',
        min: 0,
        max: Math.max(0, end - origin),
        step: 'any'
      });
      const value = input(`${param}${model.unit ? ` (${model.unit})` : ''}`, key[1], {
        name: 'key_value',
        type: 'number',
        step: 'any',
        ...(model.range ? {
          min: model.range[0],
          max: model.range[1]
        } : {})
      });
      const easing = node('select', undefined, {
        'aria-label': 'Effect keyframe interpolation',
        name: 'easing'
      });
      for (const kind of spec.interp) easing.append(node('option', kind, {
        value: kind
      }));
      easing.value = key[2];
      for (const n of [time.field, value.field, easing]) n.disabled = disabled;
      form.append(time.wrap, value.wrap, easing, button(index < 0 ? 'Add effect keyframe' : 'Update effect keyframe', () => {
        if (!form.reportValidity()) return;
        const at = Number(time.field.value) + origin;
        const next = keys.filter((k, i) => i !== index && Math.abs(k[0] - at) > frame() / 2);
        next.push([at, Number(value.field.value), easing.value]);
        return write(next, 'Edit effect keyframes');
      }, disabled));
      if (index >= 0) form.append(button('Delete keyframe', () => write(keys.filter((_, i) => i !== index), 'Delete effect keyframe'), disabled, 'btn-danger'));
      content.append(form);
    };
    keys.forEach(row);
    row([Math.max(origin, Math.min(end, owner.kind === 'clip' ? origin + (state.playheadSec || 0) - target.position_sec : state.playheadSec || 0)), effect.params[param] ?? model.default ?? 0, spec.interp[0] || 'linear'], -1);
    if (keys.length) content.append(button('Remove parameter animation', () => write([], 'Remove effect animation'), disabled, 'btn-danger'));
  }
  select.addEventListener('change', paint);
  paint();
}
window.addEventListener('openedit:timeline-rendered', decorateTimeline);
window.addEventListener('openedit:snapshot', () => {
  decorateSelection();
  renderInspector();
});
window.addEventListener('openedit:studio-selection', decorateSelection);
window.addEventListener('openedit:project-selected', () => {
  owner = null;
  renderInspector();
});
window.addEventListener('openedit:inspect-clip', event => {
  if (event.detail.select && clipById(event.detail.clipId)) { selectClip(event.detail.clipId); return; }
  owner = {
    kind: 'clip',
    id: event.detail.clipId
  };
  renderInspector();
});
area.addEventListener('keydown', safe(async event => {
  if (event.key === 'Delete' || event.key === 'Backspace') {
    if (event.defaultPrevented || event.isComposing || event.repeat || event.ctrlKey || event.metaKey || event.altKey ||
        event.target.closest('button,input,textarea,select,[contenteditable]:not([contenteditable="false"])')) return;
    event.preventDefault();
    const id = event.target.closest('.timeline-clip')?.dataset.clipId;
    if (id && clipById(id) && !studio.selectedIds.includes(id)) selectClip(id);
    await removeSelected(event.shiftKey);
  }
}));
const toolbar = node('div', undefined, {
  class: 'timeline-create-tracks'
});
for (const kind of ['video', 'audio']) toolbar.append(button(`+ ${kind} track`, async () => {
  const project = state.currentProjectId;
  if (!project) return;
  if (studio.projectId !== project) await loadStudio();
  if (state.currentProjectId !== project || studio.projectId !== project) return;
  await commit([{
    kind: 'set_track_properties',
    track_id: uid(kind),
    track_kind: kind,
    label: `${kind === 'video' ? 'Video' : 'Audio'} ${tracks().filter(t => t.kind === kind).length + 1}`
  }], `Add ${kind} track`);
}, false, 'btn-ghost'));
// Replace the existing 20px ruler spacer so track rows remain aligned.
window.addEventListener('openedit:timeline-rendered', () => labels.firstElementChild?.replaceWith(toolbar));
fetch('/api/studio/effects').then(r => r.json()).then(r => {
  capabilities = r.effects;
  renderInspector();
}).catch(() => {});
window.addEventListener('openedit:setup-changed', renderInspector);
