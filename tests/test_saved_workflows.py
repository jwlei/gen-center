"""Turning what ComfyUI saves into what its API takes, and finding the inputs to fill."""
import json
import os
import tempfile
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fakes import (OBJECT_INFO, edit_image_workflow, fibo2_workflow, h3_workflow, reference_workflow, saved_workflow, switchable_workflow,
                   text_only_workflow, text_to_image_workflow)

from core import saved_workflows, workflow_options
from fakes import _ui_node, turbo_workflow
from core import seeds
from core.saved_workflows import _installed_as
from core.saved_workflows import (Unusable, _from_comfyui, _grow_references, _from_earlier, _prepare, find_fields, find_image_fields, frames_for,
                                  image_model, image_takes, is_for_image, is_for_shorts, pipeline_of, takes, to_api)


def node_of(ui, node_id):
    return next(node for node in ui["nodes"] if node["id"] == node_id)


class WhichPipelineTest(unittest.TestCase):
    def test_the_suffix_decides(self):
        self.assertTrue(is_for_shorts("x_shorts.json"))
        self.assertFalse(is_for_shorts("x.json"))
        self.assertFalse(is_for_shorts("shorts_x.json"))

    def test_the_prefix_makes_it_an_image_workflow(self):
        self.assertEqual(pipeline_of("image_krea2_turbo_t2i_int8.json"), "image")
        self.assertEqual(pipeline_of("mine/image_edit.json"), "image", "in a folder too")
        self.assertEqual(pipeline_of("video_image_to_video.json"), "video")
        self.assertEqual(pipeline_of("image_x_shorts.json"), "shorts", "tuned for Shorts is tuned for Shorts")
        self.assertFalse(is_for_image("my_image_edit.json"))

    def test_one_that_saves_images_is_for_image_whatever_its_name(self):
        self.assertEqual(pipeline_of("Fibo2_turbo_edit_test.json", fibo2_workflow()), "image")
        self.assertEqual(pipeline_of("Fibo2_turbo_edit_test.json"), "video", "by name alone it would be a film")
        self.assertEqual(pipeline_of("film.json", saved_workflow()), "video", "it saves a video")
        self.assertEqual(pipeline_of("x_shorts.json", fibo2_workflow()), "shorts")

    def test_shorts_needs_load_audio_and_video_does_not(self):
        import json
        import tempfile

        with tempfile.TemporaryDirectory() as folder:
            for stem, fields in (("film", {"prompt": "1.text"}), ("silent_shorts", {"prompt": "1.text"}),
                                 ("talks_shorts", {"prompt": "1.text", "audio": "2.audio"})):
                with open(os.path.join(folder, stem + ".json"), "w", encoding="utf-8") as f:
                    json.dump({}, f)
                with open(os.path.join(folder, stem + ".map.json"), "w", encoding="utf-8") as f:
                    json.dump({"_saved_as": stem + ".json", **fields}, f)
            self.assertEqual(sorted(entry["label"] for entry in _from_earlier(folder)), ["film", "talks_shorts"])


class ConvertTest(unittest.TestCase):
    def test_only_what_the_video_needs_reaches_the_api(self):
        api = to_api(saved_workflow(), OBJECT_INFO)
        self.assertEqual(sorted(api, key=int), ["1", "2", "3", "4", "5", "6", "7", "11"])
        self.assertNotIn("8", api, "a preview would save files of its own")

    def test_the_editors_parts_are_resolved(self):
        sampler = to_api(saved_workflow(), OBJECT_INFO)["6"]["inputs"]
        self.assertEqual(sampler["positive"], ["2", 0], "through Set and Get")
        self.assertEqual(sampler["model"], ["1", 0], "through the bypassed LoRA")
        self.assertEqual((sampler["seed"], sampler["steps"]), (123, 20), "the seed's dropdown isn't an input")

    def test_a_bypassed_image_is_switched_on(self):
        api = to_api(saved_workflow(), OBJECT_INFO)
        self.assertEqual(api["5"]["inputs"]["start_image"], ["4", 0])
        self.assertEqual(api["4"]["inputs"]["image"], "example.png")

    def test_savevideo_becomes_one_that_stays_out_of_the_output_folder(self):
        save = to_api(saved_workflow(), OBJECT_INFO)["11"]
        self.assertEqual(save["class_type"], "VHS_VideoCombine")
        self.assertIs(save["inputs"]["save_output"], False)
        self.assertEqual(save["inputs"]["images"], ["7", 0], "CreateVideo's own input")
        self.assertEqual(save["inputs"]["frame_rate"], 24)

    def test_what_wont_run_says_why(self):
        missing_model = saved_workflow()
        node_of(missing_model, 1)["widgets_values"] = ["gone.safetensors"]
        with self.assertRaisesRegex(Unusable, "gone.safetensors"):
            to_api(missing_model, OBJECT_INFO)

        missing_node = saved_workflow()
        node_of(missing_node, 7)["type"] = "SomeoneElsesNode"
        with self.assertRaisesRegex(Unusable, "SomeoneElsesNode"):
            to_api(missing_node, OBJECT_INFO)

        looping = {"nodes": [{"id": 1, "type": "loop", "inputs": []}], "links": [], "definitions": {"subgraphs": [
            {"id": "loop", "inputs": [], "outputs": [], "links": [], "nodes": [{"id": 1, "type": "loop", "inputs": []}]}]}}
        with self.assertRaisesRegex(Unusable, "contain each other"):
            to_api(looping, OBJECT_INFO)

        no_combine = {kind: spec for kind, spec in OBJECT_INFO.items() if kind != "VHS_VideoCombine"}
        with self.assertRaisesRegex(Unusable, "VideoHelperSuite"):
            to_api(saved_workflow(), no_combine)


class SubgraphTest(unittest.TestCase):
    def test_a_subgraph_opens_as_if_unpacked(self):
        api = to_api(text_to_image_workflow(), OBJECT_INFO, makes="image")
        by_class = {node["class_type"]: node for node in api.values()}
        self.assertEqual(by_class["KSampler"]["inputs"]["seed"], 99, "what's set on its face wins over what's inside")
        self.assertEqual(by_class["KSampler"]["inputs"]["steps"], 8, "what isn't on its face stays as saved inside")
        self.assertEqual(by_class["PrimitiveStringMultiline"]["inputs"]["value"], "saved prompt")
        self.assertEqual(by_class["EmptyLatentImage"]["inputs"]["width"], ["49", 0], "wired to a node outside it")
        self.assertEqual(by_class["PreviewImage"]["inputs"]["images"][0], next(k for k, n in api.items() if n["class_type"] == "VAEDecode"), "its output goes on to the node outside")

    def test_a_video_workflow_in_a_subgraph_opens_too(self):
        ui = saved_workflow()
        inner = [node for node in ui["nodes"] if node["id"] in (1, 2, 3)]
        ui["nodes"] = [node for node in ui["nodes"] if node["id"] not in (1, 2, 3)] + [
            {"id": 99, "type": "sub", "inputs": [], "outputs": [{"type": "MODEL"}, {"type": "CONDITIONING"}, {"type": "CONDITIONING"}], "widgets_values": []}]
        # The clip links now run inside it. What leaves it comes from its outputs.
        ui["links"] = [link for link in ui["links"] if link[0] not in (2, 7)]
        for link in ui["links"]:
            if link[1] in (1, 2, 3):
                link[1], link[2] = 99, {1: 0, 2: 1, 3: 2}[link[1]]
        ui["definitions"] = {"subgraphs": [{"id": "sub", "inputs": [], "outputs": [{"name": "m"}, {"name": "p"}, {"name": "n"}], "nodes": inner, "links": [
            {"id": 2, "origin_id": 1, "origin_slot": 1, "target_id": 2, "target_slot": 0, "type": "CLIP"},
            {"id": 7, "origin_id": 1, "origin_slot": 1, "target_id": 3, "target_slot": 0, "type": "CLIP"},
            {"id": 50, "origin_id": 1, "origin_slot": 0, "target_id": -20, "target_slot": 0, "type": "MODEL"},
            {"id": 51, "origin_id": 2, "origin_slot": 0, "target_id": -20, "target_slot": 1, "type": "CONDITIONING"},
            {"id": 52, "origin_id": 3, "origin_slot": 0, "target_id": -20, "target_slot": 2, "type": "CONDITIONING"}]}]}
        api = to_api(ui, OBJECT_INFO)
        self.assertEqual(api[find_fields(api, OBJECT_INFO)["prompt"][0]]["inputs"]["text"], "saved positive")
        self.assertEqual(api["6"]["inputs"]["negative"][0], next(k for k, n in api.items() if n["inputs"].get("text") == "saved negative"))


class ImageWorkflowTest(unittest.TestCase):
    def test_text_to_image(self):
        api = to_api(text_to_image_workflow(), OBJECT_INFO, makes="image")
        kinds = [node["class_type"] for node in api.values()]
        fields = find_image_fields(api, OBJECT_INFO)
        self.assertEqual(api[fields["prompt"][0]]["inputs"][fields["prompt"][1]], "saved prompt")
        self.assertEqual(api[fields["width"][0]]["class_type"], "EmptyLatentImage")
        self.assertEqual(image_takes(fields), {"min_images": 0, "max_images": 0, "size": True, "model": None})
        self.assertNotIn("SaveImage", kinds, "it would write to ComfyUI's output folder")
        self.assertIn("PreviewImage", kinds)

    def test_a_switch_goes_the_way_its_set(self):
        kinds = [node["class_type"] for node in to_api(text_to_image_workflow(), OBJECT_INFO, makes="image").values()]
        self.assertNotIn("ComfySwitchNode", kinds)
        self.assertNotIn("LoraLoaderModelOnly", kinds, "a style LoRA that's off needs no file")
        self.assertNotIn("TextGenerate", kinds, "and nothing rewrites the prompt, though refining was on")

    def test_image_edit(self):
        api = to_api(edit_image_workflow(), OBJECT_INFO, makes="image")
        fields = find_image_fields(api, OBJECT_INFO)
        self.assertEqual(api[fields["prompt"][0]]["inputs"]["prompt"], "saved instruction", "the positive one, not the negative")
        self.assertEqual(image_takes(fields, image_model(api)), {"min_images": 1, "max_images": 1, "size": True, "model": "qwen_image_edit"},
                         "its size follows the image, which it can't run without")
        self.assertNotIn("FluxKontextImageScale", [node["class_type"] for node in api.values()], "or the size asked for would be snapped away")
        encoders = [node for node in api.values() if node["class_type"] == "TextEncodeQwenImageEditPlus"]
        self.assertTrue(all(node["inputs"]["image1"] == [fields["image"][0], 0] for node in encoders))
        self.assertTrue(all("image2" not in node["inputs"] for node in encoders), "the input nothing is plugged into is left out")
        self.assertIsInstance(next(node for node in api.values() if node["class_type"] == "KSampler")["inputs"]["seed"], int)

    def test_fibo2_edits_up_to_sixteen_or_none(self):
        api = to_api(fibo2_workflow(), OBJECT_INFO, makes="image")
        _grow_references(api, OBJECT_INFO)
        fields = find_image_fields(api, OBJECT_INFO)
        self.assertEqual(image_takes(fields, image_model(api)), {"min_images": 0, "max_images": 16, "size": True, "model": "fibo2"},
                         "a required list that can hold none, and the node's own 16 names, not twenty")
        encoder = next(node for node in api.values() if node["class_type"] == "TextEncodeFibo2")
        self.assertEqual(sorted(name for name in encoder["inputs"] if name.startswith("images.")), sorted(f"images.image_{n}" for n in range(1, 17)))
        self.assertEqual((fields["prompt"], fields["width"]), (["4", "prompt"], ["4", "width"]), "its prompt and size are on the encoder")
        self.assertEqual(fields["image_link"], ["4", "images.image_1"], "the bypassed image comes out when it's left empty")

    def test_the_text_encoder_says_which_model(self):
        api = {"1": {"class_type": "CLIPLoader", "inputs": {"type": "krea2"}, "_meta": {"title": "x"}}}
        self.assertEqual(image_model(api), "krea2")
        self.assertIsNone(image_model({"1": {"class_type": "CLIPLoader", "inputs": {"type": "sd3"}, "_meta": {"title": "x"}}}))

    def test_what_wont_run_says_why(self):
        with self.assertRaisesRegex(Unusable, "Save Image"):
            to_api(reference_workflow(), OBJECT_INFO, makes="image")
        missing = edit_image_workflow()
        missing["definitions"]["subgraphs"][0]["nodes"][0]["widgets_values"] = ["gone.safetensors"]
        with self.assertRaisesRegex(Unusable, "gone.safetensors"):
            to_api(missing, OBJECT_INFO, makes="image")


class MossImageWorkflowTest(unittest.TestCase):
    def workflow(self):
        return {"nodes": [
            _ui_node(1, "UNETLoader", {"unet_name": "moss.safetensors"}),
            _ui_node(2, "CLIPLoader", {"clip_name": "qwen.safetensors", "type": "moss_image"}),
            _ui_node(3, "CLIPTextEncode", {"text": "positive"}, {"clip": 1}),
            _ui_node(4, "CLIPTextEncode", {"text": "negative"}, {"clip": 2}),
            _ui_node(5, "ResolutionSelector", {"megapixels": 2}),
            _ui_node(6, "EmptyFlux2LatentImage", {"batch_size": 1}, {"width": 3, "height": 4}),
            _ui_node(7, "BasicScheduler", {"steps": 25}, {"model": 5}),
            _ui_node(8, "SamplerCustom", {"noise_seed": 1, "cfg": 3.0},
                     {"model": 6, "positive": 7, "negative": 8, "sigmas": 9, "latent_image": 10}),
            _ui_node(9, "VAEDecode", links={"samples": 11}),
            _ui_node(10, "PreviewImage", links={"images": 12}),
        ], "links": [
            [1, 2, 0, 3, 0, "CLIP"], [2, 2, 0, 4, 0, "CLIP"],
            [3, 5, 0, 6, 0, "INT"], [4, 5, 1, 6, 1, "INT"],
            [5, 1, 0, 7, 0, "MODEL"], [6, 1, 0, 8, 0, "MODEL"],
            [7, 3, 0, 8, 1, "CONDITIONING"], [8, 4, 0, 8, 2, "CONDITIONING"],
            [9, 7, 0, 8, 3, "SIGMAS"], [10, 6, 0, 8, 4, "LATENT"],
            [11, 8, 0, 9, 0, "LATENT"], [12, 9, 0, 10, 0, "IMAGE"],
        ]}

    def info(self):
        specs = {
            "UNETLoader": {"unet_name": [["moss.safetensors"]]},
            "CLIPLoader": {"clip_name": [["qwen.safetensors"]], "type": [["moss_image"]]},
            "ResolutionSelector": {"megapixels": ["FLOAT", {}]},
            "EmptyFlux2LatentImage": {"width": ["INT", {}], "height": ["INT", {}], "batch_size": ["INT", {}]},
            "SamplerCustom": {"model": ["MODEL"], "positive": ["CONDITIONING"], "negative": ["CONDITIONING"],
                              "sigmas": ["SIGMAS"], "latent_image": ["LATENT"], "noise_seed": ["INT", {}],
                              "cfg": ["FLOAT", {}]},
        }
        return {**OBJECT_INFO, **{name: {"display_name": name, "input": {"required": required}}
                                  for name, required in specs.items()}}

    def test_import_mapping_options_and_filled_render(self):
        from unittest import mock
        from pipelines.image.comfy import ImageClient
        from pipelines.image import models

        ui, info = self.workflow(), self.info()
        api, fields, model, options = workflow_options.convert(ui, info, {"steps": "12", "cfg": "2"}, pipeline="image")
        self.assertEqual(model, models.MOSS_IMAGE)
        self.assertEqual(models.label(model), "MOSS Image")
        self.assertEqual(image_takes(fields, model), {"min_images": 0, "max_images": 0, "size": True, "model": model})
        self.assertEqual(fields, {"prompt": ["3", "text"], "width": ["6", "width"], "height": ["6", "height"]})
        self.assertEqual(api["7"]["inputs"]["steps"], 12)
        self.assertEqual(api["8"]["inputs"]["cfg"], 2)
        self.assertTrue({"steps", "cfg", "negative"} <= {option["id"] for option in options})
        client = ImageClient.__new__(ImageClient)
        client.workflow, client.fields = api, fields
        client._run = mock.Mock(return_value={})
        client._download = mock.Mock(return_value="image.png")
        self.assertEqual(client._render_once("new prompt", [], 768, 1024, "output", 123), "image.png")
        sent, seed = client._run.call_args.args
        self.assertEqual((sent["3"]["inputs"]["text"], sent["6"]["inputs"]["width"], sent["6"]["inputs"]["height"]),
                         ("new prompt", 768, 1024))
        self.assertEqual((sent["4"]["inputs"]["text"], seed), ("negative", 123))
        self.assertTrue(seeds.apply(sent, seed))
        self.assertEqual(sent["8"]["inputs"]["noise_seed"], 123)

    def test_missing_text_encoder_is_reported(self):
        info = self.info()
        info["CLIPLoader"]["input"]["required"]["clip_name"][0][:] = ["other.safetensors"]
        with self.assertRaisesRegex(Unusable, "qwen.safetensors"):
            workflow_options.convert(self.workflow(), info, pipeline="image")


