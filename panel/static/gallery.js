// --- Collections: your own batches, of images and films moved there one at a time (panel/collections.py) ---
let allImageSets = [], collections = [], viewerCollection = null;
// A set by its id, with all its images: those in a collection too.
function findSet(id) { return allImageSets.find(s => s.id === id) || imageSets.find(s => s.id === id); }
// A collection's two albums, in the order things came: its images (each as its set has it) and its films.
function collectionAlbums(id) {
  const collection = collections.find(c => c.id === id), images = [], films = [];
  for (const item of collection ? collection.items : []) {
    if (item.kind === 'image') {
      const set = allImageSets.find(s => s.id === item.set), picture = set && set.images.find(p => p.file === item.file);
      if (picture) images.push({ ...picture, set: set.id });
    } else {
      const film = (lastVideos.video || []).find(v => v.name === item.name);
      if (film) films.push(film);
    }
  }
  return { images, films };
}
// The one before or after this in its collection's album, as a function that opens it; null at either end.
// The one by steps from items[at] in the viewer, round in a loop: on from the last is the first, back from the first
// the last. null when there is no other (one alone, or the one shown not found).
function loopNeighbour(items, at, by) {
  if (at < 0 || items.length < 2) return null;
  return items[((at + by) % items.length + items.length) % items.length];
}
function collectionNeighbour(by) {
  const albums = collectionAlbums(viewerCollection);
  if (viewing.film) {
    const next = loopNeighbour(albums.films, albums.films.findIndex(v => v.name === viewing.name), by);
    return next ? () => openFilm(next.name, 'video') : null;
  }
  const next = loopNeighbour(albums.images, albums.images.findIndex(p => p.set === viewing.id && p.position === viewing.position), by);
  return next ? () => openViewer(next.set, next.position) : null;
}
// Always above the list, off Shorts.
function shownCollections() {
  if (pipeline === 'shorts') return [];
  return collections.filter(c => c.items.length);
}
const imageThumbSrc = p => `/image-runs/${encodeURIComponent(p.set)}/thumbnails/${p.position}?v=${p.version}`;
const filmPosterSrc = v => (v.run ? `/runs/${encodeURIComponent(v.run)}/image` : `/posters/video/${encodeURIComponent(v.name)}`);
// What a collection is shown by: the picture chosen for it if it is still among its items, else its first image,
// else its first film. { image } or { film }.
function collectionCover(c) {
  const albums = collectionAlbums(c.id), chosen = c.cover;
  if (chosen && chosen.kind === 'image') {
    const image = albums.images.find(p => p.set === chosen.set && p.file === chosen.file);
    if (image) return { image };
  } else if (chosen && chosen.kind === 'film') {
    const film = albums.films.find(v => v.name === chosen.name);
    if (film) return { film };
  }
  return albums.images[0] ? { image: albums.images[0] } : albums.films[0] ? { film: albums.films[0] } : {};
}
// A tile: its picture (with how many are in it), and its name small beneath. One item opens itself; more open the grid.
function collectionHtml(c, number = 0) {
  const albums = collectionAlbums(c.id), id = esc(c.id), total = albums.images.length + albums.films.length;
  const { image, film } = collectionCover(c), src = image ? imageThumbSrc(image) : film ? filmPosterSrc(film) : '';
  const only = albums.images[0], onlyFilm = albums.films[0];
  const opens = total > 1 ? `data-grid-collection="${id}" title="${esc(c.name)}: all of them, small"`
    : `data-open-collection="${id}" title="${esc(c.name)}"${only ? ` data-col-set="${esc(only.set)}" data-col-position="${only.position}"` : onlyFilm ? ` data-col-film="${esc(onlyFilm.name)}"` : ''}`;
  return `<div class="collection-tile" data-collection="${id}" data-grid-index="${number}">
    <button type="button" class="tile-cover" ${opens}>${src ? `<img loading="lazy" alt="" src="${esc(src)}">` : ''}${total > 1 ? `<span class="album-count">${total}</span>` : ''}</button>
    <button type="button" class="tile-edit" data-edit-collection="${id}" title="Edit" aria-label="Edit ${esc(c.name)}">${ICONS.prompts}</button>
    <span class="tile-name">${esc(c.name)}</span>
  </div>`;
}
function renderCollections() {
  const shown = shownCollections(), box = $('collections');
  const key = JSON.stringify([pipeline === 'shorts', shown.map(c => [c.id, c.name, c.items, c.cover, collectionAlbums(c.id).images.map(p => p.version)])]);
  if (box.dataset.key === key) return;
  box.dataset.key = key;
  // Its heading, with Statistics (stats.js): what was made with what, and what you kept. A tile is arranged by holding
  // it and dragging (holdToDrag).
  flipList(box, '.collection-tile', el => el.dataset.collection, () => {
    box.innerHTML = `<div class="collections-head"><span>Collections</span><button type="button" class="icon-btn collections-stats" data-open-stats="1" title="Statistics: what you keep, by model, LoRA and settings" aria-label="Statistics">${ICONS.stats}</button></div>`
      + `<div class="collection-tiles">${shown.map(collectionHtml).join('')}</div>`;
  });
  // Shown or hidden as you left them (shown to begin with); the icon only when there are some.
  $('collectionsToggle').hidden = !shown.length;
  showCollections(shown.length > 0 && collectionsOpen(), false);
}
const COLLECTIONS_OPEN_KEY = 'gen-center.collectionsShown';
function collectionsOpen() {
  try { return localStorage.getItem(COLLECTIONS_OPEN_KEY) !== '0'; } catch (e) { return true; }
}
// Shows or hides the box, its height easing as the headings' folds do (foldDetails).
function showCollections(open, animate = true) {
  const box = $('collections');
  $('collectionsToggle').classList.toggle('on', open);
  $('collectionsToggle').setAttribute('aria-expanded', String(open));
  if (box._fold) { box._fold.cancel(); box._fold = null; }
  if (!animate || box.hidden === !open || !box.animate || window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
    box.hidden = !open;
    return;
  }
  box.hidden = false;
  const full = box.getBoundingClientRect().height;
  box.style.overflow = 'hidden';
  const fold = box._fold = box.animate({ height: open ? ['0px', `${full}px`] : [`${full}px`, '0px'], opacity: open ? [0, 1] : [1, 0] },
    { duration: 250, easing: 'ease' });
  fold.onfinish = () => {
    if (box._fold !== fold) return;
    box._fold = null;
    box.style.overflow = '';
    box.hidden = !open;
  };
}
$('collectionsToggle').addEventListener('click', () => {
  const open = $('collections').hidden;
  try { localStorage.setItem(COLLECTIONS_OPEN_KEY, open ? '1' : '0'); } catch (e) {}
  showCollections(open);
});
$('collections').addEventListener('click', e => {
  const target = e.target.closest ? e.target.closest('[data-open-collection], [data-grid-collection], [data-edit-collection], [data-open-stats]') : null;
  if (!target) return;
  const d = target.dataset;
  e.preventDefault();
  // Let go after a hold: that was a drag (or one picked up and put down), not a tap.
  if (gridDragged) return;
  if (d.openStats) openStats();
  else if (d.editCollection) openCollectionEdit(d.editCollection);
  else if (d.openCollection) {
    viewerCollection = d.openCollection;
    if (d.colFilm) openFilm(d.colFilm, 'video'); else openViewer(d.colSet, +d.colPosition);
  } else if (d.gridCollection) {
    openThumbGrid({ collection: d.gridCollection });
  }
});
// The shown collections in this order, taking their places among all (those not shown stay in their own): drawn at
// once, then kept on the server (panel/collections.py), whose order every device follows.
async function placeCollections(shown) {
  const byId = Object.fromEntries(collections.map(c => [c.id, c]));
  const slots = collections.map((c, number) => (shown.includes(c.id) ? number : -1)).filter(number => number >= 0);
  slots.forEach((slot, number) => { collections[slot] = byId[shown[number]]; });
  renderCollections();
  if (await collectionRequest('/api/collections/order', { ids: shown })) poll();
}
const saveCollectionOrder = grid => placeCollections([...grid.children].map(tile => tile.dataset.collection));
// Dragged as the thumbnail grid's are: held still a moment, then moved (two or more to arrange).
holdToDrag($('collections'), '.collection-tile', (e, cell) => shownCollections().length > 1
  && startGridDrag(e, cell, { host: document.body, owner: $('collections'), save: saveCollectionOrder,
    scroller: document.scrollingElement || document.documentElement }));
