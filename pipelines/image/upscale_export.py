"""
The panel's upscales as workflows of ComfyUI's own, to open and change there: saved in ComfyUI's workflows, in its
upscale/ folder (UPSCALE_FOLDER), which the panel leaves out of Generate's models (core/saved_workflows.py). Each is
the graph pipelines/image/upscale.py runs, saving its image rather than previewing it, with a note on how to use it.

    python -m pipelines.image.upscale_export

Run again after the panel's upscales change: it overwrites the ones it made.
"""
import argparse
import os
import sys
from urllib.parse import quote

import requests
from dotenv import load_dotenv

from core.saved_workflows import SEED_CONTROLS, UPSCALE_FOLDER, _is_widget, _spec_inputs
from pipelines.image.upscale import DIT_MODELS, MODEL_METHODS, MOST_EDGE, MOST_SIDE, fast_workflow, upscale_workflow
from pipelines.video.comfy import DEFAULT_COMFYUI_URL

# The picture each opens with: the one ComfyUI comes with, in its input folder.
EXAMPLE = "example.png"
SEEDVR2_NOTE = (f"SeedVR2, as the panel runs it on a 12 GB card (36 blocks swapped to the CPU, tiled VAE).\n\n"
                f"resolution: the shorter side it ends at, up to {MOST_EDGE}. Set it to the photo's own shorter side to restore it "
                f"at its size (photos up to {MOST_SIDE} on their shorter side).\n"
                f"latent_noise_scale: 0 restores it as it is; 0.01-0.05 draws more detail in.\n"
                f"model: {DIT_MODELS['sharp']} for crisper detail.")
MODEL_NOTE = "{name}: four times the size, then {then}. Adds no new content; the picture as it is with crisper edges."


def _saved(api, after, prefix):
    """The graph's preview swapped for a Save Image, fed from after."""
    api = {node_id: node for node_id, node in api.items() if node["class_type"] != "PreviewImage"}
    api["save"] = {"class_type": "SaveImage", "inputs": {"images": after, "filename_prefix": prefix}, "_meta": {"title": "Save Image"}}
    return api


def _halved(api, image, node_id):
    """Half the size, as the panel's supersample takes it back down."""
    api[node_id] = {"class_type": "ImageScaleBy", "inputs": {"image": image, "upscale_method": "lanczos", "scale_by": 0.5},
                    "_meta": {"title": "Half the size"}}
    return [node_id, 0]


def seedvr2(supersample=False):
    api = upscale_workflow(EXAMPLE, 2048)
    image = ["4", 0]
    if supersample:
        image = _halved(api, image, "half")
    return _saved(api, image, "upscale/seedvr2_supersampled" if supersample else "upscale/seedvr2")


def model(method, supersample=False):
    file, name = MODEL_METHODS[method]
    api = fast_workflow(EXAMPLE, file)
    # 4x, then twice the size; supersampled, back to its own as well.
    image = _halved(api, ["3", 0], "twice")
    if supersample:
        image = _halved(api, image, "back")
    return _saved(api, image, f"upscale/{method}{'_supersampled' if supersample else ''}")


# {file name: (the graph, its note)}
WORKFLOWS = {
    "Upscale SeedVR2": (lambda: seedvr2(), SEEDVR2_NOTE),
    "Supersample SeedVR2": (lambda: seedvr2(True), SEEDVR2_NOTE + "\n\nSupersampled: set resolution to twice the photo's "
                            "shorter side; it's then halved back to its own size."),
    "Upscale UltraSharp 2x": (lambda: model("ultrasharp"), MODEL_NOTE.format(name="4x-UltraSharp", then="half that: twice the size")),
    "Supersample UltraSharp": (lambda: model("ultrasharp", True), MODEL_NOTE.format(name="4x-UltraSharp", then="halved twice: back at its own size")),
    "Upscale Superscale-SP 2x": (lambda: model("fast"), MODEL_NOTE.format(name="Superscale-SP", then="half that: twice the size")),
}


