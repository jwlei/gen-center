"""
The bin: what is deleted from Output (an image, a whole set, a film, a Short) waits here for DAYS days before it goes
for good. Until then it can be put back where it was, moved into a collection, or deleted at once. Settings, General
opens it.

Each deletion is an entry of its own: a folder in trash/ holding its files, moved there whole (a rename, as the bin is on
the same disk as what it keeps), and entry.json, saying what it was and where each file goes back to:
    {"id": "set_20261121_230102_123456", "kind": "image" | "set" | "film" | "short", "title": ..., "deleted_at": ...,
     "files": [[its name in the entry, where it was (under the data folder)]],
     "collections": [[item, collection id, collection name]], ...what its kind needs to go back}
An image keeps its prompt and place in its set ("shot", "position"); a set, film or Short goes back as it was.
"""
import logging
import os
import re
import shutil
import subprocess
import threading
import time
from datetime import datetime

from flask import abort, request, send_file

from core import disk
from core.paths import DATA_ROOT
from panel import server, settings
from panel.server import app, password_required, run_queue

TRASH_DIR = os.path.join(DATA_ROOT, "trash")
DAYS = 3
KEEP_SECONDS = DAYS * 24 * 3600
PURGE_EVERY = 3600
MOVE_ATTEMPTS = 5
KINDS = ("image", "set", "film", "short")
ENTRY_ID = re.compile(r"(image|set|film|short)_\d{8}_\d{6}_\d{6}")
ENTRY_FILE = "entry.json"
_lock = threading.RLock()
log = logging.getLogger(__name__)


class Refused(Exception):
    """Why an entry can't be put back or moved now, said as the page shows it."""


# --- Into the bin ---

def _new_entry(kind, title):
    with _lock:
        while True:
            entry_id = f"{kind}_{datetime.now():%Y%m%d_%H%M%S_%f}"
            folder = os.path.join(TRASH_DIR, entry_id)
            try:
                os.makedirs(folder)
                break
            except FileExistsError:
                time.sleep(0.001)
    return {"id": entry_id, "kind": kind, "title": title or "Untitled", "deleted_at": time.time(), "files": []}, folder


def _move(source, target):
    """A file or folder to target: a rename on the same disk. Tried again a moment later while something has it open."""
    os.makedirs(os.path.dirname(target), exist_ok=True)
    for attempt in range(MOVE_ATTEMPTS):
        try:
            shutil.move(source, target)
            return
        except PermissionError:
            if attempt == MOVE_ATTEMPTS - 1:
                raise
            time.sleep(0.2)


def _stored(path):
    """Where a file was, as kept: under the data folder when it is, so a moved project still finds its way back."""
    absolute = os.path.abspath(path)
    inside = os.path.normcase(absolute).startswith(os.path.normcase(os.path.abspath(DATA_ROOT)) + os.sep)
    return os.path.relpath(absolute, DATA_ROOT) if inside else absolute


def _where(stored):
    return stored if os.path.isabs(stored) else os.path.join(DATA_ROOT, stored)


def _keep(entry, folder, moves):
    """
    Moves each (where it is, its name in the entry) that is there into the entry and saves it: all or nothing, so a file
    in use leaves everything where it was (OSError, for the caller to say).
    """
    done = []
    try:
        for source, name in moves:
            if not os.path.exists(source):
                continue
            target = os.path.join(folder, name)
            _move(source, target)
            done.append((name, source))
        entry["files"] = [[name, _stored(source)] for name, source in done]
        disk.write_json(os.path.join(folder, ENTRY_FILE), entry, ensure_ascii=False, indent=1)
    except OSError:
        for name, source in reversed(done):
            try:
                _move(os.path.join(folder, name), source)
            except OSError:
                log.exception("Could not move %s back after a failed delete", source)
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return entry


def _memberships(items):
    """[[item, collection id, its name]] for each of these items that is in a collection: it goes back there."""
    from panel import collections
    keys = {collections._key(item): item for item in items}
    with collections._lock:
        found = collections._read()
    return [[keys[collections._key(item)], collection["id"], collection.get("name") or "Collection"]
            for collection in found for item in collection["items"] if collections._key(item) in keys]


