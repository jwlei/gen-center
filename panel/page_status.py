"""
The page's status (page_status, as "status" is many a variable's name): what is running and waiting, the log, ComfyUI
and the GPU, and the Output catalogue, asked for (/api/status) or pushed as it changes (/api/status/stream, one gzip
stream a connection). The catalogue goes only when it changed (its revision), and the log only from the last line the
page has.
"""
import hashlib
import json
import pickle
import re
import threading
import time
import zlib

from flask import Response, request, stream_with_context

from core import batch_stop
from core.run_checkpoint import catalogue_errors
from panel import comfyui, server, settings
from panel.catalogue import CatalogueCache
from pipelines.video.run_state import films_of_runs


_catalogue_cache = CatalogueCache()


# Requests that never change what Output lists: they leave its catalogue as it is. Before, any of them (a page error
# reported, a chat message, a setting) had the next status read every set and film again.
NOT_OUTPUT = re.compile(r"^/(api/(chat|push|page-error|poweroff|dev|settings|estimate|write-prompt|presets|select)\b"
                        r"|restart/|start/|comfyui/|launcher/|login$|shutdown$|queue/|folders/)")


@server.app.after_request
def invalidate_output_catalogue(response):
    if request.method not in ("GET", "HEAD", "OPTIONS") and response.status_code < 400 and not NOT_OUTPUT.match(request.path):
        _catalogue_cache.invalidate()
    return response


def _scan_output_catalogue():
    return {
        "videos": {folder: server.list_videos(folder) for folder in server.FOLDERS},
        "image_sets": [run for run in server.saved_runs() if run["pipeline"] == "image" and run["images"]],
    }, films_of_runs()


def warm_output_catalogue():
    """
    Output's catalogue worked out as the panel starts, in the background. Left to the first status, a page opened
    then waited on it (every saved set read, LoRAs and all): longer than the page waits for an answer (polling.js'
    POLL_TIMEOUT, 8 s), so Image and Video stayed empty a while, asking again and again.
    """
    def scan():
        try:
            _catalogue_cache.get(_scan_output_catalogue)
        except Exception:  # noqa: BLE001  The first status works it out instead
            server.app.logger.exception("Could not list Output as the panel started")
    threading.Thread(target=scan, name="output-catalogue", daemon=True).start()


server.STARTUP_HOOKS.append(warm_output_catalogue)


@server.app.route("/api/status")
@server.password_required
def status():
    return status_payload(request.args.get("catalogue_revision"), request.args.get("log_after", type=int))


def status_payload(catalogue_revision=None, log_after=None):
    """
    The page's status. With the revision of the Output catalogue the page has, the catalogue only when it changed; with
    the last log line it has, the log from there.
    """
    payload, queue = server.run_queue.snapshot_with_job()
    with server.run_queue.lock:
        payload["prompt_writer"] = {"running": server._writing_prompt,
                                    "tokens": server._prompt_refiner.tokens if server._prompt_refiner is not None else None}
    run_id = (payload.get("progress") or {}).get("run_id")
    if queue.get("current") and run_id and payload.get("pipeline") in ("image", "video"):
        state = server.PIPELINES[payload["pipeline"]].load_run(run_id)
        if state and getattr(state, "width", None) and getattr(state, "height", None):
            queue["current"]["facts"]["resolution"] = f"{state.width}x{state.height}"
    payload["server_started"] = server.STARTED_AT
    payload["stop_after"] = payload["running"] and batch_stop.requested()
    payload["cancelling"] = bool(payload["running"] and server._cancelling["started_at"] and server._cancelling["started_at"] == server.job.started_at)
    payload["queue"] = queue
    payload["stopped_runs"] = server.stopped_runs()
    payload["made_now"] = server.made_in_this_run()
    payload["upload"] = server.uploads.snapshot()
    payload["upload"]["queue"] = server.upload_queue.snapshot()
    compact = catalogue_revision is not None
    if compact:
        catalogue, film_runs, scanned_revision = _catalogue_cache.get(_scan_output_catalogue, active=payload["running"])
        # A copy of its own, as the collections are marked on it. Through pickle: about 4 times faster than
        # copy.deepcopy, which every status (each stream's, every 2 s) paid for the whole catalogue.
        payload.update(pickle.loads(pickle.dumps(catalogue, pickle.HIGHEST_PROTOCOL)))
        in_queue = server.busy_runs()
        for run in payload["image_sets"]:
            run["generating"] = bool(payload["running"] and payload.get("pipeline") == "image" and run["id"] == run_id)
            run["queued"] = run["id"] in in_queue  # Still being made, or waiting to be: Output shows it as unfinished
    else:
        payload["videos"] = {folder: server.list_videos(folder) for folder in server.FOLDERS}
        in_queue = server.busy_runs()
        payload["image_sets"] = [{**run, "generating": bool(payload["running"] and payload.get("pipeline") == "image"
                                                            and run["id"] == run_id), "queued": run["id"] in in_queue}
                                 for run in server.saved_runs() if run["pipeline"] == "image" and run["images"]]
        film_runs = films_of_runs()
    payload["output_order"] = settings.load()["output_order"]
    server._current_films(payload["queue"]["results"], film_runs)
    for hook in server.STATUS_HOOKS:
        try:
            hook(payload)
        except Exception as e:  # The status is polled for the whole page: one part failing must not freeze it
            server.app.logger.error("Status could not be completed: %s", e)
    online = comfyui.comfyui_online(wait=False)
    payload["comfyui"] = {"online": online, "listening": comfyui.comfyui_listening(), "can_start": bool(comfyui.comfyui_launcher()), "ram": comfyui.ram_stats(),
                          "starting": not online and time.time() - comfyui._comfyui_start_requested_at < comfyui.COMFYUI_STARTUP_WAIT,
                          "restarting": comfyui._comfy_restarting,
                          **(comfyui.comfy_monitor.snapshot() if comfyui.comfy_monitor else {})}
    payload["gpu"] = comfyui.gpu_stats()
    payload["poweroff"] = server.poweroff_state()
    payload["quota"] = server.cached_quota()
    payload["checkpoint_errors"] = [
        {**error, **({"run_id": target[1]} if (target := server.checkpoint_target(error)) else {})}
        for error in catalogue_errors()
    ]
    if compact:
        revision = hashlib.sha256(json.dumps(
            [scanned_revision, payload["output_order"], payload.get("collections", [])],
            sort_keys=True,
        ).encode()).hexdigest()
        payload["catalogue_revision"] = revision
        if catalogue_revision == revision:
            for key in ("videos", "image_sets", "collections", "output_order"):
                payload.pop(key, None)
    _only_new_log_lines(payload, log_after)
    return payload


