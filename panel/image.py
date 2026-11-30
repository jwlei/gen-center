"""The panel's Image side: sets of images from text or from an image, with prompts the LLM writes or you do."""
import json
import math
import os
import re
import secrets
import sys
import shutil
from datetime import datetime
from types import SimpleNamespace

from flask import abort, redirect, request, send_file, url_for
from PIL import Image

from core import disk, file_tests, model_files, run_checkpoint, h3_refiner, llm_tests, lora_tests, test_names, pills, prompt_words, run_form, seeds, variety, visuals, workflow_options, workflow_tests
from core.upscale_eta import UpscaleEta
from core.saved_workflows import unique_name, display_label, map_field, picker_label, shorthand
from panel import settings
from panel.server import (read_outcome, IMAGE_TIMINGS, PIPELINES, _runs_cache, active_runs, app, busy_runs, form_options, job, password_required, run_queue, saved_at, queue_form_snapshot,
                          saved_workflows, lora_range, CACHE_FOR_GOOD)
from panel.video import clean_inputs, queue_label, seed_fixed, shot_seeds, workflow_name
from pipelines.image import media, models, paths, regions
from pipelines.image import planner as image_planner
from pipelines.image.run_eta import RunEta
from pipelines.image.run_state import STAGES, RunState, list_runs
from pipelines.video import media as video_media
from pipelines.video import paths as video_paths
from pipelines.video import planner

COMMAND = [sys.executable, "-m", "pipelines.image.main"]
MOST_IMAGES_IN = 20


def option(flags, name, default=None):
    return flags[flags.index(name) + 1] if name in flags[:-1] else default


def chosen_workflow(form, image_count=None):
    """
    What makes a run use the workflow chosen on the form, and the images it takes. Left on Automatic, what you give it
    decides: text alone goes to a workflow that makes images from text, and an image to one that edits. image_count is
    None when that isn't known yet, as for the estimate. Returns (env, takes, error).
    """
    entries = [entry for entry in saved_workflows() if entry.get("pipeline") == "image"]
    name = form.get("workflow")
    if name == UPSCALE_WORKFLOW:
        return {}, upscale_takes(), None
    if name:
        entry = next((entry for entry in entries if entry["name"] == name), None)
        if not entry:
            return None, None, f"ComfyUI has no saved workflow called {display_label(name)} any more."
        if "problem" in entry:
            return None, None, f"{display_label(entry['label'])} can't run: {entry['problem']}"
        return {"COMFYUI_WORKFLOW": entry["path"]}, entry["takes"], None
    # A retired workflow (Settings) is only run when asked for by name, as a preset or a set it made does.
    retired = set(settings.load().get("retired_workflows") or [])
    entry = automatic([entry for entry in entries if "problem" not in entry and entry["name"] not in retired], image_count or 0,
                      form.get("image_mode") or "edit")
    if entry:
        return {"COMFYUI_WORKFLOW": entry["path"]}, entry["takes"], None
    if image_count is None:
        return {}, {"min_images": 0, "max_images": 1, "size": True}, None
    wanted = "edits an image" if image_count else "makes images from text"
    why = "; ".join(f"{display_label(entry['label'])}: {entry['problem']}" for entry in entries if "problem" in entry)
    return None, None, (f"No workflow that {wanted} can run. {why}" if why
                        else f"No workflow that {wanted} is saved in ComfyUI with a name starting image_.")


def automatic(usable, image_count, mode="edit"):
    """
    The workflow Automatic picks, in name order. One made for what you gave it comes first: text alone goes to one that
    takes no image, and an image to one that needs one, so Fibo 2.0, which does both, is for when nothing else fits.
    A new picture from references, or a change to part of an image, needs a model that can (models.py).
    """
    can = {"compose": models.COMPOSE_SWITCH, "areas": models.REGION_EDITS, "expand": models.REGION_EDITS}.get(mode)
    if can is not None:
        usable = [entry for entry in usable if entry["takes"].get("model") in can]
    fits = [entry for entry in usable if entry["takes"]["min_images"] <= image_count <= entry["takes"]["max_images"]]
    made_for = [entry for entry in fits if (entry["takes"]["min_images"] >= 1 if image_count else entry["takes"]["max_images"] == 0)]
    return (made_for or fits or [None])[0]


def chosen_options(form, takes):
    """The workflow's own options as the form sets them, as --option flags. Returns (flags, error)."""
    chosen, error = form_options(form, takes)
    return (None, error) if error else ([flag for key, value in chosen.items() for flag in ("--option", f"{key}={value}")], None)


# What the LLM select says when the workflow writes its own prompts (core/workflow_options.py).
ROLE_NAMES = {"prompt_enhancer": "the workflow's prompt enhancer", "image_to_prompt": "the workflow, from the image"}


def role_of(flags):
    """Which way of writing its own prompt the workflow was asked for, if any."""
    return next((value.split("=")[0] for flag, value in zip(flags, flags[1:])
                 if flag == "--option" and value.split("=")[0] in workflow_options.ROLES), None)


# What can be done with the images given, by the form's image_mode, and what a model needs to do it.
IMAGE_MODES = ("edit", "compose", "areas", "expand")


def mode_problem(mode, takes, flags):
    """Why the chosen workflow can't do this with the images, or None."""
    model, label = takes.get("model"), models.label(takes.get("model"))
    if mode == "compose" and model not in models.COMPOSE_SWITCH:
        return f"{label} can't make a new picture from references: choose Qwen-Image 2.1's edit workflow, or Automatic."
    if mode in ("areas", "expand") and model not in models.REGION_EDITS:
        return f"{label} can't change part of an image or expand it: choose Qwen-Image 2.1's edit workflow, or Automatic."
    if "--transparent" in flags and model not in models.TRANSPARENT:
        return f"{label} doesn't make transparent images: choose a Qwen-Image 2.1 workflow."
    return None


def region_flags(form, files, source_size):
    """
    The flags for a change to painted areas or an expansion, from the form, with what they need saved under inputs.
    Returns (flags, error).
    """
    mode = form.get("image_mode")
    if mode == "areas":
        mask = files.get("areas_mask")
        try:
            areas = json.loads(form.get("areas") or "[]")
        except ValueError:
            return None, "The painted areas didn't come through: paint them again."
        if not (mask and mask.filename) or not isinstance(areas, list) or not areas:
            return None, "Paint the area to change on image 1 first."
        for area in areas:
            if not isinstance(area, dict) or (area.get("action") or "change") not in regions.ACTIONS:
                return None, "The painted areas didn't come through: paint them again."
            if not (area.get("text") or "").strip() and not (len(areas) == 1 and area.get("action") == "remove"):
                return None, "Say what goes in each painted area. Only Remove can go without."
        os.makedirs(video_paths.INPUTS_DIR, exist_ok=True)
        stem = os.path.join(video_paths.INPUTS_DIR, secrets.token_hex(8))
        mask.save(stem + "_mask.png")
        with open(stem + "_areas.json", "w", encoding="utf-8") as f:
            json.dump({"mask": stem + "_mask.png", "areas": [{"colour": str(area.get("colour") or "red"), "action": area.get("action") or "change",
                                                               "text": str(area.get("text") or "")} for area in areas]}, f)
        return ["--areas", stem + "_areas.json"], None
    if mode == "expand":
        try:
            sides = [float(form.get(f"expand_{side}") or 0) for side in ("left", "top", "right", "bottom")]
        except ValueError:
            return None, "Expand by whole numbers."
        if min(sides) < 0 or not any(sides):
            return None, "Say how far to expand it on at least one side."
        if form.get("expand_units") == "percent":
            sides = [value / 100 * (source_size[0] if index % 2 == 0 else source_size[1]) for index, value in enumerate(sides)]
        return ["--expand", ",".join(str(round(value)) for value in sides)], None
    return [], None


def inpaint_flags(flags, files, takes):
    """
    For a workflow's inpaint mode (core/workflow_options.py): the mask painted over image 1, saved under inputs, as
    --inpaint-mask. Returns (flags, error); none when inpaint wasn't chosen.
    """
    chosen = dict(value.split("=", 1) for flag, value in zip(flags, flags[1:]) if flag == "--option" and "=" in value)
    mode = next((option for option in takes.get("options") or [] if option.get("inpaint")), None)
    if not mode or chosen.get(mode["id"], mode["default"]) != workflow_options.INPAINT:
        return [], None
    mask = files.get("inpaint_mask")
    if not (mask and mask.filename):
        return None, "Paint what to redraw on image 1 first."
    os.makedirs(video_paths.INPUTS_DIR, exist_ok=True)
    path = os.path.join(video_paths.INPUTS_DIR, secrets.token_hex(8) + "_inpaint.png")
    mask.save(path)
    return ["--inpaint-mask", path], None


def model_problem(flags, takes, source):
    """Why the chosen workflow's model shouldn't make this: too big, or too many prompts for the LLM. None if it's fine."""
    model = takes.get("model")
    # A change to painted parts or an expansion has no size flags (build_options leaves them out: it comes out the
    # image's own size), and the estimate is asked before its --areas or --expand is added: either way, no size to check.
    if "--areas" in flags or "--expand" in flags or not any(name in flags for name in ("--size", "--aspect", "--megapixels")):
        return models.count_problem(model, int(option(flags, "--count")), True)
    if not takes.get("size"):
        size = None
    elif not source and media.FROM_IMAGE in (option(flags, "--aspect"), option(flags, "--megapixels")) and not option(flags, "--size"):
        size = None  # Comes from an image not chosen yet, which is held to the model's limit when it is
    else:
        compose = "--compose" in flags
        size = media.pick_size(option(flags, "--size"), option(flags, "--aspect"), option(flags, "--megapixels"), source,
                               models.most_megapixels(model, compose))
        return models.size_problem_for(model, *size, compose) or models.count_problem(model, int(option(flags, "--count")), "--direct" in flags)
    return models.count_problem(model, int(option(flags, "--count")), "--direct" in flags)


def resume_argv(state, redo=None):
    argv = [*COMMAND, "--resume", state.id]
    return argv + ["--redo", str(redo)] if redo else argv


def prompt_llm_pill(setup):
    if setup.get("direct") or not setup.get("llm"):
        return None
    # Named as the model pickers name it (panel/settings.py short_name): "Gemma 4 QAT-H Q4_K_M".
    return settings.llm_pill(setup["llm"], setup.get("local_model"))


def model_label(workflow):
    """
    An image workflow as Generate's Model picker names it: its model ("Krea-2"), its edit workflows the same model; a
    workflow whose model isn't one it knows, as the Workflow picker names it.
    """
    model = map_field(workflow, "_model")
    model = models.FAMILIES.get(model, model)
    return models.LABELS.get(model) or picker_label(workflow, "image")