class EditorOnlyTest(unittest.TestCase):
    def api(self, chosen=None):
        return workflow_options.convert(switchable_workflow(), OBJECT_INFO, chosen)

    def test_what_only_the_editor_has_is_left_out(self):
        api = self.api()[0]
        kinds = {node["class_type"] for node in api.values()}
        self.assertFalse(kinds & {"Label (rgthree)", "Bookmark (rgthree)", "Fast Groups Bypasser (rgthree)"})
        self.assertNotIn("Image Saver", kinds, "it writes to ComfyUI's output folder, and Civitai")
        self.assertIn("PreviewImage", kinds)

    def test_anything_everywheres_links_are_made(self):
        api = self.api()[0]
        encoder = next(node for node in api.values() if node["class_type"] == "CLIPTextEncode")
        self.assertEqual(encoder["inputs"]["clip"], ["1", 1])

    def test_a_node_saved_without_its_widgets_names_gets_them_from_comfyui(self):
        enhancer = self.api()[0]["2"]["inputs"]
        self.assertEqual((enhancer["enabled"], enhancer["strength"], enhancer["debug"]), (True, 1.5, False))

    def test_a_workflow_that_only_previews_is_for_images(self):
        ui = text_to_image_workflow()
        ui["nodes"][0] = _ui_node(29, "PreviewImage", links={"images": 44})
        self.assertEqual(pipeline_of("simple.json", ui), "image")
        self.assertIn("PreviewImage", [node["class_type"] for node in to_api(ui, OBJECT_INFO, makes="image").values()])


class OptionsTest(unittest.TestCase):
    def options(self, ui=None):
        return {option["id"]: option for option in workflow_options.offered(ui or switchable_workflow(), OBJECT_INFO)}

    def test_each_switch_and_setting_is_an_option(self):
        options = self.options()
        self.assertEqual(sorted(options), ["additional_loras", "group_color_correction", "group_sharpen", "group_sharpen.kernel_size", "group_upscaler", "group_upscaler.choice",
                                           "lora", "lora_name", "lora_strength", "model_file", "prompt_boost", "prompt_enhancer", "steps"])
        self.assertEqual(options["prompt_enhancer"]["role"], "llm", "chosen with the LLM, not as a switch")
        self.assertNotIn("group_prompt_enhancer", options, "the pipeline writes the prompt: its own enhancer stays off")
        self.assertEqual((options["group_sharpen"]["default"], options["steps"]["default"]), ("0", "8"))
        self.assertEqual(options["group_upscaler.choice"]["choices"], ["720p", "1080p", "4K"])
        self.assertEqual((options["lora"]["default"], options["lora_name"]["default"], options["prompt_boost"]["default"]), ("0", "DETAILV3_1.safetensors", "1.5"),
                         "the LoRA the workflow has is the one to start from, where it's installed")
        self.assertEqual(options["lora_name"]["labels"]["DETAILV3_1.safetensors"], "DETAILV3", "said without .safetensors or a download's _1")
        self.assertTrue(options["lora"]["advanced"] and options["lora"]["below"])

    def test_one_that_cant_run_says_why(self):
        self.assertIn("LayerColor", self.options()["group_color_correction"]["problem"])
        self.assertNotIn("problem", self.options()["group_sharpen"])

    def test_a_run_makes_the_workflow_again_as_chosen(self):
        api = workflow_options.convert(switchable_workflow(), OBJECT_INFO, {
            "group_sharpen": "1", "group_upscaler": "1", "group_upscaler.choice": "1080p", "lora": "1", "lora_strength": "0.7", "prompt_boost": "0", "steps": "12"})[0]
        kinds = [node["class_type"] for node in api.values()]
        self.assertEqual(kinds.count("Image Lucy Sharpen"), 2, "the sharpen group, and the one inside the upscaler")
        self.assertEqual(next(node for node in api.values() if node["class_type"] == "CustomCombo")["inputs"]["choice"], "1080p")
        lora = next(node for node in api.values() if node["class_type"] == "Power Lora Loader (rgthree)")["inputs"]["lora_1"]
        self.assertEqual((lora["on"], lora["strength"], lora["lora"]), (True, 0.7, "DETAILV3_1.safetensors"), "the file where it's installed")
        self.assertIs(api["2"]["inputs"]["enabled"], False)
        self.assertEqual(next(node for node in api.values() if node["class_type"] == "KSampler")["inputs"]["steps"], 12)

    def test_a_custom_combo_says_the_index_of_its_choice(self):
        # ComfyUI's editor sends the index; without it the node gives 0, and SeedVR2 set to 4K ran at 720p.
        for choice, index in (("1080p", 1), ("4K", 2)):
            api = workflow_options.convert(switchable_workflow(), OBJECT_INFO, {"group_upscaler": "1", "group_upscaler.choice": choice})[0]
            combo = next(node for node in api.values() if node["class_type"] == "CustomCombo")["inputs"]
            self.assertEqual((combo["choice"], combo["index"]), (choice, index))

    def test_as_saved_the_switched_off_parts_are_left_out(self):
        kinds = [node["class_type"] for node in workflow_options.convert(switchable_workflow(), OBJECT_INFO)[0].values()]
        self.assertNotIn("Image Lucy Sharpen", kinds)
        self.assertNotIn("CustomCombo", kinds)

    def test_choices_are_checked(self):
        options = list(self.options().values())
        self.assertIsNone(workflow_options.check(options, {"group_sharpen": "1", "steps": "20", "lora": "0"}))
        self.assertIsNone(workflow_options.check(options, {"lora_detailv3_1": "0.7"}), "as a run before the LoRA setting chose it")
        self.assertIn("can't be changed", workflow_options.check(options, {"group_color_correction": "1"}))
        self.assertIn("one of", workflow_options.check(options, {"group_upscaler.choice": "8K"}))
        self.assertIn("from 1 to 150", workflow_options.check(options, {"steps": "0"}))
        # One the workflow no longer has, as a run made before kept: nothing to set, so no reason to refuse it.
        self.assertIsNone(workflow_options.check(options, {"made_up": "1"}))

    def test_a_templates_subgraph_switches_are_options(self):
        options = self.options(text_to_image_workflow())
        self.assertEqual(options["face_enable_lora"]["default"], "0")
        self.assertIn("isn't installed", options["face_enable_lora"]["problem"], "its LoRA file isn't there to switch on")
        self.assertNotIn("face_prompt_enhance", options, "kept off")
        ui = text_to_image_workflow()
        ui["nodes"][1]["widgets_values"][4] = "lora.safetensors"
        self.assertNotIn("problem", self.options(ui)["face_enable_lora"])
        api = workflow_options.convert(ui, OBJECT_INFO, {"face_enable_lora": "1"})[0]
        self.assertIn("LoraLoaderModelOnly", [node["class_type"] for node in api.values()], "its switch went the way chosen")


def one_of_workflow():
    """
    Like FoxFurEssence's Krea2 workflow, small: text2image or image2image, one kept on by a Bypasser set to "always one",
    into rgthree's Any Switch; Aspect Ratio or Custom Size the same way under a Muter, the Custom Size group muted with
    the Width and Height the pipeline fills; and an Extra group of its own under another Muter, muted.
    """
    placed = lambda node, x, y: {**node, "pos": [x, y]}
    switcher = lambda node_id, kind, title, match, restriction: {**_ui_node(node_id, kind, title=title), "pos": [0, 1000 + node_id],
                                                                 "properties": {"matchTitle": match, "matchColors": "", "toggleRestriction": restriction}}
    nodes = [
        placed(_ui_node(1, "CheckpointLoader", {"ckpt_name": "model.safetensors"}, outputs=["MODEL", "CLIP"]), 0, 0),
        placed(_ui_node(4, "CLIPTextEncode", {"text": "saved prompt"}, {"clip": 7}, ["CONDITIONING"]), 0, 100),
        placed(_ui_node(5, "EmptyLatentImage", {"batch_size": 1}, {"width": 20, "height": 21}, ["LATENT"]), 500, 0),
        placed(_ui_node(9, "LoadImage", values=["example.png", "image"], outputs=["IMAGE", "MASK"], mode=4), 500, 300),
        placed(_ui_node(10, "VAEEncode", links={"pixels": 10}, outputs=["LATENT"], mode=4), 500, 350),
        placed(_ui_node(11, "Any Switch (rgthree)", links={"any_01": 11, "any_02": 12}, outputs=["*"], title="Latent"), 0, 200),
        placed(_ui_node(6, "KSampler", {"seed": 0, "steps": 0}, {"model": 1, "positive": 2, "negative": 3, "latent_image": 4}, ["LATENT"],
                        values=[1, "fixed", 8]), 0, 300),
        placed(_ui_node(7, "VAEDecode", links={"samples": 5}, outputs=["IMAGE"]), 0, 400),
        placed(_ui_node(8, "PreviewImage", links={"images": 6}), 0, 500),
        placed(_ui_node(12, "ResolutionSelector", {"aspect_ratio": "9:16"}, outputs=["INT", "INT"]), 900, 0),
        placed(_ui_node(13, "PrimitiveInt", values=[1024, "fixed"], outputs=["INT"], title="Width", mode=2), 900, 300),
        placed(_ui_node(14, "PrimitiveInt", values=[2048, "fixed"], outputs=["INT"], title="Height", mode=2), 900, 350),
        placed(_ui_node(15, "Any Switch (rgthree)", links={"any_01": 13, "any_02": 14}, outputs=["*"], title="Width"), 0, 600),
        placed(_ui_node(16, "Any Switch (rgthree)", links={"any_01": 15, "any_02": 16}, outputs=["*"], title="Height"), 0, 650),
        placed(_ui_node(17, "PrimitiveFloat", values=[0.5], outputs=["FLOAT"], mode=2), 1300, 0),
        placed(_ui_node(18, "SolidMask", values=[1, 512, 512], outputs=["MASK"]), 1300, 300),
        placed({**_ui_node(19, "mxSlider", values=[0, 0.6, 1], outputs=["FLOAT"], title="Denoise", mode=4),
                "properties": {"value": 0.6, "min": 0.2, "max": 1, "step": 0.02}}, 500, 320),
        switcher(30, "Fast Groups Bypasser (rgthree)", "Whatcha Up To?", "text2image|image2image", "always one"),
        switcher(31, "Fast Groups Muter (rgthree)", "Latent Size", "Aspect Ratio|Custom Size", "always one"),
        switcher(32, "Fast Groups Muter (rgthree)", None, "Extra", "default"),
        switcher(33, "Fast Groups Muter (rgthree)", None, "i2i Entire Image", "default"),
    ]
    links = [[1, 1, 0, 6, 0, "MODEL"], [7, 1, 1, 4, 0, "CLIP"], [2, 4, 0, 6, 1, "CONDITIONING"], [3, 4, 0, 6, 2, "CONDITIONING"], [4, 11, 0, 6, 3, "LATENT"],
             [5, 6, 0, 7, 0, "LATENT"], [6, 7, 0, 8, 0, "IMAGE"], [10, 9, 0, 10, 0, "IMAGE"], [11, 5, 0, 11, 0, "LATENT"],
             [12, 10, 0, 11, 1, "LATENT"], [13, 12, 0, 15, 0, "INT"], [14, 13, 0, 15, 1, "INT"], [15, 12, 1, 16, 0, "INT"],
             [16, 14, 0, 16, 1, "INT"], [20, 15, 0, 5, 0, "INT"], [21, 16, 0, 5, 1, "INT"]]
    groups = [{"title": "text2image", "bounding": [450, -50, 200, 150]}, {"title": "image2image", "bounding": [450, 250, 200, 150]},
              {"title": "Aspect Ratio", "bounding": [850, -50, 200, 150]}, {"title": "Custom Size", "bounding": [850, 250, 200, 150]},
              {"title": "Extra", "bounding": [1250, -50, 200, 150]}, {"title": "i2i Entire Image", "bounding": [1250, 250, 200, 150]}]
    return {"nodes": nodes, "links": links, "groups": groups}


ONE_OF_INFO = {**OBJECT_INFO,
               "Any Switch (rgthree)": {"display_name": "Any Switch", "input": {"required": {}, "optional": {"any_01": ["*"], "any_02": ["*"]}}},
               "VAEEncode": {"display_name": "VAEEncode", "input": {"required": {"pixels": ["IMAGE"]}}},
               "ResolutionSelector": {"display_name": "ResolutionSelector", "input": {"required": {"aspect_ratio": [["9:16"]]}}},
               "SolidMask": {"display_name": "SolidMask", "input": {"required": {"value": ["FLOAT", {}], "width": ["INT", {}], "height": ["INT", {}]}}},
               "mxSlider": {"display_name": "mxSlider", "input": {"required": {"Xi": ["INT", {}], "Xf": ["FLOAT", {}], "isfloatX": ["INT", {}]}}}}


class OneOfGroupsTest(unittest.TestCase):
    """rgthree's "always one" switchers: their groups are one choice, and the size's are the pipeline's."""

    def options(self):
        return {option["id"]: option for option in workflow_options.offered(one_of_workflow(), ONE_OF_INFO)}

    def test_groups_kept_one_on_are_one_choice(self):
        options = self.options()
        mode = options["one_of_text2image_image2image"]
        self.assertEqual((mode["kind"], mode["label"], mode["choices"], mode["default"]),
                         ("choice", "Whatcha Up To?", ["text2image", "image2image", "inpaint"], "text2image"))
        self.assertFalse({"group_text2image", "group_image2image", "group_aspect_ratio", "group_custom_size", "group_i2i_entire_image"} & set(options),
                         "no tickbox each, the size's aren't offered, and whole image or painted part is the inpaint choice")
        self.assertEqual(mode["takes_by"]["text2image"]["max_images"], 0)
        self.assertEqual(mode["takes_by"]["image2image"]["max_images"], 1, "image2image takes the image it starts from")
        self.assertEqual(mode["takes_by"]["inpaint"]["max_images"], 1)

    def test_inpaint_starts_from_the_image_without_the_full_mask(self):
        for mode, whole in (("image2image", 0), ("inpaint", 2)):
            ui = workflow_options._before(one_of_workflow(), list(self.options().values()), {"one_of_text2image_image2image": mode})
            self.assertEqual((node_of(ui, 9)["mode"], node_of(ui, 5)["mode"], node_of(ui, 18)["mode"]), (0, 4, whole),
                             "image2image's group on, text2image's off; the full mask muted only to inpaint")

    def test_image_to_images_denoise_is_a_setting_under_the_mode(self):
        denoise = self.options()["one_of_text2image_image2image.denoise"]
        self.assertEqual((denoise["default"], denoise["min"], denoise["max"], denoise["step"], denoise["for"], denoise["parent"]),
                         ("0.6", 0.2, 1.0, 0.02, ["image2image", "inpaint"], "one_of_text2image_image2image"))
        ui = workflow_options._before(one_of_workflow(), list(self.options().values()),
                                      {"one_of_text2image_image2image": "image2image", "one_of_text2image_image2image.denoise": "0.4"})
        self.assertEqual((node_of(ui, 19)["widgets_values"][1], node_of(ui, 19)["properties"]["value"]), (0.4, 0.4))

    def test_the_chosen_one_runs_and_the_other_doesnt(self):
        api, fields, _, _ = workflow_options.convert(one_of_workflow(), ONE_OF_INFO)
        kinds = {node["class_type"] for node in api.values()}
        self.assertIn("EmptyLatentImage", kinds)
        self.assertNotIn("LoadImage", kinds)
        api, fields, _, _ = workflow_options.convert(one_of_workflow(), ONE_OF_INFO, {"one_of_text2image_image2image": "image2image"})
        self.assertIn("image", fields)
        self.assertNotIn("EmptyLatentImage", {node["class_type"] for node in api.values()})

    def test_the_size_chosen_is_the_one_made(self):
        # As saved, Aspect Ratio was on and Any Switch took its size first: the size chosen on the form was ignored.
        api, fields, _, _ = workflow_options.convert(one_of_workflow(), ONE_OF_INFO)
        self.assertEqual((fields["width"], fields["height"]), (["13", "value"], ["14", "value"]))
        self.assertNotIn("12", api, "the aspect ratio picker is off")
        self.assertEqual(api["15"]["inputs"], {"any_02": ["13", 0]})

    def test_a_muted_group_starts_off_and_is_muted_again(self):
        options = self.options()
        self.assertEqual(options["group_extra"]["default"], "0")
        ui = workflow_options._before(one_of_workflow(), list(options.values()), {"group_extra": "1"})
        self.assertEqual(node_of(ui, 17)["mode"], 0)
        ui = workflow_options._before(ui, list(options.values()), {"group_extra": "0"})
        self.assertEqual(node_of(ui, 17)["mode"], 2, "a Muter's group is muted, not bypassed")

    def test_a_run_takes_the_images_of_its_choice(self):
        takes = {"min_images": 0, "max_images": 0, "options": list(self.options().values())}
        self.assertEqual(workflow_options.takes_for(takes, {})["max_images"], 0)
        self.assertEqual(workflow_options.takes_for(takes, {"one_of_text2image_image2image": "image2image"})["max_images"], 1)


