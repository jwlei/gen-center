// Settings, Alerts: notifications on this device, also with the app closed (panel/push.py, sent through the
// browser's push service and shown by sw.js). Each device keeps its own choices, so a phone can have the live one
// while the PC's browser only hears when the queue is done. Read when the section is first shown.
const pushParts = {
  info: null,         // /api/push: whether the PC can send, its key, and what can be chosen
  subscription: null, // this device's, while notifications are on
  busy: false,
};

function urlKey(base64) {
  const padded = (base64 + '='.repeat((4 - base64.length % 4) % 4)).replace(/-/g, '+').replace(/_/g, '/');
  return Uint8Array.from(atob(padded), c => c.charCodeAt(0));
}

function sameKey(subscription, key) {
  const own = subscription && subscription.options && subscription.options.applicationServerKey;
  if (!own) return true;
  const a = new Uint8Array(own), b = urlKey(key);
  return a.length === b.length && a.every((value, n) => value === b[n]);
}

// What the device is called in the panel's list: enough to tell a phone from the PC.
function deviceName() {
  const ua = navigator.userAgent;
  const what = /iPhone|iPad/.test(ua) ? 'iPhone' : /Android/.test(ua) ? 'Android phone' : /Windows/.test(ua) ? 'Windows PC'
    : /Mac/.test(ua) ? 'Mac' : 'A device';
  const browser = /Firefox\//.test(ua) ? 'Firefox' : /Edg\//.test(ua) ? 'Edge' : /Chrome\//.test(ua) ? 'Chrome' : /Safari\//.test(ua) ? 'Safari' : '';
  return browser ? `${what}, ${browser}` : what;
}

// Why this device can't have them, or '' when it can.
function pushBlocked() {
  if (!window.isSecureContext) return 'Only on the app address (HTTPS): open the panel from its App address (Settings, System, URLs).';
  if (!('serviceWorker' in navigator) || !('PushManager' in window) || !('Notification' in window)) {
    return /iPhone|iPad/.test(navigator.userAgent) && !navigator.standalone
      ? 'On an iPhone, add the panel to the home screen first, then turn them on from there.'
      : "This browser can't show notifications from a site.";
  }
  if (Notification.permission === 'denied') return "Blocked for this site in the browser's settings: allow notifications there, then come back.";
  if (pushParts.info && !pushParts.info.available) return "The PC can't send them yet: install pywebpush (pip install -r requirements.txt), then restart the panel.";
  return '';
}

function pushChoices() {
  const kinds = {};
  for (const box of $('pushKinds').querySelectorAll('input[data-kind]')) kinds[box.dataset.kind] = box.checked;
  return { kinds, pictures: $('pushPictures').checked };
}

function pushRender(state, note = '') {
  const on = state === 'on';
  $('pushHero').dataset.state = state;
  $('pushToggle').setAttribute('aria-checked', String(on));
  $('pushToggle').disabled = pushParts.busy || state === 'blocked' || state === 'checking';
  $('pushState').textContent = state === 'on' ? 'On: this device gets what is ticked below.'
    : state === 'off' ? 'Off. Turn on to hear from the PC, even with the app closed.'
    : state === 'checking' ? 'Checking…' : note;
  $('pushTest').disabled = !on || pushParts.busy;
  for (const box of $('settingsSectionAlerts').querySelectorAll('.push-kinds input, #pushPictures')) box.disabled = !on || pushParts.busy;
  $('pushSample').classList.toggle('dim', !on || !($('pushKinds').querySelector('input[data-kind="live"]') || {}).checked);
  if (state !== 'blocked') $('pushNote').textContent = note;
}

function pushKindsDrawn(kinds, chosen) {
  $('pushKinds').innerHTML = kinds.map(kind => `<label class="settings-check"><input type="checkbox" data-kind="${esc(kind.id)}"
    ${(chosen ? chosen[kind.id] : kind.on) ? 'checked' : ''}><span>${esc(kind.name)}<small>${esc(kind.says)}</small></span></label>`).join('');
}

async function pushPost(url, body) {
  const response = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  const data = await response.json().catch(() => ({}));
  if (!response.ok || data.ok === false) throw new Error(data.error || `The panel said ${response.status}.`);
  return data;
}

