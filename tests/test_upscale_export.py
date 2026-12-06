import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import saved_workflows  # noqa: E402
from pipelines.image import upscale_export as ux  # noqa: E402

W = lambda kind, **extra: [kind, extra] if extra else [kind]  # noqa: E731  A widget's spec
OPT = {"optional": {}}
# What ComfyUI says about the nodes these use, as much as the editor and the converter read.
INFO = {
    "LoadImage": {"input": {"required": {"image": [["example.png"], {"image_upload": True}]}}, "input_order": {"required": ["image"]},
                  "output": ["IMAGE", "MASK"]},
    "SaveImage": {"input": {"required": {"images": ["IMAGE"], "filename_prefix": W("STRING")}}, "input_order": {"required": ["images", "filename_prefix"]},
                  "output": [], "output_node": True},
    "PreviewImage": {"input": {"required": {"images": ["IMAGE"]}}, "output": [], "output_node": True},
    "ImageScaleBy": {"input": {"required": {"image": ["IMAGE"], "upscale_method": [["lanczos"]], "scale_by": W("FLOAT")}},
                     "input_order": {"required": ["image", "upscale_method", "scale_by"]}, "output": ["IMAGE"]},
    "UpscaleModelLoader": {"input": {"required": {"model_name": [[file for file, _ in ux.MODEL_METHODS.values()]]}}, "input_order": {"required": ["model_name"]}, "output": ["UPSCALE_MODEL"]},
    "ImageUpscaleWithModel": {"input": {"required": {"upscale_model": ["UPSCALE_MODEL"], "image": ["IMAGE"]}},
                              "input_order": {"required": ["upscale_model", "image"]}, "output": ["IMAGE"]},
    "SeedVR2LoadDiTModel": {"input": {"required": {"model": [list(ux.DIT_MODELS.values())], "device": [["cuda:0"]]}, "optional": {
        "blocks_to_swap": W("INT"), "swap_io_components": W("BOOLEAN"), "offload_device": [["cpu"]], "cache_model": W("BOOLEAN"),
        "attention_mode": [["sdpa", "sageattn_2"]], "torch_compile_args": ["TORCH_COMPILE_ARGS"]}},
        "input_order": {"required": ["model", "device"], "optional": ["blocks_to_swap", "swap_io_components", "offload_device", "cache_model",
                                                                     "attention_mode", "torch_compile_args"]}, "output": ["SEEDVR2_DIT"]},
    "SeedVR2LoadVAEModel": {"input": {"required": {"model": [["ema_vae_fp16.safetensors"]], "device": [["cuda:0"]]}, "optional": {
        name: W("BOOLEAN") if "tiled" in name or name == "cache_model" else W("INT") if "tile_" in name else [["false"]] if name == "tile_debug" else [["cpu"]]
        for name in ("encode_tiled", "encode_tile_size", "encode_tile_overlap", "decode_tiled", "decode_tile_size", "decode_tile_overlap",
                     "tile_debug", "offload_device", "cache_model")}},
        "input_order": {"required": ["model", "device"], "optional": ["encode_tiled", "encode_tile_size", "encode_tile_overlap", "decode_tiled",
                                                                     "decode_tile_size", "decode_tile_overlap", "tile_debug", "offload_device", "cache_model"]},
        "output": ["SEEDVR2_VAE"]},
    "SeedVR2VideoUpscaler": {"input": {"required": {
        "image": ["IMAGE"], "dit": ["SEEDVR2_DIT"], "vae": ["SEEDVR2_VAE"], "seed": W("INT"), "resolution": W("INT"), "max_resolution": W("INT"),
        "batch_size": W("INT"), "uniform_batch_size": W("BOOLEAN"), "color_correction": [["lab"]]}, "optional": {
        "temporal_overlap": W("INT"), "prepend_frames": W("INT"), "input_noise_scale": W("FLOAT"), "latent_noise_scale": W("FLOAT"),
        "offload_device": [["cpu"]], "enable_debug": W("BOOLEAN")}},
        "input_order": {"required": ["image", "dit", "vae", "seed", "resolution", "max_resolution", "batch_size", "uniform_batch_size",
                                     "color_correction"],
                        "optional": ["temporal_overlap", "prepend_frames", "input_noise_scale", "latent_noise_scale", "offload_device", "enable_debug"]},
        "output": ["IMAGE"]},
}


class UpscaleExportTest(unittest.TestCase):
    def test_each_reads_back_as_the_graph_the_panel_runs(self):
        for name, (build, note) in ux.WORKFLOWS.items():
            api = build()
            ui = ux.to_ui(api, INFO, note)
            self.assertEqual(ui["nodes"][-1]["type"], "Note", name)
            back = saved_workflows.to_api(ui, INFO, makes="image")
            ids = {node_id: str(number) for number, node_id in enumerate(api, 1)}
            for node_id, node in api.items():
                if node["class_type"] == "SaveImage":
                    continue
                got = back[ids[node_id]]["inputs"]
                for key, value in node["inputs"].items():
                    want = [ids[str(value[0])], value[1]] if isinstance(value, list) else value
                    seen = [str(got[key][0]), got[key][1]] if isinstance(got.get(key), list) else got.get(key)
                    self.assertEqual(seen, want, f"{name}: {node['class_type']}.{key}")

    def test_the_seed_and_upload_widgets_are_saved_as_the_editor_saves_them(self):
        ui = ux.to_ui(ux.seedvr2(), INFO)
        upscaler = next(node for node in ui["nodes"] if node["type"] == "SeedVR2VideoUpscaler")
        self.assertEqual(upscaler["widgets_values"][:2], [777, "fixed"])
        loader = next(node for node in ui["nodes"] if node["type"] == "LoadImage")
        self.assertEqual(loader["widgets_values"], [ux.EXAMPLE, "image"])

    def test_supersampled_ends_at_its_own_size(self):
        scales = lambda api: [node["inputs"]["scale_by"] for node in api.values() if node["class_type"] == "ImageScaleBy"]  # noqa: E731
        self.assertEqual(scales(ux.model("ultrasharp")), [0.5], "4x, then twice the size")
        self.assertEqual(scales(ux.model("ultrasharp", True)), [0.5, 0.5], "then back to its own")
        self.assertEqual(scales(ux.seedvr2(True)), [0.5])

    def test_the_upscale_folder_is_left_out_of_generates_models(self):
        names = ["image_Krea2.json", "upscale/Upscale SeedVR2.json"]
        reply = lambda value: mock.Mock(json=mock.Mock(return_value=value))  # noqa: E731
        with mock.patch.object(saved_workflows.requests, "get", side_effect=[reply(names), reply({})]) as get, \
             mock.patch.object(saved_workflows, "_model_files", return_value={}), \
             mock.patch.object(saved_workflows, "_forget_deleted"), mock.patch.object(saved_workflows, "_write_json"), \
             mock.patch.object(saved_workflows.os, "makedirs"):
            get.side_effect = [reply(names), reply({}), mock.Mock(json=mock.Mock(return_value={}), raise_for_status=mock.Mock(), content=b"{}")]
            found = saved_workflows._from_comfyui("http://comfy", "folder")
        self.assertEqual([entry["name"] for entry in found], ["image_Krea2.json"])


if __name__ == "__main__":
    unittest.main()