def put_image(state, shot, position):
    """One image of a set, its set staying: its file, and its prompt and place to go back to. The caller takes it from the set."""
    from panel import stats
    rows = stats.deleted_rows(state, [shot["file"]])  # What made it, read while the set still lists it
    entry, folder = _new_entry("image", state.title or state.brief)
    path = state.image_path(shot)
    entry.update(run=state.id, shot=dict(shot), position=position,
                 collections=_memberships([{"kind": "image", "run": state.id, "file": shot["file"]}]))
    kept = _keep(entry, folder, [(path, "image" + os.path.splitext(path)[1])])
    stats.note_deleted(entry["id"], rows)
    return kept


def put_set(state):
    """A whole set: its folder and its images' folder, as they are. None when it made nothing (it simply goes)."""
    made = [shot["file"] for shot in state.shots or [] if shot.get("file")]
    if not made:
        state.remove()
        return None
    from panel import stats
    rows = stats.deleted_rows(state, made)  # What made them, read while the set is still there
    entry, folder = _new_entry("set", state.title or state.brief)
    entry.update(run=state.id, images=made,
                 collections=_memberships([{"kind": "image", "run": state.id, "file": name} for name in made]))
    # Its images first: once its folder goes, the set is gone from Output.
    kept = _keep(entry, folder, [(state.output_dir, "output"), (state.folder, "run")])
    stats.note_deleted(entry["id"], rows)
    return kept


def put_film(path, title=None, state=None):
    """A film in Videos, and the run that made it (its clips) when it goes with it; an upscaled copy is only itself."""
    from pipelines.video import output_metadata
    name = os.path.basename(path)
    entry, folder = _new_entry("film", title or os.path.splitext(name)[0])
    entry.update(name=name, folder="video", run=state.id if state else None,
                 collections=_memberships([{"kind": "film", "name": name}]))
    moves = [(path, "film.mp4"), (output_metadata.sidecar(path), "film.json")]
    if state:
        moves.append((state.folder, "run"))
    return _keep(entry, folder, moves)


def put_short(folder_key, path, title=None):
    """A Short, Ready or Uploaded, with its thumbnail and avatar still. A Ready one's topic is freed once it goes for good."""
    from pipelines.shorts.paths import avatar_still_path, thumbnail_path
    name = os.path.basename(path)
    entry, folder = _new_entry("short", title or os.path.splitext(name)[0])
    entry.update(name=name, folder=folder_key, collections=[])
    return _keep(entry, folder, [(path, "film.mp4"), (thumbnail_path(path), "thumb.jpg"), (avatar_still_path(path), "still.jpg")])


# --- What is in it ---

def _load(entry_id):
    """(entry, its folder), or (None, folder) for none of that id."""
    folder = os.path.join(TRASH_DIR, entry_id)
    if not ENTRY_ID.fullmatch(str(entry_id)):
        return None, folder
    try:
        import json
        with open(os.path.join(folder, ENTRY_FILE), encoding="utf-8") as f:
            entry = json.load(f)
    except (OSError, ValueError):
        return None, folder
    return (entry, folder) if isinstance(entry, dict) and entry.get("kind") in KINDS else (None, folder)


def _entry_ids():
    try:
        return sorted((name for name in os.listdir(TRASH_DIR) if ENTRY_ID.fullmatch(name)), reverse=True)
    except FileNotFoundError:
        return []


def _size(folder):
    total = 0
    for where, _, names in os.walk(folder):
        for name in names:
            try:
                total += os.path.getsize(os.path.join(where, name))
            except OSError:
                pass
    return total


def entries():
    """What is in the bin, newest first, as the page lists it. What has waited out its days goes first."""
    purge_old()
    found = []
    for entry_id in _entry_ids():
        entry, folder = _load(entry_id)
        if not entry:
            continue
        kind = entry["kind"]
        found.append({"id": entry_id, "kind": kind, "title": entry.get("title") or "Untitled",
                      "deleted_at": entry.get("deleted_at"), "purge_at": (entry.get("deleted_at") or 0) + KEEP_SECONDS,
                      "count": len(entry.get("images") or []) if kind == "set" else 1,
                      "shot": (entry.get("shot") or {}).get("title"), "film": kind in ("film", "short"),
                      "name": entry.get("name"), "collectable": kind != "short", "size": _size(folder)})
    return found