async function pushRefresh() {
  pushRender('checking');
  try {
    pushParts.info = pushParts.info || await (await fetch('/api/push')).json();
  } catch (e) {
    pushRender('blocked', "The panel didn't answer: try again in a moment.");
    return;
  }
  pushKindsDrawn(pushParts.info.kinds);
  const blocked = pushBlocked();
  if (blocked) { pushRender('blocked', blocked); return; }
  try {
    await pushRead();
  } catch (e) {
    pushRender('blocked', `This device's notifications couldn't be read: ${e.message || e}`);
  }
}

async function pushRead() {
  const registration = await navigator.serviceWorker.ready;
  let subscription = await registration.pushManager.getSubscription();
  let saved = null;
  if (subscription && Notification.permission === 'granted') {
    try { saved = (await pushPost('/api/push/device', { endpoint: subscription.endpoint })).device; } catch (e) { saved = null; }
  }
  // Subscribed, but the panel doesn't know it (or its key changed): off, until turned on again.
  if (subscription && (!saved || !sameKey(subscription, pushParts.info.key))) {
    await subscription.unsubscribe().catch(() => {});
    subscription = null;
  }
  pushParts.subscription = saved ? subscription : null;
  if (saved) {
    pushKindsDrawn(pushParts.info.kinds, saved.kinds);
    $('pushPictures').checked = saved.pictures !== false;
  }
  pushRender(saved ? 'on' : 'off');
}

async function pushCloseLive() {
  const registration = await navigator.serviceWorker.ready;
  for (const note of await registration.getNotifications({ tag: 'live' })) note.close();
}

async function pushTurnOn() {
  if (await Notification.requestPermission() !== 'granted') {
    pushRender('blocked', pushBlocked() || 'Notifications were not allowed.');
    return;
  }
  const registration = await navigator.serviceWorker.ready;
  const subscription = await registration.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: urlKey(pushParts.info.key) });
  await pushPost('/api/push/device', { subscription: subscription.toJSON(), ...pushChoices(), name: deviceName() });
  pushParts.subscription = subscription;
  pushRender('on', 'On. Send a test to see one.');
}

async function pushTurnOff() {
  const subscription = pushParts.subscription;
  pushParts.subscription = null;
  if (subscription) {
    await pushPost('/api/push/device/remove', { endpoint: subscription.endpoint }).catch(() => {});
    await subscription.unsubscribe().catch(() => {});
  }
  await pushCloseLive().catch(() => {});
  pushRender('off');
}

async function pushBusy(work) {
  if (pushParts.busy) return;
  pushParts.busy = true;
  pushRender($('pushHero').dataset.state, $('pushNote').textContent);
  try {
    await work();
  } catch (e) {
    pushParts.busy = false;
    pushRender(pushParts.subscription ? 'on' : 'off', e.message || String(e));
    return;
  }
  pushParts.busy = false;
  pushRender(pushParts.subscription ? 'on' : 'off', $('pushNote').textContent);
}

$('pushToggle').addEventListener('click', () => pushBusy(() => (pushParts.subscription ? pushTurnOff() : pushTurnOn())));

// A choice changed: kept at once. The live one turned off goes from the shade straight away.
$('settingsSectionAlerts').addEventListener('change', e => {
  if (!e.target.matches('.push-kinds input, #pushPictures') || !pushParts.subscription) return;
  pushBusy(async () => {
    await pushPost('/api/push/device', { subscription: pushParts.subscription.toJSON(), ...pushChoices() });
    if (e.target.dataset.kind === 'live' && !e.target.checked) await pushCloseLive().catch(() => {});
    $('pushNote').textContent = 'Saved.';
  });
});

$('pushTest').addEventListener('click', () => pushBusy(async () => {
  await pushPost('/api/push/test', { endpoint: pushParts.subscription.endpoint });
  $('pushNote').textContent = 'Sent: it should show in a few seconds.';
}));

// Read when the section first shows (Settings opens on the section it was left on, so maybe at once).
if (typeof MutationObserver === 'function') {
  new MutationObserver(() => {
    if (!$('settingsSectionAlerts').hidden && !pushParts.info) pushRefresh();
  }).observe($('settingsSectionAlerts'), { attributes: true, attributeFilter: ['hidden'] });
}
if (!$('settingsSectionAlerts').hidden) pushRefresh();
