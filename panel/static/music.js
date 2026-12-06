// --- Music: its form, its workflows, and the songs it made (panel/music.py) ---
const MUSIC_STORE_KEY = 'gen-center.music.form';
let musicTakes = {}, musicEdits = {};

// A checkbox's hidden "0" (sent when it's unticked) isn't the form's value: the checkbox says it.
function isCheckboxShadow(el) {
  return el.type === 'hidden' && !!el.form.querySelector(`input[type=checkbox][name="${el.name}"]`);
}
// The form as you left it, per browser; the seed starts random each time, as on the other sides.
function saveMusicForm() {
  const data = {};
  for (const el of $('formMusic').elements) {
    if (!el.name || el.name === 'seed' || el.name.startsWith('opt_') || el.type === 'file' || isCheckboxShadow(el)) continue;
    data[el.name] = el.type === 'checkbox' ? (el.checked ? el.value : '0') : el.value;
  }
  try { draftWrite(MUSIC_STORE_KEY, JSON.stringify(data)); } catch (e) {}
}
function loadMusicForm() {
  let data = {};
  try { data = JSON.parse(draftRead(MUSIC_STORE_KEY)) || {}; } catch (e) {}
  for (const el of $('formMusic').elements) {
    if (!el.name || !(el.name in data) || el.name === 'workflow' || el.type === 'file' || isCheckboxShadow(el)) continue;  // The workflow once the list is in
    if (el.type === 'checkbox') { el.checked = data[el.name] === el.value; continue; }
    // A choice only if it's still offered: an LLM without its key, a local model since removed, aren't.
    if (el.tagName === 'SELECT' && ![...el.options].some(o => o.value === data[el.name] && !o.disabled)) continue;
    el.value = data[el.name];
  }
}
function rememberedMusicWorkflow() {
  try { return (JSON.parse(draftRead(MUSIC_STORE_KEY)) || {}).workflow || ''; } catch (e) { return ''; }
}

// The workflows saved in ComfyUI for Music: the list kept from last time at once, drawn again if a fresher one differs.
async function loadMusicWorkflows(fresh) {
  let data = fresh && Array.isArray(fresh.workflows) ? fresh : null;
  if (!data) try { data = await workflowList('music', loadMusicWorkflows); } catch (e) { return; }
  const select = $('musicWorkflow');
  const key = JSON.stringify(data);
  if (select.dataset.key === key) return;
  const wanted = select.dataset.key ? select.value : startingWorkflow('music', rememberedMusicWorkflow);
  select.dataset.key = key;
  select.innerHTML = data.workflows.length
    ? data.workflows.map(w => `<option value="${esc(w.name)}">${esc(w.label)}</option>`).join('')
    : `<option value="">${data.online ? 'None saved: save one as music_<name> in ComfyUI' : 'Yours appear once ComfyUI is on'}</option>`;
  if (data.workflows.some(w => w.name === wanted)) select.value = wanted;
  musicTakes = Object.fromEntries(data.workflows.map(w => [w.name, w.takes || {}]));
  musicEdits = Object.fromEntries(data.workflows.map(w => [w.name, w.edits || []]));
  syncMusicForm();
}
$('musicWorkflow').addEventListener('focus', () => loadMusicWorkflows());

