"""
The web panel: one server, one GPU queue, and four pipelines: Shorts, Video, Image and Music.

Starts their jobs, queues more while one is going, streams the log, shows whether
ComfyUI is up, and lists the finished videos for playback and download, from the
desktop or a phone, at home or anywhere over Tailscale. panel/shorts.py,
panel/video.py, panel/image.py and panel/music.py hold what is particular to each; panel/jobs.py the
jobs and queues built here, panel/comfyui.py ComfyUI's lifecycle, panel/page_status.py
the status, and panel/routes/ the rest of the requests.

    python webapp.py --host 0.0.0.0 --port 8800
    (or double-click start_webapp.pyw / the "gen-center" desktop shortcut)

Set APP_PASSWORD to expose it beyond localhost. Without it the server refuses
any host but 127.0.0.1: an open instance lets anyone spend your API quota and GPU.
"""
import argparse
import atexit
import gzip
import json
import logging
import os
import re
import secrets
import socket
import stat
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from functools import lru_cache, wraps

import requests
from dotenv import load_dotenv
from flask import Flask, abort, redirect, render_template, request, session, url_for

from core import lora_hints, pills, sounds, variety, visuals, workflow_options, writer_tokens
from core.upscale_eta import UpscaleEta, is_upscale
from core.paths import LOGS_DIR, PROJECT_ROOT, SAVED_WORKFLOWS_DIR, comfyui_url
from core.quota import quota_summary
from core.saved_workflows import list_saved
from panel import app_link, dev_session, freeze_watch, settings, tailscale
from pipelines.image.paths import OUTPUT_DIR as IMAGE_OUTPUT
from pipelines.image.run_eta import RunEta as ImageEta
from pipelines.music.run_eta import RunEta as MusicEta
from pipelines.shorts.paths import OUTPUT_DIR as SHORTS_READY, UPLOADED_DIR as SHORTS_UPLOADED
from pipelines.shorts.run_eta import RunEta as ShortsEta
from pipelines.video.paths import OUTPUT_DIR as VIDEO_OUTPUT
from pipelines.video.run_state import UPSCALED
from pipelines.video.run_eta import RunEta as VideoEta
# Not used here, but reached as server.<name> by panel/routes/ and the tests.
from core import batch_stop, eta_keys, model_families, model_guide, run_form  # noqa: F401
from core.lora_tests import ENV as LORA_TEST_ENV  # noqa: F401
from core.paths import comfyui_client_id  # noqa: F401
from core.run_checkpoint import CheckpointError, catalogue_errors  # noqa: F401
from core.saved_workflows import display_label, pipeline_of, tag_help  # noqa: F401
from core.saved_workflows import report as saved_workflow_report  # noqa: F401
from panel.failures import (  # noqa: F401
    AIMDO_ERROR, EXIT_ONE_ERROR, FAILURES, MOST_WHY_LINES, REACHED_COMFYUI, REFUSED, SETTINGS_REFUSED,
    TROUBLE, explain_failure, hit_aimdo, live_crash_reason, restart_reason, why_it_failed)
from pipelines.video import comfy as video_comfy, media as video_media, planner as video_planner  # noqa: F401
from pipelines.video.comfy import workflow_model  # noqa: F401
from pipelines.video.run_state import run_of_film  # noqa: F401

load_dotenv(os.path.join(PROJECT_ROOT, ".env"))

FOLDERS = {"output": SHORTS_READY, "uploaded": SHORTS_UPLOADED, "video": VIDEO_OUTPUT, "image": IMAGE_OUTPUT}
FOLDER_PIPELINES = {"output": "shorts", "uploaded": "shorts", "video": "video", "image": "image"}
SHORTS_TIMINGS = os.path.join(LOGS_DIR, "stage_timings_shorts.json")
VIDEO_TIMINGS = os.path.join(LOGS_DIR, "stage_timings_video.json")
IMAGE_TIMINGS = os.path.join(LOGS_DIR, "stage_timings_image.json")
MUSIC_TIMINGS = os.path.join(LOGS_DIR, "stage_timings_music.json")
PROMPT_WRITER_TIMINGS = os.path.join(LOGS_DIR, "prompt_writer_timings.json")
ETAS = {"shorts": lambda argv, env: ShortsEta(argv, env, SHORTS_TIMINGS),
        "video": lambda argv, env: UpscaleEta(argv, VIDEO_TIMINGS) if is_upscale(argv) else VideoEta(argv, VIDEO_TIMINGS, env),
        "image": lambda argv, env: UpscaleEta(argv, IMAGE_TIMINGS) if is_upscale(argv) else ImageEta(argv, env, IMAGE_TIMINGS),
        "music": lambda argv, env: MusicEta(argv, MUSIC_TIMINGS, env)}
# The sides by the names the panel shows them under.
SIDE_NAMES = {"shorts": "Shorts", "video": "Video", "image": "Image", "music": "Music"}
# What panel/shorts.py, panel/video.py, panel/image.py and panel/music.py each add: load_run, describe_runs, continue_run,
# discard_run, delete_video, captions and context.
PIPELINES = {}
# A phone photo or a song is well under this; the limit only stops a mistake filling the disk.
MAX_UPLOAD_BYTES = 200 * 2 ** 20
# Keeps the pipeline and nvidia-smi from flashing a console window when the
# server itself runs windowless (start_webapp.pyw).
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
# The Run generation at lower priority setting: what the pipeline, and ComfyUI when this launches it, start with.
BELOW_NORMAL = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)


def priority_flags():
    return BELOW_NORMAL if settings.load()["low_priority"] else 0
# How long a killed process gets to disappear before it counts as surviving.
STOP_WAIT = 10
STOP_FAILED = "It could not be stopped. End it in Task Manager (python.exe)."
# start_webapp.pyw compares this with the code on disk to replace a server that
# predates an update (templates are cached and Python only loads at start).
STARTED_AT = time.time()

app = Flask(__name__)
app.secret_key = os.getenv("FLASK_SECRET_KEY") or secrets.token_hex(32)
app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_BYTES
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"


class PanelOwnerLock:
    """A process-wide owner for panel state and GPU work, released by the OS on exit."""

    def __init__(self, path):
        self.path = path
        self._file = None
        self._pid = None
        self._guard = threading.Lock()
        self.error = None

    def acquire(self):
        with self._guard:
            pid = os.getpid()
            if self._file is not None and self._pid == pid:
                return True
            if self._file is not None:
                # A child must not mistake an inherited descriptor for ownership.
                self._file.close()
                self._file = None
                self._pid = None
            try:
                os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
                lock_file = open(self.path, "a+b")
                lock_file.seek(0, os.SEEK_END)
                if lock_file.tell() == 0:
                    lock_file.write(b"\0")
                    lock_file.flush()
                lock_file.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except (OSError, ImportError) as error:
                try:
                    lock_file.close()
                except (UnboundLocalError, OSError):
                    pass
                self.error = (
                    f"Could not acquire the gen-center owner lock {self.path}: {error}. "
                    "Another panel or worker may own it; stop that process and verify file permissions."
                )
                return False
            self._file = lock_file
            self._pid = pid
            self.error = None
            return True

    def release(self):
        with self._guard:
            if self._file is None:
                return
            lock_file, owner_pid = self._file, self._pid
            self._file = None
            self._pid = None
            if owner_pid == os.getpid():
                try:
                    lock_file.seek(0)
                    if os.name == "nt":
                        import msvcrt
                        msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
                except (OSError, ImportError):
                    pass
            lock_file.close()


