// Statistics: what your images and films were made with (model, LoRA and its strength, prompts, sampler, CFG, size...)
// against what you kept of them, so you can see what tends to give results you like. Opened from Collections' heading.
//
// Of everything: for each setting, how many were made with it, how many of those you kept (put in a collection), picked
// to upscale, or deleted (panel/stats.py notes deletes, as Output no longer lists them), best kept first. Of one
// collection: what is in it, and how much more often than in everything you made (its share there against its share
// of all).

// The settings counted, in the order shown, as each pill's kind names them (core/pills.py KINDS), with LoRA strength
// and size of their own.
const STAT_KINDS = [['workflow', 'Model'], ['lora', 'LoRA'], ['strength', 'LoRA and strength'], ['mode', 'Mode'],
  ['llm', 'Prompts written by'], ['writer', 'Prompt help'], ['variety', 'Variety'], ['sampling', 'Sampler and steps'], ['cfg', 'CFG'],
  ['upscale', 'Upscale while made'], ['size', 'Size'], ['model', 'Model file'], ['encoder', 'Text encoder'], ['vae', 'VAE'],
  ['test', 'Comparison'], ['clips', 'How clips connect'], ['openh3', 'OpenH3-IR']];
// Fewer made with it than this, and what share of them you kept says little: shown quieter, and never named best.
const STATS_FEW = 5;
const STAT_PREFIXES = /^(LoRA|Upscaled|CFG|Variety): /;
let statsDeleted = { since: null, rows: [] }, statsKind = 'image';

// What one image or film was made with: { kind: Set of values }. pills: its set's or its own; own: what a comparison's
// image ran itself (its LoRA, workflow, model file), and which LLM wrote its prompt.
function statFacts(pills, own = {}, size = null) {
  const facts = {};
  const put = (kind, value) => { if (value) (facts[kind] ||= new Set()).add(String(value).replace(STAT_PREFIXES, '')); };
  for (const pill of pills || []) put(pill.kind || pill[0], pill.text || pill[1]);
  if (own.workflow) { delete facts.workflow; put('workflow', own.workflow); }
  if (own.model) { delete facts.model; put('model', own.model); }
  if (own.prompt_llm) { delete facts.llm; put('llm', own.prompt_llm); }
  if (own.lora) {
    // "realism-v2 (0.5)", "No LoRA", or with the files it ran: "realism-v2 (0.5) · Model krea2_fp8".
    const [lora, ...files] = String(own.lora).split(' · ');
    delete facts.lora;
    put('lora', lora);
    for (const file of files) put('model', file);
  }
  // A LoRA by its name, and by its name at the strength it ran: which LoRA, and how strong it does best.
  const loras = [...(facts.lora || [])];
  delete facts.lora;
  for (const lora of loras) {
    const at = /^(.*) \(([^()]+)\)$/.exec(lora);
    put('lora', at ? at[1] : lora);
    if (at) put('strength', `${at[1]} at ${at[2]}`);
  }
  if (!loras.length) put('lora', 'No LoRA');
  put('size', size);
  return facts;
}

// Every image or film counted, in the view Output is on: { facts, kept, upscaled, deleted, collection }.
function statRows(kind) {
  const rows = [];
  if (kind === 'image') {
    for (const set of allImageSets.filter(s => !s.imported)) {
      for (const picture of set.images) {
        rows.push({ facts: statFacts(set.pills, picture, set.size), kept: !!picture.collection, collection: picture.collection || null,
          upscaled: !!picture.upscale_copy, deleted: false });
      }
    }
    for (const row of statsDeleted.rows) {
      rows.push({ facts: statFacts(row.facts, row.image || {}, row.size), kept: false, collection: null,
        upscaled: !!(row.image && row.image.upscale_copy), deleted: true });
    }
  } else {
    for (const film of (lastVideos && lastVideos.video) || []) {
      rows.push({ facts: statFacts(film.pills, {}, film.resolution), kept: !!film.collection, collection: film.collection || null,
        upscaled: false, deleted: false });
    }
  }
  return rows;
}

