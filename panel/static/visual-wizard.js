// The Visual wizard (core/visuals.py), opened from the wand by Prompt: what it's of (Subject, which leaves out the
// steps that don't fit it), a style (up to three, blended), mood, framing, camera angle (a height and a facing), lens
// and focus, composition, lighting and, for a film, camera movement, one step at a time.
// A star on each card makes it a favourite (kept in this browser),
// listed first under Favourites; a step that takes more than one numbers them in the order picked.
// Generate preview (an image's) sends the form as the wizard has it, one image, ahead of the queue; the button follows
// its job (syncVisualTry, from each status) and opens the picture once it's made. The steps are along the top as the page's own
// sections are (.jump, its line gliding under the one shown), and a swipe left or right goes to the next or the one
// before, coming in as Settings' page animation does. Each step is a grid of cards, its sample picture with its name
// under it; styles and lights under a folding header a kind. Picks are a draft until Save, which sets the side's
// visual_<step> selects (templates/index.html visual_box); Close leaves them as they were. A step with no pick sends
// nothing. What's picked shows as a small bar over the foot, a tap on one opening its preview. Under the Prompt line, what's picked shows as chips, a tap on one opening the wizard at its step.
// The samples are the chosen workflow's model's where it has a set of its own (visualSet), Krea-2's elsewhere. With a
// realism LoRA on (visualRealism), the drawn styles are dimmed: still to be picked, but pulled towards a photo.
// Last comes LoRA (visualLoraStep), not words for the prompt but the workflow's own LoRA: each card the neutral sample
// made with it at the bottom and top of its strength range. Save switches it on with that LoRA, its strength brought
// within the range; nothing picked there switches it off.
const VISUAL_STEPS = PANEL_CONFIG.visual_steps;
const VISUAL_FORMS = { image: 'formImage', video: 'formVideo', music: 'formMusic' };
// Music's steps are the song wizard's (core/sounds.py): a card's sample is a short song to play, not a picture.
const VISUAL_TITLES = { image: 'Visual · image', video: 'Visual · film', music: 'Song wizard' };
// openKinds: the kinds whose header is open, kept while the wizard is, so going between steps doesn't fold them.
// had: what the form held when it opened, so Save still takes a Clear all of it back to nothing.
const visualWizard = { side: null, draft: {}, step: 0, openKinds: new Set(), had: false, previewing: null, loraStep: null };
// The subject every sample shows unless made with another (core/visuals.py DEFAULT_SUBJECT).
const VISUAL_DEFAULT_SUBJECT = 'person';
// Favourites, {step: [card ids]}, kept in this browser.
const VISUAL_FAVOURITES_KEY = 'gen-center.visual-favourites';
function visualFavourites() {
  try { return JSON.parse(localStorage.getItem(VISUAL_FAVOURITES_KEY)) || {}; } catch (e) { return {}; }
}
function toggleVisualFavourite(step, id) {
  const all = visualFavourites(), ids = all[step] || [];
  all[step] = ids.includes(id) ? ids.filter(other => other !== id) : [...ids, id];
  if (!all[step].length) delete all[step];
  try { localStorage.setItem(VISUAL_FAVOURITES_KEY, JSON.stringify(all)); } catch (e) { /* Full or off: not kept. */ }
}
const VISUAL_ZOOM = '<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><circle cx="10.5" cy="10.5" r="6.5"/><path d="m15.5 15.5 5 5M10.5 7.5v6M7.5 10.5h6"/></svg>';
const VISUAL_STAR = '<svg viewBox="0 0 24 24" width="18" height="18" stroke="currentColor" stroke-width="2" stroke-linejoin="round" aria-hidden="true"><path d="m12 3 2.8 5.7 6.2.9-4.5 4.4 1.1 6.2L12 17.3 6.4 20.2l1.1-6.2L3 9.6l6.2-.9z"/></svg>';

// --- A song card's sample (Music): one plays at a time, its buttons showing pause while it does; closing the wizard
// stops it. The tile's button is an icon, the preview's says what it does.
const SAMPLE_PLAY = ICONS.play;
// The player made at the first sample played: a page that never plays one has none.
const wizardSample = { audio: null, card: null };
function playSample(card) {
  const again = card && wizardSample.card === card.id;
  stopSample();
  if (again || !card || !card.sound) return;
  if (!wizardSample.audio) {
    wizardSample.audio = new Audio();
    wizardSample.audio.addEventListener('ended', stopSample);
  }
  wizardSample.card = card.id;
  wizardSample.audio.src = card.sound;
  wizardSample.audio.play().catch(stopSample);
  paintSample();
}
function stopSample() {
  if (wizardSample.audio) wizardSample.audio.pause();
  wizardSample.card = null;
  paintSample();
}
function paintSample() {
  for (const button of document.querySelectorAll('#visualGrid [data-listen], #visualPreviewPicture [data-listen]')) {
    const on = button.dataset.listen === wizardSample.card;
    if (button.classList.contains('icon-btn')) button.innerHTML = on ? ICONS.pause : SAMPLE_PLAY;
    else button.textContent = on ? 'Stop sample' : 'Play sample';
    button.classList.toggle('on', on);
  }
}

const visualSelects = (side, step) => [...$(`${side}VisualBox`).querySelectorAll(step ? `select[data-visual="${step}"]` : 'select[data-visual]')];
// The wizard's steps: the prompt's (core/visuals.py), then the LoRA step where the workflow has a LoRA to pick.
// The steps the subject picked leaves out: framing of a landscape, the lens of a pattern.
function visualSkips(side) {
  const id = (side === visualWizard.side && visualWizard.draft.subject || [])[0];
  const subject = id && (VISUAL_STEPS[side].find(s => s.name === 'subject') || { cards: [] }).cards.find(c => c.id === id);
  return (subject && subject.skips) || [];
}
const wizardSteps = side => [...VISUAL_STEPS[side].filter(s => !visualSkips(side).includes(s.name)),
  ...(side === visualWizard.side && visualWizard.loraStep ? [visualWizard.loraStep] : [])];
