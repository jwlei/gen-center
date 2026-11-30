"""Makes the Visual wizard's sample pictures: one a card (core/visuals.py samples), the same woman, seed and size each
time, straight through a workflow with no LoRA (Krea-2's, unless --workflow says another), saved small as
panel/static/visuals/<family>/<step>-<id>.webp, a set for each model family. The wizard shows the set of the workflow
chosen, Krea-2's where that has none. Nothing goes to the gallery. ComfyUI has to be running. Cards that already have a
picture are skipped, so a stopped run picks up where it left off; --again makes them all over, and --only makes some:

    python scripts/make_visual_samples.py
    python scripts/make_visual_samples.py --only style=film_noir --only lighting
    python scripts/make_visual_samples.py --workflow image_Qwen21_T2I_turbo.json --only style
    python scripts/make_visual_samples.py --loras
    python scripts/make_visual_samples.py --subject landscape --only style
    python scripts/make_visual_samples.py --list

--loras makes, in place of the cards, the LoRA step's: the neutral sample with each LoRA the workflow offers, at the
bottom and top of its strength range (core/visuals.py lora_strengths).
"""
import argparse
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from dotenv import load_dotenv  # noqa: E402

load_dotenv(os.path.join(ROOT, ".env"))

from PIL import Image  # noqa: E402

from core import visuals  # noqa: E402
from core import saved_workflows  # noqa: E402
from core.paths import SAVED_WORKFLOWS_DIR  # noqa: E402

VISUALS = os.path.join(ROOT, "panel", "static", "visuals")
WORKFLOW = "image_Krea2.json"
# The workflow's own options: its LoRA off, so each card shows the model's own take on the look.
OPTIONS = {"lora": "0"}
# As the wizard shows them: about twice a card's width on a phone, for a sharp picture.
THUMB_WIDTH, QUALITY = 360, 80


def wanted(only, subject=visuals.DEFAULT_SUBJECT, kinds=()):
    """
    The samples asked for: all, or those matching --only STEP or STEP=ID; with --kind, a step in kinds only its cards
    of those kinds (a step none of them is of keeps all its cards).
    """
    picked = []
    for step, card, prompt in visuals.samples(subject):
        if only and not any(want in (step, f"{step}={card}") for want in only):
            continue
        step_kinds, kind_of = visuals.STEP_KINDS.get(step, ((), {}))
        asked = [kind for kind in kinds if kind in step_kinds]
        if asked and kind_of[card] not in asked:
            continue
        picked.append((step, card, prompt))
    return picked


def family_of(workflow):
    """The model family a workflow runs (core/model_families.py), whose folder its samples go in."""
    name = os.path.splitext(os.path.basename(workflow))[0]
    family = saved_workflows._family_from_file(workflow, name, None)
    if not family:
        raise SystemExit(f"Can't tell which model family {os.path.basename(workflow)} runs.")
    return family


def save_small(source, target):
    """The render as a small webp, its 3:4 kept."""
    with Image.open(source) as image:
        image = image.convert("RGB")
        height = round(image.height * THUMB_WIDTH / image.width)
        image.resize((THUMB_WIDTH, height), Image.LANCZOS).save(target, "WEBP", quality=QUALITY, method=6)


def workflow_path(parser, name):
    """The workflow asked for, by its file name in logs/workflows or a path."""
    workflow = name if os.path.isfile(name) else os.path.join(SAVED_WORKFLOWS_DIR, name)
    if not os.path.isfile(workflow):
        parser.error(f"No workflow {name} in {SAVED_WORKFLOWS_DIR}.")
    return workflow


