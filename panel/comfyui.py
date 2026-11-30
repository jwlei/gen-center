"""
ComfyUI as the panel runs it: whether it answers, starting, restarting and closing it, freeing its memory between jobs,
stopping what a stopped run left on it, and following what it is doing (ComfyMonitor, its websocket) and the GPU under it.
"""
import json
import os
import shutil
import socket
import subprocess
import threading
import time
from urllib.parse import urlparse

import requests
import websocket

from core.paths import comfyui_client_id, comfyui_url
from panel import jobs, server, settings


_comfyui_cache = {"at": 0.0, "online": False}


_comfyui_start_lock = threading.Lock()


_comfyui_start_requested_at = 0.0


_comfyui_process = None  # Only one this server started


# Seconds a run waits for a ComfyUI that Generate just launched to load its models.
COMFYUI_STARTUP_WAIT = 180


def _check_comfyui():
    url = comfyui_url()
    try:
        online = requests.get(f"{url}/system_stats", timeout=2).status_code == 200
    except requests.RequestException:
        online = False
    was = _comfyui_cache.get("online")
    # Not answering, yet its port is open: running, but too busy to reply, as when it pages for want of memory.
    _comfyui_cache.update(online=online, listening=online or _port_open(url), at=time.time())
    # ComfyUI just came: its workflows listed now, in the background, so none waits for them when opened.
    if server._warm_workflows["on"] and online and was is False:
        threading.Thread(target=server.warm_saved_workflows, daemon=True).start()


_comfyui_checking = threading.Lock()


def _check_comfyui_in_background():
    try:
        _check_comfyui()
    finally:
        _comfyui_checking.release()


def comfyui_online(wait=True):
    """
    Whether ComfyUI answers, checked at most every 10 seconds. wait=False is for the page's status: it answers with
    what was last found and checks again in the background, so a ComfyUI too busy to reply can't hold the page up.
    """
    if time.time() - _comfyui_cache["at"] > 10:
        if wait or not _comfyui_cache["at"]:
            _check_comfyui()
        elif _comfyui_checking.acquire(blocking=False):
            threading.Thread(target=_check_comfyui_in_background, daemon=True).start()
    return _comfyui_cache["online"]


def _port_open(url):
    parsed = urlparse(url)
    try:
        with socket.create_connection((parsed.hostname or "127.0.0.1", parsed.port or 80), timeout=1):
            return True
    except OSError:
        return False


def comfyui_listening():
    comfyui_online(wait=False)
    return _comfyui_cache.get("listening", False)


def ram_stats():
    """This PC's memory, in GB, or None without psutil: what ComfyUI runs short of first."""
    try:
        import psutil
        memory = psutil.virtual_memory()
    except Exception:
        return None
    return {"free": round(memory.available / 2 ** 30, 1), "total": round(memory.total / 2 ** 30, 1)}


# What each node of the workflows is doing, in plain words.
COMFY_LABELS = {
    "UNETLoader": "Loading the model", "UnetLoaderGGUF": "Loading the model", "CLIPLoader": "Loading the text encoder",
    "DualCLIPLoader": "Loading the text encoder", "DualCLIPLoaderGGUF": "Loading the text encoder",
    "VAELoader": "Loading the VAE", "VAELoaderKJ": "Loading the audio VAE",
    "LatentUpscaleModelLoader": "Loading the upscaler",
    "LoadImage": "Loading the reference image", "LoadAudio": "Loading the narration",
    "CLIPTextEncode": "Reading the prompt", "LTXVAudioVAEEncode": "Encoding the narration",
    "LTXVImgToVideoInplace": "Placing the reference image", "LTXVPreprocess": "Preparing the image",
    "SamplerCustomAdvanced": "Generating video", "LTXVLatentUpsampler": "Upscaling",
    "VAEDecodeTiled": "Decoding frames", "LTXVAudioVAEDecode": "Decoding audio",
    "VHS_VideoCombine": "Saving the video", "TextEncodeQwenImageEditPlus": "Reading the prompt", "KSampler": "Generating the image",
    "VAEEncode": "Encoding the image", "VAEDecode": "Decoding the image", "PreviewImage": "Saving the image",
    "VAEDecodeAudio": "Decoding audio", "MiniMaxH3SigmaShift": "Setting up the sampler", "ImageScale": "Sizing the image",
    # Herrgotts H3 Infinite Continuation Suite (pipelines/video/h3_infinite.py)
    "H3ContinuousStartV14": "Preparing the first clip", "H3ContinuousLoadLatent": "Loading the clip before",
    "H3ContinuousContinueV14": "Carrying on from the clip before",
    "H3ContinuousAnalyzeHandoverV14": "Finding where the next clip takes over",
    "H3ContinuousSaveLatent": "Saving the clip for the next one", "H3ContinuousStitchOutputV14": "Trimming the clip",
    "H3ContinuousStitchSavedChainV14": "Stitching the clips",
}