def krea2_template():
    """Like ComfyUI's Krea-2 template, small: one KSampler and no 2nd pass of its own."""
    return {"nodes": [
        _ui_node(1, "CheckpointLoader", {"ckpt_name": "model.safetensors"}, outputs=["MODEL", "CLIP"]),
        _ui_node(2, "CLIPLoader", values=["qwen3vl.safetensors", "krea2"], outputs=["CLIP"]),
        _ui_node(4, "CLIPTextEncode", {"text": "saved prompt"}, {"clip": 7}, ["CONDITIONING"]),
        _ui_node(5, "EmptyLatentImage", {"width": 1024, "height": 1024, "batch_size": 1}, outputs=["LATENT"]),
        _ui_node(6, "KSampler", {"seed": 0, "steps": 0}, {"model": 1, "positive": 2, "negative": 3, "latent_image": 4}, ["LATENT"],
                 values=[1, "fixed", 8]),
        _ui_node(7, "VAEDecode", links={"samples": 5}, outputs=["IMAGE"]),
        _ui_node(8, "PreviewImage", links={"images": 6})],
        "links": [[1, 1, 0, 6, 0, "MODEL"], [7, 2, 0, 4, 0, "CLIP"], [2, 4, 0, 6, 1, "CONDITIONING"], [3, 4, 0, 6, 2, "CONDITIONING"],
                  [4, 5, 0, 6, 3, "LATENT"], [5, 6, 0, 7, 0, "LATENT"], [6, 7, 0, 8, 0, "IMAGE"]]}


KREA2_INFO = {**OBJECT_INFO,
              "CLIPLoader": {"display_name": "CLIPLoader", "input": {"required": {"clip_name": [["qwen3vl.safetensors"]], "type": [["krea2"]]}}},
              "ClownsharKSampler_Beta": {"display_name": "ClownsharKSampler", "input": {"required": {}, "optional": {}}}}


class SecondPassTest(unittest.TestCase):
    """A Krea-2 workflow without a 2nd pass gets one to switch on, with its strength, as the community ones have."""

    def test_offered_off_with_its_strength(self):
        options = {option["id"]: option for option in workflow_options.offered(krea2_template(), KREA2_INFO)}
        self.assertEqual((options["second_pass"]["default"], options["second_pass.strength"]["default"], options["second_pass.strength"]["parent"]),
                         ("0", "0.2", "second_pass"))
        api = workflow_options.convert(krea2_template(), KREA2_INFO)[0]
        self.assertNotIn("second_pass", api, "off as saved")

    def test_on_it_refines_what_the_sampler_made(self):
        api = workflow_options.convert(krea2_template(), KREA2_INFO, {"second_pass": "1", "second_pass.strength": "0.3"})[0]
        refine = api["second_pass"]["inputs"]
        self.assertEqual((refine["denoise"], refine["steps_to_run"], refine["latent_image"], refine["model"]), (0.3, 3, ["6", 0], ["1", 0]))
        self.assertEqual(api["7"]["inputs"]["samples"], ["second_pass", 1], "the decode takes its denoised output")

    def test_not_for_other_models_or_without_res4lyf(self):
        for ui, info in ((krea2_template(), OBJECT_INFO), (switchable_workflow(), KREA2_INFO)):
            self.assertNotIn("second_pass", {option["id"] for option in workflow_options.offered(ui, {**info, "CLIPLoader": KREA2_INFO["CLIPLoader"]})})


class MergedKreaTest(unittest.TestCase):
    """What lets one Krea-2 workflow stand for several: its VAE to pick, and the Enhancer's strength beside its group."""

    def info(self, vaes):
        return {**KREA2_INFO, "VAELoader": {"display_name": "VAELoader", "input": {"required": {"vae_name": [vaes]}}}}

    def with_vae(self):
        ui = krea2_template()
        ui["nodes"].append(_ui_node(9, "VAELoader", values=["krea2RealVae_v10.safetensors"], outputs=["VAE"]))
        ui["nodes"][[n["id"] for n in ui["nodes"]].index(7)]["inputs"].append({"name": "vae", "type": "VAE", "link": 8})
        ui["links"].append([8, 9, 0, 7, 1, "VAE"])
        return ui

    # VAEs by their layers, as each file's header says them: two the same can stand in for each other.
    SHAPES = {"krea2RealVae_v10.safetensors": frozenset({("decoder.conv_in.weight", (384, 16, 3, 3, 3))}),
              "qwen_image_vae.safetensors": frozenset({("decoder.conv_in.weight", (384, 16, 3, 3, 3))}),
              "LTX23_video_vae_bf16.safetensors": frozenset({("decoder.conv_in.weight", (1024, 128, 3, 3, 3))})}

    def test_the_vaes_krea2_decodes_with_are_a_choice(self):
        from core import model_files
        vaes = ["krea2RealVae_v10.safetensors", "qwen_image_vae.safetensors", "LTX23_video_vae_bf16.safetensors"]
        with mock.patch.object(model_files, "vae_shape", self.SHAPES.get):
            options = {o["id"]: o for o in workflow_options.offered(self.with_vae(), self.info(vaes))}
            api = workflow_options.convert(self.with_vae(), self.info(vaes), {"vae_file": "qwen_image_vae.safetensors"})[0]
        self.assertEqual((options["vae_file"]["default"], options["vae_file"]["choices"]),
                         ("krea2RealVae_v10.safetensors", ["krea2RealVae_v10.safetensors", "qwen_image_vae.safetensors"]),
                         "those of the same layers, whatever they're called; not another model's")
        self.assertEqual(api["9"]["inputs"]["vae_name"], "qwen_image_vae.safetensors")

    def test_one_installed_is_shown_greyed_out(self):
        options = {o["id"]: o for o in workflow_options.offered(self.with_vae(), self.info(["krea2RealVae_v10.safetensors"]))}
        self.assertEqual(options["vae_file"]["choices"], ["krea2RealVae_v10.safetensors"])
        self.assertIn("No other VAE", options["vae_file"]["problem"], "in its place still, saying why it can't be changed")

    def test_the_enhancer_switched_by_its_group_has_its_strength_beside_it(self):
        ui = self.with_vae()
        ui["nodes"].append({**_ui_node(10, "ComfyUI-Krea2T-Enhancer", values=[True, 0.5, False], outputs=["MODEL"], mode=4), "pos": [500, 0]})
        ui["nodes"].append({**_ui_node(11, "Fast Groups Bypasser (rgthree)"), "pos": [0, 1000], "properties": {"matchTitle": "Enhancer", "matchColors": ""}})
        ui["groups"] = [{"title": "Enhancer", "bounding": [450, -50, 200, 150]}]
        for node in ui["nodes"]:
            node.setdefault("pos", [0, 0])
        options = {o["id"]: o for o in workflow_options.describe(ui, self.info(["krea2RealVae_v10.safetensors"]))}
        self.assertEqual((options["group_enhancer.strength"]["default"], options["group_enhancer.strength"]["parent"]), ("0.5", "group_enhancer"))
        before = workflow_options._before(ui, list(options.values()), {"group_enhancer": "1", "group_enhancer.strength": "1.5"})
        self.assertEqual(node_of(before, 10)["widgets_values"][1], 1.5)


class FinishingSettingsTest(unittest.TestCase):
    """Beside Sharpen: its px and str. A switch whose file isn't installed, off: not offered."""

    def test_sharpen_has_its_size_and_strength_beside_it(self):
        info = {**OBJECT_INFO, "Image Lucy Sharpen": {"display_name": "Sharpen", "input": {"required": {
            "images": ["IMAGE"], "iterations": ["INT", {}], "kernel_size": ["INT", {}]}}}}
        ui = switchable_workflow()
        node_of(ui, 8)["widgets_values"] = [1, 3]
        options = {o["id"]: o for o in workflow_options.describe(ui, info)}
        self.assertEqual((options["group_sharpen.kernel_size"]["label"], options["group_sharpen.kernel_size"]["default"]), ("px", "3"))
        self.assertEqual((options["group_sharpen.iterations"]["label"], options["group_sharpen.iterations"]["default"]), ("str", "1"))
        before = workflow_options._before(ui, list(options.values()), {"group_sharpen": "1", "group_sharpen.kernel_size": "5", "group_sharpen.iterations": "2"})
        self.assertEqual(node_of(before, 8)["widgets_values"], [2, 5])

    def test_a_switch_whose_file_isnt_installed_isnt_offered(self):
        # As the merged Krea-2's Turbo LoRA? says without its LoRA.
        missing = lambda option, *rest: ("Needs KREA\krea2_turbo_lora.safetensors, which isn't installed."
                                         if option["id"] == "group_sharpen" else None)
        with mock.patch.object(workflow_options, "lora_problem", missing):
            ids = {o["id"] for o in workflow_options.offered(switchable_workflow(), OBJECT_INFO)}
        self.assertNotIn("group_sharpen", ids, "its LoRA isn't installed and it's off: nothing to offer")
        self.assertIn("group_color_correction", ids, "one that needs a node pack stays, greyed out with why")


class FilePickerTest(unittest.TestCase):
    """Every workflow's files to pick, from what's installed: its text encoder by name, any precision of it."""

    def test_the_copies_of_its_encoder_and_not_another(self):
        from core import model_files
        base = model_files.encoder_base
        self.assertEqual(base("qwen3vl_4b_fp8_scaled.safetensors"), base("qwen3VL4BAbliteratedComfyui_v10_full_fp8.safetensors"))
        self.assertEqual(base("qwen3vl_32b_minimax_h3_int8_convrot.safetensors"), base("qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors"))
        self.assertNotEqual(base("qwen3vl_4b_bf16.safetensors"), base("qwen3vl_8b_int8_convrot.safetensors"), "another size is another encoder")
        self.assertIsNone(base("qwen3.5_9b_qwen_image_2.1_pe_t2i.int8_convrot.safetensors"), "a prompt enhancer isn't one")


