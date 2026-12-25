/* Pending MCP edits remain separate from the timeline until the editor accepts. */
import { el, showToast } from './dom.js';
import { state } from './state.js';
import { loadStudio, studioRequest } from './studio-state.js';

let generation = 0, fingerprint = '', lastProject = null;
const root = () => document.getElementById('agent-proposals');
const current = id => id === state.currentProjectId;
const button = (label, primary = false) => el('button', {
  type: 'button', class: 'btn btn-xs ' + (primary ? 'btn-primary' : 'btn-ghost'),
}, label);
const text = message => el('p', { class: 'muted small' }, message);
const humanize = key => String(key || 'edit').replaceAll('_', ' ');

function connectionPanel(id) {
  const panel = el('details', {}, [el('summary', {}, 'Connect an agent for review')]);
  const format = el('select', { 'aria-label': 'Agent host configuration format' }, [
    el('option', { value: 'mcp' }, 'Standard MCP (JSON)'),
    el('option', { value: 'codex' }, 'Codex (TOML)'),
    el('option', { value: 'opencode' }, 'OpenCode (JSON)'),
  ]);
  const config = el('textarea', { rows: '3', readonly: 'readonly', 'aria-label': 'Review-only agent configuration' });
  const copy = button('Copy config'), status = el('p', { class: 'muted small', role: 'status' });
  let version = 0;
  const fetchConfig = async () => {
    const token = ++version;
    copy.disabled = true; config.value = ''; status.textContent = '';
    try {
      const result = await studioRequest('/review-connection?format=' + encodeURIComponent(format.value), undefined, id);
      if (!current(id) || token !== version || !panel.isConnected) return;
      config.value = result.config; copy.disabled = false;
    } catch (error) { if (current(id) && token === version) status.textContent = error.message; }
  };
  copy.disabled = true;
  copy.addEventListener('click', async () => {
    try { await navigator.clipboard.writeText(config.value); status.textContent = 'Copied.'; }
    catch { config.focus(); config.select(); status.textContent = 'Press Ctrl+C or Cmd+C to copy the selected config.'; }
  });
  panel.addEventListener('toggle', () => { if (panel.open && !config.value) fetchConfig(); });
  format.addEventListener('change', fetchConfig);
  panel.append(text('Add this entry to your agent host, then reconnect it. On this connection the agent can inspect this project and suggest edits, but only you can apply them here.'),
    format, config, copy, status);
  return panel;
}

function renderProposal(id, item) {
  const card = el('article', { class: 'history-action' });
  const review = button('Review changes');
  review.setAttribute('aria-expanded', 'false');
  const box = el('div', {});
  const loading = text('');
  const redraw = async () => {
    if (review.getAttribute('aria-expanded') === 'true') {
      review.setAttribute('aria-expanded', 'false'); box.replaceChildren(); return;
    }
    review.disabled = true; loading.textContent = 'Loading proposed changes…';
    try {
      const response = await studioRequest('/proposals?proposal_id=' + encodeURIComponent(item.proposal_id), undefined, id);
      if (!current(id) || !card.isConnected) return;
      const p = response.proposal;
      if (p.state !== 'pending') { await refresh(); return; }
      const updates = [...p.changes.map(c => (c.data === null ? 'Remove ' : 'Set ') + humanize(c.kind) + ': ' + c.object_id),
        ...p.ops.map(op => humanize(op.kind) + (op.clip_id ? ': ' + op.clip_id : ''))];
      const list = el('ul', {}, updates.map(v => el('li', {}, v)));
      const payload = el('details', {}, [el('summary', {}, 'Exact changes'),
        el('pre', { style: 'max-height:14rem;overflow:auto;white-space:pre-wrap;overflow-wrap:anywhere' },
          JSON.stringify({ changes: p.changes, ops: p.ops }, null, 2))]);
      const approve = button('Approve edit', true), reject = button('Reject');
      approve.disabled = p.stale;
      const feedback = el('input', { type: 'text', maxlength: '500', placeholder: 'Optional feedback if rejecting',
        'aria-label': 'Feedback for this proposal' });
      const decide = async decision => {
        if (!current(id) || !card.isConnected) return;
        approve.disabled = reject.disabled = review.disabled = true;
        try {
          const result = await studioRequest('/proposals/' + encodeURIComponent(p.proposal_id) + '/' + decision,
            { expected_revision: p.base_revision, feedback: decision === 'reject' ? feedback.value : '' }, id);
          if (!current(id)) return;
          if (result.changed) {
            await loadStudio();
            if (current(id)) window.dispatchEvent(new CustomEvent('openedit:graph-changed', { detail: { projectId: id, studio: true } }));
          }
          if (current(id)) showToast(result.state === 'approved' ?
            (result.changed ? 'Edit applied. Use Undo to take it back.' : 'Approved. Nothing on the timeline changed.') :
            'Proposal rejected. The edit was not applied.', 'success');
        } catch (error) {
          if (current(id)) showToast(error.message, 'error');
        } finally {
          if (current(id)) { approve.disabled = p.stale; reject.disabled = review.disabled = false; await refresh(); }
        }
      };
      approve.addEventListener('click', () => decide('approve'));
      reject.addEventListener('click', () => decide('reject'));
      box.replaceChildren(list, payload, feedback, approve, reject);
      loading.textContent = p.stale ? 'The project changed. Reject this version and ask for a fresh proposal.' : '';
      review.setAttribute('aria-expanded', 'true');
    } catch (error) { if (current(id)) loading.textContent = error.message; }
    finally { review.disabled = false; }
  };
  review.addEventListener('click', redraw);
  card.append(el('strong', {}, item.label), text(item.stale ? 'Outdated · cannot apply' : 'Awaiting your review'),
    review, loading, box);
  return card;
}

async function refresh() {
  const host = root(), id = state.currentProjectId, token = ++generation;
  if (!host) return;
  if (id !== lastProject || (id && !host.querySelector('[data-inbox]'))) {
    fingerprint = ''; host.replaceChildren(); lastProject = id;
    if (id) host.append(el('strong', {}, 'Proposed edits'), el('div', { 'data-inbox': '' }), connectionPanel(id));
  }
  if (!id) return;
  const inbox = host.querySelector('[data-inbox]');
  try {
    const result = await studioRequest('/proposals', undefined, id);
    if (token !== generation || !current(id)) return;
    // Preserve focus and rejection-feedback drafts when the inbox hasn't changed.
    const key = JSON.stringify(result.proposals.map(p => [p.proposal_id, p.stale]));
    if (key === fingerprint) return;
    fingerprint = key;
    inbox.replaceChildren(...(result.proposals.length ?
      result.proposals.map(p => renderProposal(id, p)) : [text('No edits waiting for approval.')]));
  } catch (error) {
    if (token === generation && current(id)) {
      fingerprint = ''; inbox.replaceChildren(text('Could not load proposed edits: ' + error.message));
    }
  }
}
for (const event of ['openedit:project-selected', 'openedit:guide-open', 'openedit:guidance-ready', 'openedit:graph-changed']) {
  window.addEventListener(event, refresh);
}
document.addEventListener('DOMContentLoaded', refresh);
setInterval(() => {
  if (!document.hidden && state.currentProjectId && root()?.getClientRects().length) refresh();
}, 5000);