def webp_size(head):
    """
    A WebP's (width, height) from its first 30 bytes, or None if they don't say. Pillow opening one reads and decodes
    the whole file: for every saved image, that took Output about 26 s to list after the panel started.
    """
    if len(head) < 30 or head[:4] != b"RIFF" or head[8:12] != b"WEBP":
        return None
    chunk = head[12:16]
    if chunk == b"VP8X":  # Extended: the canvas, each side less one in 24 bits
        return 1 + int.from_bytes(head[24:27], "little"), 1 + int.from_bytes(head[27:30], "little")
    if chunk == b"VP8 " and head[23:26] == bytes((0x9D, 0x01, 0x2A)):  # Lossy: 14 bits each, after the key frame's start code
        return int.from_bytes(head[26:28], "little") & 0x3FFF, int.from_bytes(head[28:30], "little") & 0x3FFF
    if chunk == b"VP8L" and head[20] == 0x2F:  # Lossless: each side less one in 14 bits, packed
        bits = int.from_bytes(head[21:25], "little")
        return 1 + (bits & 0x3FFF), 1 + ((bits >> 14) & 0x3FFF)
    return None


def _resolution(path):
    """An image's "WIDTHxHEIGHT", read once per change to it (disk.cached): every saved set's every image, each status."""
    try:
        with open(path, "rb") as f:
            size = webp_size(f.read(30))
        if size:
            return f"{size[0]}x{size[1]}"
        with Image.open(path) as image:  # PNG and JPEG read just their header too
            return f"{image.width}x{image.height}"
    except OSError as error:
        app.logger.warning("Could not read image metadata for %s: %s", path, error)
        return None


def image_files(state):
    """What the gallery shows of a run. The time makes a remade image load anew rather than from the browser's cache."""
    files = []
    for position, shot in enumerate(state.shots or [], 1):
        if shot.get("file"):
            path = state.image_path(shot)
            try:
                stat = os.stat(path)
            except FileNotFoundError:
                app.logger.warning("Image disappeared while listing saved runs: %s", path)
                continue
            version = version_of(stat, shot)
            resolution = disk.cached(path, _resolution, known=(stat.st_mtime_ns, stat.st_size))
            files.append({"position": position, "file": shot["file"], "title": lora_tests.title_of(shot, state.shots), "version": version,
                          "resolution": resolution, "size_bytes": stat.st_size, "mtime": stat.st_mtime,
                          "upscaled": upscaled_with(shot) or upscaled_in_generation(state),
                          # An upscaled copy made in the viewer: an image picked to upscale (Statistics).
                          **({"upscale_copy": True} if shot.get("upscaled_from") is not None else {}),
                          "prompt_llm": prompt_llm_pill(state.shot_setup(shot)) or pills.EXACT,
                          **({"lora": lora_tests.shot_lora(shot, state.shots)} if shot.get("lora_test") else {}),
                          **({"workflow": workflow_tests.shot_workflow(shot)} if shot.get("workflow_test") else {}),
                          # In a workflow comparison, the model it ran: each workflow runs its own.
                          **({"model": model_files.friendly(model)} if shot.get("workflow_test") and (model := pills.shot_model(state, shot)) else {})})
    return files


# Upscaled before this was kept: the method, from the end of its title ("· upscaled fast").
UPSCALED_TITLES = {"upscaled": "SeedVR2", "upscaled fast": "Superscale-SP", "upscaled with UltraSharp": "4x-UltraSharp",
                   "upscaled with Hires fix": "Hires fix", "upscaled with Ultimate SD": "Ultimate SD"}


# A size in what an upscale says ("SeedVR2, 1792x2389, ..." or "..., 1080p"), as those made before it was left out said it.
UPSCALED_SIZE = re.compile(r", \d+(?:x\d+|p)(?=,|$)")


def upscaled_with(shot):
    """How an image the viewer upscaled was made bigger, without its size (its resolution says that), or None."""
    if shot.get("upscaled_with"):
        return UPSCALED_SIZE.sub("", shot["upscaled_with"])
    if shot.get("upscaled_from") is None:
        return None
    return UPSCALED_TITLES.get(str(shot.get("title") or "").rsplit(" · ", 1)[-1], "yes")


def upscaled_in_generation(state):
    """Upscale under Resolution, as the set was made with it, or None."""
    return pills.image_upscale_description(state.options)


def describe_run(state):
    """A saved run, as the panel lists it."""
    done, total = len(state.done), len(state.shots)
    parts = [f"{done} of {total} images" if done else f"Prompts ready, {total} {'image' if total == 1 else 'images'}", f"{state.width}x{state.height}"]
    env = {"COMFYUI_WORKFLOW": state.workflow} if state.workflow else {}
    files = image_files(state)
    size_bytes = sum(image["size_bytes"] for image in files)
    resolutions = list(dict.fromkeys(image["resolution"] for image in files if image["resolution"]))
    upscaled = upscaled_in_generation(state) or ", ".join(dict.fromkeys(image["upscaled"] for image in files if image["upscaled"])) or None
    loras = pills.image_loras(state)
    writer = workflow_options.prompt_writer_used(state.workflow, state.options, state.form)
    # The workflow as Generate's Model picker names it.
    facts = pills.facts(workflow_tests.pill(state.shots) or model_label(state.workflow), upscaled, loras=loras,
                        llm=llm_tests.pill(state.shots) or state.llm, direct=state.direct,
                        sampling=workflow_options.sampling_used(state.workflow, state.options, "image"),
                        cfg=workflow_options.cfg_used(state.workflow, state.options, "image"),
                        prompt_writer=pills.image_writer(state), mode=pills.image_mode(state),
                        variety=pills.variety_used(state, "image"))
    # LLM or Exact, for each way its images were written: a set continued another way has both. An LLM comparison's
    # says "All LLMs": each image's model is in the viewer, on its own.
    if not llm_tests.compared(state.shots):
        llms = [image["prompt_llm"] for image in files] if files else [prompt_llm_pill(state.setup()) or pills.EXACT]
        said = dict.fromkeys(pills.EXACT if llm == pills.EXACT else pills.LLM for llm in llms if llm)
        facts = [fact for fact in facts if fact[0] != "llm"] + [("llm", text) for text in said]
    # Images brought in to upscale: no model or prompt made them, only how they were upscaled to say (SeedVR2,
    # supersample, denoise 0.02), with no pill of its own for being one.
    if state.imported:
        facts = [fact for fact in facts if fact[0] == "upscale"]
    return {"id": state.id, "imported": state.imported, "pipeline": "image", "label": state.title or state.brief, "detail": " · ".join(parts),
            "model": UPSCALE_LABEL if state.imported else workflow_tests.pill(state.shots) or shorthand(state.workflow, "image"), "outcome": read_outcome(state.folder), "loras": loras,
            "llm": writer[0] if writer else state.llm, "size_bytes": size_bytes, "resolutions": resolutions,
            "upscaled": upscaled,
            # The upscale it renders with, for Pending to show.
            "upscale": pills.image_upscale_description(state.options),
            # What Output's pills are made from (core/pills.py): saved_runs turns them into pills.
            "_facts": facts,
            "_sibling": pills.sibling_key("image", state.brief),
            # A comparison: the pill of what it compares in the theme's colour, as Generate is while one is set up.
            # A comparison: its test pill ("VAE test") in the theme's colour.
            "_comparison": bool(test_names.of_shots(state.shots)),
            "when": saved_at(state.path), "mtime": max((image["mtime"] for image in files), default=0), "clips": done, "finished": state.finished, "total": total, "images": files,
            "size": f"{state.width}x{state.height}", "estimate": RunEta(resume_argv(state), env, IMAGE_TIMINGS, state=state).plan()["total"]}


# What a size falls back on with nothing to go by.
FALLBACK_ASPECT = "1:1"


def size_flags(form):
    """The size flags from the form. Returns (flags, error)."""
    aspect = form.get("aspect") or media.FROM_IMAGE
    # An exact size is typed in, or one of the screens on the list.
    size = (form.get("size") or "").strip().lower() if aspect == "custom" else aspect if media.parse_size(aspect) else None
    # A screen or an exact size, stepped to another pixel count: its shape, at that many megapixels.
    stepped = form.get("megapixels") or media.FROM_IMAGE
    if size and media.parse_size(size) and stepped != media.FROM_IMAGE and media.parse_megapixels(stepped):
        width, height = media.parse_size(size)
        return ["--aspect", f"{width}:{height}", "--megapixels", stepped], None
    if aspect == "custom" and not size:
        # Exact, with nothing typed (the box isn't remembered across a reload): square, one megapixel.
        return ["--aspect", FALLBACK_ASPECT, "--megapixels", str(media.DEFAULT_MEGAPIXELS)], None
    if aspect == "custom" and not media.parse_size(size):
        return [], f"An exact size must look like 1920x1080, with each side {media.MIN_EDGE}-{media.MAX_EDGE}."
    if size:
        return ["--size", size], None
    if aspect != media.FROM_IMAGE and not media.parse_aspect(aspect):
        return [], "Unknown aspect ratio."
    megapixels = form.get("megapixels") or str(media.DEFAULT_MEGAPIXELS)
    if megapixels != media.FROM_IMAGE and not media.parse_megapixels(megapixels):
        return [], f"Megapixels must be a number up to {media.MAX_MEGAPIXELS:g}."
    return ["--aspect", aspect, "--megapixels", megapixels], None


def comparison_name(tests):
    """What a comparison of one workflow's settings compares, as the queue says it: its LoRA, its files, or both."""
    lora = any(test.get("lora_name") for test in tests)
    files = any(key in file_tests.FILES for test in tests for key in test)
    return "LoRA and model files comparison" if lora and files else "model files comparison" if files else "LoRA comparison"


def testing(form):
    """A LoRA or workflow comparison: your prompt as written, on one seed, at the comparison's own number of images."""
    return lora_tests.requested(form) or file_tests.requested(form) or bool(workflow_tests.requested(form))


def compared_workflows(form, image_count):
    """
    A workflow comparison's images, and the first one's env and takes for the checks a set gets: (tests, env, takes,
    error). tests is [] for a form that asks for none.
    """
    kind = workflow_tests.requested(form)
    if not kind:
        return [], None, None, None
    if (form.get("image_mode") or "edit") != "edit":
        return [], None, None, "A workflow comparison makes images from text or edits a whole image: leave the other image modes."
    entries = saved_workflows()
    try:
        # With a LoRA comparison asked for too, each workflow runs it with its own style LoRAs.
        tests = workflow_tests.variations(kind, entries, image_count, form, lora_range(),
                                          set(settings.load().get("retired_workflows") or []))
    except ValueError as error:
        return [], None, None, str(error)
    first = next(entry for entry in entries if entry.get("path") == tests[0]["workflow"])
    return tests, {"COMFYUI_WORKFLOW": first["path"], workflow_tests.ENV: json.dumps(tests)}, first["takes"], None