class SamplingOptionsTest(unittest.TestCase):
    """Sampler, scheduler, CFG, the negative prompt and LTX's own settings: each changes the input it is for."""
    INFO = {"KSampler": {"input": {"required": {"sampler_name": [["euler", "uni_pc"]], "scheduler": [["simple", "karras"]]}}},
            "KSamplerSelect": {"input": {"required": {"sampler_name": [["euler", "lcm"]]}}},
            "LoraLoader": {"input": {"required": {"lora_name": [["a.safetensors", "b.safetensors"]]}}}}

    def ksampler(self):
        return {"1": {"class_type": "KSampler", "inputs": {"steps": 20, "cfg": ["2", 0], "sampler_name": "euler", "scheduler": "simple",
                                                           "positive": ["3", 0], "negative": ["4", 0]}},
                "2": {"class_type": "PrimitiveFloat", "inputs": {"value": 4.0}},
                "3": {"class_type": "CLIPTextEncode", "inputs": {"text": "a cat"}},
                "4": {"class_type": "CLIPTextEncode", "inputs": {"text": "ugly"}}}

    def ltx(self):
        return {"1": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "lcm"}},
                "2": {"class_type": "CFGGuider", "inputs": {"cfg": 1, "positive": ["5", 0], "negative": ["5", 0]}},
                "3": {"class_type": "ManualSigmas", "inputs": {"sigmas": "1, 0"}},
                "4": {"class_type": "PrimitiveFloat", "inputs": {"value": 24}},
                "5": {"class_type": "LTXVConditioning", "inputs": {"frame_rate": ["4", 0], "positive": ["6", 0], "negative": ["7", 0]}},
                "6": {"class_type": "CLIPTextEncode", "inputs": {"text": "a cat"}},
                "7": {"class_type": "CLIPTextEncode", "inputs": {"text": "blurry"}},
                "8": {"class_type": "LTXVImgToVideoInplace", "inputs": {"strength": 1.0}},
                "9": {"class_type": "LTXVImgToVideoInplace", "inputs": {"strength": 1.0}},
                "10": {"class_type": "LTX2_NAG", "inputs": {"nag_scale": 11.0}},
                "11": {"class_type": workflow_options.LORA_LOADER, "inputs": {"model": ["12", 0]}}}

    def test_sampler_scheduler_and_cfg_sit_under_steps(self):
        found = {option["id"]: option for option in workflow_options._tune(self.ksampler(), self.INFO, {})}
        self.assertEqual([found[key]["parent"] for key in ("sampler", "scheduler", "cfg")], ["steps"] * 3)
        self.assertEqual((found["sampler"]["default"], found["cfg"]["default"], found["negative"]["default"]), ("euler", "4.0", "ugly"))
        self.assertFalse(any(option.get("problem") for option in found.values()))

    def test_each_choice_changes_its_own_input(self):
        api = self.ksampler()
        workflow_options._tune(api, self.INFO, {"sampler": "uni_pc", "scheduler": "karras", "cfg": "6.5", "negative": "blurry"})
        self.assertEqual((api["1"]["inputs"]["sampler_name"], api["1"]["inputs"]["scheduler"]), ("uni_pc", "karras"))
        self.assertEqual(api["2"]["inputs"]["value"], 6.5, "the CFG primitive, not the sampler's link")
        self.assertEqual(api["4"]["inputs"]["text"], "blurry")
        self.assertEqual(api["3"]["inputs"]["text"], "a cat", "the prompt itself is left alone")

    def test_a_distilled_graph_locks_its_sampling(self):
        api = self.ltx()
        found = {option["id"]: option for option in workflow_options._tune(api, self.INFO, {"sampler": "euler", "cfg": "3"})}
        self.assertTrue(found["sampler"]["problem"] and found["cfg"]["problem"])
        self.assertEqual((api["1"]["inputs"]["sampler_name"], api["2"]["inputs"]["cfg"]), ("lcm", 1), "locked ones aren't changed")
        self.assertIn("The workflow", workflow_options.check(list(found.values()), {"cfg": "3"}))

    def test_ltx_options_change_their_nodes(self):
        api = self.ltx()
        found = {option["id"]: option for option in workflow_options._tune(
            api, self.INFO, {"fps": "30", "negative": "ugly", "image_strength": "0.5", "nag_scale": "5"})}
        self.assertEqual(set(found), {"sampler", "cfg", "negative", "fps", "image_strength", "nag_scale"})
        self.assertEqual(api["4"]["inputs"]["value"], 30.0)
        self.assertEqual(api["7"]["inputs"]["text"], "ugly")
        self.assertEqual([api[key]["inputs"]["strength"] for key in ("8", "9")], [0.5, 0.5], "both passes")
        self.assertEqual(api["10"]["inputs"]["nag_scale"], 5.0)

    def test_the_lora_setting_goes_in_an_empty_power_lora_loader(self):
        api = self.ltx()
        info = {**self.INFO, "LoraLoader": {"input": {"required": {"lora_name": [["ltx_a.safetensors", "ltx_b.safetensors"]]}}}}
        added = workflow_options._style_lora(
            api, info, {"lora": "1", "lora_name": "ltx_b.safetensors", "lora_strength": "0.7"}, [], "ltx_model.safetensors")
        self.assertEqual([option["id"] for option in added], ["lora", "lora_name", "lora_strength"])
        self.assertEqual(api["11"]["inputs"]["lora_1"], {"on": True, "lora": "ltx_b.safetensors", "strength": 0.7, "strengthTwo": None})

    def test_with_nowhere_for_a_lora_one_is_put_in_before_what_samples(self):
        # So a LoRA dropped in ComfyUI's loras folder works on any workflow, with no change to it.
        info = {**self.INFO, "LoraLoaderModelOnly": {"input": {"required": {"model": ["MODEL"], "lora_name": [["ltx_a.safetensors", "ltx_b.safetensors",
                                                                                                                  "ltx_turbo_4step.safetensors"]]}}}}
        api = {"1": {"class_type": "UNETLoader", "inputs": {"unet_name": "m"}, "_meta": {"title": "m"}},
               "2": {"class_type": "KSampler", "inputs": {"model": ["1", 0], "positive": ["3", 0]}, "_meta": {"title": "s"}}}
        added = workflow_options._style_lora(api, info, {}, [], "ltx_model.safetensors")
        self.assertEqual(added[1]["choices"], ["ltx_a.safetensors", "ltx_b.safetensors"], "speed LoRAs have switches of their own")
        self.assertEqual(api["2"]["inputs"]["model"], ["1", 0], "off, nothing changes")
        workflow_options._style_lora(api, info, {"lora": "1", "lora_name": "ltx_b.safetensors", "lora_strength": "0.6"}, [],
                                     "ltx_model.safetensors")
        self.assertEqual(api["2"]["inputs"]["model"], ["style_lora", 0])
        self.assertEqual(api["style_lora"]["inputs"], {"lora_name": "ltx_b.safetensors", "strength_model": 0.6, "model": ["1", 0]})

    def test_what_earlier_runs_chose_for_a_lora_is_the_lora_setting(self):
        options = workflow_options.lora_options("0", "DETAILV3_1.safetensors", 1, ["DETAILV3_1.safetensors"])
        self.assertEqual(workflow_options.upgraded({"lora_detailv3_1": "0.7"}, options), {"lora": "1", "lora_strength": "0.7"})
        self.assertEqual(workflow_options.upgraded({"lora_detailv3_1": "0"}, options), {"lora": "0"})
        self.assertEqual(workflow_options.upgraded({"lora_slot": "b.safetensors", "lora_slot_strength": "0.5"}, options),
                         {"lora": "1", "lora_name": "b.safetensors", "lora_strength": "0.5"})
        self.assertEqual(workflow_options.upgraded({"face_enable_lora": "1"}, [{"id": "face_enable_lora"}]), {"face_enable_lora": "1"},
                         "kept where the workflow still has it")

    H3_INFO = {**INFO,
               "H3MemoryOptimization": {"input": {"required": {"model": ["MODEL"], "mlp_memory": [["auto", "off"]], "chunk_rows": ["INT", {"default": 4096}]}}},
               "H3SparseAttention": {"input": {"required": {"model": ["MODEL"], "video_budget": ["FLOAT", {"default": 0.15}],
                                                            "denser_early_late_steps": ["BOOLEAN", {"default": True}]}}}}

    def h3(self):
        return {"1": {"class_type": "UNETLoader", "inputs": {}},
                "2": {"class_type": "MiniMaxH3ReferenceToVideo", "inputs": {}},
                "3": {"class_type": "BasicGuider", "inputs": {"model": ["1", 0]}},
                "4": {"class_type": "BasicScheduler", "inputs": {"model": ["1", 0], "steps": 4}}}

    def test_h3_optimizers_are_put_before_the_sampler(self):
        api = self.h3()
        found = {option["id"]: option for option in workflow_options._tune(api, self.H3_INFO, {})}
        self.assertEqual((found["h3_memory"]["default"], found["h3_sparse"]["default"], found["h3_budget"]["parent"]), ("0", "0", "h3_sparse"))
        self.assertEqual(len(api), 4, "off leaves the graph as it was")
        api = self.h3()
        workflow_options._tune(api, self.H3_INFO, {"h3_memory": "1", "h3_sparse": "1", "h3_budget": "0.3"})
        memory, sparse = api["h3_0_H3MemoryOptimization"], api["h3_0_H3SparseAttention"]
        self.assertEqual((memory["inputs"]["model"], memory["inputs"]["chunk_rows"], memory["inputs"]["mlp_memory"]), (["1", 0], 4096, "auto"))
        self.assertEqual((sparse["inputs"]["model"], sparse["inputs"]["video_budget"]), (["h3_0_H3MemoryOptimization", 0], 0.3))
        self.assertEqual(api["3"]["inputs"]["model"], ["h3_0_H3SparseAttention", 0])
        self.assertEqual(memory["_meta"]["title"], "H3MemoryOptimization", "later passes read every node's title")
        self.assertEqual(api["4"]["inputs"]["model"], ["1", 0], "the scheduler only reads the model")

    def test_h3_optimizers_need_h3_and_the_node(self):
        self.assertFalse(any(option["id"].startswith("h3") for option in workflow_options._tune(self.h3(), self.INFO, {})))
        self.assertFalse(any(option["id"].startswith("h3") for option in workflow_options._tune(self.ltx(), self.H3_INFO, {})))

    def test_no_lora_chosen_leaves_the_loader_empty(self):
        api = self.ltx()
        workflow_options._tune(api, self.INFO, {})
        self.assertEqual(list(api["11"]["inputs"]), ["model"])

    def test_two_samplers_that_aren_t_distilled_are_left_alone(self):
        api = self.ksampler()
        api["5"] = {"class_type": "KSampler", "inputs": {"steps": 8, "cfg": 1, "sampler_name": "euler", "scheduler": "simple"}}
        ids = [option["id"] for option in workflow_options._tune(api, self.INFO, {})]
        self.assertNotIn("sampler", ids)
        self.assertNotIn("cfg", ids)

    def test_the_negative_prompt_is_checked(self):
        found = workflow_options._tune(self.ksampler(), self.INFO, {})
        self.assertIsNone(workflow_options.check(found, {"negative": "x" * 10}))
        self.assertIn("characters", workflow_options.check(found, {"negative": "x" * (workflow_options.MOST_TEXT + 1)}))

    def test_a_turbo_switch_brings_its_steps_along(self):
        ui, info = turbo_workflow(), OBJECT_INFO
        offered = {option["id"]: option for option in workflow_options.offered(ui, info, "video")}
        self.assertEqual(offered["steps"]["follows"], {"switch": "switch_lightning_lora", "0": "20", "1": "4"})

class TurboTest(unittest.TestCase):
    """MiniMax H3's Enable Lightning LoRA: a named Boolean choosing the turbo LoRA and its steps through switches."""

    @staticmethod
    def workflow(pipeline="video"):
        ui = turbo_workflow()
        if pipeline == "image":
            # Saving its frames as images instead, for the Image side.
            ui["nodes"] = [node for node in ui["nodes"] if node["id"] not in (7, 8)] + [_ui_node(7, "SaveImage", {"filename_prefix": "x"}, {"images": 32})]
        return ui

    def options(self, pipeline="video"):
        return {option["id"]: option for option in workflow_options.offered(self.workflow(pipeline), OBJECT_INFO, pipeline)}

    def test_the_turbo_switch_and_its_steps_are_advanced_options(self):
        for pipeline in ("video", "image"):
            options = self.options(pipeline)
            turbo = options["switch_lightning_lora"]
            self.assertEqual((turbo["label"], turbo["default"], turbo["advanced"]), ("Lightning LoRA (turbo)", "0", True), pipeline)
            self.assertEqual(options["steps"]["default"], "20", "the scheduler's, through the switch as it's set")
            self.assertTrue(options["steps"]["advanced"])
            self.assertEqual(options["steps"]["follows"], {"switch": "switch_lightning_lora", "0": "20", "1": "4"})

    def test_turbo_on_runs_the_lora_with_its_own_steps(self):
        api = workflow_options.convert(turbo_workflow(), OBJECT_INFO, {"switch_lightning_lora": "1"}, "video")[0]
        self.assertNotIn("ComfySwitchNode", [node["class_type"] for node in api.values()], "settled: only the side it takes is sent")
        scheduler = next(node for node in api.values() if node["class_type"] == "BasicScheduler")
        self.assertEqual((scheduler["inputs"]["steps"], api["24"]["inputs"]["value"]), (["24", 0], 4))
        self.assertEqual(scheduler["inputs"]["model"], ["21", 0], "through the LoRA")

    def test_steps_set_go_to_the_side_the_switch_takes(self):
        api = workflow_options.convert(turbo_workflow(), OBJECT_INFO, {"switch_lightning_lora": "1", "steps": "6"}, "video")[0]
        self.assertEqual(api["24"]["inputs"]["value"], 6)
        self.assertNotIn("23", api, "the other side's steps aren't sent")
        api = workflow_options.convert(turbo_workflow(), OBJECT_INFO, {"steps": "12"}, "video")[0]
        self.assertEqual(api["23"]["inputs"]["value"], 12)
        self.assertNotIn("21", api, "nor its LoRA")

    def test_on_the_image_side_the_switch_is_settled_as_chosen(self):
        api = workflow_options.convert(self.workflow("image"), OBJECT_INFO, {"switch_lightning_lora": "1"}, "image")[0]
        self.assertNotIn("ComfySwitchNode", [node["class_type"] for node in api.values()])
        scheduler = next(node for node in api.values() if node["class_type"] == "BasicScheduler")
        self.assertEqual(scheduler["inputs"]["steps"], ["24", 0])
        self.assertEqual(scheduler["inputs"]["model"], ["21", 0], "through the LoRA")

    def turbo_picker(self):
        """turbo_workflow() whose LoRA is a turbo one, with two of them installed beside a style LoRA."""
        ui = turbo_workflow()
        next(node for node in ui["nodes"] if node["type"] == "CheckpointLoader")["widgets_values"][0] = "minimax_h3_model.safetensors"
        next(node for node in ui["nodes"] if node["id"] == 21)["widgets_values"] = ["h3_turbo_4step.safetensors", 1]
        files = [["h3_turbo_4step.safetensors", "h3_turbo_8step.safetensors", "style.safetensors"]]
        info = {**OBJECT_INFO, "CheckpointLoader": {"input": {"required": {
            "ckpt_name": [["model.safetensors", "minimax_h3_model.safetensors"]]}}},
            "LoraLoaderModelOnly": {"input": {"required": {"model": ["MODEL"], "lora_name": files, "strength_model": ["FLOAT", {}]}}}}
        return ui, info

    def test_the_turbo_lora_has_a_file_and_strength_as_the_style_lora_does(self):
        ui, info = self.turbo_picker()
        options = {option["id"]: option for option in workflow_options.offered(ui, info, "video")}
        switch, name, strength = (options[f"switch_lightning_lora{part}"] for part in ("", "_name", "_strength"))
        self.assertTrue(switch["below"] and name["speed"] and strength["speed"], "under its switch, with the turbo LoRAs")
        self.assertEqual((name["parent"], strength["parent"]), ("switch_lightning_lora",) * 2)
        self.assertEqual(name["choices"], ["h3_turbo_4step.safetensors", "h3_turbo_8step.safetensors"], "the speed LoRAs installed, not the style one")
        self.assertEqual((name["default"], strength["default"]), ("h3_turbo_4step.safetensors", "1"), "the workflow's own to start from")
        self.assertNotIn("h3_turbo_4step.safetensors", options["lora_name"]["choices"] if "lora_name" in options else [], "the style list has no speed LoRA")

    def test_the_turbo_lora_chosen_is_the_one_that_runs(self):
        ui, info = self.turbo_picker()
        chosen = {"switch_lightning_lora": "1", "switch_lightning_lora_name": "h3_turbo_8step.safetensors", "switch_lightning_lora_strength": "0.6"}
        api = workflow_options.convert(ui, info, chosen, "video")[0]
        self.assertEqual((api["21"]["inputs"]["lora_name"], api["21"]["inputs"]["strength_model"]), ("h3_turbo_8step.safetensors", 0.6))
        api = workflow_options.convert(ui, info, {"switch_lightning_lora": "1"}, "video")[0]
        self.assertEqual((api["21"]["inputs"]["lora_name"], api["21"]["inputs"]["strength_model"]), ("h3_turbo_4step.safetensors", 1), "as saved when not chosen")
        self.assertIsNone(workflow_options.check(workflow_options.offered(ui, info, "video"), chosen))
        self.assertIn("is one of", workflow_options.check(workflow_options.offered(ui, info, "video"), {"switch_lightning_lora_name": "x.safetensors"}))

    def test_an_unnamed_or_unused_boolean_is_no_option(self):
        ui = turbo_workflow()
        ui["nodes"].append(_ui_node(40, "PrimitiveBoolean", {"value": True}, title="Boolean (Spare)"))
        next(node for node in ui["nodes"] if node["id"] == 22)["title"] = None
        options = workflow_options.offered(ui, OBJECT_INFO, "video")
        self.assertEqual([option["id"] for option in options if option["kind"] == "switch" and option["id"] != "lora"], [])


class ShorthandTest(unittest.TestCase):
    def test_a_workflow_by_its_name_without_its_side(self):
        from core.saved_workflows import shorthand
        self.assertEqual(shorthand("logs/workflows/image_krea2_T2I_turbo.json", "image"), "krea2_T2I_turbo")
        self.assertEqual(shorthand("video_wan22.json", "ltx"), "wan22")
        self.assertEqual(shorthand("minimax_h3_shorts.json", "comfyui"), "minimax_h3")
        self.assertEqual(shorthand("shorts_ltx_shorts", "comfyui"), "ltx")
        self.assertEqual(shorthand("Fibo2 turbo edit.json", "image"), "Fibo2_turbo_edit")
        self.assertEqual(shorthand(None, "ltx"), "ltx", "the built-in one")

    def test_a_second_with_the_same_name_keeps_the_first(self):
        from core.saved_workflows import title_words, unique_name
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(unique_name(folder, "A_Harbour_ltx", ".mp4"), "A_Harbour_ltx")
            open(os.path.join(folder, "A_Harbour_ltx.mp4"), "w").close()
            self.assertEqual(unique_name(folder, "A_Harbour_ltx", ".mp4"), "A_Harbour_ltx_2")
            os.makedirs(os.path.join(folder, "Looks_krea2"))
            self.assertEqual(unique_name(folder, "Looks_krea2"), "Looks_krea2_2")
        self.assertEqual(title_words("A harbour: at dawn!", "film"), "A_harbour_at_dawn")
        self.assertEqual(title_words("", "film"), "film")