$('collections').addEventListener('pointermove', moveGridDrag);
$('collections').addEventListener('pointerup', dropGrid);
$('collections').addEventListener('pointercancel', dropGrid);
// --- Editing a collection: its name, the picture it is shown by (one of its own, or the first), or deleting it ---
let collectionEditing = null;
function collectionPickerItems(id) {
  const albums = collectionAlbums(id);
  return [...albums.images.map(p => ({ ref: { kind: 'image', run: p.set, file: p.file }, same: c => c.kind === 'image' && c.set === p.set && c.file === p.file, src: imageThumbSrc(p), label: p.title })),
    ...albums.films.map(v => ({ ref: { kind: 'film', name: v.name }, same: c => c.kind === 'film' && c.name === v.name, src: filmPosterSrc(v), label: v.title || v.name }))];
}
function showCollectionPick() {
  for (const button of $('collectionEditPicker').querySelectorAll('button')) button.classList.toggle('current', button.dataset.pick === String(collectionEditing.pick));
}
function openCollectionEdit(id) {
  const collection = collections.find(c => c.id === id);
  if (!collection) return;
  const items = collectionPickerItems(id), chosen = collection.cover ? items.findIndex(item => item.same(collection.cover)) : -1;
  collectionEditing = { id, items, pick: chosen < 0 ? 'auto' : chosen, was: chosen < 0 ? 'auto' : chosen };
  $('collectionEditName').value = collection.name;
  $('collectionEditPicker').innerHTML = `<button type="button" class="auto" data-pick="auto" title="The first image">Auto</button>`
    + items.map((item, i) => `<button type="button" data-pick="${i}" title="${esc(item.label || '')}" aria-label="${esc(item.label || 'Use as the picture')}"><img loading="lazy" decoding="async" alt="" src="${esc(item.src)}"></button>`).join('');
  showCollectionPick();
  const del = $('collectionEditDelete');
  if (del.classList.contains('armed')) disarm(del);
  $('collectionEdit').showModal();
}
$('collectionEditPicker').addEventListener('click', e => {
  const button = e.target.closest && e.target.closest('[data-pick]');
  if (!button || !collectionEditing) return;
  collectionEditing.pick = button.dataset.pick === 'auto' ? 'auto' : +button.dataset.pick;
  showCollectionPick();
});
$('collectionEditSave').addEventListener('click', async () => {
  const edit = collectionEditing, collection = edit && collections.find(c => c.id === edit.id);
  if (!collection) { $('collectionEdit').close(); return; }
  const name = $('collectionEditName').value.trim(), id = encodeURIComponent(collection.id);
  if (name && name !== collection.name && !await collectionRequest(`/api/collections/${id}/rename`, { name })) return;
  if (edit.pick !== edit.was && !await collectionRequest(`/api/collections/${id}/cover`, { item: edit.pick === 'auto' ? null : edit.items[edit.pick].ref })) return;
  $('collectionEdit').close();
  poll();
});
$('collectionEditDelete').addEventListener('click', async e => {
  const button = e.currentTarget, edit = collectionEditing;
  if (!edit || !secondTap(button)) return;
  // Gone at once, with what is in it: the box closes, the tile fades out and the rest close up. Refused, they come back.
  const collection = collections.find(c => c.id === edit.id), items = collection ? collection.items : [];
  const images = items.filter(item => item.kind === 'image'), films = items.filter(item => item.kind === 'film').map(item => item.name);
  $('collectionEdit').close();
  await localChanges.make({
    fade: $('collections').querySelector(`.collection-tile[data-collection="${cssEscape(edit.id)}"]`),
    apply: data => films.reduce((rest, name) => withoutFilm(rest, 'video', name),
      { ...withoutImageFiles(data, images), collections: (data.collections || []).filter(c => c.id !== edit.id) }),
    landed: data => !(data.collections || []).some(c => c.id === edit.id),
    request: () => postJson(`/api/collections/${encodeURIComponent(edit.id)}/delete`, {}),
    failed: 'Could not delete the collection',
  });
});
$('collectionEditCancel').addEventListener('click', () => $('collectionEdit').close());
// Its statistics: what is in it was made with, against everything.
$('collectionEditStats').addEventListener('click', () => {
  const edit = collectionEditing;
  $('collectionEdit').close();
  if (edit) openStats(edit.id);
});
$('collectionEdit').addEventListener('click', e => { if (e.target === $('collectionEdit')) $('collectionEdit').close(); });
async function collectionRequest(url, payload) {
  try {
    const response = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
    const body = await response.json();
    if (!response.ok || !body.ok) { actionFailed(body.error || 'That could not be done.'); return null; }
    return body;
  } catch (error) {
    actionFailed('Could not reach the panel. Try again.');
    return null;
  }
}
// --- Move: the item open in the preview, to a collection (one already there, or a new one) ---
function viewedItem() {
  if (!viewing) return null;
  if (viewing.film) return viewing.folder === 'video' ? { kind: 'film', name: viewing.name } : null;
  const set = findSet(viewing.id), picture = set && set.images.find(p => p.position === viewing.position);
  return picture ? { kind: 'image', run: set.id, file: picture.file } : null;
}
function openMoveSheet() {
  const item = viewedItem();
  if (!item) return;
  const here = viewerCollection;
  const others = collections.filter(c => c.id !== here);
  $('moveList').innerHTML = `<button type="button" class="move-new-pick" data-move-new="1">${ICONS.plus}New</button>`
    + others.map(c => `<button type="button" data-move-to="${esc(c.id)}">${esc(c.name)}</button>`).join('');
  $('moveNewName').value = '';
  $('moveNewRow').hidden = true;
  $('moveError').hidden = true;
  const box = $('moveSheet');
  box.classList.remove('closing');
  box.showModal();
  placeOverViewerButtons(box);
}
// Closes as Upscale's menu does: a short fade down before it goes.
function closeMoveMenu(then) {
  const box = $('moveSheet');
  if (!box.open || box.classList.contains('closing')) return;
  box.classList.add('closing');
  setTimeout(() => { box.close(); box.classList.remove('closing'); if (then) then(); }, 150);
}
// Moved at once: the menu goes, the preview goes on to the next, and Output and the collections show it where it went.
// Refused, it comes back where it was and the banner at the top says why; the preview stays where you are.
let moveCount = 0;
async function moveViewed(target, button = null) {
  const item = viewedItem();
  if (!item) return;
  if (button) button.classList.add('picked');
  // Where the preview goes once it has moved: the next there, or the one before, or closed if it was the last.
  const next = viewerCollection ? collectionNeighbour(1) || collectionNeighbour(-1) : viewerNeighbour(1) || viewerNeighbour(-1);
  const original = viewing;
  $('moveError').hidden = true;
  // A new one has a stand-in id until the panel has made it, then its own.
  const into = target.to ? { id: target.to, name: (collections.find(c => c.id === target.to) || {}).name }
    : { id: `new-${++moveCount}`, name: target.new };
  const there = isEntry(item);
  const done = localChanges.make({
    apply: data => withMovedToCollection(data, item, into),
    landed: data => (data.collections || []).some(c => (target.to ? c.id === target.to : c.name === target.new) && c.items.some(there)),
    request: async () => {
      const body = await postJson('/api/collections/move', { ...item, ...target });
      if (body.ok && body.collection && body.collection.id) into.id = body.collection.id;
      return body;
    },
    failed: 'Could not move it',
  });
  closeMoveMenu(() => { if (button) button.classList.remove('picked'); });
  // It shrinks away, and the next fades in, as a delete does.
  if (viewing === original) { if (next) transitionViewer(viewerMedia(), 'removed', next, viewerMedia); else closeViewer(); }
  await done;
}
$('moveList').addEventListener('click', e => {
  if (e.target.closest && e.target.closest('[data-move-new]')) {
    // + New: its name, right there in the menu.
    $('moveNewRow').hidden = false;
    $('moveNewName').focus();
    placeOverViewerButtons($('moveSheet'));
    return;
  }
  const pick = e.target.closest && e.target.closest('[data-move-to]');
  if (pick) moveViewed({ to: pick.dataset.moveTo }, pick);
});
$('moveNewGo').addEventListener('click', () => {
  const name = $('moveNewName').value.trim();
  if (!name) { $('moveNewName').focus(); return; }
  moveViewed({ new: name });
});
$('moveNewName').addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); $('moveNewGo').click(); } });
// A tap outside it, on the preview, closes it.
$('moveSheet').addEventListener('click', e => {
  const r = e.currentTarget.getBoundingClientRect();
  if (e.target === e.currentTarget && (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom)) closeMoveMenu();
});
$('moveSheet').addEventListener('cancel', e => { e.preventDefault(); closeMoveMenu(); });
$('viewerMove').innerHTML = ICONS.move;
$('viewerMove').addEventListener('click', openMoveSheet);
// The one before or after this outside a collection (its set's images, or the films), as a function that opens it.
function viewerNeighbour(by) {
  if (viewing.film) {
    const films = visibleFilms(), next = films[films.findIndex(v => v.name === viewing.name) + by];
    return next ? () => openFilm(next.name, viewing.folder) : null;
  }
  const set = imageSets.find(s => s.id === viewing.id), images = set ? set.images : [];
  const next = images[images.findIndex(p => p.position === viewing.position) + by];
  return next ? () => openViewer(viewing.id, next.position) : null;
}
// --- The thumbnail grid: all of a set, or the films, small; a tap opens the preview at that one ---
let thumbGridItems = [];
// what: { set: id } for a set's images, or { films: folder } for the films the preview swipes through.
let thumbGridWhat = null;
// inPlace: drawn again where it is (an order saved), not opened afresh.
function openThumbGrid(what, inPlace = false) {
  thumbGridWhat = what;
  let title = '', sections = null;
  if (what.collection) {
    const collection = collections.find(c => c.id === what.collection);
    if (!collection) return;
    const albums = collectionAlbums(collection.id);
    title = collection.name;
    const images = albums.images.map(p => ({ ref: { kind: 'image', run: p.set, file: p.file }, src: `/image-runs/${encodeURIComponent(p.set)}/thumbnails/${p.position}?v=${p.version}`, label: p.title, upscaled: p.upscaled,
      current: !!viewing && !viewing.film && viewing.id === p.set && viewing.position === p.position,
      open: () => { viewerCollection = collection.id; openViewer(p.set, p.position); } }));
    const films = albums.films.map(v => ({ ref: { kind: 'film', name: v.name }, src: v.run ? `/runs/${encodeURIComponent(v.run)}/image` : `/posters/video/${encodeURIComponent(v.name)}`, label: v.title || v.name,
      upscaled: v.upscaled, current: !!viewing && viewing.film && viewing.name === v.name,
      open: () => { viewerCollection = collection.id; openFilm(v.name, 'video'); } }));
    thumbGridItems = [...images, ...films];
    sections = [['Images', 0, images.length], ['Video', images.length, thumbGridItems.length]].filter(([, from, to]) => to > from);
  } else if (what.set) {
    const set = imageSets.find(s => s.id === what.set);
    if (!set) return;
    title = set.label;
    const id = encodeURIComponent(set.id);
    thumbGridItems = set.images.map(p => ({ ref: p.file, src: `/image-runs/${id}/thumbnails/${p.position}?v=${p.version}`, label: p.title, upscaled: p.upscaled,
      current: !!viewing && !viewing.film && viewing.id === set.id && viewing.position === p.position, open: () => openViewer(set.id, p.position) }));
  } else {
    const folder = what.films;
    title = 'Video';
    thumbGridItems = visibleFilms().map(v => {
      const url = encodeURIComponent(v.name);
      return { src: v.run && folder === 'video' ? `/runs/${encodeURIComponent(v.run)}/image` : `/posters/${folder}/${url}`, label: v.title || v.topic || v.name,
        upscaled: v.upscaled, current: !!viewing && viewing.film && viewing.name === v.name, open: () => openFilm(v.name, folder) };
    });
  }
  $('thumbGridTitle').textContent = `${title} (${thumbGridItems.length})`;
  const thumb = (item, i) => `<button type="button" data-grid-index="${i}" class="${item.current ? 'current' : ''}" title="${esc(item.label || '')}" aria-label="${esc(item.label || 'Open')}">`
    + `<img loading="lazy" decoding="async" alt="" src="${esc(item.src)}">${item.upscaled ? upscaledBadge(item.upscaled) : ''}</button>`;
  // A collection's two albums each under their heading; else one grid.
  $('thumbGridBody').innerHTML = (sections || [[null, 0, thumbGridItems.length]]).map(([heading, from, to]) =>
    `${heading ? `<div class="thumb-grid-section">${heading} (${to - from})</div>` : ''}<div class="thumb-grid">${thumbGridItems.slice(from, to).map((item, k) => thumb(item, from + k)).join('')}</div>`).join('');
  noteGridOpening();
  if (!$('thumbGrid').open) $('thumbGrid').showModal();
  // Drawn again in place (an order saved) it stays where it was; opened afresh, its box is the last grid's, scrolled
  // wherever that one was left: it starts at the top, or, from the preview, at the one open there.
  if (!inPlace) revealGridCurrent();
}
// The one the preview was on: in the middle of the grid, lit and fading out as Output's batch does (glowViewedBatch).
function revealGridCurrent() {
  const body = $('thumbGridBody');
  const current = body.querySelector('[data-grid-index].current');
  if (!current) { body.scrollTop = 0; return; }
  current.scrollIntoView({ block: 'center', behavior: 'auto' });
  current.classList.add('viewed-glow');
  current.addEventListener('animationend', () => current.classList.remove('viewed-glow'), { once: true });
}
// Thumbnails that change place glide there (FLIP), across as well as down.
function glideGrid(grid, move) {
  const cells = [...grid.querySelectorAll('[data-grid-index]')];
  const before = new Map(cells.map(cell => [cell, cell.getBoundingClientRect()]));
  for (const cell of cells) for (const animation of cell.getAnimations ? cell.getAnimations() : []) animation.cancel();
  move();
  if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
  for (const cell of cells) {
    const was = before.get(cell), now = cell.getBoundingClientRect(), dx = was.left - now.left, dy = was.top - now.top;
    if (dx || dy) cell.animate([{ transform: `translate(${dx}px, ${dy}px)` }, { transform: 'none' }], { duration: 200, easing: 'cubic-bezier(.2,.8,.2,1)' });
  }
}
// The order now shown, saved: a set's images by their files, a collection's album by its items.
async function saveGridOrder(grid) {
  const order = [...grid.querySelectorAll('[data-grid-index]')].map(cell => thumbGridItems[+cell.dataset.gridIndex].ref);
  const what = thumbGridWhat;
  const url = what.set ? `/image-runs/${encodeURIComponent(what.set)}/order` : `/api/collections/${encodeURIComponent(what.collection)}/order`;
  const body = await collectionRequest(url, what.set ? { files: order } : { items: order });
  await poll();
  // Drawn again from what was saved (or, refused, as it was), where it was.
  if ($('thumbGrid').open) openThumbGrid(what, true);
  return body;
}
// Dragging one: a copy of it floats under the finger, exactly where it is held; where it will land shows as a gap.
// It takes another's place only once the finger is well inside that one (its middle), so the two never swap back and
// forth as they glide. Held near the top or bottom of the grid, the grid scrolls.
let gridDrag = null, gridDragged = false;
function gridDragTo(x, y) {
  const drag = gridDrag;
  drag.x = x;
  drag.y = y;
  drag.ghost.style.transform = `translate(${x - drag.dx}px, ${y - drag.dy}px)`;
  const under = document.elementFromPoint ? document.elementFromPoint(x, y) : null;
  const target = under && under.closest ? under.closest('[data-grid-index]') : null;
  if (!target || target === drag.cell || target.parentElement !== drag.grid) return;
  const box = target.getBoundingClientRect(), insetX = box.width * 0.25, insetY = box.height * 0.25;
  if (x < box.left + insetX || x > box.right - insetX || y < box.top + insetY || y > box.bottom - insetY) return;
  const cells = [...drag.grid.children];
  glideGrid(drag.grid, () => (cells.indexOf(drag.cell) < cells.indexOf(target) ? target.after(drag.cell) : target.before(drag.cell)));
}
function gridAutoScroll(now) {
  const drag = gridDrag;
  if (!drag) return;
  drag.frame = 0;
  if (!scrollReorderEdge(drag.scroller, drag.y, drag, now)) return;
  gridDragTo(drag.x, drag.y);
  drag.frame = requestAnimationFrame(gridAutoScroll);
}
// Picks one up: a copy floats in host, and the grid it is in (where the pointer is captured, owner) saves the order on
// the drop. A scroller, if it has one, scrolls when the copy is held near its top or bottom.
function startGridDrag(e, cell, { host, owner, save, scroller = null }) {
  const box = cell.getBoundingClientRect();
  const ghost = cell.cloneNode(true);
  ghost.classList.add('grid-ghost');
  Object.assign(ghost.style, { position: 'fixed', left: '0px', top: '0px', width: `${box.width}px`, height: `${box.height}px`,
    transform: `translate(${box.left}px, ${box.top}px)`, pointerEvents: 'none', zIndex: 10 });
  host.appendChild(ghost);
  gridDrag = { cell, grid: cell.parentElement, ghost, pointer: e.pointerId, dx: e.clientX - box.left, dy: e.clientY - box.top, save, scroller,
    x: e.clientX, y: e.clientY, frame: 0, lastFrame: null, edgeSince: null, carry: 0,
    before: [...cell.parentElement.children].map(c => c.dataset.gridIndex).join() };
  cell.classList.add('dragging');
  try { owner.setPointerCapture(e.pointerId); } catch (err) {}
  try { if (navigator.vibrate) navigator.vibrate(12); } catch (err) {}  // Felt as it lifts, on a phone
  return true;
}
// A long press picks one up: held still for HOLD_TO_DRAG_MS it lifts (start), and moving then drags it. A finger that
// moves first is a scroll, and a quick tap a tap. While one is held or dragged the page doesn't scroll under it, and a
// phone's own long-press menu or text selection doesn't come up. start returns whether it lifted.
const HOLD_TO_DRAG_MS = 420, HOLD_SLOP = 8;
let heldToDrag = null;
function cancelHold() {
  if (!heldToDrag) return;
  clearTimeout(heldToDrag.timer);
  heldToDrag.cell.classList.remove('holding');
  heldToDrag = null;
}
// handle: where in the cell the hold must start (a batch in Output, by its thumbnail); the whole cell when not given.
function holdToDrag(box, cellSelector, start, handle = null) {
  box.addEventListener('pointerdown', e => {
    cancelHold();
    if (e.button > 0 || gridDrag || !e.isPrimary) return;
    const cell = e.target.closest && e.target.closest(cellSelector);
    if (!cell || !box.contains(cell) || e.target.closest('input, textarea, select')) return;
    if (handle && !(e.target.closest(handle) && cell.contains(e.target.closest(handle)))) return;
    const held = heldToDrag = { cell, pointer: e.pointerId, x: e.clientX, y: e.clientY, timer: 0 };
    cell.classList.add('holding');
    held.timer = setTimeout(() => {
      if (heldToDrag !== held) return;
      cancelHold();
      // Lifted where the finger was put down, which it hasn't moved from.
      if (start({ clientX: held.x, clientY: held.y, pointerId: held.pointer }, cell)) gridDragged = true;
    }, HOLD_TO_DRAG_MS);
  });
  box.addEventListener('pointermove', e => {
    const held = heldToDrag;
    if (held && held.pointer === e.pointerId && Math.hypot(e.clientX - held.x, e.clientY - held.y) > HOLD_SLOP) cancelHold();
  });
  for (const type of ['pointerup', 'pointercancel']) box.addEventListener(type, e => { if (heldToDrag && heldToDrag.pointer === e.pointerId) cancelHold(); });
  box.addEventListener('contextmenu', e => { if (heldToDrag || gridDrag || gridDragged) e.preventDefault(); });
  box.addEventListener('dragstart', e => e.preventDefault());
}
// Dragging: a finger moving doesn't scroll the page as well (the grid scrolls itself, held near its edges).
document.addEventListener('touchmove', e => { if (gridDrag && e.cancelable) e.preventDefault(); }, { passive: false });
// Anything scrolling (a fling still going) isn't a hold.
document.addEventListener('scroll', () => { if (!gridDrag) cancelHold(); }, { passive: true, capture: true });
// Held still a moment, a picture lifts and is dragged where it goes. Films in Video are in the order they were made:
// only a set's or a collection's own order is kept.
holdToDrag($('thumbGridBody'), '[data-grid-index]', (e, cell) => !!thumbGridWhat && !thumbGridWhat.films && !gridPinch
  && startGridDrag(e, cell, { host: $('thumbGrid'), owner: $('thumbGridBody'), save: saveGridOrder, scroller: $('thumbGridBody') }));