def compared_llms(form, image_count):
    """An LLM comparison's prompt models, and the error that stops one: (tests, error). tests is [] for none asked."""
    if not llm_tests.requested(form):
        return [], None
    if testing(form):
        return [], "An LLM comparison writes its prompts: it can't go with a LoRA or workflow comparison, which use yours as written."
    if (form.get("image_mode") or "edit") in ("areas", "expand"):
        return [], "A painted change or an expansion has no prompt for LLMs to compare."
    named = lambda llm, model: prompt_llm_pill({"llm": llm, "local_model": model}) if llm == "local" else "Gemini"
    try:
        return llm_tests.variations(planner.llm_configured("gemini"), settings.local_models(), image_count, named), None
    except ValueError as error:
        return [], str(error)


def build_options(form):
    """Turns the form's options into main.py's flags. Returns (flags, error). What it's of isn't needed for that."""
    try:
        count = 1 if testing(form) or llm_tests.requested(form) else int(form.get("count") or 1)
    except ValueError:
        return None, "How many images must be a whole number."
    if not 1 <= count <= image_planner.MAX_IMAGES:
        return None, f"A set has 1-{image_planner.MAX_IMAGES} images."
    flags = ["--count", str(count)]
    try:
        seed = seeds.parse(form.get("seed"))
    except ValueError:
        return None, f"The seed must be a whole number from 0 to {seeds.MOST}, or empty for random."
    if seed is not None:
        flags += ["--seed", str(seed)]

    # An LLM comparison is written: each model writes it in turn (llm_tests), the LLM chosen standing for them here.
    comparing_llms = llm_tests.requested(form) and not testing(form)
    mode = "direct" if testing(form) else "llm" if comparing_llms else form.get("prompt_mode") or "llm"
    if mode not in ("llm", "direct"):
        return None, "Unknown prompt mode."
    if mode == "direct":
        flags.append("--direct")
    else:
        llm = form.get("llm") or planner.default_llm()
        if comparing_llms and llm not in dict(planner.LLMS):
            llm = "local"
        if llm in workflow_options.ROLES:
            # The workflow writes them from yours, on its own: no LLM is asked.
            flags += ["--direct", "--option", f"{llm}={workflow_options.ON}"]
            # Its prompts can be read first: it writes them in ComfyUI, and the run stops there.
            if llm == "prompt_enhancer" and form.get("review"):
                flags.append("--enhance-only")
        elif llm not in dict(planner.LLMS):
            return None, "Unknown LLM."
        else:
            flags += ["--llm", llm]
            if llm == "local" and (form.get("image_mode") or "edit") not in ("areas", "expand"):
                model = form.get("local_model") or h3_refiner.local_llm_model()
                if model not in {item["id"] for item in settings.local_models()}:
                    return None, "Choose an available local model."
                flags += ["--local-model", model]
            if form.get("review") and not comparing_llms:
                flags.append("--plan-only")

    if form.get("try_first"):
        flags.append("--first-only")

    mode = form.get("image_mode") or "edit"
    if mode not in IMAGE_MODES:
        return None, "Unknown way to use the images."
    if mode == "compose":
        flags.append("--compose")
    if form.get("transparent") and mode not in ("areas", "expand"):
        flags.append("--transparent")
    if form.get("detail") == "full":
        flags += ["--reference-detail", "full"]
    for value in form.getlist("source_seed") if hasattr(form, "getlist") else []:
        if str(value).strip().isdigit():
            flags += ["--source-seed", str(int(value))]
    if mode in ("areas", "expand"):
        # Their prompt is written from what's painted, or says what the new parts show: no LLM writes it.
        flags = [flag for flag in flags if flag not in ("--plan-only", "--enhance-only")]
        if "--llm" in flags:
            index = flags.index("--llm")
            del flags[index:index + 2]
        if "--local-model" in flags:
            index = flags.index("--local-model")
            del flags[index:index + 2]
        flags = [flag for flag in flags if flag != "--direct"]
    writer_model = form.get("prompt_writer_model")
    if writer_model and "--local-model" not in flags:
        if writer_model not in {item["id"] for item in settings.local_models()}:
            return None, "Choose an available local model."
        flags += ["--local-model", writer_model]
    if mode in ("areas", "expand"):
        return flags, None
    if "--llm" in flags:
        # An LLM writes as many as a set has (50), in rounds of up to 20 past that (pipelines/image/planner.py write_prompts).
        varied, error = variety.flags_from_form(form)
        if error:
            return None, error
        flags += varied
        # How long each prompt is (the form's number): left out at its default, as before there was one.
        worded, error = prompt_words.flags_from_form(form, "image", image_planner.WORDS)
        if error:
            return None, error
        flags += worded
    # The Visual wizard's look: told the writer, or after your prompt as written (core/visuals.py).
    looked, error = visuals.flags_from_form(form, "image")
    if error:
        return None, error
    flags += looked

    flags_, error = size_flags(form)
    return (None, error) if error else (flags + flags_, None)


@app.route("/api/estimate/image", methods=["POST"], endpoint="image_estimate")
@password_required
def estimate():
    """What a run with the form's current options should take. Starts nothing."""
    if request.form.get("workflow") == UPSCALE_WORKFLOW:
        return estimate_upscale(request.form)
    flags, error = build_options(request.form)
    if error:
        return {"ok": False, "error": error}
    count = request.form.get("image_count")
    compared, env, takes, error = compared_workflows(request.form, int(count) if (count or "").isdigit() else 0)
    if not compared and not error:
        env, takes, error = chosen_workflow(request.form, int(count) if (count or "").isdigit() else None)
    llms, problem = compared_llms(request.form, int(count) if (count or "").isdigit() else 0)
    error = error or problem
    if llms and not error:
        env = {**env, llm_tests.ENV: json.dumps(llms)}
    if not error and not compared:
        try:
            tests = file_tests.combine(lora_tests.variations(request.form, takes.get("options") or [], lora_range(), base=True),
                                       file_tests.variations(request.form, takes.get("options") or []))
            if tests:
                env = {**env, lora_tests.ENV: json.dumps(tests)}
        except ValueError as problem:
            return {"ok": False, "error": str(problem)}
    error = error or model_problem(flags, takes, None)
    if error:
        return {"ok": False, "error": error}
    # The workflow's options too, as Generate sends them: steps, turbo and an upscaler change the time by minutes. A
    # workflow comparison runs each at its own defaults.
    option_flags, problem = ([], None) if compared else chosen_options(request.form, takes)
    if problem:
        return {"ok": False, "error": problem}
    flags = flags + option_flags
    # Reviewing first only writes the prompts now, but what you're deciding on is the whole set.
    tokens = written_tokens(flags, request.form, takes.get("model"))
    return {"ok": True, **RunEta([arg for arg in flags if arg != "--plan-only"], env, IMAGE_TIMINGS).plan(),
            **({"tokens": tokens} if tokens else {})}


def written_tokens(flags, form, model):
    """What an LLM writing the prompts should take in tokens (image_planner.token_estimate), or None when none does."""
    if "--llm" not in flags or "--direct" in flags or (form.get("image_mode") or "edit") in ("areas", "expand"):
        return None
    count = option(flags, "--count")
    images = form.get("image_count") or "0"
    vary, keep = (variety.parse_names(option(flags, flag) or "") for flag in ("--vary", "--keep"))
    return image_planner.token_estimate(int(count) if count and count.isdigit() else 1,
                                        int(images) if images.isdigit() else 0, model, "--compose" in flags,
                                        "--transparent" in flags, option(flags, "--variety") or variety.DEFAULT, vary,
                                        keep, int(option(flags, "--words") or image_planner.WORDS),
                                        llm_name=option(flags, "--llm"), visual=visuals.from_argv(flags),
                                        # As measured of the LLM that will write them (core/writer_tokens.py).
                                        local_model=option(flags, "--local-model") or (h3_refiner.local_llm_model()
                                                                                      if option(flags, "--llm") == "local" else None))


def form_uploads(files):
    """The images chosen in the form's boxes (image, image_2...), in order."""
    field = lambda number: "image" if number == 1 else f"image_{number}"
    return [files[field(number)] for number in range(1, MOST_IMAGES_IN + 1) if field(number) in files and files[field(number)].filename]


def looks_at_picture(form, files):
    """Whether I2P is on, with a picture for the LLM to look at."""
    return bool(form.get("i2p")) and described_image(files) is not None


def described_image(files):
    """
    The prompts' picture, or None: for image to prompt, the one it describes (without one, image 1); with I2P on, one
    the LLM looks at alone.
    """
    found = files.get("prompt_image")
    return found if found and found.filename else None