const visualStep = (side, name) => wizardSteps(side).find(s => s.name === name);
const visualCard = (side, step, id) => ((visualStep(side, step) || {}).cards || []).find(c => c.id === id);
// {step: [ids]}: only the steps with a pick.
function visualPicked(side) {
  const picked = {};
  for (const step of VISUAL_STEPS[side]) {
    const ids = [...new Set(visualSelects(side, step.name).map(select => select.value).filter(Boolean))];
    if (ids.length) picked[step.name] = ids;
  }
  return picked;
}
// The sample set to show: the chosen workflow's model family's, where it has one (core/visuals.py DEFAULT_SET).
function visualSet(side) {
  const w = typeof sideWorkflows === 'function' ? sideWorkflows(side).find(w => w.name === currentWorkflow(side)) : null;
  return (w && w.family) || '';
}
// A card's sample, or null before it has one: of the subject picked where one is made with it, else the person's; from
// the chosen workflow's model's set where it's made, else the default set's. { src, family, own: from the chosen set }.
function visualPicture(stepName, card, side) {
  const made = card.made;
  if (!made) return null;
  const picked = (visualWizard.draft.subject || [])[0];
  const want = picked;
  const subject = made[want] ? want : made[VISUAL_DEFAULT_SUBJECT] ? VISUAL_DEFAULT_SUBJECT : Object.keys(made)[0];
  const families = made[subject], set = visualSet(side), family = families.includes(set) ? set : families[0];
  const file = `${stepName}-${card.id}${subject === VISUAL_DEFAULT_SUBJECT ? '' : `~${subject}`}.webp`;
  return { src: `/static/visuals/${encodeURIComponent(family)}/${encodeURIComponent(file)}`, family, own: !set || families.includes(set) };
}
// The realism LoRA on in the side's workflow options, its file name, or ''. While the wizard has a LoRA step, its main
// LoRA is the one picked there.
function visualRealism(side) {
  const form = $(VISUAL_FORMS[side]), pattern = new RegExp(PANEL_CONFIG.visual_realism || '$^', 'i');
  const switched = form.querySelector('input[type=checkbox][name="opt_lora"]'), name = form.querySelector('[name="opt_lora_name"]');
  const names = side === visualWizard.side && visualWizard.loraStep ? [...(visualWizard.draft.lora || [])]
    : (!switched || switched.checked) && name && !name.disabled ? [name.value] : [];
  try {
    const stack = form.querySelector('[name="opt_additional_loras"]');
    names.push(...JSON.parse((stack && stack.value) || '[]').filter(row => row && row.on).map(row => row.name));
  } catch (e) { /* An unreadable stack is said where it's shown (workflow-options.js). */ }
  return names.find(n => n && pattern.test(n.split(/[\\/]/).pop())) || '';
}
// --- The LoRA step ---
const loraKey = name => String(name || '').replace(/\\/g, '/').split('/').pop().replace(/\.safetensors$/i, '').toLowerCase();
// The field itself: a switch's hidden "0" comes first under the same name, only there for the form (workflow-options.js).
const loraField = (side, name) => $(VISUAL_FORMS[side]).querySelector(`[name="opt_${name}"]:not([type=hidden])`);
// The workflow's LoRA picker as a step, its cards the LoRAs it offers here, or null.
function visualLoraStep(side) {
  const select = loraField(side, 'lora_name');
  if (!select || select.disabled || select.tagName !== 'SELECT') return null;
  const cards = [...select.options].filter(o => o.value && !o.disabled).map(o => {
    const range = preferredRange(o.value);
    return { id: o.value, label: o.textContent.trim() || o.value, lora: true, range,
             words: range ? `Strength ${range} for this LoRA.` : 'Its strength range is not known yet.' };
  });
  return cards.length ? { name: 'lora', heading: 'LoRA', short: 'LoRA', most: 1, lora: true, cards } : null;
}
// A LoRA's samples, at the bottom and top of the range it's held to, of those made: [[strength, src], ...], or [].
function loraSamples(card, side) {
  const sets = PANEL_CONFIG.visual_loras || {}, want = visualSet(side), plain = loraKey(card.id);
  const key = plain;
  const set = (sets[want] || {})[key] ? want : Object.keys(sets).find(family => (sets[family] || {})[key]);
  if (!set) return [];
  const made = sets[set][key], [low, high] = rangeBounds(card.range) || [made[0], made[made.length - 1]];
  const nearest = to => made.reduce((best, s) => Math.abs(s - to) < Math.abs(best - to) ? s : best, made[0]);
  return [...new Set([nearest(low), nearest(high)])].map(strength => [strength,
    `/static/visuals/${encodeURIComponent(set)}/${encodeURIComponent(`lora-${key}@${strength}.webp`)}`]);
}
const loraThumb = (card, side, lazy = true) => {
  const made = loraSamples(card, side);
  return made.length
    ? `<span class="visual-thumb-pair">${made.map(([strength, src]) => `<span class="visual-thumb-half"><img src="${src}" alt=""${lazy ? ' loading="lazy" decoding="async"' : ''}><span class="visual-strength">${strength}</span></span>`).join('')}</span>`
    : '';
};
const pickedLabel = (side, step, ids) => ids.map(id => (visualCard(side, step, id) || {}).label).filter(Boolean).join(' + ');

// --- By Prompt: the wand in the side's colour while anything is picked, and the picks as chips under the line ---
function paintVisual(side) {
  const picked = visualPicked(side), summary = $(`${side}VisualSummary`);
  $(`${side}VisualBox`).classList.toggle('on', Object.keys(picked).length > 0);
  summary.innerHTML = VISUAL_STEPS[side].filter(step => picked[step.name]).map(step =>
    `<button type="button" class="variety-chip on" data-visual-step="${esc(step.name)}" title="${esc(step.heading)}">${esc(pickedLabel(side, step.name, picked[step.name]))}</button>`).join('');
  summary.hidden = !summary.innerHTML;
}

