// Both desktop rails and the small-screen drawer use the same visibility state.
// No overlay covers the timeline: on small screens the open panel occupies the monitor slot.
export function setupPanels() {
  const $ = id => document.getElementById(id);
  const small = matchMedia('(max-width: 900px)');
  const left = $('left-panel'), right = $('right-panel');
  const libraryButton = $('btn-left-panel'), guideButton = $('btn-right-panel');
  const guideMode = $('drawer-mode-guide'), inspectMode = $('drawer-mode-inspect');
  let library = !small.matches, drawer = false, mode = 'guide';
  function paint() {
    const body = document.body;
    body.classList.toggle('panel-left-collapsed', !library);
    body.classList.toggle('panel-right-collapsed', !drawer);
    body.dataset.drawerMode = mode;
    left.classList.toggle('open', library); right.classList.toggle('open', drawer);
    left.inert = !library; right.inert = !drawer;
    libraryButton.setAttribute('aria-expanded', String(library));
    guideButton.setAttribute('aria-expanded', String(drawer && mode === 'guide'));
    guideMode.setAttribute('aria-pressed', String(mode === 'guide'));
    inspectMode.setAttribute('aria-pressed', String(mode === 'inspect'));
  }
  function openLibrary(focus = false) {
    library = true; if (small.matches) drawer = false;
    paint(); if (focus) $('library-view').focus();
  }
  function openDrawer(next, focus = false) {
    const previouslyGuide = drawer && mode === 'guide';
    mode = next; drawer = true;
    if (small.matches) library = false;
    paint();
    if (next === 'inspect') window.dispatchEvent(new Event('openedit:inspect-open'));
    if (next === 'guide' && !previouslyGuide) window.dispatchEvent(new Event('openedit:guide-open'));
    if (focus) (next === 'guide' ? guideMode : inspectMode).focus();
  }
  function closeLibrary(focus = false) { library = false; paint(); if (focus) libraryButton.focus(); }
  function closeDrawer(focus = false) { drawer = false; paint(); if (focus) guideButton.focus(); }
  libraryButton.addEventListener('click', () => library ? closeLibrary(true) : openLibrary(true));
  guideButton.addEventListener('click', () => drawer && mode === 'guide' ? closeDrawer(true) : openDrawer('guide', true));
  $('close-library').addEventListener('click', () => closeLibrary(true));
  $('close-drawer').addEventListener('click', () => closeDrawer(true));
  guideMode.addEventListener('click', () => openDrawer('guide'));
  inspectMode.addEventListener('click', () => openDrawer('inspect'));
  document.addEventListener('keydown', event => {
    if (event.defaultPrevented || event.key !== 'Escape' || event.target.closest?.('dialog, .modal') ||
        document.querySelector('dialog[open], .modal:not(.hidden)')) return;
    if (drawer && (right.contains(event.target) || small.matches)) { event.preventDefault(); closeDrawer(true); }
    else if (library && (left.contains(event.target) || small.matches)) { event.preventDefault(); closeLibrary(true); }
  });
  window.addEventListener('openedit:inspect-clip', () => {
    // Preserve an open instruction form: selection changes the instruction target.
    if (!drawer || mode !== 'guide') openDrawer('inspect');
  });
  window.addEventListener('openedit:studio-selection', ({detail}) => {
    // Region/mark tools are explicit inspector actions too. Never displace an
    // open guide; users may be selecting the target for an instruction.
    if ((detail?.selectedMarks?.length || detail?.region) && (!drawer || mode !== 'guide')) openDrawer('inspect');
  });
  window.addEventListener('openedit:workspace', ({detail:view}) => {
    if (small.matches) { closeDrawer(); closeLibrary(); }
    else if (view === 'graphics' || view === 'code') { openLibrary(); openDrawer('inspect'); }
    else closeDrawer();
  });
  small.addEventListener('change', () => {
    const focus = document.activeElement, wasLeft = left.contains(focus), wasRight = right.contains(focus);
    library = !small.matches; drawer = !small.matches && document.body.dataset.workspace !== 'review';
    if (drawer) mode = 'inspect'; paint();
    if (wasLeft && !library) libraryButton.focus();
    else if (wasRight && !drawer) guideButton.focus();
  });
  paint(); return {openLibrary};
}