@app.route("/generate/image", methods=["POST"], endpoint="image_generate")
@password_required
def generate():
    """Starts a set of images, or queues it behind what's in progress."""
    if request.form.get("workflow") == UPSCALE_WORKFLOW:
        return generate_upscale()
    flags, error = build_options(request.form)
    if error:
        return {"ok": False, "error": error}, 400
    prompt = (request.form.get("prompt") or "").strip()
    mode = request.form.get("image_mode") or "edit"
    # With I2P, the picture alone says what to make more of: the prompt can stay empty.
    if not prompt and mode not in ("areas", "expand") and not (looks_at_picture(request.form, request.files) and "--llm" in flags):
        return {"ok": False, "error": "Say what you want." if "--direct" not in flags else "Write the prompt to use."}, 400
    llm = option(flags, "--llm")
    role = role_of(flags)
    if llm and not planner.llm_configured(llm):
        return {"ok": False, "error": f"{llm} has no credentials. See .env.example, or use your own prompt."}, 400

    uploads = form_uploads(request.files)
    # The prompts' picture: the one the workflow's image to prompt describes, or with I2P on, one the LLM looks at alone
    # to write more like it, which the workflow never gets.
    picture = described_image(request.files)
    described = picture if role == "image_to_prompt" else None
    looked = picture if looks_at_picture(request.form, request.files) and not role and "--llm" in flags and mode not in ("areas", "expand") else None
    if llm == "local" and (uploads or looked) and settings.model_family(option(flags, "--local-model")) == "qwen3-14b":
        return {"ok": False, "error": "Qwen3 14B is text-only and cannot analyze attached images. Choose a Gemma 4 model."}, 400
    compared, env, takes, error = compared_workflows(request.form, len(uploads))
    if not compared and not error:
        env, takes, error = chosen_workflow(request.form, len(uploads))
    if error:
        return {"ok": False, "error": error}, 400
    if role:
        found = next((option for option in takes.get("options") or [] if option["id"] == role), None)
        if not found:
            return {"ok": False, "error": f"This workflow has no {'prompt enhancer' if role == 'prompt_enhancer' else 'image to prompt'} of its own: choose Gemini or the local model, or another workflow."}, 400
        if found.get("problem"):
            return {"ok": False, "error": f"{found['label']} can't run: {found['problem']}"}, 400
        # The prompt enhancer may take images of its own. Image to prompt's picture has its own box (described_image).
        if role != "image_to_prompt":
            takes = {**takes, **found.get("takes", {})}
    # The workflow's own settings, first: a choice such as text2image or image2image takes images of its own, and what
    # follows (the images it takes, Inpaint's mask) goes by the one chosen, not the workflow's default.
    # A workflow comparison runs each workflow at its own defaults; a LoRA comparison with it is in each one's images.
    option_flags, problem = ([], None) if compared else chosen_options(request.form, takes)
    if problem:
        return {"ok": False, "error": problem}, 400
    flags += option_flags
    takes = workflow_options.takes_for(takes, dict(value.split("=", 1) for flag, value in zip(flags, flags[1:]) if flag == "--option" and "=" in value))
    if len(uploads) < takes["min_images"]:
        return {"ok": False, "error": "This workflow edits an image: choose one." if takes["min_images"] == 1 else f"This workflow needs {takes['min_images']} images."}, 400
    if len(uploads) > takes["max_images"]:
        return {"ok": False, "error": "This workflow makes images from text alone: leave the image out." if not takes["max_images"] else f"This workflow takes at most {takes['max_images']} images."}, 400
    if role == "image_to_prompt" and not described and not uploads:
        return {"ok": False, "error": "Choose the picture for Image to prompt to describe."}, 400
    try:
        images = [video_media.load_image(upload.stream) for upload in uploads]
        # Image to prompt's picture is the workflow's last: its own, else image 1 again (as I2I describes what it edits).
        if role == "image_to_prompt":
            images.append(video_media.load_image(described.stream) if described else images[0])
    except RuntimeError:
        return {"ok": False, "error": "That file isn't an image this can read."}, 400
    if mode in ("compose", "areas", "expand") and not images:
        return {"ok": False, "error": "Choose the image first."}, 400
    problem = mode_problem(mode, takes, flags)
    if problem:
        return {"ok": False, "error": problem}, 400
    extra, error = region_flags(request.form, request.files, images[0].size if images else None)
    if error:
        return {"ok": False, "error": error}, 400
    flags += extra
    inpaint, error = inpaint_flags(flags, request.files, takes)
    if error:
        return {"ok": False, "error": error}, 400
    flags += inpaint
    # What made the images given, so an edit never starts from the noise that made one (core/seeds.py avoid).
    for upload in [*uploads, *([described] if described else [])]:
        flags += [flag for seed in sorted(media.seeds_in(upload.stream)) for flag in ("--source-seed", str(seed))]
    problem = model_problem(flags, takes, images[0].size if images else None)
    if problem:
        return {"ok": False, "error": problem}, 400
    try:
        # A LoRA comparison, a comparison of the files it runs (Model, Text encoder, VAE), or each in the other.
        tests = [] if compared else file_tests.combine(lora_tests.variations(request.form, takes.get("options") or [], lora_range(), base=True),
                                                       file_tests.variations(request.form, takes.get("options") or []))
    except ValueError as error:
        return {"ok": False, "error": str(error)}, 400
    if tests:
        env = {**env, lora_tests.ENV: json.dumps(tests)}
    llms, problem = compared_llms(request.form, len(uploads))
    if problem:
        return {"ok": False, "error": problem}, 400
    if llms:
        env = {**env, llm_tests.ENV: json.dumps(llms)}
    tests = tests or compared or llms
    if tests and "--seed" not in flags:
        flags += ["--seed", str(seeds.pick())]

    # A change to part of an image is a new one each time: what's painted isn't something to look for in a stopped run.
    state = None if tests or extra or request.form.get("queue_edit_id") else run_to_continue(prompt, flags, env, images)
    if state:
        if "--plan-only" in flags:
            return {"ok": True, "queued": False, "shots": state.id, "continued": state.title}
        adopt_size(state, flags, images, takes.get("model"))
        # Options change how the rest are made, not their prompts: what's paid for stays.
        state.options = dict(value.split("=", 1) for flag, value in zip(flags, flags[1:]) if flag == "--option") or None
        state.form = queue_form_snapshot()
        state.save()
        reply = queue_saved_run(state)
        return reply if isinstance(reply, tuple) else {**reply, "continued": state.title}

    # Kept in a folder of its own, under a name of our own: queued, it may wait for hours.
    # The painted areas wait with the images: queued, it may be hours before they're read.
    region_files = []
    if "--areas" in extra:
        areas_file = extra[extra.index("--areas") + 1]
        region_files = [areas_file, areas_file.replace("_areas.json", "_mask.png")]
    # So does what an inpaint mode redraws.
    region_files += inpaint[1:]
    clean_inputs(keep=region_files)
    image_paths = [os.path.join(video_paths.INPUTS_DIR, f"{secrets.token_hex(8)}.png") for _ in images]
    for image, path in zip(images, image_paths):
        media.save_source(image, path)

    look_path = None
    if looked:
        try:
            look_image = video_media.load_image(looked.stream)
        except RuntimeError:
            return {"ok": False, "error": "That file isn't an image this can read."}, 400
        look_path = os.path.join(video_paths.INPUTS_DIR, f"{secrets.token_hex(8)}.png")
        media.save_source(look_image, look_path)
    argv = [*COMMAND, *flags, *[flag for path in image_paths for flag in ("--image", path)],
            *(["--look-at", look_path] if look_path else []), *(["--", prompt] if prompt else [])]
    plan_only = "--plan-only" in flags or "--enhance-only" in flags
    count = len(tests) if tests else int(option(flags, "--count"))
    what = {"compose": "a new picture from the images", "areas": "changes painted areas", "expand": "expands the image"}.get(
        mode, "edits an image" if images else None)
    # A comparison is your prompt as written, whatever writes prompts otherwise: named as what it is.
    writer = ("its own instruction" if mode in ("areas", "expand")
              else "LLM test" if llms
              else test_names.of_shots(workflow_tests.shots({}, compared, 0)) if compared
              else test_names.of_tests(tests) or "exact prompt" if tests else ROLE_NAMES.get(role) or llm or "exact prompt")
    fixed_seed = seed_fixed(request.form)
    detail = [f"{count} {'image' if count == 1 else 'images'}", *([what] if what else []), writer,
              *(["fixed seed"] if fixed_seed else []), *(["review the prompts first"] if plan_only else [])]
    if compared:
        detail.append(workflow_tests.KINDS[compared[0]["kind"]])
    elif env.get("COMFYUI_WORKFLOW"):
        detail.append(workflow_name(env["COMFYUI_WORKFLOW"]))
    count_label = f"{count} {'image' if count == 1 else 'images'}"
    chosen_size = None if mode in ("areas", "expand") else media.pick_size(
        option(flags, "--size"), option(flags, "--aspect"), option(flags, "--megapixels"),
        images[0].size if images else None, models.most_megapixels(takes.get("model"), "--compose" in flags))
    # The whole form goes with it, so the set can be reopened with every setting it had.
    env = {**env, run_form.ENV: run_form.to_env(queue_form_snapshot())}
    item = {"pipeline": "image", "label": f"{count_label}: {queue_label(prompt)}" if prompt else count_label, "prompt": prompt, "detail": " · ".join(detail), "argv": argv, "env": env,
            "resolution": f"{chosen_size[0]}x{chosen_size[1]}" if chosen_size else ("Expanded source size" if mode == "expand" else "Source image size"),
            "image": image_paths[0] if image_paths else None, "references": image_paths[1:] + region_files, "plan_only": plan_only, "first_only": "--first-only" in flags,
            "form": queue_form_snapshot(),
            # Image to prompt's own picture goes back on its own line; image 1 described again isn't one.
            "form_files": {**{("image" if i == 0 else f"image_{i + 1}"): path for i, path in enumerate(image_paths[:len(uploads)])},
                           **({"prompt_image": image_paths[-1]} if described else {"prompt_image": look_path} if look_path else {}),
                           **({"areas_mask": region_files[1]} if region_files else {})},
            "estimate": RunEta(argv, env, IMAGE_TIMINGS).plan()["total"]}
    queued = run_queue.add(item)
    if item.get("error"):
        return {"ok": False, "error": item["error"]}, 500
    # Its job, for what follows it to the end (the Visual wizard's preview).
    return {"ok": True, "queued": queued, "job": item.get("id")}


def run_to_continue(prompt, flags, env, images):
    """
    The stopped run Generate should finish rather than pay for the same prompts again:
    the same brief, images, count, workflow and way of writing them.
    """
    busy = busy_runs()
    inputs = video_media.inputs_fingerprint(images, [])
    count, direct = int(option(flags, "--count")), "--direct" in flags
    for state in reversed(list_runs()):
        if (state.id not in busy and state.shots and not state.finished and state.inputs == inputs and state.brief == prompt
                and state.count == count and state.direct == direct and state.workflow == env.get("COMFYUI_WORKFLOW")
                and (not option(flags, "--llm") or state.llm == option(flags, "--llm"))
                and (not option(flags, "--local-model") or state.local_model == option(flags, "--local-model"))
                # The same look: with another, its prompts are another set's (core/visuals.py).
                and (getattr(state, "visual", None) or {}) == visuals.from_argv(flags)):
            return state
    return None


def adopt_size(state, flags, images, model=None):
    """The size chosen now, for what's still to be made. What has been made stays as it is."""
    state.width, state.height = media.pick_size(option(flags, "--size"), option(flags, "--aspect"), option(flags, "--megapixels"),
                                                images[0].size if images else None, models.MOST_MEGAPIXELS.get(model))
    state.save()


def edit_continuation(state, form):
    """
    A queued set's new settings, its prompts kept: the size of the images still to make and the workflow's options.
    form is the set's form with the changed fields in it. Returns what's wrong, or None.
    """
    flags, error = build_options(form)
    if error:
        return error
    count = form.get("image_count")
    env, takes, error = chosen_workflow(form, int(count) if (count or "").isdigit() else None)
    if error:
        return error
    option_flags, problem = chosen_options(form, takes)
    if problem:
        return problem
    images = []
    for path in state.input_paths:
        try:
            with Image.open(path) as image:
                images.append(image.copy())
        except OSError:
            return "An image this set was made from is gone."
    problem = model_problem(flags, takes, images[0].size if images else None)
    if problem:
        return problem
    adopt_size(state, flags, images, takes.get("model"))
    state.options = dict(value.split("=", 1) for flag, value in zip(option_flags, option_flags[1:]) if flag == "--option") or None
    state.form = {name: form.getlist(name) for name in form}
    state.save()
    return None


