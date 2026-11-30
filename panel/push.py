"""
Notifications on a phone (or any browser the panel is installed in), with the app closed: Web Push. Each device that
turns them on in Settings (Alerts) is kept here with what it wants to be told (KINDS), and the panel sends to it
through its browser's own push service (Google's for Chrome, Mozilla's for Firefox). What's sent is encrypted for that
device alone: the push service carries it without being able to read it. The PC needs the internet to send.

The live one stays in the shade while the queue runs (LiveFeed): what's being made, how far it is, and when the queue
will be done. It's one notification, updated in place: silent, sent as it changes, at most every LIVE_EVERY seconds
while only its numbers move. Android lets it be swiped away, as it does any notification from a web app; the next
update brings it back.

"""
import base64
import json
import logging
import os
import queue
import threading
import time
from datetime import datetime

from flask import Blueprint, request

from core.paths import LOGS_DIR

PATH = os.path.join(LOGS_DIR, "push.json")
# Who sends, as the push services ask (VAPID's "sub"): a contact for the service if this sender misbehaves. Never
# your own address unless you set it.
CONTACT = os.getenv("PUSH_CONTACT") or "mailto:gen-center@example.com"

# What a device can be told, in the order Alerts lists them: (id, name, what it says, on for a new device).
KINDS = (
    ("live", "Live progress", "One notification that stays while the queue runs: what's being made, how far along "
                              "it is, and when the queue will be done.", True),
    ("done", "Finished", "Each job that finishes, with its last picture.", True),
    ("failed", "Failed", "Each job that fails or is skipped, and why.", True),
    ("queue_done", "Queue done", "When the last job in the queue ends: how many, and how long they took.", True),
    ("recovered", "ComfyUI restarted", "When ComfyUI crashed or froze and the job goes on after a restart.", False),
)
KIND_IDS = tuple(kind[0] for kind in KINDS)
LIVE_TAG = "live"
# The live one, sent at once when the job, its step or the queue changes; while only its numbers move, this often.
LIVE_EVERY = 60
CHECK_EVERY = 5
# How long a push service keeps trying a phone that's off: a live update is stale in a minute, news keeps a day.
LIVE_TTL, NEWS_TTL = 60, 24 * 3600
SIDES = {"shorts": "Shorts", "video": "Video", "image": "Image"}

_lock = threading.RLock()
_outbox = queue.Queue()
log = logging.getLogger(__name__)


# Devices and keys --------------------------------------------------------------------------------------------------