function moveGridDrag(e) {
  if (!gridDrag || e.pointerId !== gridDrag.pointer) return;
  e.preventDefault();
  gridDragTo(e.clientX, e.clientY);
  if (!gridDrag.frame) gridDrag.frame = requestAnimationFrame(gridAutoScroll);
}
$('thumbGridBody').addEventListener('pointermove', moveGridDrag);
async function dropGrid(e) {
  if (!gridDrag || e.pointerId !== gridDrag.pointer) return;
  const { cell, grid, ghost, before, frame, save } = gridDrag;
  gridDrag = null;
  if (frame) cancelAnimationFrame(frame);
  ghost.remove();
  cell.classList.remove('dragging');
  gridDragged = true;
  setTimeout(() => { gridDragged = false; }, 0);
  if ([...grid.children].map(c => c.dataset.gridIndex).join() !== before) await save(grid);
}
$('thumbGridBody').addEventListener('pointerup', dropGrid);
$('thumbGridBody').addEventListener('pointercancel', dropGrid);
// A tap, not a scroll: the finger stayed put, and the grid wasn't moving (a tap that stops a fling only stops it).
let gridTap = null, gridScrolledAt = 0;
$('thumbGridBody').addEventListener('scroll', () => { gridScrolledAt = performance.now(); }, { passive: true });
$('thumbGridBody').addEventListener('pointerdown', e => {
  gridTap = { x: e.clientX, y: e.clientY, at: performance.now(), moving: performance.now() - gridScrolledAt < 120 };
}, true);
// Pinch: two fingers apart, bigger pictures (fewer to a row); together, smaller. On a laptop a trackpad pinch, which
// comes as Ctrl and the wheel. The size is kept (per browser), and what's under the fingers stays under them.
const THUMB_SIZE_KEY = 'gen-center.thumbSize', THUMB_LEAST = 48, THUMB_MOST = 260, THUMB_USUAL = 78;
let thumbSize = (() => { try { return Number(localStorage.getItem(THUMB_SIZE_KEY)) || THUMB_USUAL; } catch (e) { return THUMB_USUAL; } })();
let gridPinch = null, gridPinchedAt = -Infinity;
function setThumbSize(size, aroundY = null) {
  const body = $('thumbGridBody'), next = Math.round(Math.min(THUMB_MOST, Math.max(THUMB_LEAST, size)));
  const before = body.scrollHeight || 0, y = aroundY ?? (body.clientHeight || 0) / 2;
  thumbSize = next;
  const style = $('thumbGrid').style;
  if (style && style.setProperty) style.setProperty('--thumb-size', `${next}px`);
  // The grid grows or shrinks around the fingers: the same picture stays under them.
  if (before && body.scrollHeight) body.scrollTop = (body.scrollTop + y) * (body.scrollHeight / before) - y;
  try { localStorage.setItem(THUMB_SIZE_KEY, String(next)); } catch (e) {}
}
setThumbSize(thumbSize);
const pinchSpan = touches => Math.hypot(touches[0].clientX - touches[1].clientX, touches[0].clientY - touches[1].clientY);
$('thumbGridBody').addEventListener('touchstart', e => {
  if (e.touches.length !== 2 || gridDrag) return;
  cancelHold();
  gridPinch = { span: pinchSpan(e.touches) || 1, size: thumbSize };
  gridTap = null;
}, { passive: true });
// Not passive: two fingers on the grid zoom it, not the page, and don't scroll it.
$('thumbGridBody').addEventListener('touchmove', e => {
  if (!gridPinch || e.touches.length !== 2) return;
  e.preventDefault();
  const box = $('thumbGridBody').getBoundingClientRect();
  setThumbSize(gridPinch.size * pinchSpan(e.touches) / gridPinch.span, (e.touches[0].clientY + e.touches[1].clientY) / 2 - box.top);
  gridPinchedAt = performance.now();
}, { passive: false });
$('thumbGridBody').addEventListener('touchend', e => {
  if (gridPinch && e.touches.length < 2) { gridPinch = null; gridPinchedAt = performance.now(); }
}, { passive: true });
$('thumbGridBody').addEventListener('wheel', e => {
  if (!e.ctrlKey) return;
  e.preventDefault();
  setThumbSize(thumbSize * Math.exp(-e.deltaY * 0.01), e.clientY - $('thumbGridBody').getBoundingClientRect().top);
}, { passive: false });
// Pulled on past its top or bottom: the album or collection before or after this one in Output, as it lists them
// (the collections above, then the sets). A finger dragged on past the edge, or a wheel or trackpad turned on against
// it, until the hint over that edge is full; let go short of that, and nothing changes.
const GRID_PULL = 90, GRID_WHEEL_PULL = 260;
function gridAlbums() {
  if (pipeline === 'shorts') return [];
  return [...shownCollections().map(c => ({ collection: c.id, name: c.name })),
    ...outputItems().filter(item => item.set).map(item => ({ set: item.set.id, name: item.set.label }))];
}
function gridNeighbour(by) {
  const what = thumbGridWhat;
  if (!what || what.films) return null;
  const albums = gridAlbums();
  const at = albums.findIndex(a => what.collection ? a.collection === what.collection : a.set === what.set);
  return at < 0 ? null : albums[at + by] || null;
}
function showGridPull(by, amount) {
  const hint = $('thumbGridPull'), next = by && gridNeighbour(by);
  if (!next) { hint.hidden = true; return; }
  hint.hidden = false;
  hint.classList.toggle('at-top', by < 0);
  hint.classList.toggle('ready', amount >= 1);
  hint.textContent = `${by < 0 ? '↑' : '↓'} ${amount >= 1 ? 'Let go for' : by < 0 ? 'Previous:' : 'Next:'} ${next.name}`;
  hint.style.opacity = String(Math.min(1, 0.25 + amount * 0.75));
}
function stepGrid(by) {
  const next = gridNeighbour(by);
  $('thumbGridPull').hidden = true;
  if (!next) return false;
  openThumbGrid(next.collection ? { collection: next.collection } : { set: next.set });
  // On down, it starts at its top; back up, at its bottom, as if the two were one long grid.
  const body = $('thumbGridBody');
  body.scrollTop = by > 0 ? 0 : body.scrollHeight;
  body.classList.remove('grid-in-down', 'grid-in-up');
  void body.offsetWidth;
  body.classList.add(by > 0 ? 'grid-in-down' : 'grid-in-up');
  return true;
}
const gridAtTop = body => body.scrollTop <= 0;
const gridAtBottom = body => body.scrollTop + body.clientHeight >= body.scrollHeight - 1;
let gridPull = null;
$('thumbGridBody').addEventListener('touchstart', e => {
  const body = $('thumbGridBody');
  gridPull = e.touches.length === 1 && !gridDrag
    ? { y: e.touches[0].clientY, top: gridAtTop(body), bottom: gridAtBottom(body), by: 0, amount: 0 } : null;
}, { passive: true });
$('thumbGridBody').addEventListener('touchmove', e => {
  if (!gridPull || e.touches.length !== 1 || gridPinch || gridDrag) { gridPull = null; showGridPull(0); return; }
  const dy = e.touches[0].clientY - gridPull.y;
  // Only past the edge it started at: a scroll that reaches the top on the way isn't a pull.
  gridPull.by = dy > 0 && gridPull.top ? -1 : dy < 0 && gridPull.bottom ? 1 : 0;
  gridPull.amount = gridPull.by ? Math.abs(dy) / GRID_PULL : 0;
  showGridPull(gridPull.by, gridPull.amount);
}, { passive: true });
$('thumbGridBody').addEventListener('touchend', () => {
  const pull = gridPull;
  gridPull = null;
  if (pull && pull.by && pull.amount >= 1) stepGrid(pull.by); else showGridPull(0);
}, { passive: true });
$('thumbGridBody').addEventListener('touchcancel', () => { gridPull = null; showGridPull(0); }, { passive: true });
// A wheel: a fresh turn (a pause before it) that starts at the edge, so the scroll that reached it, and its trackpad
// glide after, never carries on into the next.
let gridWheel = null, gridWheelAt = 0;
$('thumbGridBody').addEventListener('wheel', e => {
  if (e.ctrlKey || gridDrag) return;
  const body = $('thumbGridBody'), now = performance.now(), fresh = now - gridWheelAt > 250;
  gridWheelAt = now;
  const by = e.deltaY < 0 && gridAtTop(body) ? -1 : e.deltaY > 0 && gridAtBottom(body) ? 1 : 0;
  if (fresh) gridWheel = by ? { by, total: 0 } : null;
  if (!gridWheel || by !== gridWheel.by) { gridWheel = null; showGridPull(0); return; }
  gridWheel.total += Math.abs(e.deltaMode === 1 ? e.deltaY * 16 : e.deltaY);
  const amount = gridWheel.total / GRID_WHEEL_PULL;
  if (amount >= 1) { gridWheel = null; stepGrid(by); return; }
  showGridPull(by, amount);
  clearTimeout(gridWheel.fade);
  gridWheel.fade = setTimeout(() => { if (performance.now() - gridWheelAt >= 400) showGridPull(0); }, 450);
}, { passive: true });
$('thumbGrid').addEventListener('close', () => { gridPull = gridWheel = null; $('thumbGridPull').hidden = true; });
function gridTapped(e) {
  const tap = gridTap;
  gridTap = null;
  // Fingers lifted off a pinch: that was the pinch, not a tap on a picture.
  if (performance.now() - gridPinchedAt < 400) return false;
  if (!tap || e.clientX == null || !e.pointerType) return true;  // A key press, or no pointer seen: as it is
  if (tap.moving || gridScrolledAt > tap.at) return false;
  return Math.hypot(e.clientX - tap.x, e.clientY - tap.y) < 10;
}
$('thumbGridBody').addEventListener('click', e => {
  const pick = e.target.closest && e.target.closest('[data-grid-index]');
  const item = pick && thumbGridItems[+pick.dataset.gridIndex];
  if (!item || gridDragged || !gridTapped(e)) return;
  $('thumbGrid').close();
  item.open();
});
$('thumbGridClose').addEventListener('click', () => $('thumbGrid').close());
// A tap on the dimmed page around it closes it too.
$('thumbGrid').addEventListener('click', e => { if (e.target === $('thumbGrid')) $('thumbGrid').close(); });
$('viewerGrid').innerHTML = ICONS.grid;
$('viewerGrid').addEventListener('click', () => {
  if (!viewing) return;
  openThumbGrid(viewerCollection ? { collection: viewerCollection } : viewing.film ? { films: viewing.folder } : { set: viewing.id });
});
// --- Edit: the Image side with Qwen-Image 2.1's edit workflow, for changing painted parts, expanding, or editing an image ---
const EDIT_WORKFLOW = 'image_Qwen21_edit_turbo.json';
// That one, or else another saved with the same model.
function editWorkflowName() {
  const names = Object.keys(imageWorkflows);
  return names.includes(EDIT_WORKFLOW) ? EDIT_WORKFLOW : names.find(name => imageWorkflows[name].model === 'qwen_image_21_edit') || '';
}
async function openEditor() {
  const epoch = workspaceEpoch;
  reopening('image');
  if (pipeline !== 'image') setPipeline('image');
  await loadImageWorkflows();
  if (epoch !== workspaceEpoch) return;
  // The preset chosen in Settings, as it was saved; else the Qwen-Image 2.1 edit workflow at the image's own size.
  const preset = SETTINGS.edit_preset && (presets.image || []).find(p => p.name === SETTINGS.edit_preset);
  if (preset) {
    applyPreset('image', preset.name);
    syncImageForm();
    saveImageForm();
    backToGenerate();
    return;
  }
  const name = editWorkflowName();
  if (!name) { showFormError(`Save Qwen-Image 2.1's edit workflow in ComfyUI as ${EDIT_WORKFLOW.replace('.json', '')} to edit images here.`); }
  else $('imageWorkflow').value = name;
  // Starts at the image's own shape and size, held to what the edit model makes.
  $('imageAspect').value = 'image';
  $('imageMegapixels').value = 'image';
  syncImageForm();
  saveImageForm();
  reopened('image');
  backToGenerate();
}
// A video from this image: Video with the preset chosen in Settings (else its own workflow), the image as image 1.
async function videoFromImage(id, position) {
  const epoch = workspaceEpoch;
  reopening('video');
  if (pipeline !== 'video') setPipeline('video');
  const preset = SETTINGS.edit_video_preset && (presets.video || []).find(p => p.name === SETTINGS.edit_video_preset);
  if (preset) applyPreset('video', preset.name);
  imageBoxes().forEach(box => clearImage(box));
  imagesShown = 1;
  syncVideoForm();
  const box = imageBoxes()[0];
  if (box) await useOutput(box, id, position, 'video');
  if (epoch !== workspaceEpoch) return;
  syncVideoForm();
  saveVideoForm();
  reopened('video');
  // Video's Generate: without saying so, it would go to Image's.
  backToGenerate('video');
}
// This image in Generate as image 1, with the edit workflow chosen.
async function editInGenerate(id, position) {
  const epoch = workspaceEpoch;
  await openEditor();
  if (epoch !== workspaceEpoch) return;
  sourceBoxes().forEach((box, i) => clearSource(box, i === 0));
  sourcesShown = 1;
  syncImageForm();
  const box = sourceBoxes()[0];
  if (box) await useOutput(box, id, position);
}
$('viewerPrompts').addEventListener('click', async () => {
  if (!viewing) return;
  const epoch = workspaceEpoch;
  const id = viewing.film ? viewing.run : viewing.id;
  if (!id) return;
  let data;
  try { data = await (await fetch(runUrl(id))).json(); } catch (e) { data = { error: 'Could not reach the panel. Try again.' }; }
  if (epoch !== workspaceEpoch) return;
  if (!data.ok) { alert(data.error || 'Could not open its prompt.'); return; }
  // An image: its own prompt. A film: each shot's, in order.
  const shot = viewing.film ? null : data.shots[viewing.position - 1];
  const detailed = shot ? shot.enhanced_prompt || shot.prompt
    : data.shots.map((s, i) => `${i + 1}. ${s.title}\n${s.comfy_prompt || s.enhanced_prompt || s.prompt}`).join('\n\n');
  // Made from your exact prompt: that is what it was made from, so it opens on yours, the detailed one a tap away.
  openPromptDetail(detailed, data.brief, data.direct ? 'yours' : 'detailed');
});
$('viewerClips').addEventListener('click', () => {
  if (!viewing || !viewing.film || !viewing.run) return;
  $('viewerVideo').pause();
  openShots(viewing.run);
});
$('viewerUse').addEventListener('click', () => {
  if (!viewing || !choosingFor) return;
  if (viewing.film) {
    if (choosingFor.kind !== 'media') return;
    const { name, folder: from } = viewing;
    closeViewer();
    chooseFilm(name, from);
    return;
  }
  if (choosingFor.kind === 'media') return;
  const { id, position } = viewing;
  closeViewer();
  chooseThis(id, position);
});
// A film for a reference box: the file itself, as if chosen from the disk.
async function chooseFilm(name, from = 'video') {
  const epoch = workspaceEpoch;
  const choice = choosingFor;
  if (!choice) return;
  backToGenerate(choice.side);
  stopChoosing();
  const input = choice.box.querySelector('input[type="file"]');
  try {
    const file = await runFile(`/videos/${from}/${encodeURIComponent(name)}`, name);
    if (epoch !== workspaceEpoch) return;
    if (!mediaBoxes().includes(choice.box) || choice.box.hidden || input.disabled) {
      showFormError('The reference box changed before the film was loaded. Choose it again.');
      return;
    }
    putFile(input, new File([file], name, { type: file.type && file.type !== 'application/octet-stream' ? file.type : 'video/mp4' }));
    showMedia(choice.box);
    syncMediaInput();
  } catch (e) {
    if (epoch !== workspaceEpoch) return;
    showFormError(e.message || 'Could not load that film.');
  }
}
$('viewerEdit').addEventListener('click', () => {
  if (!viewing || viewing.film) return;
  const box = $('editMenu');
  box.classList.remove('closing');
  box.showModal();
  placeOverViewerButtons(box);
});
function closeEditMenu(then) {
  const box = $('editMenu');
  if (!box.open || box.classList.contains('closing')) return;
  box.classList.add('closing');
  setTimeout(() => { box.close(); box.classList.remove('closing'); if (then) then(); }, 150);
}
$('editMenu').addEventListener('click', e => {
  const pick = e.target.closest && e.target.closest('[data-edit-to]');
  if (!pick) {
    const r = e.currentTarget.getBoundingClientRect();
    if (e.target === e.currentTarget && (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom)) closeEditMenu();
    return;
  }
  if (!viewing || viewing.film) return;
  const { id, position } = viewing, to = pick.dataset.editTo;
  closeEditMenu(() => {
    closeViewer();
    if (to === 'video') videoFromImage(id, position); else editInGenerate(id, position);
  });
});
$('editMenu').addEventListener('cancel', e => { e.preventDefault(); closeEditMenu(); });
// Every option as a set had it: what it chose, else the workflow's own default.
function applyOptions(box, options, chosen) {
  if (box === $('imageOptionsBox')) {
    if (chosen.image_upscale) $('imageUpscale').value = chosen.image_upscale;
    setImageUpscaleDenoise(chosen.image_upscale_denoise || 0);
    if (chosen.image_upscale_mp) $('imageUpscaleMp').value = chosen.image_upscale_mp;
    // As made: Supersample, and its size (a restore at its own size, as the queue once said it, is Same size).
    $('imageUpscaleSupersample').checked = chosen.image_upscale_output === 'supersample';
    const times = Math.round(+chosen.image_upscale_scale || 0);
    if (chosen.image_upscale_output === 'native' || chosen.image_upscale_output === 'supersample') $('imageUpscaleFactor').value = '1';
    else if (times >= 1 && times <= 4) $('imageUpscaleFactor').value = String(times);
    $('imageUpscaleModel').value = chosen.image_upscale_model || 'standard';
    showImageUpscale();
    syncImageSize();
  }
  if (box === $('videoOptionsBox')) {
    if (chosen.latent_upscale) $('videoLatentUpscale').value = chosen.latent_upscale;
    if (chosen.latent_upscale_mp) $('videoLatentMp').value = chosen.latent_upscale_mp;
    if (chosen.latent_upscale_denoise) $('videoLatentDenoise').value = chosen.latent_upscale_denoise;
    if (chosen.latent_upscale_steps) $('videoLatentSteps').value = chosen.latent_upscale_steps;
    if (chosen.latent_upscale_sampler) $('videoLatentSampler').value = chosen.latent_upscale_sampler;
    if (chosen.latent_upscale_chunking) $('videoLatentChunking').checked = chosen.latent_upscale_chunking === '1';
    showVideoLatent();
  }
  // What the run chose that this form can't show now, said rather than swapped for another without a word.
  box.unavailable = [];
  for (const option of options.filter(o => !o.role)) {
    const value = chosen[option.id] ?? option.default;
    // The image side's Mode and its Denoise sit at the top of Setup, not in the box.
    const field = name => optionField(box, `[name="${name}"]:not([type="hidden"])`)
      || (box === $('imageOptionsBox') ? $('formImage').querySelector(`#imageWorkflowModeBox [name="${name}"]`) : null);
    if (option.kind === 'lora_stack') box.querySelector('[name=opt_additional_loras]').value = value;
    else if (option.kind === 'switch') { const el = field(`opt_${option.id}`); if (el) el.checked = value === '1'; }
    else if (option.kind === 'strength') {
      const on = field(`opt_${option.id}_on`), strength = field(`opt_${option.id}_strength`);
      if (on) on.checked = value !== '0';
      if (strength && value !== '0') strength.value = value;
    } else {
      const el = field(`opt_${option.id}`);
      if (el && el.options && ![...el.options].some(o => o.value === String(value))) {
        const name = String(value).replace(/\.safetensors$/, '');
        const used = (chosen[option.parent] ?? (options.find(o => o.id === option.parent) || {}).default) === '1';
        if (option.id === 'lora_name' && used) box.unavailable.push(`This set used the LoRA ${name}, which isn't installed now.`);
      } else if (el) el.value = value;
    }
  }
  renderLoraStack(box);
  if (box.dataset.workflow) rememberOptions(box);
}
// Each image as a file of its own: no zip to open afterwards.
function downloadImages(id, positions) {
  positions.forEach((position, i) => setTimeout(() => {
    const link = document.createElement('a');
    link.href = `/image-runs/${encodeURIComponent(id)}/files/${position}?download=1`;
    link.download = '';
    document.body.appendChild(link);
    link.click();
    link.remove();
  }, i * 400));  // One at a time, or a browser drops all but the first
}
// --- The image viewer: one picture over a dimmed page, with Download, Delete and Close ---
let viewing = null;
const UPSCALE_MOST_SIDE = 3584, TILED_MOST_SIDE = 4096;  // As pipelines/image/upscale.py MOST_SIDE
// As the server's (panel/image.py upscale_problem): SeedVR2 takes the whole image at once.
function upscaleProblem(method, width, height) {
  if (method === 'seedvr2' && Math.min(width, height) > UPSCALE_MOST_SIDE)
    return `Too big for this one: ${Math.min(width, height)}px on its shorter side, past ${UPSCALE_MOST_SIDE}px.`;
  if (method !== 'seedvr2' && Math.max(width, height) > TILED_MOST_SIDE)
    return `Too big: ${Math.max(width, height)}px on its longer side, past ${TILED_MOST_SIDE}px.`;
  return '';
}
// The order pills are always in: core/pills.py KINDS.
const PILL_ORDER = ['workflow', 'mode', 'test', 'llm', 'writer', 'variety', 'openh3', 'lora', 'model', 'encoder', 'vae', 'upscale', 'clips', 'sampling', 'cfg'];
function pillPlace(kind) { const at = PILL_ORDER.indexOf(kind); return at < 0 ? PILL_ORDER.length : at; }
// A picture in the viewer: its own upscale, not the set's, and in a LoRA comparison its own LoRA, not all those the
// set tests; its other pills are the set's.
function pictureMetadata(set, picture) {
  // Its own LLM pill: in an LLM comparison the model that wrote it, else LLM or Exact, as the set's say (core/pills.py).
  const compared = (set.pills || []).some(p => p.kind === 'llm' && p.text === 'All LLMs');
  if (picture.prompt_llm && !compared && picture.prompt_llm !== 'Exact') picture = { ...picture, prompt_llm: 'LLM' };
  const ownWriter = Object.prototype.hasOwnProperty.call(picture, 'prompt_llm');
  const ownLora = Object.prototype.hasOwnProperty.call(picture, 'lora');
  // In a workflow comparison, the one it ran through, still marked as a comparison's, and the model it ran.
  const pills = set.pills && [...set.pills.map(p => p.kind === 'workflow' && picture.workflow ? { ...p, text: picture.workflow } : p)
    .filter(p => p.kind !== 'upscale' && (!ownWriter || p.kind !== 'llm') && (!ownLora || p.kind !== 'lora') && (!picture.model || p.kind !== 'model')),
    ...(picture.model ? [{ text: `Model: ${picture.model}`, kind: 'model', diff: true }] : []),
    ...(ownWriter && picture.prompt_llm ? [{ text: picture.prompt_llm, kind: 'llm',
      diff: set.pills.some(p => p.kind === 'llm' && p.text === picture.prompt_llm && p.diff) }] : []),
    ...(ownLora && picture.lora ? [{ text: `LoRA: ${picture.lora}`, kind: 'lora', diff: true }] : []),
    ...(picture.upscaled ? [{ text: `Upscaled: ${picture.upscaled}`, kind: 'upscale', diff: false }] : [])];
  // Each where it always is, as the set's are (core/pills.py KINDS).
  if (pills) pills.sort((a, b) => pillPlace(a.kind) - pillPlace(b.kind));
  viewerMetadata({ ...set, upscaled: picture.upscaled || null, pills }, 'image');
}
// Delete in the viewer, grey while the picture's batch is still in the queue or being made: deleting from it then would
// race the run still writing into it. A film is always done.
function showViewerDelete(set) {
  const button = $('viewerDelete'), busy = !!set && !!(set.queued || set.generating);
  if (busy) disarm(button);
  button.disabled = busy;
  button.title = busy ? 'Still in the queue: it can be deleted once its batch is done' : 'Delete';
}
function viewerMetadata(item, side = 'video') {
  // Its pills, all of them, when it has them; else the lines it had before pills.
  const pills = item.pills && item.pills.length ? item.pills : null;
  const lines = pills ? [] : [connectionDescription(item), ...(item.loras || []).map(lora => `LoRA: ${lora}`), h3Description(item), item.upscaled && `Upscaled: ${item.upscaled}`].filter(Boolean);
  const button = $('viewerMeta'), details = $('viewerMetaDetails');
  const has = !!pills || lines.length > 0;
  button.textContent = [item.model, item.llm].filter(Boolean).join(' · ') || (has ? 'Details' : '');
  button.hidden = !button.textContent;
  button.disabled = !has;
  if (pills) {
    // The pills themselves, in place of the line that opened them: one line, the rest a tap away.
    button.hidden = true;
    details.hidden = false;
    const html = `<div class="pills ${side}" data-lines="1" role="button" tabindex="0">${pillsHtml(pills)}</div>`;
    // Each poll asks again: the same pills stay as they are, opened or not.
    if (details.dataset.pills === html) return;
    details.dataset.pills = html;
    details.innerHTML = html;
    requestAnimationFrame(() => markPillOverflow(details));
    // The setup menu open (swiped on to this one with it up): it shows this one's pills now.
    if ($('pillsMenu').open && !$('pillsMenu').classList.contains('closing')) openPillsMenu(details.firstElementChild);
    return;
  }
  // Nothing to show for this one: the menu goes.
  if ($('pillsMenu').open) closePillsMenu();
  details.dataset.pills = '';
  details.textContent = lines.join('\n');
  if (!has) details.hidden = true;
  button.setAttribute('aria-expanded', String(!details.hidden));
}
$('viewerMeta').addEventListener('click', () => {
  if ($('viewerMeta').disabled) return;
  $('viewerMetaDetails').hidden = !$('viewerMetaDetails').hidden;
  $('viewerMeta').setAttribute('aria-expanded', String(!$('viewerMetaDetails').hidden));
});
// Choosing for a box: Use shows for what it takes (an image, or a film for a reference box), before Close.
function showChoosing(video) {
  const choosing = !!choosingFor && (choosingFor.kind === 'media' ? video : !video);
  $('viewerUse').hidden = !choosing;
  const row = $('viewerClose').parentElement;
  if (row) row.classList.toggle('choosing', choosing);
}
function showViewerMedia(video) {
  $('viewerClips').hidden = true;
  showChoosing(video);
  $('viewerTools').hidden = false;
  for (const id of ['viewerVariations', 'viewerEdit', 'viewerPrompts', 'viewerUpscale']) $(id).hidden = false;
  $('viewerImage').hidden = video;
  $('viewerVideo').hidden = !video;
  if (video) $('viewerUpscaled').hidden = true;
  if (!video) { $('viewerVideo').pause(); $('viewerVideo').removeAttribute('src'); }
}
let viewerTransition = null;
function clearViewerTransition() {
  if (!viewerTransition) return;
  const { media, ghost, ready, failed, event, timer } = viewerTransition;
  if (media) {
    media.removeEventListener(event, ready);
    media.removeEventListener('error', failed);
  }
  clearTimeout(timer);
  ghost.remove();
  viewerTransition = null;
}
// media: what shows now, left as a picture of itself that slides away. target: what shows next, whose loading lets it
// go: the same element, or the other one when a swipe goes between a film and a set (it never loads in the old one,
// so waiting on that left the screen black); or a function that says which, once it is open. direction 'removed'
// (deleted, or moved to a collection): it shrinks away as the next fades in, as a deleted batch does in Output.
function transitionViewer(media, direction, open, target = media) {
  clearViewerTransition();
  const reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  if (reduced ||
      (media === $('viewerVideo') ? !(media.readyState >= 2 && media.videoWidth && media.videoHeight) : !media.complete || !media.naturalWidth)) {
    open();
    return;
  }
  const box = media.getBoundingClientRect();
  let ghost;
  if (media === $('viewerVideo')) {
    ghost = document.createElement('canvas');
    ghost.width = media.videoWidth;
    ghost.height = media.videoHeight;
    ghost.getContext('2d').drawImage(media, 0, 0);
  } else {
    ghost = media.cloneNode();
    ghost.removeAttribute('id');
    ghost.removeAttribute('alt');
  }
  ghost.className = 'viewer-out';
  Object.assign(ghost.style, { left: `${box.left}px`, top: `${box.top}px`, width: `${box.width}px`, height: `${box.height}px`, transform: 'none' });
  ghost.setAttribute('aria-hidden', 'true');
  $('imageViewer').appendChild(ghost);
  const failed = () => clearViewerTransition();
  const transition = viewerTransition = { media: null, ghost, ready: null, failed, event: null, timer: setTimeout(clearViewerTransition, 10000) };
  open();
  if (viewerTransition !== transition) return;  // Opening it ended this (the viewer closed)
  // Listened for once it is open: its picture loads after this, never before.
  const goal = typeof target === 'function' ? target() : target;
  const event = goal === $('viewerVideo') ? 'loadeddata' : 'load';
  const ready = () => {
    clearTimeout(transition.timer);
    ghost.addEventListener('animationend', clearViewerTransition, { once: true });
    ghost.classList.add(direction);
    if (direction === 'removed' && goal.animate) {
      goal.animate([{ opacity: 0, transform: 'scale(.94)' }, { opacity: 1, transform: 'none' }],
        { duration: 300, delay: 90, easing: 'cubic-bezier(.2,.8,.2,1)', fill: 'backwards' });
    }
    transition.timer = setTimeout(clearViewerTransition, 500);
  };
  Object.assign(transition, { media: goal, ready, event });
  goal.addEventListener(event, ready, { once: true });
  goal.addEventListener('error', failed, { once: true });
}
// What shows in the viewer now: its film, or its picture.
const viewerMedia = () => $(viewing && viewing.film ? 'viewerVideo' : 'viewerImage');
// A film in the viewer, playing; a swipe goes to the one beside it in Output.
function openFilm(name, filmFolder = folder) {
  const films = viewerCollection ? collectionAlbums(viewerCollection).films : visibleFilms(), at = films.findIndex(v => v.name === name);
  if (at < 0) return;
  const film = films[at], url = `/videos/${filmFolder}/${encodeURIComponent(name)}`;
  viewing = { film: true, name, run: film.run || null, folder: filmFolder, latent: !!film.latent };
  document.body.dataset.viewing = filmFolder === 'video' ? 'video' : 'shorts';
  showViewerMedia(true);
  // A film has Upscale (Video's only) and Prompts (its run's, if still saved), not the image editing.
  const canUpscale = filmFolder === 'video', canPrompt = !!film.run;
  // Its settings back in Generate, from the same place as an image's "More like this".
  $('viewerEdit').hidden = true;
  $('viewerVariations').hidden = !canPrompt || filmFolder !== 'video';
  $('viewerVariations').title = 'Open the settings it was made with in Generate';
  $('viewerVariations').setAttribute('aria-label', 'Open its settings');
  $('viewerUpscale').hidden = !canUpscale;
  $('viewerUpscale').classList.remove('dim');
  $('viewerPrompts').hidden = !canPrompt;
  $('viewerClips').hidden = filmFolder !== 'video' || !canPrompt;
  $('viewerRes').textContent = sizeText(film.resolution);
  $('viewerCount').textContent = films.length > 1 ? `${at + 1} of ${films.length}` : '';
  viewerMetadata(film);
  showViewerDelete(null);
  $('viewerVideo').src = url;
  setViewerTitle(film.title || film.topic || film.name);
  $('viewerDownload').href = `/download/${filmFolder}/${encodeURIComponent(name)}`;
  noteViewerOpening();
  if (!$('imageViewer').open) $('imageViewer').showModal();
  $('viewerVideo').play().catch(() => {});  // A browser may want a tap first
  // Its run, for Prompts and its settings: asked for now, so either opens at once.
  if (film.run) prefetch(runUrl(film.run));
}
function downloadFile(url) {
  const link = document.createElement('a');
  link.href = url;
  link.download = '';
  document.body.appendChild(link);
  link.click();
  link.remove();
}
function openViewer(id, position) {
  const set = findSet(id), picture = set && set.images.find(p => p.position === position);
  if (!picture) return;
  viewing = { id, position, file: picture.file };
  document.body.dataset.viewing = 'image';
  showViewerMedia(false);
  $('viewerVariations').title = 'Make it again: the exact prompt and settings it was made with, in Generate (its seed too, if that was fixed)';
  $('viewerVariations').setAttribute('aria-label', 'Make it again');
  resetZoom();
  // In a collection: where it is in the collection's images, not in the set it was made in.
  const album = viewerCollection ? collectionAlbums(viewerCollection).images : set.images.filter(p => !p.collection);
  const place = album.findIndex(p => (p.set || set.id) === id && p.position === position);
  const base = `/image-runs/${encodeURIComponent(id)}`, version = `?v=${picture.version}`;
  const url = `${base}/files/${position}${version}`;
  // The small picture the set already shows comes at once; the screen-sized one replaces it once it has arrived and
  // been decoded; the full file only once zoomed in past that (wantFullImage). The full file can be tens of MB, and
  // decoding a 17-megapixel one in one go made a phone lag.
  const img = $('viewerImage');
  img.dataset.full = url;
  img.dataset.size = picture.resolution || '';
  img.src = `${base}/thumbnails/${position}${version}`;
  showDecoded(img, `${base}/previews/${position}${version}`, () => prefetchPreviews(album, place, id));
  $('viewerImage').alt = picture.title;
  setViewerTitle(picture.title);
  $('viewerCount').textContent = album.length > 1 && place >= 0 ? `${place + 1} of ${album.length}` : '';
  // This picture's own upscale, not another of the set's.
  pictureMetadata(set, picture);
  showViewerDelete(set);
  $('viewerUpscaled').hidden = !picture.upscaled;
  if (picture.upscaled) {
    $('viewerUpscaled').innerHTML = ICONS.upscale;
    $('viewerUpscaled').setAttribute('aria-label', `Upscaled: ${picture.upscaled}`);
  }
  $('viewerDownload').href = `${url}&download=1`;
  $('viewerRes').textContent = sizeText(picture.resolution);
  noteViewerOpening();
  if (!$('imageViewer').open) $('imageViewer').showModal();
  // Its set, for Prompts, More like this and its settings: asked for now, so each opens at once.
  prefetch(runUrl(id));
}
// What the viewer shows next (url), swapped in only once it is decoded: decoding a big picture while it is drawn
// held the page still. then: once it shows.
function showDecoded(img, url, then = null) {
  img.dataset.want = url;
  const next = new Image();
  next.decoding = 'async';
  const show = () => {
    if (img.dataset.want !== url) return;  // Moved on to another in the meantime
    img.src = url;
    if (then) then();
  };
  next.onload = () => { if (!next.decode) show(); };
  next.src = url;
  // A browser that can't decode it ahead still shows it.
  if (next.decode) next.decode().then(show, show);
}
// The pictures either side of this one in its album, at screen size, fetched once it shows: a swipe then opens at once.
function prefetchPreviews(album, place, id) {
  if (place < 0 || album.length < 2) return;
  for (const by of [1, -1]) {
    const p = album[(place + by + album.length) % album.length];
    if (p && p.version) new Image().src = `/image-runs/${encodeURIComponent(p.set || id)}/previews/${p.position}?v=${p.version}`;
  }
}
// The picture's own size, not that of the copy shown: as Output's catalogue has it, or the full file's once it shows.
function viewedImageSize() {
  const img = $('viewerImage'), saved = /^(\d+)\s*[x×]\s*(\d+)$/i.exec(img.dataset.size || '');
  if (saved) return [+saved[1], +saved[2]];
  return img.dataset.full && String(img.src).endsWith(img.dataset.full) && img.naturalWidth ? [img.naturalWidth, img.naturalHeight] : null;
}
// The longer side the screen-sized copy has at most (pipelines/image/media.py PREVIEW_EDGE).
const PREVIEW_EDGE = 2560;
// Zoomed in past what the screen-sized copy has for the screen's pixels, the full file takes its place, decoded first.
function wantFullImage() {
  const img = $('viewerImage'), full = img.dataset.full;
  if (!viewing || viewing.film || !full || img.dataset.want === full) return;
  const size = viewedImageSize();
  if (size && Math.max(...size) <= PREVIEW_EDGE) return;  // The copy is the whole picture already
  const boxW = img.offsetWidth, boxH = img.offsetHeight, ratio = size ? size[0] / size[1] : boxW / (boxH || 1);
  const shownW = Math.min(boxW, boxH * ratio), copyW = size ? size[0] * PREVIEW_EDGE / Math.max(...size) : 0;
  const needed = shownW * zoom.scale * (window.devicePixelRatio || 1);
  if (size ? needed > copyW * 1.05 : zoom.scale > 1.5) showDecoded(img, full);
}
// The viewer's size, one way whichever told it (the saved "880x1920", or the picture once loaded): "880 × 1920".
function sizeText(size) { return String(size || '').replace(/^(\d+)\s*[x×]\s*(\d+)$/i, '$1 × $2'); }
$('viewerImage').addEventListener('load', () => {
  const img = $('viewerImage');
  if (String(img.src).includes('/thumbnails/')) return;  // The small picture, while the screen-sized one comes
  // The picture's own size, not the screen-sized copy's.
  const size = viewing && !viewing.film ? viewedImageSize() : null;
  $('viewerRes').textContent = size ? sizeText(`${size[0]}x${size[1]}`) : '';
  // Past 3584 px on its shorter side, SeedVR2 can't take it: greyed, but the other ways still can.
  $('viewerUpscale').classList.toggle('dim', !!size && Math.min(...size) > UPSCALE_MOST_SIDE);
});
// The image before or after this one in its set: a swipe, or the arrow keys. Round in a loop: from the last on to
// the first, and from the first back to the last.
function stepViewer(by) {
  if (!viewing) return false;
  if (viewerCollection) {
    const next = collectionNeighbour(by);
    if (!next) return false;
    disarm($('viewerDelete'));
    transitionViewer($(viewing.film ? 'viewerVideo' : 'viewerImage'), by > 0 ? 'to-right' : 'to-left', next);
    return true;
  }
  if (viewing.film) {
    const films = visibleFilms(), next = loopNeighbour(films, films.findIndex(v => v.name === viewing.name), by);
    if (!next) return false;
    disarm($('viewerDelete'));
    transitionViewer($('viewerVideo'), by > 0 ? 'to-right' : 'to-left', () => openFilm(next.name, viewing.folder));
    return true;
  }
  const set = imageSets.find(s => s.id === viewing.id);
  const images = set ? set.images : [];
  const next = loopNeighbour(images, images.findIndex(p => p.position === viewing.position), by);
  if (!next) return false;
  disarm($('viewerDelete'));
  transitionViewer($('viewerImage'), by > 0 ? 'to-right' : 'to-left', () => openViewer(viewing.id, next.position));
  return true;
}
let swipeFrom = null;
// --- Zooming into an image: the page itself doesn't zoom, so the footer stays put; the picture does ---
// Pinch around your fingers, double-tap for 2.5x where you tapped, and drag about while zoomed. A swipe turns
// to the next image only at its own size.
const MOST_ZOOM = 5, TAP_ZOOM = 2.5;
const zoom = { scale: 1, x: 0, y: 0 };
let pinch = null, drag = null, lastTap = null;
// Zoomed in, the picture still fills its frame: an edge stops at the frame's edge rather than going off the page.
// The frame's black bars (object-fit: contain) don't count; a side still narrower than the frame stays centred.
function clampZoom(image) {
  const boxW = image.offsetWidth, boxH = image.offsetHeight;
  if (!boxW || !boxH) return;
  const ratio = image.naturalWidth && image.naturalHeight ? image.naturalWidth / image.naturalHeight : boxW / boxH;
  const shownW = Math.min(boxW, boxH * ratio), shownH = Math.min(boxH, boxW / ratio);
  const roomX = Math.max(0, (shownW * zoom.scale - boxW) / 2), roomY = Math.max(0, (shownH * zoom.scale - boxH) / 2);
  zoom.x = Math.min(roomX, Math.max(-roomX, zoom.x));
  zoom.y = Math.min(roomY, Math.max(-roomY, zoom.y));
}
function applyZoom(ease = false) {
  const image = $('viewerImage');
  if (zoom.scale > 1) clampZoom(image);
  image.classList.toggle('easing', ease);
  image.style.transform = zoom.scale > 1 ? `translate(${zoom.x}px, ${zoom.y}px) scale(${zoom.scale})` : '';
  // Not while fingers are on it: swapping in a 17-megapixel picture mid-pinch stalled it (gestureEnded does it then).
  if (zoom.scale > 1 && !pinch && !drag) wantFullImage();
}
// While a finger moves it: the picture once per frame, however many touches come in that frame.
let zoomFrame = null;
function applyZoomSoon() {
  if (zoomFrame !== null) return;
  zoomFrame = requestAnimationFrame(() => { zoomFrame = null; applyZoom(); });
}
// A finger on it: the picture gets a layer of its own, so moving and scaling it is the GPU's work alone, and the
// page's own updates wait (viewerGesturing, polling.js). Lifted: the layer goes, so it is drawn again sharp at its
// new size, the full file comes if it now needs it, and what waited is drawn.
function gestureStarted() {
  $('viewerImage').classList.add('gesturing');
}
function gestureEnded() {
  if (pinch || drag) return;
  if (zoomFrame !== null) { cancelAnimationFrame(zoomFrame); zoomFrame = null; }
  $('viewerImage').classList.remove('gesturing');
  applyZoom();
  releaseHeldStatus();
}
const viewerGesturing = () => !!(pinch || drag);
function resetZoom() {
  zoom.scale = 1;
  zoom.x = zoom.y = 0;
  pinch = drag = null;
  gestureEnded();
}
// To scale to s around the screen point m, from where it was (s0, t0) with the image's centre at c.
function zoomAround(s, m, s0, t0, c) {
  zoom.scale = Math.min(MOST_ZOOM, Math.max(1, s));
  if (zoom.scale === 1) { zoom.x = zoom.y = 0; return; }
  zoom.x = m.x - c.x - (zoom.scale / s0) * (m.x - c.x - t0.x);
  zoom.y = m.y - c.y - (zoom.scale / s0) * (m.y - c.y - t0.y);
}
function imageCentre() {
  const box = $('viewerImage').getBoundingClientRect();
  return { x: box.left + box.width / 2 - zoom.x, y: box.top + box.height / 2 - zoom.y };
}
const between = (a, b) => ({ x: (a.clientX + b.clientX) / 2, y: (a.clientY + b.clientY) / 2 });
const apart = (a, b) => Math.hypot(a.clientX - b.clientX, a.clientY - b.clientY);
$('viewerImage').addEventListener('touchstart', e => {
  if (e.touches.length === 2) {
    e.preventDefault();
    pinch = { dist: apart(e.touches[0], e.touches[1]), mid: between(e.touches[0], e.touches[1]), scale: zoom.scale,
              at: { x: zoom.x, y: zoom.y }, centre: imageCentre() };
    drag = null;
    gestureStarted();
  } else if (e.touches.length === 1 && zoom.scale > 1) {
    drag = { x: e.touches[0].clientX - zoom.x, y: e.touches[0].clientY - zoom.y };
    gestureStarted();
  }
}, { passive: false });
$('viewerImage').addEventListener('touchmove', e => {
  if (pinch && e.touches.length === 2) {
    e.preventDefault();
    zoom.scale = Math.min(MOST_ZOOM, Math.max(1, pinch.scale * apart(e.touches[0], e.touches[1]) / pinch.dist));
    // Keeps the point between your fingers under them, wherever they move.
    const m = between(e.touches[0], e.touches[1]), s = zoom.scale;
    zoom.x = m.x - pinch.centre.x - (s / pinch.scale) * (pinch.mid.x - pinch.centre.x - pinch.at.x);
    zoom.y = m.y - pinch.centre.y - (s / pinch.scale) * (pinch.mid.y - pinch.centre.y - pinch.at.y);
    if (s === 1) zoom.x = zoom.y = 0;
    applyZoomSoon();
  } else if (drag && e.touches.length === 1) {
    e.preventDefault();
    zoom.x = e.touches[0].clientX - drag.x;
    zoom.y = e.touches[0].clientY - drag.y;
    applyZoomSoon();
  }
}, { passive: false });
// The browser took the touch away (a call, the system's own gesture): let go, as a lift would.
$('viewerImage').addEventListener('touchcancel', () => { pinch = drag = null; gestureEnded(); });
$('viewerImage').addEventListener('touchend', e => {
  if (e.touches.length < 2) pinch = null;
  if (!e.touches.length) drag = null;
  gestureEnded();
  if (e.touches.length || e.changedTouches.length !== 1) return;
  // Two taps close together: in to 2.5x where you tapped, or back out.
  const touch = e.changedTouches[0], now = Date.now();
  if (lastTap && now - lastTap.at < 300 && Math.hypot(touch.clientX - lastTap.x, touch.clientY - lastTap.y) < 30) {
    lastTap = null;
    if (zoom.scale > 1) resetZoom();
    else zoomAround(TAP_ZOOM, { x: touch.clientX, y: touch.clientY }, 1, { x: 0, y: 0 }, imageCentre());
    applyZoom(true);
    e.preventDefault();
  } else {
    lastTap = { at: now, x: touch.clientX, y: touch.clientY };
  }
});
// Swipes: on the picture or film, sideways to the next or previous one and up or down to the next or previous set;
// down on the buttons under it, the preview closes. Anywhere else a finger is only a tap or a scroll.
$('imageViewer').addEventListener('touchstart', e => {
  const target = e.target, onMedia = target === $('viewerImage') || target === $('viewerVideo');
  const onBar = !onMedia && !!(target && target.closest && target.closest('.viewer-bar'));
  // Zoomed in, a finger moves the picture rather than turning to the next one.
  const media = onMedia && (viewing && viewing.film || zoom.scale === 1);
  swipeFrom = e.touches.length === 1 && (media || onBar) ? { x: e.touches[0].clientX, y: e.touches[0].clientY, onBar } : null;
}, { passive: true });
$('imageViewer').addEventListener('touchend', e => {
  if (!swipeFrom || !e.changedTouches.length) return;
  const from = swipeFrom;
  swipeFrom = null;
  const dx = e.changedTouches[0].clientX - from.x, dy = e.changedTouches[0].clientY - from.y;
  if (from.onBar) {
    if (dy > 60 && dy > Math.abs(dx) * 1.5) closeViewer();
    return;
  }
  swipeViewer(dx, dy);
});
function swipeViewer(dx, dy) {
  if (viewing && !viewing.film && zoom.scale > 1) return;
  // Sideways, and far enough to mean it: a tap or a scroll isn't a swipe. Up and down: the next or the previous set.
  if (Math.abs(dx) > 50 && Math.abs(dx) > Math.abs(dy) * 1.5) stepViewer(dx < 0 ? 1 : -1);
  else if (Math.abs(dy) > 60 && Math.abs(dy) > Math.abs(dx) * 1.5) stepSet(dy < 0 ? 1 : -1);
}
// The setup menu open over the preview (a dialog of its own, so the preview doesn't feel the finger): a swipe on it or
// around it still goes to the next entry, and the menu stays, showing that one's pills (viewerMetadata).
let pillsSwipeFrom = null;
$('pillsMenu').addEventListener('touchstart', e => {
  pillsSwipeFrom = e.touches.length === 1 ? { x: e.touches[0].clientX, y: e.touches[0].clientY } : null;
}, { passive: true });
$('pillsMenu').addEventListener('touchend', e => {
  if (!pillsSwipeFrom || !e.changedTouches.length || !viewing) return;
  const from = pillsSwipeFrom;
  pillsSwipeFrom = null;
  swipeViewer(e.changedTouches[0].clientX - from.x, e.changedTouches[0].clientY - from.y);
});
let outputOrderSaving = false;
const outputKey = item => item.set ? `image:${item.set.id}` : `film:${item.film.name}`;
// Known batches trade timestamp slots; an unseen generation keeps its own, newest-first slot.
function outputItems() {
  const sets = showsImages() ? filtered(imageSets).filter(set => set.images.length).map(set => ({ set, t: madeAt(set.id, set.mtime) })) : [];
  const films = showsFilms() ? visibleFilms().map(film => ({ film, t: filmMadeAt(film) })) : [];
  const items = [...sets, ...films].sort((a, b) => b.t - a.t);
  const byKey = new Map(items.map(item => [outputKey(item), item]));
  const ordered = (SETTINGS.output_order || []).filter(key => byKey.has(key));
  const placed = new Set(ordered), slots = ordered.map(key => byKey.get(key))[Symbol.iterator]();
  return items.map(item => placed.has(outputKey(item)) ? slots.next().value : item);
}
async function placeOutput(ids) {
  if (outputOrderSaving) return;
  outputOrderSaving = true;
  try {
    await saveSettings({ output_order: ids }, text => { if (text) alert(text); });
    $('imageSets').dataset.key = '';
    renderImageSets();
  } finally {
    outputOrderSaving = false;
  }
}
// A batch held still a moment lifts, and is dragged where it goes (two or more to arrange).
// Held by its thumbnail: the rest of the card scrolls and swipes as ever.
holdToDrag($('imageSets'), '[data-output-key]', (e, cell) => !outputOrderSaving && outputItems().length > 1
  && startGridDrag(e, cell, { host: document.body, owner: $('imageSets'),
    save: grid => placeOutput([...grid.children].map(c => c.dataset.outputKey)),
    scroller: DESK.matches ? $('imageSets') : document.scrollingElement }), '.album-cover');