def images_left(state):
    """How many a saved set has still to make, as its queue box says it: "17 images left"."""
    left = len(state.shots) - len(state.done) if state.shots else state.count
    return f"{left} {'image' if left == 1 else 'images'} left"


def continued_detail(state, redo=None):
    """
    A saved set queued to continue, said as a new one is: its button already says it continues. How many it makes is
    what's left of it ("17 images left"); a redo says the set's whole count, with which it redoes.
    """
    total = len(state.shots or []) or state.count
    count = f"{total} {'image' if total == 1 else 'images'}" if redo else images_left(state)
    return " · ".join([count, "exact prompt" if state.direct else state.llm or "LLM",
                       *(["fixed seed"] if seed_fixed(state.form) else []),
                       *([workflow_name(state.workflow)] if state.workflow else []), *([f"redo image {redo}"] if redo else [])])


def queue_saved_run(state, redo=None):
    argv = resume_argv(state, redo)
    env = {"COMFYUI_WORKFLOW": state.workflow} if state.workflow else {}
    item = {"pipeline": "image", "label": queue_label(state.title or state.brief), "detail": continued_detail(state, redo), "argv": argv, "env": {},
            "resume": state.id, "estimate": RunEta(argv, env, IMAGE_TIMINGS).plan()["total"]}
    queued = run_queue.add(item)
    _runs_cache["at"] = 0.0
    if item.get("error"):
        return {"ok": False, "error": item["error"]}, 500
    return {"ok": True, "queued": queued}


def is_upscale(item):
    return "pipelines.image.upscale" in (item.get("argv") or [])


def generating(run_id):
    """Whether a job that makes the set's own images has it in hand, going or queued: upscales of it don't count."""
    if any(item.get("resume") == run_id and not is_upscale(item) for item in run_queue.pending()):
        return True
    current = run_queue.current
    return bool(job.running and (job.progress or {}).get("run_id") == run_id and not (current and is_upscale(current)))


def set_in_hand(run_id):
    """
    (busy, pending) for a set, as the prompts view shows it: busy while its images are being made or queued to be, or an
    upscale of it runs; pending while a job to make them waits to be started. Upscales only waiting count for neither.
    """
    making = [item for item in run_queue.pending() if item.get("resume") == run_id and not is_upscale(item)]
    current = run_queue.current
    running = bool(job.running and (job.progress or {}).get("run_id") == run_id) or bool(
        job.running and current and is_upscale(current) and current.get("resume") == run_id)
    busy = running or any(not item.get("later") for item in making)
    return busy, not busy and any(item.get("later") for item in making)


def upscales_in_the_way(run_id, shot, last=False):
    """
    Why an image can't be deleted now, as a reply, or None. Upscales of its set waiting in the queue don't stop it: each
    starts from the set as saved and finds its image by its file. Not the image one waits to upscale, though, nor while
    one is running (it would save its set over the deletion), nor one queued before images were found by file.
    """
    if generating(run_id):
        return {"ok": False, "error": "That set is being made or is queued to be. Delete images once it's done."}, 409
    current = run_queue.current
    if job.running and current and is_upscale(current) and current.get("resume") == run_id:
        return {"ok": False, "error": "An upscale of this set is running: delete images once it's done."}, 409
    waiting = [item for item in run_queue.pending() if is_upscale(item) and item.get("resume") == run_id]
    if waiting and last:
        return {"ok": False, "error": "Upscales of this image wait in the queue: take them out first."}, 409
    for item in waiting:
        argv = item.get("argv") or []
        source = argv[argv.index("--file") + 1] if "--file" in argv[:-1] else None
        if source is None:
            return {"ok": False, "error": "An upscale of this set waits in the queue: delete images once it's done."}, 409
        if source == shot.get("file"):
            return {"ok": False, "error": "This image waits to be upscaled: take that out of the queue first."}, 409
    return None


def upscale_position(state, argv):
    """The place in the set of the image a queued upscale is of: by its file, as upscales before it add images."""
    flag = lambda name: argv[argv.index(name) + 1] if name in argv[:-1] else None
    name = flag("--file")
    if name:
        return next((str(i) for i, shot in enumerate(state.shots or [], 1) if shot.get("file") == name), None)
    return flag("--image")


def load_idle_run(run_id, allow_pending=False):
    """The saved run, or the reply saying why it can't be touched now."""
    state = RunState.load(run_id)
    if not state or not state.shots:
        return None, ({"ok": False, "error": "That run is no longer saved."}, 404)
    if run_id in (active_runs() if allow_pending else busy_runs()):
        return None, ({"ok": False, "error": "That run is going or queued. Stop it or take it out of the queue first."}, 409)
    return state, None


@app.route("/image-runs/<run_id>")
@password_required
def image_run_detail(run_id):
    """A set's images and prompts, for reading and changing them."""
    state = RunState.load(run_id)
    if not state or not state.shots:
        return {"ok": False, "error": "That run is no longer saved."}, 404
    with run_queue.lock:
        # Upscales of the set waiting in the queue leave it alone: they start from it as saved. Only making its own
        # images, or an upscale running now, holds it.
        busy, pending = set_in_hand(run_id)
        locked = [bool(upscales_in_the_way(run_id, shot, last=len(state.shots) == 1)) for shot in state.shots]
    return {"ok": True, "id": state.id, "title": state.title, "brief": state.brief, "llm": state.llm, "direct": state.direct,
            "busy": busy, "pending": pending, "finished": state.finished, "is_image": True,
            "size": f"{state.width}x{state.height}", "image_count": state.image_count, "settings": settings_of(state),
            "shots": [{"title": shot["title"], "prompt": shot["prompt"], "rendered": bool(shot.get("file")),
                       "seed": shot.get("seed"), "used_seed": shot.get("used_seed"), "enhanced_prompt": shot.get("enhanced_prompt"),
                       # Its own, as it was made: the set may have been continued another way since.
                       "settings": settings_of(state, state.shot_setup(shot)) if shot.get("setup") else None,
                       # It can't be deleted now: an upscale of it waits, say.
                       "locked": lock,
                       # As Output's (image_files): a picture's address under it is cached for good.
                       "version": version_of(os.stat(state.image_path(shot)), shot) if shot.get("file") else 0}
                      for shot, lock in zip(state.shots, locked)]}


def settings_of(state, setup=None):
    """
    What a set was made with, as the form sets it: for "the same again", to change before pressing Generate. setup: one
    image's own (RunState.shot_setup), for "more like this" from that image, in place of the set's as it is now.
    """
    made = setup or state.setup()
    path = made.get("workflow")
    workflow = next((w["name"] for w in saved_workflows() if path and w.get("path") and os.path.abspath(w["path"]) == os.path.abspath(path)), "")
    writer = workflow_options.prompt_writer_used(path, made.get("options"), made.get("form"))
    return {"prompt": made.get("brief"), "direct": bool(made.get("direct")) and not writer,
            # How many were asked for, not how many it has: a set can come out short, or lose some since.
            "count": state.count or len(state.shots or []), "llm": writer[0] if writer else made.get("llm"),
            "local_model": made.get("local_model"),
            "workflow": workflow, "size": f"{made.get('width')}x{made.get('height')}", "options": made.get("options") or {},
            "inputs": sum(1 for path in state.input_paths if os.path.exists(path)),
            # The form as it was sent: anything above that it doesn't hold comes from the set itself.
            "form": run_form.flat(made.get("form"))}


@app.route("/image-runs/<run_id>/inputs/<int:number>")
@password_required
def image_input(run_id, number):
    """An image a set was given, for making it again."""
    state = RunState.load(run_id)
    if not state or not 1 <= number <= len(state.input_paths) or not os.path.exists(state.input_paths[number - 1]):
        abort(404)
    return send_file(state.input_paths[number - 1], mimetype="image/png")


def shot_of(run_id, position):
    state = RunState.load(run_id)
    if not state or not 1 <= position <= len(state.shots or []) or not state.shots[position - 1].get("file"):
        abort(404)
    return state, state.shots[position - 1]


@app.route("/image-runs/<run_id>/files/<int:position>")
@password_required
def image_file(run_id, position):
    state, shot, exact = requested_shot(run_id, position)
    return versioned(send_file(state.image_path(shot), conditional=True, as_attachment="download" in request.args), exact)


@app.route("/image-runs/<run_id>/thumbnails/<int:position>")
@password_required
def image_thumbnail(run_id, position):
    state, shot, exact = requested_shot(run_id, position)
    return versioned(send_file(media.thumbnail(state.image_path(shot), state.thumbnail_path(shot)), mimetype="image/jpeg", max_age=3600), exact)


@app.route("/image-runs/<run_id>/previews/<int:position>")
@password_required
def image_preview(run_id, position):
    """The viewer's picture: the image at screen size (media.preview); the full file only once zoomed in past it."""
    state, shot, exact = requested_shot(run_id, position)
    return versioned(send_file(media.preview(state.image_path(shot), state.preview_path(shot)), mimetype="image/webp", max_age=3600), exact)


def version_of(stat, shot):
    """An image's version: its file's time to the nanosecond, and its number. An upscale keeps its source's number."""
    return f"{stat.st_mtime_ns}-{shot['number']}"


def requested_shot(run_id, position):
    """
    (state, shot, exact): the image asked for, and whether it is the very one its version (?v=) names. The page drops
    a deleted image at once, before the panel has renumbered the set: asked for by its old place then, the image after
    it would come, and be kept under the wrong address for good. So the version, which names one image, wins.
    """
    version = request.args.get("v", "")
    state = RunState.load(run_id) if version else None
    if state:
        shots = state.shots or []
        at = [shots[position - 1]] if 1 <= position <= len(shots) else []
        number = version.rpartition("-")[2]
        for shot in at + [s for s in shots if str(s.get("number")) == number]:
            if not shot.get("file"):
                continue
            try:
                if version_of(os.stat(state.image_path(shot)), shot) == version:
                    return state, shot, True
            except OSError:
                continue
    state, shot = shot_of(run_id, position)
    return state, shot, False


def versioned(response, exact):
    """
    The very image its version names is never different under that address (a remade or renumbered one has another):
    the browser keeps it, and doesn't ask again.
    """
    if exact and response.status_code in (200, 304):
        response.headers["Cache-Control"] = CACHE_FOR_GOOD
    return response


