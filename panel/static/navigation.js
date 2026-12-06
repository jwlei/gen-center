const JUMPS = [...$('jump').querySelectorAll('a')];
// A phone shows one section at a time, the one chosen in the footer. A desktop shows them all, with no footer.
const PAGE_KEY = 'comfyui-auto-gen.page';
// Retain generated inputs themselves so switching does not discard files or unsaved editor text.
const DRAFT_NODES = ['imageBoxes', 'mediaBoxes', 'imageSources', 'shortsOptionsBox', 'videoOptionsBox', 'imageOptionsBox', 'musicOptionsBox',
  'shortsNegativeSlot', 'videoNegativeSlot', 'imageNegativeSlot', 'shotsBody', 'promptEditorPages'];
const EDITOR_VISIBILITY = ['promptEditorText', 'promptEditorPages', 'promptEditorTurn', 'promptEditorSave',
  'promptEditorClear', 'promptEditorEnhance', 'promptEditorReset'];
const UPSCALE_DRAFT_FIELDS = ['viewerUpscaleSize', 'viewerUpscaleDenoise', 'viewerUpscaleStrength', 'filmUpscaleScale', 'filmUpscaleQuality'];
let emptyDraft = null;
function draftFields(form) {
  const indexes = {};
  return [...form.elements].filter(el => el.name && !['button', 'submit', 'reset'].includes(el.type)).map(el => {
    const name = el.id ? `id:${el.id}` : `name:${el.name}`, index = indexes[name] || 0;
    indexes[name] = index + 1;
    return [`${name}:${index}`, el];
  });
}
function captureDraft(clone = false) {
  return {
    pipeline,
    forms: Object.fromEntries(Object.entries(SIDE_FORMS).map(([side, id]) => [side,
      new Map(draftFields($(id)).map(([key, el]) => [key, { value: el.value, checked: el.checked, type: el.type,
        files: el.type === 'file' ? [...el.files] : null }]))])),
    nodes: DRAFT_NODES.map(id => { const box = $(id); return { id,
      children: [...box.childNodes].map(node => clone ? node.cloneNode(true) : node),
      key: box.dataset.key, workflow: box.dataset.workflow, options: box.optionList, hidden: box.hidden }; }),
    runtime: { imagesShown, mediaShown, sourcesShown, sourceSize, paint, videoMegapixels, videoBase, videoMadeAt,
      videoOffMp, videoLatentWas, imageLeastModel, imageDefaulted, imageStep, imageMadeAt, imageOffMp, imageUpscaleWas, imageShown },
    queueEdit, queueUpscaleEdit, shotsRun, shotsDirty, promptField, generatedEdit, promptEditorOriginal, promptEditorEnhanced, promptEditorModel,
    upscaleDraft: queueUpscaleEdit ? { method: upscaleMethod, values: UPSCALE_DRAFT_FIELDS.map(id => [id, $(id).value]) } : null,
    editorText: $('promptEditorText').value,
    areasHint: $('areasHint').textContent,
    editorVisibility: EDITOR_VISIBILITY.map(id => [id, $(id).hidden]),
    editorLabels: ['promptEditorTitle', 'promptEditorCount', 'promptEditorCancel'].map(id => [id, $(id).textContent]),
    openDialogs: ['promptEditor', 'shotsDialog', 'paintDialog'].filter(id => $(id).open),
    presetPicked: { ...presetPicked },
    presetEditors: capturePresetEditors(),
  };
}
// How long a page takes to come in, at each speed of Settings' (page_speed).
const PAGE_TIMES = { slow: '.5s', normal: '.3s', fast: '.16s' };
// A page swiped to comes in as Settings says (page_animation), from the side it was swiped from: dir 1 from the right,
// -1 from the left. One tapped to (dir left out), or the page loading, comes in as it always has (page-in).
function turnPage(from, to, dir) {
  const body = document.body;
  if (!dir || from === to || WIDE.matches) { body.classList.remove('page-turn'); return; }
  const side = dir < 0 ? -1 : 1;
  body.dataset.pageAnim = SETTINGS.page_animation || 'push';
  body.style.setProperty('--page-dir', String(side));
  body.style.setProperty('--page-time', PAGE_TIMES[SETTINGS.page_speed] || PAGE_TIMES.normal);
  // Again from the start, though the last one may still be going.
  body.classList.remove('page-turn');
  void body.offsetWidth;
  body.classList.add('page-turn');
}
function showPage(page, dir) {
  turnPage(document.body.dataset.page, page, dir);
  if (page === 'output' && document.body.dataset.page !== 'output') {
    holdOutput();
  }
  document.body.dataset.page = page;
  if (page === 'output') placeKindsThumb();
  try { sessionStorage.setItem(PAGE_KEY, page); } catch (e) {}
  if (!WIDE.matches) window.scrollTo(0, 0);
  markJump();
}
// Each side's colour, for the menu's dots.
// The sides' colours as the stylesheet has them (:root), for the menus' dots and the running job's colour.
const SIDE_COLOURS = { shorts: 'var(--c-shorts)', video: 'var(--c-video)', image: 'var(--c-image)', music: 'var(--c-music)' };
// Tapped again: Status offers what opens over it (Finished, the log, Quota); Generate, the other sides; Output, a
// shortcut to what it shows, in a word.
const SIDE_PAGES = ['status', 'generate', 'output'];
// Shorts, Music, or Media: the images and films together, in Output's violet. Images or films alone are chosen on Output itself.
const OUTPUT_SHORTCUTS = { shorts: ['Shorts', SIDE_COLOURS.shorts], music: ['Music', SIDE_COLOURS.music], both: ['Media', 'var(--shared)'] };
// The side Generate was on before Shorts, to go back to when Output leaves Shorts.
let madeSide = 'image';
function openSideMenu(link) {
  const menu = $('sideMenu');
  const dot = colour => `<span class="side-dot" style="background:${colour}"></span>`;
  if (link.dataset.page === 'status') {
    // Status, tapped again: what opens over it.
    const finished = $('finishedCount').textContent;
    menu.innerHTML = [['finished', `Finished${finished ? ` (${finished})` : ''}`], ['log', 'Log'], ['quota', 'Quota'], ['chat', 'Chat']].map(([which, name]) =>
      `<button type="button" role="menuitem" data-panel="${which}">${dot('var(--shared)')}${name}</button>`).join('');
  } else if (link.dataset.page === 'output') {
    const here = pipeline === 'shorts' || pipeline === 'music' ? pipeline : outputKind;
    menu.innerHTML = Object.entries(OUTPUT_SHORTCUTS).filter(([kind]) => kind !== here).map(([kind, [name, colour]]) =>
      `<button type="button" role="menuitem" data-output-kind="${kind}">${dot(colour)}${name}</button>`).join('');
  } else {
    menu.innerHTML = Object.keys(SIDE_NAMES).filter(side => side !== pipeline).map(side =>
      `<button type="button" role="menuitem" data-side="${side}">${dot(SIDE_COLOURS[side])}${SIDE_NAMES[side]}</button>`).join('');
  }
  menu.classList.remove('closing');
  menu.hidden = false;
  // Under the button it came from, in the header, at least as wide.
  const bar = $('jump'), within = menu.offsetParent || bar.parentElement || { offsetWidth: window.innerWidth };
  menu.style.minWidth = `${link.offsetWidth}px`;
  menu.style.left = `${Math.max(8, Math.min(bar.offsetLeft + link.offsetLeft, within.offsetWidth - menu.offsetWidth - 8))}px`;
  menu.style.top = `${bar.offsetTop + link.offsetTop + link.offsetHeight + 6}px`;
  menu.style.bottom = '';
  link.setAttribute('aria-expanded', 'true');
}
function closeSideMenu() {
  const menu = $('sideMenu');
  if (menu.hidden || menu.classList.contains('closing')) return;
  JUMPS.forEach(a => a.removeAttribute('aria-expanded'));
  menu.classList.add('closing');
  setTimeout(() => { if (menu.classList.contains('closing')) { menu.hidden = true; menu.classList.remove('closing'); } }, 150);
}
$('jump').addEventListener('click', e => {
  const link = e.target.closest && e.target.closest('a');
  if (!link || WIDE.matches) return;  // A desktop scrolls there instead
  e.preventDefault();
  const page = link.dataset.page;
  if (choosingFor && page !== 'output') {
    backToGenerate(choosingFor.side);
    stopChoosing();
    if (page === 'generate') return;
  }
  if (page === document.body.dataset.page && SIDE_PAGES.includes(page)) {
    if ($('sideMenu').hidden || $('sideMenu').classList.contains('closing')) openSideMenu(link); else closeSideMenu();
    return;
  }
  closeSideMenu();
  showPage(page);
});
$('sideMenu').addEventListener('click', e => {
  const choice = e.target.closest && e.target.closest('[data-side], [data-output-kind], [data-panel]');
  if (!choice) return;
  closeSideMenu();
  if (choice.dataset.panel) { openPanel(choice.dataset.panel); return; }
  const kind = choice.dataset.outputKind;
  if (!kind) setPipeline(choice.dataset.side);
  else if (kind === 'shorts' || kind === 'music') setPipeline(kind);
  else {
    // Out of Shorts or Music: Generate goes back to the side it was on, as they are their own on both pages.
    if (pipeline === 'shorts' || pipeline === 'music') setPipeline(madeSide);
    setOutputKind(kind);
  }
  showPage(document.body.dataset.page);
});
// A tap anywhere else, or Escape, puts it away.
document.addEventListener('click', e => {
  if (!$('sideMenu').hidden && !(e.target.closest && (e.target.closest('#sideMenu') || e.target.closest('#jump')))) closeSideMenu();
});
document.addEventListener('keydown', e => { if (e.key === 'Escape') closeSideMenu(); });
let desktopGenerateActive = false;
function markJump() {
  const line = 16;
  // A desktop lights the last section scrolled past, in the page's order rather than the footer's.
  const top = a => $(a.hash.slice(1)).getBoundingClientRect().top;
  const here = WIDE.matches ? JUMPS.filter(a => top(a) <= line).sort((a, b) => top(a) - top(b)).pop() || JUMPS[0]
    : JUMPS.find(a => a.dataset.page === document.body.dataset.page) || JUMPS[0];
  if (WIDE.matches) {
    const generate = !!here && here.hash === '#optionsCard';
    desktopGenerateActive = generate;
  } else desktopGenerateActive = false;
  // In Generate (its page on a phone, scrolled to it on a desktop): what sits above every page takes the side's colour.
  document.body.classList.toggle('in-generate', WIDE.matches ? desktopGenerateActive : document.body.dataset.page === 'generate');
  JUMPS.forEach(a => a.classList.toggle('active', a === here));
  placeJumpGlider(here);
  syncFooterBar(!WIDE.matches && document.body.dataset.page !== 'generate');
  syncStrips();
}
// On a phone, Generate's footer (Add to queue, and its sections over it) slides up out of the bottom as Generate comes,
// and down into it as Generate goes. Moved, never resized while it moves: what sizes itself to it (Generate's box) has
// it at its size at once, and the page it leaves for keeps its room until it's gone.
let footerLeaving = null;
function syncFooterBar(hide) {
  const bar = $('goBar'), stick = $('stick');
  const still = WIDE.matches || !stick.animate || window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  if (!hide) {
    if (footerLeaving) { footerLeaving.cancel(); footerLeaving = null; }
    const arriving = bar.hidden;
    bar.hidden = false;
    if (arriving && !still) stick.animate([{ transform: 'translateY(100%)', opacity: 0 }, { transform: 'none', opacity: 1 }],
                                          { duration: 240, easing: 'cubic-bezier(.3, .7, .3, 1)' });
    return;
  }
  if (bar.hidden || footerLeaving) return;
  if (still) { bar.hidden = true; return; }
  const leaving = footerLeaving = stick.animate([{ transform: 'none', opacity: 1 }, { transform: 'translateY(100%)', opacity: 0 }],
                                                { duration: 200, easing: 'ease-in' });
  leaving.onfinish = () => {
    if (footerLeaving !== leaving) return;
    footerLeaving = null;
    bar.hidden = true;
    leaving.cancel();
  };
}
// A short line under the button of what's shown, gliding from the one it was under to the next: the footer's pages
// (in that page's colour, the CSS's .jump-glider[data-at]) and the generation sections' bar above it. Placed at once
// the first time, and when the bar changes size.
function placeUnderline(glider, here, bar) {
  if (!here || !here.offsetWidth) { glider.hidden = true; return; }
  const width = Math.min(28, Math.round(here.offsetWidth * .5));
  const place = `${here.offsetLeft},${here.offsetTop},${here.offsetWidth},${here.offsetHeight}`;
  glider.hidden = false;
  glider.dataset.at = here.dataset.page || '';
  if (glider.dataset.place === place) return;
  const first = !glider.dataset.place;
  glider.dataset.place = place;
  glider.classList.toggle('still', first);
  Object.assign(glider.style, { left: `${here.offsetLeft + (here.offsetWidth - width) / 2}px`, top: `${here.offsetTop + here.offsetHeight}px`, width: `${width}px` });
  bar.classList.add('glides');
  if (first) requestAnimationFrame(() => glider.classList.remove('still'));
}
const jumpGlider = $('jumpGlider');
function placeJumpGlider(here) { placeUnderline(jumpGlider, here, $('jump')); }
window.addEventListener('resize', () => {
  jumpGlider.dataset.place = '';
  placeJumpGlider(JUMPS.find(a => a.classList.contains('active')));
});
// A swipe left or right anywhere on a phone's page, the footer too, goes to the next section or the one before, round
// in a loop: Status, Generate, Output, Status... The page itself only scrolls up and down (touch-action), so the
// browser leaves a sideways swipe to it. Not one on what takes a finger sideways itself (a slider, a box being typed
// in, a canvas), nor one that scrolled a row sideways, nor with a dialog open or something being arranged or dragged.
const PAGE_ORDER = ['status', 'generate', 'output'];
// Swiping on or off (Settings): off, the page scrolls sideways as a browser's would, and a swipe does nothing here.
function syncPageSwipe() { document.body.classList.toggle('page-swipe', SETTINGS.page_swipe !== false); }
syncPageSwipe();
const NO_PAGE_SWIPE = 'input[type="range"], textarea, canvas, video, dialog, [data-no-page-swipe], .queue-item.selected, .dragging';
let pageSwipe = null;
// The rows round el that scroll sideways, with where each was: one that moved took the swipe for itself.
function sidewaysScrollers(el) {
  const found = [];
  for (let node = el; node && node !== document.body && node.nodeType === 1; node = node.parentElement) {
    if (node.scrollWidth > node.clientWidth + 1 && /auto|scroll/.test(getComputedStyle(node).overflowX)) found.push([node, node.scrollLeft]);
  }
  return found;
}
function stepPage(by) {
  const at = PAGE_ORDER.indexOf(document.body.dataset.page);
  if (at < 0 || WIDE.matches || choosingFor) return false;
  closeSideMenu();
  showPage(PAGE_ORDER[((at + by) % PAGE_ORDER.length + PAGE_ORDER.length) % PAGE_ORDER.length], by);
  return true;
}
document.addEventListener('touchstart', e => {
  pageSwipe = null;
  const target = e.target;
  if (WIDE.matches || SETTINGS.page_swipe === false || e.touches.length !== 1 || !target.closest || target.closest(NO_PAGE_SWIPE)
      || (target === document.activeElement && /^(INPUT|SELECT)$/.test(target.tagName))
      || document.querySelector('dialog[open]') || gridDrag || finishedSwiping) return;
  pageSwipe = { x: e.touches[0].clientX, y: e.touches[0].clientY, at: performance.now(), scrollers: sidewaysScrollers(target) };
}, { passive: true });
document.addEventListener('touchmove', e => {
  // A pinch is no swipe, nor a picture being dragged (a long press lifted it).
  if (pageSwipe && (e.touches.length !== 1 || gridDrag)) pageSwipe = null;
}, { passive: true });
document.addEventListener('touchend', e => {
  const from = pageSwipe;
  pageSwipe = null;
  if (!from || !e.changedTouches.length) return;
  const dx = e.changedTouches[0].clientX - from.x, dy = e.changedTouches[0].clientY - from.y;
  // Clearly sideways, far enough and quick: a scroll that drifts, or text being selected, stays where it is.
  if (Math.abs(dx) < 70 || Math.abs(dx) < Math.abs(dy) * 2 || performance.now() - from.at > 800) return;
  if (window.getSelection && String(window.getSelection())) return;
  // A row scrolled sideways under the finger: the swipe was its. One already at its end goes on to the page.
  if (from.scrollers.some(([node, left]) => Math.abs(node.scrollLeft - left) > 1)) return;
  stepPage(dx < 0 ? 1 : -1);
}, { passive: true });
document.addEventListener('touchcancel', () => { pageSwipe = null; }, { passive: true });
// The footer's height, once its bars have eased in or out.
$('stick').addEventListener('transitionend', () => document.documentElement.style.setProperty('--head', `${$('stick').offsetHeight}px`));
// Its height as soon as it changes, before the frame is drawn: Generate's box fits under it at once, not after it.
if (window.ResizeObserver) new ResizeObserver(() => document.documentElement.style.setProperty('--head', `${$('stick').offsetHeight}px`)).observe($('stick'));
window.addEventListener('scroll', markJump, { passive: true });

for (const section of document.querySelectorAll('details.section')) section.addEventListener('toggle', markJump);

// The header's height, for what sits just under it (the connection notice): kept as it changes, before it's drawn.
{
  const header = document.querySelector && document.querySelector('.top');
  const keep = () => {
    if (!header || !header.getBoundingClientRect) return;
    // Pinned on a phone it's always at the top; on a wide screen, only as far as it's still in sight.
    const bottom = Math.max(0, Math.round(header.getBoundingClientRect().bottom));
    document.documentElement.style.setProperty('--top-h', `${bottom}px`);
  };
  if (header && window.ResizeObserver) new ResizeObserver(keep).observe(header);
  window.addEventListener('scroll', keep, { passive: true });
  keep();
}