class LorasTest(unittest.TestCase):
    def test_corrupt_workflow_cache_keeps_output_metadata_readable(self):
        api = to_api(saved_workflow(), OBJECT_INFO)
        for broken in (".map.json", ".ui.json", ".info.json"):
            with self.subTest(broken=broken), tempfile.TemporaryDirectory() as folder:
                stem = os.path.join(folder, "film")
                for suffix, value in ((".json", api), (".map.json", {}),
                                      (".ui.json", saved_workflow()), (".info.json", OBJECT_INFO)):
                    with open(stem + suffix, "w", encoding="utf-8") as target:
                        target.write("" if suffix == broken else json.dumps(value))
                with self.assertRaisesRegex(RuntimeError, "listed again"):
                    workflow_options.remake(stem + ".json", {})
                with self.assertLogs("core.workflow_options", level="WARNING") as logs:
                    self.assertEqual(workflow_options._made_with(stem + ".json"), api)
                self.assertIn("reading the saved workflow instead", logs.output[0])
                self.assertEqual(workflow_options.loras_used(stem + ".json"),
                                 workflow_options.loras_in(api))

    def test_metadata_retries_after_corrupt_map_is_repaired(self):
        with tempfile.TemporaryDirectory() as folder:
            stem = os.path.join(folder, "film")
            for suffix, value in ((".json", {}), (".map.json", None),
                                  (".ui.json", saved_workflow()), (".info.json", OBJECT_INFO)):
                with open(stem + suffix, "w", encoding="utf-8") as target:
                    target.write("" if value is None else json.dumps(value))
            with self.assertLogs("core.workflow_options", level="WARNING"):
                self.assertEqual(workflow_options._made_with(stem + ".json"), {})
            with open(stem + ".map.json", "w", encoding="utf-8") as target:
                json.dump({}, target)
            self.assertEqual(workflow_options._made_with(stem + ".json"),
                             workflow_options.remake(stem + ".json", {})[0])
            self.assertTrue(workflow_options._made_with(stem + ".json"))

    def test_what_a_workflow_ran_with_is_kept_on_disk_for_the_next_start(self):
        # Remaking every saved set's workflow as the panel started kept Output empty about 20 s: what each one ran with
        # is read back from disk instead, until the workflow changes.
        api = {"1": {"class_type": "LoraLoader", "inputs": {"lora_name": "a.safetensors", "strength_model": 0.5, "model": ["3", 0]}},
               "2": {"class_type": "SaveImage", "inputs": {"images": ["1", 0]}},
               "3": {"class_type": "UNETLoader", "inputs": {"unet_name": "m.safetensors"}}}
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "image_x.json")
            with open(path, "w", encoding="utf-8") as target:
                json.dump(api, target)
            fresh = lambda: {"facts": None, "used": set(), "changed": False}
            with mock.patch.object(workflow_options, "MADE_FACTS_PATH", os.path.join(folder, "cache", "made_with.json")),                     mock.patch.object(workflow_options, "_made_facts", fresh()),                     mock.patch.object(workflow_options, "_made_with", return_value=api) as remade:
                self.assertEqual(workflow_options.loras_used(path, {}, "image"), workflow_options.loras_in(api))
                self.assertTrue(workflow_options.loras_in(api))
                self.assertEqual(workflow_options.cfg_used(path, {}, "image"), workflow_options.cfg_in(api))
                self.assertEqual(remade.call_count, 1, "worked out once, for all it says")
                workflow_options.save_made_facts()
                # The panel started again: nothing in memory, read from disk.
                workflow_options._made_facts.update(fresh())
                self.assertEqual(workflow_options.loras_used(path, {}, "image"), workflow_options.loras_in(api))
                self.assertEqual(remade.call_count, 1, "not remade after a restart")
                self.assertEqual(workflow_options.loras_used(path, {"other": "1"}, "image"), workflow_options.loras_in(api))
                self.assertEqual(remade.call_count, 2, "other options: worked out for those")
                with open(path, "w", encoding="utf-8") as target:
                    json.dump({**api, "4": {"class_type": "Note", "inputs": {}}}, target)
                workflow_options.loras_used(path, {}, "image")
                self.assertEqual(remade.call_count, 3, "the workflow changed: worked out anew")

    def test_corrupt_saved_workflow_metadata_is_logged_and_unavailable(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "film.json")
            with open(path, "w", encoding="utf-8") as target:
                target.write("")
            with self.assertLogs("core.workflow_options", level="WARNING") as logs:
                self.assertEqual(workflow_options._made_with(path), {})
            self.assertTrue(any("Could not read saved workflow metadata" in line for line in logs.output))

    def test_only_the_loras_an_output_reads_from(self):
        api = {
            "1": {"class_type": "UNETLoader", "inputs": {"unet_name": "m.safetensors"}},
            "2": {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["1", 0], "lora_name": "styles\Film.safetensors", "strength_model": 0.8}},
            "3": {"class_type": "Power Lora Loader (rgthree)", "inputs": {"model": ["2", 0],
                  "lora_1": {"on": True, "lora": "DETAILV3_1.safetensors", "strength": 1},
                  "lora_2": {"on": False, "lora": "Off.safetensors", "strength": 1}}},
            "4": {"class_type": "KSampler", "inputs": {"model": ["3", 0]}},
            "5": {"class_type": "PreviewImage", "inputs": {"images": ["4", 0]}},
            # Switched out of the way: still in the workflow, but nothing reads it.
            "9": {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["1", 0], "lora_name": "Unused.safetensors", "strength_model": 1}},
        }
        self.assertEqual(workflow_options.loras_in(api), ["Film (0.8)", "DETAILV3 (1)"], "its strength said, 1 too; without a download's _1")
        self.assertEqual(workflow_options.loras_used(None), [])


class InstalledAsTest(unittest.TestCase):
    def test_another_precision_of_the_same_model(self):
        installed = ["krea2_turbo_fp8_scaled.safetensors", "krea2_turbo_int8_convrot.safetensors"]
        self.assertEqual(_installed_as("krea2_turbo_fp8.safetensors", installed), "krea2_turbo_fp8_scaled.safetensors")
        self.assertEqual(_installed_as("krea2_turbo.safetensors", ["krea2_turbo_fp8_scaled.safetensors"]), "krea2_turbo_fp8_scaled.safetensors")

    def test_another_folder(self):
        self.assertEqual(_installed_as("Krea2\\DETAILV3_1.safetensors", ["DETAILV3_1.safetensors"]), "DETAILV3_1.safetensors")

    def test_never_a_guess(self):
        self.assertIsNone(_installed_as("krea2_turbo.safetensors", installed := ["krea2_turbo_fp8_scaled.safetensors", "krea2_turbo_bf16.safetensors"]),
                          "two would fit: which is meant can't be told")
        self.assertIsNone(_installed_as("krea2.safetensors", ["krea2_turbo_fp8.safetensors"]), "turbo is another model, not a format")
        self.assertIsNone(_installed_as("model.gguf", ["model.safetensors"]))

    def test_a_workflow_runs_on_the_one_installed(self):
        ui = saved_workflow()
        next(node for node in ui["nodes"] if node["id"] == 1)["widgets_values"] = ["model_fp16.safetensors"]
        info = {**OBJECT_INFO, "CheckpointLoader": {"display_name": "x", "input": {"required": {"ckpt_name": [["model_fp16_scaled.safetensors"]]}}}}
        self.assertEqual(to_api(ui, info)["1"]["inputs"]["ckpt_name"], "model_fp16_scaled.safetensors")


class PromptWriterTest(unittest.TestCase):
    def test_a_templates_refine_switch_is_its_prompt_enhancer(self):
        options = {option["id"]: option for option in workflow_options.offered(text_to_image_workflow(), OBJECT_INFO)}
        self.assertEqual((options["prompt_enhancer"]["role"], options["prompt_enhancer"]["default"]), ("llm", "0"))
        off = workflow_options.convert(text_to_image_workflow(), OBJECT_INFO)[0]
        on = workflow_options.convert(text_to_image_workflow(), OBJECT_INFO, {"prompt_enhancer": "1"})[0]
        self.assertNotIn("TextGenerate", [node["class_type"] for node in off.values()], "off unless chosen")
        self.assertIn("TextGenerate", [node["class_type"] for node in on.values()])

    def test_prompt_groups_are_prompt_writers_on_the_image_side_only(self):
        ui = switchable_workflow()
        ui["groups"].append({"title": "Image to prompt", "color": "#3f789e", "bounding": [850, 200, 200, 150]})
        ui["nodes"].append({**_ui_node(30, "LoadImage", {"image": "a.png"}, values=["a.png", "image"], mode=4), "pos": [900, 250]})
        ui["nodes"].append({**_ui_node(31, "Fast Groups Bypasser (rgthree)"), "pos": [0, 1150], "properties": {"matchTitle": "Image to prompt"}})
        image = {option["id"]: option for option in workflow_options.describe(ui, OBJECT_INFO, "image")}
        self.assertEqual({key for key, option in image.items() if option.get("role")}, {"prompt_enhancer", "image_to_prompt"})
        self.assertEqual(image["image_to_prompt"]["label"], "Image to prompt")
        video = workflow_options.describe(ui, OBJECT_INFO, "video")
        self.assertFalse([option for option in video if option.get("role")], "the LLM always writes a film's prompts")
        turned_on = workflow_options._before(ui, list(image.values()), {"image_to_prompt": "1"})
        self.assertEqual(next(node for node in turned_on["nodes"] if node["id"] == 30)["mode"], 0)
        turned_off = workflow_options._before(ui, list(image.values()), {})
        self.assertEqual(next(node for node in turned_off["nodes"] if node["id"] == 16)["mode"], 4, "an enhancer stays off unless chosen")

    def test_each_image_gets_its_own_prompt_from_the_enhancer(self):
        workflow = {"1": {"class_type": "TextGenerate", "inputs": {"sampling_mode.seed": 0, "seed": 1}},
                    "2": {"class_type": "KSampler", "inputs": {"noise_seed": 5, "denoise": True}}}
        seeds.apply(workflow, 42)
        self.assertEqual((workflow["1"]["inputs"]["sampling_mode.seed"], workflow["1"]["inputs"]["seed"], workflow["2"]["inputs"]["noise_seed"]), (42, 42, 42))
        self.assertIs(workflow["2"]["inputs"]["denoise"], True)


class PrepareTest(unittest.TestCase):
    def test_a_reference_limit_is_written_into_the_map(self):
        """MiniMax H3's limit is a number among the map's inputs, which once made listing it fail."""
        import json
        import tempfile
        from unittest import mock
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(saved_workflows.REFERENCE_FILE_LIMITS, {"ReferenceToVideo": 12}):
            path, found, _ = _prepare("r2v.json", reference_workflow(), OBJECT_INFO, folder, "video")
            with open(path[:-len(".json")] + ".map.json", encoding="utf-8") as f:
                written = json.load(f)
        self.assertEqual((written["_most_references"], written["_pipeline"]), (12, "video"))
        self.assertEqual(found["max_images"], 20)


class FieldsTest(unittest.TestCase):
    def fields(self, ui=None):
        return find_fields(to_api(ui or saved_workflow(), OBJECT_INFO), OBJECT_INFO)

    def test_finds_the_inputs_from_the_graph(self):
        self.assertEqual(self.fields(), {
            "prompt": ["2", "text"], "image": ["4", "image"], "image_link": ["5", "start_image"], "frames": ["5", "length"], "fps": ["11", "frame_rate"],
            "width": ["5", "width"], "height": ["5", "height"]})

    def test_the_negative_prompt_is_never_taken_for_the_prompt(self):
        api = to_api(saved_workflow(), OBJECT_INFO)
        # A node between the sampler and the text that takes both, as LTX's conditioning does.
        api["60"] = {"class_type": "Conditioning", "_meta": {"title": "Conditioning"},
                     "inputs": {"negative": ["3", 0], "positive": ["2", 0]}}
        api["6"]["inputs"]["positive"] = ["60", 0]
        self.assertEqual(find_fields(api, OBJECT_INFO)["prompt"], ["2", "text"])
        del api["60"], api["6"]["inputs"]["positive"]
        with self.assertRaisesRegex(Unusable, "prompt"):
            find_fields(api, OBJECT_INFO)

    def test_titled_nodes_win_over_the_latents_inputs(self):
        api = to_api(saved_workflow(), OBJECT_INFO)
        for node_id, title in (("40", "LENGTH (in seconds)"), ("41", "WIDTH"), ("42", "HEIGHT")):
            api[node_id] = {"class_type": "INTConstant", "inputs": {"value": 8}, "_meta": {"title": title}}
        fields = find_fields(api, OBJECT_INFO)
        self.assertEqual((fields["seconds"], fields["width"], fields["height"]),
                         (["40", "value"], ["41", "value"], ["42", "value"]))
        self.assertNotIn("frames", fields)

    def test_each_kind_of_workflow_takes_what_it_can(self):
        ti2v = self.fields()
        self.assertEqual(takes(ti2v), {"min_images": 0, "max_images": 1}, "its image can be unplugged")

        t2v = self.fields(text_only_workflow())
        self.assertEqual(takes(t2v), {"min_images": 0, "max_images": 0})

        i2v = dict(ti2v)
        del i2v["image_link"]
        self.assertEqual(takes(i2v), {"min_images": 1, "max_images": 1}, "it can't run without one")

        both = {**i2v, "text_to_video": ["9", "value"]}
        self.assertEqual(takes(both), {"min_images": 0, "max_images": 1}, "its switch makes it text to video")

    def test_a_reference_workflow(self):
        fields = self.fields(reference_workflow())
        self.assertEqual(takes(fields), {"min_images": 0, "max_images": 2})
        self.assertEqual((fields["image"], fields["image_2"]), (["2", "image"], ["1", "image"]),
                         "in the order the node numbers them, not the order they were added")
        self.assertEqual(fields["image_link"], ["6", "ref_images.ref_image_0"])
        self.assertEqual(fields["prompt"], ["3", "value"], "no sampler's positive input to follow here")
        self.assertEqual(fields["seconds"], ["4", "value"], "titled duration, and a decimal")
        self.assertEqual((fields["width"], fields["height"]), (["6", "width"], ["6", "height"]), "replaces what fed them")

    def test_a_reference_node_that_grows_gets_twenty(self):
        api = to_api(reference_workflow(), OBJECT_INFO)
        _grow_references(api, OBJECT_INFO)
        fields = find_fields(api, OBJECT_INFO)
        self.assertEqual(takes(fields), {"min_images": 0, "max_images": 20}, "two wired, eighteen added")
        self.assertEqual([fields[f"image_{n}_link"][1] for n in range(3, 21)],
                         [f"ref_images.ref_image_{n}" for n in range(2, 20)], "numbered on from the last one, 10 after 9")
        info = {**OBJECT_INFO, "ReferenceToVideo": {**OBJECT_INFO["ReferenceToVideo"], "input": {
            **OBJECT_INFO["ReferenceToVideo"]["input"], "optional": {"ref_images": ["COMFY_AUTOGROW_V3", {"template": {"max": 3}}]}}}}
        api = to_api(reference_workflow(), info)
        _grow_references(api, info)
        self.assertEqual(takes(find_fields(api, info))["max_images"], 3, "never past the node's own limit")
        api = to_api(saved_workflow(), OBJECT_INFO)
        before = dict(api)
        _grow_references(api, OBJECT_INFO)
        self.assertEqual(api, before, "a workflow without one is left alone")

    def test_minimax_h3_takes_nine_images_and_three_videos_or_audio_clips(self):
        api = to_api(h3_workflow(), OBJECT_INFO)
        _grow_references(api, OBJECT_INFO)
        fields = find_fields(api, OBJECT_INFO)
        self.assertEqual(takes(fields), {"min_images": 0, "max_images": 9, "max_videos": 3, "max_audios": 3, "max_references": 12})
        h3 = api["6"]["inputs"]
        for number in range(3):
            loader, _ = h3[f"ref_audios.ref_audio_{number}"]
            self.assertEqual(api[loader]["class_type"], "LoadAudio")
            split, _ = h3[f"ref_videos.ref_video_{number}"]
            self.assertEqual(h3[f"ref_video_audios.ref_video_audio_{number}"], [split, 1], "a video's own sound goes with it")
            self.assertEqual(api[api[split]["inputs"]["video"][0]]["class_type"], "LoadVideo")
        self.assertEqual(fields["ref_video_2_link"], ["6", "ref_videos.ref_video_1"])
        self.assertEqual(fields["ref_video_3_sound"], ["6", "ref_video_audios.ref_video_audio_2"])
        self.assertEqual(fields["ref_audio"][1], "audio")
        self.assertNotIn("audio", fields, "reference audio isn't the film's soundtrack")

    def test_reference_videos_wired_in_comfyui_are_kept(self):
        api = to_api(h3_workflow(), OBJECT_INFO)
        api["90"] = {"class_type": "LoadVideo", "inputs": {"file": "mine.mp4"}, "_meta": {"title": "Load Video"}}
        api["91"] = {"class_type": "GetVideoComponents", "inputs": {"video": ["90", 0]}, "_meta": {"title": "Split"}}
        api["6"]["inputs"]["ref_videos.ref_video_0"] = ["91", 0]
        _grow_references(api, OBJECT_INFO)
        fields = find_fields(api, OBJECT_INFO)
        self.assertEqual(fields["ref_video"], ["90", "file"])
        self.assertEqual(takes(fields)["max_videos"], 1, "nothing added beside the one wired")

    def test_frames_stay_on_the_models_grid(self):
        self.assertEqual(frames_for(5, 24), 121)
        self.assertEqual(frames_for(8, 24), 193)
        self.assertEqual(frames_for(1, 16) % 4, 1)