def make_loras(args):
    """Each LoRA the workflow offers, on the neutral sample, at each end of its strength range."""
    from pipelines.image.comfy import ImageClient
    workflow = workflow_path(argparse.ArgumentParser(), args.workflow)
    options = ImageClient(dict(OPTIONS), workflow_path=workflow).takes().get("options") or []
    names = next((option.get("choices") or [] for option in options if option.get("id") == "lora_name"), [])
    if not names:
        raise SystemExit(f"{os.path.basename(workflow)} has no LoRA to pick.")
    out = os.path.join(VISUALS, family_of(workflow))
    os.makedirs(out, exist_ok=True)
    prompt = visuals.lora_sample_prompt()
    todo = [(name, strength) for name in names for strength in visuals.lora_strengths(name)
            if args.again or not os.path.exists(os.path.join(out, visuals.lora_picture(name, strength)))]
    if args.list:
        for name, strength in todo:
            print(f"{name} @ {strength:g}")
        print(f"\n  {prompt}")
        return
    print(f"🎨 {len(todo)} LoRA samples to make with {os.path.basename(workflow)}, seed {visuals.SAMPLE_SEED}.")
    width, height = visuals.SAMPLE_SIZE
    with tempfile.TemporaryDirectory() as work:
        for number, (name, strength) in enumerate(todo, 1):
            print(f"[{number}/{len(todo)}] {name} @ {strength:g}")
            client = ImageClient({"lora": "1", "lora_name": name, "lora_strength": f"{strength:g}"}, workflow_path=workflow)
            try:
                made = client.render_image(prompt, [], width, height, os.path.join(work, f"lora-{number}"), visuals.SAMPLE_SEED)
            except RuntimeError as e:
                print(f"   ⚠️ {e}")
                continue
            save_small(made, os.path.join(out, visuals.lora_picture(name, strength)))
    print(f"✅ Saved in {out}. Reload the panel to see them.")


def main():
    parser = argparse.ArgumentParser(description="Makes the Visual wizard's sample pictures, a set for each model family.")
    parser.add_argument("--workflow", default=WORKFLOW, help="The image workflow to make them with, by file name in "
                        f"logs/workflows or a path (default {WORKFLOW}).")
    parser.add_argument("--only", action="append", default=[], metavar="STEP[=ID]", help="Only these cards, repeatable.")
    parser.add_argument("--again", action="store_true", help="Make them even where a picture already exists.")
    parser.add_argument("--loras", action="store_true", help="Make each LoRA's samples, at each end of its strength range.")
    parser.add_argument("--kind", action="append", default=[], metavar="KIND",
                        help='Only cards of this kind, where a step has kinds ("Anime & manga"), repeatable.')
    parser.add_argument("--subject", default=visuals.DEFAULT_SUBJECT, choices=list(visuals.SKIPS),
                        help="Make the cards' samples of this subject in place of the person (the Subject step).")
    parser.add_argument("--list", action="store_true", help="Print each card's prompt and make nothing.")
    args = parser.parse_args()
    if args.loras:
        return make_loras(args)
    samples = wanted(args.only, args.subject, args.kind)
    if args.list:
        for step, card, prompt in samples:
            print(f"{step}={card}\n  {prompt}\n")
        return
    if not samples:
        parser.error("--only matched no card.")
    from pipelines.image.comfy import ImageClient
    workflow = workflow_path(parser, args.workflow)
    out = os.path.join(VISUALS, family_of(workflow))
    os.makedirs(out, exist_ok=True)
    client = ImageClient(dict(OPTIONS), workflow_path=workflow)
    width, height = visuals.SAMPLE_SIZE
    todo = [s for s in samples if args.again or not os.path.exists(os.path.join(out, visuals.picture_name(s[0], s[1], args.subject)))]
    print(f"🎨 {len(todo)} of {len(samples)} samples to make with {os.path.basename(workflow)}, seed {visuals.SAMPLE_SEED}.")
    with tempfile.TemporaryDirectory() as work:
        for number, (step, card, prompt) in enumerate(todo, 1):
            print(f"[{number}/{len(todo)}] {step}={card}")
            try:
                made = client.render_image(prompt, [], width, height, os.path.join(work, f"{step}-{card}"), visuals.SAMPLE_SEED)
            except RuntimeError as e:
                print(f"   ⚠️ {e}")
                continue
            save_small(made, os.path.join(out, visuals.picture_name(step, card, args.subject)))
    print(f"✅ Saved in {out}. Reload the panel to see them.")


if __name__ == "__main__":
    main()