# --- Back out of it ---

def _back(entry, folder):
    """Each of its files back where it was: all or none. Refused when something has taken a place meanwhile."""
    files = [(os.path.join(folder, name), _where(stored)) for name, stored in entry.get("files") or []]
    taken = [target for _source, target in files if os.path.exists(target)]
    if taken:
        raise Refused(f"Something is where it was ({os.path.basename(taken[0])}): rename or delete that first.")
    done = []
    try:
        for source, target in files:
            _move(source, target)
            done.append((source, target))
    except OSError as error:
        for source, target in reversed(done):
            try:
                _move(target, source)
            except OSError:
                log.exception("Could not return %s to the bin after a failed put back", target)
        raise Refused(f"It couldn't be put back, a file being in use: {error}. Try again in a moment.") from error


def _back_into_set(entry, folder):
    """One image back into its set, at its place: its file, its prompt, and its number (another, should that be taken)."""
    from panel import image as image_panel
    run_id, shot = entry["run"], dict(entry["shot"])
    state = image_panel.RunState.load(run_id)
    if not state:
        in_bin = any(other.get("kind") == "set" and other.get("run") == run_id
                     for other in (_load(entry_id)[0] or {} for entry_id in _entry_ids()))
        raise Refused("Its set is in the bin too: put that back first." if in_bin else "Its set is gone, so it can't go back.")
    if image_panel.set_in_hand(run_id)[0]:
        raise Refused("Its set is being made or queued: put it back once that's done.")
    source = os.path.join(folder, entry["files"][0][0]) if entry.get("files") else None
    if any(other.get("number") == shot["number"] for other in state.shots or []):
        shot["number"] = max(other.get("number") or 0 for other in state.shots) + 1
        shot["file"] = state.file_stem(shot) + os.path.splitext(shot["file"])[1]
    target = state.image_path(shot)
    if os.path.exists(target):
        raise Refused(f"Something is where it was ({os.path.basename(target)}): rename or delete that first.")
    if source and os.path.exists(source):
        try:
            _move(source, target)
        except OSError as error:
            raise Refused(f"It couldn't be put back, a file being in use: {error}. Try again in a moment.") from error
    state.shots.insert(min(max(entry.get("position", 1) - 1, 0), len(state.shots)), shot)
    state.save()
    return {"kind": "image", "run": run_id, "file": shot["file"]}


def _items(entry, placed=None):
    """What the entry is, back out, as collections name it: placed is an image's, which may have a new name."""
    if entry["kind"] == "image":
        return [placed]
    if entry["kind"] == "set":
        return [{"kind": "image", "run": entry["run"], "file": name} for name in entry.get("images") or []]
    if entry["kind"] == "film":
        return [{"kind": "film", "name": entry["name"]}]
    return []


def _restore(entry_id):
    """Puts an entry back where it was and drops it from the bin. Returns (entry, its items). Raises Refused, LookupError."""
    with run_queue.lock, _lock:
        entry, folder = _load(entry_id)
        if not entry:
            raise LookupError("That is no longer in the bin.")
        if entry["kind"] == "image":
            placed = _back_into_set(entry, folder)
        else:
            if entry["kind"] in ("set", "film") and entry.get("run") and entry["run"] in server.busy_runs():
                raise Refused("A job for it is in the queue again: put it back once that's done.")
            _back(entry, folder)
            placed = None
        shutil.rmtree(folder, ignore_errors=True)
    server._runs_cache["at"] = 0.0
    from panel import stats
    stats.forget_deleted(entry_id)  # Back, so not deleted after all (Statistics)
    return entry, _items(entry, placed)