class QwenImage21TemplateTest(unittest.TestCase):
    """How ComfyUI's Qwen-Image 2.1 templates are saved: by a newer editor, which lists fewer widgets than it saves."""

    ENCODER = {"display_name": "Text Encode Qwen Image 2.1", "input_order": {"required": ["clip", "prompt", "negative_prompt", "resolution", "images"]},
               "input": {"required": {"clip": ["CLIP"], "prompt": ["STRING", {}], "negative_prompt": ["STRING", {}],
                                      "resolution": ["INT", {"default": 1024}], "images": ["COMFY_AUTOGROW_V3", {}]}}}
    GENERATE = {"display_name": "Generate Text", "input_order": {"required": ["clip", "prompt", "max_length", "sampling_mode"],
                                                                 "optional": ["thinking", "mtp", "system_prompt"]},
                "input": {"required": {"clip": ["CLIP"], "prompt": ["STRING", {}], "max_length": ["INT", {}],
                                       "sampling_mode": ["COMFY_DYNAMICCOMBO_V3", {"options": [
                                           {"key": "on", "inputs": {"required": {"temperature": ["FLOAT", {}], "seed": ["INT", {}]},
                                                                    "optional": {"presence_penalty": ["FLOAT", {}]}}},
                                           {"key": "off", "inputs": {"required": {}}}]}]},
                          "optional": {"thinking": ["BOOLEAN", {}], "mtp": ["COMBO", {"options": ["auto", "off"]}],
                                       "system_prompt": ["STRING", {"forceInput": True}]}}}

    def test_a_widget_it_didnt_list_still_gets_its_value(self):
        node = _ui_node(1, "TextEncodeQwenImage21", {"prompt": "", "negative_prompt": ""}, values=["a cat", "", 1024])
        self.assertEqual(saved_workflows._widgets_of(node, self.ENCODER), {"prompt": "a cat", "negative_prompt": "", "resolution": 1024})

    def test_a_dropdowns_own_widgets_follow_its_choice(self):
        node = _ui_node(1, "TextGenerate", {"prompt": "", "max_length": 0, "sampling_mode.seed": 0},
                        values=["", 4096, "on", 1.0, 7, 1.5, True, "auto"])
        self.assertEqual(saved_workflows._widgets_of(node, self.GENERATE),
                         {"prompt": "", "max_length": 4096, "sampling_mode": "on", "sampling_mode.temperature": 1.0, "sampling_mode.seed": 7,
                          "sampling_mode.presence_penalty": 1.5, "thinking": True, "mtp": "auto"})
        off = _ui_node(1, "TextGenerate", {"prompt": ""}, values=["", 512, "off", False, "auto"])
        self.assertEqual(saved_workflows._widgets_of(off, self.GENERATE),
                         {"prompt": "", "max_length": 512, "sampling_mode": "off", "thinking": False, "mtp": "auto"})

    def test_a_face_saved_with_a_value_for_every_input_reads_in_the_subgraphs_order(self):
        subgraph = {"inputs": [{"name": "prompt", "type": "STRING"}, {"name": "switch", "type": "BOOLEAN"}, {"name": "width", "type": "INT"},
                               {"name": "scheduler", "type": "COMBO"}, {"name": "images.image_1", "type": "IMAGE"}]}
        face = _ui_node(9, "sg", {"prompt": "", "scheduler": ""}, values=["a cat", False, 1024, "euler"])
        self.assertEqual(saved_workflows._face_widgets(face, subgraph), {"prompt": "a cat", "switch": False, "width": 1024, "scheduler": "euler"})
        listed = _ui_node(9, "sg", {"prompt": "", "scheduler": ""}, values=["a cat", "euler"])
        self.assertEqual(saved_workflows._face_widgets(listed, subgraph), {"prompt": "a cat", "scheduler": "euler"}, "as before, when they match")

    def test_a_text_preview_on_the_way_to_the_model_is_stepped_over(self):
        api = {"1": {"class_type": "PreviewAny", "inputs": {"source": "a cat"}, "_meta": {"title": "Preview Any"}},
               "2": {"class_type": "TextEncodeQwenImage21", "inputs": {"prompt": ["1", 0]}, "_meta": {"title": "Encode"}}}
        saved_workflows._skip_text_previews(api)
        self.assertEqual(api, {"2": {"class_type": "TextEncodeQwenImage21", "inputs": {"prompt": "a cat"}, "_meta": {"title": "Encode"}}})

    def test_which_qwen_image_21_it_is_follows_whether_it_is_given_an_image(self):
        made = {"1": {"class_type": "TextEncodeQwenImage21", "inputs": {"prompt": "x", "resolution": 1024}}}
        edited = {"1": {"class_type": "TextEncodeQwenImage21", "inputs": {"prompt": "x", "images.image_1": ["2", 0]}}}
        self.assertEqual(image_model(made), "qwen_image_21")
        self.assertEqual(image_model(edited), "qwen_image_21_edit")

    def test_which_minimax_h3_image_it_is_follows_whether_it_is_given_an_image(self):
        made = {"1": {"class_type": "MiniMaxH3ImageConditioning", "inputs": {"prompt": "x", "width": 1024, "height": 1024}}}
        edited = {"1": {"class_type": "MiniMaxH3ImageConditioning", "inputs": {"prompt": "x", "images.image_1": ["2", 0]}}}
        self.assertEqual(image_model(made), "minimax_h3_image")
        self.assertEqual(image_model(edited), "minimax_h3_image_edit")

    def test_the_prompt_is_what_goes_into_a_prompt_writers_instructions_not_the_instructions(self):
        # MiniMax H3 Image's prompt enhancer: its instructions (task_prompt) have the prompt (user_prompt) put into them.
        api = {"39": {"class_type": "PrimitiveStringMultiline", "inputs": {"value": "Rewrite {input text}"}, "_meta": {"title": "Text (task_prompt)"}},
               "43": {"class_type": "PrimitiveStringMultiline", "inputs": {"value": "a fox"}, "_meta": {"title": "Text (user_prompt)"}},
               "40": {"class_type": "StringReplace", "inputs": {"string": ["39", 0], "find": "{input text}", "replace": ["43", 0]}, "_meta": {"title": "Replace Text"}},
               "34": {"class_type": "TextGenerateV2", "inputs": {"prompt": ["40", 0]}, "_meta": {"title": "Generate Text"}},
               "32": {"class_type": "MiniMaxH3ImageConditioning", "inputs": {"prompt": ["34", 0]}, "_meta": {"title": "Conditioning"}},
               "38": {"class_type": "KSampler", "inputs": {"positive": ["32", 0]}, "_meta": {"title": "KSampler"}}}
        self.assertEqual(saved_workflows._prompt_input(api), ["43", "value"])

    def test_an_enhancer_not_chosen_is_not_watched(self):
        # Krea-2's runs behind a switch worked out as it runs: watched, it ran for nothing and its text was kept as the
        # image's detailed prompt, though the image was made from the prompt as written.
        from pipelines.image.comfy import ImageClient
        client = object.__new__(ImageClient)
        client.options = [{"id": "prompt_enhancer", "role": "llm"}]
        client.chosen = {}
        self.assertTrue(client.enhancer_unchosen())
        client.chosen = {"prompt_enhancer": "1"}
        self.assertFalse(client.enhancer_unchosen())
        client.options = []
        client.chosen = {}
        self.assertFalse(client.enhancer_unchosen(), "one with no enhancer to choose keeps showing what its own wrote")

    def test_pe_is_said_as_prompt_enhancer(self):
        self.assertEqual(workflow_options._words("enable_pe"), "Enable prompt enhancer")
        self.assertEqual(workflow_options._words("pe_model"), "Prompt enhancer model")
        self.assertEqual(workflow_options._primitive_label("PE?"), "Prompt enhancer")
        self.assertEqual(workflow_options._words("enable_lora"), "Enable LoRA")