class ComfyMonitor:
    """
    Listens on ComfyUI's websocket (as the pipeline's client id, since ComfyUI
    only sends progress to the client that queued the job) and keeps the latest
    state: which node is running, sampling steps, queue size.
    """

    def __init__(self):
        self.lock = threading.Lock()
        self.state = {"connected": False, "queue": 0}
        self.nodes = {}
        self.samplers_seen = []
        # The last message of any kind, a sampler preview too: freeze_watch's sign that ComfyUI is getting on.
        self.heard_at = time.time()
        threading.Thread(target=self._loop, daemon=True).start()

    def _base(self):
        return comfyui_url()

    def _loop(self):
        client_id = comfyui_client_id()
        while True:
            url = self._base().replace("http", "ws", 1) + f"/ws?clientId={client_id}"
            try:
                ws = websocket.create_connection(url, timeout=10)
                ws.settimeout(None)
                with self.lock:
                    self.state["connected"] = True
                while True:
                    message = ws.recv()
                    self.heard_at = time.time()
                    if isinstance(message, str):  # Binary frames are sampler previews
                        self._handle(json.loads(message))
            except Exception:
                with self.lock:
                    self.state = {"connected": False, "queue": 0}
                time.sleep(5)

    def _load_nodes(self, prompt_id):
        """Node id -> class for the running prompt, from ComfyUI's queue."""
        try:
            queue = requests.get(f"{self._base()}/queue", timeout=5).json()
            for entry in queue.get("queue_running", []):
                if entry[1] == prompt_id:
                    return {k: v.get("class_type", "") for k, v in entry[2].items()}
        except Exception:
            pass
        return {}

    def _note(self, text, kind="🎛️ ComfyUI · "):
        """A line in the run's log, from ComfyUI's side: what it did, and how long it took."""
        if server.job.running:
            server.job.log(f"{kind}{text}")

    def _close(self):
        """Says what the node that just ended took, when it was worth saying: a second or more, or sampling steps."""
        s = self.state
        started, steps = getattr(self, "node_at", None), getattr(self, "node_steps", None)
        self.node_at = self.node_steps = None
        if started is None or not s.get("label") or s.get("node") is None:
            return
        seconds = time.time() - started
        if seconds >= 1 or steps:
            self._note(f"{s['label']}{f' · {steps} steps' if steps else ''} · {int(seconds)}s")

    def _handle(self, msg):
        kind, data = msg.get("type"), msg.get("data") or {}
        with self.lock:
            s = self.state
            if kind == "status":
                s["queue"] = data.get("status", {}).get("exec_info", {}).get("queue_remaining", 0)
            elif kind == "execution_start":
                self.nodes = self._load_nodes(data.get("prompt_id"))
                self.samplers_seen = []
                self.node_at = self.node_steps = None
                s.update(active=True, started=time.time(), node=None, label="Starting", value=None, max=None, stopping=False)
                self._note(f"started a workflow of {len(self.nodes)} nodes" if self.nodes else "started a workflow")
            elif kind == "executing":
                node = data.get("node")
                self._close()
                if node is None:
                    s.update(active=False, label="Idle", node=None, value=None, max=None, stopping=False)
                    return
                cls = self.nodes.get(str(node), "")
                label = COMFY_LABELS.get(cls, cls or f"Node {node}")
                if cls == "SamplerCustomAdvanced":
                    if node not in self.samplers_seen:
                        self.samplers_seen.append(node)
                    passes = sum(1 for c in self.nodes.values() if c == cls)
                    label += f" - pass {self.samplers_seen.index(node) + 1} of {passes}"
                s.update(active=True, node=node, label=label, value=None, max=None)
                self.node_at = time.time()
            elif kind == "progress":
                s.update(value=data.get("value"), max=data.get("max"))
                self.node_steps = data.get("max")
            elif kind in ("execution_success", "execution_error", "execution_interrupted"):
                self._close()
                if kind == "execution_error":
                    where = data.get("node_type") or "a node"
                    self._note(f"failed in {where}: {str(data.get('exception_message') or 'no reason given').strip()[:300]}", "❌ ComfyUI ")
                elif kind == "execution_interrupted":
                    self._note("stopped", "⚠️ ComfyUI ")
                else:
                    total = int(time.time() - s["started"]) if s.get("started") else None
                    self._note(f"finished{f' in {total}s' if total is not None else ''}")
                s.update(active=False, label="Idle" if kind == "execution_success" else kind.replace("_", " "),
                         node=None, value=None, max=None, stopping=False)

    def mark_stopping(self):
        """The run was stopped: what ComfyUI is still on is being stopped, not worked on, until it ends."""
        with self.lock:
            if self.state.get("active"):
                self.state["stopping"] = True

    def snapshot(self):
        with self.lock:
            s = dict(self.state)
        if s.get("started") and s.get("active"):
            s["elapsed"] = int(time.time() - s["started"])
        s.pop("started", None)
        return s