// For each setting, each of its values: how many, kept, upscaled, deleted, and (of a collection) how many are in it.
function statTally(rows, collection) {
  const tally = {};
  for (const row of rows) {
    const inIt = !!collection && row.collection === collection;
    for (const [kind, values] of Object.entries(row.facts)) {
      for (const value of values) {
        const t = ((tally[kind] ||= {})[value] ||= { value, made: 0, kept: 0, upscaled: 0, deleted: 0, inIt: 0 });
        t.made++;
        if (row.kept) t.kept++;
        if (row.upscaled) t.upscaled++;
        if (row.deleted) t.deleted++;
        if (inIt) t.inIt++;
      }
    }
  }
  return tally;
}

const statPercent = (part, whole) => (whole ? Math.round(100 * part / whole) : 0);

function statsSummary(rows, collection) {
  const unit = statsKind === 'image' ? ['image', 'images'] : ['film', 'films'];
  if (collection) {
    const inIt = rows.filter(r => r.collection === collection).length;
    return `<div class="stats-summary"><div><b>${inIt}</b><span>${unit[inIt === 1 ? 0 : 1]} in it</span></div>`
      + `<div><b>${statPercent(inIt, rows.length)}%</b><span>of all ${rows.length}</span></div></div>`;
  }
  const kept = rows.filter(r => r.kept).length, upscaled = rows.filter(r => r.upscaled).length, deleted = rows.filter(r => r.deleted).length;
  return `<div class="stats-summary"><div><b>${rows.length}</b><span>${unit[1]} made</span></div>`
    + `<div><b>${kept}</b><span>kept (${statPercent(kept, rows.length)}%)</span></div>`
    + (statsKind === 'image' ? `<div><b>${upscaled}</b><span>upscaled</span></div><div><b>${deleted}</b><span>deleted</span></div>` : '')
    + '</div>';
}

// Of everything, the best kept of each setting, made often enough to tell.
function statsBest(tally) {
  const best = [];
  for (const [kind, label] of STAT_KINDS) {
    const values = Object.values(tally[kind] || {}).filter(t => t.made >= STATS_FEW);
    if (values.length < 2) continue;  // One to choose from tells nothing
    const top = values.sort((a, b) => b.kept / b.made - a.kept / a.made || b.made - a.made)[0];
    if (top.kept) best.push(`<li><span>${esc(label)}</span><b>${esc(top.value)}</b><em>${statPercent(top.kept, top.made)}% kept</em></li>`);
  }
  return best.length ? `<div class="stats-section"><div class="stats-heading">Best kept</div><ul class="stats-best">${best.join('')}</ul></div>` : '';
}

function statsSection(label, values, collection, total, inTotal) {
  const rows = collection
    ? values.filter(t => t.inIt).sort((a, b) => b.inIt - a.inIt || b.made - a.made).map(t => {
      // How much more often it is in this collection than among all made: its share here against its share of all.
      const share = t.inIt / inTotal, usual = t.made / total, lift = usual ? share / usual : 0;
      const said = Math.abs(lift - 1) < 0.15 ? 'as often as usual' : `${lift.toFixed(1)}× as often as usual`;
      return `<li class="stats-row${t.made < STATS_FEW ? ' few' : ''}"><span class="stats-name">${esc(t.value)}</span>`
        + `<span class="stats-bar" style="--fill:${statPercent(t.inIt, inTotal)}%"></span>`
        + `<span class="stats-num">${statPercent(t.inIt, inTotal)}%</span>`
        + `<span class="stats-sub">${t.inIt} in it · ${said}</span></li>`;
    })
    : values.sort((a, b) => (b.made >= STATS_FEW) - (a.made >= STATS_FEW) || b.kept / b.made - a.kept / a.made || b.made - a.made).map(t => {
      const parts = [`${t.kept} of ${t.made} kept`, ...(t.upscaled ? [`${t.upscaled} upscaled`] : []), ...(t.deleted ? [`${t.deleted} deleted`] : [])];
      return `<li class="stats-row${t.made < STATS_FEW ? ' few' : ''}"><span class="stats-name">${esc(t.value)}</span>`
        + `<span class="stats-bar" style="--fill:${statPercent(t.kept, t.made)}%;--gone:${statPercent(t.deleted, t.made)}%"></span>`
        + `<span class="stats-num">${statPercent(t.kept, t.made)}%</span>`
        + `<span class="stats-sub">${parts.join(' · ')}</span></li>`;
    });
  return rows.length ? `<div class="stats-section"><div class="stats-heading">${esc(label)}</div><ul class="stats-rows">${rows.join('')}</ul></div>` : '';
}