PANEL_OWNER_PATH = os.path.join(LOGS_DIR, "panel_owner.lock")
PANEL_OWNER = PanelOwnerLock(PANEL_OWNER_PATH)
atexit.register(PANEL_OWNER.release)


# Bumped when the log or a queue changes, so the status stream sends the change straight away.
_status_change = threading.Condition()
_status_version = 0


def status_changed():
    global _status_version
    with _status_change:
        _status_version += 1
        _status_change.notify_all()


def status_version():
    with _status_change:
        return _status_version


def wait_for_status_change(seen, timeout):
    """Until the status changes from version `seen`, or `timeout` seconds."""
    with _status_change:
        _status_change.wait_for(lambda: _status_version != seen, timeout)


# The jobs and their queues (panel/jobs.py): built on server, so imported here, once what they use of it is defined.
from panel import comfyui, jobs  # noqa: E402  (comfyui: ComfyUI's lifecycle, which jobs use)

job = jobs.Job(batches=True)
uploads = jobs.Job()


# Called as a job ends, with (item, outcome, its run's state, the position it made, the film it made): what other parts
# of the panel do then (panel/collections.py puts an upscale of an item in a collection in the same one).
RECORD_HOOKS = []
# Called with the status as it is built: panel/collections.py marks what is in a collection.
STATUS_HOOKS = []
# Called once as the panel starts serving (main), not on import: panel/comfy_cleanup.py clears ComfyUI's folders.
STARTUP_HOOKS = []
# Called once as the panel exits (run_exit_hooks): panel/heat.py puts Afterburner back on its idle profile.
EXIT_HOOKS = []
# Called as a job ends, with (item, outcome, note, the Job that ran it): panel/push.py tells the devices that want it.
ENDED_HOOKS = []
# Called as a job is tried again after ComfyUI crashed or froze, with (item, reason): panel/push.py says so.
RETRY_HOOKS = []


def notify_ended(item, outcome, note=None, ran_on=None):
    """
    Tells your phone a job ended: as the devices that turned notifications on want it (ENDED_HOOKS, panel/push.py),
    and through ntfy (https://ntfy.sh) when NTFY_TOPIC is set in .env: install the ntfy app and subscribe to that
    topic. NTFY_SERVER for your own server. Sent in the background: a slow server holds nothing up.
    """
    for hook in ENDED_HOOKS:
        try:
            hook(item, outcome, note, ran_on)
        except Exception as e:  # A notification must never cost the job its result
            app.logger.error("A job's end wasn't told: %s", e)
    topic = os.getenv("NTFY_TOPIC")
    if not topic or outcome not in ("done", "failed"):
        return
    label = item.get("label") or "a job"
    title = f"{'Finished' if outcome == 'done' else 'Failed'}: {label}"
    side = SIDE_NAMES.get(item.get("pipeline"), "Upload")
    message = f"{side}{f' · {note}' if note else ''}"
    url = f"{(os.getenv('NTFY_SERVER') or 'https://ntfy.sh').rstrip('/')}/{topic}"

    def send():
        try:
            requests.post(url, data=message.encode("utf-8"), timeout=10,
                          headers={"Title": title.encode("utf-8"), "Tags": "white_check_mark" if outcome == "done" else "x"})
        except requests.RequestException:
            pass  # A notification that doesn't arrive costs nothing else
    threading.Thread(target=send, daemon=True).start()


def form_options(form, takes):
    """
    The workflow's own options as the form sets them (core/workflow_options.py): every one, those left as the workflow
    has them too, so a run keeps all it was made with and opens again with them after the workflow's defaults change.
    Returns (chosen, error). A checkbox sends a hidden "0" before its own "1", so the last value is the one that counts.
    A way for the workflow to write its own prompt is chosen with the LLM instead, so it isn't here.
    """
    from core import workflow_options
    options = takes.get("options") or []
    chosen = {}
    for option in options:
        name = f"opt_{option['id']}"
        if option.get("role"):
            continue
        if option["kind"] == "strength":
            if f"{name}_on" in form:
                on = form.getlist(f"{name}_on")[-1] == workflow_options.ON
                chosen[option["id"]] = (form.get(f"{name}_strength") or option.get("usual") or "1").strip() if on else workflow_options.OFF
        elif name in form:
            chosen[option["id"]] = form.getlist(name)[-1].strip()
            # A number left empty is its default (Denoise cleared, say), not an error.
            if option.get("kind") == "number" and not chosen[option["id"]]:
                chosen[option["id"]] = str(option["default"]).strip()
    # What the form didn't send (a setting it doesn't show now) as the workflow has it.
    for option in options:
        if not option.get("role") and option["id"] not in chosen:
            chosen[option["id"]] = str(option["default"]).strip()
    # A choice left as the workflow has it, where that isn't one it offers (a LoRA none installed fits, so the list is
    # empty): nothing to change or to keep, so not sent, as before every setting went with a run.
    for option in options:
        if (option.get("kind") == "choice" and option["id"] in chosen and chosen[option["id"]] == str(option.get("default")).strip()
                and chosen[option["id"]] not in (option.get("choices") or [])):
            del chosen[option["id"]]
    error = workflow_options.check(options, chosen)
    return (None, error) if error else (chosen, None)


def password_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if not os.getenv("APP_PASSWORD") or session.get("authed"):
            return view(*args, **kwargs)
        return redirect(url_for("login", next=request.path))
    return wrapper


def _read_video_file_metadata(path):
    try:
        result = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
             "stream=width,height:format=duration", "-of", "json", path],
            capture_output=True, text=True, timeout=10, check=True,
        )
        data = json.loads(result.stdout)
        stream = (data.get("streams") or [{}])[0]
        width, height = stream.get("width"), stream.get("height")
        duration = data.get("format", {}).get("duration")
        return {"resolution": f"{width}x{height}" if width and height else None,
                "duration": float(duration) if duration is not None else None}
    except (OSError, subprocess.SubprocessError, ValueError, TypeError) as error:
        app.logger.warning("Could not read video metadata for %s: %s", path, error)
        return {"resolution": None, "duration": None}


_video_metadata_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="video-metadata")


@lru_cache(maxsize=1024)
def _video_metadata_task(path, modified_ns, size):
    return _video_metadata_pool.submit(_read_video_file_metadata, path)