comfy_monitor = None


_gpu_cache = {"at": 0.0, "value": None}


_gpu_checking = threading.Lock()


def gpu_stats():
    """
    Utilisation / VRAM / power from nvidia-smi, cached for a few seconds. Once it has a reading, a new one is taken in
    the background: under load nvidia-smi can take seconds, and the page's status shouldn't wait for it.
    """
    if time.time() - _gpu_cache["at"] < 3:
        return _gpu_cache["value"]
    if _gpu_cache["value"] is None:
        return _read_gpu()
    if _gpu_checking.acquire(blocking=False):
        def read():
            try:
                _read_gpu()
            finally:
                _gpu_checking.release()
        threading.Thread(target=read, daemon=True).start()
    return _gpu_cache["value"]


def _read_gpu():
    _gpu_cache["at"] = time.time()
    if not shutil.which("nvidia-smi"):
        return None
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=utilization.gpu,memory.used,memory.total,power.draw,temperature.gpu",
             "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=5,
            creationflags=server.NO_WINDOW,
        ).stdout.strip().splitlines()[0]
        util, used, total, power, temp = [x.strip() for x in out.split(",")]
        _gpu_cache["value"] = {"util": int(float(util)), "mem_used": round(float(used) / 1024, 1),
                               "mem_total": round(float(total) / 1024, 1),
                               "power": int(float(power)), "temp": int(float(temp))}
    except Exception:
        _gpu_cache["value"] = None
    return _gpu_cache["value"]


def run_prompt_running():
    """Whether ComfyUI answers straight away with one of the pipelines' prompts running (freeze_watch)."""
    try:
        running = requests.get(f"{comfyui_url()}/queue", timeout=5).json().get("queue_running", [])
    except (requests.RequestException, ValueError):
        return False
    client_id = comfyui_client_id()
    return any(len(entry) > 3 and isinstance(entry[3], dict) and entry[3].get("client_id") == client_id
               for entry in running)


def comfyui_launcher():
    path = os.getenv("COMFYUI_LAUNCHER")
    return path if path and os.path.exists(path) else None


