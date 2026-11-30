// --- The installed phone app (display-mode standalone: panel/routes/install.py) ---
// A firm pull down at the top of the page opens the dots' box (Restart, Start, Power and the icons: progress.js
// showHead), growing up out of the footer, centred across (controls.css, body.head-up); the dots themselves still drop
// it down from the top. The browser's own pull-to-refresh is off in the app for it (base.css). A mark, centred at the top, follows the pull and lights once
// it's far enough. Not in a browser tab: there, pulling down reloads, as ever.
const APP_PULL = 110;
const inApp = typeof window.matchMedia === 'function' && window.matchMedia('(display-mode: standalone)').matches;
if (inApp && document.documentElement.classList) document.documentElement.classList.add('app');

// The box's bottom on the footer's top: the footer's height, read as the box opens (it changes with the page, and
// Status has none).
function placeHeadBox() {
  const stick = $('stick');
  const shown = stick && stick.offsetHeight && typeof window.getComputedStyle === 'function' && window.getComputedStyle(stick).display !== 'none';
  document.documentElement.style.setProperty('--stick-h', `${shown ? stick.offsetHeight : 0}px`);
}
// From the footer: marked so for as long as it's open or closing; the dots take the mark off before they open it.
function openHeadBox() {
  placeHeadBox();
  document.body.classList.add('head-up');
  showHead(true);
}
document.addEventListener('click', e => {
  if (e.target.closest && e.target.closest('#headToggle') && !document.body.classList.contains('head-shown')) {
    document.body.classList.remove('head-up');
  }
}, true);

let appPull = null, appPullMark = null;
function pullMark() {
  if (!appPullMark) {
    appPullMark = document.createElement('div');
    appPullMark.className = 'app-pull';
    appPullMark.setAttribute('aria-hidden', 'true');
    // The dots, as on the button it stands in for.
    appPullMark.innerHTML = '<svg viewBox="0 0 24 24" width="20" height="20" fill="currentColor" stroke="none"><circle cx="5" cy="12" r="2"/><circle cx="12" cy="12" r="2"/><circle cx="19" cy="12" r="2"/></svg>';
    document.body.appendChild(appPullMark);
  }
  return appPullMark;
}
function showPull(by) {
  const mark = pullMark(), shown = Math.min(by, APP_PULL * 1.3);
  mark.style.transition = '';
  mark.style.opacity = String(Math.min(1, by / 40));
  mark.style.transform = `translate(-50%, ${shown * 0.6}px)`;
  mark.classList.toggle('ready', by >= APP_PULL);
}
function hidePull() {
  if (!appPullMark) return;
  appPullMark.style.transition = 'transform .2s ease, opacity .2s ease';
  appPullMark.style.opacity = '0';
  appPullMark.style.transform = 'translate(-50%, 0)';
  appPullMark.classList.remove('ready');
}
// At the top: the page, and every box the finger is in, scrolled all the way up.
function atTop(el) {
  for (let node = el; node && node !== document.body && node !== document.documentElement; node = node.parentElement) {
    if (node.scrollTop > 0) return false;
  }
  return (window.scrollY || 0) <= 0;
}
// Generate's sections take a pull past their top to go back a section (accordions.js pullSections): theirs, unless
// it's the first, with none before it.
function sectionTakesPull() {
  if (typeof sectionPull === 'undefined' || !sectionPull || !sectionPull.top) return false;
  try {
    const form = shownForm(), sections = tabSections(form);
    return sections.indexOf(chosenTab(form, sections)) > 0;
  } catch (e) { return true; }
}
document.addEventListener('touchstart', e => {
  appPull = null;
  if (!inApp || e.touches.length !== 1 || document.querySelector('dialog[open]') || document.body.classList.contains('head-shown')) return;
  const target = e.target;
  if (!target.closest || target.closest('dialog, textarea, input, select, [contenteditable]') || !atTop(target) || sectionTakesPull()) return;
  appPull = { y: e.touches[0].clientY, by: 0 };
}, { passive: true });
document.addEventListener('touchmove', e => {
  if (!appPull) return;
  const dy = e.touches[0].clientY - appPull.y;
  // Up again: a scroll, not a pull.
  if (dy < -10 || e.touches.length !== 1) { appPull = null; hidePull(); return; }
  appPull.by = Math.max(0, dy);
  showPull(appPull.by);
}, { passive: true });
document.addEventListener('touchend', () => {
  const pull = appPull;
  appPull = null;
  hidePull();
  if (pull && pull.by >= APP_PULL) openHeadBox();
}, { passive: true });
document.addEventListener('touchcancel', () => { appPull = null; hidePull(); }, { passive: true });
