/* Project-local guidance. No automatic memory, Markdown rendering, file paths, or remote requests. */
import { state } from './state.js';

const empty = () => ({ skill: 'none', filename: '', markdown: '', remember: false, memory: '' });
const bytes = text => new TextEncoder().encode(text).length;

function mount() {
  const host = document.getElementById('project-guidance');
  if (!host || host.dataset.ready) return;
  host.dataset.ready = 'true';
  // All interpolated data is subsequently assigned using value/textContent, never innerHTML.
  host.innerHTML = `<details id="guidance-panel"><summary>Skills &amp; project memory</summary>
    <p class="small muted">Optional. Saved guidance is visible to the agents you use for this project.
    It does not grant tools or run code. Leave out passwords and API keys.</p>
    <fieldset disabled>
      <label>Editing skill <select id="guidance-skill"><option value="none">No skill</option></select></label>
      <label id="guidance-upload-row" hidden>Choose a Markdown file (up to 4 KB)
        <input type="file" id="guidance-upload" accept=".md,text/markdown"></label>
      <p class="small" id="guidance-file-name" hidden></p>
      <details id="guidance-preview" hidden><summary>Read skill text</summary><pre></pre></details>
      <label><input type="checkbox" id="guidance-remember"> Remember editing notes for this project</label>
      <label id="guidance-memory-row" hidden>Project memory
        <textarea id="guidance-memory" rows="3" maxlength="2048" placeholder="Keep interview answers intact. Use warm titles."></textarea></label>
      <div><button type="button" class="btn btn-secondary btn-xs" id="guidance-save">Save guidance</button>
      <button type="button" class="btn btn-ghost btn-xs" id="guidance-reset">Clear saved guidance</button></div>
    </fieldset>
    <p id="guidance-status" role="status" class="small muted"></p>
    <button hidden type="button" class="btn btn-ghost btn-xs" id="guidance-reload">Reload saved guidance</button></details>`;
  const part = id => host.querySelector('#guidance-' + id);
  const panel = part('panel'), fields = host.querySelector('fieldset'), skill = part('skill');
  const remember = part('remember'), memory = part('memory'), status = part('status');
  const upload = part('upload'), reload = part('reload');
  let generation = 0, fileRequest = 0, owner = null, version = null, catalog = [], custom = null;
  let saved = empty(), dirty = false, reading = false;
  const current = (id, gen) => owner === id && state.currentProjectId === id && generation === gen;
  const url = id => '/api/projects/' + encodeURIComponent(id) + '/guidance';
  const showStatus = text => { status.textContent = text; };
  const option = (value, name) => { const opt = document.createElement('option'); opt.value = value; opt.textContent = name; return opt; };
  function preview() {
    const own = skill.value === 'custom', name = part('file-name'), box = part('preview');
    part('upload-row').hidden = !own;
    name.hidden = !own || !custom;
    name.textContent = own && custom ? custom.filename : '';
    const text = own ? custom?.markdown : catalog.find(s => s.id === skill.value)?.markdown;
    box.hidden = !text;
    box.querySelector('pre').textContent = text || '';
    part('memory-row').hidden = !remember.checked;
    memory.disabled = !remember.checked;
    part('save').disabled = !dirty || reading || (own && !custom);
    part('reset').disabled = !dirty && saved.skill === 'none' && !saved.remember;
  }
  function populate(data) {
    saved = { ...data }; dirty = false;
    custom = data.skill === 'custom' ? { filename: data.filename, markdown: data.markdown } : null;
    upload.value = ''; skill.value = data.skill;
    remember.checked = data.remember; memory.value = data.memory; preview();
  }
  function clear(id) {
    generation++; fileRequest++; owner = id; version = null; catalog = []; reading = false;
    skill.replaceChildren(option('none', 'No skill'));
    part('preview').open = false; reload.hidden = true; fields.disabled = true;
    populate(empty()); showStatus(id ? 'Open to load this project’s guidance.' : 'Select a project first.');
  }
  async function load() {
    const id = state.currentProjectId;
    clear(id);
    const gen = generation;
    if (!id || !panel.open) return;
    showStatus('Loading…');
    try {
      const response = await fetch(url(id), { cache: 'no-store' });
      if (!response.ok) throw new Error('Could not load guidance.');
      const result = await response.json();
      if (!current(id, gen)) return;
      catalog = result.skills; version = result.revision;
      skill.append(...catalog.map(s => option(s.id, s.label)), option('custom', 'My Markdown file…'));
      populate(result.guidance); fields.disabled = false;
      showStatus('Only saved changes are shared.');
    } catch (error) {
      if (current(id, gen)) { showStatus(error.message); reload.hidden = false; }
    }
  }
  function changed() { dirty = true; preview(); showStatus('Unsaved changes.'); }
  skill.addEventListener('change', () => { fileRequest++; reading = false; changed(); });
  remember.addEventListener('change', changed);
  memory.addEventListener('input', changed);
  upload.addEventListener('change', async () => {
    const file = upload.files?.[0], id = owner, gen = generation, op = ++fileRequest;
    // Invalid replacement must not leave an earlier file silently selected.
    custom = null; reading = !!file; changed();
    if (!file) return;
    try {
      if (!file.name.toLowerCase().endsWith('.md') || file.size > 4096)
        throw new Error('Choose a .md file no larger than 4096 bytes.');
      const markdown = new TextDecoder('utf-8', {fatal:true}).decode(await file.arrayBuffer());
      if (!current(id, gen) || op !== fileRequest || skill.value !== 'custom') return;
      if (!markdown.trim()) throw new Error('The skill file is empty.');
      custom = { filename: file.name, markdown }; showStatus('File selected. Review the text, then save.');
    } catch (error) {
      if (current(id, gen) && op === fileRequest) showStatus(error.message || 'Choose a UTF-8 Markdown file.');
    } finally {
      if (current(id, gen) && op === fileRequest) { reading = false; preview(); }
    }
  });
  async function write(data) {
    const id = owner, gen = generation;
    if (!id || !current(id, gen) || !Number.isInteger(version) || fields.disabled) return;
    if (bytes(data.memory) > 2048) { showStatus('Memory is limited to 2048 UTF-8 bytes.'); return; }
    fields.disabled = true; reload.hidden = true; showStatus('Saving…');
    try {
      const response = await fetch(url(id), { method: 'PUT', headers: { 'Content-Type':'application/json' },
        body: JSON.stringify({ expected_revision:version, guidance:data }) });
      const result = await response.json();
      if (!current(id, gen)) return;
      if (!response.ok) {
        if (response.status === 409) { version = null; reload.hidden = false; }
        throw new Error(typeof result.error === 'string' ? result.error : 'Could not save guidance.');
      }
      version = result.revision; populate(result.guidance);
      showStatus(data.skill === 'none' && !data.remember ? 'No guidance shared.' : 'Saved for this project.');
    } catch (error) { if (current(id, gen)) showStatus(error.message); }
    finally { if (current(id, gen)) fields.disabled = version === null; }
  }
  part('save').addEventListener('click', () => {
    if (skill.value === 'custom' && !custom) return;
    const data = { ...empty(), skill: skill.value, remember:remember.checked, memory:remember.checked ? memory.value : '' };
    if (skill.value === 'custom') Object.assign(data, custom);
    write(data);
  });
  part('reset').addEventListener('click', () => {
    if (window.confirm('Remove this project’s selected skill and editing notes?')) write(empty());
  });
  reload.addEventListener('click', load);
  panel.addEventListener('toggle', () => { if (panel.open && (owner !== state.currentProjectId || version === null)) load(); });
  window.addEventListener('openedit:project-selected', load);
  // refreshProjects can remove the final project without firing a project-selected event.
  window.addEventListener('openedit:snapshot', () => { if (owner !== state.currentProjectId) load(); });
  clear(state.currentProjectId);
}
window.addEventListener('openedit:guidance-ready', mount);
if (typeof document !== 'undefined') {
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', mount); else mount();
}