def video_file_metadata(path, modified_ns, size):
    task = _video_metadata_task(path, modified_ns, size)
    return task.result() if task.done() else {"resolution": None, "duration": None}


def list_videos(folder):
    directory = FOLDERS[folder]
    if not os.path.isdir(directory):
        return []

    captions = PIPELINES[FOLDER_PIPELINES[folder]].captions()
    videos = []
    for name in os.listdir(directory):
        if not name.endswith(".mp4"):
            continue
        stat = os.stat(os.path.join(directory, name))
        videos.append({
            "name": name,
            **captions(name),
            **video_file_metadata(os.path.join(directory, name), stat.st_mtime_ns, stat.st_size),
            "size_mb": round(stat.st_size / (1024 * 1024), 1),
            "created": datetime.fromtimestamp(stat.st_mtime).strftime("%d/%m %H:%M"),
            "mtime": stat.st_mtime,
        })

    videos.sort(key=lambda v: v["mtime"], reverse=True)
    # A film's pills, against the others made from its prompt; the prompt itself stays here.
    pills.with_pills([video for video in videos if "_facts" in video])
    return videos


def safe_video_path(folder, name):
    """
    Resolves name inside one of the video folders, refusing anything that escapes it.
    """
    directory = FOLDERS.get(folder)
    if not directory:
        abort(404)
    path = os.path.abspath(os.path.join(directory, name))
    if os.path.dirname(path) != os.path.abspath(directory) or not os.path.exists(path):
        abort(404)
    return path


def lora_range():
    """Which of a style LoRA's strength ranges it's held to (Settings): the author's, or the one our comparisons kept."""
    try:
        return settings.load()["lora_range"]
    except (OSError, ValueError):
        return lora_hints.AUTHOR


def _current_films(results, film_runs):
    """
    Finished opens a run's film by its name as it is now: one stitched again under another name (it had a name another
    run had) is found there. An upscaled copy is a file of its own, and keeps the name it was given.
    """
    finals = {state.id: name for name, state in film_runs.items() if state.final}
    for result in results:
        name = finals.get(result.get("run_id"))
        if result.get("pipeline") == "video" and name and result.get("film") and not UPSCALED.search(result["film"]):
            result["film"] = name


def saved_at(path):
    """When a run was last saved, as the panel shows it. Empty if that can't be told."""
    try:
        return datetime.fromtimestamp(os.path.getmtime(path)).strftime("%d %b %H:%M")
    except OSError:
        return ""


def lan_ip():
    """The address other devices on the home network reach this PC at."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 80))  # No packet is sent; this only picks the outgoing interface.
            return s.getsockname()[0]
        except OSError:
            return "127.0.0.1"


def remove_partial_videos():
    """A stitch that gets killed leaves its unfinished file behind in the output folder."""
    try:
        for folder in (SHORTS_READY, VIDEO_OUTPUT):
            for name in os.listdir(folder) if os.path.isdir(folder) else ():
                if name.endswith(".part"):
                    os.remove(os.path.join(folder, name))
        # Each set of images has a folder of its own.
        for folder, _, names in os.walk(IMAGE_OUTPUT):
            for name in names:
                if name.endswith(".part"):
                    os.remove(os.path.join(folder, name))
    except OSError as e:
        job.log(f"⚠️ Could not remove the unfinished video: {e}")


_quota_cache = {"at": 0.0, "value": None}


def cached_quota():
    # Cached briefly: every open browser polls status every 2s.
    if time.time() - _quota_cache["at"] > 5:
        _quota_cache["value"] = quota_summary()
        _quota_cache["at"] = time.time()
    return _quota_cache["value"]


def item_images(item):
    return ([item["image"]] if item.get("image") else []) + item.get("references", [])


def prepare_run(item):
    """ComfyUI starts when the run does, not when it is queued: it may not be needed for hours."""
    pipeline = item.get("pipeline", "shorts")
    if item.get("resume") and not PIPELINES[pipeline].load_run(item["resume"]):
        return "its saved run is gone"
    if not all(os.path.exists(path) for path in item_images(item)):
        return "its image is gone"
    if item.get("plan_only"):
        return None  # Writing the prompts needs no GPU
    try:
        always = pipeline in ("video", "image", "music")
        needs_comfyui = always or (item["form"].get("avatar_source") or "comfyui") == "comfyui"
        if needs_comfyui and (always or (item["form"].get("avatar_clips") or "auto") != "0") and comfyui.start_comfyui():
            item["env"] = {**(item.get("env") or {}), "COMFYUI_STARTUP_WAIT": str(comfyui.COMFYUI_STARTUP_WAIT)}
    except RuntimeError as e:
        return str(e)
    return None


def prepare_upload(item):
    """Drops videos deleted or uploaded while this upload waited its turn."""
    gone = [name for name in item["videos"] if not os.path.exists(os.path.join(FOLDERS["output"], name))]
    if len(gone) == len(item["videos"]):
        return "no longer in Ready"
    item["argv"] = [arg for arg in item["argv"] if arg not in gone]
    item["videos"] = [name for name in item["videos"] if name not in gone]
    return None


_writing_prompt = False
# A chat message waiting for the GPU (panel/chat.py): next in line, so the queue starts nothing new until it has replied.
_chat_waiting = False
_prompt_refiner = None
_panel_closing = False

# --- The prompt writer's warm model ---
# Writing a prompt again soon after (a retry, the other form's prompt) would otherwise load the model again: 7-11 s
# each time. So the model the writer used stays loaded for WARM_SECONDS after it answers. Whatever else needs the GPU
# closes it first: a job starting (the queue waits for it), the workflow's own prompt enhancer, and the panel exiting.
WARM_SECONDS = 90
_warm_lock = threading.Lock()
_warm = None  # (refiner, timer) while a model is kept loaded
_warm_closing = False


def keep_warm(refiner, seconds=WARM_SECONDS):
    global _warm
    timer = threading.Timer(seconds, close_warm_writer, kwargs={"only": refiner})
    timer.daemon = True
    with _warm_lock:
        old, _warm = _warm, (refiner, timer)
    if old:
        _close_warm(old)
    timer.start()


def take_warm(model):
    """The warm model, now the caller's, when it is this one and still running; otherwise None, any other closed."""
    global _warm
    with _warm_lock:
        held, _warm = _warm, None
    if not held:
        return None
    refiner, timer = held
    timer.cancel()
    if refiner.model_id == model and refiner.process and refiner.process.poll() is None:
        return refiner
    _close_warm(held)
    return None


def warm_model():
    """Which model is kept loaded, or None."""
    with _warm_lock:
        return _warm[0].model_id if _warm else None


def close_warm_writer(only=None):
    """Closes the warm model (only that one, when given: its own timer must not close a newer one)."""
    global _warm
    with _warm_lock:
        if _warm is None or (only is not None and _warm[0] is not only):
            return
        held, _warm = _warm, None
    _close_warm(held)