function renderStats() {
  const scope = $('statsScope').value || '', collection = scope || null;
  const rows = statRows(statsKind), tally = statTally(rows, collection);
  const inTotal = collection ? rows.filter(r => r.collection === collection).length : 0;
  for (const button of $('statsKinds').querySelectorAll('[data-stats-kind]')) {
    const on = button.dataset.statsKind === statsKind;
    button.classList.toggle('active', on);
    button.setAttribute('aria-selected', String(on));
  }
  if (!rows.length || (collection && !inTotal)) {
    $('statsBody').innerHTML = `<div class="hint">${collection ? `No ${statsKind === 'image' ? 'images' : 'films'} in it.` : 'Nothing made yet.'}</div>`;
    return;
  }
  const since = statsDeleted.since ? new Date(statsDeleted.since * 1000).toLocaleDateString() : null;
  const note = collection ? 'What it was made with, and how much more often than in everything you made.'
    : `Kept: put in a collection.${statsKind === 'image' ? ` Upscaled: picked to upscale in the preview. Deleted: ${since ? `counted since ${esc(since)}` : 'counted from now on'}.` : ''} Fewer than ${STATS_FEW} made with one, and it is shown quieter: too few to tell.`;
  $('statsBody').innerHTML = statsSummary(rows, collection) + (collection ? '' : statsBest(tally))
    + STAT_KINDS.map(([kind, label]) => statsSection(label, Object.values(tally[kind] || {}), collection, rows.length, inTotal)).join('')
    + `<div class="hint stats-note">${note}</div>`;
}

// Opened on everything, or on one collection (collection: its id).
async function openStats(collection = '') {
  const shown = shownCollections();
  $('statsScope').innerHTML = `<option value="">Everything</option>`
    + shown.map(c => `<option value="${esc(c.id)}">${esc(c.name)}</option>`).join('');
  $('statsScope').value = shown.some(c => c.id === collection) ? collection : '';
  const hasFilms = ((lastVideos && lastVideos.video) || []).length > 0;
  const hasImages = allImageSets.some(s => s.images.length);
  $('statsKinds').hidden = !(hasFilms && hasImages);
  if (!hasImages && hasFilms) statsKind = 'video';
  if (!hasFilms) statsKind = 'image';
  renderStats();
  if (!$('statsDialog').open) $('statsDialog').showModal();
  $('statsBody').scrollTop = 0;
  try {
    const response = await fetch('/api/stats/deleted');
    const body = await response.json();
    if (response.ok && body.ok) {
      statsDeleted = { since: body.since, rows: body.rows || [] };
      if ($('statsDialog').open) renderStats();
    }
  } catch (error) {}  // Without deletes, the rest still counts
}
$('statsScope').addEventListener('change', () => { renderStats(); $('statsBody').scrollTop = 0; });
$('statsKinds').addEventListener('click', e => {
  const button = e.target.closest && e.target.closest('[data-stats-kind]');
  if (!button) return;
  statsKind = button.dataset.statsKind;
  renderStats();
});
$('statsClose').addEventListener('click', () => $('statsDialog').close());
$('statsDialog').addEventListener('click', e => { if (e.target === $('statsDialog')) $('statsDialog').close(); });
