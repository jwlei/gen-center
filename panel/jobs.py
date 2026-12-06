"""
The jobs the panel runs, one process at a time each (Job), and the queues that wait for them (JobQueue): what is
queued, started, stopped, retried and recorded under Finished, saved so it outlasts a restart. The instances (server.job,
server.uploads, server.run_queue, server.upload_queue) live in server, which builds them on these.
"""

import json
import os
import re
import secrets
import signal
import subprocess
import threading
import time
from datetime import datetime

from flask import has_request_context, request

from core import batch_stop, eta_keys, llm_tests, lora_tests, pills, workflow_options, workflow_tests
from core.lora_tests import ENV as LORA_TEST_ENV
from core.paths import PROJECT_ROOT
from core.saved_workflows import display_label
from panel import comfyui, server
from panel.failures import explain_failure, live_crash_reason, restart_reason


# What MediaPipe's native code prints to stderr while it loads, on every lip-sync
# check. Warnings and notices only; its errors (E0000, F0000) still reach the log.
NATIVE_NOISE = re.compile(r"^[WI]\d{4} \d\d:\d\d:\d\d|^WARNING: Logging before InitGoogle|^INFO: Created TensorFlow Lite")


def kill_tree(pid):
    """Kills a process and every process it started: terminate() alone would leave its ffmpeg renders running."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)],
                       capture_output=True, creationflags=server.NO_WINDOW)
    else:
        try:
            os.killpg(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


# What a log line is, for the page to colour and filter by: a stage, a problem, a warning, a success, ComfyUI's own, or dim.
LINE_KINDS = (("stage", re.compile(r"^(▶ Stage|=====)")), ("err", re.compile(r"^(❌|🚨)|\bError\b|Traceback")),
              ("warn", re.compile(r"^(⚠️|🛑)")), ("ok", re.compile(r"^(✅|✨|📦)")),
              ("comfy", re.compile(r"^🎛️ ComfyUI")), ("dim", re.compile(r"^(Deleted:|🧹)")))


def line_kind(text):
    text = text.strip()
    return next((kind for kind, pattern in LINE_KINDS if pattern.search(text)), "")


class Job:
    """
    Tracks one process at a time. Rendering saturates the CPU and GPU, so a second
    concurrent run would only make both slower. Uploads hardly touch either, so
    they get a Job of their own and can run during a render.
    """

    def __init__(self, batches=False):
        self.lock = threading.Lock()
        # The runs' job, not the uploads': a Stop after this one it was asked for goes with the job it was asked of.
        self.batches = batches
        self.process = None
        # {"n": sequence number, "t": "HH:MM:SS", "text": ...}; the page appends by n.
        self.lines = []
        self.seq = 0
        # What the image or clip that just started should take, in seconds, for its line in the log.
        self.expected = None
        # Lines come from the pipeline's output and from ComfyUI's websocket at once.
        self._log_lock = threading.Lock()
        # The workflow file and options this run was started with, kept after it ends so it can still be looked at.
        self.workflow = None
        self.started_at = None
        self.finished_at = None
        self.returncode = None
        self.command = None
        self.progress = {}
        self.eta = None
        self.stopped = False
        self.closed = False
        self.pipeline = "shorts"

    @property
    def running(self):
        return self.process is not None and self.process.poll() is None

    @property
    def idle(self):
        """Past running: _drain is done with the last process too, so a new one can't get mixed up with it."""
        return self.process is None or self.finished_at is not None

    def start(self, argv, env=None, keep_log=False, pipeline="shorts"):
        with self.lock:
            if self.closed or not self.idle:
                return False
            eta = server.ETAS[pipeline](argv, env)
            if self.batches:
                batch_stop.clear()
            process = subprocess.Popen(
                argv,
                cwd=PROJECT_ROOT,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                # Unbuffered child output, otherwise the log only appears at the end.
                env={**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8", **(env or {})},
                creationflags=server.NO_WINDOW | server.priority_flags(),
                # Its own process group, so stop() can take ffmpeg down with it.
                start_new_session=os.name != "nt",
            )
            if not keep_log:
                self.lines = []
            self.started_at = datetime.now()
            self.first_line = self.seq  # Its own lines start after this, if the log was kept from the job before
            self.finished_at = None
            self.returncode = None
            self.command = " ".join(argv[1:])
            self.workflow = {"path": (env or {}).get("COMFYUI_WORKFLOW"), "pipeline": pipeline,
                             "options": eta_keys.options_in(argv) if pipeline == "image" else eta_keys.options_in_env(env)}
            self.progress = {}
            self.eta = eta
            self.pipeline = pipeline
            self.stopped = False
            self.process = process

        threading.Thread(target=self._drain, daemon=True).start()
        return True

    def _drain(self):
        process = self.process
        for line in process.stdout:
            line = line.rstrip()
            # ffmpeg's progress carriage-returns would flood the log.
            if not line or line.startswith("frame=") or line.startswith("[") or NATIVE_NOISE.match(line):
                continue
            entry = self.log(line)
            self.expected = None
            self._track(line)
            if self.expected is not None:
                # The log says whether it finished on time, sooner or later.
                entry["eta"] = self.expected
            # Keep memory bounded on long batches.
            if len(self.lines) > 2000:
                del self.lines[:500]
        process.wait()
        if process.returncode == 0:
            self.eta.finish()
        self.returncode = process.returncode
        self.finished_at = datetime.now()

    def log(self, text):
        with self._log_lock:
            self.seq += 1
            entry = {"n": self.seq, "t": datetime.now().strftime("%H:%M:%S"), "k": line_kind(text), "text": text}
            self.lines.append(entry)
        server.status_changed()
        return entry

    # Lines main.py and its modules print, turned into structured progress.
    PATTERNS = {
        "shorts": [
            ("run", re.compile(r"===== RUN (\d+)/(\d+) =====")),
            ("run_id", re.compile(r"Run folder: (run_\w+)")),
            ("stage", re.compile(r"\u25b6 Stage (\d+)/(\d+): (.+)")),
            ("scenes", re.compile(r"narration for (\d+) scenes|Generation for (\d+) scenes")),
            ("clip", re.compile(r"Clip (\d+)/(\d+) \u00b7 scene (\d+): (\d+)s ([\w-]+)")),
            ("rejected", re.compile(r"Rejected: (.*) \(attempt (\d+)/(\d+)\)")),
            ("clip_failed", re.compile(r"Scene .+ avatar clip not made; using stock footage\.")),
            ("render", re.compile(r"Processing Scene (\d+)")),
            ("upload", re.compile(r"\U0001f4fc (\d+)/(\d+): (.+)")),
        ],
        "video": [
            ("run_id", re.compile(r"Run folder: (run_\w+)")),
            ("stage", re.compile(r"\u25b6 Stage (\d+)/(\d+): (.+)")),
            ("shot", re.compile(r"Clip (\d+)/(\d+) \u00b7 (.+) \u00b7 (\d+)s")),
            ("retry", re.compile(r"(?:Rejected: |\u274c )(.*) \(attempt (\d+)/(\d+)\)")),
            ("part", re.compile(r"Preparing clip (\d+)/(\d+)")),
        ],
        "image": [
            ("run_id", re.compile(r"Run folder: (image_\w+)")),
            ("stage", re.compile(r"\u25b6 Stage (\d+)/(\d+): (.+)")),
            ("image", re.compile(r"Image (\d+)/(\d+) \u00b7 (.+)")),
            ("retry", re.compile(r"(?:Rejected: |\u274c )(.*) \(attempt (\d+)/(\d+)\)")),
        ],
        "music": [
            ("run_id", re.compile(r"Run folder: (music_\w+)")),
            ("stage", re.compile(r"\u25b6 Stage (\d+)/(\d+): (.+)")),
            ("song", re.compile(r"Song (\d+)/(\d+) \u00b7 (.+)")),
        ],
    }

    # What it is doing right now, in a word or two, for the line under the progress bars.
    # A stage starts with its own; a line from inside the stage narrows it down.
    STAGE_ACTIONS = {
        "Plan": "Planning", "Prompts": "Generating prompts", "Clips": "Rendering clips", "Images": "Rendering images",
        "Topic & script": "Writing script", "Voice": "Voicing", "Stock footage": "Fetching stock footage",
        "Avatar clips": "Rendering avatar clips", "Rendering scenes": "Composing scenes", "Stitching": "Stitching",
        "Upload": "Uploading", "Lyrics": "Writing lyrics", "Songs": "Making songs",
    }
    ACTIONS = [
        (re.compile(r"Starting the local (?:OpenH3-IR )?model"), "Starting local model"),
        (re.compile(r"OpenH3-IR: writing a brief"), "Enhancing prompt"),
        (re.compile(r"prompt enhancer is writing"), "Enhancing prompts"),
        (re.compile(r"is writing \d+ prompts?\b"), "Generating prompts"),
        # Only ComfyUI starting up: "Waiting for ComfyUI to finish clearing its models" (before the local model starts)
        # isn't, and was brought back once the model was ready, so prompts being written read "Starting ComfyUI".
        (re.compile(r"Waiting for ComfyUI to start|ComfyUI is starting"), "Starting ComfyUI"),
        (re.compile(r"Voicing the narration|narration for \d+ scenes|Starting Audio Generation"), "Voicing narration"),
        (re.compile(r"Rendering the whole H3 Multishot take"), "Rendering take"),
        (re.compile(r"Clip \d+/\d+ ·|OpenH3-IR prompt:"), "Rendering clip"),
        (re.compile(r"Image \d+/\d+ ·"), "Rendering image"),
        (re.compile(r"Song \d+/\d+ ·"), "Making song"),
        (re.compile(r"Rejected: |❌ .*\(attempt \d+/\d+\)"), "Retrying"),
        (re.compile(r"Preparing clip \d+/\d+"), "Preparing clips"),
        (re.compile(r"Processing Scene \d+"), "Composing scenes"),
        (re.compile(r"H3 Infinite is stitching"), "Stitching in ComfyUI"),
        (re.compile(r"Stitching"), "Stitching"),
        (re.compile(r"Upscaling"), "Upscaling"),
        (re.compile(r"Uploading to YouTube"), "Uploading"),
    ]

    MODEL_STARTING = "Starting local model"
    MODEL_READY = re.compile(r"Local model ready")

    # Lines that start or end something the ETA times on its own (core/eta_keys.py LocalModelTimer).
    EVENTS = [
        ("model_start", re.compile(r"Starting the local (?:OpenH3-IR )?model")),
        ("model_ready", re.compile(r"Local model ready")),
        ("enhance", re.compile(r"OpenH3-IR: writing a brief")),
        ("enhanced", re.compile(r"OpenH3-IR prompt:")),
        ("planned", re.compile(r"^\s*🎞️? (?!Continuing|Fixed clip length)")),
        ("take", re.compile(r"Rendering the whole H3 Multishot take")),
    ]

    def _track(self, line):
        # When what it is doing changes, so Status can say how long it has been at it: a long step, such as OpenH3-IR
        # writing a clip's prompt from several images, otherwise looks stuck.
        before = self.progress.get("action")
        try:
            self._track_line(line)
        finally:
            if self.progress.get("action") != before:
                self.progress["action_started"] = time.time()

    def _expect(self):
        expected = getattr(self.eta, "expected", None)
        try:
            seconds = expected() if expected else None
        except Exception:  # Only for the log: never let it stop the run's tracking.
            seconds = None
        self.expected = round(seconds) if isinstance(seconds, (int, float)) and not isinstance(seconds, bool) else None

    def _track_line(self, line):
        p = self.progress
        if self.eta is not None and hasattr(self.eta, "line"):
            self.eta.line(line)  # Every line, its own kinds included: the image ETA follows the prompts' writing in tokens
        tokens = re.fullmatch(r"Local LLM: (\d+(?:\.\d+)?) tok/s \| (\d+) total tok", line)
        if tokens:
            p["tokens"] = {"per_second": float(tokens.group(1)), "total": int(tokens.group(2))}
            return
        if line.startswith(("Local LLM: idle", "Local LLM: telemetry unavailable", "Local LLM complete:")):
            p.pop("tokens", None)
            return
        if self.eta is not None and hasattr(self.eta, "event"):
            self.eta.event(next((kind for kind, pattern in self.EVENTS if pattern.search(line)), "line"))
        action = next((label for pattern, label in self.ACTIONS if pattern.search(line)), None)
        if action == self.MODEL_STARTING and p.get("action") != self.MODEL_STARTING:
            p["action_before_model"] = p.get("action")
        if action:
            p.pop("tokens", None)
            p["action"] = action
        elif self.MODEL_READY.search(line) and p.get("action") == self.MODEL_STARTING:
            # Started: it is now doing what it was started for (writing the prompts, say), not starting any more.
            p["action"] = p.pop("action_before_model", None) or "Local model working"
        if self.pipeline == "video" and line.startswith("✅ Upscaled: "):
            p["upscaled_file"] = os.path.basename(line.removeprefix("✅ Upscaled: ").strip())
        for kind, pattern in self.PATTERNS[self.pipeline]:
            m = pattern.search(line)
            if not m:
                continue
            if kind == "run":
                p["run"] = [int(m.group(1)), int(m.group(2))]
                self.eta.video(int(m.group(1)), int(m.group(2)))
            elif kind == "run_id":
                p["run_id"] = m.group(1)
            elif kind == "stage":
                p.pop("tokens", None)
                p["stage"] = [int(m.group(1)), int(m.group(2)), m.group(3).strip()]
                p["stage_started"] = time.time()
                p.pop("detail", None)
                p["action"] = self.STAGE_ACTIONS.get(p["stage"][2], p["stage"][2])
                self.eta.stage(*p["stage"])
            elif kind == "scenes":
                p["scenes"] = int(m.group(1) or m.group(2))
                self.eta.scenes(p["scenes"])
            elif kind == "clip":
                p["detail"] = f"Clip {m.group(1)} of {m.group(2)} - scene {m.group(3)}, {m.group(4)}s {m.group(5)}"
                self.eta.clip(int(m.group(1)), int(m.group(2)), int(m.group(4)))
            elif kind == "rejected":
                self.eta.clip_rejected(int(m.group(2)), int(m.group(3)), m.group(1))
            elif kind == "clip_failed":
                self.eta.clip_failed()
            elif kind == "render":
                total = p.get("scenes")
                p["detail"] = f"Scene {m.group(1)}" + (f" of {total}" if total else "")
                self.eta.scene()
            elif kind == "shot":
                p["detail"] = f"Clip {m.group(1)} of {m.group(2)}: {m.group(3)}, {m.group(4)}s"
                self.eta.clip(int(m.group(1)), int(m.group(2)), int(m.group(4)))
                self._expect()
            elif kind == "image":
                p["detail"] = f"Image {m.group(1)} of {m.group(2)}: {m.group(3)}"
                self.eta.image(int(m.group(1)), int(m.group(2)))
                self._expect()
            elif kind == "song":
                p["detail"] = f"Song {m.group(1)} of {m.group(2)}: {m.group(3)}"
                self.eta.song(int(m.group(1)), int(m.group(2)))
                self._expect()
            elif kind == "retry":
                self.eta.clip_retry(int(m.group(2)), int(m.group(3)), m.group(1))
            elif kind == "part":
                p["detail"] = f"Preparing clip {m.group(1)} of {m.group(2)}"
            elif kind == "upload":
                p["upload"] = [int(m.group(1)), int(m.group(2)), m.group(3).strip()]
            return

    def stop(self, failed=False):
        """
        Kills the process and everything it started, and waits for it to go.
        False if nothing was running, or if it survived: then `running` stays True.
        """
        with self.lock:
            if not self.running:
                return False
            self.stopped = not failed
            pid = self.process.pid
            kill_tree(pid)
            try:
                self.process.wait(timeout=server.STOP_WAIT)
            except subprocess.TimeoutExpired:
                self.stopped = False
                self.log(f"⚠️ Could not stop process {pid}.")
                return False
            self.log("Generation stopped after a fatal ComfyUI error." if failed else "🛑 Stopped by user.")
        return True

    def close(self):
        """Nothing starts from here on, so a job can't slip in while the server shuts down."""
        with self.lock:
            self.closed = True

    @property
    def uploading(self):
        """In a run's own Upload step, when its video sits in Ready with no topic recorded yet."""
        return self.running and self.progress.get("stage", [None, None, None])[2] == "Upload"

    def snapshot(self):
        return {
            "running": self.running,
            "lines": list(self.lines),
            "returncode": self.returncode,
            "stopped": self.stopped,
            "command": self.command,
            "pipeline": self.pipeline,
            "started_at": self.started_at.strftime("%H:%M:%S") if self.started_at else None,
            "elapsed": int(((self.finished_at or datetime.now()) - self.started_at).total_seconds()) if self.started_at else 0,
            "progress": {**self.progress,
                         "stage_elapsed": int(time.time() - self.progress["stage_started"])
                         if "stage_started" in self.progress else 0,
                         "action_elapsed": int(time.time() - self.progress["action_started"])
                         if "action_started" in self.progress else None,
                         "eta": self.eta.estimate() if self.eta and self.running else None},
        }


RUN_COUNT = re.compile(r"^(\d+ (?:images?|videos?|clips?|films?))(?::\s*(.*))?$", re.S)


def new_run_line(item):
    """
    The log's line as the next job in the queue starts: "===== New run, 20 images ===== its title", which the page
    shows as two lines. How many comes from its label ("20 images: …") or the start of its detail ("1:00 film · …").
    """
    label = (item.get("label") or "").strip()
    count = RUN_COUNT.match(label)
    if count:
        what, title = count.group(1), (count.group(2) or "").strip()
    else:
        first = (item.get("detail") or "").split(" · ")[0].strip()
        what, title = (first if re.search(r"\d", first) else ""), label
    return f"===== New run{', ' + what if what else ''} ===== {title}".rstrip()


class JobQueue:
    """
    The jobs waiting for a Job, oldest first, each keeping the options it was
    queued with. A failed job doesn't stop the ones after it, as in a batch.
    Stop does: pressing it means nothing should start by itself, so what is
    queued waits for Resume. Pending jobs stay until the user starts or removes
    them. A versioned `<queue>_state.json` ledger beside the legacy queue path
    brings waiting work back after a Shut down or crash, on hold for the same reason.
    """

    KEPT_RESULTS = 20  # Finished keeps the last twenty, saved beside the queue so they outlast a restart
    def __init__(self, job, prepare, blocked=lambda: False, path=None):
        self.job = job
        self.prepare = prepare  # Last step before a job starts; returns why it can't run, or None.
        self.blocked = blocked
        self.path = path
        self.lock = threading.RLock()  # snapshot_with_job() holds it around snapshot()
        self.items = []
        self.current = None
        self.results = []
        self.held = False
        self.next_id = 1
        self.persistence_error = None
        self._needs_migration = False
        self.watcher = None
        self._restore()

    @property
    def results_path(self):
        """The legacy Finished file path retained for migration and compatibility."""
        return os.path.splitext(self.path)[0] + "_finished.json" if self.path else None

    @property
    def ledger_path(self):
        """The `<queue>_state.json` atomic versioned snapshot for all persisted state."""
        return os.path.splitext(self.path)[0] + "_state.json" if self.path else None

    @staticmethod
    def _validate_item(item, require_id=True):
        if not isinstance(item, dict) or not isinstance(item.get("label"), str):
            raise ValueError("each queued item must be an object with a label")
        if require_id and (not isinstance(item.get("id"), int) or isinstance(item.get("id"), bool) or item["id"] < 1):
            raise ValueError("each queued item must have a positive integer id")
        argv = item.get("argv")
        if not isinstance(argv, list) or not argv or not all(isinstance(arg, str) for arg in argv):
            raise ValueError("each queued item must have a non-empty argv list of strings")

    @classmethod
    def _validate_results(cls, results):
        if not isinstance(results, list):
            raise ValueError("results must be a list")
        for result in results:
            if not isinstance(result, dict) or not isinstance(result.get("label"), str):
                raise ValueError("each result must be an object with a label")
            job_id = result.get("job_id")
            if job_id is not None and (not isinstance(job_id, int) or isinstance(job_id, bool) or job_id < 1):
                raise ValueError("result job ids must be positive integers")
            if result.get("job") is not None:
                cls._validate_item(result["job"], require_id=False)

    @classmethod
    def _validate_ledger(cls, ledger):
        if (not isinstance(ledger, dict) or not isinstance(ledger.get("version"), int)
                or isinstance(ledger.get("version"), bool) or ledger["version"] != 1):
            raise ValueError("the ledger must be a version 1 object")
        items = ledger.get("items")
        current = ledger.get("current")
        results = ledger.get("results")
        next_id = ledger.get("next_id")
        held = ledger.get("held")
        if not isinstance(items, list):
            raise ValueError("items must be a list")
        for item in items:
            cls._validate_item(item)
        if current is not None:
            cls._validate_item(current)
        cls._validate_results(results)
        if not isinstance(next_id, int) or isinstance(next_id, bool) or next_id < 1:
            raise ValueError("next_id must be a positive integer")
        if not isinstance(held, bool):
            raise ValueError("held must be a boolean")
        identifiers = [item["id"] for item in items]
        if current:
            identifiers.append(current["id"])
        if len(identifiers) != len(set(identifiers)):
            raise ValueError("queued item ids must be unique")
        saved_ids = identifiers + [r["job_id"] for r in results if r.get("job_id") is not None]
        if len(saved_ids) != len(set(saved_ids)):
            places = {}
            for where, ids in (("queue", [item["id"] for item in items]), ("current", [current["id"]] if current else []),
                               ("Finished", [r["job_id"] for r in results if r.get("job_id") is not None])):
                for job_id in ids:
                    places.setdefault(job_id, []).append(where)
            repeated = {job_id: where for job_id, where in places.items() if len(where) > 1}
            raise ValueError(f"job ids must be unique across the queue and Finished (repeated: {repeated})")
        if saved_ids and next_id <= max(saved_ids):
            raise ValueError("next_id must be greater than every saved job id")

    def _persistence_failed(self, message):
        if self.persistence_error is None:
            self.persistence_error = message
            self.held = True
            self.job.log(
                f"⚠️ Queue persistence is blocked: {message} "
                "The saved files were left untouched; queued work will not run. "
                "Restore or repair the named file, then restart the panel."
            )

    def _restore(self):
        if not self.path:
            return
        if os.path.exists(self.ledger_path):
            try:
                with open(self.ledger_path, "r", encoding="utf-8") as f:
                    ledger = json.load(f)
                self._validate_ledger(ledger)
                self.items = ledger["items"]
                self.current = ledger["current"]
                self.results = ledger["results"][-self.KEPT_RESULTS:]
                self.next_id = ledger["next_id"]
                self.held = bool(ledger["held"] or self.items or self.current)
            except (OSError, ValueError, TypeError, KeyError) as error:
                self._persistence_failed(f"could not read {self.ledger_path}: {error}")
                return
            if self.current is not None:
                interrupted = {**self.current, "waited": True, "interrupted": True}
                self.current = None
                self.items.insert(0, interrupted)
                self.held = True
                self._needs_migration = True
            return

        # Legacy queue and Finished files remain in place as a recovery copy.
        source = self.path
        try:
            queue_exists = os.path.exists(self.path)
            results_exists = os.path.exists(self.results_path)
            if queue_exists:
                source = self.path
                with open(self.path, "r", encoding="utf-8") as f:
                    items = json.load(f)
                if not isinstance(items, list):
                    raise ValueError("the legacy queue must be a list")
                for item in items:
                    self._validate_item(item)
                items = [{**item, "waited": True} for item in items]
            else:
                items = []
            if results_exists:
                source = self.results_path
                with open(self.results_path, "r", encoding="utf-8") as f:
                    results = json.load(f)
                self._validate_results(results)
            else:
                results = []
            identifiers = [item["id"] for item in items]
            result_ids = [r["job_id"] for r in results if r.get("job_id") is not None]
            self.items = items
            self.results = results[-self.KEPT_RESULTS:]
            self.next_id = max(identifiers + result_ids, default=0) + 1
            self.held = bool(items)
            self._needs_migration = queue_exists or results_exists
        except (OSError, ValueError, TypeError, KeyError) as error:
            self._persistence_failed(f"could not migrate {source}: {error}")

    def _save_results(self):
        return self._save_snapshot(allow_closed=True)

    def forget(self, run_id=None, film=None):
        """Takes out of Finished what was deleted from Output: the lines for that run or that film."""
        with self.lock:
            kept = [result for result in self.results
                    if not ((run_id and result.get("run_id") == run_id) or (film and result.get("film") == film))]
            if len(kept) != len(self.results):
                self.results = kept
                self._save_results()

    def clear_results(self, job_ids=None):
        """Clears the selected results, or all when no selection is given. Their files stay."""
        with self.lock:
            self.results = [] if job_ids is None else [r for r in self.results if r.get("job_id") not in job_ids]
            self._save_results()

    def forget_result(self, job_id):
        """Takes one job off Finished (a swipe). What it made stays. Returns whether it was there."""
        with self.lock:
            kept = [result for result in self.results if result.get("job_id") != job_id]
            forgotten = len(kept) != len(self.results)
            if forgotten:
                self.results = kept
                self._save_results()
            return forgotten

    def _save(self):
        # Once closed, the ledger keeps what was queued at Shut down.
        if not self.path or self.job.closed:
            return not self.job.closed
        return self._save_snapshot()

    def _activate(self):
        if self.persistence_error:
            return False
        if not server.PANEL_OWNER.acquire():
            self._persistence_failed(server.PANEL_OWNER.error or f"could not acquire ownership of {server.PANEL_OWNER.path}")
            return False
        if self._needs_migration:
            return self._write_ledger()
        return True

    def _write_ledger(self):
        saved_ids = [item["id"] for item in self.items]
        if self.current:
            saved_ids.append(self.current["id"])
        saved_ids.extend(result["job_id"] for result in self.results if result.get("job_id") is not None)
        if saved_ids:
            self.next_id = max(self.next_id, max(saved_ids) + 1)
        ledger = {"version": 1, "items": self.items, "current": self.current,
                  "results": self.results, "next_id": self.next_id, "held": self.held}
        temporary = None
        try:
            self._validate_ledger(ledger)
            directory = os.path.dirname(self.ledger_path) or "."
            os.makedirs(directory, exist_ok=True)
            for _ in range(10):
                temporary = f"{self.ledger_path}.{os.getpid()}.{threading.get_ident()}.{secrets.token_hex(4)}.tmp"
                try:
                    descriptor = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                    break
                except FileExistsError:
                    continue
            else:
                raise OSError("could not create a unique ledger staging file")
            with os.fdopen(descriptor, "w", encoding="utf-8") as f:
                json.dump(ledger, f, ensure_ascii=False, allow_nan=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(temporary, self.ledger_path)
            temporary = None
            if os.name != "nt":
                try:
                    folder_fd = os.open(directory, os.O_RDONLY)
                    try:
                        os.fsync(folder_fd)
                    finally:
                        os.close(folder_fd)
                except OSError:
                    pass
            self._needs_migration = False
            return True
        except (OSError, TypeError, ValueError) as error:
            self._persistence_failed(f"could not write {self.ledger_path}: {error}")
            return False
        finally:
            if temporary and os.path.exists(temporary):
                try:
                    os.remove(temporary)
                except OSError:
                    pass

    def _save_snapshot(self, allow_closed=False):
        server.status_changed()
        if not self.path:
            return True
        if not allow_closed and self.job.closed:
            return False
        with self.lock:
            if not self._activate():
                return False
            return self._write_ledger()

    def _ensure_watcher(self):
        # Here and not at import: gunicorn forks after importing, and threads don't survive that.
        if not self.watcher:
            self.watcher = threading.Thread(target=self._watch, daemon=True)
            self.watcher.start()

    def add(self, item):
        """Starts the job if nothing is ahead of it, otherwise queues it. Returns True if it is queued."""
        edit_id = request.form.get("queue_edit_id", type=int) if has_request_context() else None
        edit_token = request.form.get("queue_edit_token") if edit_id else None
        # Generate's "Add to pending": it waits in the queue until it's started.
        generating = has_request_context() and request.path.startswith("/generate/")
        if (generating and request.form.get("start_later")) or (has_request_context() and request.args.get("later")):
            item["later"] = True
        # Generate's "Add to top of queue", or Pending's arrow on a stopped run: ahead of everything already waiting.
        asked_top = has_request_context() and ((generating and request.form.get("queue_top")) or request.args.get("top"))
        to_top = not item.get("later") and bool(asked_top)
        # A stopped run sent on from Pending (?pending=1): only its top-of-queue arrow starts it with nothing running.
        # Retry in Finished and Make them after a review start it as before.
        from_pending = has_request_context() and bool(request.args.get("pending"))
        with self.lock:
            self._ensure_watcher()
            if edit_id is not None:
                old = next((entry for entry in self.items if entry["id"] == edit_id), None)
                if not old or not edit_token or old.get("edit_token") != edit_token or old.get("pipeline") != item.get("pipeline"):
                    item["error"] = "That queued job changed or is no longer being edited. Open its setup again."
                    return True
                item["id"] = edit_id
                item["waited"] = True
                self.put_back_edited(old, item, later=bool(item.get("later")), top=to_top)
                if generating and to_top and not self.job.running:
                    self.held = True
                self._save()
                self._advance()
                return item in self.items
            if self.current and self.job.idle:
                self._finish_current()
            item["id"] = self.next_id
            self.next_id += 1
            hold_top = generating and to_top and not self.job.running
            if hold_top:
                self.held = True
            idle = self.job.idle and not self.current
            if from_pending and not to_top and idle and not item.get("later"):
                # Into the queue, not started: it waits there for Resume.
                self.held = True
            # On hold and nothing running: this one starts now, and what was waiting stays on hold.
            elif self.held and not hold_top and idle and not item.get("later"):
                if not self.blocked():
                    self.held = bool(self.items)
                    item["waited"] = False
                    self._start(item)
                    return False
                # Something holds up starting for a moment (ComfyUI being cleared after the last run, or restarted, or
                # the prompt writer busy): first in line, started as soon as it's free (_advance). Before, it joined the
                # held queue and never started, though Generate had said it would.
                item["start_next"] = True
                self.items.insert(0, item)
                item["waited"] = True
                self._save()
                return True
            # Ahead of those waiting to be started, which stay at the end.
            at = len(self.items) if item.get("later") else 0 if to_top else next((i for i, waiting in enumerate(self.items) if waiting.get("later")), len(self.items))
            self.items.insert(at, item)
            if self.job is server.job and self.job.running and batch_stop.requested():
                self.held = True
            self._advance()
            item["waited"] = item in self.items
            self._save()
            return item["waited"]

    def put_back_edited(self, old, item, later=False, top=False):
        """
        An edited job, saved in place of old: Add to pending puts it at Pending's end, Add to top first in the queue,
        and Save back where it was, at its place in the list, in the queue or in Pending as it was before editing.
        """
        at = self.items.index(old)
        was_queued = old.get("edit_from_queue", not old.get("later"))
        self.items.remove(old)
        for key in ("edit_token", "edit_from_queue"):
            item.pop(key, None)
        if later:
            item["later"] = True
            self.items.append(item)
            return
        if top or was_queued:
            item.pop("later", None)
        else:
            item["later"] = True
        self.items.insert(0 if top else at, item)

    def _watch(self):
        while True:
            time.sleep(0.5)
            with self.lock:
                self._advance()

    def _advance(self):
        if self.persistence_error:
            return
        if self is server.run_queue and self.current and self.job.running and live_crash_reason(self.job):
            # A crashed sampler can leave the pipeline waiting forever instead of exiting.
            if not self.job.stop(failed=True):
                return
        if self.current and self.job.idle:
            self._finish_current()
        if not self.items:
            self.held = False
        elif self.job.idle and self.held and self.items[0].get("start_next"):
            # Generated while the queue was held and idle, but something held up starting it: now it goes, on its own.
            if self.blocked():
                return
            item = self.items.pop(0)
            item.pop("start_next", None)
            self.held = bool(self.items)
            self._start(item)
        elif self.job.idle and not self.held:
            # The first that may start: one waiting to be started lets those behind it go first.
            ready = next((i for i, waiting in enumerate(self.items) if not waiting.get("later")), None)
            # Asked only with one ready: being asked closes the prompt writer's warm model (warm_writer_in_the_way).
            if ready is None or self.blocked():
                return
            item = self.items.pop(ready)
            self._start(item)

    def _finish_current(self):
        item, self.current = self.current, None
        # Before the next job can start: what this one loaded would otherwise stay in memory under it.
        if self.job.batches:
            ahead = None if self.held else next((waiting for waiting in self.items if not waiting.get("later")), None)
            if comfyui.frees_comfyui(item, ahead):
                # Not under the queue's lock: a busy ComfyUI can take seconds to answer, and the page's status waits on it.
                comfyui._comfy_freeing = True  # The queue waits for it (server.run_queue's blocked)
                threading.Thread(target=comfyui.free_comfyui, daemon=True).start()
        code = self.job.returncode
        # Noted before _record: its hooks can start the next job, whose progress would replace this run's id.
        if self.job.stopped:
            # Read now: recording it can start the next job, whose progress replaces this run's id.
            run_id, alone = (self.job.progress or {}).get("run_id") or item.get("resume"), not self.ready_waiting()
            server.note_outcome(self.job, item, server.STOPPED)
            self._record(item, "stopped", save=False)
            self._rejoin_stopped(item, run_id, alone, save=False)
            self._save()
        elif code == 0:
            if self is server.run_queue and item.get("pipeline") == "video":
                run_id = (self.job.progress or {}).get("run_id") or item.get("resume")
                state = server.PIPELINES["video"].load_run(run_id) if run_id else None
                if state and state.prompt_warning_pending:
                    argv = server.PIPELINES["video"].resume_argv(state)
                    if item.get("first_only"):
                        argv += ["--first-only"]
                    waiting = {**item, "argv": argv, "resume": state.id, "later": True, "waited": True,
                               "plan_only": False, "prompt_warnings": state.prompt_warnings,
                               "estimate": server.PIPELINES["video"].estimate(argv, item.get("env") or {})}
                    self.items.append(waiting)
                    self._save()
                    server._runs_cache["at"] = 0.0
                    return
            server.note_outcome(self.job, item, server.NOT_RENDERED if item.get("plan_only") else server.FIRST_ONLY if item.get("first_only") else None)
            self._record(item, "done")
        else:
            reason = restart_reason(self.job, code) if self is server.run_queue else None
            if reason:
                if not item.get("aimdo_retried"):
                    self._retry_after_restart(item, reason)
                    return
                self.job.log(f"❌ {reason[0].upper()}{reason[1:]} came again after a restart: it goes to Failed, and "
                             "ComfyUI restarts once more for what comes next.")
                comfyui.restart_comfyui_in_background()
            # In plain words, with what to do, when it's a failure we know; the run's own lines under it.
            plain, said = explain_failure(self.job, code)
            server.note_outcome(self.job, item, {"outcome": "failed", "why": f"{plain}\n\nFrom its log:\n{said}" if plain else said})
            self._record(item, "failed", plain or f"exit {code}")
            if self.items:
                self.job.log(f"❌ {item['label']} failed (exit {code}).")

    def _rejoin_stopped(self, item, run_id, alone, save=True):
        """
        A job stopped or paused rejoins the queue at the bottom, after what waits to run and before Pending: to
        continue its saved run where it got to, or, having saved nothing yet, to start over with its settings. One that
        only wrote prompts to read first stays under Stopped runs: going on would make them without your reading them.
        run_id: the run it saved, if any; alone: nothing else was waiting to run when it stopped.
        """
        if self is not server.run_queue:
            return
        again = {**{key: value for key, value in item.items() if key not in self.TRANSIENT_KEYS}, "waited": True}
        if run_id:
            pipeline = server.PIPELINES.get(item.get("pipeline"))
            state = pipeline.load_run(run_id) if pipeline and hasattr(pipeline, "resume_argv") else None
            # Stopped at its start: its run named (its folder) but nothing saved in it yet, as an image set is while its
            # prompts are written. Nothing to continue: it starts over with its settings, as one stopped sooner does.
            # Before, it went from the queue and its Stopped line named a run that isn't there: it was gone.
            if not state and not item.get("resume"):
                run_id = None
            elif not state or item.get("plan_only"):
                return
        if not run_id and self.results and self.results[-1].get("job_id") == item.get("id"):
            self.results.pop()  # Nothing made: no Stopped line for it, as it is in the queue again
        if run_id:
            argv = pipeline.resume_argv(state)
            # A preview run stays one: continuing would otherwise make every clip.
            again["argv"] = argv + ["--first-only"] if "--first-only" in (item.get("argv") or []) else argv
            again["resume"] = run_id
            # What's left of it, timed again: what it made already takes no more time.
            again["estimate"] = rejoined_estimate(pipeline, again) or again.get("estimate")
        again["id"] = self.next_id
        self.next_id += 1
        # Nothing else waiting to run: held, or it would start straight away again.
        if alone:
            self.held = True
        self.items.insert(next((i for i, waiting in enumerate(self.items) if waiting.get("later")), len(self.items)), again)
        if save:
            self._save()
        server._runs_cache["at"] = 0.0

    def ready_waiting(self):
        """Whether a job waits to run (not one in Pending)."""
        return any(not waiting.get("later") for waiting in self.items)

    def _retry_after_restart(self, item, reason):
        """
        First failure of a kind that ComfyUI is restarted for (restart_reason): ComfyUI is force-restarted and the job
        goes first in line, to continue its saved run when it made one (its prompts are kept) or start over when it didn't.
        """
        retry = {**item, "aimdo_retried": True, "waited": True}
        retry.pop("later", None)
        run_id = (self.job.progress or {}).get("run_id")
        pipeline = server.PIPELINES.get(item.get("pipeline"))
        if run_id and not item.get("resume") and pipeline and hasattr(pipeline, "resume_argv"):
            state = pipeline.load_run(run_id)
            if state:
                argv = pipeline.resume_argv(state)
                # A preview run stays one: continuing would otherwise make every clip.
                retry["argv"] = argv + ["--first-only"] if "--first-only" in (item.get("argv") or []) else argv
                retry["resume"] = run_id
                retry["estimate"] = rejoined_estimate(pipeline, retry) or retry.get("estimate")
        restarting = comfyui.restart_comfyui_in_background()
        for hook in server.RETRY_HOOKS:
            try:
                hook(item, reason)
            except Exception as e:  # noqa: BLE001
                server.app.logger.error("A retry wasn't told: %s", e)
        self.job.log(f"⚠️ The run failed ({reason}): "
                     + ("restarting ComfyUI, then trying once more." if restarting else "trying once more."))
        self.items.insert(0, retry)
        self._save()

    def _start(self, item):
        if self.persistence_error:
            if item not in self.items and self.current is not item:
                self.items.insert(0, item)
            self.held = True
            return False
        self.current = item
        if not self._activate():
            self.current = None
            if item not in self.items:
                self.items.insert(0, item)
            self.held = True
            return False
        if item.get("waited"):
            self.job.log(new_run_line(item))
        # Record ownership before preflight or process creation. A crash at any
        # point after this snapshot restores the job on hold instead of losing it.
        if not self._save():
            self.current = None
            if item not in self.items:
                self.items.insert(0, item)
            self.held = True
            return False
        try:
            error = self.prepare(item)
            if not error and not self._save():
                self.current = None
                if item not in self.items:
                    self.items.insert(0, item)
                self.held = True
                return False
            env = item.get("env")
            # A job that waited adds to the log, so the one before it can still be read.
            if not error and self.job.start(item["argv"], env, keep_log=item.get("waited", False), pipeline=item.get("pipeline", "shorts")):
                return
            error = error or "Another job took its place."  # A setup check, started in the moment between two jobs
        except Exception as e:  # One bad job must not take the watcher thread, and the queue, down with it
            error = str(e)
        self.current = None
        item["error"] = error
        self.job.log(f"⚠️ Skipped {item['label']}: {error}")
        self._record(item, "skipped", error)
        return False

    def _record(self, item, outcome, note=None, save=True):
        server.notify_ended(item, outcome, note, self.job)
        run_id = ((self.job.progress or {}).get("run_id") or item.get("resume")) if outcome != "skipped" and self is server.run_queue else None
        state = server.PIPELINES[item["pipeline"]].load_run(run_id) if run_id and item.get("pipeline") in server.PIPELINES else None
        film = os.path.basename(state.final) if state and getattr(state, "final", None) else None
        if not state or (item.get("pipeline") in ("image", "video") and not state.shots):
            run_id = None
        argv = item.get("argv") or []
        if outcome == "done" and "pipelines.video.upscale" in argv:
            film = (self.job.progress or {}).get("upscaled_file")
        position = None
        if outcome == "done" and "pipelines.image.upscale" in argv and "--image" in argv[:-1] and argv[argv.index("--image") + 1].isdigit():
            position = int(argv[argv.index("--image") + 1]) + 1
        result = {"label": item["label"], "outcome": outcome, "note": note, "pipeline": item.get("pipeline"),
                  "run_id": run_id, "film": film, "position": position, "job_id": item.get("id"),
                  "at": datetime.now().strftime("%H:%M"), "t": time.time()}
        # Failed before a run was saved (a planning error, ComfyUI gone): the job itself is kept, so its settings can
        # go back to Pending instead of being lost with it.
        if outcome == "failed" and not run_id and self is server.run_queue:
            result["job"] = {key: value for key, value in item.items() if key not in self.TRANSIENT_KEYS}
        for hook in server.RECORD_HOOKS:
            try:
                hook(item, outcome, state, position, film)
            except Exception as e:  # One part of the panel failing must not lose the job's result
                server.app.logger.error("A job's end could not be followed up: %s", e)
        self.results.append(result)
        del self.results[:-self.KEPT_RESULTS]
        if save:
            self._save_results()

    # What a job picks up while it waits or runs, and that a recovered copy must start without.
    TRANSIENT_KEYS = ("id", "waited", "queued_at", "error", "later", "edit_token", "edit_from_queue",
                      "aimdo_retried")

    def recoverable(self):
        """The failed jobs that can still go back to Pending: their inputs must outlast the cleanup of old uploads."""
        with self.lock:
            return [result["job"] for result in self.results if result.get("job")]

    def requeue_failure(self, job_id):
        """
        Puts a failed job that left no saved run back in Pending, with the settings it had, to edit or start again.
        Returns its id in Pending, or None if there was none to put back.
        """
        with self.lock:
            result = next((result for result in self.results if result.get("job_id") == job_id
                           and result.get("outcome") == "failed" and not result.get("run_id") and result.get("job")), None)
            if not result:
                return None
            self.results.remove(result)
            self._ensure_watcher()
            # A new number: the old one names the failure, which is gone now.
            item_id = self.next_id
            self.next_id += 1
            self.items.append({**result["job"], "id": item_id, "later": True, "waited": True})
            self._save()
            self._save_results()
            self._advance()
            return item_id

    def dismiss_failure(self, job_id):
        """Forgets a failure that has no saved run to retry. Returns whether there was one."""
        with self.lock:
            kept = [result for result in self.results
                    if not (result["job_id"] == job_id and result["outcome"] == "failed" and not result["run_id"])]
            dismissed = len(kept) != len(self.results)
            self.results = kept
            if dismissed:
                self._save_results()
            return dismissed

    def hold(self):
        with self.lock:
            self.held = bool(self.items)
            self._save()

    def resume(self):
        with self.lock:
            self._ensure_watcher()
            if not self._activate():
                self.held = True
                return
            self.held = False
            if not self._save():
                self.held = True
                return
        # Starting the next job can take seconds (ComfyUI checks): not while the page's request waits on it.
        threading.Thread(target=self._advance_locked, daemon=True).start()

    def _advance_locked(self):
        with self.lock:
            self._advance()

    def start(self, item_id, top=False):
        """
        Puts a pending job in the queue, at its end (the top: ahead of what waits there): it starts when the queue gets
        to it, and waits while the queue is on hold. With nothing running, only the top starts it, now, and what else
        is waiting keeps its hold; put at the end, it waits for Resume, as the queue goes on hold.
        """
        with self.lock:
            item = next((item for item in self.items if item["id"] == item_id), None)
            if not item:
                return False
            if item.get("edit_token"):
                return False
            self._approve_prompt_warning(item)
            item.pop("later", None)
            self.items.remove(item)
            idle = self.job.idle and not self.current
            if top and idle and self.held:
                if not self.blocked():
                    self.held = any(not waiting.get("later") for waiting in self.items)
                    self._start(item)
                    self._save()
                    return True
                item["start_next"] = True  # Started as soon as what holds it up is done (_advance)
            elif not top and idle:
                self.held = True
            # Ahead of those still pending, which stay at the end.
            at = 0 if top else next((i for i, waiting in enumerate(self.items) if waiting.get("later")), len(self.items))
            self.items.insert(at, item)
            self._advance()
            self._save()
            return True

    def pause(self, item_id):
        """Takes a waiting job out of the active queue: it goes to the end, waiting to be started."""
        with self.lock:
            item = next((item for item in self.items if item["id"] == item_id), None)
            if not item:
                return False
            item["later"] = True
            self.items.remove(item)
            self.items.append(item)
            self._advance()
            self._save()
            return True

    def run_now(self, item_id):
        """
        Runs one waiting job while nothing is running, ahead of the rest: a paused queue stays paused. Held up for a
        moment (a warm local model closing, ComfyUI being cleared): it goes first in line and starts once that's done
        ("waiting"). Before, the warm model began closing but the answer was that something was running, and it took a
        second tap.
        """
        with self.lock:
            if self.current and self.job.idle:
                self._finish_current()
            if not self.job.idle or self.current:
                return "not_ready", None
            item = next((item for item in self.items if item["id"] == item_id), None)
            if not item:
                return "not_found", None
            if item.get("edit_token"):
                return "not_ready", None
            self._approve_prompt_warning(item)
            self.items.remove(item)
            item.pop("later", None)
            if self.blocked():
                item["start_next"] = True  # Started by _advance as soon as nothing holds it up; the rest stay held
                self.items.insert(0, item)
                self.held = True
                self._save()
                return "waiting", None
            self.held = self.held and bool(self.items)
            self._start(item)
            if self.current is item:
                return "started", None
            return "failed", item.get("error", "Could not start the queued job.")

    def _approve_prompt_warning(self, item):
        if self is server.run_queue and item.get("pipeline") == "video" and item.get("resume"):
            state = server.PIPELINES["video"].load_run(item["resume"])
            if state and state.prompt_warning_pending:
                state.approve_prompts()
            item.pop("prompt_warnings", None)

    def reorder(self, ids):
        """
        Puts the waiting jobs in the order of these ids, as dragged on the page. One added since the page was drawn
        isn't in it, and stays where it was among the rest. Returns whether the order changed.
        """
        with self.lock:
            by_id = {item["id"]: item for item in self.items}
            wanted = [by_id[i] for i in dict.fromkeys(ids) if i in by_id]
            slots = iter(wanted)
            placed = {id(item) for item in wanted}
            order = [next(slots) if id(item) in placed else item for item in self.items]
            changed = order != self.items
            self.items = order
            self._advance()
            self._save()
            return changed

    def remove(self, item_id):
        with self.lock:
            kept = [item for item in self.items if item["id"] != item_id]
            removed = len(kept) != len(self.items)
            self.items = kept
            self._advance()
            self._save()
            return removed

    def close(self):
        """Lets nothing start again, and leaves what is waiting in the file. The running job is the caller's to stop."""
        with self.lock:
            self._save()
            self.job.close()
            self.items = []
            self.held = False

    def pending(self):
        """Every job not finished yet, the running one included."""
        with self.lock:
            self._advance()
            return ([self.current] if self.current else []) + list(self.items)

    def snapshot_with_job(self):
        """
        The job and this queue at one moment. Read apart, a status could fall between a job ending and the next one
        starting: the old job done and the queue already empty, so nothing at all for a poll.
        """
        with self.lock:
            return self.job.snapshot(), self.snapshot()

    def snapshot(self):
        with self.lock:
            self._advance()
            for item in ([self.current] if self.current else []) + list(self.items):
                described_continuation(item)
                named_comparison(item)
            argv_flag = lambda item, name: (item.get("argv") or [])[(item.get("argv") or []).index(name) + 1] \
                if name in (item.get("argv") or [])[:-1] else None
            public = lambda item: {**{key: item.get(key) for key in ("id", "label", "detail", "estimate", "videos", "pipeline", "later", "resume", "prompt_warnings")},
                                   "film": argv_flag(item, "--film"),
                                   "editing": bool(item.get("edit_token")),
                                   "continuation": bool(item.get("resume") and "--redo" not in (item.get("argv") or [])
                                                        and not server.upscale_queue_settings(item)),
                                   "facts": run_facts(item)}
            # A kept job's command line and environment stay on the server: the page only learns it can be recovered.
            shown = lambda result: {**{key: value for key, value in result.items() if key != "job"},
                                    "recoverable": bool(result.get("job"))}
            return {"items": [public(item) for item in self.items],
                    "current": public(self.current) if self.current else None,
                    "results": [shown(result) for result in self.results],
                    "held": self.held}


# How comparisons were said in the queue before they were named as tests, and how a new one says it.
OLD_COMPARISONS = ("LoRA and model files comparison", "model files comparison", "workflow and LoRA comparison", "workflow comparison",
                   "LoRA comparison", "LLM comparison", "exact prompt")


def named_comparison(item):
    """
    A comparison queued before it was named as a test ("LoRA comparison", or while its box said "exact prompt"), said
    now as a new one is: "LoRA strength test", "Model + VAE test", "Workflow test", "LLM test".
    """
    if item.get("pipeline") != "image":
        return
    from core import test_names
    env, detail = item.get("env") or {}, str(item.get("detail") or "")
    try:
        name = (test_names.of_shots(workflow_tests.shots({}, workflow_tests.in_env(env), 0)) if env.get(workflow_tests.ENV)
                else test_names.of_tests(lora_tests.in_env(env)) if LORA_TEST_ENV in env
                else "LLM test" if env.get(llm_tests.ENV) else None)
    except (ValueError, KeyError, TypeError):
        return
    if not name:
        return
    for old in OLD_COMPARISONS:
        if f" · {old}" in detail and (old != "exact prompt" or LORA_TEST_ENV in env):
            item["detail"] = detail.replace(f" · {old}", f" · {name}", 1)
            return


OLD_CONTINUATION = re.compile(r"^(Continue|Redo image (\d+)|Redo from shot (\d+))$")
WHOLE_COUNT = re.compile(r"^\d+ images?$")
LEFT_COUNT = re.compile(r"^\d+ images? left$")


def rejoined_estimate(pipeline, item):
    """A job continuing its saved run, timed for what it has left to make; None if it can't be (the caller keeps its own)."""
    estimate = getattr(pipeline, "estimate", None)
    if not estimate:
        return None
    try:
        return estimate(item.get("argv") or [], item.get("env") or {})
    except Exception:  # noqa: BLE001  The queue is drawn every poll: a time it can't work out must not stop it
        server.app.logger.exception("Could not time what is left of %s", item.get("resume"))
        return None


def described_continuation(item):
    """
    A saved run queued to continue before its queue box said what it makes ("Continue", "Redo image 3"), said now as
    a new one is, from the run: once, then kept with the job. A set stopped or paused back into the queue still says
    the count it was started with ("50 images"): that becomes what it has left ("32 images left"), once too. Its time
    is then what's left's too (estimate_left marks it done): one already saying what it has left, from before its time
    was, gets its time once on its own.
    """
    detail = str(item.get("detail") or "")
    first, _, rest = detail.partition(" · ")
    count_left = getattr(server.PIPELINES.get(item.get("pipeline")), "images_left", None)
    if (count_left and (WHOLE_COUNT.match(first) or (LEFT_COUNT.match(first) and not item.get("estimate_left")))
            and item.get("resume") and "--resume" in (item.get("argv") or [])
            and "--redo" not in item["argv"] and not server.upscale_queue_settings(item)):
        try:
            state = server.PIPELINES[item["pipeline"]].load_run(item["resume"])
        except Exception:  # The queue is drawn every poll: one unreadable run must not stop it
            state = None
        if state:
            item["detail"] = " · ".join([count_left(state), *([rest] if rest else [])])
            # Its time too, still the whole set's: what's left of it.
            item["estimate"] = rejoined_estimate(server.PIPELINES[item["pipeline"]], item) or item.get("estimate")
            item["estimate_left"] = True
        return
    old = OLD_CONTINUATION.match(detail)
    describe = getattr(server.PIPELINES.get(item.get("pipeline")), "continued_detail", None)
    if not old or not item.get("resume") or not describe:
        return
    try:
        state = server.PIPELINES[item["pipeline"]].load_run(item["resume"])
    except Exception:  # The queue is drawn every poll: one unreadable run must not stop it
        state = None
    if state:
        redo = old.group(2) or old.group(3)
        item["detail"] = describe(state, int(redo) if redo else None)


def item_upscale(item):
    """
    The upscale a queued job renders with, as Output's pill says it ("SeedVR2, denoise 0.1", "Latent, Fast, 1.5 MP"),
    or None: an image set's from its --option flags, a film's from COMFYUI_OPTIONS, a continuation's from its saved run.
    An upscale job (Upscale in the viewer) is one already, and says so itself.
    """
    pipeline, argv, env = item.get("pipeline"), item.get("argv") or [], item.get("env") or {}
    if pipeline not in ("image", "video") or server.upscale_queue_settings(item):
        return None
    if pipeline == "image":
        options = dict(argv[i + 1].split("=", 1) for i, value in enumerate(argv[:-1]) if value == "--option" and "=" in argv[i + 1])
    else:
        try:
            options = json.loads(env.get("COMFYUI_OPTIONS") or "{}")
        except ValueError:
            options = {}
    if not options and item.get("resume"):
        try:
            state = server.PIPELINES[pipeline].load_run(item["resume"])
        except Exception:  # The queue is drawn every poll: one unreadable run must not stop it
            state = None
        options = getattr(state, "options", None) or {}
    if not isinstance(options, dict):
        return None
    return pills.image_upscale_description(options) if pipeline == "image" else pills.latent_description(options)


# What a queued job's workflow and options give as its LoRAs, by (side, workflow, its saved time, options): the queue is
# drawn every poll, and working them out reads the workflow.
_queue_loras = {}


def item_loras(item):
    """
    The LoRAs a queued job renders with, as Output's pills say them ("realism_v2 (0.5)"): a LoRA comparison's each
    with the strengths it tries ("realism_v2 (0.5-2)"), or [] for none, or a workflow comparison's own (each workflow's).
    """
    pipeline, argv, env = item.get("pipeline"), item.get("argv") or [], item.get("env") or {}
    if pipeline not in ("image", "video") or server.upscale_queue_settings(item):
        return []
    try:
        # A comparison lists none: its line says it's one ("LoRA strength test"), each image says its own.
        if pipeline == "image" and (env.get(workflow_tests.ENV) or env.get(LORA_TEST_ENV)):
            return []
    except ValueError:
        return []
    workflow = env.get("COMFYUI_WORKFLOW")
    if not workflow:
        return []
    if pipeline == "image":
        options = dict(argv[i + 1].split("=", 1) for i, value in enumerate(argv[:-1]) if value == "--option" and "=" in argv[i + 1])
    else:
        try:
            options = json.loads(env.get("COMFYUI_OPTIONS") or "{}")
        except ValueError:
            options = {}
    if not options and item.get("resume"):
        try:
            state = server.PIPELINES[pipeline].load_run(item["resume"])
        except Exception:  # The queue is drawn every poll: one unreadable run must not stop it
            state = None
        options = getattr(state, "options", None) or {}
    if not isinstance(options, dict):
        return []
    try:
        key = (pipeline, workflow, os.path.getmtime(workflow), json.dumps(options, sort_keys=True))
    except (OSError, TypeError):
        return []
    if key not in _queue_loras:
        try:
            _queue_loras[key] = workflow_options.loras_used(workflow, options, pipeline)
        except Exception:  # A workflow that can't be read shows no LoRA, and the queue still draws
            _queue_loras[key] = []
        if len(_queue_loras) > 500:
            _queue_loras.pop(next(iter(_queue_loras)))
    return _queue_loras[key]


def run_facts(item):
    """What a run's title opens on: the workflow it renders with and the size it makes, as its options say."""
    argv, env = item.get("argv") or [], item.get("env") or {}
    flag = lambda name: argv[argv.index(name) + 1] if name in argv[:-1] else None
    count = flag("--count" if item.get("pipeline") == "image" else "--runs" if item.get("pipeline") == "shorts" else "")
    workflow = env.get("COMFYUI_WORKFLOW")
    size = item.get("resolution") or flag("--size") or env.get("AVATAR_SIZE")
    if not size and item.get("resume") and item.get("pipeline") in ("image", "video") and not server.upscale_queue_settings(item):
        state = server.PIPELINES[item["pipeline"]].load_run(item["resume"])
        if state and getattr(state, "width", None) and getattr(state, "height", None):
            size = f"{state.width}x{state.height}"
    if not size and server.upscale_queue_settings(item):
        size = f"{flag('--resolution')}p" if flag("--resolution") else f"{flag('--scale') or '2'}× upscale"
    if not size and flag("--aspect"):
        aspect, megapixels = flag("--aspect"), flag("--megapixels") or "1"
        size = f"{'Source aspect' if aspect == 'image' else aspect}" + (f" at {megapixels} MP" if megapixels != "image" else " · source size")
    if not size and item.get("pipeline", "shorts") == "shorts":
        size = (os.getenv("AVATAR_SIZE") or "736x1280").lower()
    upscale = item_upscale(item)
    return {"workflow": display_label(os.path.basename(workflow)) if workflow else "Built-in",
            "resolution": size or ("As the run was set up" if "--resume" in argv else "The workflow's own"),
            **({"count": int(count)} if count and count.isdigit() and int(count) > 0 else {}),
            **({"upscale": upscale} if upscale else {}),
            **({"loras": loras} if (loras := item_loras(item)) else {}),
            **({"prompt": item["prompt"]} if item.get("prompt") else {})}