def cancel_pipeline_clips():
    """
    Cancels the avatar clips ComfyUI has for a stopped run, rendering or waiting.
    Only the pipeline's, by client id: a render you started in ComfyUI yourself
    carries on. ComfyUI itself keeps running, with its models loaded for the next run.
    """
    url = comfyui_url()
    client_id = comfyui_client_id()
    running = None
    try:
        queue = requests.get(f"{url}/queue", timeout=5).json()
        waiting = [entry[1] for entry in queue.get("queue_pending", []) if entry[3].get("client_id") == client_id]
        # Waiting ones first, or the next clip starts as soon as this one stops.
        if waiting:
            requests.post(f"{url}/queue", json={"delete": waiting}, timeout=5)
        running = [entry[1] for entry in queue.get("queue_running", []) if entry[3].get("client_id") == client_id]
        if not running:
            return
        if comfy_monitor:
            comfy_monitor.mark_stopping()
        for prompt_id in running:
            requests.post(f"{url}/interrupt", json={"prompt_id": prompt_id}, timeout=5)
    except requests.ConnectionError:
        return  # ComfyUI isn't running, so it has nothing to cancel
    except (requests.RequestException, ValueError, LookupError, AttributeError) as e:
        server.job.log(f"⚠️ Could not cancel the ComfyUI clip at once, still trying: {e}")
    if comfy_monitor:
        comfy_monitor.mark_stopping()
    threading.Thread(target=make_sure_stopped, args=(url, client_id, running), daemon=True).start()


# How long a stopped clip may keep ComfyUI busy before ComfyUI is restarted to end it. A node only stops when it
# checks for an interrupt: SeedVR2's upscaler went on for minutes, and a busy ComfyUI may not even take the interrupt.
STOP_GRACE = 30


STOP_CHECK_EVERY = 3


def make_sure_stopped(url, client_id, prompt_ids=None):
    """
    After a stop: asks ComfyUI again and again to interrupt the stopped clip, and restarts ComfyUI if it is still on
    it after STOP_GRACE seconds. prompt_ids: the clips stopped, or None when ComfyUI was too busy to say (then this
    client's running clip, while no new run has started that it could be).
    """
    deadline = time.time() + STOP_GRACE
    while time.time() < deadline:
        time.sleep(STOP_CHECK_EVERY)
        try:
            queue = requests.get(f"{url}/queue", timeout=10).json()
        except requests.ConnectionError:
            return  # Gone: nothing left rendering
        except (requests.RequestException, ValueError):
            continue  # Too busy to answer: asked again
        mine = [entry[1] for entry in queue.get("queue_running", []) if entry[3].get("client_id") == client_id]
        if prompt_ids is None:
            if server.job.running:
                return  # A new run has started: its clip isn't this one to stop
            prompt_ids = mine
        left = [prompt_id for prompt_id in mine if prompt_id in prompt_ids]
        if not left:
            return
        for prompt_id in left:
            try:
                requests.post(f"{url}/interrupt", json={"prompt_id": prompt_id}, timeout=10)
            except requests.RequestException:
                pass
    server.job.log(f"⚠️ ComfyUI was still on the stopped clip after {STOP_GRACE}s: restarting ComfyUI to end it.")
    restart_comfyui_in_background(force=True)


def _comfyui_workflow(item):
    """The ComfyUI workflow a queued job runs, or None if it uses none: Shorts with stock footage only."""
    env = (item or {}).get("env") or {}
    if env.get("COMFYUI_WORKFLOW"):
        return env["COMFYUI_WORKFLOW"]
    if (item or {}).get("pipeline", "shorts") == "shorts" and env.get("AVATAR_SOURCE") != "comfyui":
        return None
    # No workflow file: told apart by what runs it. An RTX upscale, an image upscale and Shorts' avatars each load
    # their own models, and one ending must free them before another starts.
    argv = (item or {}).get("argv") or []
    module = argv[argv.index("-m") + 1] if "-m" in argv[:-1] else (item or {}).get("pipeline")
    return f"built-in:{module}"


