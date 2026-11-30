// --- The bin (panel/trash.py): what was deleted waits there 3 days, then goes for good. Settings, General opens it: a
// grid of what is in it; a tap on one opens it, to put it back where it was, move it into a collection, or delete it
// now. Empty bin, under the grid, deletes everything in it at once. ---
let binItems = [], binViewing = null, binOutputs = 0;
const BIN_URL = id => `/api/bin/${encodeURIComponent(id)}`;

const binShown = () => binItems;
function binSize(bytes) {
  return bytes >= 2 ** 30 ? `${(bytes / 2 ** 30).toFixed(1)} GB` : `${Math.max(1, Math.round(bytes / 2 ** 20))} MB`;
}
// "5 min", "3 h", "2 days": how long ago, or how long until, said as a person would.
function binSpan(seconds) {
  const s = Math.max(0, Math.round(Math.abs(seconds)));
  if (s < 3600) return `${Math.max(1, Math.round(s / 60))} min`;
  if (s < 2 * 86400) return `${Math.round(s / 3600)} h`;
  return `${Math.round(s / 86400)} days`;
}

async function loadBin() {
  try {
    const response = await fetch('/api/bin', { cache: 'no-store' });
    const body = await response.json();
    if (!body.ok) throw new Error(body.error || 'The bin could not be read.');
    binItems = body.items || [];
  } catch (error) {
    $('binHint').textContent = 'Could not read the bin. Try again in a moment.';
    return;
  }
  renderBin();
}

function renderBin() {
  const shown = binShown();
  const size = shown.reduce((sum, item) => sum + (item.size || 0), 0);
  $('binTitle').textContent = shown.length ? `Bin (${shown.length})` : 'Bin';
  $('binHint').textContent = !binItems.length ? 'Nothing here. What you delete waits here 3 days, then goes for good.'
      : `${shown.length ? `${binSize(size)}. ` : ''}Each goes for good 3 days after it was deleted.`;
  $('binGrid').innerHTML = shown.map(item => {
    const badge = item.film ? '<span class="bin-badge" aria-hidden="true">▶</span>'
      : item.count > 1 ? `<span class="bin-badge">${item.count}</span>` : '';
    const label = `${item.title}${item.count > 1 ? `, ${item.count} images` : ''}`;
    return `<button type="button" data-bin="${esc(item.id)}" title="${esc(label)}" aria-label="${esc(label)}">`
      + `<img loading="lazy" alt="" src="${BIN_URL(item.id)}/thumb">${badge}</button>`;
  }).join('');
  $('binEmpty').hidden = !binItems.length;
  // Settings' bar: what the bin takes, against what the outputs take beside it (the disk's figures, /api/settings).
  const taken = binItems.reduce((sum, item) => sum + (item.size || 0), 0);
  $('binUsage').hidden = !binItems.length;
  $('binUsed').innerHTML = `<b>${binSize(taken)}</b> in the bin`;
  $('binOutputs').textContent = binOutputs ? `Outputs take ${binSize(binOutputs)}` : '';
  $('binBar').style.width = `${binOutputs ? Math.max(1, Math.round(taken / (taken + binOutputs) * 100)) : 100}%`;
  $('binNote').textContent = binItems.length
    ? `${binItems.length} ${binItems.length === 1 ? 'thing' : 'things'} deleted, each kept 3 days.`
    : 'What you delete waits here 3 days, then goes for good.';
}

$('binOpen').addEventListener('click', () => {
  $('binGrid').innerHTML = '';
  $('binHint').textContent = 'Reading the bin…';
  $('binDialog').showModal();
  loadBin();
});
$('binClose').addEventListener('click', () => $('binDialog').close());
// A tap outside a box (on the dimmed page around it) closes it, as the other boxes do; one on its own edge doesn't.
function closesOnOutsideTap(box, close) {
  box.addEventListener('click', e => {
    const r = box.getBoundingClientRect();
    if (e.target === box && (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom)) close();
  });
}
closesOnOutsideTap($('binDialog'), () => $('binDialog').close());
$('binGrid').addEventListener('click', e => {
  const tile = e.target.closest && e.target.closest('[data-bin]');
  if (tile) openBinItem(tile.dataset.bin);
});
// Settings says how much is in it, each time it opens.
async function loadBinOutputs() {
  try {
    const { disk } = await (await fetch('/api/settings')).json();
    binOutputs = (disk && disk.outputs) || 0;
    renderBin();
  } catch (e) {}
}
if (typeof MutationObserver === 'function') {
  new MutationObserver(() => { if ($('settingsDialog').open) { loadBin(); loadBinOutputs(); } })
    .observe($('settingsDialog'), { attributes: true, attributeFilter: ['open'] });
}