def restore(entry_id):
    """Back where it was, and in the collections it was in (made again, by name, if one went meanwhile)."""
    from panel import collections
    entry, items = _restore(entry_id)
    by_key = {collections._key(item): item for item in items}
    homes = {}
    for item, collection_id, name in entry.get("collections") or []:
        # An image put back under a new number has a new name: it is the one placed now.
        found = by_key.get(collections._key(item)) or (items[0] if entry["kind"] == "image" else None)
        if found:
            homes.setdefault((collection_id, name), []).append(found)
    for (collection_id, name), placed in homes.items():
        try:
            collections.place(placed, to=collection_id)
        except LookupError:
            collections.place(placed, new_name=name)
    return entry


def into_collection(entry_id, to=None, new_name=None):
    """Put back, and into a collection (to: its id; new_name: one made for it) rather than the ones it was in."""
    from panel import collections
    entry, folder = _load(entry_id)
    if not entry:
        raise LookupError("That is no longer in the bin.")
    if entry["kind"] == "short":
        raise Refused("A Short can't go in a collection: put it back instead.")
    if not new_name and not collections.exists(to):
        raise LookupError("That collection is gone.")
    entry, items = _restore(entry_id)
    return collections.place(items, to=to, new_name=new_name)


# --- Out of it for good ---

def _gone_for_good(entry, folder):
    """Deletes an entry's files, and what waited for that: a film's clips in ComfyUI, a Short's topic, its place in Output."""
    shutil.rmtree(folder, ignore_errors=True)
    if os.path.exists(folder):
        return False  # A file in use: tried again on the next purge
    try:
        if entry["kind"] == "film" and entry.get("run"):
            from core import comfy_files
            comfy_files.forget_h3_run(entry["run"])
        if entry["kind"] == "short" and entry.get("folder") == "output":
            from pipelines.shorts.topic_history import forget_video
            forget_video(entry["name"])
        key = {"set": f"image:{entry.get('run')}", "film": f"film:{entry.get('name')}"}.get(entry["kind"])
        if key:
            settings.forget_output_order([key])
    except Exception:  # noqa: BLE001 - what is deleted stays deleted; the rest only costs a little tidiness
        log.exception("Tidying up after %s went for good failed", entry.get("id"))
    return True


def delete_now(entry_id):
    with _lock:
        entry, folder = _load(entry_id)
        if not entry:
            raise LookupError("That is no longer in the bin.")
        _gone_for_good(entry, folder)


def empty():
    """Everything in the bin, gone for good. Returns how many entries went."""
    gone = 0
    with _lock:
        for entry_id in _entry_ids():
            entry, folder = _load(entry_id)
            if entry and _gone_for_good(entry, folder):
                gone += 1
            elif not entry:
                shutil.rmtree(folder, ignore_errors=True)
    return gone


def purge_old(now=None):
    """What has been in the bin DAYS days goes for good."""
    cutoff = (now or time.time()) - KEEP_SECONDS
    with _lock:
        for entry_id in _entry_ids():
            entry, folder = _load(entry_id)
            if entry and (entry.get("deleted_at") or 0) < cutoff:
                _gone_for_good(entry, folder)


def _purging():
    while True:
        try:
            purge_old()
        except Exception:  # noqa: BLE001 - the next hour tries again
            log.exception("Emptying the bin of old entries failed")
        time.sleep(PURGE_EVERY)


def forget_gone_from_order():
    """
    Output's order keeps a place for each set and film arranged; one deleted before the bin (or outside the panel) kept
    its place for good. Those neither on disk nor in the bin go, once, as the panel starts.
    """
    from pipelines.image import paths as image_paths
    in_bin = set()
    for entry_id in _entry_ids():
        entry = _load(entry_id)[0] or {}
        in_bin.update({f"image:{entry.get('run')}", f"film:{entry.get('name')}"})
    order = settings.load()["output_order"]
    gone = [key for key in order if key not in in_bin and not (
        os.path.isdir(os.path.join(image_paths.RUNS_DIR, key[len("image:"):])) if key.startswith("image:")
        else os.path.exists(os.path.join(server.FOLDERS["video"], key[len("film:"):])))]
    if gone:
        settings.forget_output_order(gone)


