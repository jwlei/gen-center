"""
What a render's time is learned under, for every side alike.

A render is timed under the model with its workflow, the options chosen and the size; under the same at any size; at
any options; and under the model in any workflow. An estimate takes the most particular one timed yet. So a new
workflow, model or setting needs nothing set up: it starts from its nearest relative and learns its own time from its
first render.

Times and their latest 100 samples are kept in `logs/stage_timings_<side>.json`.
"""
import hashlib
import json
import logging
import math
import os
import re

from core import disk

HISTORY_LIMIT = 100
TRIM_FRACTION = 0.05
# The inputs that name the model a workflow runs. An upscaler's model_name isn't one.
MODEL_INPUTS = ("unet_name", "ckpt_name", "model_name", "model")
MODEL_FILE = re.compile(r"\.(safetensors|gguf|ckpt|pt|pth|bin|sft)$", re.I)
NOT_THE_MODEL = re.compile(r"upscale|vae|clip|lora|seedvr|enhancer|textgenerate", re.I)
SEPARATOR = " | "

_models = {}


def models_in(api):
    """The model files a workflow in API format renders with, by name, without their folder and extension."""
    names = set()
    for node in api.values():
        if not isinstance(node, dict) or NOT_THE_MODEL.search(str(node.get("class_type", ""))):
            continue
        for key in MODEL_INPUTS:
            value = (node.get("inputs") or {}).get(key)
            if isinstance(value, str) and MODEL_FILE.search(value):
                names.add(MODEL_FILE.sub("", re.split(r"[\\/]", value)[-1]))
    return "+".join(sorted(names)) or None


def workflow_models(path):
    """models_in() the workflow file at path, read once per change to it. None if it can't be read."""
    try:
        stat = os.stat(path)
        key = (path, stat.st_mtime_ns, stat.st_size)
        if key not in _models:
            with open(path, "r", encoding="utf-8") as f:
                _models[key] = models_in(json.load(f))
        return _models[key]
    except (OSError, TypeError, ValueError, AttributeError):
        return None


_defaults = {}


def workflow_defaults(path):
    """Each option's default in the workflow at path, from the .map.json beside it, read once per change. {} if none."""
    try:
        map_path = os.path.splitext(path)[0] + ".map.json"
        stat = os.stat(map_path)
        key = (map_path, stat.st_mtime_ns, stat.st_size)
        if key not in _defaults:
            with open(map_path, "r", encoding="utf-8") as f:
                _defaults[key] = {option["id"]: str(option.get("default")) for option in json.load(f).get("_options") or []
                                  if isinstance(option, dict) and "id" in option}
        return _defaults[key]
    except (OSError, TypeError, ValueError, AttributeError):
        return {}


def render_keys(workflow, options=None, size=None, fallback="built-in"):
    """The keys a render is timed under, from the most particular to the least."""
    # A run keeps every option, those as the workflow has them too: only what differs tells renders apart.
    if workflow and options:
        defaults = workflow_defaults(workflow)
        options = {key: value for key, value in options.items() if defaults.get(key) != str(value)}
    name = os.path.splitext(os.path.basename(workflow))[0] if workflow else fallback
    model = (workflow_models(workflow) if workflow else None) or name
    # A long text, such as a negative prompt, would make a key of paragraphs: it is told apart by a short digest.
    shown = lambda value: str(value) if len(str(value)) <= 24 else "#" + hashlib.sha1(str(value).encode("utf-8")).hexdigest()[:8]
    chosen = ",".join(f"{key}={shown(value)}" for key, value in sorted((options or {}).items())) or "as saved"
    keys = [model, SEPARATOR.join((model, name)), SEPARATOR.join((model, name, chosen))]
    if size:
        keys.append(SEPARATOR.join((model, name, chosen, size)))
    return keys[::-1]


def options_in(argv):
    """The --option NAME=VALUE flags of an image run."""
    return dict(value.split("=", 1) for flag, value in zip(argv, argv[1:]) if flag == "--option" and "=" in value)


def options_in_env(env):
    """The workflow options a video or shorts run carries in COMFYUI_OPTIONS."""
    try:
        chosen = json.loads((env or {}).get("COMFYUI_OPTIONS") or "{}")
        return chosen if isinstance(chosen, dict) else {}
    except ValueError:
        return {}


