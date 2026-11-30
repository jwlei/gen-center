"""
Workflow comparisons: one prompt, as written and on one seed, through every image workflow of a kind (text to image, or
edit) at that workflow's own default settings, as one set: one workflow per model family, as Generate's Model picker
has them (the family's others are presets of it). With a LoRA comparison (core/lora_tests.py) asked for too, each runs
it at the form's settings with its own family's style LoRAs (a strength test after a base image with the LoRA off); one
with none runs once.
"""
import json
import os

from core import lora_tests, workflow_options
from core.saved_workflows import picker_label

ENV = "GEN_CENTER_WORKFLOW_TEST"
# What the form's "workflow_test" asks for, and the set's workflow pill for it.
KINDS = {"t2i": "All T2I workflows", "edit": "All edit workflows"}
# What a LoRA comparison asks for, taken to each workflow: the LoRA and strength chosen on the form are the form
# workflow's own, so each other one starts from its own.
LORA_FIELDS = ("lora_strength_test", "lora_style_test", "lora_test_step")


def requested(form):
    """The kind asked for ("t2i" or "edit"; the form's switches workflow_test_t2i and workflow_test_edit), or None."""
    return next((kind for kind in KINDS if form.get(f"workflow_test_{kind}") not in (None, "", "0")), None)


def made_for(kind, takes, images=0):
    """
    Whether a workflow belongs in this comparison, as Automatic picks (panel/image.py): text to image takes no image;
    an edit takes as many as were given, by itself or in a way of working of its own (mode_for).
    """
    return mode_for(kind, takes, images) is not None


def mode_for(kind, takes, images=0):
    """
    The options a workflow needs to run in this comparison: {} as it is; its own way of working that takes the images
    (Krea-2's image2image) for an edit it otherwise makes from text alone; None when it can't. An inpaint isn't one: it
    needs a part painted.
    """
    if kind == "t2i":
        return {} if takes["max_images"] == 0 else None
    if images and takes["min_images"] <= images <= takes["max_images"]:
        return {}
    for option in takes.get("options") or []:
        if not (option.get("one_of") and option.get("takes_by")):
            continue
        for choice in option["choices"]:
            took = option["takes_by"].get(choice) or {}
            if choice != "inpaint" and 1 <= took.get("min_images", 0) <= images <= took.get("max_images", 0):
                return {option["id"]: choice}
    return None


def variations(kind, entries, images=0, form=None, prefer=lora_tests.lora_hints.AUTHOR, retired=()):
    """
    One workflow of that kind per model family (chosen()), in name order, as the set's images: [{"kind", "workflow",
    "label"}], each with its "lora_test" when the form asks for a LoRA comparison and it has a style LoRA to compare.
    retired: workflows Settings has retired, left out as Generate's picker leaves them out.
    """
    if kind == "edit" and not images:
        raise ValueError("An edit comparison needs the image to edit: choose one.")
    if kind == "t2i" and images:
        raise ValueError("A text-to-image comparison makes images from text alone: leave the image out.")
    asked = {field: (form or {}).get(field) for field in LORA_FIELDS}
    usable = [entry for entry in entries if entry.get("pipeline") == "image" and "problem" not in entry
              and entry.get("name") not in retired and made_for(kind, entry["takes"], images)]
    found = []
    for entry in chosen(usable, (form or {}).get("workflow")):
        # Named as Generate's picker names it, as each image's title and its pill in the viewer.
        workflow = {"kind": kind, "workflow": entry["path"], "label": picker_label(entry["path"], "image")}
        mode = mode_for(kind, entry["takes"], images)
        if mode:
            workflow["options"] = mode
        try:
            loras = lora_tests.variations(asked, entry["takes"].get("options") or [], prefer, base=True)
        except ValueError:
            loras = []  # No style LoRA it can compare (or not at that increment): it runs once, at its defaults
        found += [{**workflow, "lora_test": lora} for lora in loras] or [workflow]
    if not found:
        raise ValueError(f"No {'text-to-image' if kind == 't2i' else 'edit'} workflow can run to compare.")
    return found


def family_of(entry):
    """A workflow's model family, as Generate's Model picker groups them (image-inputs.js familyOf)."""
    return entry.get("family") or entry["takes"].get("model") or f"workflow:{entry['name']}"


def model_of(entry):
    """The model file a workflow runs by default (its Model picker's), or None when it has no picker."""
    return next((option.get("default") for option in entry["takes"].get("options") or [] if option.get("id") == workflow_options.MODEL), None)


def chosen(entries, workflow=None):
    """
    One workflow per model family and model file it runs, in the order they come: a family is one workflow in
    Generate, its others presets of it, but one on another model file (a fine-tune) is its own. The form's own
    (workflow) where it's of that family and model, else the first.
    """
    found = {}
    for entry in entries:
        # A workflow of the family that runs another model (a fine-tune with its own LoRA and steps) is compared too.
        family = (family_of(entry), model_of(entry))
        if family not in found or entry.get("name") == workflow:
            found[family] = entry
    picked = {id(entry) for entry in found.values()}
    return [entry for entry in entries if id(entry) in picked]


def in_env(env=None):
    raw = (os.environ if env is None else env).get(ENV)
    if not raw:
        return []
    try:
        values = json.loads(raw)
    except (ValueError, TypeError) as error:
        raise ValueError("The saved workflow comparison is invalid.") from error
    lora_ok = lambda test: test is None or test == lora_tests.BASE or (isinstance(test, dict) and test.get("lora") == "1" and all(
        isinstance(test.get(key), str) for key in (workflow_options.LORA_NAME, workflow_options.LORA_STRENGTH)))
    if not isinstance(values, list) or not values or any(
            not isinstance(value, dict) or value.get("kind") not in KINDS or not lora_ok(value.get("lora_test"))
            or not all(isinstance(value.get(key), str) for key in ("workflow", "label"))
            or not (value.get("options") is None or isinstance(value["options"], dict) and all(
                isinstance(key, str) and isinstance(choice, str) for key, choice in value["options"].items())) for value in values):
        raise ValueError("The saved workflow comparison is invalid.")
    return values


def shots(template, values, seed):
    """The set's images: the same prompt and seed, each through its own workflow (and LoRA), named after them."""
    made = []
    for index, value in enumerate(values, 1):
        lora = value.get("lora_test")
        workflow = {key: value[key] for key in ("kind", "workflow", "label", "options") if key in value}
        title = value["label"] + (f" · {lora_tests.label(lora)}" if lora_tests.label(lora) else "")
        made.append({**template, "number": index, "file": None, "seed": seed, "workflow_test": workflow, "title": title,
                     **({"lora_test": dict(lora)} if lora else {})})
    return made


def kind_of(shots):
    """The kind a set compares ("t2i", "edit"), or None for a set that isn't a workflow comparison."""
    return next((shot["workflow_test"]["kind"] for shot in shots or []
                 if isinstance(shot.get("workflow_test"), dict) and shot["workflow_test"].get("kind") in KINDS), None)


def pill(shots):
    """The set's workflow pill ("All T2I workflows"), or None."""
    kind = kind_of(shots)
    return KINDS[kind] if kind else None


def shot_workflow(shot):
    """The workflow one comparison image ran through, as its pill says it (as Generate's picker names it), or None."""
    test = shot.get("workflow_test")
    if not isinstance(test, dict):
        return None
    return picker_label(test["workflow"], test.get("label")) if test.get("workflow") else test.get("label")