// What Style and Lyrics are for, by who writes the song: as typed (Exact), or the LLM from them (pipelines/music/writer.py).
const MUSIC_WORDS = {
  direct: { style: 'Style', styleHint: $('musicStyleHint').textContent, stylePlaceholder: $('musicStyle').placeholder,
    lyricsHint: $('musicLyricsHint').textContent, lyricsPlaceholder: $('musicLyrics').placeholder },
  llm: { style: 'Idea',
    styleHint: 'What the song is about and how it should sound, in your own words. The LLM writes its style and lyrics '
      + 'from it: once for the run, each song a take of it, or with Variety, a song each. Left empty, it picks a song itself.',
    stylePlaceholder: 'e.g. A summer road trip with old friends, upbeat indie pop. Empty: the LLM picks',
    lyricsHint: 'Optional. Typed here, they are sung word for word and the LLM writes only the title and style. Left empty, '
      + 'it writes them to fit the length.',
    lyricsPlaceholder: 'Empty: the LLM writes them' },
};
// Who writes the song: the LLM's pickers with the LLM, and what Style and Lyrics are for. Variety only where the LLM
// writes several songs: with Exact, they're takes of your words.
function syncMusicWriter() {
  const direct = $('musicPromptMode').value === 'direct', words = MUSIC_WORDS[direct ? 'direct' : 'llm'];
  $('musicVarietyBox').hidden = direct || (+$('musicCount').value || 1) < 2;
  for (const field of $('musicVarietyBox').querySelectorAll('select')) field.disabled = $('musicVarietyBox').hidden;
  $('musicLlmBox').classList.toggle('hidden', direct);
  $('musicLocalModelBox').hidden = direct || $('musicLlm').value !== 'local';
  $('musicLocalModel').disabled = $('musicLocalModelBox').hidden;
  document.querySelector('label[for="musicStyle"]').textContent = words.style;
  $('musicStyleHint').textContent = words.styleHint;
  $('musicStyle').placeholder = words.stylePlaceholder;
  $('musicLyricsHint').textContent = words.lyricsHint;
  $('musicLyrics').placeholder = words.lyricsPlaceholder;
}
// --- A song from a source: a link or a file uploaded, what to make from it, and the part (panel/music.py source_flags) ---
const SOURCE_PART_HINTS = {
  match: 'Where the part starts and ends, as m:ss. The songs are as long as the part; without an end, it goes to the end '
    + 'of the recording (at most 6 minutes).',
  keeps: 'Where the part starts and ends, as m:ss. The song is as long as the part; without an end, it goes on for Length.',
  reference: 'The part whose sound the new song takes, as m:ss; without an end, it goes on for Length. The song is as long as Length.',
};
function syncMusicSource() {
  const file = $('musicSourceFile').value, given = !!(file || $('musicSource').value.trim());
  $('musicSource').disabled = !!file;
  $('musicSourceUpload').hidden = !!file;
  $('musicSourceChosen').hidden = !file;
  $('musicSourceName').textContent = file ? `Uploaded: ${$('musicSourceLabel').value || file}` : '';
  $('musicSourceBox').hidden = !given;
  // What this workflow's model can make: the rest stay listed, greyed out with the model they need.
  const known = $('musicWorkflow').value in musicEdits, can = musicEdits[$('musicWorkflow').value] || [];
  const about = option => (option && option.dataset) || {};
  for (const option of $('musicEdit').options) {
    option.disabled = known && !can.includes(option.value);
    if (about(option).label) option.textContent = option.disabled ? `${about(option).label} (needs ${about(option).model})` : about(option).label;
  }
  const chosen = $('musicEdit').selectedOptions[0];
  if (chosen && chosen.disabled) {
    const first = [...$('musicEdit').options].find(option => !option.disabled);
    if (first) $('musicEdit').value = first.value;
  }
  const edit = $('musicEdit').selectedOptions[0];
  $('musicEditHint').textContent = about(edit).hint || '';
  // As long as the source: Length doesn't apply.
  const matching = given && $('musicSourceMatch').checked;
  for (const id of ['musicSeconds', 'musicSecondsDown', 'musicSecondsUp']) $(id).disabled = matching;
  $('musicPartHint').textContent = SOURCE_PART_HINTS[matching ? 'match' : about(edit).keepsLength ? 'keeps' : 'reference'];
  $('musicStrengthBox').hidden = !edit || edit.value !== 'lyrics';
  for (const el of $('musicStrengthBox').querySelectorAll('input')) el.disabled = $('musicStrengthBox').hidden;
}
$('musicSourceUpload').addEventListener('click', () => $('musicSourcePicker').click());
$('musicSourcePicker').addEventListener('change', async () => {
  const picked = $('musicSourcePicker').files[0];
  $('musicSourcePicker').value = '';
  if (!picked) return;
  const body = new FormData();
  body.append('file', picked);
  $('musicSourceUpload').disabled = true;
  let reply = null;
  try { reply = await (await fetch('/api/music/source', { method: 'POST', body })).json(); }
  catch (e) { reply = { error: 'Could not reach the panel. Try again.' }; }
  $('musicSourceUpload').disabled = false;
  if (!reply || !reply.ok) { alert((reply && reply.error) || 'It could not be uploaded.'); return; }
  $('musicSourceFile').value = reply.file;
  $('musicSourceLabel').value = reply.label;
  $('formMusic').dispatchEvent(new Event('change'));
});
$('musicSourceClear').addEventListener('click', () => {
  $('musicSourceFile').value = $('musicSourceLabel').value = '';
  $('formMusic').dispatchEvent(new Event('change'));
});