$('imageSets').addEventListener('pointermove', moveGridDrag);
$('imageSets').addEventListener('pointerup', dropGrid);
$('imageSets').addEventListener('pointercancel', dropGrid);
// With the keys: Alt and up or down moves the batch in focus a place.
$('imageSets').addEventListener('keydown', e => {
  if (!e.altKey || outputOrderSaving || !['ArrowUp', 'ArrowDown'].includes(e.key)) return;
  const cell = e.target.closest && e.target.closest('[data-output-key]');
  if (!cell) return;
  e.preventDefault();
  const key = cell.dataset.outputKey, ids = outputItems().map(outputKey), at = ids.indexOf(key), to = at + (e.key === 'ArrowUp' ? -1 : 1);
  if (at < 0 || to < 0 || to >= ids.length) return;
  [ids[at], ids[to]] = [ids[to], ids[at]];
  placeOutput(ids).then(() => {
    [...$('imageSets').querySelectorAll('[data-output-key]')].find(item => item.dataset.outputKey === key)?.focus();
  });
});
// The film or set after or before this one in Output, as it lists them (a set from its first picture).
function stepSet(by) {
  if (!viewing) return false;
  // In a collection: up and down go between its images and its films, and no further.
  if (viewerCollection) {
    const albums = collectionAlbums(viewerCollection), toFilms = !viewing.film;
    if ((by > 0) !== toFilms) return false;
    const first = toFilms ? albums.films[0] : albums.images[0];
    if (!first) return false;
    disarm($('viewerDelete'));
    if (viewing.film) $('viewerVideo').pause();
    transitionViewer($(viewing.film ? 'viewerVideo' : 'viewerImage'), by > 0 ? 'to-down' : 'to-up',
      () => toFilms ? openFilm(first.name, 'video') : openViewer(first.set, first.position), $(toFilms ? 'viewerVideo' : 'viewerImage'));
    return true;
  }
  const items = pipeline === 'shorts' ? [] : outputItems();
  const at = items.findIndex(item => viewing.film ? item.film && item.film.name === viewing.name : item.set && item.set.id === viewing.id);
  if (at >= 0) {
    const next = items[at + by];
    if (!next) return false;
    disarm($('viewerDelete'));
    if (viewing.film && next.set) $('viewerVideo').pause();
    transitionViewer($(viewing.film ? 'viewerVideo' : 'viewerImage'), by > 0 ? 'to-down' : 'to-up',
      () => next.film ? openFilm(next.film.name, 'video') : openViewer(next.set.id, next.set.images[0].position),
      $(next.film ? 'viewerVideo' : 'viewerImage'));
    return true;
  }
  if (viewing.film) {
    const films = visibleFilms(), next = films[films.findIndex(v => v.name === viewing.name) + by];
    if (!next) return false;
    disarm($('viewerDelete'));
    transitionViewer($('viewerVideo'), by > 0 ? 'to-down' : 'to-up', () => openFilm(next.name, viewing.folder));
    return true;
  }
  const sets = filtered(imageSets).filter(set => set.images.length);
  const next = sets[sets.findIndex(set => set.id === viewing.id) + by];
  if (!next) return false;
  disarm($('viewerDelete'));
  transitionViewer($('viewerImage'), by > 0 ? 'to-down' : 'to-up', () => openViewer(next.id, next.images[0].position));
  return true;
}
$('imageViewer').addEventListener('keydown', e => {
  if (e.key === 'ArrowRight' && stepViewer(1)) e.preventDefault();
  else if (e.key === 'ArrowLeft' && stepViewer(-1)) e.preventDefault();
  else if (e.key === 'ArrowDown' && stepSet(1)) e.preventDefault();
  else if (e.key === 'ArrowUp' && stepSet(-1)) e.preventDefault();
  // Del on a keyboard is the Delete button: once to arm it, again to delete, as two taps are. Held down, it doesn't
  // repeat into the second; typed in a box of the viewer's, it is the box's.
  else if (e.key === 'Delete' && !e.repeat && !/^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName || '')
           && !$('viewerDelete').hidden && !$('viewerDelete').disabled) {
    e.preventDefault();
    $('viewerDelete').click();
  }
});
function closeViewer() {
  if ($('imageViewer').open) $('imageViewer').close();
}
// Closed, Output shows the batch it was on in the middle of the screen (at the top if it's taller than the screen):
// swiped through to another set, that one. Only from Output itself (not a collection, Finished or the queue), and only
// when it's on screen.
// Only when the preview was opened from Output (a tap on its card, or on the grid opened from there), and closed on
// Output: opened from Generate, Status or the queue, or left by Use for Generate, nothing on Output lights up unseen.
let tappedInOutput = false, gridFromOutput = false, viewerFromOutput = false;
// Caught before the tap's own handler opens anything, so the opening knows where it came from.
document.addEventListener('click', e => {
  const target = e.target && e.target.closest ? e.target : null;
  tappedInOutput = !!target && (target.closest('#thumbGrid') ? gridFromOutput : !!target.closest('#videosCard'));
}, true);
// Opened afresh (not already open): where from. The grid opened from the preview is where the preview was.
function noteViewerOpening() { if (!$('imageViewer').open) viewerFromOutput = tappedInOutput; }
function noteGridOpening() { if (!$('thumbGrid').open) gridFromOutput = $('imageViewer').open ? viewerFromOutput : tappedInOutput; }
function revealViewedBatch(was, collection) {
  if (!was || collection || !viewerFromOutput) return;
  if (!WIDE.matches && document.body.dataset.page !== 'output') return;
  const key = was.film ? `film:${was.name}` : `image:${was.id}`;
  const batch = [...$('imageSets').querySelectorAll('.output-batch[data-output-key]')].find(cell => cell.dataset.outputKey === key);
  if (!batch || !batch.getClientRects().length) return;
  const tall = batch.getBoundingClientRect && batch.getBoundingClientRect().height > window.innerHeight * 0.8;
  batch.scrollIntoView({ behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth', block: tall ? 'start' : 'center' });
  viewedGlow = { key, at: Date.now() };
  glowViewedBatch();
}
// And it lights up, fading out over 4 seconds, so the eye finds it. Output drawn again meanwhile (a poll), the new cell
// picks the fade up where it was, not from the start.
const VIEWED_GLOW_MS = 4000;
let viewedGlow = null;
function glowViewedBatch() {
  if (!viewedGlow) return;
  const left = VIEWED_GLOW_MS - (Date.now() - viewedGlow.at);
  if (left <= 0) { viewedGlow = null; return; }
  const batch = [...$('imageSets').querySelectorAll('.output-batch[data-output-key]')].find(cell => cell.dataset.outputKey === viewedGlow.key);
  if (!batch || batch.classList.contains('viewed-glow')) return;
  batch.style.animationDelay = `-${VIEWED_GLOW_MS - left}ms`;
  batch.classList.add('viewed-glow');
  batch.addEventListener('animationend', () => { batch.classList.remove('viewed-glow'); batch.style.animationDelay = ''; }, { once: true });
}
$('imageViewer').addEventListener('close', () => {
  clearViewerTransition();
  for (const id of ['viewerUpscaleBar', 'upscaleSettings', 'moveSheet', 'pillsMenu', 'editMenu']) if ($(id).open) $(id).close();
  revealViewedBatch(viewing, viewerCollection);
  viewing = null;
  viewerCollection = null;
  $('viewerMetaDetails').hidden = true;
  $('viewerMeta').setAttribute('aria-expanded', 'false');
  $('viewerImage').removeAttribute('src');
  $('viewerImage').dataset.want = '';  // A copy still decoding doesn't show in the closed viewer
  $('viewerVideo').pause();
  $('viewerVideo').removeAttribute('src');
  disarm($('viewerDelete'));
});
// A tap on the dimmed page around it closes it too.
$('imageViewer').addEventListener('click', e => { if (e.target === $('imageViewer')) closeViewer(); });
$('viewerClose').addEventListener('click', closeViewer);
$('viewerDelete').addEventListener('click', async () => {
  if (!viewing || $('viewerDelete').disabled || !secondTap($('viewerDelete'))) return;
  const original = viewing;
  const { id, position, film, name } = viewing;
  const set = !film && imageSets.find(s => s.id === id);
  const pictures = set ? set.images : [];
  const index = pictures.findIndex(p => p.position === position);
  const next = index < 0 ? null : pictures[index + 1] || pictures[index - 1];
  const url = film ? `/delete/${viewing.folder}/${encodeURIComponent(name)}` : `/image-runs/${encodeURIComponent(id)}/delete/${position}`;
  // In a collection: the one after it in the collection's album (or the one before), found again by its file once the
  // set's places have shifted.
  let after = null;
  if (viewerCollection) {
    const albums = collectionAlbums(viewerCollection), album = film ? albums.films : albums.images;
    const at = film ? album.findIndex(v => v.name === name) : album.findIndex(p => p.set === id && p.position === position);
    const other = at < 0 ? null : album[at + 1] || album[at - 1];
    after = other && (film ? { film: other.name } : { set: other.set, file: other.file });
  } else if (film && pipeline === 'shorts') {
    const films = visibleFilms(), at = films.findIndex(v => v.name === name);
    const other = at < 0 ? null : films[at + 1] || films[at - 1];
    after = other && { film: other.name };
  } else if (film || !next) {
    const items = outputItems(), at = items.findIndex(item => film ? item.film && item.film.name === name : item.set && item.set.id === id);
    const other = at < 0 ? null : items[at + 1] || items[at - 1];
    if (other) after = other.film ? { film: other.film.name } : { set: other.set.id, file: other.set.images[0]?.file };
  }
  // The next in its own set comes first, found by its file: the set isn't renumbered until the panel has the delete.
  if (!viewerCollection && !film && next) after = { set: id, file: next.file };
  const file = !film && (original.file || ((findSet(id) || { images: [] }).images.find(p => p.position === position) || {}).file);
  // Gone at once: the viewer goes on to the next, and Output closes up behind it. Refused, it comes back in Output and
  // the banner says why; the viewer stays where you are.
  const done = localChanges.make({
    apply: data => film ? withoutFilm(data, original.folder, name) : withoutImageFiles(data, [{ set: id, file }]),
    landed: data => film ? !hasFilm(data, original.folder, name) : !hasImage(data, id, file),
    // An image by its file too: the next delete can come before this set is renumbered here.
    request: () => postJson(url, film || !file ? null : { file }),
    failed: film ? 'Could not delete the video' : 'Could not delete the image',
  });
  if (viewing === original) {
    const nextSet = after && after.set && findSet(after.set), picture = nextSet && nextSet.images.find(p => p.file === after.file);
    const filmFolder = viewerCollection ? 'video' : original.folder || 'video';
    const next = after && after.film && (lastVideos[filmFolder] || []).some(v => v.name === after.film) ? () => openFilm(after.film, filmFolder)
      : picture ? () => openViewer(nextSet.id, picture.position) : null;
    // It shrinks away, and the next fades in under it (an image or a film, whichever it is).
    if (next) transitionViewer(viewerMedia(), 'removed', next, viewerMedia); else closeViewer();
  }
  await done;
});
$('imageSets').addEventListener('click', async e => {
  // Let go after a hold: that was a drag (or one picked up and put down), not a tap.
  if (gridDragged) { e.preventDefault(); return; }
  if (e.target.closest && e.target.closest('.film')) return onFilmClick(e);
  const view = e.target.closest && e.target.closest('[data-view-set]');
  if (view) {
    e.preventDefault();
    // Choosing one of your images for a box: this one goes in it, and Generate shows again.
    openViewer(view.dataset.viewSet, +view.dataset.viewPosition);
    return;
  }
  // A set of more than one: its cover opens them all, small.
  const grid = e.target.closest && e.target.closest('[data-grid-set]');
  if (grid) {
    e.preventDefault();
    openThumbGrid({ set: grid.dataset.gridSet });
    return;
  }
  const d = e.target.dataset || {};
  if (d.againSet) {
    await sameAgain(d.againSet);
  } else if (d.downloadSet) {
    const set = imageSets.find(s => s.id === d.downloadSet);
    if (set) downloadImages(set.id, set.images.map(p => p.position));
  }
  if (d.shots) openShots(d.shots);
  else if (d.deleteSet) {
    if (e.target.classList.contains('deleting') || !secondTap(e.target)) return;
    const button = e.target, id = d.deleteSet, url = `/image-runs/${encodeURIComponent(id)}/delete`;
    const set = findSet(id);
    // Still in the queue: the panel asks first, so it is asked before anything goes. Take its jobs out and delete it,
    // or leave it be.
    let ask = set && set.queued ? (await confirmedDelete(button, url) || {}).queued : null;
    if (!set || !set.queued) {
      const body = await deleteImageSet(button, id, url);
      ask = body && body.queued;
    }
    if (!ask) return;
    // Back where it was: the question grows out of its trash as drawn now.
    const anchor = $('imageSets').querySelector(`[data-delete-set="${cssEscape(id)}"]`) || button;
    if (await askQueuedDelete(anchor, ask)) await deleteImageSet(anchor, id, url, { dequeue: true });
  }
});
// A set deleted: it fades out and is gone from Output at once, the rest closing up; refused, it comes back.
async function deleteImageSet(button, id, url, send = null) {
  return localChanges.make({
    fade: button.closest && button.closest('[data-output-key]'),
    apply: data => withoutImageSet(data, id),
    landed: data => !(data.image_sets || []).some(set => set.id === id),
    request: () => postJson(url, send),
    failed: 'Could not delete the set',
  });
}
const cssEscape = text => (window.CSS && CSS.escape ? CSS.escape(text) : String(text).replace(/["\\]/g, '\\$&'));
// The menu that grows up out of a set's trash when the queue still has jobs for it. Resolves true to take them out and
// delete the set, false to keep it (Keep, a tap outside, or Escape).
function askQueuedDelete(button, jobs) {
  const box = $('queuedDelete');
  $('queuedDeleteText').textContent = jobs.length === 1 ? `It's in the queue: ${jobs[0]}`
    : `It's in the queue ${jobs.length} times: ${jobs.join(' · ')}`;
  box.classList.remove('closing');
  box.showModal();
  const anchor = button.getBoundingClientRect(), width = Math.min(300, window.innerWidth - 32);
  Object.assign(box.style, { inset: 'auto', margin: '0', width: `${width}px`,
    left: `${Math.max(16, Math.min(anchor.right - width, window.innerWidth - 16 - width))}px` });
  box.style.top = `${Math.max(16, anchor.top - 6 - box.getBoundingClientRect().height)}px`;
  return new Promise(resolve => {
    const finish = answer => {
      box.removeEventListener('click', onClick);
      box.removeEventListener('cancel', onCancel);
      box.classList.add('closing');
      setTimeout(() => { box.close(); box.classList.remove('closing'); resolve(answer); }, 150);
    };
    const onCancel = ev => { ev.preventDefault(); finish(false); };
    const onClick = ev => {
      const pick = ev.target.closest && ev.target.closest('[data-queued-delete]');
      if (pick) { finish(pick.dataset.queuedDelete === 'delete'); return; }
      const r = box.getBoundingClientRect();
      if (ev.target === box && (ev.clientX < r.left || ev.clientX > r.right || ev.clientY < r.top || ev.clientY > r.bottom)) finish(false);
    };
    box.addEventListener('click', onClick);
    box.addEventListener('cancel', onCancel);
  });
}


// preload="none": a browser allows about 6 connections per site, and films loading
// their metadata can hold them all, which freezes the status poll.
// A film or a Short: a row as an image set's, its poster opening the player. A Short ready to go has Upload first.
function filmHtml(v, filmFolder = folder) {
  const name = esc(v.name), url = encodeURIComponent(v.name);
  const icon = (data, label, svg, extra = '') => `<button type="button" class="icon-btn${extra}" ${data} data-film-folder="${filmFolder}" title="${label}" aria-label="${label}">${svg}</button>`;
  const actions = '<div class="image-set-actions">'
    + (filmFolder === 'output' ? icon(`data-up="${name}" data-topic="${esc(v.topic || '')}"`, 'Upload to YouTube', ICONS.upload) : '')
    + (v.run ? icon(`data-again-film="${esc(v.run)}"`, 'The same again: its settings in Generate, to change first', ICONS.config) : '')
    + (v.run ? icon(`data-shots="${esc(v.run)}"`, 'Shots', ICONS.enhanced) : '')
    + icon(`data-del="${name}"`, 'Delete', ICONS.trash, ' del') + '</div>';
  return `
  <div class="image-set film" data-name="${name}">
    <div class="image-set-heading"><h3>${v.title || v.topic ? esc(v.title || v.topic) : filmFolder === 'video' ? name : '<span style="color:var(--muted)">No topic recorded</span>'}</h3>
    </div>
    <div class="meta" title="${name}">${[madeOn(filmMadeAt(v)), !v.pills && v.model && esc(v.model), v.resolution && esc(v.resolution), v.duration != null && fmt(Math.round(v.duration)), v.size_mb != null && `${v.size_mb} MB`].filter(Boolean).join(' · ')}</div>${v.pills ? '' : `${connectionLine(v)}${lorasLine(v.loras)}${h3Line(v)}${upscaledLine(v)}`}
    <div class="image-set-row album">
      <a href="/videos/${filmFolder}/${url}" class="album-cover film-cover" data-play-film="${name}" data-film-folder="${filmFolder}" title="Play"><img loading="lazy" alt="" src="${v.run && filmFolder === 'video' ? `/runs/${encodeURIComponent(v.run)}/image` : `/posters/${filmFolder}/${url}`}" data-fallback-src="/posters/${filmFolder}/${url}"><span class="play">▶</span></a>
      <div class="album-side">${v.pills ? pillsLine(v.pills, 'video', 3) : ''}${actions}</div>
    </div>
  </div>`;
}
