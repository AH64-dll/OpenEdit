/* ============================================================
   dom.js — shared DOM helpers used by every UI module. Keeps the
   "create an element / format a number / show a toast" code in
   one place so the other modules don't duplicate it.
   ============================================================ */

export const $ = (sel, root = (typeof document !== 'undefined' ? document : null)) => {
  if (!root) return null;
  return root.querySelector(sel);
};

export const $$ = (sel, root = (typeof document !== 'undefined' ? document : null)) => {
  if (!root) return [];
  return Array.from(root.querySelectorAll(sel));
};

// This is the chat socket's status, not the capability of the entire editor.
const chatLinks = {
  connected: ['Chat online', 'Built-in agent chat connected'],
  connecting: ['Connecting', 'Connecting to built-in agent chat'],
  disconnected: ['Chat offline', 'Built-in agent chat disconnected'],
};
export function renderChatConnection(stateName) {
  const node = $('#conn-status');
  if (!node) return;
  const view = chatLinks[stateName];
  node.hidden = !view;
  node.className = view ? 'conn-status ' + stateName : 'conn-status';
  const [label, description] = view || ['', ''];
  if (node.textContent !== label) node.textContent = label;
  if (view) node.title = description;
  else node.removeAttribute('title');
}

export function el(tag, props = {}, children = []) {
  const svg = tag === 'svg' && typeof document.createElementNS === 'function';
  const node = svg ? document.createElementNS('http://www.w3.org/2000/svg', tag) : document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k === 'class' && !svg) node.className = v;
    else if (k === 'dataset') Object.assign(node.dataset, v);
    else if (k.startsWith('on') && typeof v === 'function') node.addEventListener(k.slice(2).toLowerCase(), v);
    else if (k === 'html') node.innerHTML = v;
    else node.setAttribute(k, v);
  }
  for (const c of [].concat(children)) {
    if (c == null) continue;
    node.appendChild(typeof c === 'string' ? document.createTextNode(c) : c);
  }
  return node;
}

// One restrained icon vocabulary keeps generated controls crisp and aligned.
// Icons are DOM nodes (not glyphs) so they inherit the button's color and
// remain legible across themes, zoom levels, and platform font stacks.
const ICON_PATHS = {
  plus: '<path d="M12 5v14M5 12h14"/>',
  refresh: '<path d="M20 11a8 8 0 0 0-14.9-4L3 10m0 0h6M4 13a8 8 0 0 0 14.9 4L21 14m0 0h-6"/>',
  film: '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="m7 5 2 3m4-3 2 3m-8 8 2 3m4-3 2 3M3 10h18M3 14h18"/>',
  video: '<rect x="3" y="6" width="13" height="12" rx="2"/><path d="m16 10 5-3v10l-5-3z"/>',
  settings: '<path d="M12 8.5a3.5 3.5 0 1 0 0 7 3.5 3.5 0 0 0 0-7Z"/><path d="m19.4 15 .1.1a1.4 1.4 0 0 1-2 2l-.1-.1a1.5 1.5 0 0 0-2.5 1v.2a1.4 1.4 0 0 1-2.8 0V18a1.5 1.5 0 0 0-2.5-1l-.1.1a1.4 1.4 0 0 1-2-2l.1-.1a1.5 1.5 0 0 0-1-2.5h-.2a1.4 1.4 0 0 1 0-2.8h.2a1.5 1.5 0 0 0 1-2.5l-.1-.1a1.4 1.4 0 0 1 2-2l.1.1a1.5 1.5 0 0 0 2.5-1v-.2a1.4 1.4 0 0 1 2.8 0v.2a1.5 1.5 0 0 0 2.5 1l.1-.1a1.4 1.4 0 0 1 2 2l-.1.1a1.5 1.5 0 0 0 1 2.5h.2a1.4 1.4 0 0 1 0 2.8h-.2a1.5 1.5 0 0 0-1 2.5Z"/>',
  sun: '<circle cx="12" cy="12" r="3.5"/><path d="M12 2v2.2M12 19.8V22M4.9 4.9l1.6 1.6m10.9 10.9 1.6 1.6M2 12h2.2M19.8 12H22M4.9 19.1l1.6-1.6M17.4 6.5l1.6-1.6"/>',
  moon: '<path d="M20.5 14.2A8.5 8.5 0 0 1 9.8 3.5 8.5 8.5 0 1 0 20.5 14.2Z"/>',
  upload: '<path d="M12 16V4m0 0L7.5 8.5M12 4l4.5 4.5M5 14v4h14v-4"/>',
  trash: '<path d="M4 7h16m-10 4v6m4-6v6M9 7V4h6v3m-9 0 1 13h10l1-13"/>',
  check: '<path d="m5 12 4 4L19 6"/>',
  close: '<path d="m6 6 12 12M18 6 6 18"/>',
  play: '<path d="m9 6 9 6-9 6z"/>',
  pause: '<path d="M8 6v12M16 6v12"/>',
  audio: '<path d="M5 9v6h3l4 3V6L8 9H5Zm11 0a4 4 0 0 1 0 6m2-8a7 7 0 0 1 0 10"/>',
  monitor: '<rect x="3" y="5" width="18" height="13" rx="2"/><path d="M8 21h8m-4-3v3"/>',
  image: '<rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="8" cy="9" r="1.5"/><path d="m4 17 5-5 3 3 2-2 6 6"/>',
  file: '<path d="M6 3h8l4 4v14H6z"/><path d="M14 3v5h5M9 13h6m-6 4h6"/>',
  hourglass: '<path d="M7 3h10M7 21h10M8 3c0 4 4 4.5 4 6s-4 2-4 6h8c0-4-4-4.5-4-6s4-2 4-6"/>',
  enter: '<path d="m9 10-5 5 5 5"/><path d="M20 4v7a4 4 0 0 1-4 4H4"/>',
};