def _close_warm(held):
    refiner, timer = held
    timer.cancel()
    try:
        refiner.__exit__(None, None, None)
    except Exception as error:  # Closing must not take what asked for it down with it
        app.logger.warning("Could not close the prompt writer's warm model: %s", error)


def warm_writer_in_the_way():
    """
    For the run queue: whether a warm model stands between it and its next job. It is then closed on a thread, as
    closing takes seconds and the queue's lock is held here, and the queue moves on once it's gone.
    """
    global _warm_closing
    with _warm_lock:
        if _warm is None:
            return _warm_closing
        if _warm_closing:
            return True
        _warm_closing = True

    def close():
        global _warm_closing
        try:
            close_warm_writer()
        finally:
            with _warm_lock:
                _warm_closing = False
            run_queue._advance_locked()
    threading.Thread(target=close, daemon=True).start()
    return True


def run_exit_hooks():
    """What other parts of the panel do as it exits (EXIT_HOOKS), each once, whichever way it exits."""
    while EXIT_HOOKS:
        hook = EXIT_HOOKS.pop(0)
        try:
            hook()
        except Exception as error:  # Exiting must still happen
            app.logger.warning("An exit task failed: %s", error)


def exit_soon():
    """Exits the panel in half a second, its answer sent first, the warm model closed and EXIT_HOOKS run: os._exit
    skips atexit."""
    def leave():
        close_warm_writer()
        run_exit_hooks()
        os._exit(0)
    threading.Timer(0.5, leave).start()


atexit.register(close_warm_writer)
atexit.register(run_exit_hooks)
# A ComfyUI restart going (after an aimdo error) holds the next run back until it is done.
run_queue = jobs.JobQueue(job, prepare_run, blocked=lambda: _writing_prompt or _chat_waiting or _panel_closing or comfyui._comfy_restarting
                     or comfyui._comfy_freeing or warm_writer_in_the_way(), path=os.path.join(LOGS_DIR, "queue_runs.json"))
# A run's own upload step is waited out, when its video sits in Ready with no topic recorded yet.
upload_queue = jobs.JobQueue(uploads, prepare_upload, blocked=lambda: job.uploading,
                        path=os.path.join(LOGS_DIR, "queue_uploads.json"))
QUEUES = {"run": run_queue, "upload": upload_queue}


def work_left():
    return _writing_prompt or job.running or uploads.running or run_queue.pending() or upload_queue.pending()


def restart_blocked():
    """
    What a restart would cut short, said for the page ("" for nothing): a run or upload going, or a queue about to start
    one. A queue on hold isn't: it's saved, and comes back on hold. ComfyUI clearing its memory after a run (stopped or
    done) only holds it while the queue would start the next one straight after: the panel only waits for its answer
    (up to a few minutes), and ComfyUI finishes it all the same. Before, it held a restart after Stop for that long,
    with nothing to show for it.
    """
    if job.running:
        return "A run is going."
    if uploads.running:
        return "An upload is going."
    if _writing_prompt:
        return "The prompt writer is going."
    if any(not queue.held and any(not item.get("later") for item in queue.pending()) for queue in (run_queue, upload_queue)):
        return "A queue is about to start the next job: put it on hold first."
    if comfyui._comfy_freeing and not run_queue.held:
        return "ComfyUI is clearing its memory before the queue goes on: put it on hold, or wait a moment."
    return ""


_runs_cache = {"at": 0.0, "value": []}


def busy_runs():
    """The saved runs a job has in hand: the one going, and those queued to continue."""
    busy = {item.get("resume") for item in run_queue.pending()}
    if job.running:
        busy.add(job.progress.get("run_id"))
    return busy


def active_runs():
    """Runs going or in the active queue; pending continuations reserve their run but are not active."""
    busy = {item.get("resume") for item in run_queue.pending() if not item.get("later")}
    if job.running:
        busy.add(job.progress.get("run_id"))
    return busy


def saved_runs():
    # Cached briefly: every open browser polls status every 2s.
    if time.time() - _runs_cache["at"] > 3:
        _runs_cache["at"] = time.time()
        try:
            # Each workflow's files looked at once for the whole list, not for every run that used it.
            with workflow_options.looking_once():
                runs = [run for pipeline in PIPELINES.values() for run in pipeline.describe_runs()]
            # An image set's pills, against the others made from its prompt.
            pills.with_pills([run for run in runs if "_facts" in run])
            _runs_cache["value"] = runs
        except Exception as e:  # This is polled for the whole page: one odd run must not freeze it
            job.log(f"⚠️ Could not list the saved runs: {e}")
    return _runs_cache["value"]


# --- Why a run made nothing: kept in its folder, for Output to show beside what it did make ---

OUTCOME_FILE = "outcome.json"
STOPPED = {"outcome": "stopped"}  # Cancelled or stopped: it waits in Pending, marked, with nothing to explain
FIRST_ONLY = {"outcome": "first one made",
              "why": "A preview run: it stopped after the first. Open Prompts to see it and change the rest, "
                     "or continue to make them."}
NOT_RENDERED = {"outcome": "not rendered",
                "why": "You asked to read the prompts first (Let me read the prompts before rendering), so it stopped once "
                       "they were written. Open Prompts to change them, then render it."}


def note_outcome(job, item, outcome):
    """Keeps why a run made nothing in its folder; None clears it, once it has made what it was asked for."""
    pipeline = item.get("pipeline")
    run_id = (job.progress or {}).get("run_id") or item.get("resume")
    if pipeline not in PIPELINES or not run_id:
        return
    try:
        state = PIPELINES[pipeline].load_run(run_id)
        if not state:
            return
        # Tried first, but there was only the one: it's done, there's nothing to say.
        if outcome is FIRST_ONLY and (getattr(state, "final", None) or (getattr(state, "finished", False) is True)):
            outcome = None
        path = os.path.join(state.folder, OUTCOME_FILE)
        if outcome:
            with open(path, "w", encoding="utf-8") as f:
                json.dump({**outcome, "at": time.time()}, f, ensure_ascii=False)
        elif os.path.exists(path):
            os.remove(path)
    except (OSError, ValueError, AttributeError) as e:
        job.log(f"⚠️ Could not note how {item.get('label')} ended: {e}")
    _runs_cache["at"] = 0.0


def read_outcome(folder):
    """What note_outcome() kept for a run, or None."""
    try:
        with open(os.path.join(folder, OUTCOME_FILE), "r", encoding="utf-8") as f:
            found = json.load(f)
        return found if isinstance(found, dict) and found.get("outcome") else None
    except (OSError, ValueError):
        return None