def _load(path=None):
    try:
        with open(path or PATH, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(data, path=None):
    path = path or PATH
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temp = f"{path}.tmp"
    with open(temp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    os.replace(temp, path)


def available():
    """Whether the panel can send: pywebpush (requirements.txt) installed."""
    try:
        import pywebpush  # noqa: F401
        return True
    except ImportError:
        return False


def _vapid():
    """The panel's own signing key, made once and kept: a device subscribed with its public half."""
    from py_vapid import Vapid02  # The current form (RFC 8292): "vapid t=..., k=...", which every push service takes
    with _lock:
        data = _load()
        if not data.get("private_key"):
            vapid = Vapid02()
            vapid.generate_keys()
            data["private_key"] = vapid.private_pem().decode("ascii")
            _save(data)
        return Vapid02.from_pem(data["private_key"].encode("ascii"))


def public_key():
    """The key a browser subscribes with (applicationServerKey): the public point, base64url."""
    from cryptography.hazmat.primitives import serialization
    raw = _vapid().public_key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _clean_kinds(kinds):
    kinds = kinds if isinstance(kinds, dict) else {}
    return {kind: bool(kinds.get(kind, on)) for kind, _name, _says, on in KINDS}


def devices():
    with _lock:
        return [dict(device) for device in _load().get("devices", [])]


def device(endpoint):
    return next((d for d in devices() if d.get("endpoint") == endpoint), None)


def save_device(subscription, kinds=None, pictures=None, name=None, replaces=None):
    """
    A device turned on, or its choices changed: kept by its push address (endpoint), what isn't given as it was.
    replaces: the address the browser renewed this one from, whose choices it keeps. Returns it.
    """
    endpoint = (subscription or {}).get("endpoint")
    keys = (subscription or {}).get("keys") or {}
    if not isinstance(endpoint, str) or not endpoint.startswith("https://") or not keys.get("p256dh") or not keys.get("auth"):
        raise ValueError("That isn't a push subscription.")
    with _lock:
        data = _load()
        gone = (endpoint, replaces)
        found = [d for d in data.get("devices", []) if d.get("endpoint") not in gone]
        old = next((d for d in data.get("devices", []) if d.get("endpoint") == endpoint), None)             or next((d for d in data.get("devices", []) if replaces and d.get("endpoint") == replaces), {})
        entry = {"endpoint": endpoint, "keys": {"p256dh": keys["p256dh"], "auth": keys["auth"]},
                 "kinds": _clean_kinds(kinds if kinds is not None else old.get("kinds")),
                 "pictures": bool(old.get("pictures", True) if pictures is None else pictures), "name": str(name or old.get("name") or "A device")[:60],
                 "added": old.get("added") or int(time.time())}
        data["devices"] = found + [entry]
        _save(data)
        return entry


def remove_device(endpoint):
    with _lock:
        data = _load()
        kept = [d for d in data.get("devices", []) if d.get("endpoint") != endpoint]
        if len(kept) != len(data.get("devices", [])):
            data["devices"] = kept
            _save(data)
            return True
    return False


def wanting(kind):
    return [d for d in devices() if (d.get("kinds") or {}).get(kind)]


# Sending -----------------------------------------------------------------------------------------------------------

def _deliver(endpoint, message, ttl, urgency):
    from pywebpush import WebPushException, webpush
    found = device(endpoint)
    if not found:
        return
    try:
        webpush({"endpoint": found["endpoint"], "keys": found["keys"]}, json.dumps(message, separators=(",", ":")),
                vapid_private_key=_vapid(), vapid_claims={"sub": CONTACT}, ttl=ttl, headers={"Urgency": urgency}, timeout=10)
    except WebPushException as error:
        status = getattr(getattr(error, "response", None), "status_code", None)
        if status in (404, 410):  # Unsubscribed, or the app removed: it's gone for good
            remove_device(endpoint)
        else:
            log.warning("A notification wasn't sent (%s): %s", status, error)
    except Exception as error:  # noqa: BLE001 - one that doesn't arrive must never stop a job
        log.warning("A notification wasn't sent: %s", error)


def _sender():
    while True:
        endpoint, message, ttl, urgency = _outbox.get()
        _deliver(endpoint, message, ttl, urgency)


def send(target, message, ttl=NEWS_TTL, urgency="normal"):
    """To one device (a dict from devices()), in the background and in order: a slow push service holds nothing up."""
    if not available():
        return
    if not target.get("pictures", True):
        message = {key: value for key, value in message.items() if key != "image"}
    _outbox.put((target["endpoint"], message, ttl, urgency))


def notify(kind, message, ttl=NEWS_TTL):
    """To every device that wants this kind."""
    for target in wanting(kind):
        send(target, {"kind": kind, **message}, ttl)


# What it says ------------------------------------------------------------------------------------------------------

def duration(seconds):
    """Rounded as an estimate is: "under a minute", "6 min", "1 h 20 min"."""
    seconds = max(0, int(seconds or 0))
    if seconds < 60:
        return "under a minute"
    minutes = round(seconds / 60)
    return f"{minutes} min" if minutes < 60 else f"{minutes // 60} h" + (f" {minutes % 60} min" if minutes % 60 else "")


def clock(at):
    return datetime.fromtimestamp(at).strftime("%H:%M")


def bar(fraction, width=10):
    """▰▰▰▰▱▱▱▱▱▱: a notification from a web app has no progress bar of its own."""
    filled = max(0, min(width, round(fraction * width)))
    return "▰" * filled + "▱" * (width - filled)


def label_of(item):
    return (item or {}).get("label") or "A job"


def page_of(item):
    return {"image": "/image", "video": "/video", "shorts": "/shorts"}.get((item or {}).get("pipeline"), "/")


def live_message(snap, now):
    """
    The live notification for one look at the queue, or None when there's nothing to say (nothing running or
    waiting). snap: {running, elapsed, progress, queue}. Returns (key, message): a new key is sent at once.
    """
    q = snap.get("queue") or {}
    ready = [item for item in q.get("items") or [] if not item.get("later")]
    held, current = bool(q.get("held")), q.get("current")
    if not snap.get("running") and not current and not ready:
        return None
    actions = [{"action": "open", "title": "Open queue"}]
    if ready:
        actions.append({"action": "resume", "title": "Resume queue"} if held else {"action": "hold", "title": "Pause queue"})
    if not snap.get("running"):
        if held:
            title, body = "Queue paused", f"{len(ready)} waiting · Resume to go on"
        else:
            title, body = f"Starting: {label_of(ready[0])}", f"{len(ready)} in the queue"
        key = ("waiting", held, len(ready))
        return key, {"kind": "live", "tag": LIVE_TAG, "title": title, "body": body, "silent": True, "sticky": True,
                     "url": "/", "actions": actions}
    item = current or {}
    progress = snap.get("progress") or {}
    stage = progress.get("stage") or [None, None, None]
    detail = str(progress.get("detail") or "")
    first = detail or (f"Step {stage[0]} of {stage[1]}: {stage[2]}" if stage[2] else "Starting")
    left = (progress.get("eta") or {}).get("total_left")
    elapsed = snap.get("elapsed") or 0
    lines = [first]
    if left is not None and elapsed + left > 0:
        fraction = elapsed / (elapsed + left)
        lines.append(f"{bar(fraction)} {round(fraction * 100)}% · {duration(left)} left")
    waiting = sum(item.get("estimate") or 0 for item in ready)
    if ready and held:
        lines.append(f"Queue paused · {len(ready)} waiting")
    elif ready:
        lines.append(f"Queue: {len(ready)} more · all done ~{clock(now + (left or 0) + waiting)}")
    elif left is not None:
        lines.append(f"Last in the queue · done ~{clock(now + left)}")
    side = SIDES.get(snap.get("pipeline") or item.get("pipeline"), "Job")
    key = (item.get("id"), stage[2], held, len(ready))
    return key, {"kind": "live", "tag": LIVE_TAG, "title": f"{side} · {label_of(item)}", "body": "\n".join(lines),
                 "silent": True, "sticky": True, "url": "/", "actions": actions}


class LiveFeed:
    """
    The live notification and the end of the queue, from a look at the queue every CHECK_EVERY seconds: what to send
    and when, kept apart from the sending to be tested. step() returns ("live", message), ("done", message) or None.
    """

    def __init__(self, every=LIVE_EVERY):
        self.every = every
        self.busy_since = None
        self.key = self.text = None
        self.sent_at = 0
        self.finished = self.failed = 0

    def ended(self, outcome):
        if self.busy_since is not None:
            if outcome == "done":
                self.finished += 1
            else:
                self.failed += 1

    def step(self, snap, now):
        found = live_message(snap, now)
        if found is None:
            if self.busy_since is None:
                return None
            took, finished, failed = now - self.busy_since, self.finished, self.failed
            self.busy_since, self.key, self.text = None, None, None
            self.finished = self.failed = 0
            if not finished and not failed:
                return "done", {"kind": "queue_done", "title": "Queue empty", "body": "Nothing more is waiting.", "url": "/"}
            said = f"{finished} finished" + (f", {failed} failed" if failed else "")
            return "done", {"kind": "queue_done", "title": "Queue done", "body": f"{said} in {duration(took)}", "url": "/"}
        key, message = found
        if self.busy_since is None:
            self.busy_since = now
        text = (message["title"], message["body"])
        if key != self.key or (text != self.text and now - self.sent_at >= self.every):
            self.key, self.text, self.sent_at = key, text, now
            return "live", message
        return None


feed = LiveFeed()


def _snapshot():
    from panel import server
    job, q = server.run_queue.snapshot_with_job()
    return {"running": job["running"], "pipeline": job["pipeline"], "elapsed": job["elapsed"],
            "progress": job["progress"], "queue": q}


def _queue_done(message):
    """To each device that wants it, in place of its live one; one that only has the live one gets it quietly."""
    for target in devices():
        kinds = target.get("kinds") or {}
        if kinds.get("queue_done") or kinds.get("live"):
            send(target, {**message, "tag": LIVE_TAG if kinds.get("live") else "queue", "silent": not kinds.get("queue_done"),
                          "renotify": bool(kinds.get("queue_done"))})


def _watch():
    while True:
        time.sleep(CHECK_EVERY)
        try:
            if not available() or not (wanting("live") or wanting("queue_done")):
                continue
            said = feed.step(_snapshot(), time.time())
            if said and said[0] == "live":
                for target in wanting("live"):
                    send(target, said[1], LIVE_TTL)
            elif said:
                _queue_done(said[1])
        except Exception:  # noqa: BLE001 - the watch must never stop
            log.exception("The live notification failed a check")


def start():
    threading.Thread(target=_sender, name="push-send", daemon=True).start()
    threading.Thread(target=_watch, name="push-live", daemon=True).start()


# Hooks from the queue ----------------------------------------------------------------------------------------------

def _picture(item, run_id):
    """The last picture a finished image job made, as the page asks for its thumbnail."""
    from panel import server
    if item.get("pipeline") != "image" or not run_id:
        return None
    state = server.PIPELINES["image"].load_run(run_id)
    shots = (state.shots or []) if state else []
    made = [n for n, shot in enumerate(shots, 1) if shot.get("file")]
    return f"/image-runs/{run_id}/thumbnails/{made[-1]}" if made else None


def ended(item, outcome, note=None, ran_on=None):
    """A job ended (server.ENDED_HOOKS): told to who wants it, and counted for the queue's summary."""
    from panel import server
    if outcome not in ("done", "failed", "skipped"):
        return
    ran_on = ran_on or server.job
    if ran_on is server.job:
        feed.ended(outcome)
    kind = "done" if outcome == "done" else "failed"
    if not wanting(kind):
        return
    side = SIDES.get(item.get("pipeline"), "Upload")
    run_id = ((ran_on.progress or {}).get("run_id") or item.get("resume")) if ran_on is server.job else None
    took = int(((ran_on.finished_at or datetime.now()) - ran_on.started_at).total_seconds()) if ran_on.started_at else 0
    try:
        image = _picture(item, run_id) if kind == "done" else None
    except Exception:  # noqa: BLE001 - a notification without its picture is still worth sending
        image = None
    if kind == "done":
        body = f"{side} · took {duration(took)}" + (f" · {note}" if note else "")
        title = f"Finished: {label_of(item)}"
    else:
        body = f"{side} · {note or ('skipped' if outcome == 'skipped' else 'it stopped with an error')}"
        title = f"{'Skipped' if outcome == 'skipped' else 'Failed'}: {label_of(item)}"
    notify(kind, {"title": title, "body": body, "tag": f"job-{item.get('id')}", "url": page_of(item),
                  **({"image": image} if image else {})})


def recovered(item, reason):
    """ComfyUI crashed or froze, and the queue restarts it and tries the job again (server._retry_after_restart)."""
    notify("recovered", {"title": "ComfyUI restarted", "body": f"{label_of(item)}: {reason}. Trying once more.",
                         "tag": "recovered", "url": "/"})


# Routes ------------------------------------------------------------------------------------------------------------

bp = Blueprint("push", __name__)


def _routes():
    from panel import server

    @bp.route("/api/push")
    @server.password_required
    def push_info():
        """What Alerts needs: whether it can send, the key to subscribe with, and what can be chosen."""
        ok = available()
        return {"available": ok, "key": public_key() if ok else None,
                "kinds": [{"id": kind, "name": name, "says": says, "on": on} for kind, name, says, on in KINDS]}

    @bp.route("/api/push/device", methods=["POST"])
    @server.password_required
    def push_device():
        """This device's choices: {endpoint} to read them; {subscription, kinds, pictures, name} to keep them."""
        body = request.get_json(silent=True) or {}
        if "subscription" not in body:
            found = device(body.get("endpoint"))
            return {"device": {key: found[key] for key in ("kinds", "pictures", "name")} if found else None}
        try:
            entry = save_device(body["subscription"], body.get("kinds"), body.get("pictures"), body.get("name"), body.get("replaces"))
        except ValueError as error:
            return {"ok": False, "error": str(error)}, 400
        return {"ok": True, "device": {key: entry[key] for key in ("kinds", "pictures", "name")}}

    @bp.route("/api/push/device/remove", methods=["POST"])
    @server.password_required
    def push_remove():
        return {"ok": remove_device((request.get_json(silent=True) or {}).get("endpoint"))}

    @bp.route("/api/push/test", methods=["POST"])
    @server.password_required
    def push_test():
        found = device((request.get_json(silent=True) or {}).get("endpoint"))
        if not found:
            return {"ok": False, "error": "This device hasn't turned notifications on."}, 404
        on = [name for kind, name, _says, _on in KINDS if (found.get("kinds") or {}).get(kind)]
        send(found, {"kind": "test", "title": "Notifications are on",
                     "body": f"You'll be told: {', '.join(on).lower() or 'nothing yet'}.", "tag": "test", "url": "/"})
        return {"ok": True}

    server.app.register_blueprint(bp)
    server.STARTUP_HOOKS.append(start)
    server.ENDED_HOOKS.append(ended)
    server.RETRY_HOOKS.append(recovered)


_routes()