@app.route("/image-runs/<run_id>/shots", methods=["POST"])
@password_required
def save_image_shots(run_id):
    """Saves changed prompts. An image already made stays as it is until you redo it."""
    with run_queue.lock:
        state = RunState.load(run_id)
        if not state or not state.shots:
            return {"ok": False, "error": "That run is no longer saved."}, 404
        # Upscales of it waiting in the queue start from the set as saved, so they don't stop this.
        if set_in_hand(run_id)[0]:
            return {"ok": False, "error": "That run is going or queued. Stop it or take it out of the queue first."}, 409
        body = request.get_json(silent=True) or {}
        prompts = body.get("prompts")
        if not isinstance(prompts, list) or len(prompts) != len(state.shots) or not all(isinstance(p, str) and p.strip() for p in prompts):
            return {"ok": False, "error": "Every image needs a prompt."}, 400
        chosen, error = shot_seeds(body, len(state.shots))
        if error:
            return {"ok": False, "error": error}, 400
        for shot, prompt, seed in zip(state.shots, prompts, chosen):
            shot["prompt"] = prompt.strip()
            shot["seed"] = seed
        state.save()
    return {"ok": True}


@app.route("/image-runs/<run_id>/redo/<int:position>", methods=["POST"])
@password_required
def redo_image(run_id, position):
    """Makes one image again, on its seed if one is set or else a new one, leaving the others as they are."""
    state, refused = load_idle_run(run_id)
    if refused:
        return refused
    if not 1 <= position <= len(state.shots):
        return {"ok": False, "error": "That image isn't in this set."}, 400
    return queue_saved_run(state, redo=position)


@app.route("/image-runs/<run_id>/delete/<int:position>", methods=["POST"])
@password_required
def delete_image(run_id, position):
    """
    Takes one image and its prompt out of the set, so a Continue doesn't make it again. The last one takes the set with
    it. Sent with its file ({"file": ...}), that image wherever it is now: the page drops one at once and goes on to the
    next, so a second delete can come before the page has the set renumbered, and by place alone would take another.
    """
    state = RunState.load(run_id)
    if not state or not state.shots:
        return {"ok": False, "error": "That run is no longer saved."}, 404
    wanted = (request.get_json(silent=True) or {}).get("file") if request.is_json else None
    if isinstance(wanted, str) and wanted:
        position = next((i for i, s in enumerate(state.shots, 1) if s.get("file") == wanted), 0)
        if not position:
            return {"ok": False, "error": "That image is already gone."}, 404
    if not 1 <= position <= len(state.shots):
        return {"ok": False, "error": "That image isn't in this set."}, 400
    shot = state.shots[position - 1]
    refused = upscales_in_the_way(run_id, shot, last=len(state.shots) == 1)
    if refused:
        return refused
    from panel import trash
    try:
        if len(state.shots) == 1:
            trash.put_set(state)  # Into the bin, the set with it, for 3 days
            run_queue.forget(run_id=run_id)  # The set is gone, so its line in Finished goes too
            images = []
        else:
            if shot.get("file"):
                trash.put_image(state, shot, position)
                # Its small copies go, rather than staying in the run's folder for nothing: made again if it comes back.
                for copy in (state.thumbnail_path(shot), state.preview_path(shot)):
                    try:
                        os.remove(copy)
                    except FileNotFoundError:
                        pass
            del state.shots[position - 1]
            state.save()
            images = image_files(state)
    except OSError as error:
        return {"ok": False, "error": f"It couldn't go to the bin, a file being in use: {error}. Try again in a moment."}, 409
    _runs_cache["at"] = 0.0
    return {"ok": True, "images": images}


def continue_run(run_id):
    """Makes what's left of a planned or stopped set, or queues that behind the run in progress."""
    state, refused = load_idle_run(run_id)
    return refused or queue_saved_run(state)


def discard_run(run_id):
    """
    Gives up on what a stopped set has still to make. The images it did make stay, in Output, as a set of those;
    one that made none goes altogether.
    """
    state, refused = load_idle_run(run_id)
    if refused:
        return refused
    made = state.done
    if made:
        state.shots = made
        state.save()
    else:
        state.remove()
    _runs_cache["at"] = 0.0
    return {"ok": True}


UPSCALE = [sys.executable, "-m", "pipelines.image.upscale"]
UPSCALE_SCALES = (2, 3, 4)  # SeedVR2: times its size, its shorter side within SEEDVR2_MOST_EDGE
from pipelines.image.upscale import MOST_EDGE as SEEDVR2_MOST_EDGE, MOST_SIDE as UPSCALE_MOST_SIDE  # noqa: E402  What it makes and takes
UPSCALE_RESOLUTIONS = (720, 1080, 1440, 2160)  # SeedVR2's shorter side, as the Krea 2 workflow's 720p, 1080p, 1440p and 4K
# Ultimate SD is left out: its tiles, redrawn by these flow models, came out noisy rather than sharper.
UPSCALE_METHODS = ("seedvr2", "fast", "ultrasharp")
REFINE_UPSCALES = {"usdu": "Ultimate SD Upscale"}  # Drawn again with the set's model: denoise, not strength


def seedvr2_denoise(value):
    """SeedVR2's denoise (its latent noise) as asked, 0 to 1; ValueError otherwise."""
    denoise = float(value or 0)
    if not math.isfinite(denoise) or not 0 <= denoise <= 1:
        raise ValueError("Denoise is a number from 0 to 1.")
    return denoise


UPSCALER_NAMES = {"seedvr2": "SeedVR2", "fast": "Superscale-SP", "ultrasharp": "4x-UltraSharp", "usdu": "Ultimate SD Upscale"}


def upscale_detail(method, strength, end, denoise=None, supersample=False, model="standard", restore=False):
    """How a queued upscale is described in the queue: its upscaler, where it ends, and how."""
    name = UPSCALER_NAMES.get(method, method) + (" sharp" if method == "seedvr2" and model == "sharp" else "")
    parts = [name, f"{end[0]}×{end[1]}" if end else "twice the size"]
    if supersample:
        parts.append("supersample")
    elif restore:
        parts.append("restored at its size")
    if method == "seedvr2" and denoise:
        parts.append(f"denoise {denoise:g}")
    if method in ("fast", "ultrasharp"):
        parts.append(f"strength {round(strength * 100)}%")
    return ", ".join(parts)


TILED_MOST_SIDE = 4096  # The others: the longer side, so twice it stays within what an image here can be (8192)
WHOLE_IMAGE_UPSCALES = ("seedvr2",)
SEEDVR2_MODELS = ("standard", "sharp")


def upscale_problem(method, width, height):
    """Why this image is too big for this way of upscaling, or None. The page greys out the same (UPSCALE_LIMITS)."""
    if method in WHOLE_IMAGE_UPSCALES and min(width, height) > UPSCALE_MOST_SIDE:
        return (f"It's already {min(width, height)}px on its shorter side: SeedVR2 "
                f"takes up to {UPSCALE_MOST_SIDE}px. Ultimate SD, UltraSharp or Fast can still upscale it.")
    if method not in WHOLE_IMAGE_UPSCALES and max(width, height) > TILED_MOST_SIDE:
        return f"It's already {max(width, height)}px on its longer side: images past {TILED_MOST_SIDE}px aren't upscaled."
    return None