class LoraFamilyTest(unittest.TestCase):
    """LoRAs are offered by family keywords; Qwen generations keep their tensor-level compatibility guard."""

    def make(self, folder, name, keys):
        import json
        import struct
        header = json.dumps({key: {"dtype": "F16", "shape": [1], "data_offsets": [0, 2]} for key in keys}).encode()
        with open(os.path.join(folder, "models", "loras", name), "wb") as f:
            f.write(struct.pack("<Q", len(header)) + header + bytes(2))

    def test_native_lora_alias_uses_the_installed_file_once(self):
        installed = "Krea2_DETAILV3_1.safetensors"
        options = workflow_options.lora_options("1", "DETAILV3_1.safetensors", 0.7, [installed])
        name = options[1]
        self.assertEqual(name["choices"], [installed])
        self.assertEqual(name["default"], installed)
        self.assertEqual(workflow_options.upgraded({"lora_name": "DETAILV3_1.safetensors"}, options)["lora_name"], installed)
        info = {kind: {"input": {"required": {"lora_name": [[installed]]}}}
                for kind in ("LoraLoader", "LoraLoaderModelOnly")}
        self.assertEqual(workflow_options._installed_lora(info, "DETAILV3_1.safetensors"), installed)
        self.assertEqual(workflow_options.upgraded({"lora_detailv3_1": "0.7"}, options), {"lora": "1", "lora_strength": "0.7"})
        ui = switchable_workflow()
        next(node for node in ui["nodes"] if node["type"] == "CheckpointLoader")["widgets_values"][0] = "krea_model.safetensors"
        info = {**OBJECT_INFO, **info, "CheckpointLoader": {"input": {"required": {"ckpt_name": [["krea_model.safetensors"]]}}}}
        api, _, _, offered = workflow_options.convert(ui, info, {"lora": "1", "lora_name": "DETAILV3_1.safetensors"})
        self.assertEqual(next(option for option in offered if option["id"] == "lora_name")["choices"], [installed])
        self.assertEqual(next(node for node in api.values() if node["class_type"] == "Power Lora Loader (rgthree)")["inputs"]["lora_1"]["lora"], installed)

    def test_a_saved_lora_comfyui_lacks_is_not_offered(self):
        installed = "Krea2_DETAILV3_1_v2.safetensors"
        options = workflow_options.lora_options("0", "Krea2\\DETAILV3_1.safetensors", 1, [installed])
        self.assertEqual((options[1]["choices"], options[1]["default"]), ([installed], installed),
                         "the workflow's own file isn't installed, so only the one that is can be picked")


    def test_lora_aliases_do_not_guess_between_files_or_cross_families(self):
        files = ["krea_style.safetensors", "moss_style.safetensors"]
        self.assertEqual(workflow_options._matching_lora(files, "style.safetensors"), "style.safetensors")
        self.assertEqual(workflow_options._matching_lora(files, "qwen_style.safetensors"), "qwen_style.safetensors")
        self.assertEqual(workflow_options._matching_lora(files, files[1]), files[1])

    def test_additional_loras_append_without_replacing_native_rows(self):
        ui = switchable_workflow()
        loader = next(node for node in ui["nodes"] if node["type"] == "Power Lora Loader (rgthree)")
        loader["widgets_values"].insert(-2, {"on": True, "lora": "DETAILV3_1.safetensors", "strength": 0.5})
        chosen = {"additional_loras": json.dumps([{"on": True, "name": "DETAILV3_1.safetensors", "strength": "0.8"}])}
        api, _, _, options = workflow_options.convert(ui, OBJECT_INFO, chosen)
        inputs = next(node for node in api.values() if node["class_type"] == "Power Lora Loader (rgthree)")["inputs"]
        self.assertFalse(inputs["lora_1"]["on"])
        self.assertEqual(inputs["lora_2"]["strength"], 0.5)
        self.assertEqual(inputs["lora_3"]["strength"], 0.8)
        self.assertIsNone(workflow_options.check(options, chosen))
        for strength in ("NaN", "2.1"):
            invalid = {"additional_loras": json.dumps([{"on": True, "name": "DETAILV3_1.safetensors", "strength": strength}])}
            self.assertIn("strength", workflow_options.check(options, invalid))

    def test_a_workflow_comparison_takes_each_usable_workflow_of_its_kind(self):
        from core import workflow_tests
        entry = lambda name, low, high, **more: {"pipeline": "image", "name": name, "label": name, "path": f"/w/{name}.json",
                                                 "takes": {"min_images": low, "max_images": high}, **more}
        entries = [entry("a_t2i", 0, 0), entry("b_t2i", 0, 0, problem="missing node"), entry("c_edit", 1, 1),
                   entry("d_edit", 1, 3), entry("e_fibo", 0, 1), {**entry("v", 0, 0), "pipeline": "video"}]
        self.assertEqual(workflow_tests.requested({"workflow_test_t2i": "on"}), "t2i")
        self.assertEqual(workflow_tests.requested({"workflow_test_edit": "on"}), "edit")
        self.assertIsNone(workflow_tests.requested({"workflow_test_t2i": "0"}))
        self.assertEqual([test["label"] for test in workflow_tests.variations("t2i", entries)], ["a_t2i"],
                         "made for text alone, and able to run")
        self.assertEqual([test["label"] for test in workflow_tests.variations("edit", entries, 1)], ["c_edit", "d_edit", "e_fibo"],
                         "one that may take an image (Fibo 2.0) edits it too")
        self.assertEqual([test["label"] for test in workflow_tests.variations("edit", entries, 2)], ["d_edit"], "as many images as given")
        for kind, images in (("edit", 0), ("t2i", 1)):
            with self.assertRaises(ValueError):
                workflow_tests.variations(kind, entries, images)
        tests = workflow_tests.variations("edit", entries, 1)
        self.assertEqual(workflow_tests.in_env({workflow_tests.ENV: json.dumps(tests)}), tests)
        with self.assertRaises(ValueError):
            workflow_tests.in_env({workflow_tests.ENV: json.dumps([{"kind": "other"}])})
        shots = workflow_tests.shots({"prompt": "p"}, tests, 3)
        self.assertEqual([(shot["title"], shot["seed"], workflow_tests.shot_workflow(shot)) for shot in shots],
                         [("c_edit", 3, "c_edit"), ("d_edit", 3, "d_edit"), ("e_fibo", 3, "e_fibo")])
        self.assertEqual((workflow_tests.kind_of(shots), workflow_tests.pill(shots)), ("edit", "All edit workflows"))
        self.assertIsNone(workflow_tests.pill([{"prompt": "p"}]))

    def test_a_workflow_comparison_runs_the_lora_comparison_on_each_workflow_with_its_own_loras(self):
        from core import workflow_tests
        krea = workflow_options.lora_options("0", "krea_a.safetensors", 0.7, ["krea_a.safetensors", "krea_b.safetensors"])
        moss = workflow_options.lora_options("0", "moss_a.safetensors", 1, ["moss_a.safetensors"])
        entry = lambda name, options: {"pipeline": "image", "name": name, "label": name, "path": f"/w/image_{name}.json",
                                       "takes": {"min_images": 0, "max_images": 0, "options": options}}
        entries = [entry("Krea2", krea), entry("Moss", moss), entry("Plain", [])]
        # The form's own LoRA and strength are the form workflow's: each workflow starts from its own.
        form = {"lora_style_test": "on", "lora_strength_test": "on", "lora_test_step": "1",
                "opt_lora_name": "other.safetensors", "opt_lora_strength": "0.3"}
        tests = workflow_tests.variations("t2i", entries, 0, form)
        said = lambda test: (test["label"], (test.get("lora_test") or {}).get("lora_name"), (test.get("lora_test") or {}).get("lora_strength"))
        self.assertEqual([said(test) for test in tests],
                         [("Krea2", "krea_a.safetensors", "1"), ("Krea2", "krea_a.safetensors", "2"),
                          ("Krea2", "krea_b.safetensors", "1"), ("Krea2", "krea_b.safetensors", "2"),
                          ("Moss", "moss_a.safetensors", "1"), ("Moss", "moss_a.safetensors", "2"),
                          ("Plain", None, None)], "a workflow with no style LoRA runs once, at its defaults")
        self.assertEqual(workflow_tests.in_env({workflow_tests.ENV: json.dumps(tests)}), tests)
        shots = workflow_tests.shots({"prompt": "p"}, tests, 3)
        self.assertEqual(shots[0]["title"], "Krea2 · a · 1", "its workflow, LoRA and strength")
        self.assertEqual((shots[0]["lora_test"]["lora_name"], "lora_test" in shots[-1]), ("krea_a.safetensors", False))
        self.assertEqual(shots[0]["workflow_test"], {"kind": "t2i", "workflow": "/w/image_Krea2.json", "label": "Krea2"})
        self.assertEqual(len(workflow_tests.variations("t2i", entries, 0, {})), 3, "no LoRA comparison: each once")

    def test_lora_comparison_matrix_uses_legal_increments(self):
        from core import lora_tests
        options = workflow_options.lora_options("0", "krea_a.safetensors", 0.7,
                                                ["krea_a.safetensors", "krea_b.safetensors"])
        form = {"lora_strength_test": "1", "lora_style_test": "1", "lora_test_step": "0.5"}
        values = lora_tests.variations(form, options)
        self.assertEqual([(value["lora_name"], value["lora_strength"]) for value in values],
                         [(name, strength) for name in ["krea_a.safetensors", "krea_b.safetensors"] for strength in ["0.5", "1.0", "1.5", "2.0"]])
        shots = lora_tests.shots({"prompt": "unchanged"}, values, 0)
        self.assertEqual({shot["prompt"] for shot in shots}, {"unchanged"})
        self.assertEqual({shot["seed"] for shot in shots}, {0})
        self.assertEqual(lora_tests.variations({"lora_style_test": "1", "opt_lora_strength": "0.7"}, options)[0]["lora_strength"], "0.7")
        small = lora_tests.variations({"lora_strength_test": "1", "lora_test_step": "0.05"}, options)
        self.assertEqual((len(small), small[0]["lora_strength"], small[-1]["lora_strength"]), (40, "0.05", "2.00"))
        for step in ("0", "NaN", "0.03", "2.1"):
            with self.assertRaises(ValueError):
                lora_tests.variations({**form, "lora_test_step": step}, options)
        # A LoRA the workflow can't take is refused in Generate, not discovered as every image of the set failing.
        unusable = [{**option, "problem": "There's no one place in this workflow to put a LoRA."} for option in options]
        with self.assertRaisesRegex(ValueError, "no one place"):
            lora_tests.variations(form, unusable)

    def test_a_listing_keeps_the_node_a_style_lora_is_spliced_in_with(self):
        # Without it, the page offered the LoRA (from ComfyUI's full node list) but the run, rebuilt from the
        # listing's copy, found no place for it: Moss's LoRA comparison failed every image.
        self.assertIn("LoraLoaderModelOnly", workflow_options.SPLICED_NODES)

    def test_additional_loras_chain_after_the_primary_model_lora(self):
        api = {"base": {"class_type": "UNETLoader", "inputs": {}},
               "style_lora": {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["base", 0]}},
               "sampler": {"class_type": "KSampler", "inputs": {"model": ["style_lora", 0], "positive": ["text", 0]}}}
        options = workflow_options.lora_options("1", "krea_a.safetensors", 1, ["krea_a.safetensors", "krea_b.safetensors"])
        rows = [{"on": True, "name": "krea_b.safetensors", "strength": "0.5"},
                {"on": True, "name": "krea_a.safetensors", "strength": "0.8"}]
        workflow_options._additional_loras(api, {"LoraLoaderModelOnly": {}}, {"additional_loras": json.dumps(rows)}, options)
        self.assertEqual(api["additional_lora_1"]["inputs"]["model"], ["style_lora", 0])
        self.assertEqual(api["additional_lora_2"]["inputs"]["model"], ["additional_lora_1", 0])
        self.assertEqual(api["sampler"]["inputs"]["model"], ["additional_lora_2", 0])

    def test_an_earlier_qwen_image_lora_is_refused_on_2_1_only(self):
        from unittest import mock
        from core import lora_check
        folder = tempfile.mkdtemp()
        os.makedirs(os.path.join(folder, "models", "loras"))
        self.make(folder, "old.safetensors", ["transformer_blocks.0.img_mlp.net.0.proj.lora_down.weight"])
        self.make(folder, "new.safetensors", ["diffusion_model.transformer_blocks.0.img_mlp.gate_up.lora_A.weight"])
        self.make(folder, "other.safetensors", ["lora_unet_down_blocks_0_attentions_0.lora_down.weight"])
        with mock.patch.dict(os.environ, {"COMFYUI_DIR": folder, "COMFYUI_LAUNCHER": ""}):
            self.assertIn("earlier Qwen-Image", lora_check.problem("old.safetensors", "qwen_image_21"))
            self.assertIn("earlier Qwen-Image", lora_check.problem("old.safetensors", "qwen_image_21_edit"))
            self.assertIsNone(lora_check.problem("new.safetensors", "qwen_image_21"))
            self.assertIsNone(lora_check.problem("other.safetensors", "qwen_image_21"), "not telling, so not refused")
            self.assertIn("not krea", lora_check.problem("old.safetensors", "krea2"))
            self.assertIsNone(lora_check.problem("gone.safetensors", "qwen_image_21"))

    def test_a_lora_is_known_by_its_file_not_its_name(self):
        # Dropped into ComfyUI's loras folder under any name, a LoRA is offered for the model it was made for: its
        # metadata, or the layout of its tensors, says which. A name that says otherwise doesn't count.
        import json
        import struct
        from unittest import mock
        from core import lora_check
        folder = tempfile.mkdtemp()
        os.makedirs(os.path.join(folder, "models", "loras", "styles"))
        self.make(folder, "styles/darkbrush.safetensors", ["diffusion_model.txtfusion.refiner_blocks.0.attn.lora_A.weight"])
        self.make(folder, "Moss_skin.safetensors", ["diffusion_model.layers.0.proj.qkv.lora_A.weight"])
        self.make(folder, "Moss_checkpoint.safetensors", ["model.diffusion_model.input_blocks.0.0.weight"])
        self.make(folder, "h3_turbo.safetensors", ["diffusion_model.blocks.0.attn.out_proj.alpha"])
        self.make(folder, "plain.safetensors", ["lora_unet_blocks_0.lora_down.weight"])
        header = json.dumps({"__metadata__": {"ss_base_model_version": "krea2"},
                             "lora_unet_blocks_0.lora_down.weight": {"dtype": "F16", "shape": [1], "data_offsets": [0, 2]}}).encode()
        with open(os.path.join(folder, "models", "loras", "tagged.safetensors"), "wb") as f:
            f.write(struct.pack("<Q", len(header)) + header + bytes(2))
        with mock.patch.dict(os.environ, {"COMFYUI_DIR": folder, "COMFYUI_LAUNCHER": ""}):
            self.assertEqual(lora_check.lora_families("styles/darkbrush.safetensors"), {"krea"}, "by its tensors")
            self.assertEqual(lora_check.lora_families("tagged.safetensors"), {"krea"}, "by its metadata")
            self.assertTrue(workflow_options._compatible_lora("styles/darkbrush.safetensors", "krea2_turbo.safetensors", []))
            self.assertTrue(workflow_options._compatible_lora("Moss_skin.safetensors", "moss_image_base.safetensors", []))
            # A whole model in the loras folder is never offered, whatever its name says.
            self.assertTrue(lora_check.not_a_lora("Moss_checkpoint.safetensors"))
            self.assertFalse(workflow_options._compatible_lora("Moss_checkpoint.safetensors", "moss_image_base.safetensors", []))
            self.assertIn("whole model", lora_check.problem("Moss_checkpoint.safetensors", "moss_image_base.safetensors"))
            # A turbo LoRA with only alphas is still a LoRA; one whose file says nothing falls back to its name.
            self.assertFalse(lora_check.not_a_lora("h3_turbo.safetensors"))
            self.assertEqual(lora_check.lora_families("plain.safetensors"), set())
            self.assertEqual(lora_check.lora_families("gone_krea.safetensors"), {"krea"}, "not installed: its name")
            self.assertEqual(lora_check.lora_families(None), set(), "a workflow with no LoRA chosen yet")

    def test_the_model_can_be_picked_from_others_of_its_kind(self):
        # A fine-tune put in diffusion_models, named anything, is offered for the workflow whose model it can replace;
        # one of another family, or another variant of it (H3's reference-to-video for its first/last-frame), isn't.
        from unittest import mock
        folder = tempfile.mkdtemp()
        os.makedirs(os.path.join(folder, "models", "diffusion_models"))
        os.makedirs(os.path.join(folder, "models", "loras"))
        def model(name, keys):
            self.make(folder, "../diffusion_models/" + name, keys)
        model("moss_image_base.safetensors", ["model.diffusion_model.layers.0.proj.qkv.weight"])
        model("MossTune_SFT.safetensors", ["model.diffusion_model.layers.0.proj.qkv.weight"])
        model("krea2_turbo.safetensors", ["diffusion_model.txtfusion.refiner_blocks.0.attn.weight"])
        info = {"UNETLoader": {"input": {"required": {"unet_name": [[
            "moss_image_base.safetensors", "MossTune_SFT.safetensors", "krea2_turbo.safetensors"]]}}}}
        api = {"1": {"class_type": "UNETLoader", "inputs": {"unet_name": "moss_image_base.safetensors"}},
               "2": {"class_type": "KSampler", "inputs": {"model": ["1", 0], "positive": ["3", 0]}}}
        with mock.patch.dict(os.environ, {"COMFYUI_DIR": folder, "COMFYUI_LAUNCHER": ""}):
            option, = workflow_options._model_choice(api, info, {})
            self.assertEqual((option["id"], option["label"], option["default"]),
                             ("model_file", "Model", "moss_image_base.safetensors"))
            self.assertEqual(option["choices"], ["moss_image_base.safetensors", "MossTune_SFT.safetensors"], "not Krea's")
            self.assertTrue(option["model"], "drawn last, under Model")
            self.assertIsNone(workflow_options.check([option], {"model_file": "MossTune_SFT.safetensors"}))
            workflow_options._model_choice(api, info, {"model_file": "MossTune_SFT.safetensors"})
            self.assertEqual(api["1"]["inputs"]["unet_name"], "MossTune_SFT.safetensors")
            self.assertIn("one of", workflow_options.check([option], {"model_file": "krea2_turbo.safetensors"}))
        self.assertFalse(workflow_options._same_kind("minimax_h3_ref2va.safetensors", "minimax_h3_fl2va.safetensors"))
        self.assertFalse(workflow_options._same_kind("minimax_h3_image.safetensors", "minimax_h3_fl2va.safetensors"))
        self.assertFalse(workflow_options._same_kind("minimax_h3_fastvideo_4step.safetensors", "minimax_h3_fl2va.safetensors"),
                         "FastVideo has its own setting")
        self.assertFalse(workflow_options._same_kind("qwen_image_edit_2511.safetensors", "qwen_image_21.safetensors"))
        self.assertTrue(workflow_options._same_kind("krea2_turbo_fp8.safetensors", "krea2_turbo_int8.safetensors"))

    def test_a_gguf_and_a_safetensors_model_can_be_picked_for_each_other(self):
        # Each is opened by its own loader: picking the other turns the loader into the one that opens it.
        from unittest import mock
        info = {"UNETLoader": {"input": {"required": {"unet_name": [["qwen-image-2.1-int8.safetensors", "krea2_turbo.safetensors"]],
                                                      "weight_dtype": [["default", "fp8_e4m3fn"]]}}},
                "UnetLoaderGGUF": {"input": {"required": {"unet_name": [["qwen-image-2.1-turbo-Q4_K_M.gguf"]]}}}}
        api = {"1": {"class_type": "UnetLoaderGGUF", "inputs": {"unet_name": "qwen-image-2.1-turbo-Q4_K_M.gguf"}},
               "2": {"class_type": "KSampler", "inputs": {"model": ["1", 0], "positive": ["3", 0]}}}
        with mock.patch.dict(os.environ, {"COMFYUI_DIR": tempfile.mkdtemp(), "COMFYUI_LAUNCHER": ""}):
            option, = workflow_options._model_choice(api, info, {})
            self.assertEqual(option["choices"], ["qwen-image-2.1-int8.safetensors", "qwen-image-2.1-turbo-Q4_K_M.gguf"], "not Krea's")
            workflow_options._model_choice(api, info, {"model_file": "qwen-image-2.1-int8.safetensors"})
            self.assertEqual(api["1"], {"class_type": "UNETLoader", "inputs": {"unet_name": "qwen-image-2.1-int8.safetensors",
                                                                             "weight_dtype": "default"}})
            workflow_options._model_choice(api, info, {"model_file": "qwen-image-2.1-turbo-Q4_K_M.gguf"})
            self.assertEqual(api["1"], {"class_type": "UnetLoaderGGUF", "inputs": {"unet_name": "qwen-image-2.1-turbo-Q4_K_M.gguf"}})
            # One it can't load is refused, not run as the workflow's own model under the picked one's name.
            with self.assertRaises(workflow_options.sw.Unusable):
                workflow_options._model_choice(api, info, {"model_file": "qwen-image-2.1-gone.gguf"})

    def test_a_listed_workflow_keeps_the_loaders_a_picked_model_needs(self):
        # A run remakes the workflow from the node info kept when it was listed: a safetensors workflow has to keep
        # the GGUF loader's (and a GGUF one the safetensors'), and the model-only LoRA loader a recipe adds.
        from core.saved_workflows import _node_kinds
        ui = {"nodes": [{"id": 1, "type": "UNETLoader", "inputs": [], "outputs": [], "widgets_values": ["a.safetensors", "default"]}], "links": []}
        self.assertLessEqual({"UNETLoader", "UnetLoaderGGUF", "UNETLoaderGGUF", "LoraLoaderModelOnly"}, _node_kinds(ui))

    def test_a_model_picked_brings_its_own_speed_lora_and_sigmas(self):
        # Qwen's Turbo is distilled; ChatR's fine-tune runs 8 steps only with its Turbo LoRA and its own sigmas.
        from unittest import mock
        from core import models
        stock, tuned = models.model_recipe("qwen-image-2.1-turbo-Q4_K_M.gguf"), models.model_recipe("qwen-image-2.1-step90000-INT8.safetensors")
        lora = tuned.speed_lora
        info = {"UNETLoader": {"input": {"required": {"unet_name": [["qwen-image-2.1-step90000-INT8.safetensors"]]}}},
                "UnetLoaderGGUF": {"input": {"required": {"unet_name": [["qwen-image-2.1-turbo-Q4_K_M.gguf"]]}}},
                "LoraLoaderModelOnly": {"input": {"required": {"lora_name": [[lora]]}}}}
        def workflow():
            return {"1": {"class_type": "UnetLoaderGGUF", "inputs": {"unet_name": "qwen-image-2.1-turbo-Q4_K_M.gguf"}},
                    "2": {"class_type": "CFGGuider", "inputs": {"model": ["1", 0], "cfg": 1}},
                    "3": {"class_type": "ManualSigmas", "inputs": {"sigmas": stock.sigmas}}}
        with mock.patch.dict(os.environ, {"COMFYUI_DIR": tempfile.mkdtemp(), "COMFYUI_LAUNCHER": ""}):
            api = workflow()
            workflow_options._model_choice(api, info, {"model_file": "qwen-image-2.1-step90000-INT8.safetensors"})
            self.assertEqual(api["2"]["inputs"]["model"], ["speed_lora_1", 0], "the sampler takes the model through the LoRA")
            self.assertEqual(api["speed_lora_1"]["inputs"], {"lora_name": lora, "strength_model": 1.0, "model": ["1", 0]})
            self.assertEqual(api["3"]["inputs"]["sigmas"], tuned.sigmas)
            # And back: the fine-tune's workflow with stock Turbo picked loses the LoRA and gets Turbo's sigmas.
            api["1"] = {"class_type": "UNETLoader", "inputs": {"unet_name": "qwen-image-2.1-step90000-INT8.safetensors", "weight_dtype": "default"}}
            workflow_options._model_choice(api, info, {"model_file": "qwen-image-2.1-turbo-Q4_K_M.gguf"})
            self.assertNotIn("speed_lora_1", api)
            self.assertEqual(api["2"]["inputs"]["model"], ["1", 0])
            self.assertEqual(api["3"]["inputs"]["sigmas"], stock.sigmas)
            # Its LoRA not installed: it can't run as it should, so it doesn't run.
            with self.assertRaises(workflow_options.sw.Unusable):
                workflow_options._model_choice(workflow(), {**info, "LoraLoaderModelOnly": {"input": {"required": {"lora_name": [[]]}}}},
                                               {"model_file": "qwen-image-2.1-step90000-INT8.safetensors"})

    def test_family_keywords_can_match_more_than_one_model_and_only_affect_labels(self):
        from core import lora_check
        name = "krea_moss_ultra real.safetensors"
        self.assertEqual(lora_check.lora_families(name), {"krea", "moss"})
        self.assertTrue(workflow_options._compatible_lora(name, "krea_moss_model.safetensors", []))
        self.assertFalse(workflow_options._compatible_lora(name, "qwen_image_21.safetensors", []))
        self.assertEqual(workflow_options.lora_label(name), "ultra_real")

    def test_unknown_loras_are_native_only_and_known_loras_need_a_model_family(self):
        unknown = "style.safetensors"
        self.assertFalse(workflow_options._compatible_lora(unknown, "krea_model.safetensors", []))
        self.assertTrue(workflow_options._compatible_lora(unknown, "unidentified.safetensors", [unknown]))
        self.assertFalse(workflow_options._compatible_lora("moss_style.safetensors", None, ["moss_style.safetensors"]))
        self.assertTrue(workflow_options._compatible_lora("moss_style.safetensors", "moss_model.safetensors", []))

    def test_the_loaded_diffusion_model_not_a_text_encoder_sets_the_family(self):
        api = {"1": {"class_type": "CLIPLoader", "inputs": {"type": "qwen"}},
               "2": {"class_type": "CheckpointLoader", "inputs": {"ckpt_name": "unidentified.safetensors"}},
               "3": {"class_type": "KSampler", "inputs": {"model": ["2", 0], "positive": ["1", 0]}}}
        self.assertIsNone(workflow_options._workflow_model(api))
        api["2"]["inputs"]["ckpt_name"] = "krea_moss_model.safetensors"
        self.assertEqual(workflow_options._workflow_model(api), "krea_moss_model.safetensors")

    def test_a_stale_turbo_lora_choice_cannot_cross_families_at_run_time(self):
        ui = turbo_workflow()
        next(node for node in ui["nodes"] if node["type"] == "CheckpointLoader")["widgets_values"][0] = "minimax_h3_model.safetensors"
        next(node for node in ui["nodes"] if node["id"] == 21)["widgets_values"] = ["h3_turbo_4step.safetensors", 1]
        files = [["h3_turbo_4step.safetensors", "krea_turbo_8step.safetensors"]]
        info = {**OBJECT_INFO, "CheckpointLoader": {"input": {"required": {
            "ckpt_name": [["model.safetensors", "minimax_h3_model.safetensors"]]}}},
            "LoraLoaderModelOnly": {"input": {"required": {
                "model": ["MODEL"], "lora_name": files, "strength_model": ["FLOAT", {}]}}}}
        with self.assertRaisesRegex(Unusable, "can't be used"):
            workflow_options.convert(ui, info, {"switch_lightning_lora": "1",
                                                "switch_lightning_lora_name": "krea_turbo_8step.safetensors"}, "video")