def frees_comfyui(item, ahead):
    """
    Whether ComfyUI should let go of its models once this job ends: when it used ComfyUI, unless the job that starts
    next runs the same workflow, which would only load them again.
    """
    used = _comfyui_workflow(item)
    return bool(used) and used != _comfyui_workflow(ahead)


def free_comfyui():
    """
    Has ComfyUI unload every model and clear its node cache, as its own Free model and node cache does. It keeps
    what it loaded otherwise: after a morning of MiniMax H3 and Krea 2 runs it held over 57 GB on a 32 GB PC, and
    paged so hard it stopped answering mid-render. Idle, it does this at once; it cancels nothing.
    """
    url = comfyui_url()
    from core import comfy_memory
    global _comfy_freeing
    try:
        server.job.log("🧹 Waiting for ComfyUI to finish clearing its models and caches...")
        comfy_memory.release(url)
        server.job.log("🧹 ComfyUI cleanup confirmed: models and caches released.")
    except RuntimeError as error:
        if _comfy_restarting:
            # Restarted under it (an aimdo error's retry kills ComfyUI as this waits): a fresh ComfyUI starts empty,
            # so there is nothing left to clean, and the retry must not be held back.
            server.job.log("🧹 ComfyUI is restarting, which clears its models and caches anyway.")
            return
        server.job.log(f"⚠️ ComfyUI cleanup failed; the generation queue is on hold: {error}")
        with server.run_queue.lock:
            server.run_queue.held = True
            server.run_queue._save()
    finally:
        with server.run_queue.lock:
            _comfy_freeing = False


def close_comfyui():
    """Closes ComfyUI if this server started it. One you started yourself isn't the panel's to close."""
    if _comfyui_process and _comfyui_process.poll() is None:
        jobs.kill_tree(_comfyui_process.pid)