// A prompt that already has the look written into it (a picture or clip made again from its own prompt, word for word):
// the picks are set aside, so the look isn't added a second time. Returns them, for the brief (restoreVisual).
function setVisualAside(side) {
  const was = {};
  for (const select of visualSelects(side)) { was[select.name] = select.value; select.value = ''; }
  return was;
}
function restoreVisual(side, was) {
  for (const select of visualSelects(side)) if (select.name in was) select.value = was[select.name];
}

// --- The wizard ---
function openVisual(side, stepName = null) {
  visualWizard.side = side;
  visualWizard.draft = visualPicked(side);
  visualWizard.loraStep = visualLoraStep(side);
  const loraOn = loraField(side, 'lora'), loraName = loraField(side, 'lora_name');
  if (visualWizard.loraStep && (!loraOn || loraOn.type !== 'checkbox' || loraOn.checked) && visualCard(side, 'lora', loraName.value)) {
    visualWizard.draft.lora = [loraName.value];
  }
  visualWizard.had = Object.keys(visualWizard.draft).length > 0;
  const steps = wizardSteps(side);
  visualWizard.step = Math.max(0, stepName ? steps.findIndex(s => s.name === stepName) : 0);
  // The kinds start folded, so all of them show at once: only those holding a pick are open.
  visualWizard.openKinds = new Set(steps.map(step => `${step.name}:favourites`));
  for (const step of steps) for (const id of visualWizard.draft[step.name] || []) {
    const card = visualCard(side, step.name, id);
    if (card && card.kind) visualWizard.openKinds.add(`${step.name}:${card.kind}`);
  }
  $('visualGlider').dataset.place = '';
  drawVisual();
  $('visualWizard').showModal();
  markVisual();
  freshVisualSamples(side);
}
// The samples made since the page loaded (they're rendered for hours, and the phone app stays open): asked for as it
// opens, and drawn again where any came.
async function freshVisualSamples(side) {
  let fresh;
  try { fresh = await (await fetch('/visual-samples')).json(); } catch { return; }
  if (!fresh || !fresh.made) return;
  const before = JSON.stringify([PANEL_CONFIG.visual_loras, VISUAL_STEPS]);
  PANEL_CONFIG.visual_loras = fresh.loras;
  PANEL_CONFIG.visual_sets = fresh.sets;
  for (const [stepSide, steps] of Object.entries(VISUAL_STEPS)) for (const step of steps) for (const card of step.cards) {
    const made = ((fresh.made[stepSide] || {})[step.name] || {})[card.id];
    if (made && Object.keys(made).length) card.made = made; else delete card.made;
  }
  if (JSON.stringify([PANEL_CONFIG.visual_loras, VISUAL_STEPS]) !== before && $('visualWizard').open && visualWizard.side === side) {
    const body = $('visualBody'), at = body.scrollTop;
    drawVisual();
    body.scrollTop = at;
  }
}
function drawVisual() {
  const { side } = visualWizard, steps = wizardSteps(side), step = steps[visualWizard.step];
  const set = visualSet(side), realism = visualRealism(side);
  $('visualTitle').textContent = VISUAL_TITLES[side];
  // The steps along the top, as the page's sections are: any can be gone to at once.
  const nav = $('visualSteps');
  for (const link of nav.querySelectorAll('a')) link.remove();
  nav.insertAdjacentHTML('beforeend', steps.map((s, index) =>
    `<a href="#" role="tab" data-page="generate" data-step-index="${index}" aria-label="${esc(s.heading)}">${esc(s.short)}</a>`).join(''));
  const tile = card => {
    const picture = card.lora ? null : visualPicture(step.name, card, side);
    const thumb = card.lora ? loraThumb(card, side) || `<span class="visual-words">${esc(card.words)}</span>` : picture
      ? `<img src="${picture.src}" alt="" loading="lazy" decoding="async">`
      : `<span class="visual-words">${esc(card.words)}</span>`;
    const fights = realism && card.drawn ? ' fights' : '';
    const starred = favourites.includes(card.id);
    return `<div class="visual-tile${card.lora ? ' lora' : ''}"><button type="button" class="visual-card${fights}${card.lora ? ' lora' : ''}" role="option" data-card="${esc(card.id)}" title="${esc(card.words)}"><span class="visual-thumb">${thumb}<span class="visual-order" hidden></span></span><span class="visual-name">${esc(card.label)}</span></button>`
      + `<button type="button" class="btn icon-btn visual-star${starred ? ' on' : ''}" data-star="${esc(card.id)}" aria-pressed="${starred}" aria-label="${starred ? 'Unfavourite' : 'Favourite'} ${esc(card.label)}" title="${starred ? 'Remove from favourites' : 'Favourite'}">${VISUAL_STAR}</button>`
      + `<span class="visual-tile-over">${card.sound ? `<button type="button" class="btn icon-btn visual-listen" data-listen="${esc(card.id)}" aria-label="Play the sample of ${esc(card.label)}" title="Play the sample">${SAMPLE_PLAY}</button>` : ''}<button type="button" class="btn icon-btn visual-zoom" data-zoom="${esc(card.id)}" aria-label="Look closer at ${esc(card.label)}" title="Look closer">${VISUAL_ZOOM}</button></span></div>`;
  };
  // A header that folds, its count by its name and what's picked in it.
  const group = (title, cards, key) => `<details class="section visual-group" data-kind="${esc(key)}"${visualWizard.openKinds.has(key) ? ' open' : ''}><summary class="section-title"><span>${esc(title)} <span class="visual-group-count">${cards.length}</span><span class="visual-group-pick"></span></span></summary><div class="visual-grid${step.lora ? ' lora' : ''}">${cards.map(tile).join('')}</div></details>`;
  // In a header a kind, each folding open to its grid; a step without kinds is short enough for one grid.
  const shown = step.cards;
  // Favourites first, in the order starred, as well as in their own kind.
  const favourites = visualFavourites()[step.name] || [];
  const starred = favourites.map(id => shown.find(card => card.id === id)).filter(Boolean);
  const body = (starred.length ? group('Favourites', starred, `${step.name}:favourites`) : '') + (step.kinds
    ? step.kinds.filter(kind => shown.some(card => card.kind === kind)).map(kind => group(kind, shown.filter(card => card.kind === kind), `${step.name}:${kind}`)).join('')
    : `<div class="visual-grid${step.lora ? ' lora' : ''}">${shown.map(tile).join('')}</div>`);
  $('visualGrid').innerHTML = body;
  const drawn = realism && step.cards.some(card => card.drawn);
  $('visualWarn').textContent = drawn ? `${realism.split(/[\\/]/).pop().replace(/\.safetensors$/i, '')} is on: it pulls drawn and painted styles towards a photo, so those are dimmed.` : '';
  $('visualWarn').hidden = !drawn;
  for (const group of $('visualGrid').querySelectorAll('.visual-group')) {
    group.addEventListener('toggle', () => { visualWizard.openKinds[group.open ? 'add' : 'delete'](group.dataset.kind); stuckVisual(); });
  }
  markVisual();
  stuckVisual();
}
// An open header pinned at the top: the fade over the cards' top edge starts under it, so it stays clear and the
// cards scrolling up under it are what fade.
function stuckVisual() {
  const body = $('visualBody'), top = body.getBoundingClientRect().top;
  const pinned = body.scrollTop > 0 && [...body.querySelectorAll('.visual-group[open] > summary')].find(summary => {
    const at = summary.getBoundingClientRect();
    return at.top <= top + 1 && summary.parentElement.getBoundingClientRect().bottom > at.bottom + 1;
  });
  body.classList.toggle('stuck', !!pinned);
  body.style.setProperty('--stuck', pinned ? `${pinned.offsetHeight}px` : '0px');
}
// What's picked, shown without drawing the cards again: the steps, the cards (a blend numbered in its order) and the
// header of each pick's kind.
function markVisual() {
  const { side, draft } = visualWizard, steps = wizardSteps(side), step = steps[visualWizard.step];
  const chosen = draft[step.name] || [];
  const links = [...$('visualSteps').querySelectorAll('a')];
  links.forEach((link, index) => {
    link.classList.toggle('active', index === visualWizard.step);
    link.classList.toggle('picked', !!(draft[steps[index].name] || []).length);
    link.setAttribute('aria-selected', String(index === visualWizard.step));
    link.title = pickedLabel(side, steps[index].name, draft[steps[index].name] || []) || steps[index].heading;
  });
  placeUnderline($('visualGlider'), links[visualWizard.step], $('visualSteps'));
  // The bar scrolls sideways to keep the step shown in the middle of it.
  const nav = $('visualSteps'), here = links[visualWizard.step];
  if (here && nav.scrollWidth > nav.clientWidth) {
    nav.scrollTo({ left: here.offsetLeft - (nav.clientWidth - here.offsetWidth) / 2, behavior: $('visualWizard').open ? 'smooth' : 'auto' });
  }
  for (const card of $('visualGrid').querySelectorAll('[data-card]')) {
    const at = chosen.indexOf(card.dataset.card);
    card.classList.toggle('on', at >= 0);
    card.setAttribute('aria-selected', String(at >= 0));
    const order = card.querySelector('.visual-order');
    if (order) { order.hidden = !(step.most > 1 && at >= 0); order.textContent = at + 1; }
  }
  for (const group of $('visualGrid').querySelectorAll('.visual-group')) {
    const inIt = chosen.map(id => visualCard(side, step.name, id)).filter(card => card && `${step.name}:${card.kind}` === group.dataset.kind);
    group.querySelector('.visual-group-pick').textContent = inIt.length ? ` · ${inIt.map(card => card.label).join(' + ')}` : '';
  }
  $('visualNote').textContent = step.lora ? 'The workflow\'s own LoRA, set on Save. Each shows it at the lowest and highest strength of its range.' : step.note || '';
  $('visualNote').hidden = !$('visualNote').textContent;
  // What's picked, every step's, as a small bar over the foot: each a chip of its sample small and its name, the open
  // step's lit, and an x that takes it out on a second tap (output.js secondTap).
  const picks = steps.flatMap(s => (draft[s.name] || []).map(id => [s, visualCard(side, s.name, id)])).filter(([, card]) => card);
  $('visualPicks').innerHTML = picks.map(([s, card]) => {
    const picture = card.lora && loraSamples(card, side).length ? loraSamples(card, side).pop()[1] : (visualPicture(s.name, card, side) || {}).src;
    const what = `${s.heading}: ${card.label}`;
    return `<span class="visual-pick${s.name === step.name ? ' here' : ''}" role="listitem" data-step-at="${steps.indexOf(s)}">`
      + `<button type="button" class="visual-pick-open" data-pick-step="${esc(card.lora ? 'lora' : s.name)}" data-pick="${esc(card.id)}" title="${esc(what)}" aria-label="${esc(what)}">`
      + `${picture ? `<img src="${picture}" alt="">` : ''}<span class="visual-pick-name">${esc(card.label)}</span></button>`
      + `<button type="button" class="btn icon-btn visual-pick-remove" data-unpick-step="${esc(s.name)}" data-unpick="${esc(card.id)}" aria-label="Remove ${esc(what)}" title="Remove (tap twice)">${VISUAL_REMOVE}</button></span>`;
  }).join('');
  $('visualPicks').hidden = !picks.length;
  // The bar goes along with the steps: the open step's picks in the middle of it, or where they'd be, between the
  // steps before and after it, while it has none.
  const bar = $('visualPicks'), chips = [...bar.children];
  if (chips.length && bar.scrollWidth > bar.clientWidth) {
    const mine = chips.filter(chip => +chip.dataset.stepAt === visualWizard.step);
    const after = chips.find(chip => +chip.dataset.stepAt > visualWizard.step);
    const left = mine.length ? mine[0].offsetLeft : after ? after.offsetLeft : bar.scrollWidth;
    const width = mine.length ? mine[mine.length - 1].offsetLeft + mine[mine.length - 1].offsetWidth - left : 0;
    bar.scrollTo({ left: left - (bar.clientWidth - width) / 2, behavior: $('visualWizard').open ? 'smooth' : 'auto' });
  }
  // Nothing picked and nothing to take back: nothing to save.
  $('visualSave').disabled = !picks.length && !visualWizard.had;
  $('visualClear').disabled = !picks.length;
  paintVisualTry();
}
// A card's preview, from the bar or its magnifier: its sample big, what it adds to the prompt, and picking it or
// taking it out.
function previewVisual(stepName, id) {
  const step = visualStep(visualWizard.side, stepName), card = visualCard(visualWizard.side, stepName, id);
  if (!card) return;
  visualWizard.previewing = [stepName, id];
  const picked = (visualWizard.draft[stepName] || []).includes(id);
  $('visualPreviewPick').hidden = false;
  $('visualPreviewPick').textContent = picked ? 'Remove' : 'Select';
  $('visualPreviewPick').className = picked ? 'btn' : 'btn primary';
  $('visualPreviewTitle').textContent = `${step.heading} · ${card.label}`;
  const picture = card.lora ? null : visualPicture(stepName, card, visualWizard.side);
  $('visualPreviewPicture').classList.toggle('pair', !!card.lora);
  showPreviewPicture(card.lora
    ? loraThumb(card, visualWizard.side, false) || `<span class="visual-words">No samples yet: scripts/make_visual_samples.py --loras makes them.</span>`
    : picture
    ? `<img src="${picture.src}" alt="${esc(card.label)}">`
    : visualWizard.side === 'music'
    ? (card.sound ? `<button type="button" class="btn" data-listen="${esc(card.id)}">Play sample</button>`
      : `<span class="visual-words">No sample yet: scripts/make_music_samples.py makes them.</span>`)
    : `<span class="visual-words">No sample picture yet: scripts/make_visual_samples.py makes them.</span>`);
  $('visualPreviewWords').textContent = card.words;
  // Whose sample it is: another model's, where the chosen one has none of its own, can look quite different.
  const madeWith = picture ? (PANEL_CONFIG.visual_sets || {})[picture.family] || picture.family : '';
  $('visualPreviewSet').textContent = madeWith ? `Sample made with ${madeWith}${picture.own ? '' : ', not the chosen model'}.` : '';
  $('visualPreviewSet').hidden = !madeWith;
  $('visualPreview').showModal();
}
// --- The preview's picture, zoomed: pinched around your fingers (up to 5x), dragged about once zoomed, a double tap in
// to 2.5x where you tapped or back out, and a laptop's trackpad pinch. Each picture starts at its own size. The
// picture sits in a layer of its own that moves, so a LoRA's pair zooms as one. As the viewer's (gallery.js), whose
// zoom is its own picture's.
const PREVIEW_MOST_ZOOM = 5, PREVIEW_TAP_ZOOM = 2.5;
const previewZoom = { s: 1, x: 0, y: 0, pinch: null, drag: null, tap: null };
function showPreviewPicture(html) {
  $('visualPreviewPicture').innerHTML = `<div class="visual-zoom-layer">${html}</div>`;
  Object.assign(previewZoom, { s: 1, x: 0, y: 0, pinch: null, drag: null, tap: null });
  $('visualPreviewPicture').classList.remove('zoomed');
}
// Zoomed in, the picture still fills its frame: an edge stops at the frame's edge.
function paintPreviewZoom(ease = false) {
  const frame = $('visualPreviewPicture'), layer = frame.firstElementChild, z = previewZoom;
  if (!layer) return;
  const roomX = frame.clientWidth * (z.s - 1) / 2, roomY = frame.clientHeight * (z.s - 1) / 2;
  z.x = Math.min(roomX, Math.max(-roomX, z.x));
  z.y = Math.min(roomY, Math.max(-roomY, z.y));
  layer.classList.toggle('easing', ease);
  layer.style.transform = z.s > 1 ? `translate(${z.x}px, ${z.y}px) scale(${z.s})` : '';
  frame.classList.toggle('zoomed', z.s > 1);
}
// To scale s around the screen point m, from where it was (s0, t0): the point under m stays under it.
function zoomPreviewAround(s, m, s0 = previewZoom.s, t0 = previewZoom) {
  const box = $('visualPreviewPicture').getBoundingClientRect(), c = { x: box.left + box.width / 2, y: box.top + box.height / 2 };
  const next = Math.min(PREVIEW_MOST_ZOOM, Math.max(1, s));
  const x = m.x - c.x - (next / s0) * (m.x - c.x - t0.x), y = m.y - c.y - (next / s0) * (m.y - c.y - t0.y);
  Object.assign(previewZoom, next === 1 ? { s: 1, x: 0, y: 0 } : { s: next, x, y });
}
const previewMid = (a, b) => ({ x: (a.clientX + b.clientX) / 2, y: (a.clientY + b.clientY) / 2 });
const previewApart = (a, b) => Math.hypot(a.clientX - b.clientX, a.clientY - b.clientY) || 1;
function togglePreviewZoom(at) {
  if (previewZoom.s > 1) Object.assign(previewZoom, { s: 1, x: 0, y: 0 });
  else zoomPreviewAround(PREVIEW_TAP_ZOOM, at);
  paintPreviewZoom(true);
}
$('visualPreviewPicture').addEventListener('touchstart', e => {
  const z = previewZoom;
  if (e.touches.length === 2) {
    e.preventDefault();
    z.pinch = { dist: previewApart(e.touches[0], e.touches[1]), mid: previewMid(e.touches[0], e.touches[1]), s: z.s, at: { x: z.x, y: z.y } };
    z.drag = null;
  } else if (e.touches.length === 1 && z.s > 1) {
    z.drag = { x: e.touches[0].clientX - z.x, y: e.touches[0].clientY - z.y };
  }
}, { passive: false });
$('visualPreviewPicture').addEventListener('touchmove', e => {
  const z = previewZoom;
  if (z.pinch && e.touches.length === 2) {
    e.preventDefault();
    // From where the pinch started: the point first between your fingers stays between them as they move.
    const { pinch } = z, m = previewMid(e.touches[0], e.touches[1]);
    zoomPreviewAround(pinch.s * previewApart(e.touches[0], e.touches[1]) / pinch.dist, m, pinch.s,
      { x: pinch.at.x + m.x - pinch.mid.x, y: pinch.at.y + m.y - pinch.mid.y });
    paintPreviewZoom();
  } else if (z.drag && e.touches.length === 1) {
    e.preventDefault();
    z.x = e.touches[0].clientX - z.drag.x;
    z.y = e.touches[0].clientY - z.drag.y;
    paintPreviewZoom();
  }
}, { passive: false });
$('visualPreviewPicture').addEventListener('touchcancel', () => { previewZoom.pinch = previewZoom.drag = null; });
$('visualPreviewPicture').addEventListener('touchend', e => {
  const z = previewZoom;
  if (e.touches.length < 2) z.pinch = null;
  if (!e.touches.length) z.drag = null;
  if (e.touches.length || e.changedTouches.length !== 1) return;
  const touch = e.changedTouches[0], now = Date.now();
  if (z.tap && now - z.tap.at < 300 && Math.hypot(touch.clientX - z.tap.x, touch.clientY - z.tap.y) < 30) {
    z.tap = null;
    e.preventDefault();
    togglePreviewZoom({ x: touch.clientX, y: touch.clientY });
  } else z.tap = { at: now, x: touch.clientX, y: touch.clientY };
});
// A mouse: a double click in or out, a drag about; a trackpad's pinch comes as a wheel with Ctrl held.
$('visualPreviewPicture').addEventListener('dblclick', e => togglePreviewZoom({ x: e.clientX, y: e.clientY }));
$('visualPreviewPicture').addEventListener('wheel', e => {
  if (!e.ctrlKey) return;
  e.preventDefault();
  zoomPreviewAround(previewZoom.s * Math.exp(-e.deltaY / 100), { x: e.clientX, y: e.clientY });
  paintPreviewZoom();
}, { passive: false });
$('visualPreviewPicture').addEventListener('mousedown', e => {
  if (previewZoom.s <= 1 || e.button !== 0) return;
  e.preventDefault();
  const from = { x: e.clientX - previewZoom.x, y: e.clientY - previewZoom.y };
  const move = m => { previewZoom.x = m.clientX - from.x; previewZoom.y = m.clientY - from.y; paintPreviewZoom(); };
  const up = () => { window.removeEventListener('mousemove', move); window.removeEventListener('mouseup', up); };
  window.addEventListener('mousemove', move);
  window.addEventListener('mouseup', up);
});
// A step comes in as Settings' page animation does (navigation.js turnPage), from the side it was gone to.
function turnVisual(dir) {
  const box = $('visualWizard');
  box.dataset.pageAnim = SETTINGS.page_animation || 'push';
  box.style.setProperty('--page-dir', String(dir < 0 ? -1 : 1));
  box.style.setProperty('--page-time', PAGE_TIMES[SETTINGS.page_speed] || PAGE_TIMES.normal);
  box.classList.remove('page-turn');
  void box.offsetWidth;
  box.classList.add('page-turn');
}
function goVisualStep(index) {
  const last = wizardSteps(visualWizard.side).length - 1, to = Math.max(0, Math.min(last, index));
  if (to === visualWizard.step) return;
  turnVisual(to - visualWizard.step);
  visualWizard.step = to;
  drawVisual();
  $('visualBody').scrollTop = 0;
}
// Save: the picks into the form, a blend's into its step's fields in order, and any not picked left empty, so they
// send nothing. A Variety chip a pick settles (its style, framing, angle or lighting) can't also be set to vary: it's
// set to stay the same, as the writer is told it does.
function saveVisual() {
  const { side, draft } = visualWizard, form = $(VISUAL_FORMS[side]), skipped = visualSkips(side);
  let changed = null;
  for (const step of VISUAL_STEPS[side]) {
    visualSelects(side, step.name).forEach((select, slot) => {
      // A step the subject leaves out sends nothing, whatever was picked in it before.
      const value = skipped.includes(step.name) ? '' : (draft[step.name] || [])[slot] || '';
      if (select.value !== value) { select.value = value; changed = select; }
    });
    const chip = step.chip && (draft[step.name] || []).length && form.elements[`chip_${step.chip}`];
    if (chip && chip.value === 'vary') { chip.value = 'keep'; changed = chip; }
  }
  changed = saveVisualLora(side) || changed;
  paintVisual(side);
  if (changed) changed.dispatchEvent(new Event('change', { bubbles: true }));
  $('visualWizard').close();
}