// That, then the workflow's own settings (steps, sampler, its switches), as on the other sides (workflow-options.js).
function syncMusicForm() {
  syncMusicWriter();
  syncMusicSource();
  const workflow = $('musicWorkflow').value;
  syncOptions('musicOptions', 'musicOptionsBox', (musicTakes[workflow] || {}).options || [], workflow);
}
$('formMusic').addEventListener('change', e => {
  if ([$('musicWorkflow'), $('musicPromptMode'), $('musicLlm'), $('musicCount')].includes(e.target)) syncMusicForm();
  else syncMusicSource();
  saveMusicForm();
});
$('formMusic').addEventListener('input', e => {
  if (e.target === $('musicSource')) syncMusicSource();
  if (e.target === $('musicCount')) syncMusicWriter();
  saveMusicForm();
});
for (const [id, down, up] of [['musicCount', 'musicCountDown', 'musicCountUp'], ['musicSeconds', 'musicSecondsDown', 'musicSecondsUp']]) {
  for (const [button, direction] of [[down, -1], [up, 1]]) {
    $(button).addEventListener('click', () => {
      if (direction < 0) $(id).stepDown(); else $(id).stepUp();
      $(id).dispatchEvent(new Event('change', { bubbles: true }));
    });
  }
}

// --- The songs, in Output while Music is chosen ---
function songLength(seconds) {
  if (!seconds && seconds !== 0) return '';
  const whole = Math.round(seconds);
  return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, '0')}`;
}
// A song's own player, in the panel's colours rather than the browser's: whole at once, as its length is known before
// anything loads. The audio itself is fetched only when it's played (preload="none").
function songPlayerHtml(song) {
  return `<div class="song-player">
    <button type="button" class="btn icon-btn" data-song-play aria-label="Play">${ICONS.play}</button>
    <input type="range" class="song-seek" min="0" max="${song.length || 0}" step="0.1" value="0" aria-label="Position in the song">
    <span class="song-time">0:00 / ${songLength(song.length) || '0:00'}</span>
    <audio preload="none" src="${esc(song.url)}"></audio>
  </div>`;
}
function songHtml(run, song) {
  const facts = song.seed !== null && song.seed !== undefined ? `seed ${song.seed}` : '';
  // A song written on its own (Variety): its title, and its lyrics where they aren't the run's.
  const own = song.title ? `<div class="song-title"><b>${esc(song.title)}</b>${song.style && song.style !== run.style
    ? `<div class="music-style">${esc(song.style)}</div>` : ''}</div>` : '';
  const words = song.lyrics && song.lyrics !== run.lyrics
    ? `<details class="music-words"><summary>Lyrics</summary><pre>${esc(song.lyrics)}</pre></details>` : '';
  return `<div class="song" data-run="${esc(run.id)}" data-position="${song.position}">
    ${own}${songPlayerHtml(song)}${words}
    <div class="song-foot"><span class="song-facts">${esc(facts)}</span>
      <span class="song-acts"><a class="btn" href="${esc(song.url)}?download=1" download="${esc(song.name)}">Download</a>
      ${run.making ? '' : `<button type="button" class="btn danger" data-song-delete>Delete</button>`}</span></div>
  </div>`;
}
function musicRunHtml(run) {
  const made = run.created ? clock24(new Date(run.created * 1000)) : '';
  return `<article class="music-run">
    <header><b>${esc(run.title)}</b><span class="music-when">${esc(made)}</span></header>
    ${pillsLine(run.pills, 'music')}
    <div class="music-style">${esc(run.style)}</div>
    <div class="music-tools"><button type="button" class="btn" data-music-prompts="${esc(run.id)}">${run.llm ? 'Brief & prompt' : 'Prompt'}</button></div>
    ${run.lyrics ? `<details class="music-words"><summary>Lyrics</summary><pre>${esc(run.lyrics)}</pre></details>` : ''}
    ${run.songs.map(song => songHtml(run, song)).join('')}
  </article>`;
}
// What a run was made from, in the prompt dialog Output's other sides use (shots.js openPromptDetail): with an LLM, your
// brief, what it took the brief to ask for, and the style and lyrics it wrote; with Exact, your own style and lyrics.
function openSongPrompts(run) {
  // Songs written each on their own (Variety): every one's words, under its title.
  const each = run.songs.filter(song => song.lyrics);
  const written = each.length > 1
    ? each.map(song => `${song.title}\n\nStyle:\n${song.style}\n\nLyrics:\n${song.lyrics}`).join('\n\n---\n\n')
    : `Style:\n${run.style}\n\nLyrics:\n${run.lyrics || '(none)'}`;
  // The song wizard's picks are part of what was asked: under the brief, or with Exact over the style they went into.
  const picks = (run.picks || []).length ? `Song wizard:\n${run.picks.map(([step, label]) => `- ${step}: ${label}`).join('\n')}` : '';
  if (!run.llm) {
    openPromptDetail([picks, written].filter(Boolean).join('\n\n'), '');
    $('promptDetailTitle').textContent = 'Your style and lyrics';
    return;
  }
  const brief = [run.idea || (picks ? '' : 'Empty: the LLM picked the song itself.'), picks].filter(Boolean).join('\n\n');
  const stages = [['yours', 'Original brief', brief]];
  // The source's sound and words, as they were heard: the style's starting point, and what "translate it" was about
  // (pipelines/music/hearing.py).
  const source = run.source || {};
  const heard = [source.sound && `Sound:\n${source.sound}`, source.heard && `Words:\n${source.heard}`].filter(Boolean).join('\n\n');
  if (heard) stages.push(['heard', 'Heard in the source', heard]);
  if (run.asked.length) stages.push(['asked', 'Understood as', run.asked.map(item => `- ${item}`).join('\n')]);
  stages.push(['detailed', 'Created prompt', written]);
  openPromptDetail(written, stages[0][2]);
  promptDetailTexts = Object.fromEntries(stages.map(([key, , text]) => [key, text]));
  const bar = $('promptDetailStages');
  bar.innerHTML = stages.map(([key, label]) => `<button type="button" data-stage="${key}" aria-pressed="${key === 'detailed'}">${label}</button>`).join('');
  bar.hidden = false;
  $('promptDetailTitle').textContent = 'Created prompt';
}
let musicListKey = '', musicRuns = {};
async function showMusic() {
  loadMusicWorkflows();
  let data;
  try { data = await (await fetch('/api/music/songs')).json(); } catch (e) { return; }
  if (!data || !data.ok) return;
  const key = JSON.stringify(data.runs);
  if (key === musicListKey) return;  // Redrawn, a song playing would stop
  musicListKey = key;
  musicRuns = Object.fromEntries(data.runs.map(run => [run.id, run]));
  $('songs').innerHTML = data.runs.length ? data.runs.map(musicRunHtml).join('')
    : '<div class="empty">No songs yet. Describe a style, write lyrics and press Generate.</div>';
  markPillOverflow($('songs'));
}
// --- The players: play and pause, where it is and how long, and a drag along it to move ---
function syncSongPlayer(audio) {
  const player = audio.closest('.song-player'), seek = player.querySelector('.song-seek');
  if (Number.isFinite(audio.duration) && audio.duration > 0) seek.max = audio.duration;
  if (!player.dataset.dragging) seek.value = audio.currentTime;
  const max = +seek.max || 0;
  seek.style.setProperty('--played', `${max ? (+seek.value / max) * 100 : 0}%`);
  player.querySelector('.song-time').textContent = `${songLength(+seek.value)} / ${songLength(max)}`;
  const button = player.querySelector('[data-song-play]'), playing = !audio.paused && !audio.ended;
  button.innerHTML = playing ? ICONS.pause : ICONS.play;
  button.setAttribute('aria-label', playing ? 'Pause' : 'Play');
}
// Media events don't bubble: caught on their way down. One song playing at a time.
for (const kind of ['play', 'pause', 'ended', 'timeupdate', 'loadedmetadata']) {
  $('songs').addEventListener(kind, e => {
    const audio = e.target;
    if (!audio || audio.tagName !== 'AUDIO') return;
    if (kind === 'play') for (const other of $('songs').querySelectorAll('audio')) if (other !== audio) other.pause();
    // Moved before it had loaded: it starts there once it knows its length.
    if (kind === 'loadedmetadata' && audio.dataset.start) { audio.currentTime = +audio.dataset.start; delete audio.dataset.start; }
    syncSongPlayer(audio);
  }, true);
}
$('songs').addEventListener('input', e => {
  const seek = e.target.closest && e.target.closest('.song-seek');
  if (!seek) return;
  const player = seek.closest('.song-player'), audio = player.querySelector('audio');
  if (audio.readyState === 0) { audio.dataset.start = seek.value; audio.preload = 'metadata'; audio.load(); }
  else audio.currentTime = +seek.value;
  syncSongPlayer(audio);
});
$('songs').addEventListener('pointerdown', e => { const player = e.target.closest && e.target.closest('.song-seek') && e.target.closest('.song-player'); if (player) player.dataset.dragging = '1'; });
document.addEventListener('pointerup', () => { for (const player of $('songs').querySelectorAll('.song-player[data-dragging]')) delete player.dataset.dragging; });
$('songs').addEventListener('click', e => {
  const play = e.target.closest && e.target.closest('[data-song-play]');
  if (play) {
    const audio = play.closest('.song-player').querySelector('audio');
    if (audio.paused || audio.ended) audio.play().catch(() => {}); else audio.pause();
    return;
  }
  const prompts = e.target.closest && e.target.closest('[data-music-prompts]');
  if (prompts && musicRuns[prompts.dataset.musicPrompts]) openSongPrompts(musicRuns[prompts.dataset.musicPrompts]);
});
$('songs').addEventListener('click', async e => {
  const button = e.target.closest && e.target.closest('[data-song-delete]');
  if (!button || !secondTap(button)) return;
  const song = button.closest('.song');
  button.disabled = true;
  let body = null;
  try {
    body = await (await fetch(`/music-runs/${encodeURIComponent(song.dataset.run)}/songs/${song.dataset.position}/delete`, { method: 'POST' })).json();
  } catch (e) { body = { error: 'Could not reach the panel. Try again.' }; }
  if (!body.ok) { button.disabled = false; alert(body.error || 'Could not delete it.'); return; }
  showMusic();
});

// Called with each status (polling.js): the list again when a Music job has made a song or ended, if it's showing.
let musicJobKey = '';
function syncMusicStatus(data) {
  const p = data.progress || {};
  const key = data.running && data.pipeline === 'music' ? `${p.run_id || ''}|${p.detail || ''}` : 'idle';
  if (key === musicJobKey) return;
  musicJobKey = key;
  if (pipeline === 'music') showMusic();
}

loadMusicForm();
syncMusicWriter();
syncMusicSource();