# The status pushed to the page (Server-Sent Events): as soon as something changes, and at least this often, for the
# clock, the GPU and the ETA. Before, the page asked every 2 seconds, so a change took up to 2 seconds to show.
STREAM_EVERY = 2.0


# Changes that come in a burst (log lines one after another) go in one update.
STREAM_GATHER = 0.25


@server.app.route("/api/status/stream")
@server.password_required
def status_stream():
    revision = request.args.get("catalogue_revision", "")
    log_after = request.args.get("log_after", type=int)
    zipped = server.accepts_gzip()

    def events():
        nonlocal revision, log_after
        # Lost (the panel restarting), the browser connects again after this long.
        yield "retry: 2000\n\n"
        while not server._panel_closing:
            seen = server.status_version()
            payload = status_payload(revision, log_after)
            revision = payload.get("catalogue_revision", revision)
            if payload["lines"]:
                log_after = payload["lines"][-1]["n"]
            yield f"data: {json.dumps(payload, separators=(',', ':'))}\n\n"
            server.wait_for_status_change(seen, STREAM_EVERY)
            time.sleep(STREAM_GATHER)

    def gzipped():
        """
        One gzip stream for the whole connection, flushed after each update so it arrives at once. A changed Output
        catalogue (about 600 KB) went to a phone uncompressed; and as each update is nearly the one before, which the
        stream still remembers, an ordinary one comes to a few hundred bytes.
        """
        packer = zlib.compressobj(5, zlib.DEFLATED, 31)  # 31: with a gzip header, as Content-Encoding says
        for text in events():
            yield packer.compress(text.encode("utf-8")) + packer.flush(zlib.Z_SYNC_FLUSH)

    response = Response(stream_with_context(gzipped() if zipped else events()), mimetype="text/event-stream")
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Accel-Buffering"] = "no"
    if zipped:
        response.headers["Content-Encoding"] = "gzip"
        response.headers["Vary"] = "Accept-Encoding"
    return response


def _only_new_log_lines(payload, log_after):
    """
    The log from the line the page last has, not all of it: the whole log, up to 2000 lines, sent every 2 seconds
    made each status about 280 KB, which a phone away from home couldn't fetch in time, so it showed the panel as
    disconnected. That line is sent again because its ETA can be added just after it is logged. Without it (a new job
    started a new log, or the page has none yet), the whole log is sent, and log_delta is False.
    """
    lines = payload.setdefault("lines", [])
    payload["log_first"] = lines[0]["n"] if lines else None
    payload["log_delta"] = log_after is not None and any(line["n"] == log_after for line in lines)
    if payload["log_delta"]:
        payload["lines"] = [line for line in lines if line["n"] >= log_after]


@server.app.after_request
def never_cache_status(response):
    if request.path == "/api/status":
        response.headers["Cache-Control"] = "no-store"
    return response