// The LoRA picked into the workflow's options: switched on with it, its strength brought within its range (the middle
// of it, from outside); none picked, switched off. The field it changed, or null.
function saveVisualLora(side) {
  if (!visualWizard.loraStep) return null;
  const [name] = visualWizard.draft.lora || [];
  const on = loraField(side, 'lora'), select = loraField(side, 'lora_name'), strength = loraField(side, 'lora_strength');
  let changed = null;
  if (on && on.type === 'checkbox' && on.checked !== !!name) { on.checked = !!name; changed = on; }
  if (!name) return changed;
  if (select.value !== name) { select.value = name; changed = select; }
  const bounds = rangeBounds(preferredRange(name)), now = Number(strength && strength.value);
  if (strength && bounds && !(now >= bounds[0] && now <= bounds[1])) {
    strength.value = String(Math.round((bounds[0] + bounds[1]) / 2 * 100) / 100);
    changed = strength;
  }
  return changed;
}

// --- Generate preview: one image of the prompt with the look as picked, ahead of the queue ---
// { job, sig (what was picked for it), run (once made), state: sending, queued, running, done, failed, error }.
let visualTry = null;
// What a preview is of: the picks and the LoRA. Another pick, and the button offers a new one.
const visualSig = () => JSON.stringify([visualWizard.side, visualWizard.draft, visualSkips(visualWizard.side)]);
// The side's form as Save would leave it, sent as one image: its look and LoRA the wizard's, no comparison.
function visualTryForm() {
  const side = visualWizard.side, draft = visualWizard.draft, skipped = visualSkips(side);
  const form = new FormData($(VISUAL_FORMS[side]));
  for (const step of VISUAL_STEPS[side]) {
    step.fields.forEach((field, slot) => form.set(field, skipped.includes(step.name) ? '' : (draft[step.name] || [])[slot] || ''));
  }
  if (visualWizard.loraStep) {
    const [name] = draft.lora || [];
    form.set('opt_lora', name ? '1' : '0');
    if (name) {
      form.set('opt_lora_name', name);
      const bounds = rangeBounds(preferredRange(name)), now = Number(form.get('opt_lora_strength'));
      if (bounds && !(now >= bounds[0] && now <= bounds[1])) form.set('opt_lora_strength', String(Math.round((bounds[0] + bounds[1]) / 2 * 100) / 100));
    }
  }
  for (const key of [...new Set(form.keys())]) if (/(^|_)test(_|$)/.test(key)) form.delete(key);
  // Made, not stopped for a review of its prompt first (--plan-only) or after its first image: it's one picture to see.
  for (const key of ['review', 'try_first', 'start_later']) form.delete(key);
  form.set('count', '1');
  // Ahead of what waits while something runs; with nothing running, a plain Generate starts it now (queue_top would
  // put it on hold at the top instead: panel/jobs.py add).
  if (lastStatus && lastStatus.queue && lastStatus.queue.current) form.set('queue_top', '1');
  return form;
}
// The button as the preview stands: what it does next, and how far the run is, filled from the left as Status is.
function paintVisualTry() {
  const button = $('visualTry');
  button.hidden = visualWizard.side !== 'image';
  const stale = visualTry && visualTry.sig !== visualSig() && !['sending', 'queued', 'running'].includes(visualTry.state);
  const state = !visualTry || stale ? 'idle' : visualTry.state;
  const share = state === 'running' && runShare != null ? runShare : null;
  button.textContent = { idle: 'Generate preview', sending: 'Sending…', queued: 'Preview queued',
    running: share != null ? `Preview ${Math.round(share * 100)}%` : 'Making preview…', done: 'Open preview',
    failed: 'Preview failed', error: 'Preview failed' }[state];
  button.title = state === 'error' || state === 'failed' ? visualTry.note || 'It could not be made.' : 'One image of your prompt with this look, ahead of the queue';
  button.disabled = state === 'sending';
  button.classList.toggle('primary', state === 'done');
  button.classList.toggle('filling', state === 'running');
  button.style.setProperty('--fill', `${Math.round((share || 0) * 100)}%`);
}
// From each status: where its job is, and once done, the run it made.
function syncVisualTry(data) {
  if (!visualTry || !visualTry.job || ['done', 'failed', 'error'].includes(visualTry.state)) return paintVisualTry();
  const queue = data.queue || {}, job = visualTry.job;
  const ended = (queue.results || []).find(result => result.job_id === job);
  if (queue.current && queue.current.id === job) visualTry.state = 'running';
  else if ((queue.items || []).some(item => item.id === job)) visualTry.state = 'queued';
  else if (ended) {
    visualTry.state = ended.outcome === 'done' && ended.run_id ? 'done' : 'failed';
    visualTry.run = ended.run_id;
    visualTry.note = ended.note;
  }
  paintVisualTry();
}
async function sendVisualTry() {
  if (visualTry && visualTry.state === 'done' && visualTry.sig === visualSig()) return openVisualTry();
  if (visualTry && ['sending', 'queued', 'running'].includes(visualTry.state)) return;
  visualTry = { sig: visualSig(), state: 'sending' };
  paintVisualTry();
  const body = await postForm('/generate/image', visualTryForm(), () => {});
  if (!body.ok || !body.job) {
    visualTry = { ...visualTry, state: 'error', note: body.error || (body.continued ? 'It continued a stopped set instead.' : 'Could not start.') };
  } else {
    visualTry = { ...visualTry, job: body.job, state: body.queued ? 'queued' : 'running' };
    poll();
  }
  paintVisualTry();
}
// The preview over the wizard, in the box a pick's preview opens in: nothing there to remove.
function openVisualTry() {
  visualWizard.previewing = null;
  $('visualPreviewTitle').textContent = 'Preview';
  $('visualPreviewPicture').classList.remove('pair');
  showPreviewPicture(`<img src="/image-runs/${encodeURIComponent(visualTry.run)}/previews/1" alt="Preview">`);
  $('visualPreviewWords').textContent = 'One image of your prompt with this look. Save keeps the look; Generate makes the set.';
  $('visualPreviewSet').hidden = true;
  $('visualPreviewPick').hidden = true;
  $('visualPreview').showModal();
}
$('visualTry').addEventListener('click', sendVisualTry);