class Timings:
    """The saved times: steps by name (some per LLM too) and renders by render_keys()."""

    def __init__(self, path, default_steps):
        self.path = path
        # Read once per change to the file (core/disk.py), and shared: a sample list is copied only as one is learned.
        saved = disk.cached(path, _read_timings)
        self.steps = {**default_steps, **saved["steps"]}
        self.timed_steps = set(saved["steps"])
        self.renders = dict(saved["renders"])
        self.samples = {kind: dict(saved["samples"][kind]) for kind in ("steps", "renders")}

    def step(self, keys, default=None):
        """The first of keys timed yet, else the first with a default, else default."""
        keys = [keys] if isinstance(keys, str) else keys
        for key in keys:
            if key in self.timed_steps:
                return self.steps[key]
        return next((self.steps[key] for key in keys if key in self.steps), default)

    def timed_step(self, keys):
        """The first of keys actually timed, or None: no defaults."""
        return next((self.steps[key] for key in ([keys] if isinstance(keys, str) else keys) if key in self.timed_steps), None)

    def learn_step(self, keys, value):
        for key in [keys] if isinstance(keys, str) else keys:
            self.steps[key] = self._learn("steps", key, value)
            self.timed_steps.add(key)

    def render(self, keys, default):
        return next((self.renders[key] for key in keys if key in self.renders), default)

    def timed(self, keys):
        """Whether this very render, settings and all, has been timed yet."""
        return keys[0] in self.renders

    def learn_render(self, keys, value):
        for key in keys:
            self.renders[key] = self._learn("renders", key, value)

    @staticmethod
    def _valid_sample(value):
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0

    def _learn(self, kind, key, value):
        if not self._valid_sample(value):
            raise ValueError("A timing measurement must be a finite, nonnegative number.")
        # A copy of its own: the list read from the file is shared by every Timings of it (_read_timings).
        samples = [*self.samples[kind].get(key, ()), value][-HISTORY_LIMIT:]
        self.samples[kind][key] = samples
        ordered = sorted(samples)
        trim = int(len(ordered) * TRIM_FRACTION)
        kept = ordered[trim:len(ordered) - trim]
        return sum(kept) / len(kept)

    def as_dict(self):
        return {"steps": {key: self.steps[key] for key in sorted(self.timed_steps)}, "renders": self.renders,
                "samples": self.samples}

    def save(self):
        try:
            # Whole or not at all: a crash mid-write lost every time learned, and a reader could meet half a file.
            disk.write_json(self.path, self.as_dict(), indent=2)
        except OSError:
            pass  # Next run just starts from older numbers


def _read_timings(path):
    """A timings file as Timings starts from: its timed steps, renders and valid samples. Empty when missing or broken."""
    found = {"steps": {}, "renders": {}, "samples": {"steps": {}, "renders": {}}}
    try:
        with open(path, "r", encoding="utf-8") as f:
            saved = json.load(f)
        number = lambda value: isinstance(value, (int, float)) and not isinstance(value, bool)
        steps = {key: value for key, value in (saved.get("steps") or {}).items() if number(value)}
        renders = {key: value for key, value in (saved.get("renders") or {}).items() if number(value)}
        samples = {"steps": {}, "renders": {}}
        for kind in samples:
            for key, values in ((saved.get("samples") or {}).get(kind) or {}).items():
                if key not in (steps if kind == "steps" else renders):
                    continue
                if not isinstance(values, list) or not values or not all(Timings._valid_sample(value) for value in values):
                    logging.getLogger(__name__).warning("Discarding invalid timing history for %s: %s", kind, key)
                    continue
                samples[kind][key] = values[-HISTORY_LIMIT:]
        found = {"steps": steps, "renders": renders, "samples": samples}
    except (OSError, ValueError, AttributeError):
        pass  # A broken or old file only costs accuracy
    return found


# --- Who writes the prompts, and the local model's own costs ---

def llm_tag(llm, local_model=None):
    """
    Who writes the prompts, down to the model, so each is timed apart: local:gemma-4-12b, gemini:<its first model>.
    None or "direct" is your prompt as it is, which no LLM writes.
    """
    if not llm or llm == "direct":
        return "direct"
    if llm == "local":
        if not local_model:
            try:
                from core import h3_refiner
                local_model = h3_refiner.local_llm_model()
            except Exception:  # Settings unreadable: still timed, just not per model
                local_model = None
        return f"local:{local_model}" if local_model else "local"
    if llm == "gemini":
        try:
            from core.gemini_models import get_text_models
            return f"gemini:{get_text_models()[0]}"
        except Exception:
            return "gemini"
    return llm


def llm_keys(prefix, llm, local_model=None):
    """Step keys for something an LLM does: by its model, then by the LLM at all."""
    tag = llm_tag(llm, local_model)
    keys = [SEPARATOR.join((prefix, tag))]
    family = tag.split(":", 1)[0]
    if family != tag:
        keys.append(SEPARATOR.join((prefix, family)))
    return keys


# Until timed: starting llama.cpp with the model, and OpenH3-IR writing one prompt with it.
MODEL_START_SECONDS = 45
ENHANCE_SECONDS = 120


class LocalModelTimer:
    """
    The local model's own costs, timed apart from the step they happen in: starting it (the "Starting the local
    model" line until "Local model ready"), and OpenH3-IR writing one prompt ("writing a brief" until the
    next line). `spent` is what they took, for a step that holds them to leave them out of its own time.
    """

    def __init__(self, timings, model, creativity=None):
        self.timings = timings
        self.model = model or "local"
        self.creativity = creativity or "balanced"
        self.started = {}
        self.spent = 0.0

    def _start_keys(self):
        return [SEPARATOR.join(("Model start", self.model)), "Model start"]

    def _enhance_keys(self):
        return [SEPARATOR.join(("Enhance", self.model, self.creativity)), SEPARATOR.join(("Enhance", self.model)), "Enhance"]

    def start_seconds(self):
        return self.timings.step(self._start_keys(), MODEL_START_SECONDS)

    def enhance_seconds(self):
        return self.timings.step(self._enhance_keys(), ENHANCE_SECONDS)

    def event(self, kind, now):
        """A line the run printed: model_start, model_ready, enhance, or any other line. Returns whether it learned."""
        learned = False
        if "enhance" in self.started:  # Any line after "writing a brief" ends that prompt
            seconds = now - self.started.pop("enhance")
            self.timings.learn_step(self._enhance_keys(), seconds)
            self.spent += seconds
            learned = True
        if kind == "model_ready" and "model_start" in self.started:
            seconds = now - self.started.pop("model_start")
            self.timings.learn_step(self._start_keys(), seconds)
            self.spent += seconds
            learned = True
        elif kind in ("model_start", "enhance"):
            self.started[kind] = now
        return learned