def start():
    try:
        forget_gone_from_order()
    except Exception:  # noqa: BLE001 - only tidiness: the panel starts all the same
        log.exception("Could not tidy Output's order")
    threading.Thread(target=_purging, name="bin-purge", daemon=True).start()


server.STARTUP_HOOKS.append(start)


# --- Its requests ---

def _reply(action):
    try:
        return {"ok": True, **(action() or {})}
    except LookupError as error:
        return {"ok": False, "error": str(error).strip("'\"")}, 404
    except (Refused, ValueError) as error:
        return {"ok": False, "error": str(error)}, 409


@app.route("/api/bin")
@password_required
def bin_list():
    return {"ok": True, "items": entries(), "days": DAYS}


@app.route("/api/bin/<entry_id>/restore", methods=["POST"])
@password_required
def bin_restore(entry_id):
    return _reply(lambda: restore(entry_id) and None)


@app.route("/api/bin/<entry_id>/collection", methods=["POST"])
@password_required
def bin_collection(entry_id):
    from panel import collections
    body = request.get_json(silent=True) or {}
    try:
        new_name = collections._clean_name(body["new"]) if body.get("new") else None
    except ValueError as error:
        return {"ok": False, "error": str(error)}, 400

    def move():
        target = into_collection(entry_id, to=body.get("to"), new_name=new_name)
        return {"collection": {"id": target["id"], "name": target["name"]}}
    return _reply(move)


@app.route("/api/bin/<entry_id>/delete", methods=["POST"])
@password_required
def bin_delete(entry_id):
    return _reply(lambda: delete_now(entry_id))


@app.route("/api/bin/empty", methods=["POST"])
@password_required
def bin_empty():
    return {"ok": True, "gone": empty()}


def _file(entry, folder, n=None):
    """The image an entry shows (a set's n-th), or its film."""
    if entry["kind"] == "set":
        images = entry.get("images") or []
        n = n if n and 1 <= n <= len(images) else 1
        return os.path.join(folder, "output", images[n - 1]) if images else None
    names = [name for name, _ in entry.get("files") or []]
    wanted = "film.mp4" if entry["kind"] in ("film", "short") else next((name for name in names if name.startswith("image")), None)
    return os.path.join(folder, wanted) if wanted in names else None


def _poster(video, output):
    """A frame of a film, made once, for its tile."""
    if not os.path.exists(output):
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", "0.5", "-i", video, "-frames:v", "1", "-vf", "scale=360:-2", output],
                       capture_output=True, timeout=60, creationflags=server.NO_WINDOW)
    return output


@app.route("/api/bin/<entry_id>/thumb")
@password_required
def bin_thumb(entry_id):
    from pipelines.image import media
    entry, folder = _load(entry_id)
    path = _file(entry, folder, request.args.get("n", type=int)) if entry else None
    if not path or not os.path.exists(path):
        abort(404)
    try:
        if entry["kind"] == "short" and os.path.exists(os.path.join(folder, "thumb.jpg")):
            small = os.path.join(folder, "thumb.jpg")
        elif entry["kind"] in ("film", "short"):
            small = _poster(path, os.path.join(folder, "poster.jpg"))
        else:
            small = media.thumbnail(path, os.path.join(folder, "thumbs", f"{os.path.basename(path)}.jpg"))
        return send_file(small, mimetype="image/jpeg", max_age=3600)
    except (OSError, subprocess.SubprocessError):
        abort(404)


@app.route("/api/bin/<entry_id>/media")
@password_required
def bin_media(entry_id):
    from pipelines.image import media
    entry, folder = _load(entry_id)
    path = _file(entry, folder, request.args.get("n", type=int)) if entry else None
    if not path or not os.path.exists(path):
        abort(404)
    if entry["kind"] in ("film", "short"):
        return send_file(path, mimetype="video/mp4", conditional=True)
    try:
        return send_file(media.preview(path, os.path.join(folder, "previews", f"{os.path.basename(path)}.webp")),
                         mimetype="image/webp", max_age=3600)
    except OSError:
        abort(404)