$('binEmpty').addEventListener('click', async () => {
  if (!confirmTap('binEmpty', 'Empty bin')) return;
  const body = await postJson('/api/bin/empty').catch(() => ({ ok: false }));
  $('binHint').textContent = body.ok ? '' : 'Could not empty the bin. Try again in a moment.';
  await loadBin();
});

// --- One of them, opened ---

function binMediaHtml(item, n = 1) {
  if (item.film) return `<video src="${BIN_URL(item.id)}/media" poster="${BIN_URL(item.id)}/thumb" controls playsinline preload="none"></video>`;
  const picture = `<img alt="" src="${BIN_URL(item.id)}/media?n=${n}">`;
  if (item.count <= 1) return picture;
  const strip = Array.from({ length: item.count }, (_, i) =>
    `<button type="button" data-bin-n="${i + 1}" class="${i + 1 === n ? 'current' : ''}" aria-label="Image ${i + 1} of ${item.count}">`
    + `<img loading="lazy" alt="" src="${BIN_URL(item.id)}/thumb?n=${i + 1}"></button>`).join('');
  return `${picture}<div class="thumb-grid bin-strip">${strip}</div>`;
}

function openBinItem(id) {
  const item = binItems.find(entry => entry.id === id);
  if (!item) return;
  binViewing = item;
  $('binPreviewTitle').textContent = item.title + (item.shot ? ` · ${item.shot}` : '');
  $('binMedia').innerHTML = binMediaHtml(item);
  const now = Date.now() / 1000;
  $('binWhen').textContent = `Deleted ${binSpan(now - item.deleted_at)} ago. Goes for good in ${binSpan(item.purge_at - now)}.`
    + (item.count > 1 ? ` A set of ${item.count} images: they go back together.` : '');
  $('binToCollection').hidden = !item.collectable;
  $('binToCollection').setAttribute('aria-expanded', 'false');
  $('binCollections').hidden = $('binNewRow').hidden = $('binError').hidden = true;
  binBusy(false);
  $('binPreview').showModal();
}
$('binMedia').addEventListener('click', e => {
  const pick = e.target.closest && e.target.closest('[data-bin-n]');
  if (pick && binViewing) $('binMedia').innerHTML = binMediaHtml(binViewing, Number(pick.dataset.binN));
});
function closeBinPreview() {
  const video = $('binMedia').querySelector('video');
  if (video) video.pause();
  $('binPreview').close();
  binViewing = null;
}
$('binPreviewClose').addEventListener('click', closeBinPreview);
closesOnOutsideTap($('binPreview'), closeBinPreview);
$('binPreview').addEventListener('cancel', e => { e.preventDefault(); closeBinPreview(); });

function binBusy(on) {
  for (const id of ['binRestore', 'binToCollection', 'binDelete', 'binNewGo']) $(id).disabled = on;
}
function binError(text) {
  $('binError').textContent = text;
  $('binError').hidden = !text;
}
// Done: the preview closes, the grid and Output show it gone from the bin (and back where it went).
async function binAct(path, send = null) {
  if (!binViewing) return;
  binBusy(true);
  binError('');
  const body = await postJson(`${BIN_URL(binViewing.id)}/${path}`, send)
    .catch(() => ({ ok: false, error: 'Could not reach the panel. Try again.' }));
  binBusy(false);
  if (!body.ok) { binError(body.error || 'That did not work. Try again.'); return; }
  closeBinPreview();
  await loadBin();
  resumePolling();
}

$('binRestore').addEventListener('click', () => binAct('restore'));
$('binDelete').addEventListener('click', () => {
  if (confirmTap('binDelete', 'Delete permanently')) binAct('delete');
});
// Move to collection: the collections there are, or a new one.
$('binToCollection').addEventListener('click', () => {
  const open = $('binCollections').hidden;
  $('binToCollection').setAttribute('aria-expanded', String(open));
  $('binCollections').hidden = !open;
  $('binNewRow').hidden = true;
  if (!open) return;
  const shown = collections;
  $('binCollections').innerHTML = `<button type="button" class="move-new-pick" data-bin-new="1">${ICONS.plus}New</button>`
    + shown.map(c => `<button type="button" data-bin-to="${esc(c.id)}">${esc(c.name)}</button>`).join('');
});
$('binCollections').addEventListener('click', e => {
  if (e.target.closest && e.target.closest('[data-bin-new]')) {
    $('binNewRow').hidden = false;
    $('binNewName').value = '';
    $('binNewName').focus();
    return;
  }
  const pick = e.target.closest && e.target.closest('[data-bin-to]');
  if (pick) binAct('collection', { to: pick.dataset.binTo });
});
$('binNewGo').addEventListener('click', () => {
  const name = $('binNewName').value.trim();
  if (!name) { $('binNewName').focus(); return; }
  binAct('collection', { new: name });
});
$('binNewName').addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); $('binNewGo').click(); } });