$('visualSteps').addEventListener('click', e => {
  const link = e.target.closest('[data-step-index]');
  if (!link) return;
  e.preventDefault();
  goVisualStep(Number(link.dataset.stepIndex));
});
$('visualGrid').addEventListener('click', e => {
  const star = e.target.closest('[data-star]');
  if (star) {
    // Starred or not, drawn again where it was: the Favourites header above it shifts what's under it.
    const body = $('visualBody'), at = body.scrollTop, before = body.scrollHeight;
    toggleVisualFavourite(wizardSteps(visualWizard.side)[visualWizard.step].name, star.dataset.star);
    drawVisual();
    body.scrollTop = at + body.scrollHeight - before;
    return;
  }
  const zoom = e.target.closest('[data-zoom]');
  if (zoom) { previewVisual(wizardSteps(visualWizard.side)[visualWizard.step].name, zoom.dataset.zoom); return; }
  const listen = e.target.closest('[data-listen]');
  if (listen) { playSample(visualCard(visualWizard.side, wizardSteps(visualWizard.side)[visualWizard.step].name, listen.dataset.listen)); return; }
  const card = e.target.closest('[data-card]');
  if (card) pickVisual(wizardSteps(visualWizard.side)[visualWizard.step].name, card.dataset.card);
});
// A card picked, or taken out where it's picked. False where a blend is full and takes no more.
function pickVisual(stepName, id) {
  const step = visualStep(visualWizard.side, stepName), ids = visualWizard.draft[step.name] || [];
  // A pick tapped again is taken out (as from the bar's preview); a blend full takes no more until one is.
  let next;
  const kindOf = other => (visualCard(visualWizard.side, step.name, other) || {}).slot;
  if (ids.includes(id)) next = ids.filter(other => other !== id);
  else if (step.most <= 1) next = [id];
  // One of each kind (a lens's focal length and its focus): another of a kind takes that one's place.
  else if (step.one_per_kind) next = [...ids.filter(other => kindOf(other) !== kindOf(id)), id];
  else if (ids.length < step.most) next = [...ids, id];
  else {
    // A blend full: its picks' numbers flash, and it takes no more until one is tapped out.
    $('visualGrid').classList.remove('full');
    void $('visualGrid').offsetWidth;
    $('visualGrid').classList.add('full');
    return false;
  }
  if (next.length) visualWizard.draft[step.name] = next;
  else delete visualWizard.draft[step.name];
  // Another subject leaves out other steps, and shows its own samples where they're made: the steps drawn again.
  if (step.name === 'subject') drawVisual();
  else markVisual();
  return true;
}
$('visualBody').addEventListener('scroll', stuckVisual, { passive: true });
$('visualClear').addEventListener('click', () => { visualWizard.draft = {}; markVisual(); });
// The bar: a chip opens its preview; its x takes it out on the second tap, the first turning it red.
const VISUAL_REMOVE = ICON_SVG('<path d="M6 6l12 12M18 6 6 18"/>');
$('visualPicks').addEventListener('click', e => {
  const remove = e.target.closest('[data-unpick]');
  if (remove) { if (secondTap(remove)) pickVisual(remove.dataset.unpickStep, remove.dataset.unpick); return; }
  const pick = e.target.closest('[data-pick]');
  if (pick) previewVisual(pick.dataset.pickStep, pick.dataset.pick);
});
$('visualPreviewClose').addEventListener('click', () => $('visualPreview').close());
$('visualPreviewPick').addEventListener('click', () => {
  const [step, id] = visualWizard.previewing || [];
  // A blend full: the preview stays, and the cards behind it flash the picks to take out first.
  if (pickVisual(step, id)) $('visualPreview').close();
});
$('visualClose').addEventListener('click', () => $('visualWizard').close());
$('visualWizard').addEventListener('close', stopSample);
$('visualPreviewPicture').addEventListener('click', e => {
  const listen = e.target.closest('[data-listen]'), [step] = visualWizard.previewing || [];
  if (listen && step) playSample(visualCard(visualWizard.side, step, listen.dataset.listen));
});
$('visualSave').addEventListener('click', saveVisual);
// The arrow keys go between steps too, where a finger would swipe.
$('visualWizard').addEventListener('keydown', e => {
  if ((e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') || /^(INPUT|SELECT|TEXTAREA)$/.test(e.target.tagName)) return;
  e.preventDefault();
  goVisualStep(visualWizard.step + (e.key === 'ArrowRight' ? 1 : -1));
});
// A swipe left or right goes to the next step or the one before, as one does between the page's sections: clearly
// sideways, far enough and quick, and not one that scrolled a row sideways, nor one on the picks' bar, which is
// scrolled even at its ends or when it all fits. Off with swiping off in Settings.
let visualSwipe = null;
$('visualWizard').addEventListener('touchstart', e => {
  visualSwipe = null;
  if (SETTINGS.page_swipe === false || e.touches.length !== 1 || e.target.closest('.visual-picks')) return;
  visualSwipe = { x: e.touches[0].clientX, y: e.touches[0].clientY, at: performance.now(), scrollers: sidewaysScrollers(e.target) };
}, { passive: true });
$('visualWizard').addEventListener('touchmove', e => { if (visualSwipe && e.touches.length !== 1) visualSwipe = null; }, { passive: true });
$('visualWizard').addEventListener('touchend', e => {
  const from = visualSwipe;
  visualSwipe = null;
  if (!from || !e.changedTouches.length) return;
  const dx = e.changedTouches[0].clientX - from.x, dy = e.changedTouches[0].clientY - from.y;
  if (Math.abs(dx) < 70 || Math.abs(dx) < Math.abs(dy) * 2 || performance.now() - from.at > 800) return;
  if (from.scrollers.some(([node, left]) => Math.abs(node.scrollLeft - left) > 1)) return;
  goVisualStep(visualWizard.step + (dx < 0 ? 1 : -1));
}, { passive: true });
$('visualWizard').addEventListener('touchcancel', () => { visualSwipe = null; }, { passive: true });
$('visualWizard').addEventListener('animationend', e => { if (e.target.classList.contains('visual-cards')) $('visualWizard').classList.remove('page-turn'); });

for (const side of Object.keys(VISUAL_FORMS)) {
  $(`${side}VisualBox`).querySelector('[data-visual-open]').addEventListener('click', () => openVisual(side));
  $(`${side}VisualSummary`).addEventListener('click', e => {
    const chip = e.target.closest('[data-visual-step]');
    if (chip) openVisual(side, chip.dataset.visualStep);
  });
  // Set by code too (a preset, a saved form, Run again): what shows follows the selects however they're set.
  for (const select of visualSelects(side)) {
    const own = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value');
    Object.defineProperty(select, 'value', { configurable: true, get() { return own.get.call(this); }, set(v) { own.set.call(this, v); paintVisual(side); } });
    select.addEventListener('change', () => paintVisual(side));
  }
  $(VISUAL_FORMS[side]).addEventListener('reset', () => setTimeout(() => paintVisual(side)));
  paintVisual(side);
}