class TagsTest(unittest.TestCase):
    """gc: in a node's title says what it is, over what the guesses would find."""

    def api(self):
        return to_api(saved_workflow(), OBJECT_INFO)

    def titled(self, api, node_id, title):
        api[node_id]["_meta"]["title"] = title
        return api

    def test_a_tagged_prompt_wins_over_the_guess(self):
        api = self.api()
        api["50"] = {"class_type": "PrimitiveStringMultiline", "inputs": {"value": "mine"}, "_meta": {"title": "Story [gc:prompt]"}}
        fields = find_fields(api, OBJECT_INFO)
        self.assertEqual(fields["prompt"], ["50", "value"], "the only string input it has")
        self.assertEqual(fields["_tagged"], ["prompt"], "and the report can say it was tagged")
        self.assertNotIn("_tagged", find_fields(self.api(), OBJECT_INFO), "no tags, nothing said")

    def test_an_input_can_be_named_where_a_node_has_several(self):
        api = self.api()
        api["50"] = {"class_type": "TwoTexts", "inputs": {"a": "x", "b": "y"}, "_meta": {"title": "gc:prompt"}}
        with self.assertRaisesRegex(Unusable, r"more than one input .* gc:prompt\.a"):
            find_fields(api, OBJECT_INFO)
        api["50"]["_meta"]["title"] = "gc:prompt.b"
        self.assertEqual(find_fields(api, OBJECT_INFO)["prompt"], ["50", "b"])
        api["50"]["_meta"]["title"] = "gc:prompt.c"
        with self.assertRaisesRegex(Unusable, "no input c"):
            find_fields(api, OBJECT_INFO)

    def test_a_tag_that_isnt_one_or_two_nodes_saying_the_same_are_refused(self):
        with self.assertRaisesRegex(Unusable, "gc:promt, which isn't a tag"):
            find_fields(self.titled(self.api(), "2", "gc:promt"), OBJECT_INFO)
        api = self.titled(self.titled(self.api(), "2", "gc:prompt"), "3", "gc:prompt")
        with self.assertRaisesRegex(Unusable, "both tagged"):
            find_fields(api, OBJECT_INFO)

    def test_tagged_images_are_numbered_by_their_tags_and_kept_ones_left_out(self):
        api = self.api()
        api["40"] = {"class_type": "LoadImageFromPath", "inputs": {"image": "b.png"}, "_meta": {"title": "gc:image 1"}}
        api["5"]["inputs"]["end_image"] = ["40", 0]
        fields = find_fields(api, OBJECT_INFO)
        self.assertEqual((fields["image"], fields["image_2"]), (["40", "image"], ["4", "image"]), "any loader, tagged first")
        self.assertIn("image", fields["_tagged"])
        self.titled(api, "4", "gc:keep")
        fields = find_fields(api, OBJECT_INFO)
        self.assertEqual(fields["image"], ["40", "image"])
        self.assertNotIn("image_2", fields, "a Load Image tagged gc:keep stays as saved")

    def test_a_tagged_length_replaces_the_guessed_one(self):
        api = self.api()
        api["40"] = {"class_type": "INTConstant", "inputs": {"value": 5}, "_meta": {"title": "Clip [gc:seconds]"}}
        fields = find_fields(api, OBJECT_INFO)
        self.assertEqual(fields["seconds"], ["40", "value"])
        self.assertNotIn("frames", fields, "seconds or frames, not both")
        api["40"]["_meta"]["title"] = "gc:frames"
        self.assertEqual(find_fields(api, OBJECT_INFO)["frames"], ["40", "value"], "the frame rate found as before goes with it")

    def test_the_image_side_reads_tags_too(self):
        api = to_api(text_to_image_workflow(), OBJECT_INFO, makes="image")
        size = next(node_id for node_id, node in api.items() if "width" in node["inputs"])
        api["60"] = {"class_type": "PrimitiveInt", "inputs": {"value": 640}, "_meta": {"title": "gc:width"}}
        fields = find_image_fields(api, OBJECT_INFO)
        self.assertEqual(fields["width"], ["60", "value"])
        self.assertEqual(fields["height"], [size, "height"], "what isn't tagged is guessed as before")

    def test_a_tagged_negative_prompt_is_the_one_offered(self):
        api = self.api()
        api["50"] = {"class_type": "PrimitiveStringMultiline", "inputs": {"value": "blurry"}, "_meta": {"title": "gc:negative"}}
        self.assertEqual(workflow_options._negatives(api), ["50", "value"])
        self.assertEqual(workflow_options._negatives(self.api()), ["3", "text"], "untagged: found as before")


class ModelFamilyTest(unittest.TestCase):
    """Which model family a workflow runs, from the workflow alone (core/model_families.py)."""

    def test_by_the_model_file_its_nodes_its_text_encoder_then_its_name(self):
        from core import model_families as mf
        api = to_api(saved_workflow(), OBJECT_INFO)
        api["1"]["inputs"]["ckpt_name"] = "wan2.2_t2v_high_noise_14B_fp8.safetensors"
        self.assertEqual(mf.family_of(api), "wan", "its model file")
        api["1"]["inputs"]["ckpt_name"] = "flux-2-klein.safetensors"
        self.assertEqual(mf.family_of(api), "flux2", "the longest name wins: flux 2 over flux")
        api["1"]["inputs"]["ckpt_name"] = "mystery.safetensors"
        self.assertIsNone(mf.family_of(api), "nothing says")
        api["9"] = {"class_type": "CLIPLoader", "inputs": {"clip_name": "qwen3.safetensors", "type": "flux3"}, "_meta": {"title": "Load CLIP"}}
        self.assertEqual(mf.family_of(api), "flux3", "the type its text encoder is loaded as")
        api["9"]["inputs"]["type"] = "boogu"
        self.assertEqual((mf.family_of(api), mf.label("boogu")), ("boogu", "Boogu"), "one ComfyUI knows and the table doesn't: by its type")
        del api["9"]
        self.assertEqual(mf.family_of(api, "video_Hunyuan_Video_I2V.json"), "hunyuan_video", "last, the workflow's name")
        api["12"] = {"class_type": "UpscaleModelLoader", "inputs": {"model_name": "ltx-2-upscaler.safetensors"}, "_meta": {"title": "u"}}
        self.assertIsNone(mf.family_of(api), "an upscaler's file isn't the model's")

    def test_the_image_side_names_the_model_where_it_knows_it(self):
        from core import model_families as mf
        self.assertEqual(mf.family_for({}, "x", "qwen_image_21_edit"), "qwen_image_21", "edit and make: one model")
        self.assertEqual(mf.family_label("qwen_image_21"), "Qwen-Image 2.1")
        self.assertEqual(mf.family_label("flux3"), "FLUX.3")

    def test_a_new_familys_loras_are_known_by_name_but_not_by_ordinary_words(self):
        from core import lora_check
        self.assertEqual(lora_check._families("wan22_motion.safetensors"), {"wan"})
        self.assertEqual(lora_check._families("krea2_style.safetensors"), {"krea"}, "the families it knew are as they were")
        self.assertEqual(lora_check._families("chroma_glow.safetensors"), set(), "chroma, a style word in a LoRA's name")

    def test_the_family_is_written_into_the_map_and_listed(self):
        import json
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            # Its model file says nothing (model.safetensors): its name does.
            path, _, family = _prepare("video_LTX23_x.json", saved_workflow(), OBJECT_INFO, folder, "video")
            with open(path[:-len(".json")] + ".map.json", encoding="utf-8") as f:
                self.assertEqual((family, json.load(f)["_family"]), ("ltx", "ltx"))
            self.assertEqual(_from_earlier(folder)[0]["family"], "ltx", "ComfyUI off: from the map")


class ReportTest(unittest.TestCase):
    """Settings' Workflows: what the panel made of each workflow, and how."""

    def test_says_where_each_input_was_found_and_why_one_isnt_offered(self):
        with tempfile.TemporaryDirectory() as folder:
            ui = saved_workflow()
            next(node for node in ui["nodes"] if node["id"] == 2)["title"] = "Positive gc:prompt"
            path, _, family = _prepare("video_x.json", ui, OBJECT_INFO, folder, "video")
            found = saved_workflows.report([{"name": "video_x.json", "label": "video_x", "pipeline": "video", "path": path, "family": "ltx"},
                                            {"name": "image_y.json", "label": "image_y", "pipeline": "image", "problem": "Needs the node Z."}])
        ready, stuck = found
        self.assertEqual((ready["label"], ready["family_label"]), ("x", "LTX Video"))
        inputs = {i["field"]: i for i in ready["inputs"]}
        self.assertEqual((inputs["prompt"]["node"], inputs["prompt"]["tagged"], inputs["prompt"]["title"]), ("2", True, "Positive gc:prompt"))
        self.assertEqual((inputs["image"]["type"], inputs["image"]["tagged"]), ("LoadImage", False))
        self.assertEqual(inputs["negative"]["node"], "3")
        self.assertNotIn("image_link", inputs, "how an image is unplugged isn't an input")
        self.assertEqual(stuck, {"name": "image_y.json", "label": "y", "pipeline": "image", "family": "", "family_label": "", "problem": "Needs the node Z."})


if __name__ == "__main__":
    unittest.main()


class OnlyWhatIsChosenTest(unittest.TestCase):
    """
    Each setting does something only when it's chosen: chosen as the workflow has it, nothing changes; chosen another
    way, what's sent changes. And nothing that isn't switched on (a LoRA, a group) is sent at all.
    """
    WORKFLOWS = (("switchable", switchable_workflow, "image"), ("turbo", turbo_workflow, "video"),
                 ("text to image", lambda: text_to_image_workflow(), "image"), ("fibo2", fibo2_workflow, "image"))

    @staticmethod
    def other(option):
        kind, default = option["kind"], option["default"]
        if kind == "switch":
            return workflow_options.ON if default == workflow_options.OFF else workflow_options.OFF
        if kind == "choice":
            return next((choice for choice in option["choices"] if choice != default), None)
        if kind == "number":
            value = float(default)
            return f"{value + option['step'] if value + option['step'] <= option['max'] else value - option['step']:g}"
        if kind == "strength":
            return workflow_options.OFF if default != workflow_options.OFF else "0.5"
        return None

    def test_a_setting_changes_what_is_sent_only_when_chosen(self):
        for name, make, pipeline in self.WORKFLOWS:
            ui = make()
            base = json.dumps(workflow_options.convert(ui, OBJECT_INFO, {}, pipeline)[0], sort_keys=True)
            options = workflow_options.offered(ui, OBJECT_INFO, pipeline)
            for option in options:
                if option.get("problem") or option.get("role") or option["id"].startswith("image_upscale"):
                    continue
                with self.subTest(workflow=name, option=option["id"]):
                    same = workflow_options.convert(ui, OBJECT_INFO, {option["id"]: option["default"]}, pipeline)[0]
                    self.assertEqual(json.dumps(same, sort_keys=True), base, "chosen as the workflow has it, nothing changes")
                    value = self.other(option)
                    parent = next((other for other in options if other["id"] == option.get("parent")), None)
                    if value is None or (parent and parent["kind"] != "switch"):
                        continue
                    chosen = {option["id"]: value, **({parent["id"]: workflow_options.ON} if parent else {})}
                    changed = workflow_options.convert(ui, OBJECT_INFO, chosen, pipeline)[0]
                    self.assertNotEqual(json.dumps(changed, sort_keys=True), base, f"chosen as {value}, it's used")

    def test_a_lora_switched_off_isnt_sent(self):
        # MiniMax H3's turbo LoRA, behind its switch: off, it was still in what was sent, and in the pills.
        api = workflow_options.convert(turbo_workflow(), OBJECT_INFO, {}, "video")[0]
        self.assertEqual(workflow_options.loras_in(api), [])
        self.assertNotIn("LoraLoaderModelOnly", [node["class_type"] for node in api.values()])

    def test_a_lora_at_strength_0_isnt_sent(self):
        api = {"1": {"class_type": "UNETLoader", "inputs": {}, "_meta": {"title": "m"}},
               "2": {"class_type": "FloatConstant", "inputs": {"value": 0}, "_meta": {"title": "off"}},
               "3": {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["1", 0], "lora_name": "t.safetensors", "strength_model": ["2", 0]},
                     "_meta": {"title": "turbo"}},
               "4": {"class_type": "KSampler", "inputs": {"model": ["3", 0]}, "_meta": {"title": "s"}}}
        workflow_options._drop_idle_loras(api)
        self.assertNotIn("3", api)
        self.assertEqual(api["4"]["inputs"]["model"], ["1", 0])


class SamplingPillTest(unittest.TestCase):
    def test_the_main_sampler_and_its_steps_and_cfg(self):
        # Krea-2's: a 2nd pass at 0.2 only refines; the picture is made by the one at full denoise.
        api = {"1": {"class_type": "KSampler", "inputs": {"sampler_name": "res_2s", "steps": 8, "cfg": 1, "denoise": 0.2, "latent_image": ["2", 0]}},
               "2": {"class_type": "KSampler", "inputs": {"sampler_name": "linear/euler", "steps": ["3", 0], "cfg": 4.5, "denoise": 1, "latent_image": ["9", 0]}},
               "3": {"class_type": "PrimitiveInt", "inputs": {"value": 6}},
               "4": {"class_type": "PreviewImage", "inputs": {"images": ["1", 0]}}}
        self.assertEqual((workflow_options.sampling_in(api), workflow_options.cfg_in(api)), ("euler, 6 steps", "4.5"))

    def test_a_sampler_fed_its_sampler_and_sigmas_runs_with_those(self):
        # MiniMax H3's Motion Director keeps a sampler and steps of its own, unused when it's fed them.
        api = {"17": {"class_type": "MiniMaxH3MotionDirector", "inputs": {"steps": 25, "sampler_name": "res_multistep", "sampler": ["65", 0],
                                                                         "sigmas": ["68", 0], "guider": ["70", 0]}},
               "65": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "er_sde"}},
               "68": {"class_type": "BasicScheduler", "inputs": {"steps": 8, "model": ["1", 0]}},
               "70": {"class_type": "BasicGuider", "inputs": {}},
               "99": {"class_type": "SaveVideo", "inputs": {"video": ["17", 0]}}}
        self.assertEqual((workflow_options.sampling_in(api), workflow_options.cfg_in(api)), ("er_sde, 8 steps", "1"))


class ListedAgainTest(unittest.TestCase):
    def test_a_workflow_unchanged_is_not_worked_out_again(self):
        # Listed every 30 s: one whose saved form, the nodes it uses and the model files are as they were is used as it
        # was; another node pack's changing (a random default) doesn't count.
        from unittest import mock
        ui = saved_workflow()
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(saved_workflows, "_prepare", wraps=saved_workflows._prepare) as prepare:
            self.addCleanup(saved_workflows._prepared.clear)
            raw = json.dumps(ui).encode()
            first = saved_workflows._prepared_once("image_x.json", raw, ui, OBJECT_INFO, "files", folder, "image")
            noisy = {**OBJECT_INFO, "Cache Node": {"input": {"required": {"suffix": ["STRING", {"default": "123_cache"}]}}}}
            again = saved_workflows._prepared_once("image_x.json", raw, ui, noisy, "files", folder, "image")
            self.assertEqual(again, first)
            self.assertEqual(prepare.call_count, 1, "worked out once")
            saved_workflows._prepared_once("image_x.json", raw, ui, OBJECT_INFO, "files changed", folder, "image")
            self.assertEqual(prepare.call_count, 2, "a model or LoRA file changed: again")
            os.remove(os.path.join(folder, "image_x.map.json"))
            saved_workflows._prepared_once("image_x.json", raw, ui, OBJECT_INFO, "files changed", folder, "image")
            self.assertEqual(prepare.call_count, 3, "its files gone: again")

    def test_a_file_already_saying_it_is_left_alone(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "a.json")
            saved_workflows._write_json(path, {"a": 1})
            os.utime(path, (1, 1))
            saved_workflows._write_json(path, {"a": 1})
            self.assertEqual(os.path.getmtime(path), 1, "not written again")
            saved_workflows._write_json(path, {"a": 2})
            with open(path, encoding="utf-8") as f:
                self.assertEqual(json.load(f), {"a": 2})