export function icon(name, className = 'icon-svg') {
  const svg = el('svg', {
    class: className,
    viewBox: '0 0 24 24',
    'aria-hidden': 'true',
    focusable: 'false',
  });
  svg.innerHTML = `<g fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${ICON_PATHS[name] || ICON_PATHS.monitor}</g>`;
  return svg;
}

let toastTimer = 0;

export function showToast(message, kind = '') {
  const t = $('#toast');
  if (!t) return;
  t.textContent = message;
  t.className = 'toast ' + kind;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.add('hidden'), 3000);
}

export function fmtBytes(n) {
  if (!n && n !== 0) return '—';
  const units = ['B', 'KB', 'MB', 'GB'];
  let i = 0;
  while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
  return `${n.toFixed(n < 10 && i > 0 ? 1 : 0)} ${units[i]}`;
}

export function fmtDuration(s) {
  if (!s || s <= 0) return '0:00';
  const m = Math.floor(s / 60);
  const sec = Math.floor(s % 60);
  return `${m}:${sec.toString().padStart(2, '0')}`;
}

export function fmtTime(iso) {
  if (!iso) return '';
  try {
    // Accept epoch SECONDS (render/note timestamps) or ISO strings.
    let value = iso;
    if (typeof value === 'number' || /^\d{9,10}(\.\d+)?$/.test(String(value).trim())) {
      value = Number(value) * 1000;
    }
    const d = new Date(value);
    if (Number.isNaN(d.getTime())) return String(iso);
    return d.toLocaleString();
  } catch { return String(iso); }
}

let _modalOpener = null;

// Round-5 C3: modal focus containment. showModal saves the opener, focuses the
// first enabled control, and traps Tab inside the dialog; hideModal restores
// focus to the opener and removes the trap.
function _modalTabbables(node) {
  if (!node) return [];
  return [...node.querySelectorAll(
    'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), ' +
    'textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'
  )].filter((el) => {
    try {
      const r = el.getBoundingClientRect();
      return r.width > 0 && r.height > 0 && (typeof getComputedStyle === 'undefined' || getComputedStyle(el).visibility !== 'hidden');
    } catch { return false; }
  });
}

function _trapModalFocus(node, ev) {
  if (ev.key !== 'Tab') return;
  const tabbables = _modalTabbables(node);
  if (!tabbables.length) return;
  const first = tabbables[0];
  const last = tabbables[tabbables.length - 1];
  if (ev.shiftKey && document.activeElement === first) {
    ev.preventDefault();
    last.focus();
  } else if (!ev.shiftKey && document.activeElement === last) {
    ev.preventDefault();
    first.focus();
  }
}