def to_ui(api, info, note=""):
    """
    An API graph as the editor saves a workflow: its nodes in a row, each widget's value in ComfyUI's order for its
    inputs (core/saved_workflows.py reads them back the same way), a seed followed by the editor's "fixed", a Load Image's
    upload button by "image", and the note, if any, above them.
    """
    ids = {node_id: number for number, node_id in enumerate(api, 1)}
    nodes, links = [], []
    outgoing = {}
    for node_id, node in api.items():
        spec = info[node["class_type"]]
        every = _spec_inputs(spec)
        order = [*spec.get("input_order", {}).get("required", []), *spec.get("input_order", {}).get("optional", [])] or list(every)
        inputs, widgets = [], []
        for name in order:
            value = node["inputs"].get(name)
            config = every[name]
            if isinstance(value, list):
                link_id = len(links) + 1
                source = ids[str(value[0])]
                kind = info[api[str(value[0])]["class_type"]]["output"][value[1]]
                links.append([link_id, source, value[1], ids[node_id], len(inputs), kind])
                outgoing.setdefault((source, value[1]), []).append(link_id)
                inputs.append({"name": name, "type": kind, "link": link_id})
            elif _is_widget(config):
                widgets.append(value if name in node["inputs"] else (config[1].get("default") if len(config) > 1 and isinstance(config[1], dict) else None))
                if name in ("seed", "noise_seed") or (len(config) > 1 and isinstance(config[1], dict) and config[1].get("control_after_generate")):
                    widgets.append(SEED_CONTROLS[0])
                if len(config) > 1 and isinstance(config[1], dict) and config[1].get("image_upload"):
                    widgets.append("image")
            elif len(config) and not _is_widget(config):
                inputs.append({"name": name, "type": config[0], "link": None})
        number = ids[node_id]
        outputs = [{"name": kind, "type": kind, "links": [], "slot_index": slot} for slot, kind in enumerate(spec.get("output", []))]
        nodes.append({"id": number, "type": node["class_type"], "pos": [40 + 360 * (number - 1), 200], "size": [320, 260],
                      "flags": {}, "order": number - 1, "mode": 0, "inputs": inputs, "outputs": outputs,
                      "title": node.get("_meta", {}).get("title", node["class_type"]),
                      "properties": {"Node name for S&R": node["class_type"]}, "widgets_values": widgets})
    for node in nodes:
        for output in node["outputs"]:
            output["links"] = outgoing.get((node["id"], output["slot_index"]), [])
    if note:
        nodes.append({"id": len(nodes) + 1, "type": "Note", "pos": [40, -60], "size": [520, 220], "flags": {}, "order": len(nodes),
                      "mode": 0, "inputs": [], "outputs": [], "properties": {}, "widgets_values": [note]})
    return {"last_node_id": len(nodes), "last_link_id": len(links), "nodes": nodes, "links": links, "groups": [], "config": {},
            "extra": {}, "version": 0.4}


def export(url, info):
    """Saves each in ComfyUI's workflows, upscale/ folder, over what was there. Returns the names saved."""
    saved = []
    for name, (build, note) in WORKFLOWS.items():
        path = quote(f"workflows/{UPSCALE_FOLDER}{name}.json", safe="")
        response = requests.post(f"{url}/api/userdata/{path}", params={"overwrite": "true"}, json=to_ui(build(), info, note), timeout=10)
        response.raise_for_status()
        saved.append(name)
    return saved


def main(argv=None):
    load_dotenv()
    argparse.ArgumentParser(description=__doc__.strip().splitlines()[0]).parse_args(argv)
    url = (os.getenv("COMFYUI_URL") or DEFAULT_COMFYUI_URL).rstrip("/")
    try:
        info = requests.get(f"{url}/object_info", timeout=60).json()
        saved = export(url, info)
    except (requests.RequestException, ValueError, KeyError) as e:
        print(f"❌ Could not save them in ComfyUI: {e}")
        return 1
    for name in saved:
        print(f"✅ {UPSCALE_FOLDER}{name}")
    print("Open them in ComfyUI's Workflows. The panel leaves this folder out of Generate's models.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