class UpscaleRefused(ValueError):
    """Why an upscale can't be queued as asked, with the HTTP status to say it with."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


# The sizes an upscale ends at: its own (SeedVR2 restores it), or 2, 3 or 4 times it; or an exact size, fitted.
UPSCALE_SIZES = ("1", "2", "3", "4", "exact")
TRUE = ("1", "on", "true", True)


def upscale_end(size, values):
    """
    Where an upscale ends, (w, h), for an image of size, as asked: values' size ("1" to "4" times, or "exact", fitted
    into end "WxH" keeping its shape), or as an older page asks: times or scale, output native or supersample (its
    own size), or SeedVR2's resolution (its shorter side). Twice it unless said. Raises UpscaleRefused.
    """
    width, height = size
    asked = str(values.get("size") or values.get("times") or values.get("scale") or "")
    if not asked and values.get("output") in ("native", "supersample"):
        asked = "1"
    if not asked and values.get("resolution") not in (None, "", "0", 0):
        try:
            resolution = int(values["resolution"])
        except (TypeError, ValueError):
            raise UpscaleRefused("Resolution is a number of pixels.")
        if resolution not in UPSCALE_RESOLUTIONS:
            raise UpscaleRefused("Unknown resolution.")
        if resolution <= min(size):
            raise UpscaleRefused(f"It's already {min(size)}px on its shorter side: pick a bigger resolution.")
        scale = resolution / min(size)
        return round(width * scale), round(height * scale)
    asked = asked or "2"
    if asked not in UPSCALE_SIZES:
        raise UpscaleRefused("An upscale ends at its own size, 2, 3 or 4 times it, or an exact size.")
    if asked == "exact":
        from pipelines.image.upscale import parse_end
        box = parse_end(values.get("end"))
        if not box:
            raise UpscaleRefused("Say the exact size as width x height, such as 3000x2000.")
        scale = min(box[0] / width, box[1] / height)
    else:
        scale = int(asked)
    return max(1, round(width * scale)), max(1, round(height * scale))


def upscale_fit(method, size, end, supersample=False):
    """
    The size an upscale of an image of size ends at, held to the most its upscaler makes, keeping its shape: SeedVR2's
    shorter side (of twice the end, supersampled), an upscale model's 4x, and the most an image here can be. Returns
    (end, why it was held, or None). As the page's upscaleFit, generation-history.js.
    """
    from pipelines.image.upscale import FAST_MOST_EDGE
    twice = 2 if supersample else 1
    limits = [(FAST_MOST_EDGE / max(end), f"{FAST_MOST_EDGE}px is the most an image here can be")]
    if method == "seedvr2":
        limits.append((SEEDVR2_MOST_EDGE / (min(end) * twice),
                       f"SeedVR2 makes at most {SEEDVR2_MOST_EDGE}px on the shorter side" + (", and Supersample works at twice the size" if supersample else "")))
    else:
        limits.append((min(4 * size[0] / end[0], 4 * size[1] / end[1]), f"{UPSCALER_NAMES.get(method, method)} makes at most 4 times the size"))
    scale, why = min(limits, key=lambda limit: limit[0])
    if scale >= 1:
        return tuple(end), None
    return (max(1, math.floor(end[0] * scale)), max(1, math.floor(end[1] * scale))), why


def plan_upscale(state, position, values):
    """
    An upscale of the image at position, as asked (values: method, strength, size and end, supersample, denoise and
    model, as the upscale box and Upscale image send them; or as an older page did, upscale_end): {"argv", "detail"}.
    Raises UpscaleRefused. The viewer's Upscale, a queued one edited, and Upscale image all check it here, the same way.
    """
    from pipelines.image.upscale import FAST_MOST_EDGE
    if not 1 <= position <= len(state.shots or []) or not state.shots[position - 1].get("file"):
        raise UpscaleRefused("That image isn't made yet.")
    shot = state.shots[position - 1]
    try:
        with Image.open(state.image_path(shot)) as image:
            size = image.size
    except OSError:
        raise UpscaleRefused("The original image could not be read.", 409)
    method = values.get("method") or "seedvr2"
    if method not in UPSCALE_METHODS:
        raise UpscaleRefused("Unknown way to upscale.")
    model = values.get("model") or "standard"
    if model not in SEEDVR2_MODELS:
        raise UpscaleRefused("Unknown SeedVR2 model.")
    problem = upscale_problem(method, *size)
    if problem:
        raise UpscaleRefused(problem)
    try:
        strength = float(values.get("strength") or 1)
    except (TypeError, ValueError):
        strength = math.nan
    if not math.isfinite(strength) or not 0 <= strength <= 1:
        raise UpscaleRefused("Strength is a number from 0 to 1.")
    supersample = values.get("supersample") in TRUE or values.get("output") == "supersample"
    end, _held = upscale_fit(method, size, upscale_end(size, values), supersample)
    # Supersampled, it's made at twice the size it ends at.
    work = (end[0] * 2, end[1] * 2) if supersample else end
    resolution, denoise = 0, None
    if method == "seedvr2":
        resolution = min(work)
        try:
            denoise = seedvr2_denoise(values.get("denoise")) or None
        except ValueError as e:
            raise UpscaleRefused(str(e))
    argv = [*UPSCALE, "--resume", state.id, "--image", str(position), "--file", shot["file"], "--method", method,
            "--strength", f"{strength:g}", "--end", f"{end[0]}x{end[1]}", *(["--supersample"] if supersample else []),
            *(["--resolution", str(resolution)] if resolution else []), *(["--denoise", f"{denoise:g}"] if denoise is not None else []),
            *(["--model", model] if method == "seedvr2" and model != "standard" else [])]
    restore = method == "seedvr2" and tuple(end) == tuple(size) and not supersample
    return {"argv": argv, "detail": upscale_detail(method, strength, end, denoise, supersample, model, restore)}


def queue_upscale(state, position, values):
    """Queues the upscale plan_upscale makes of it. Raises UpscaleRefused."""
    plan = plan_upscale(state, position, values)
    item = {"pipeline": "image", "label": queue_label(f"Upscale: {state.shots[position - 1]['title']}"), "detail": plan["detail"],
            "argv": plan["argv"], "env": {}, "resume": state.id}
    # As timed for this way of upscaling, per megapixel it makes (core/upscale_eta.py).
    item["estimate"] = UpscaleEta(item["argv"], IMAGE_TIMINGS).plan()["total"]
    queued = run_queue.add(item)
    _runs_cache["at"] = 0.0
    if item.get("error"):
        raise UpscaleRefused(item["error"], 500)
    return queued


def upscale_values():
    """What the upscale box sent: its JSON, or the query string an older page sends."""
    return {**request.args.to_dict(), **(request.get_json(silent=True) or {})}


@app.route("/image-runs/<run_id>/upscale/<int:position>", methods=["POST"])
@password_required
def upscale_image(run_id, position):
    """
    Queues one image of a set to be made bigger (or better at its size), as a new image in the set beside it. Several
    can wait at once, of one set or more: each finds its image by its file, as the ones before it add images to the set.
    """
    state = RunState.load(run_id)
    if not state or not state.shots:
        return {"ok": False, "error": "That run is no longer saved."}, 404
    if generating(run_id):
        return {"ok": False, "error": "That set is being made or is queued to be. Upscale it once it's done."}, 409
    try:
        queued = queue_upscale(state, position, upscale_values())
    except UpscaleRefused as e:
        return {"ok": False, "error": str(e)}, e.status
    return {"ok": True, "queued": queued}


# --- Photos brought in to upscale: a set of their own, with no prompt or model ---

# What a phone sends: HEIC (an iPhone's) opens once pillow-heif is installed.
try:
    import pillow_heif
    pillow_heif.register_heif_opener()
    HEIC = True
except ImportError:
    HEIC = False


def imported_photo(upload, path):
    """
    A photo saved as the set's PNG: turned the way it was held (its EXIF orientation), and without its EXIF, so a
    shared upscale doesn't carry where it was taken. Returns its size; ValueError if it isn't a picture this can read.
    """
    from PIL import ImageOps, UnidentifiedImageError
    try:
        with Image.open(upload.stream) as photo:
            upright = ImageOps.exif_transpose(photo)
            upright = upright.convert("RGBA" if "A" in upright.getbands() else "RGB")
    except (UnidentifiedImageError, OSError):
        heic = os.path.splitext(upload.filename or "")[1].lower() in (".heic", ".heif")
        raise ValueError("HEIC photos need pillow-heif: pip install pillow-heif, then restart the panel."
                         if heic and not HEIC else "not a picture this can read")
    media.save_png(upright, path)
    return upright.size


@app.route("/image-runs/import", methods=["POST"])
@password_required
def import_photos():
    """
    Photos of yours (from a phone, say) as a set of their own in Output, to upscale with the viewer's ways: each its own
    image, named after its file. {"ok", "run", "count", "size", "skipped": [what couldn't be read, and why]}.
    """
    uploads = [upload for upload in request.files.getlist("photos") if upload and upload.filename]
    if not uploads:
        return {"ok": False, "error": "Choose one or more images."}, 400
    try:
        state, skipped = import_images(uploads)
    except ValueError as e:
        return {"ok": False, "error": str(e)}, 400
    return {"ok": True, "run": state.id, "count": len(state.shots), "size": [state.width, state.height], "skipped": skipped}


def import_images(uploads):
    """
    Images of yours as a set of their own, each named after its file (imported_photo). Returns (the set, [what
    couldn't be read, and why]); ValueError where none could be.
    """
    state = RunState.new("Images to upscale", len(uploads), True, 0, 0)
    state.imported = True
    state.title = f"Upscale · {datetime.now():%d %b %H:%M}"
    state.output_name = unique_name(paths.OUTPUT_DIR, f"Upscale_{state.id[len('image_'):]}", "")
    os.makedirs(state.output_dir, exist_ok=True)
    shots, skipped = [], []
    for upload in uploads:
        stem = re.sub(r"[^\w-]+", "_", os.path.splitext(os.path.basename(upload.filename))[0]).strip("_")[:60] or "image"
        shot = {"number": len(shots) + 1, "title": stem, "prompt": "", "imported": True}
        shot["file"] = f"{state.file_stem(shot)}.png"
        try:
            size = imported_photo(upload, state.image_path(shot))
        except ValueError as e:
            skipped.append(f"{upload.filename}: {e}")
            continue
        state.width, state.height = state.width or size[0], state.height or size[1]
        shots.append(shot)
    if not shots:
        shutil.rmtree(state.output_dir, ignore_errors=True)
        raise ValueError("None of them could be read. " + " ".join(skipped))
    state.shots, state.count = shots, len(shots)
    state.save()
    _runs_cache["at"] = 0.0
    return state, skipped


# --- Upscale image: a model of its own in Generate, though no model makes anything. Its images go in as a set of
# their own (import_images), and each is upscaled the way Setup's Upscale says, as the viewer's would be. ---

UPSCALE_WORKFLOW = "upscale"
UPSCALE_LABEL = "Upscale image"
# What Setup's Upscale names each way, as Generate's Upscale does (core/workflow_options.py _image_upscale).
UPSCALE_LABELS = {"UltraSharp": "ultrasharp", "SeedVR2": "seedvr2", "Fast": "fast"}
# The Upscaler test: each way in turn, on each image. {(method, SeedVR2's model)}
UPSCALER_TEST = (("fast", "standard"), ("ultrasharp", "standard"), ("seedvr2", "standard"), ("seedvr2", "sharp"))


def upscale_takes():
    """What Upscale image takes: images to upscale, and Setup's Upscale (the same options as Generate's) to say how."""
    from pipelines.image import refine_upscale as ru
    from pipelines.image.upscale import DIT_MODELS
    return {"min_images": 1, "max_images": MOST_IMAGES_IN, "size": False, "model": None, "upscale": True, "options": [
        {"id": "image_upscale", "kind": "choice", "label": "Upscale", "choices": list(UPSCALE_LABELS), "default": "UltraSharp", "limits": {}},
        {"id": "image_upscale_denoise", "kind": "number", "label": "Denoise", "parent": "image_upscale", "default": "0", "min": 0, "max": 0.05, "step": 0.01},
        {"id": "image_upscale_output", "kind": "choice", "label": "Output", "parent": "image_upscale", "default": "bigger", "choices": list(ru.OUTPUTS)},
        {"id": "image_upscale_model", "kind": "choice", "label": "SeedVR2 model", "parent": "image_upscale", "default": "standard", "choices": list(DIT_MODELS)}]}


def upscale_entry():
    """Upscale image, as the workflow list gives each (panel/routes/workflows.py)."""
    return {"name": UPSCALE_WORKFLOW, "label": UPSCALE_LABEL, "takes": upscale_takes(), "family": UPSCALE_WORKFLOW, "family_label": UPSCALE_LABEL}


def upscale_requests(form):
    """
    The upscales the form asks of each image, as plan_upscale takes them: the one Setup's Upscale says, or with the
    Upscaler test on, each way in UPSCALER_TEST, each to the same size and as supersampled.
    Raises UpscaleRefused.
    """
    method = UPSCALE_LABELS.get(form.get("opt_image_upscale") or "UltraSharp")
    if not method:
        raise UpscaleRefused("Unknown way to upscale.")
    base = {"size": form.get("upscale_factor") or "2", "end": form.get("upscale_end") or "",
            "supersample": "1" if form.get("opt_image_upscale_output") == "supersample" else "",
            "denoise": form.get("opt_image_upscale_denoise") or "0", "model": form.get("opt_image_upscale_model") or "standard"}
    ways = UPSCALER_TEST if form.get("upscaler_test") else ((method, base["model"]),)
    return [{**base, "method": way, "model": model} for way, model in ways]


def generate_upscale():
    """Upscale image: its images brought in as a set, and each upscaled as asked. Those it couldn't are said."""
    uploads = form_uploads(request.files)
    if not uploads:
        return {"ok": False, "error": "Choose the image to upscale."}, 400
    try:
        asked = upscale_requests(request.form)
        state, refused = import_images(uploads)
    except (UpscaleRefused, ValueError) as e:
        return {"ok": False, "error": str(e)}, 400
    queued = 0
    for position, shot in enumerate(list(state.shots), 1):
        for values in asked:
            try:
                queue_upscale(state, position, values)
                queued += 1
            except UpscaleRefused as e:
                way = f" ({values['method']})" if len(asked) > 1 else ""
                refused.append(f"{shot['title']}{way}: {e}")
    if not queued:
        state.remove()
        _runs_cache["at"] = 0.0
        return {"ok": False, "error": " ".join(refused) or "Nothing to upscale."}, 400
    return {"ok": True, "queued": queued, "run": state.id, **({"refused": refused} if refused else {})}


def estimate_upscale(form):
    """What Upscale image should take: each upscale of each image, as each way is timed (core/upscale_eta.py)."""
    try:
        asked = upscale_requests(form)
    except UpscaleRefused as e:
        return {"ok": False, "error": str(e)}
    count = int(form.get("image_count")) if (form.get("image_count") or "").isdigit() else 1
    each = sum(UpscaleEta([*UPSCALE, "--method", values["method"]], IMAGE_TIMINGS).plan()["total"] for values in asked)
    total = each * max(1, count)
    return {"ok": True, "steps": [{"name": "Upscale", "seconds": total}], "total": total, "images": max(1, count) * len(asked),
            "image_render": each, "timed": True}


@app.route("/share-photos", methods=["POST"])
@password_required
def share_photos():
    """
    Photos shared from the phone's Share menu (the installed app's share_target): brought in as import_photos does,
    then the page opens on the box to upscale them. Those it couldn't read are said there.
    """
    reply = import_photos()
    body = reply[0] if isinstance(reply, tuple) else reply
    if not body.get("ok"):
        return redirect(url_for("index", upscale_error=body.get("error")))
    return redirect(url_for("index", upscale=body["run"], count=body["count"], w=body["size"][0], h=body["size"][1],
                            skipped=" ".join(body["skipped"]) or None))


@app.route("/image-runs/<run_id>/upscale-all", methods=["POST"])
@password_required
def upscale_all(run_id):
    """
    Queues every image of a set to upscale the same way (photos brought in, most often): those already upscaled
    aside. Each is checked as one would be; {"ok", "queued": how many, "refused": [each one left, and why]}.
    """
    state = RunState.load(run_id)
    if not state or not state.shots:
        return {"ok": False, "error": "That set is no longer saved."}, 404
    if generating(run_id):
        return {"ok": False, "error": "That set is being made or is queued to be. Upscale it once it's done."}, 409
    values, queued, refused = upscale_values(), 0, []
    originals = [(position, shot) for position, shot in enumerate(state.shots, 1) if shot.get("file") and not shot.get("upscaled_from")]
    for position, shot in originals:
        try:
            queue_upscale(state, position, values)
            queued += 1
        except UpscaleRefused as e:
            refused.append(f"{shot['title']}: {e}")
    if not queued:
        return {"ok": False, "error": " ".join(refused) or "Nothing in it to upscale."}, 400
    return {"ok": True, "queued": queued, "refused": refused}


@app.route("/image-runs/<run_id>/order", methods=["POST"])
@password_required
def order_image_set(run_id):
    """
    Puts a set's images in the order given by their files (the thumbnail grid's arrange). Not while it is being made
    or an upscale of it waits: those find their image as the set is, and an older one by its place in it.
    """
    files = (request.get_json(silent=True) or {}).get("files")
    state, refused = load_idle_run(run_id)
    if refused:
        return refused
    if any(is_upscale(item) and item.get("resume") == run_id for item in run_queue.pending()):
        return {"ok": False, "error": "An upscale of this set waits in the queue: arrange it once that's done."}, 409
    made = [shot for shot in state.shots if shot.get("file")]
    if not isinstance(files, list) or sorted(map(str, files)) != sorted(shot["file"] for shot in made) or len(set(files)) != len(files):
        return {"ok": False, "error": "That set changed: open it again."}, 409
    by_file = {shot["file"]: shot for shot in made}
    # Those not made yet (prompts still to render) stay after the ones that are.
    state.shots = [by_file[name] for name in files] + [shot for shot in state.shots if not shot.get("file")]
    state.save()
    _runs_cache["at"] = 0.0
    return {"ok": True}


@app.route("/image-runs/<run_id>/delete", methods=["POST"])
@password_required
def delete_image_set(run_id):
    """
    Deletes a whole set from Output: its prompts, and the images it made. A set the queue still has jobs for (to make
    more of it, or upscale it) is refused with those jobs listed, so the page can ask; asked again with dequeue, the
    jobs come out of the queue and the set goes. One being made right now has to be stopped first.
    """
    dequeue = bool((request.get_json(silent=True) or {}).get("dequeue"))
    with run_queue.lock:
        current = run_queue.current
        if (job.running and (job.progress or {}).get("run_id") == run_id) or (current and current.get("resume") == run_id):
            return {"ok": False, "error": "That set is being made right now. Stop it first, then delete it."}, 409
        queued = [item for item in run_queue.items if item.get("resume") == run_id]
        if queued and not dequeue:
            return {"ok": False, "queued": [item.get("label") or "A job" for item in queued],
                    "error": "That set is still in the queue."}, 409
        for item in queued:
            run_queue.remove(item["id"])
    state, refused = load_idle_run(run_id)
    if refused:
        return refused
    # Images moved from it into a collection aren't the set's any more: they stay, and the set with them, unseen.
    from panel import collections, trash
    moved = {key[2] for key in collections.membership() if key[0] == "image" and key[1] == run_id}
    try:
        if moved:
            # Each into the bin on its own, as it goes back into this set, which stays for those in collections.
            for position, shot in reversed([(n, shot) for n, shot in enumerate(state.shots, 1)
                                            if shot.get("file") and shot["file"] not in moved]):
                trash.put_image(state, shot, position)
                state.shots.remove(shot)
                state.save()
            state.shots = [shot for shot in state.shots if shot.get("file") in moved]
            state.save()
            _runs_cache["at"] = 0.0
            return {"ok": True}
        trash.put_set(state)  # Into the bin for 3 days
    except OSError as error:
        _runs_cache["at"] = 0.0
        return {"ok": False, "error": f"It couldn't go to the bin, a file being in use: {error}. Try again in a moment."}, 409
    run_queue.forget(run_id=run_id)  # Deleted from Output, it is gone from Finished too
    _runs_cache["at"] = 0.0
    return {"ok": True}


def context():
    return {
        "image_llms": [{"name": name, "label": label, "ready": planner.llm_configured(name)} for name, label in planner.LLMS],
        "image_stages": STAGES,
        "image_most": image_planner.MAX_IMAGES,
        "image_most_written": image_planner.MAX_WRITTEN,
        "image_words": {"least": image_planner.LEAST_WORDS, "most": image_planner.MOST_WORDS, "usual": image_planner.WORDS,
                        "suggested": image_planner.SUGGESTED_WORDS, "per_word": image_planner.TOKENS_PER_WORD,
                        "per_version": image_planner.VERSION_TOKENS, "spread": image_planner.WORD_SPREAD},
        # A clip's prompt: blank for each video model's own length (LTX-2 60-120, Wan 80-120, H3 150-500 as fits).
        "video_words": {"least": prompt_words.AUTO, "most": prompt_words.MOST["video"], "usual": prompt_words.AUTO,
                        "suggested": (60, 200), "per_word": image_planner.TOKENS_PER_WORD,
                        "per_version": image_planner.VERSION_TOKENS, "spread": prompt_words.SPREAD},
        "image_aspects": media.ASPECTS,
        "image_megapixels": media.MEGAPIXELS,
        "image_size_step": media.SIZE_STEP,
        "image_desktop_sizes": media.DESKTOP_SIZES,
        "image_phone_sizes": media.PHONE_SIZES,
        "image_models": models.for_the_page(),
    }


# Each saved set as last described, by id: (what it was described from, the description). Describing every set (its
# state, its images, its workflow, its estimate) for each status took about half a second for 190 sets, though a set
# hardly ever changes: one is only described again once something it shows comes from has changed.
_described = {}


def _description_stamps(folder, images=None, workflow=None):
    """What a set's description comes from, as it is now: its files, the timings, the settings, its images, its workflow."""
    return (disk.stamp(os.path.join(folder, "state.json")), disk.stamp(os.path.join(folder, "outcome.json")),
            disk.stamp(IMAGE_TIMINGS), disk.stamp(settings.PATH),
            disk.stamp(images) if images else None,  # Its folder: changed as an image is added, removed or renamed
            workflow_options._workflow_stamp(workflow) if workflow else None)


def _described_run(run_id):
    """
    A set as describe_run() says it, or False for one with no images planned yet, or None for none at all; it raises the
    checkpoint's error for a broken one, as RunState.load does, for the catalogue to report (run_checkpoint.catalogue).
    """
    if not RunState.RUN_ID.fullmatch(run_id):
        return None
    folder = os.path.join(RunState.runs_dir(), run_id)
    kept = _described.get(run_id)
    if kept and kept[0] == _description_stamps(folder, *kept[1]):
        return dict(kept[2]) if kept[2] else kept[2]
    state = RunState.load(run_id)
    if state is None:
        _described.pop(run_id, None)
        return None
    sources = (state.output_dir, state.workflow)
    stamps = _description_stamps(folder, *sources)
    described = describe_run(state) if state.shots else False
    _described[run_id] = (stamps, sources, described)
    return dict(described) if described else described


def describe_runs():
    """Every saved set with images planned, newest first, as the panel lists them (a copy each: the caller adds to it)."""
    asked = set()

    def described(run_id):
        asked.add(run_id)
        return _described_run(run_id)
    found = run_checkpoint.catalogue(RunState.runs_dir(), described)
    for run_id in set(_described) - asked:  # Deleted since: forgotten
        _described.pop(run_id, None)
    workflow_options.save_made_facts()  # What each workflow ran with, for the next start
    return [run for run in found if run]


PIPELINES["image"] = SimpleNamespace(
    load_run=RunState.load, describe_runs=describe_runs, continue_run=continue_run,
    discard_run=discard_run, delete_video=lambda folder, path: abort(404), captions=lambda: lambda name: {}, context=context,
    resume_argv=resume_argv, edit_continuation=edit_continuation, continued_detail=continued_detail, images_left=images_left,
    estimate=lambda argv, env: RunEta(argv, env, IMAGE_TIMINGS).plan()["total"])