export function showModal(id) {
  const node = $('#' + id);
  if (!node) return;
  if (node.classList && typeof node.classList.contains === 'function' && !node.classList.contains('hidden')) return;
  // Round-5 C3 focus containment is progressive enhancement: never let the
  // trap wiring break modal open in constrained harnesses/mocks.
  try {
    if (node.classList) node.classList.remove('hidden');
    if (document.activeElement && document.activeElement !== document.body) _modalOpener = document.activeElement;
    if (node.setAttribute) node.setAttribute('aria-modal', 'true');
    if (typeof node.querySelectorAll === 'function') {
      const first = _modalTabbables(node)[0];
      if (first && typeof first.focus === 'function') first.focus();
      node._trapHandler = (ev) => _trapModalFocus(node, ev);
      document.addEventListener('keydown', node._trapHandler, true);
    }
  } catch (e) {
    if (node.classList) node.classList.remove('hidden');
  }
}
export function hideModal(id) {
  const node = $('#' + id);
  if (!node) return;
  node.classList.add('hidden');
  if (node._trapHandler) {
    document.removeEventListener('keydown', node._trapHandler, true);
    node._trapHandler = null;
  }
  stopModalMedia(id);
  if (_modalOpener && _modalOpener.isConnected) _modalOpener.focus();
  _modalOpener = null;
}
export function hideAllModals() {
  const opened = $$('.modal:not(.hidden)');
  if (!opened.length) return;
  opened.forEach(m => {
    m.classList.add('hidden');
    if (m._trapHandler) {
      document.removeEventListener('keydown', m._trapHandler, true);
      m._trapHandler = null;
    }
    stopModalMedia(m.id);
  });
  if (_modalOpener?.isConnected) _modalOpener.focus();
  _modalOpener = null;
}
export function stopModalMedia(id) {
  if (id) {
    const video = $(`#${id} video`);
    if (video) { video.pause(); video.removeAttribute('src'); video.load(); }
    return;
  }
  $$('.modal video').forEach(v => { v.pause(); v.removeAttribute('src'); v.load(); });
}

export function truncate(s, n) {
  if (!s) return '';
  return s.length <= n ? s : s.slice(0, n - 1) + '…';
}

/* Inspector panels rebuild on every studio refresh. Keep what the user is
   typing: capture edited fields inside `root`, rebuild, then restore them.
   Fields are matched by their form's data-draft-key plus the field name, and
   only restored when the rebuilt field still starts from the same value, so
   a real external change to the object wins over a stale draft. `forms`
   limits preservation to the forms this caller actually rebuilds. */
export function keepDrafts(root, rebuild, forms = 'form[data-draft-key]') {
  const drafts = new Map();
  let focused = null;
  if (root) for (const form of root.querySelectorAll(forms)) {
    for (const field of form.elements) {
      if (!field.name || field.type === 'submit' || field.type === 'button') continue;
      const value = field.type === 'checkbox' ? String(field.checked) : field.value;
      const id = `${form.dataset.draftKey}\u0000${field.name}`;
      if (field.dataset.draftInitial !== undefined && value !== field.dataset.draftInitial) drafts.set(id, { value, initial: field.dataset.draftInitial });
      if (field === document.activeElement) focused = { id, start: field.selectionStart, end: field.selectionEnd };
    }
  }
  const result = rebuild();
  if (root) for (const form of root.querySelectorAll(forms)) {
    for (const field of form.elements) {
      if (!field.name || field.type === 'submit' || field.type === 'button') continue;
      const current = field.type === 'checkbox' ? String(field.checked) : field.value;
      field.dataset.draftInitial = current;
      const id = `${form.dataset.draftKey}\u0000${field.name}`, draft = drafts.get(id);
      if (draft && draft.initial === current) {
        if (field.type === 'checkbox') field.checked = draft.value === 'true'; else field.value = draft.value;
      }
      if (focused?.id === id && !field.disabled) {
        field.focus({ preventScroll: true });
        try { if (focused.start != null) field.setSelectionRange(focused.start, focused.end); } catch {}
      }
    }
  }
  return result;
}