def made_in_this_run():
    """
    What the job going now has already made: each finished image of a set, under Finished as it comes, rather than
    only once the whole set is done.
    """
    run_id = (job.progress or {}).get("run_id")
    if not job.running or job.pipeline != "image" or not run_id:
        return []
    try:
        state = PIPELINES["image"].load_run(run_id)
        started = job.started_at.timestamp() if job.started_at else 0
        made = []
        for position, shot in enumerate(state.shots if state else [], 1):
            if not shot.get("file"):
                continue
            made_at = os.path.getmtime(state.image_path(shot))
            # Only what this job made: a redo, or a set continued, kept the rest from before.
            if made_at < started:
                continue
            made.append({"label": f"{state.title or state.brief} · {shot.get('title') or shot['number']}", "outcome": "done",
                         "pipeline": "image", "run_id": state.id, "position": position,
                         "at": datetime.fromtimestamp(made_at).strftime("%H:%M"), "t": made_at})
        return made
    except (OSError, ValueError, AttributeError, KeyError):
        return []  # Being written as we look: the next poll has it


def stopped_runs():
    """What can be continued, with why it stopped if it didn't finish on its own. A finished film is reached from its video instead."""
    busy = busy_runs()
    return [run for run in saved_runs() if run["id"] not in busy and not run.get("finished")]


def run_pipeline(run_id):
    """Shorts' runs are numbered within their batch: run_20261101_120000_1. Image's start image_."""
    if run_id.startswith("image_"):
        return PIPELINES["image"]
    if run_id.startswith("music_"):
        return PIPELINES["music"]
    return PIPELINES["shorts" if re.fullmatch(r"run_\d{8}_\d{6}_\d+", run_id) else "video"]


def checkpoint_target(error):
    """Resolve a reported checkpoint to its configured run folder, never a client-supplied path."""
    from pipelines.image import paths as image_paths, run_state as image_state
    from pipelines.shorts import run_state as shorts_state
    from pipelines.video import paths as video_paths, run_state as video_state

    path = os.path.abspath(error["path"])
    folder, filename = os.path.split(path)
    root, run_id = os.path.split(folder)
    if filename != "state.json":
        return None
    for side, expected_root, pattern in (
        ("image", image_paths.RUNS_DIR, image_state.RUN_ID),
        ("video", video_paths.RUNS_DIR, video_state.RUN_ID),
        ("shorts", shorts_state.RUNS_DIR, shorts_state.RUN_ID),
    ):
        if os.path.normcase(root) == os.path.normcase(os.path.abspath(expected_root)) and pattern.fullmatch(run_id):
            return side, run_id, folder
    return None


def stop_run(start_next=False):
    """Kills the run with its ffmpeg renders and ComfyUI clips. What is queued waits for Resume, unless start_next."""
    # Before the kill, or the next job could start as soon as this one dies.
    if job.running:
        run_queue.hold()
    stopped = job.stop()
    if stopped:
        comfyui.cancel_pipeline_clips()
        remove_partial_videos()
        _runs_cache["at"] = 0.0
        # Only now: the clean-up above would take the next job's clips and files with it.
        if start_next:
            run_queue.resume()
    return stopped


@app.errorhandler(413)
def too_large(error):
    return {"ok": False, "error": f"That file is over {MAX_UPLOAD_BYTES // 2 ** 20} MB."}, 413


@app.route("/login", methods=["GET", "POST"])
def login():
    expected = os.getenv("APP_PASSWORD")
    if not expected:
        return redirect(url_for("index"))

    error = None
    if request.method == "POST":
        # Constant-time compare so the password cannot be guessed by timing.
        if secrets.compare_digest(request.form.get("password", ""), expected):
            session["authed"] = True
            session.permanent = True
            target = request.args.get("next") or ""
            # Only back into this site: a link can't send you elsewhere after signing in.
            return redirect(target if re.fullmatch(r"/(?![/\\]).*", target) else url_for("index"))
        error = "Wrong password."

    return render_template("login.html", error=error)


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


_saved_workflows_cache = {"at": 0.0, "online": None, "value": [], "refreshing": False}
# Whether the panel lists the workflows ahead (as it starts, and as ComfyUI comes): the running panel, not a test.
_warm_workflows = {"on": False}


def warm_saved_workflows():
    """The workflows listed in the background, so the first thing that opens them has them ready."""
    try:
        saved_workflows()
    except Exception:  # noqa: BLE001 - asked for again when something opens them
        logging.exception("Could not list the saved workflows ahead")
_saved_workflows_lock = threading.Lock()
SAVED_WORKFLOWS_FRESH = 30


def _list_saved_workflows():
    return list_saved(comfyui_url(), SAVED_WORKFLOWS_DIR)


def _refresh_saved_workflows(online, since):
    try:
        value = _list_saved_workflows()
    except Exception:  # noqa: BLE001 - kept as it was: the next one asked tries again
        logging.exception("Could not refresh the saved workflows")
        value = None
    with _saved_workflows_lock:
        cache = _saved_workflows_cache
        # Unless it was emptied meanwhile (at 0: worked out afresh), or ComfyUI came or went.
        if value is not None and cache["at"] == since and cache["online"] == online:
            cache.update(at=time.time(), value=value)
        cache["refreshing"] = False


def saved_workflows(fresh=False):
    """
    The saved workflows, cached: listing them asks ComfyUI about every node it has and checks every LoRA, a few
    seconds. Older than SAVED_WORKFLOWS_FRESH, the list kept is answered at once and refreshed in the background, so
    opening a set's prompts or settings doesn't wait on it. Worked out there and then only for the first, or when
    ComfyUI has come or gone (its nodes appear when it starts). fresh: worked out now, as Refresh in Settings asks.
    """
    online = comfyui.comfyui_online()
    with _saved_workflows_lock:
        cache = _saved_workflows_cache
        if cache["at"] and cache["online"] == online and not fresh:
            if time.time() - cache["at"] > SAVED_WORKFLOWS_FRESH and not cache["refreshing"]:
                cache["refreshing"] = True
                threading.Thread(target=_refresh_saved_workflows, args=(online, cache["at"]), daemon=True).start()
            return cache["value"]
        cache.update(at=time.time(), online=online, value=_list_saved_workflows())
        return cache["value"]


def on_this_pc():
    return request.remote_addr in ("127.0.0.1", "::1")


def can_open_folders():
    """Explorer opens on the PC running the server, which is no use to someone on their phone."""
    return os.name == "nt" and on_this_pc()


# Status's idle nudges ("Why not try something neon today?"), written by Gemini once (scripts/make_nudges.py).
NUDGES_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "nudges.json")


def nudges():
    """The nudges, or none when the file is missing or broken: Status then simply says nothing."""
    try:
        with open(NUDGES_PATH, encoding="utf-8") as f:
            lines = json.load(f)
    except (OSError, ValueError):
        return []
    return [line for line in lines if isinstance(line, str) and line.strip()] if isinstance(lines, list) else []


# The Visual wizard's sample pictures, one a card (scripts/make_visual_samples.py).
VISUALS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "visuals")


