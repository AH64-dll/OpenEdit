/* One project snapshot and selection shared by the studio, inspector and AI. */
import { state } from './state.js';

export const studio = { projectId: null, revision: null, objects: [], selectedIds: [],
  documentId: null, selectedMarks: [], region: null, busy: false, autoKey: false, geometry: [] };
let serial = 0;
let session = 0;
const announce = name => {
  state.editingSelection = studio.projectId === state.currentProjectId && Number.isInteger(studio.revision)
    ? { selected_ids: studio.selectedIds, annotation_ids: studio.selectedMarks, document_id: studio.documentId,
      region: studio.region, expected_revision: studio.revision } : null;
  window.dispatchEvent(new CustomEvent(`openedit:studio-${name}`, { detail: studio }));
};
export async function studioRequest(suffix, body, projectId = state.currentProjectId) {
  if (!projectId) throw new Error('Select a project first.');
  const response = await fetch(`/api/projects/${encodeURIComponent(projectId)}${suffix}`, body === undefined ? {} : {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
  const result = await response.json();
  if (!response.ok) {
    const message = result.detail || result.error || 'Editing request failed';
    const error = new Error(typeof message === 'string' ? message : 'Check the editing values.');
    error.stale = response.status === 409; throw error;
  }
  return result;
}
export async function loadStudio() {
  const projectId = state.currentProjectId, token = ++serial;
  if (!projectId) return;
  const result = await studioRequest('/studio?include_source=true', undefined, projectId);
  if (token !== serial || projectId !== state.currentProjectId) return;
  if (studio.projectId !== projectId) {
    studio.selectedIds = []; studio.selectedMarks = []; studio.documentId = null; studio.region = null;
    studio.autoKey = false; studio.geometry = [];
  }
  Object.assign(studio, { projectId, revision: result.graph_revision, objects: result.objects });
  announce('loaded'); return result;
}
export function selectObjects(ids, documentId = studio.documentId) {
  studio.selectedIds = [...new Set(ids)]; studio.documentId = documentId; studio.region = null;
  state.selectedIds = studio.selectedIds;
  announce('selection');
}
export function selectMarks(ids) { studio.selectedMarks = [...new Set(ids)]; announce('selection'); }
export function selectRegion(region, markIds = studio.selectedMarks) {
  studio.region = region; studio.documentId = null;
  studio.selectedMarks = [...new Set(markIds)]; announce('selection');
}
export function studioObject(kind, id) { return studio.objects.find(o => o.kind === kind && o.object_id === id); }
// An async prepare/compile is read-only. Its eventual write must still
// belong to the original page visit, document, and revision.
export function captureStudioTarget() {
  if (!state.currentProjectId || studio.projectId !== state.currentProjectId || !Number.isInteger(studio.revision))
    throw new Error('Wait for this project to finish loading.');
  return { projectId: studio.projectId, revision: studio.revision, documentId: studio.documentId, session };
}
export function requireStudioTarget(target) {
  if (target.session !== session || target.projectId !== state.currentProjectId ||
      target.revision !== studio.revision || target.documentId !== studio.documentId)
    throw new Error('The project, composition or revision changed. Try the edit again.');
}
export async function commitStudio(changes, label, ops = []) {
  if (studio.busy) throw new Error('An edit is being saved.');
  const target = captureStudioTarget(), {projectId} = target;
  studio.busy = true; announce('busy');
  try {
    const result = await studioRequest('/studio', { expected_revision: target.revision, changes, ops, label }, projectId);
    if (target.session === session) await loadStudio();
    if (target.session !== session) throw new Error('Edit saved to the original project; the current project was not changed.');
    if (result.changed) window.dispatchEvent(new CustomEvent('openedit:graph-changed', { detail: { projectId, studio: true } }));
    return result;
  } finally { if (target.session === session) { studio.busy = false; announce('busy'); } }
}
export async function editingContext() {
  const projectId = state.currentProjectId, token = session;
  if (projectId !== studio.projectId || !Number.isInteger(studio.revision)) {
    throw new Error('Wait for this project to finish loading.');
  }
  const result = await studioRequest('/editing-context', { selected_ids: studio.selectedIds,
    annotation_ids: studio.selectedMarks, playhead_sec: state.playheadSec || 0, document_id: studio.documentId, region: studio.region }, projectId);
  if (token !== session || projectId !== state.currentProjectId) throw new Error('Project changed.');
  return result;
}
let selectionTimer;
function publishSelection() {
  clearTimeout(selectionTimer);
  selectionTimer = setTimeout(() => {
    if (studio.projectId !== state.currentProjectId || !Number.isInteger(studio.revision)) return;
    studioRequest('/studio/selection', { expected_revision: studio.revision, selected_ids: studio.selectedIds,
      annotation_ids: studio.selectedMarks, document_id: studio.documentId, region: studio.region,
      playhead_sec: state.playheadSec || 0 }).catch(error => {
        if (error.stale) loadStudio().catch(() => {});
      });
  }, 300);
}
window.addEventListener('openedit:studio-selection', publishSelection);
window.addEventListener('openedit:studio-loaded', publishSelection);
window.addEventListener('openedit:studio-playhead', publishSelection);
window.addEventListener('openedit:project-selected', () => {
  // Discard the previous project's visible selections and copyable context
  // immediately, even when the new project's request is slow or fails.
  ++serial; ++session; clearTimeout(selectionTimer);
  Object.assign(studio, { projectId: null, revision: null, objects: [], selectedIds: [],
    documentId: null, selectedMarks: [], region: null, autoKey: false, geometry: [], busy: false });
  state.selectedIds = []; announce('selection');
  loadStudio().catch(() => {});
});
window.addEventListener('openedit:graph-changed', event => {
  if (!event.detail?.studio && event.detail?.projectId === state.currentProjectId) loadStudio().catch(() => {});
});
window.addEventListener('openedit:snapshot', () => {
  if (studio.projectId !== state.currentProjectId || studio.revision !== state.currentProjectState?.graph_revision) loadStudio().catch(() => {});
});