def comfyui_command(launcher):
    """
    The ComfyUI command line from a start script such as the portable build's
    run_nvidia_gpu.bat, with --disable-auto-launch added so no browser tab
    opens: the panel only needs its API. None if the script has no main.py line.
    """
    try:
        with open(launcher, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if "main.py" in line and not line.lower().startswith(("rem", "::", "echo")):
                    if "--disable-auto-launch" not in line:
                        line += " --disable-auto-launch"
                    reserve = settings.load()["reserve_ram_gb"]
                    if reserve and "--cache-ram" not in line:
                        line += f" --cache-ram {reserve:g}"
                    return line
    except OSError:
        pass
    return None


def launch_comfyui(launcher):
    """
    Starts ComfyUI without a visible console window. It outlives a server
    restarting for new code; Shut down closes it.
    """
    global _comfyui_process
    command = comfyui_command(launcher)
    if os.name != "nt":
        _comfyui_process = subprocess.Popen(command or [launcher], shell=bool(command),
                                            cwd=os.path.dirname(launcher), start_new_session=True)
        return
    _comfyui_process = subprocess.Popen(
        f"cmd /c {command}" if command else ["cmd", "/c", launcher],
        cwd=os.path.dirname(launcher),
        creationflags=server.NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP | server.priority_flags(),
    )


def comfyui_processes():
    """The ComfyUI processes running on this PC, started by this server or not."""
    try:
        import psutil
    except ImportError as e:
        raise RuntimeError("Process inspection requires psutil; install the panel's requirements.") from e
    found = []
    for process in psutil.process_iter(["name", "cmdline"]):
        if process.pid == os.getpid() or not (process.info.get("name") or "").lower().startswith("python"):
            continue
        args = process.info.get("cmdline")
        if args is None:
            raise RuntimeError(f"Cannot inspect Python process {process.pid}; ComfyUI may still be running.")
        for arg in args[1:]:
            path = arg.replace("\\", "/").lower()
            if path.endswith("/main.py") and "comfyui" in path:
                found.append(process)
                break
            if path == "main.py":
                try:
                    if "comfyui" in process.cwd().lower():
                        found.append(process)
                except psutil.NoSuchProcess:
                    pass
                except psutil.AccessDenied as e:
                    raise RuntimeError(f"Cannot inspect Python process {process.pid}; ComfyUI may still be running.") from e
                break
            if path.endswith(".py") or path in ("-m", "-c"):
                break
    return found


def start_fresh_comfyui():
    """Stops local ComfyUI processes before a manual start, without touching unrelated Python processes."""
    try:
        import psutil
    except ImportError as e:
        raise RuntimeError("Process inspection requires psutil; install the panel's requirements.") from e
    global _comfyui_start_requested_at
    with _comfyui_start_lock:
        launcher = comfyui_launcher()
        if not launcher:
            raise RuntimeError("COMFYUI_LAUNCHER isn't set in .env, so the panel can't start ComfyUI.")
        try:
            processes = comfyui_processes()
            for process in processes:
                jobs.kill_tree(process.pid)
            _, alive = psutil.wait_procs(processes, timeout=10)
        except (psutil.Error, OSError) as e:
            raise RuntimeError(f"Could not inspect or stop local ComfyUI processes: {e}") from e
        if alive:
            raise RuntimeError(f"Could not stop ComfyUI process(es): {', '.join(str(p.pid) for p in alive)}.")
        url = comfyui_url()
        if _port_open(url):
            raise RuntimeError("The ComfyUI address is still in use after stopping local processes; no new instance was started.")
        _comfyui_start_requested_at = 0.0
        _comfyui_cache["at"] = 0.0
        try:
            launch_comfyui(launcher)
        except OSError as e:
            raise RuntimeError(f"Could not start ComfyUI: {e}") from e
        _comfyui_start_requested_at = time.time()
        _comfyui_cache["at"] = 0.0


def apply_comfyui_priority():
    """Sets ComfyUI running now to the priority the setting asks for. One it starts itself starts at it."""
    try:
        import psutil
        low = settings.load()["low_priority"]
        for process in comfyui_processes():
            try:
                if os.name == "nt":
                    process.nice(psutil.BELOW_NORMAL_PRIORITY_CLASS if low else psutil.NORMAL_PRIORITY_CLASS)
                else:
                    process.nice(10 if low else 0)
            except psutil.Error:
                pass  # Gone already, or not ours to change
    except Exception as e:
        server.job.log(f"⚠️ Could not change ComfyUI's priority: {e}")


def start_comfyui():
    """Starts ComfyUI if a launcher is configured. Returns True when it is (still) booting."""
    global _comfyui_start_requested_at
    with _comfyui_start_lock:
        _comfyui_cache["at"] = 0.0
        if comfyui_online():
            return False
        launcher = comfyui_launcher()
        if not launcher:
            return False
        if time.time() - _comfyui_start_requested_at < COMFYUI_STARTUP_WAIT:
            return True  # Launched moments ago and still loading.
        try:
            launch_comfyui(launcher)
        except OSError as e:
            raise RuntimeError(f"Could not start ComfyUI: {e}") from e
        _comfyui_start_requested_at = time.time()
        _comfyui_cache["at"] = 0.0
        return True


_comfy_restarting = False


_comfy_freeing = False


def restart_comfyui_in_background(force=False):
    """
    Force-restarts ComfyUI on a thread. The run queue waits while it does. Returns False when it can't: already
    restarting (unless force: a restart that hung is started over), or no launcher to start it again.
    """
    global _comfy_restarting
    if (_comfy_restarting and not force) or not comfyui_launcher():
        return False
    _comfy_restarting = True

    def restart():
        global _comfy_restarting
        try:
            restart_comfyui_now()
        finally:
            _comfy_restarting = False
    threading.Thread(target=restart, daemon=True).start()
    return True


def restart_comfyui_now():
    for process in comfyui_processes():
        jobs.kill_tree(process.pid)
    close_comfyui()
    for _ in range(20):
        _comfyui_cache["at"] = 0.0
        if not comfyui_online():
            break
        time.sleep(0.5)
    global _comfyui_start_requested_at
    _comfyui_start_requested_at = 0.0
    try:
        start_comfyui()
    except RuntimeError as e:
        server.job.log(f"⚠️ {e}")