def visual_pictures():
    """
    {model family: the names of its sample pictures made so far}, a folder each (core/visuals.py DEFAULT_SET): a card
    without any shows its name alone.
    """
    sets = {}
    try:
        for family in os.listdir(VISUALS_DIR):
            folder = os.path.join(VISUALS_DIR, family)
            if os.path.isdir(folder):
                sets[family] = {name for name in os.listdir(folder) if name.endswith(".webp")}
    except OSError:
        pass
    return sets


# The song wizard's samples, one a card (scripts/make_music_samples.py), a folder each model family.
SOUNDS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "sounds")


def sound_samples():
    """{model family: the names of its song samples made so far}: a card without any shows its words alone."""
    sets = {}
    try:
        for family in os.listdir(SOUNDS_DIR):
            folder = os.path.join(SOUNDS_DIR, family)
            if os.path.isdir(folder):
                sets[family] = {name for name in os.listdir(folder) if name.endswith(sounds.SAMPLE_EXTENSION)}
    except OSError:
        pass
    return sets


@app.route("/visual-samples")
@password_required
def visual_samples():
    """
    The Visual wizard's samples as made now, for a page open a long while (the phone app) to see what was made since it
    loaded: {"made": {side: {step: {card: its made}}}, "sets", "loras"}, as the page's own config has them.
    """
    pictures = visual_pictures()
    made = {side: {step["name"]: {card["id"]: card.get("made", {}) for card in step["cards"]} for step in visuals.steps(side, pictures)}
            for side in visuals.SIDE_STEPS}
    return {"made": made, "sets": {family: model_families.family_label(family) or family for family in pictures},
            "loras": visuals.lora_sets(pictures)}


@app.route("/")
@app.route("/shorts", endpoint="shorts_page")
@app.route("/video", endpoint="video_page")
@app.route("/image", endpoint="image_page")
@app.route("/music", endpoint="music_page")
@password_required
def index():
    port = request.host.rsplit(":", 1)[-1] if ":" in request.host else "80"
    context = {}
    for pipeline in PIPELINES.values():
        context.update(pipeline.context())
    protected = bool(os.getenv("APP_PASSWORD"))
    tailscale_url, tailscale_problem = tailscale.reach_soon(port) if protected else (None, None)
    pictures = visual_pictures()
    return render_template(
        "index.html",
        protected=protected,
        phone_url=f"http://{lan_ip()}:{port}",
        tailscale_url=tailscale_url,
        tailscale_problem=tailscale_problem,
        app_url=app_link.url() if protected else None,
        app_problem=app_link.problem() if protected and tailscale_url else None,
        settings=settings.load(),
        local_models=settings.local_models(),
        lora_ranges=lora_hints.RANGES,
        themes=settings.THEMES,
        can_open_folders=can_open_folders(),
        can_start_dev=dev_session.available(),
        nudges=nudges(),
        # What a set's images or a film's clips may vary or keep: the chips under Variety.
        variety_chips=variety.chip_labels(), variety_chip_groups=variety.chip_groups(), variety_hints=variety.chip_hints(), variety_levels=variety.LEVELS,
        # The Visual wizard's cards for each side, with the sample pictures made so far (scripts/make_visual_samples.py).
        # Music's are the song wizard's (core/sounds.py), in the same dialog, with the song samples made so far.
        visual_steps={**{side: visuals.steps(side, pictures) for side in visuals.SIDE_STEPS}, "music": sounds.steps(sound_samples())},
        # Whose samples each set is, and the LoRAs that pull a drawn style back towards a photo.
        visual_sets={family: model_families.family_label(family) or family for family in pictures},
        visual_realism=visuals.REALISM_LORA,
        # Each LoRA's samples made so far, at the strengths they were made at, for the wizard's LoRA step.
        visual_loras=visuals.lora_sets(pictures),
        # What each LLM's written prompts really take (core/writer_tokens.py), for the word sliders' token hints.
        writer_tokens=writer_tokens.all_calibrations(),
        # The page you asked for by address, or else the one it last showed.
        initial_pipeline=request.path.strip("/"),
        **context,
    )


# Cancel asked for before the run had anything saved: it stops once it has (its plan or prompts written), for the job
# that was running then. {"started_at": ...} while waiting, else None.
_cancelling = {"started_at": None}


def run_saved():
    """
    Whether the running job's run is saved, so it can be stopped and continued later. Upscales and Shorts can always;
    Music keeps each song as it is made and has nothing more to save.
    """
    run_id = (job.progress or {}).get("run_id")
    current = run_queue.current or {}
    if current.get("pipeline") not in PIPELINES or current.get("pipeline") in ("shorts", "music") or is_upscale(current.get("argv")):
        return True
    return bool(run_id and PIPELINES[current["pipeline"]].load_run(run_id))


def cancel_now():
    """
    Stops the running job; the next in the queue starts if the queue is going, and a held queue stays held. With
    nothing else waiting, the queue holds: the job rejoins it at the bottom (_rejoin_stopped), and would otherwise
    start straight away again.
    """
    _cancelling["started_at"] = None
    return stop_run(start_next=not run_queue.held and run_queue.ready_waiting())


def _cancel_when_saved(started_at):
    while job.running and job.started_at == started_at and _cancelling["started_at"] == started_at:
        if run_saved():
            job.log("⏭️ Its plan is saved: cancelling it now.")
            cancel_now()
            return
        time.sleep(0.5)
    if _cancelling["started_at"] == started_at:
        _cancelling["started_at"] = None  # It ended on its own first


def upscale_source_size(item):
    """[width, height] of what a queued upscale makes bigger, for the upscale box's "before → after"; None if unknown."""
    from panel import image as image_panel
    from PIL import Image
    argv = item.get("argv") or []
    flag = lambda name: argv[argv.index(name) + 1] if name in argv[:-1] else None
    try:
        if "pipelines.image.upscale" in argv:
            state = image_panel.RunState.load(item.get("resume"))
            position = image_panel.upscale_position(state, argv) if state else None
            if not position or not position.isdigit() or not 1 <= int(position) <= len(state.shots or []):
                return None
            with Image.open(state.image_path(state.shots[int(position) - 1])) as image:
                return list(image.size)
        if "pipelines.video.upscale" in argv and flag("--film"):
            path = os.path.join(FOLDERS["video"], flag("--film"))
            stat = os.stat(path)
            resolution = video_file_metadata(path, stat.st_mtime_ns, stat.st_size).get("resolution") or ""
            return [int(side) for side in resolution.split("x")] if "x" in resolution else None
    except (OSError, ValueError, TypeError):
        return None
    return None


