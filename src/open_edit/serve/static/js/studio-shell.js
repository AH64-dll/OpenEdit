/* Accessible persistent panel sizes and provider-independent AI context. */
import { state } from './state.js';
import { studio, editingContext, commitStudio, selectMarks } from './studio-state.js';
import { showToast } from './dom.js';
import { setupPanels } from './workspace-panels.js';

function divider(host, side, property, initial, min, max) {
  const button = document.createElement('button'); button.type = 'button';
  const horizontal = side === 'timeline';
  button.className = `studio-divider ${horizontal ? 'horizontal' : 'vertical'} ${side}`;
  button.setAttribute('role', 'separator'); button.setAttribute('aria-label', `Resize ${side} panel`);
  button.setAttribute('aria-orientation', horizontal ? 'horizontal' : 'vertical');
  let value = initial;
  try { value = Number(localStorage.getItem(`open_edit.panel.${side}`)) || initial; } catch {}
  function set(next) {
    value = Math.max(min, Math.min(max, next)); document.documentElement.style.setProperty(property, `${value}px`);
    button.setAttribute('aria-valuenow', String(Math.round(value))); button.setAttribute('aria-valuemin', String(min)); button.setAttribute('aria-valuemax', String(max));
  }
  set(value); let drag;
  const remember = () => { try { localStorage.setItem(`open_edit.panel.${side}`, String(value)); } catch {} };
  button.addEventListener('pointerdown', event => { drag = { start: horizontal ? event.clientY : event.clientX, value }; button.setPointerCapture(event.pointerId); event.preventDefault(); });
  button.addEventListener('pointermove', event => { if (!drag) return; const delta = (horizontal ? event.clientY : event.clientX) - drag.start; set(drag.value + delta * (side === 'left' ? 1 : -1)); });
  button.addEventListener('pointerup', () => { drag = null; remember(); });
  button.addEventListener('pointercancel', () => { drag = null; remember(); });
  button.addEventListener('keydown', event => {
    const direction = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -1, ArrowDown: 1 }[event.key];
    if (direction) { event.preventDefault(); set(value + direction * (side === 'left' ? 1 : -1) * (event.shiftKey ? 40 : 10)); remember(); }
  }); host.append(button);
}
document.addEventListener('DOMContentLoaded', () => {
  divider(document.getElementById('left-panel'), 'left', '--studio-left', 240, 180, 480);
  divider(document.getElementById('right-panel'), 'right', '--studio-right', 280, 240, 600);
  divider(document.getElementById('timeline-panel'), 'timeline', '--studio-timeline', Math.round(Math.min(264, Math.max(176, window.innerHeight * .27))), 120, 500);
  const $ = id => document.getElementById(id);
  const panels = setupPanels();
  const form = $('editor-request-form'), prompt = $('editor-request'), save = form.querySelector('button');
  const saved = $('editor-request-status'), selectionLabel = $('studio-ai-selection');
  const context = document.querySelector('.studio-ai-context'), copy = $('studio-copy-context'), inspect = $('studio-inspect-context');
  const liveChat = $('guide-live-chat');
  for (const node of [$('chat-log'), $('chat-status'), $('verify-chip'), $('cost-badge'), document.querySelector('.chat-input-row')]) {
    if (node) liveChat.append(node);
  }

  let project = state.currentProjectId, epoch = 0, contextRun = 0, contextEpoch = 0, writing = false;
  // Keep unapplied text only in this tab and only for its project.
  const drafts = new Map();
  const ready = () => !!project && project === state.currentProjectId && studio.projectId === project && Number.isInteger(studio.revision);
  function disable(control, value) { if (control.disabled !== value) control.disabled = value; }
  function controls() {
    const active = ready();
    disable(prompt, !active || writing);
    disable(save, !active || writing || studio.busy || !prompt.value.trim());
    disable(copy, !active); disable(inspect, !active);
    disable($('guide-review-notes'), !active);
  }
  function invalidateContext() {
    contextRun++; context.textContent = ''; context.hidden = true; inspect.textContent = 'Show context';
  }
  function updateSelection() {
    if (!ready()) { selectionLabel.textContent = project ? 'Loading project…' : 'Choose or create a project to begin.'; controls(); return; }
    const sec = Math.max(0, studio.region?.playhead_sec ?? state.playheadSec ?? 0);
    const time = Math.floor(sec / 60) + ':' + String(Math.floor(sec % 60)).padStart(2, '0');
    const target = studio.region ? 'Selected region' : studio.selectedIds.length ? studio.selectedIds.length + ' selected' : 'Playhead';
    const text = target + ' · ' + time;
    if (selectionLabel.textContent !== text) selectionLabel.textContent = text;
    controls();
  }
  function switchProject() {
    if (project && prompt.value.trim()) drafts.set(project, prompt.value);
    else if (project) drafts.delete(project);
    project = state.currentProjectId; epoch++; writing = false; saved.textContent = '';
    prompt.value = drafts.get(project) || '';
    invalidateContext(); updateSelection();
  }
  prompt.addEventListener('input', controls);
  form.addEventListener('submit', async event => {
    event.preventDefault();
    const text = prompt.value.trim();
    if (!text || !ready() || writing || studio.busy) return;
    const requestEpoch = epoch, requestProject = project;
    writing = true; saved.textContent = 'Saving…'; controls();
    try {
      const id = 'request-' + crypto.randomUUID(), region = studio.region;
      await commitStudio([{kind:'annotation', object_id:id, data:{
        tool:region ? 'rectangle' : 'note', text, points:region
          ? [[region.left, region.top], [region.right, region.bottom]] : [[0,0]],
        target_ids:[...studio.selectedIds], anchor_sec:region?.playhead_sec ?? state.playheadSec ?? 0,
        scope:studio.selectedIds.length ? 'object' : 'frame', coordinate_space:'composition',
      }}], 'AI edit instruction');
      if (requestEpoch !== epoch || requestProject !== state.currentProjectId) return;
      selectMarks([id]); drafts.delete(project); prompt.value = '';
      saved.textContent = 'Saved for your agent. No timeline changes applied.';
    } catch (error) {
      if (requestEpoch === epoch) saved.textContent = 'Not saved: ' + error.message;
    } finally {
      if (requestEpoch === epoch) { writing = false; controls(); }
    }
  });
  async function showContext(clipboard) {
    if (!ready()) return;
    if (!clipboard && !context.hidden) { invalidateContext(); return; }
    const request = ++contextRun, projectAtRequest = project, startingEpoch = contextEpoch;
    const current = () => request === contextRun && projectAtRequest === state.currentProjectId && contextEpoch === startingEpoch;
    try {
      const value = await editingContext();
      if (!current()) return;
      const text = JSON.stringify(value, null, 2);
      if (!clipboard) { context.textContent = text; context.hidden = false; inspect.textContent = 'Hide context'; }
      else {
        if (!navigator.clipboard?.writeText) throw new Error('Clipboard unavailable. Choose Show context to copy it manually.');
        await navigator.clipboard.writeText(text);
        if (current()) showToast('Selection context copied.', 'success');
      }
    } catch (error) { if (current()) showToast(error.message, 'warn'); }
  }
  copy.addEventListener('click', () => showContext(true)); inspect.addEventListener('click', () => showContext(false));
  $('guide-review-history').addEventListener('click', () => { panels.openLibrary(); document.querySelector('.tab[data-tab="edits"]').click(); $('library-view').focus(); });
  $('guide-review-notes').addEventListener('click', () => $('btn-show-notes').click());
  $('dropzone').addEventListener('keydown', e => {
    if (e.target === $('dropzone') && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); $('file-input').click(); }
  });
  window.addEventListener('openedit:project-selected', switchProject);
  window.addEventListener('openedit:studio-busy', controls);
  for (const event of ['openedit:studio-selection', 'openedit:studio-loaded']) window.addEventListener(event, () => { contextEpoch++; invalidateContext(); updateSelection(); });
  window.addEventListener('openedit:studio-playhead', () => {
    if ($('right-panel').inert || document.body.dataset.drawerMode !== 'guide') return;
    if (!context.hidden) invalidateContext();
    updateSelection();
  });
  window.addEventListener('openedit:guide-open', updateSelection);
  function updateMonitor() {
    const snapshot = state.currentProjectState;
    const noProject = !state.currentProjectId;
    // A graphics-only composition has clips but no imported media.
    const hasClips = (snapshot?.timeline_full?.tracks || snapshot?.timeline?.tracks || []).some(t => t.clips?.length);
    const hasAsset = Array.isArray(snapshot?.assets) && snapshot.assets.length > 0;
    const hasGraphics = studio.projectId === state.currentProjectId && studio.objects.some(o => o.kind === 'document');
    const media = $('preview-player').getAttribute('src');
    const hidden = !noProject && (!snapshot || hasClips || hasAsset || hasGraphics || !!media);
    $('monitor-start').hidden = hidden;
    if (hidden) return;
    $('monitor-start-title').textContent = noProject ? 'Start an edit' : 'Bring in your first clip';
    $('monitor-start-hint').textContent = noProject ? 'Create a project or choose one above to open its timeline.' :
      'Import video, audio, or images. Add them from the library to build your timeline.';
    $('monitor-start-action').textContent = noProject ? 'Create project' : 'Import media';
  }
  $('monitor-start-action').addEventListener('click', () => {
    if (!state.currentProjectId) { $('btn-new-project').click(); return; }
    panels.openLibrary(); document.querySelector('.tab[data-tab="assets"]').click(); $('file-input').click();
  });
  for (const event of ['openedit:snapshot', 'openedit:studio-loaded', 'openedit:project-selected']) window.addEventListener(event, updateMonitor);
  // A renderer may finish between project-state notifications.
  $('preview-player').addEventListener('loadedmetadata', updateMonitor);
  switchProject(); updateMonitor();
  window.dispatchEvent(new Event('openedit:guidance-ready'));
  document.getElementById('library-view')?.addEventListener('change', event => {
    document.querySelector(`.tab[data-tab="${event.target.value}"]`)?.click();
  });
  for (const button of document.querySelectorAll('.tab[data-tab]')) button.addEventListener('click', () => {
    document.getElementById('library-view').value = button.dataset.tab;
  });
});