def upscale_queue_settings(item):
    argv = item.get("argv") or []
    flag = lambda name, default="": argv[argv.index(name) + 1] if name in argv[:-1] else default
    if "pipelines.image.upscale" in argv and item.get("pipeline") == "image":
        return {"kind": "image_upscale", "method": flag("--method", "seedvr2"),
                "strength": flag("--strength", "1"), "resolution": flag("--resolution", "0"), "denoise": flag("--denoise"),
                "output": flag("--output", "bigger"), "model": flag("--model", "standard"), "end": flag("--end"),
                "supersample": "--supersample" in argv}
    if "pipelines.video.upscale" in argv and item.get("pipeline") == "video":
        return {"kind": "video_upscale", "scale": flag("--scale", "2"), "quality": flag("--quality")}
    return None


def queue_form_snapshot():
    return {name: values for name, values in request.form.to_dict(flat=False).items()
            if name not in ("queue_edit_id", "queue_edit_token", "start_later")}


POWEROFF_IDLE = 15   # Seconds with nothing to do before the PC is told to shut down: a gap between two jobs isn't the end.
POWEROFF_POLL = 3
POWEROFF_GRACE = 60  # Seconds Windows waits, in which turning the option off (or new work) cancels it.
_poweroff = {"armed": False, "at": None, "idle_since": None}
_poweroff_lock = threading.Lock()


def _shutdown_command(cancel=False):
    if os.name == "nt":
        return ["shutdown", "/a"] if cancel else ["shutdown", "/s", "/t", str(POWEROFF_GRACE)]
    return ["shutdown", "-c"] if cancel else ["shutdown", "-h", f"+{max(1, POWEROFF_GRACE // 60)}"]


def _run_shutdown(cancel=False):
    try:
        subprocess.run(_shutdown_command(cancel), creationflags=NO_WINDOW, capture_output=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        pass


def poweroff_state():
    with _poweroff_lock:
        left = max(0, round(_poweroff["at"] - time.time())) if _poweroff["at"] else None
        return {"armed": _poweroff["armed"], "seconds_left": left}


def _poweroff_loop():
    """While armed: once everything has been done for a moment, shuts the PC down. Not saved: a new server starts unarmed."""
    while True:
        time.sleep(POWEROFF_POLL)
        with _poweroff_lock:
            if not _poweroff["armed"]:
                _poweroff["watching"] = False
                return
            busy = bool(work_left())
            if busy:
                _poweroff["idle_since"] = None
                if _poweroff["at"]:
                    _poweroff["at"] = None
                    _run_shutdown(cancel=True)
            elif _poweroff["at"] is None:
                _poweroff["idle_since"] = _poweroff["idle_since"] or time.time()
                if time.time() - _poweroff["idle_since"] >= POWEROFF_IDLE:
                    _poweroff["at"] = time.time() + POWEROFF_GRACE
                    _run_shutdown()


# Starts the panel again once this one has let go of its port, and makes sure it came: it once waited a fixed 2 s,
# started the server with its output thrown away and never looked, and the panel stayed down. Now it waits for the
# port, starts it as the launcher does (start_webapp.pyw: UTF-8 output into logs/webapp-<day>.log), and tries again, three
# times in all, until it answers.
RESPAWN_CODE = r"""
import json, os, socket, subprocess, sys, time
a = json.loads(sys.argv[1])
def answering():
    s = socket.socket()
    s.settimeout(1)
    try:
        s.connect(("127.0.0.1", a["port"]))
        return True
    except OSError:
        return False
    finally:
        s.close()
for _ in range(120):
    if not answering():
        break
    time.sleep(0.5)
from core import day_logs
os.makedirs(a["logs"], exist_ok=True)
day_logs.prune(a["logs"])
for attempt in range(3):
    with open(day_logs.today(a["logs"]), "a", encoding="utf-8") as log:
        log.write(f"--- Restarting the panel (attempt {attempt + 1}) ---\n")
        log.flush()
        subprocess.Popen(a["argv"], cwd=a["cwd"], stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                         creationflags=a["flags"], env={**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8", day_logs.ENV: "1"})
    for _ in range(60):
        time.sleep(0.5)
        if answering():
            sys.exit(0)
"""


def respawn_command():
    """What starts this server again as it was started, once this one has gone (RESPAWN_CODE)."""
    flags = NO_WINDOW | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    argv = sys.argv
    port = int(argv[argv.index("--port") + 1]) if "--port" in argv[:-1] else 8800
    return [sys.executable, "-c", RESPAWN_CODE, json.dumps({
        "argv": [sys.executable, *argv], "cwd": PROJECT_ROOT, "flags": flags, "port": port,
        "logs": LOGS_DIR})], flags


# Gzipped only when worth it: a status without the Output catalogue is a few KB.
GZIP_FROM_BYTES = 2048
# Text worth compressing. Pictures and videos are compressed already.
GZIP_TYPES = {"application/json", "application/javascript", "text/javascript", "text/html", "text/css", "text/plain",
              "image/svg+xml", "application/manifest+json"}
# A file asked for with its version (?v=) is never different under that address: kept by the browser for a year,
# not asked about again on each load.
CACHE_FOR_GOOD = "public, max-age=31536000, immutable"


def accepts_gzip():
    return "gzip" in request.headers.get("Accept-Encoding", "").lower()


@app.url_defaults
def versioned_static(endpoint, values):
    """The page's scripts with their file's time (?v=), so they can be cached for good, and a changed one loads anew."""
    if endpoint != "static" or "v" in values or not values.get("filename"):
        return
    try:
        values["v"] = int(os.stat(os.path.join(app.static_folder, values["filename"])).st_mtime)
    except OSError:
        pass


@app.after_request
def gzip_json(response):
    """
    Large JSON, the page and its scripts go compressed: the status with the Output catalogue is about 600 KB, 10 times
    smaller gzipped, and the page with its scripts about 1 MB, 4 times smaller. So a phone on mobile data or Tailscale
    gets them within the poll's time limit, and opens the panel sooner.
    """
    if request.endpoint == "static" and request.args.get("v") and response.status_code in (200, 304):
        response.headers["Cache-Control"] = CACHE_FOR_GOOD
    if (response.mimetype not in GZIP_TYPES or response.status_code != 200 or "Content-Encoding" in response.headers
            or "Content-Range" in response.headers or not accepts_gzip()):
        return response
    if response.direct_passthrough or response.is_streamed:
        # A file sent as it is read: only the page's own scripts and styles, which are small, are read whole to zip.
        if request.endpoint != "static":
            return response
        response.direct_passthrough = False
    data = response.get_data()
    if len(data) < GZIP_FROM_BYTES:
        return response
    response.set_data(gzip.compress(data, compresslevel=5))
    response.headers["Content-Encoding"] = "gzip"
    response.headers.pop("Accept-Ranges", None)  # A range of the zipped bytes isn't one of the file's
    response.headers.add("Vary", "Accept-Encoding")
    return response


@app.route("/api/page-error", methods=["POST"])
@password_required
def page_error():
    """A part of the page that threw while updating, from a phone's browser: into the panel's own log, to be found."""
    error = str((request.get_json(silent=True) or {}).get("error") or "")[:1500]
    logging.getLogger("werkzeug").warning("Page error from %s: %s", request.remote_addr, error)
    # Kept on disk too: the panel runs without a console, so the log above is read by no one.
    try:
        with open(os.path.join(LOGS_DIR, "page_errors.log"), "a", encoding="utf-8") as log:
            log.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {request.remote_addr} {error}\n")
    except OSError:
        pass
    return {"ok": True}


@app.after_request
def log_refused_generate(response):
    """A Generate the panel turned down says why in the log, where it can still be read once the page has moved on."""
    if request.path.startswith("/generate/") and response.status_code >= 400 and response.is_json:
        error = (response.get_json(silent=True) or {}).get("error")
        if error:
            job.log(f"{REFUSED} Not added ({request.path.rsplit('/', 1)[-1]}): {error}")
    return response


class _QuietPolling(logging.Filter):
    """Drops the access-log line for the page's 2-second status poll, which would bury everything else."""

    def filter(self, record):
        return "/api/status" not in record.getMessage()


def follow_day_log(every=600):
    """
    Started writing to today's log (core/day_logs.py, by the launcher or a restart): moves this process's output on to
    each next day's, and drops the days older than a week. Programs it started before (ComfyUI) keep the day they began.
    """
    from core import day_logs
    current = day_logs.today(LOGS_DIR)
    while True:
        time.sleep(every)
        path = day_logs.today(LOGS_DIR)
        if path != current:
            try:
                for stream in (sys.stdout, sys.stderr):
                    if stream:
                        stream.flush()
                with open(path, "a", encoding="utf-8") as log:
                    os.dup2(log.fileno(), 1)
                    os.dup2(log.fileno(), 2)
                current = path
            except OSError as error:
                app.logger.warning("Could not move on to the next day's log: %s", error)
        day_logs.prune(LOGS_DIR)


def connect_tailscale(port, https_port=app_link.DEFAULT_PORT):
    url, problem = tailscale.connect(port)
    if url:
        print(f"🌍 Anywhere:   {url}  (Tailscale)")
        # Over HTTPS too, on the tailnet: what a phone installs the panel as an app from.
        if https_port:
            secure = app_link.start(app, https_port)
            print(f"📲 As an app:  {secure}  (open it on your phone, then Install app)" if secure
                  else f"⚠️ No HTTPS address for the phone app: {app_link.problem()}")
    elif problem:
        print(f"⚠️ {problem} Your phone can only reach the panel at home until it connects.")


def main():
    # Started with its output thrown away (the restart does), Python writes in the console's code page, which has no emoji.
    for stream in (sys.stdout, sys.stderr):
        if stream and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    logging.getLogger("werkzeug").addFilter(_QuietPolling())

    parser = argparse.ArgumentParser(description="The gen-center panel.")
    parser.add_argument("--host", default="127.0.0.1", help="Bind address (default: 127.0.0.1; 0.0.0.0 for your phone).")
    parser.add_argument("--port", type=int, default=8800, help="Port (default: 8800).")
    parser.add_argument("--https-port", type=int, default=app_link.DEFAULT_PORT,
                        help=f"Port for HTTPS on the tailnet, which the phone app needs (default: {app_link.DEFAULT_PORT}; 0 for none).")
    parser.add_argument("--debug", action="store_true")
    args = parser.parse_args()

    if args.host != "127.0.0.1" and not os.getenv("APP_PASSWORD"):
        parser.error(
            "Refusing to listen on a public address without APP_PASSWORD set. "
            "Anyone who finds the URL could spend your API quota and GPU. "
            "Set APP_PASSWORD in your .env and try again."
        )

    if not os.getenv("FLASK_SECRET_KEY"):
        print("⚠️ FLASK_SECRET_KEY not set — using a random key, so logins drop on restart.")

    # The Werkzeug reloader parent only supervises its child; the child owns the panel.
    owns_panel = not args.debug or os.environ.get("WERKZEUG_RUN_MAIN") == "true"
    if owns_panel:
        if not PANEL_OWNER.acquire():
            parser.error(PANEL_OWNER.error)
        for queue in QUEUES.values():
            queue._activate()
        for hook in STARTUP_HOOKS:
            try:
                hook()
            except Exception as e:  # Tidying up must never keep the panel from starting
                app.logger.error("A start-up task failed: %s", e)
        from core import day_logs
        if os.environ.get(day_logs.ENV) == "1":
            threading.Thread(target=follow_day_log, name="day-log", daemon=True).start()
        # The workflows listed straight away, in the background: ready before anything opens them.
        _warm_workflows["on"] = True
        threading.Thread(target=warm_saved_workflows, daemon=True).start()

    comfyui.comfy_monitor = comfyui.ComfyMonitor()
    if owns_panel:
        # A ComfyUI frozen mid-render (a GPU driver reset) is stopped, restarted and its run continued (freeze_watch).
        freeze_watch.start(running=lambda: job.running and not comfyui._comfy_restarting, prompt_running=comfyui.run_prompt_running,
                           heard_at=lambda: comfyui.comfy_monitor.heard_at, gpu_util=lambda: (comfyui.gpu_stats() or {}).get("util"),
                           log=job.log, stop=lambda: job.closed)

    print(f"🌐 This PC:    http://127.0.0.1:{args.port}")
    if args.host == "0.0.0.0":
        print(f"📱 Your phone: http://{lan_ip()}:{args.port}  (or http://{socket.gethostname()}.local:{args.port})")
        # In the background: it can take a while, and the panel shouldn't wait for it.
        threading.Thread(target=connect_tailscale, args=(args.port, args.https_port), daemon=True).start()
    print("   Stop it with 'Shut down' in the panel (or close this window if it has one).")
    try:
        app.run(host=args.host, port=args.port, debug=args.debug, threaded=True)
    finally:
        if owns_panel:
            PANEL_OWNER.release()


# The panel's requests, a Blueprint per kind (panel/routes/), registered as each is imported. Last, as each builds
# on what's above; what other modules and the tests still reach as server.<name> is imported back.
from panel.routes import queue as _queue_routes  # noqa: E402,F401
from panel.routes.queue import legacy_queue_form  # noqa: E402,F401
from panel.routes import settings as _settings_routes  # noqa: E402,F401
from panel.routes import prompt_writer as _prompt_writer_routes  # noqa: E402,F401
from panel.routes import system as _system_routes  # noqa: E402,F401
from panel.routes.system import shutdown  # noqa: E402,F401
from panel.routes import workflows as _workflows_routes  # noqa: E402,F401
from panel.routes import presets as _presets_routes  # noqa: E402,F401
from panel.routes import install as _install_routes  # noqa: E402,F401
from panel.routes.presets import PRESETS_PATH  # noqa: E402,F401
from panel.routes import files as _files_routes  # noqa: E402,F401
from panel import page_status  # noqa: E402,F401  The page's status, asked for and pushed
