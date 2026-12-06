"""
The panel in-process, starting the real main.py as a real process, which talks to
a fake ComfyUI and a fake Gemini and runs real ffmpeg. Stop really kills it.
"""
import gzip
import io
import json
import os
import re
import types
import zlib
from datetime import datetime, timedelta
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from fakes import (OBJECT_INFO, close, fake_comfy, fake_gemini, gemini_env, make_clip, plan_reply, reference_workflow, saved_workflow,
                   text_only_workflow)

import ffmpeg
from PIL import Image

from panel import app as _both_pipelines  # noqa: F401
from panel import page_status  # noqa: E402
from panel import comfyui  # noqa: E402
from panel import jobs  # noqa: E402
from panel import image as image_panel, shorts as shorts_panel
from panel import server as webapp
from panel import video as video_panel
from pipelines.shorts.paths import OUTPUT_DIR as SHORTS_READY, UPLOADED_DIR as SHORTS_UPLOADED
from pipelines.shorts import topic_history
from pipelines.video import h3_prompt, media, paths
from pipelines.video import output_metadata, upscale as video_upscale
from pipelines.video import main as video_main
from core import variety, workflow_options
from pipelines.video.run_state import RunState, list_runs


def with_styles(page):
    """A page with the stylesheets it links (panel/static/css) after it, so a check on a style finds it there."""
    names = re.findall(r'<link rel="stylesheet" href="/static/(css/[^"?]+)', page)
    styles = []
    for name in names:
        with open(os.path.join(ROOT, "panel", "static", *name.split("/")), encoding="utf-8") as f:
            styles.append(f.read())
    return page + "\n<style>\n" + "\n".join(styles) + "\n</style>\n"


def make_clip_audio(path, seconds):
    ffmpeg.input(f"sine=f=440:d={seconds}", f="lavfi").output(path).run(overwrite_output=True, quiet=True)


def png_bytes(color=(10, 200, 30)):
    buffer = io.BytesIO()
    Image.new("RGB", (640, 368), color).save(buffer, format="PNG")
    return buffer.getvalue()


SAVED_OPTIONS = [{"id": "steps", "kind": "number", "label": "Steps", "default": "20", "min": 1, "max": 150, "step": 1, "advanced": True},
                 {"id": "negative", "kind": "text", "label": "Negative prompt", "default": "saved negative", "advanced": True,
                  "hint": workflow_options.HINTS["negative"]},
                 # The model's file, always offered: greyed out where it's the only one installed that fits.
                 {"id": "model_file", "kind": "choice", "label": "Model", "default": "model.safetensors", "choices": ["model.safetensors"],
                  "labels": {"model.safetensors": "model"}, "model": True, "problem": "No other model that fits is installed.",
                  "hint": workflow_options.HINTS["model_file"]}]


class RestartReasonTest(unittest.TestCase):
    def job(self, *texts):
        return types.SimpleNamespace(first_line=0, lines=[{"n": n, "text": text} for n, text in enumerate(texts, 1)])

    def test_exit_one_from_a_crash_restarts_comfyui(self):
        self.assertEqual(webapp.restart_reason(self.job("   🖼️ Image 5/24", "Traceback (most recent call last):"), 1), "exit code 1")

    def test_a_closed_comfyui_restarts_it_and_says_why_in_plain_words(self):
        job = self.job("   🖼️ Image 2/10 · Shot", "❌ ComfyUI crashed: nothing has answered at http://127.0.0.1:8188 for 60 s, "
                       "so its process has closed (often the GPU driver resetting under it).")
        self.assertEqual(webapp.restart_reason(job, 1), "exit code 1")
        self.assertIn("GPU driver", webapp.explain_failure(job, 1)[0])

    def test_a_failure_before_comfyui_does_not_restart_it(self):
        planning = self.job("▶ Stage 1/3: Prompts", "🧠 gemini is writing 4 prompts...", "❌ GEMINI_API_KEY is not set.")
        self.assertIsNone(webapp.restart_reason(planning, 1), "a fresh ComfyUI can't fix a missing key")
        self.assertEqual(webapp.restart_reason(self.job("🎛️ ComfyUI · started a workflow of 35 nodes", "Traceback"), 1), "exit code 1")

    def test_settings_comfyui_refuses_do_not_restart_it(self):
        refused = self.job("   🖼️ Image 5/24", "      ❌ Can't use the LoRA Krea2\\DETAILV3_1.safetensors: LoRA is one of a, b.")
        self.assertIsNone(webapp.restart_reason(refused, 1))
        plain, _ = webapp.explain_failure(refused, 1)
        self.assertTrue(plain.startswith("A LoRA this run saved"), plain)

    def test_a_hung_comfyui_restarts_it_before_the_first_image(self):
        # The local prompt writer has ComfyUI free its memory first: a hung ComfyUI answers that with a 504.
        hung = self.job("Waiting for ComfyUI to finish clearing its models and caches...",
                        "❌ Could not verify ComfyUI memory cleanup: 504 Server Error: Gateway Timeout for url: "
                        "http://127.0.0.1:8188/gen-center/free")
        self.assertEqual(webapp.restart_reason(hung, 1), "ComfyUI stopped answering")
        plain, _ = webapp.explain_failure(hung, 1)
        self.assertTrue(plain.startswith("ComfyUI stopped answering"), plain)
        queued = self.job("❌ Timed out after 3600s waiting for ComfyUI to start this prompt.")
        self.assertEqual(webapp.restart_reason(queued, 1), "ComfyUI stopped answering")
        self.assertIsNone(webapp.restart_reason(self.job("❌ Timed out after 7200s rendering this ComfyUI clip."), 1),
                          "a render that is only slow is not retried")

    def test_aimdo_still_restarts_even_beside_a_refused_setting(self):
        job = self.job("aimdo memory compile error", "LoRA is one of a, b.")
        self.assertEqual(webapp.restart_reason(job, 1), "ComfyUI's aimdo memory compile error")


class QueueTopTest(unittest.TestCase):
    def test_lora_video_comparison_estimate_sums_complete_videos(self):
        from core import workflow_options
        options = workflow_options.lora_options("0", "krea_a.safetensors", 1, ["krea_a.safetensors"])
        takes = {"min_images": 0, "max_images": 0, "max_videos": 0, "max_audios": 0, "options": options}
        form = {"prompt": "same prompt", "duration": "10", "lora_strength_test": "1", "lora_test_step": "1"}
        with (webapp.app.test_request_context("/api/estimate/video", method="POST", data=form),
             mock.patch.object(video_panel, "chosen_workflow", return_value=({}, takes, None)),
             mock.patch.object(video_panel, "RunEta") as eta):
            eta.return_value.plan.side_effect = [
                {"total": 20, "clips": 2, "steps": [{"name": "Render", "seconds": 20}]},
                {"total": 30, "clips": 2, "steps": [{"name": "Render", "seconds": 30}]},
            ]
            result = video_panel.estimate.__wrapped__()
        self.assertTrue(result["ok"])
        self.assertEqual((result["videos"], result["clips"], result["total"]), (2, 4, 50))
        self.assertEqual(result["steps"], [{"name": "Render", "seconds": 50}])
        self.assertEqual([json.loads(call.args[2]["COMFYUI_OPTIONS"])["lora_strength"]
                          for call in eta.call_args_list], ["1", "2"])

    def test_a_page_error_is_kept_in_a_log_file(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(webapp, "LOGS_DIR", folder):
            client = webapp.app.test_client()
            with mock.patch.object(webapp, "password_ok", return_value=True, create=True):
                reply = client.post("/api/page-error", json={"error": "uncaught | x is not defined"})
            self.assertEqual(reply.status_code, 200)
            with open(os.path.join(folder, "page_errors.log"), encoding="utf-8") as log:
                self.assertIn("uncaught | x is not defined", log.read())

    def test_lora_image_comparisons_queue_one_set_and_ignore_amount(self):
        from core import lora_tests, workflow_options
        options = workflow_options.lora_options("0", "krea_a.safetensors", 1, ["krea_a.safetensors", "krea_b.safetensors"])
        takes = {"min_images": 0, "max_images": 0, "size": True, "options": options}
        form = {"prompt": "same prompt", "count": "15", "lora_strength_test": "1", "lora_style_test": "1",
                "lora_test_step": "1", "seed": "0", "start_later": "1"}
        with (webapp.app.test_request_context("/generate/image", method="POST", data=form),
             mock.patch.object(image_panel, "chosen_workflow", return_value=({}, takes, None)),
             mock.patch.object(image_panel, "run_queue", self.queue), mock.patch.object(webapp, "run_queue", self.queue),
             mock.patch.object(image_panel, "clean_inputs"), mock.patch.object(image_panel, "RunEta") as eta):
            eta.return_value.plan.return_value = {"total": 10}
            result = image_panel.generate.__wrapped__()
        self.assertTrue(result["ok"])
        self.assertEqual(len(self.queue.items), 1)
        item = self.queue.items[0]
        self.assertTrue(item["label"].startswith("5 images"))
        tests = lora_tests.in_env(item["env"])
        self.assertEqual(len(tests), 5, "a base, then both LoRAs at both strengths")
        self.assertEqual(tests[0], {"lora": "0"}, "a strength test starts with the LoRA off, to compare against")
        shots = lora_tests.shots({"prompt": "p", "title": "t"}, tests, 7)
        self.assertEqual((shots[0]["title"], lora_tests.shot_lora(shots[0])), ("No LoRA", "No LoRA"))
        self.assertEqual(lora_tests.tested(shots), ["a (1-2)", "b (1-2)"], "the set's LoRAs: the base isn't one")
        self.assertEqual(item["argv"][item["argv"].index("--count") + 1], "1")
        self.assertEqual(item["argv"][item["argv"].index("--seed") + 1], "0")
        self.assertIn("--direct", item["argv"])
        # Named as what it is in the queue, not "exact prompt"; one queued before it was, the same once read.
        self.assertIn(" · LoRA style and strength test", item["detail"], "named as the test it is, not by its LoRAs")
        self.assertNotIn("exact prompt", item["detail"])
        older = {**item, "detail": item["detail"].replace("LoRA comparison", "exact prompt")}
        jobs.named_comparison(older)
        self.assertEqual(older["detail"], item["detail"])

    def test_a_workflow_comparison_queues_one_set_through_every_text_to_image_workflow(self):
        from core import workflow_tests
        entry = lambda name, low, high: {"pipeline": "image", "name": name, "label": name, "path": f"/w/{name}.json",
                                         "takes": {"min_images": low, "max_images": high, "size": True, "options": []}}
        entries = [entry("Krea2_T2I", 0, 0), entry("Moss_T2I", 0, 0), entry("Qwen_Edit", 1, 1)]
        form = {"prompt": "same prompt", "count": "15", "prompt_mode": "llm", "llm": "gemini", "workflow_test_t2i": "on",
                "lora_strength_test": "on", "opt_steps": "4", "start_later": "1"}
        with (webapp.app.test_request_context("/generate/image", method="POST", data=form),
             mock.patch.object(image_panel, "saved_workflows", return_value=entries),
             mock.patch.object(image_panel, "run_queue", self.queue), mock.patch.object(webapp, "run_queue", self.queue),
             mock.patch.object(image_panel, "clean_inputs"), mock.patch.object(image_panel, "RunEta") as eta):
            eta.return_value.plan.return_value = {"total": 10}
            result = image_panel.generate.__wrapped__()
        self.assertTrue(result["ok"], result)
        item = self.queue.items[0]
        self.assertTrue(item["label"].startswith("2 images"))
        self.assertEqual([test["label"] for test in workflow_tests.in_env(item["env"])], ["Krea2_T2I", "Moss_T2I"])
        self.assertEqual(item["env"]["COMFYUI_WORKFLOW"], "/w/Krea2_T2I.json")
        self.assertNotIn("GEN_CENTER_LORA_TEST", item["env"], "workflows compared, not LoRAs")
        self.assertEqual(item["argv"][item["argv"].index("--count") + 1], "1")
        self.assertIn("--direct", item["argv"], "your prompt as written")
        self.assertIn("--seed", item["argv"], "one seed for all")
        self.assertNotIn("--option", item["argv"], "each at its own defaults")
        self.assertIn("Workflow test · All T2I workflows", item["detail"])

    def test_a_workflow_comparison_runs_one_workflow_per_model_family(self):
        """A family is one workflow in Generate, its others presets of it: compared once, with its LoRAs."""
        from core import workflow_options, workflow_tests
        krea = workflow_options.lora_options("0", "krea_a.safetensors", 1, ["krea_a.safetensors", "krea_b.safetensors"])
        moss = workflow_options.lora_options("0", "moss_a.safetensors", 1, ["moss_a.safetensors"])
        entry = lambda name, family, options: {"pipeline": "image", "name": name, "label": name, "path": f"/w/{name}.json", "family": family,
                                               "takes": {"min_images": 0, "max_images": 0, "size": True, "options": options}}
        entries = [entry("Krea2_A", "krea2", krea), entry("Krea2_B", "krea2", krea), entry("Moss_T2I", "moss", moss),
                   entry("Qwen_T2I", "qwen", []), entry("Old_T2I", None, [])]
        found = workflow_tests.variations("t2i", entries, 0)
        self.assertEqual([t["label"] for t in found], ["Krea2_A", "Moss_T2I", "Qwen_T2I", "Old_T2I"], "Krea-2 once: its first")
        model = lambda name: [{"id": "model_file", "kind": "choice", "default": name, "choices": [name]}]
        tuned = [entry("Qwen_T2I", "qwen", model("qwen-turbo.gguf")), entry("Qwen_Tuned", "qwen", model("qwen-tuned.safetensors")),
                 entry("Qwen_Other", "qwen", model("qwen-turbo.gguf"))]
        self.assertEqual([t["label"] for t in workflow_tests.variations("t2i", tuned, 0)], ["Qwen_T2I", "Qwen_Tuned"],
                         "a fine-tune of the family is compared too; the same model twice isn't")
        # An edit: one that takes the image by itself, one that may take it (Fibo 2.0), and one in its own image2image.
        modes = {"id": "one_of_mode", "one_of": True, "choices": ["text2image", "inpaint", "image2image"],
                 "takes_by": {"text2image": {"min_images": 0, "max_images": 0}, "inpaint": {"min_images": 1, "max_images": 1},
                              "image2image": {"min_images": 1, "max_images": 1}}}
        edits = [entry("Qwen_edit", "qwen", []), entry("Fibo_edit", "fibo", []), entry("Krea_i2i", "krea2", [modes])]
        edits[0]["takes"].update(min_images=1, max_images=4)
        edits[1]["takes"].update(min_images=0, max_images=16)
        found = workflow_tests.variations("edit", edits, 1)
        self.assertEqual([(t["label"], t.get("options")) for t in found],
                         [("Qwen_edit", None), ("Fibo_edit", None), ("Krea_i2i", {"one_of_mode": "image2image"})], "not inpaint: it needs a part painted")
        values = [{key: t[key] for key in ("kind", "workflow", "label", "options") if key in t} for t in found]
        self.assertEqual(workflow_tests.in_env({workflow_tests.ENV: json.dumps(values)}), values)
        self.assertEqual(workflow_tests.shots({"prompt": "p"}, values, 7)[2]["workflow_test"]["options"], {"one_of_mode": "image2image"})
        self.assertEqual([t["label"] for t in workflow_tests.variations("t2i", entries, 0, {"workflow": "Krea2_B"})][0], "Krea2_B",
                         "the form's own workflow stands for its family")
        self.assertNotIn("Old_T2I", [t["label"] for t in workflow_tests.variations("t2i", entries, 0, retired={"Old_T2I"})],
                         "a retired workflow is left out, as the picker leaves it out")
        form = {"lora_strength_test": "1", "lora_style_test": "1", "lora_test_step": "1"}
        made = [(t["label"], t.get("lora_test")) for t in workflow_tests.variations("t2i", entries, 0, form)]
        self.assertEqual(len([1 for label, _ in made if label == "Krea2_A"]), 5, "a base, both LoRAs at both strengths")
        self.assertEqual([label for label, _ in made].count("Krea2_B"), 0)
        self.assertEqual([test for label, test in made if label == "Moss_T2I"][0], {"lora": "0"}, "Moss: its own, base first")
        self.assertEqual([test for label, test in made if label == "Qwen_T2I"], [None], "no LoRA: it runs once, as it is")
        values = [{"kind": "t2i", "workflow": f"/w/{label}.json", "label": label, **({"lora_test": test} if test else {})} for label, test in made]
        self.assertEqual(len(workflow_tests.in_env({workflow_tests.ENV: json.dumps(values)})), len(made), "a base is a valid image to run")
        self.assertEqual(workflow_tests.shots({"prompt": "p"}, values, 7)[0]["title"], "Krea2_A · No LoRA")

    def test_an_llm_comparison_queues_one_image_for_each_prompt_model(self):
        from core import llm_tests
        takes = {"min_images": 0, "max_images": 0, "size": True, "options": []}
        models = [{"id": "gemma-4-12b", "label": "Gemma 4 12B (vision)", "vision": True},
                  {"id": "qwen3-14b", "label": "Qwen3 14B (text only)", "vision": False}]
        form = {"prompt": "a lighthouse", "count": "15", "prompt_mode": "direct", "llm": "prompt_enhancer", "review": "1",
                "llm_test": "on", "local_model": "gemma-4-12b", "start_later": "1"}
        with (webapp.app.test_request_context("/generate/image", method="POST", data=form),
             mock.patch.object(image_panel, "chosen_workflow", return_value=({"COMFYUI_WORKFLOW": "/w/image_Krea2.json"}, takes, None)),
             mock.patch.object(image_panel.settings, "local_models", return_value=models),
             mock.patch.object(image_panel.planner, "llm_configured", return_value=True),
             mock.patch.object(image_panel, "run_queue", self.queue), mock.patch.object(webapp, "run_queue", self.queue),
             mock.patch.object(image_panel, "clean_inputs"), mock.patch.object(image_panel, "RunEta") as eta):
            eta.return_value.plan.return_value = {"total": 10}
            result = image_panel.generate.__wrapped__()
        self.assertTrue(result["ok"], result)
        item = self.queue.items[0]
        self.assertEqual([(test["llm"], test["label"]) for test in llm_tests.in_env(item["env"])],
                         [("gemini", "Gemini"), ("local", image_panel.settings.short_name("gemma-4-12b")), ("local", "Qwen3 14B")])
        argv = item["argv"]
        self.assertEqual(argv[argv.index("--count") + 1], "1")
        self.assertNotIn("--direct", argv, "written, whatever the prompt mode said")
        self.assertNotIn("--plan-only", argv, "nothing to read first")
        self.assertIn("--seed", argv, "one seed for all")
        self.assertTrue(item["label"].startswith("3 images"))
        self.assertIn("LLM test", item["detail"])
        # With an image, only those that can see it; and never beside a comparison that uses your prompt as written.
        with webapp.app.test_request_context("/", method="POST", data={"llm_test": "on"}), \
             mock.patch.object(image_panel.settings, "local_models", return_value=models), \
             mock.patch.object(image_panel.planner, "llm_configured", return_value=False):
            self.assertEqual([test["label"] for test in image_panel.compared_llms(webapp.request.form, 1)[0]], [image_panel.settings.short_name("gemma-4-12b")])
        self.assertIn("can't go with", image_panel.compared_llms({"llm_test": "on", "workflow_test_t2i": "on"}, 0)[1])

    def test_the_mode_chosen_decides_the_images_a_run_takes(self):
        # Krea-2's Mode: text2image by default takes none, image2image the one it starts from. The choice made is what counts.
        mode = {"id": "one_of_t2i", "kind": "choice", "label": "Mode", "default": "text2image", "one_of": True,
                "choices": ["text2image", "image2image"],
                "takes_by": {"text2image": {"min_images": 0, "max_images": 0}, "image2image": {"min_images": 1, "max_images": 1}}}
        takes = {"min_images": 0, "max_images": 0, "size": True, "options": [mode]}

        def generate(**fields):
            form = {"prompt": "a harbour", "count": "1", "prompt_mode": "direct", "start_later": "1", **fields}
            with (webapp.app.test_request_context("/generate/image", method="POST", data=form),
                 mock.patch.object(image_panel, "chosen_workflow", return_value=({}, takes, None)),
                 mock.patch.object(image_panel, "run_queue", self.queue), mock.patch.object(webapp, "run_queue", self.queue),
                 mock.patch.object(image_panel, "clean_inputs"), mock.patch.object(image_panel, "RunEta") as eta):
                eta.return_value.plan.return_value = {"total": 10}
                reply = image_panel.generate.__wrapped__()
            return reply[0] if isinstance(reply, tuple) else reply

        reply = generate(opt_one_of_t2i="image2image", image=(io.BytesIO(png_bytes()), "harbour.png"))
        self.assertTrue(reply["ok"], reply)
        self.assertIn("one_of_t2i=image2image", self.queue.items[-1]["argv"])
        self.assertIn("leave the image out", generate(opt_one_of_t2i="text2image", image=(io.BytesIO(png_bytes()), "harbour.png"))["error"])
        self.assertIn("choose one", generate(opt_one_of_t2i="image2image")["error"])

    def file_comparison(self, form, options):
        takes = {"min_images": 0, "max_images": 0, "size": True, "options": options}
        form = {"prompt": "same prompt", "count": "15", "seed": "0", "start_later": "1", **form}
        with (webapp.app.test_request_context("/generate/image", method="POST", data=form),
             mock.patch.object(image_panel, "chosen_workflow", return_value=({}, takes, None)),
             mock.patch.object(image_panel, "run_queue", self.queue), mock.patch.object(webapp, "run_queue", self.queue),
             mock.patch.object(image_panel, "clean_inputs"), mock.patch.object(image_panel, "RunEta") as eta):
            eta.return_value.plan.return_value = {"total": 10}
            reply = image_panel.generate.__wrapped__()
        return reply[0] if isinstance(reply, tuple) else reply

    FILE_OPTIONS = [{"id": "model_file", "kind": "choice", "label": "Model", "default": "a.safetensors", "model": True,
                     "choices": ["a.safetensors", "b.safetensors", "c.safetensors"]},
                    {"id": "vae_file", "kind": "choice", "label": "VAE", "default": "real.safetensors", "model": True,
                     "choices": ["real.safetensors", "qwen.safetensors"]}]

    def test_model_file_comparisons_run_every_combination_on_one_seed(self):
        from core import lora_tests
        result = self.file_comparison({"model_test": "1", "vae_test": "1"}, self.FILE_OPTIONS)
        self.assertTrue(result["ok"], result)
        item = self.queue.items[0]
        tests = lora_tests.in_env(item["env"])
        self.assertEqual(len(tests), 6, "each model with each VAE")
        self.assertIn({"model_file": "b.safetensors", "vae_file": "qwen.safetensors"}, tests)
        self.assertTrue(item["label"].startswith("6 images"))
        self.assertEqual(item["argv"][item["argv"].index("--seed") + 1], "0")
        self.assertIn("--direct", item["argv"], "your prompt as written, so only the files differ")
        self.assertIn(" · Model + VAE test", item["detail"])

    def test_model_file_comparison_takes_a_lora_comparison_in_each(self):
        from core import lora_tests, workflow_options
        loras = workflow_options.lora_options("0", "krea_a.safetensors", 1, ["krea_a.safetensors", "krea_b.safetensors"])
        result = self.file_comparison({"vae_test": "1", "lora_style_test": "1"}, self.FILE_OPTIONS + loras)
        self.assertTrue(result["ok"], result)
        tests = lora_tests.in_env(self.queue.items[0]["env"])
        self.assertEqual(len(tests), 4, "both LoRAs with both VAEs")
        self.assertEqual({(t["lora_name"], t["vae_file"]) for t in tests},
                         {(l, v) for l in ("krea_a.safetensors", "krea_b.safetensors") for v in ("real.safetensors", "qwen.safetensors")})
        self.assertIn("LoRA style + VAE test", self.queue.items[0]["detail"])

    def test_a_model_file_comparison_needs_files_to_compare_and_stays_small(self):
        result = self.file_comparison({"model_test": "1"}, [])
        self.assertIn("no other model", result["error"])
        # Up to as many as a set of your own prompt takes (50): 8 models with 8 VAEs is past it.
        many = [{**self.FILE_OPTIONS[0], "default": "m0.safetensors", "choices": [f"m{n}.safetensors" for n in range(8)]},
                {**self.FILE_OPTIONS[1], "default": "v0.safetensors", "choices": [f"v{n}.safetensors" for n in range(8)]}]
        self.assertIn("(up to 50)", self.file_comparison({"model_test": "1", "vae_test": "1"}, many)["error"])

    def test_model_file_comparison_images_say_what_they_ran(self):
        from core import file_tests, lora_tests
        tests = [{"model_file": "KREA\\krea2_turbo_fp8_scaled.safetensors", "vae_file": v}
                 for v in ("krea2RealVae_v10.safetensors", "qwen_image_vae.safetensors")]
        shots = lora_tests.shots({"prompt": "p", "title": "t"}, tests, 7)
        self.assertEqual(shots[1]["title"], "Model Krea-2 Turbo fp8 · VAE Qwen-Image", "short names: the model all ran said whole")
        self.assertEqual(lora_tests.shot_lora(shots[0], shots), "Model Krea-2 Turbo fp8 · VAE Krea2Real", "its pill: the files it ran")
        self.assertEqual(file_tests.tested(shots), [("vae", "VAEs: Krea2Real, Qwen-Image")], "the set: only what it compared")
        self.assertEqual(lora_tests.title_of({**shots[0], "title": "an old long title"}, shots), "Model Krea-2 Turbo fp8 · VAE Krea2Real",
                         "one made before: its title said as a new one's is")
        # Three Krea-2 Turbos: what they share said once, each by what tells it apart.
        from core import model_files
        names = ["Krea2_Turbo_convrot_int8mixed.safetensors", "krea2_turbo_fp8_scaled.safetensors", "krea2_turbo_int8_convrot.safetensors"]
        self.assertEqual(model_files.several("model", names), "Models: int8 mixed, fp8, int8")
        self.assertEqual(model_files.friendly("qwen3VL4BAbliteratedComfyui_v10_full_fp8.safetensors"), "Qwen3-VL 4B abliterated")
        self.assertEqual(lora_tests.in_env({lora_tests.ENV: json.dumps(tests)}), tests, "files alone are a comparison too")
        with self.assertRaises(ValueError):
            lora_tests.in_env({lora_tests.ENV: json.dumps([{"steps": "40"}])})

    def test_a_number_setting_left_empty_is_its_default(self):
        from werkzeug.datastructures import MultiDict
        options = [{"id": "one_of_x.denoise", "kind": "number", "label": "Denoise", "default": "0.6", "min": 0.2, "max": 1, "step": 0.02}]
        chosen, error = webapp.form_options(MultiDict({"opt_one_of_x.denoise": ""}), {"options": options})
        self.assertIsNone(error)
        self.assertEqual(chosen["one_of_x.denoise"], "0.6")

    def test_a_lora_strength_test_stops_at_the_top_of_its_range(self):
        from core import lora_tests, workflow_options
        known, unknown = "Moss_ultra_real_v2_SFW.safetensors", "krea_b.safetensors"
        options = workflow_options.lora_options("0", known, 1, [known, unknown])
        tests = lora_tests.variations({"lora_strength_test": "1", "lora_style_test": "1", "lora_test_step": "0.25"}, options)
        strengths = lambda name: [t["lora_strength"] for t in tests if t["lora_name"] == name]
        self.assertEqual(strengths(known), ["0.50", "0.75"], "its range is 0.5-0.8: from 0.5, short of 1")
        self.assertEqual(strengths(unknown)[-1], "2.00", "one with no range: up to 2, as before")
        # The author's range first (Settings' LoRA strength range), else ours; or ours first, when it says tested.
        asked = {"lora_strength_test": "1", "lora_style_test": "1", "lora_test_step": "0.25"}
        with mock.patch.dict(lora_tests.lora_hints.RANGES, {"krea_b": {"ours": "0.5-1.5", "author": "0.6-0.8"}}):
            tests = lora_tests.variations(asked, options)
            self.assertEqual(strengths(unknown), ["0.60"], "the author's 0.6-0.8: 0.85 is past it")
            tests = lora_tests.variations(asked, options, "tested")
            self.assertEqual(strengths(unknown), ["0.50", "0.75", "1.00", "1.25", "1.50"], "ours, 0.5-1.5")
        with mock.patch.dict(lora_tests.lora_hints.RANGES, {"krea_b": {"ours": "0.5-1.5", "author": None}}):
            tests = lora_tests.variations(asked, options)
            self.assertEqual(strengths(unknown)[-1], "1.50", "no author's range: ours")
        # An increment past a LoRA's range still tests it once, at the bottom of it.
        tests = lora_tests.variations({"lora_strength_test": "1", "lora_test_step": "1.5", "opt_lora_name": known}, options, True)
        self.assertEqual([t["lora_strength"] for t in tests], ["0.5"])

    def test_lora_image_comparison_pills_name_the_loras_tested(self):
        from types import SimpleNamespace
        from core import lora_tests, pills
        tests = [{"lora": "1", "lora_name": name, "lora_strength": strength}
                 for name in ("Krea2_a.safetensors", "Krea2_b.safetensors") for strength in ("0.5", "1.0", "2.0")]
        shots = lora_tests.shots({"prompt": "p", "title": "t"}, tests, 7)
        # A comparison's LoRAs aren't the set's pills (its test pill says it's one), nor is its own LoRA setting.
        state = SimpleNamespace(shots=shots, workflow="w.json", options={"lora": "1", "lora_name": "other.safetensors"})
        with mock.patch.object(pills.workflow_options, "loras_used", return_value=["other (1)"]) as used:
            self.assertEqual(pills.image_loras(state), [])
            used.assert_not_called()
            from core import test_names
            self.assertEqual(test_names.of_shots(shots), "LoRA style and strength test")
            self.assertEqual(lora_tests.shot_lora(shots[1]), "a (1)", "each image: its own LoRA and strength")
            self.assertIsNone(lora_tests.shot_lora({"prompt": "p"}))
            state.shots = [{"prompt": "p"}]
            self.assertEqual(pills.image_loras(state), ["other (1)"], "a set that isn't a comparison: its workflow's")

    def test_lora_video_comparisons_queue_complete_videos_with_one_seed(self):
        from core import workflow_options
        options = workflow_options.lora_options("0", "krea_a.safetensors", 1, ["krea_a.safetensors", "krea_b.safetensors"])
        options.append({"id": "additional_loras", "kind": "lora_stack", "default": "[]",
                        "choices": ["krea_a.safetensors", "krea_b.safetensors"], "min": -2, "max": 2})
        takes = {"min_images": 0, "max_images": 0, "max_videos": 0, "max_audios": 0, "options": options}
        stack = json.dumps([{"on": True, "name": "krea_b.safetensors", "strength": "0.5"}])
        form = {"prompt": "same prompt", "duration": "10", "lora_strength_test": "1", "lora_style_test": "1",
                "lora_test_step": "1", "seed": "0", "opt_additional_loras": stack, "start_later": "1"}
        with (webapp.app.test_request_context("/generate/video", method="POST", data=form),
             mock.patch.object(video_panel, "chosen_workflow", return_value=({}, takes, None)),
             mock.patch.object(video_panel, "run_queue", self.queue), mock.patch.object(webapp, "run_queue", self.queue),
             mock.patch.object(video_panel, "clean_inputs"), mock.patch.object(video_panel, "workflow_model", return_value=None),
             mock.patch.object(video_panel, "RunEta") as eta):
            eta.return_value.plan.return_value = {"total": 10}
            result = video_panel.generate.__wrapped__()
        self.assertEqual(result["queued_count"], 4)
        self.assertEqual(len(self.queue.items), 4)
        expected = [(name, strength) for name in ["krea_a.safetensors", "krea_b.safetensors"] for strength in ["1", "2"]]
        actual = []
        for item in self.queue.items:
            argv = item["argv"]
            self.assertEqual(argv[argv.index("--seed") + 1], "0")
            self.assertEqual(argv[argv.index("--duration") + 1], "10")
            self.assertIn("--direct", argv)
            values = json.loads(item["env"]["COMFYUI_OPTIONS"])
            actual.append((values["lora_name"], values["lora_strength"]))
            self.assertEqual(values["additional_loras"], stack)
            self.assertEqual(item["form"]["lora_style_test"], ["0"])
        self.assertEqual(actual, expected)
        self.job.start.assert_not_called()

    def test_cleanup_blocks_generation_and_failure_holds_the_queue(self):
        from core import comfy_memory
        entered, finish = threading.Event(), threading.Event()

        def delayed(url):
            entered.set()
            if not finish.wait(3):
                raise RuntimeError("test cleanup timeout")
            raise RuntimeError("cleanup did not complete")

        with mock.patch.object(comfyui, "_comfy_freeing", False), \
             mock.patch.object(webapp.run_queue, "held", False), \
             mock.patch.object(webapp.run_queue, "_save"), \
             mock.patch.object(webapp.job, "log") as log, \
             mock.patch.object(comfy_memory, "release", side_effect=delayed):
            comfyui._comfy_freeing = True
            worker = threading.Thread(target=comfyui.free_comfyui)
            worker.start()
            try:
                self.assertTrue(entered.wait(2))
                self.assertTrue(webapp.run_queue.blocked())
                self.assertTrue(webapp.restart_blocked())
            finally:
                finish.set()
                worker.join(3)
            self.assertFalse(worker.is_alive())
            self.assertFalse(comfyui._comfy_freeing)
            self.assertTrue(webapp.run_queue.held)
            self.assertIn("cleanup did not complete", log.call_args.args[0])

    def test_a_restart_after_stop_waits_for_comfyuis_cleanup_only_if_the_queue_would_go_on(self):
        # Stopped, the queue is on hold: ComfyUI clearing its memory (minutes, at worst) cuts nothing short.
        with mock.patch.object(comfyui, "_comfy_freeing", True), mock.patch.object(webapp.job, "process", None),                 mock.patch.object(webapp.run_queue, "items", []), mock.patch.object(webapp.run_queue, "held", True):
            self.assertEqual(webapp.restart_blocked(), "")
            webapp.run_queue.held = False
            self.assertIn("ComfyUI is clearing its memory", webapp.restart_blocked(), "the next job would start without it")
            response = webapp.app.test_client().post("/restart/panel", json={})
            self.assertEqual(response.status_code, 409)
            self.assertIn("ComfyUI is clearing its memory", response.get_json()["error"], "says what it waits for")

    def test_cleanup_cut_off_by_a_restart_does_not_hold_the_queue(self):
        """An aimdo retry restarts ComfyUI while the cleanup waits: the connection drops, and the queue keeps going."""
        from core import comfy_memory
        with mock.patch.object(comfyui, "_comfy_freeing", True), \
             mock.patch.object(comfyui, "_comfy_restarting", True), \
             mock.patch.object(webapp.run_queue, "held", False), \
             mock.patch.object(webapp.run_queue, "_save") as save, \
             mock.patch.object(webapp.job, "log") as log, \
             mock.patch.object(comfy_memory, "release", side_effect=RuntimeError(
                 "Could not verify ComfyUI memory cleanup: ('Connection aborted.', ConnectionResetError(10054))")):
            comfyui.free_comfyui()
            self.assertFalse(webapp.run_queue.held)
            save.assert_not_called()
            self.assertFalse(comfyui._comfy_freeing)
            self.assertIn("restarting", log.call_args.args[0])

    def setUp(self):
        self.job = types.SimpleNamespace(idle=True, running=False, closed=False, batches=False,
                                         start=mock.Mock(return_value=True), log=mock.Mock())
        self.queue = jobs.JobQueue(self.job, prepare=lambda item: None)
        watcher = mock.patch.object(self.queue, "_ensure_watcher")
        watcher.start()
        self.addCleanup(watcher.stop)

    def add(self, label, **fields):
        item = {"label": label, "argv": [label]}
        with webapp.app.test_request_context("/generate/video", method="POST", data=fields):
            queued = self.queue.add(item)
        return item, queued

    def test_idle_top_waits_and_generate_starts_directly(self):
        pending, _ = self.add("pending", start_later="1")
        first, queued = self.add("first", queue_top="1")
        self.assertTrue(queued)
        self.assertTrue(self.queue.held)
        self.queue._advance()
        self.job.start.assert_not_called()
        self.assertEqual(self.queue.items, [first, pending])

        direct, queued = self.add("direct")
        self.assertFalse(queued)
        self.assertIs(self.queue.current, direct)
        self.assertEqual(self.queue.items, [first, pending])
        self.assertTrue(self.queue.held)

    def test_idle_top_in_empty_queue_waits_until_resumed(self):
        top, queued = self.add("top", queue_top="1")
        self.assertTrue(queued)
        self.queue._advance()
        self.job.start.assert_not_called()
        self.queue.held = False
        self.queue._advance()
        self.assertIs(self.queue.current, top)

    def test_top_waits_while_finished_job_is_still_draining(self):
        self.job.idle = False
        top, queued = self.add("top", queue_top="1")
        self.assertTrue(queued)
        self.assertTrue(self.queue.held)
        self.job.idle = True
        self.queue._advance()
        self.assertEqual(self.queue.items, [top])
        self.job.start.assert_not_called()

    def test_top_while_running_is_next_without_pausing_queue(self):
        self.job.idle, self.job.running = False, True
        first, _ = self.add("first")
        top, queued = self.add("top", queue_top="1")
        self.assertTrue(queued)
        self.assertFalse(self.queue.held)
        self.assertEqual(self.queue.items, [top, first])
        self.job.idle, self.job.running = True, False
        self.queue._advance()
        self.assertIs(self.queue.current, top)

    def test_idle_top_of_reopened_continuation_stays_queued(self):
        old, _ = self.add("old", start_later="1")
        old["pipeline"], old["edit_token"] = "video", "token"
        item = {"pipeline": "video", "label": "new", "argv": ["new"]}
        with webapp.app.test_request_context("/generate/video", method="POST",
                                             data={"queue_top": "1", "queue_edit_id": str(old["id"]),
                                                   "queue_edit_token": "token"}):
            self.assertTrue(self.queue.add(item))
        self.queue._advance()
        self.assertEqual(self.queue.items, [item])
        self.assertTrue(self.queue.held)
        self.job.start.assert_not_called()


class VideoMetadataTest(unittest.TestCase):
    def test_probe_is_nonblocking_and_invalidates_changed_files(self):
        started = threading.Event()
        release = threading.Event()
        metadata = {"resolution": "640x360", "duration": 3.0}

        def probe(path):
            started.set()
            if not release.wait(5):
                raise TimeoutError("test probe was not released")
            return metadata

        webapp._video_metadata_task.cache_clear()
        with mock.patch.object(webapp, "_read_video_file_metadata", side_effect=probe) as reader:
            try:
                self.assertEqual(webapp.video_file_metadata("film.mp4", 1, 10),
                                 {"resolution": None, "duration": None})
                self.assertTrue(started.wait(2))
                self.assertEqual(webapp.video_file_metadata("film.mp4", 1, 10),
                                 {"resolution": None, "duration": None})
                release.set()
                webapp._video_metadata_task("film.mp4", 1, 10).result(timeout=5)
                self.assertEqual(webapp.video_file_metadata("film.mp4", 1, 10), metadata)
                webapp.video_file_metadata("film.mp4", 2, 10)
                webapp._video_metadata_task("film.mp4", 2, 10).result(timeout=5)
                self.assertEqual(reader.call_count, 2)
            finally:
                release.set()
                webapp._video_metadata_task.cache_clear()

    def test_probe_failure_is_logged(self):
        with mock.patch.object(webapp.subprocess, "run", side_effect=subprocess.TimeoutExpired("ffprobe", 10)):
            with self.assertLogs(webapp.app.logger, level="WARNING") as logs:
                metadata = webapp._read_video_file_metadata("broken.mp4")
        self.assertEqual(metadata, {"resolution": None, "duration": None})
        self.assertIn("broken.mp4", logs.output[0])


class OutputH3MetadataTest(unittest.TestCase):
    def test_video_captions_include_saved_openh3_settings(self):
        state = types.SimpleNamespace(id="run_1", brief="Brief", direct=False, workflow="h3.json", options={}, llm="local",
                                      h3_mode="review", h3_creativity="bold", connection_mode="infinite", start="image", final=None)
        with mock.patch.object(video_panel, "saved_runs", return_value=[{"id": "run_1", "label": "Film", "pipeline": "video"}]), \
             mock.patch.object(video_panel, "films_of_runs", return_value={"film.mp4": state}), \
             mock.patch.object(video_panel, "run_of_film", return_value="run_1"), \
             mock.patch.object(video_panel.workflow_options, "loras_used", return_value=[]):
            caption = video_panel.captions()("film.mp4")
        self.assertEqual((caption["h3_mode"], caption["h3_creativity"], caption["connection"]), ("review", "bold", "infinite"))

    def test_upscaled_video_inherits_source_run_metadata(self):
        state = types.SimpleNamespace(id="run_20261107_120000", title="Film", brief="Brief", direct=False, workflow="h3.json", options={"lora": "1"}, llm="local",
                                      h3_mode="review", h3_creativity="bold", connection_mode=None, start="chain", final=None)
        with tempfile.TemporaryDirectory() as temp, \
             mock.patch.object(video_panel, "saved_runs", return_value=[{"id": state.id, "label": "Film", "pipeline": "video"}]), \
             mock.patch.object(video_panel, "films_of_runs", return_value={"film.mp4": state}), \
             mock.patch.object(video_panel.workflow_options, "loras_used", return_value=["LoRA A"]), \
             mock.patch.dict(webapp.FOLDERS, {"video": temp}), \
             mock.patch.object(paths, "OUTPUT_DIR", temp), \
             mock.patch.object(webapp, "video_file_metadata", side_effect=lambda path, *_: {
                 "resolution": "2048x1024" if "upscaled" in path else "1024x512", "duration": 12}):
            for name in ("film.mp4", "film_upscaled.mp4", "film_upscaled_2.mp4", "film_upscaled_upscaled.mp4", "unknown.mp4"):
                with open(os.path.join(temp, name), "wb") as file:
                    file.write(b"video")
            listed = {item["name"]: item for item in webapp.list_videos("video")}
        original = listed["film.mp4"]
        for name in ("film_upscaled.mp4", "film_upscaled_2.mp4", "film_upscaled_upscaled.mp4"):
            item = listed[name]
            for key in ("run", "title", "model", "llm", "loras", "h3_mode", "h3_creativity", "connection"):
                self.assertEqual(item[key], original[key], (name, key))
            self.assertEqual(item["resolution"], "2048x1024")
            # Every pill of the film it came from, in the same place, and its own upscale besides.
            own = lambda listed_item: [(pill["kind"], pill["text"]) for pill in listed_item["pills"] if pill["kind"] != "upscale"]
            self.assertEqual(own(item), own(original), name)
            self.assertIn(("upscale", "Upscaled: RTX VSR"), [(pill["kind"], pill["text"]) for pill in item["pills"]])
        self.assertIn(("mode", "I2V"), [(pill["kind"], pill["text"]) for pill in original["pills"]])
        self.assertEqual(original["connection"], "chain")
        self.assertIsNone(listed["unknown.mp4"]["model"])

    def test_upscale_metadata_survives_original_deletion_and_repeat_upscale(self):
        state = types.SimpleNamespace(id="run_20261107_120000", title="Film", brief="Brief", direct=False, workflow="h3.json", options={},
                                      llm="local", h3_mode="render", h3_creativity="bold", connection_mode="director", start="image")
        with tempfile.TemporaryDirectory() as temp, \
             mock.patch.object(paths, "OUTPUT_DIR", temp), \
             mock.patch.dict(webapp.FOLDERS, {"video": temp}), \
             mock.patch.object(video_panel, "films_of_runs", return_value={"film.mp4": state}) as films, \
             mock.patch.object(video_panel, "saved_runs", return_value=[{"id": state.id, "label": "Film", "pipeline": "video"}]) as runs, \
             mock.patch.object(video_panel.workflow_options, "loras_used", return_value=["LoRA A"]), \
             mock.patch.object(video_panel, "busy_runs", return_value=set()), \
             mock.patch.object(video_panel.RunState, "load", return_value=None), \
             mock.patch.object(webapp, "video_file_metadata", return_value={"resolution": "2048x1024", "duration": 12}):
            source = os.path.join(temp, "film.mp4")
            upscale = os.path.join(temp, "film_upscaled.mp4")
            for path in (source, upscale):
                with open(path, "wb") as file:
                    file.write(b"video")
            self.assertTrue(video_panel.delete_video("video", source)["ok"])
            self.assertTrue(os.path.isfile(output_metadata.sidecar(upscale)), "deletion backfills an old upscale")
            films.return_value = {}
            runs.return_value = []
            listed = webapp.list_videos("video")[0]
            self.assertEqual((listed["title"], listed["model"], listed["llm"], listed["loras"]),
                             ("Film", "h3", "local", ["LoRA A"]))
            self.assertEqual((listed["h3_mode"], listed["h3_creativity"], listed["run"]), ("render", "bold", None))
            self.assertEqual(listed["connection"], "director", "kept in the upscale's own metadata")
            self.assertIn(("mode", "I2V"), [(pill["kind"], pill["text"]) for pill in listed["pills"]],
                          "every pill kept beside it, the run gone")

            client = mock.Mock()
            client.upload.return_value = "input.mp4"
            client._run.return_value = {"outputs": {}}
            def download(entry, stem, extensions, description):
                path = stem + ".mp4"
                with open(path, "wb") as file:
                    file.write(b"new video")
                return path
            client._download.side_effect = download
            with mock.patch.object(video_upscale, "probe", return_value=(1024, 512, 12)):
                new_path = video_upscale.upscale(upscale, client)
            self.assertEqual(output_metadata.read(new_path), output_metadata.read(upscale))
            self.assertTrue(video_panel.delete_video("video", upscale)["ok"])
            self.assertFalse(os.path.exists(output_metadata.sidecar(upscale)))
            remaining = webapp.list_videos("video")[0]
            self.assertEqual((remaining["title"], remaining["llm"], remaining["loras"]), ("Film", "local", ["LoRA A"]))

    def test_upscale_metadata_error_prevents_original_deletion(self):
        state = types.SimpleNamespace(id="run_20261107_120000", title="Film", brief="Brief", direct=False, workflow=None, options={},
                                      llm="local", h3_mode="off", h3_creativity="balanced", connection_mode=None, start="image", final=None)
        with tempfile.TemporaryDirectory() as temp, \
             mock.patch.object(paths, "OUTPUT_DIR", temp), \
             mock.patch.object(video_panel, "films_of_runs", return_value={"film.mp4": state}), \
             mock.patch.object(video_panel, "busy_runs", return_value=set()), \
             mock.patch.object(output_metadata, "write", side_effect=OSError("disk full")):
            source = os.path.join(temp, "film.mp4")
            for path in (source, os.path.join(temp, "film_upscaled.mp4")):
                with open(path, "wb") as file:
                    file.write(b"video")
            with self.assertRaisesRegex(OSError, "disk full"):
                video_panel.delete_video("video", source)
            self.assertTrue(os.path.exists(source))

    def test_new_upscale_saves_snapshot_before_original_run_is_removed(self):
        state = types.SimpleNamespace(id="run_20261107_120000", title="Film", brief="Brief", direct=False, workflow="h3.json",
                                      options={}, llm="local", h3_mode="review", h3_creativity="bold", connection_mode=None, start="chain", final=None)
        with tempfile.TemporaryDirectory() as temp, \
             mock.patch.object(output_metadata, "films_of_runs", return_value={"film.mp4": state}) as films, \
             mock.patch.object(output_metadata.workflow_options, "loras_used", return_value=["LoRA A"]), \
             mock.patch.object(video_upscale, "probe", return_value=(1024, 512, 12)):
            source = os.path.join(temp, "film.mp4")
            with open(source, "wb") as file:
                file.write(b"video")
            client = mock.Mock()
            client.upload.return_value = "input.mp4"
            client._run.return_value = {"outputs": {}}
            def download(entry, stem, extensions, description):
                path = stem + ".mp4"
                with open(path, "wb") as file:
                    file.write(b"upscaled")
                return path
            client._download.side_effect = download
            made = video_upscale.upscale(source, client)
            films.return_value = {}
            os.remove(source)
            metadata = output_metadata.resolve(made)
            self.assertEqual((metadata["title"], metadata["model"], metadata["llm"], metadata["loras"]),
                             ("Film", "h3", "local", ["LoRA A"]))
            self.assertEqual((metadata["h3_mode"], metadata["h3_creativity"]), ("review", "bold"))

    def test_shorts_history_keeps_openh3_only_when_enabled(self):
        with tempfile.TemporaryDirectory() as temp, \
             mock.patch.object(topic_history, "TOPIC_HISTORY_PATH", os.path.join(temp, "history.jsonl")):
            topic_history.record_successful_topic("Topic", "film.mp4", h3_mode="render", h3_creativity="extreme")
            topic_history.record_successful_topic("Other", "plain.mp4", h3_mode="off", h3_creativity="balanced")
            history = topic_history.read_history()
            self.assertEqual((history[0]["h3_mode"], history[0]["h3_creativity"]), ("render", "extreme"))
            self.assertNotIn("h3_mode", history[1])
            caption = shorts_panel.captions()
            self.assertEqual((caption("film.mp4")["h3_mode"], caption("film.mp4")["h3_creativity"]), ("render", "extreme"))
            self.assertIsNone(caption("plain.mp4")["h3_mode"])


class UnreadableRunTest(unittest.TestCase):
    def setUp(self):
        from pipelines.image import paths as image_paths, run_state as image_state
        self.image_state = image_state
        self.temp = tempfile.TemporaryDirectory()
        patcher = mock.patch.object(image_paths, "RUNS_DIR", os.path.join(self.temp.name, "runs"))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(lambda: (self.temp.cleanup(), image_state.list_runs()))
        self.run_id = "image_20990101_120000"
        self.folder = os.path.join(image_paths.RUNS_DIR, self.run_id)
        os.makedirs(self.folder)
        self.checkpoint = os.path.join(self.folder, "state.json")
        with open(self.checkpoint, "wb") as file:
            file.write(b"\x00")
        with open(os.path.join(self.folder, "input.png"), "wb") as file:
            file.write(b"input")
        self.output = os.path.join(self.temp.name, "output.png")
        with open(self.output, "wb") as file:
            file.write(b"output")
        image_state.list_runs()
        self.client = webapp.app.test_client()

    def delete(self):
        return self.client.post(f"/runs/{self.run_id}/discard-unreadable")

    def test_delete_unreadable_run_folder_preserves_other_output(self):
        with mock.patch.object(webapp, "busy_runs", return_value=set()), mock.patch.dict(os.environ, {"APP_PASSWORD": ""}):
            self.assertTrue(self.delete().get_json()["ok"])
        self.assertFalse(os.path.exists(self.folder))
        self.assertTrue(os.path.exists(self.output))
        self.image_state.list_runs()
        self.assertNotIn(self.checkpoint, [error["path"] for error in webapp.catalogue_errors()])

    def test_busy_or_repaired_checkpoint_cannot_be_deleted(self):
        with mock.patch.dict(os.environ, {"APP_PASSWORD": ""}):
            with mock.patch.object(webapp, "busy_runs", return_value={self.run_id}):
                self.assertEqual(self.delete().status_code, 409)
            repaired = self.image_state.RunState.new("brief", 1, True, 64, 64)
            repaired.id = self.run_id
            repaired.save()
            with mock.patch.object(webapp, "busy_runs", return_value=set()):
                self.assertEqual(self.delete().status_code, 409)
        self.assertTrue(os.path.exists(self.checkpoint))

    def test_unknown_run_and_reparse_folder_are_rejected(self):
        with mock.patch.dict(os.environ, {"APP_PASSWORD": ""}), mock.patch.object(webapp, "busy_runs", return_value=set()):
            self.assertEqual(self.client.post("/runs/image_20990101_120001/discard-unreadable").status_code, 404)
            info = types.SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
            with mock.patch.object(webapp.os, "lstat", return_value=info):
                self.assertEqual(self.delete().status_code, 409)
        self.assertTrue(os.path.exists(self.checkpoint))




class InstallTest(unittest.TestCase):
    """The panel as a phone app: what the browser fetches to install it opens without signing in."""

    def setUp(self):
        patcher = mock.patch.dict(os.environ, {"APP_PASSWORD": "open sesame"})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = webapp.app.test_client()

    def test_the_manifest_opens_without_signing_in(self):
        reply = self.client.get("/manifest.webmanifest")
        self.assertEqual((reply.status_code, reply.mimetype), (200, "application/manifest+json"))
        body = reply.get_json(force=True)
        self.assertEqual((body["start_url"], body["scope"], body["display"]), ("/", "/", "standalone"))
        self.assertEqual({icon["purpose"] for icon in body["icons"]}, {"any", "maskable", "monochrome"})
        self.assertIn("512x512", {icon["sizes"] for icon in body["icons"]}, "Android wants a 512 icon to install")
        for icon in body["icons"]:
            with self.client.get(icon["src"]) as reply:
                self.assertEqual(reply.status_code, 200, icon["src"])
        self.assertEqual([s["url"] for s in body["shortcuts"]], ["/shorts", "/video", "/image"])

    def test_the_manifest_takes_the_themes_colours(self):
        with mock.patch.object(webapp.settings, "load", return_value={**webapp.settings.DEFAULTS, "theme": "nord"}):
            body = self.client.get("/manifest.webmanifest").get_json(force=True)
        self.assertEqual((body["background_color"], body["theme_color"]), (webapp.settings.THEMES["nord"][1],) * 2)

    def test_the_service_worker_is_at_the_root_and_never_kept(self):
        reply = self.client.get("/sw.js")
        self.assertEqual((reply.status_code, reply.mimetype), (200, "text/javascript"))
        self.assertEqual(reply.headers["Cache-Control"], "no-cache")
        # Each notification brings its own icon: without one, Chrome on Android draws the address's first letter.
        icon = re.search(r"const ICON = '([^']+)'", reply.get_data(as_text=True)).group(1)
        reply.close()
        with self.client.get(icon) as found:
            self.assertEqual(found.status_code, 200, icon)
        offline = self.client.get("/offline")
        self.assertEqual(offline.status_code, 200)
        page = offline.get_data(as_text=True)
        offline.close()
        self.assertIn("can't be reached", page)
        self.assertIn('id="retry"', page)
        self.assertIn("fetch('/manifest.webmanifest', { cache: 'no-store'", page, "tries what answers without signing in")
        self.assertIn("location.reload()", page, "then the page that was asked for, not the home page")
        self.assertIn("intent:#Intent;package=com.tailscale.ipn;", page, "opens the Tailscale app")
        self.assertIn("addEventListener('visibilitychange'", page, "back from Tailscale, it tries by itself")

    def test_the_sign_in_page_is_installable_too(self):
        page = self.client.get("/login").get_data(as_text=True)
        self.assertIn('<link rel="manifest" href="/manifest.webmanifest">', page)
        self.assertRegex(page, r'<script defer src="/static/install\.js(\?v=\d+)?"></script>')
        self.assertIn('<meta name="theme-color" content="#0e0f13">', page)


class PanelTest(unittest.TestCase):
    def setUp(self):
        closing = mock.patch.object(webapp, "_panel_closing", False)
        closing.start()
        self.addCleanup(closing.stop)
        self.temp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.temp, ignore_errors=True)
        timing_path = mock.patch.object(webapp, "PROMPT_WRITER_TIMINGS", os.path.join(self.temp, "writer_timings.json"))
        timing_path.start()
        self.addCleanup(timing_path.stop)
        self.comfy = fake_comfy(self.temp)
        self.addCleanup(close, self.comfy)
        self.llm = fake_gemini()
        self.addCleanup(close, self.llm)
        patcher = mock.patch.dict(os.environ, {
            "COMFYUI_URL": self.comfy.url, **gemini_env(self.llm)})
        patcher.start()
        self.addCleanup(patcher.stop)
        comfyui._comfyui_cache["at"] = 0.0
        webapp._runs_cache["at"] = 0.0
        webapp._saved_workflows_cache["at"] = 0.0
        # The fake renders instantly, which would otherwise teach the ETA that all renders do.
        if os.path.exists(webapp.VIDEO_TIMINGS):
            os.remove(webapp.VIDEO_TIMINGS)
        self.client = webapp.app.test_client()
        self.addCleanup(self.clear_everything)

    def clear_everything(self):
        webapp.run_queue.hold()
        webapp.stop_run()
        self.wait_idle()
        errors = {lane: queue.persistence_error for lane, queue in webapp.QUEUES.items() if queue.persistence_error}
        for queue in webapp.QUEUES.values():
            # Reported below, but reset so one test's broken queue doesn't fail every later one.
            queue.items, queue.held, queue.results, queue.persistence_error = [], False, [], None
            queue._save()
        for folder in (paths.RUNS_DIR, paths.OUTPUT_DIR, paths.INPUTS_DIR):
            shutil.rmtree(folder, ignore_errors=True)
        self.assertEqual(errors, {}, "the test left a queue unable to save")

    def queue_id(self):
        """A job number from the queue itself: a made-up one could match a real job already in Finished."""
        with webapp.run_queue.lock:
            webapp.run_queue.next_id += 1
            return webapp.run_queue.next_id - 1

    def wait_until(self, condition, what, timeout=90):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if condition():
                return
            time.sleep(0.05)
        self.fail(f"Timed out waiting for {what}. Log: {[l['text'] for l in webapp.job.lines][-15:]}")

    def wait_idle(self):
        def idle():
            webapp.run_queue.pending()
            # A job waiting its turn counts too (an automatic retry while ComfyUI is cleared), unless the queue is held.
            waiting = not webapp.run_queue.held and any(not item.get("later") for item in webapp.run_queue.items)
            return webapp.job.idle and not webapp.run_queue.current and not waiting
        self.wait_until(idle, "the job to end")

    def generate(self, **fields):
        form = {"prompt": "a storm rolls in", "duration": "60", "llm": "gemini", "size": "64x64",
                "image": (io.BytesIO(png_bytes()), "harbour.png"), **fields}
        return self.client.post("/generate/video", data={k: v for k, v in form.items() if v is not None},
                                content_type="multipart/form-data")

    def status(self):
        webapp._runs_cache["at"] = 0.0
        reply = self.client.get("/api/status")
        # A status the panel couldn't build says so here, rather than as "None is not subscriptable" further on.
        self.assertEqual(reply.status_code, 200, reply.get_data(as_text=True)[-1500:])
        return reply.get_json()

    def only_run(self):
        runs = list_runs()
        self.assertEqual(len(runs), 1)
        return runs[0]

    def texts_rendered(self):
        return [p["prompt"]["121"]["inputs"]["text"] for p in self.comfy.prompts]

    def test_status_sends_only_the_log_lines_the_page_does_not_have(self):
        lines = [{"n": n, "t": "12:00:00", "k": "", "text": f"line {n}"} for n in range(10, 15)]
        with mock.patch.object(webapp.job, "lines", lines):
            whole = self.client.get("/api/status").get_json()
            self.assertFalse(whole["log_delta"])
            self.assertEqual([line["n"] for line in whole["lines"]], [10, 11, 12, 13, 14])
            # From the last line the page has, that one again: its ETA can be added just after it is logged.
            since = self.client.get("/api/status?log_after=12").get_json()
            self.assertTrue(since["log_delta"])
            self.assertEqual([line["n"] for line in since["lines"]], [12, 13, 14])
            self.assertEqual(since["log_first"], 10)
            # A line the panel no longer has (a new job started a new log): the whole log again.
            gone = self.client.get("/api/status?log_after=3").get_json()
            self.assertFalse(gone["log_delta"])
            self.assertEqual(len(gone["lines"]), 5)

    def test_a_queued_job_says_how_it_is_upscaled(self):
        upscale = jobs.item_upscale
        image = {"pipeline": "image", "argv": ["--count", "2", "--option", "image_upscale=SeedVR2", "--option", "image_upscale_denoise=0.1"]}
        self.assertEqual(upscale(image), "SeedVR2, denoise 0.1")
        self.assertEqual(jobs.run_facts(image)["upscale"], "SeedVR2, denoise 0.1", "in the facts the queue and Pending show")
        self.assertIsNone(upscale({"pipeline": "image", "argv": ["--option", "image_upscale=" + webapp.workflow_options.NO_IMAGE_UPSCALE]}))
        film = {"pipeline": "video", "argv": [], "env": {"COMFYUI_OPTIONS": json.dumps({"latent_upscale": "Fast", "latent_upscale_mp": "1.5"})}}
        self.assertEqual(upscale(film), "Latent, Fast, 1.5 MP")
        self.assertIsNone(upscale({"pipeline": "video", "env": {"COMFYUI_OPTIONS": json.dumps({"latent_upscale": "Off"})}}))
        self.assertNotIn("upscale", jobs.run_facts({"pipeline": "shorts", "argv": []}))
        # A continuation carries no options of its own: its saved run's.
        state = types.SimpleNamespace(options={"image_upscale": "UltraSharp"})
        with mock.patch.object(webapp.PIPELINES["image"], "load_run", return_value=state):
            self.assertEqual(upscale({"pipeline": "image", "argv": ["--resume", "image_1"], "resume": "image_1"}), "UltraSharp")
        self.assertIsNone(upscale({"pipeline": "image", "argv": ["-m", "pipelines.image.upscale", "--scale", "2"]}),
                          "an upscale job says so itself")

    def test_the_next_job_in_the_queue_starts_the_log_as_a_new_run(self):
        line = jobs.new_run_line
        self.assertEqual(line({"label": "20 images: An elf archer", "detail": "20 images · from text"}),
                         "===== New run, 20 images ===== An elf archer")
        self.assertEqual(line({"label": "Midnight Desires", "detail": "1:00 film · local"}),
                         "===== New run, 1:00 film ===== Midnight Desires")
        self.assertEqual(line({"label": "Midnight Desires", "detail": "Continue"}), "===== New run ===== Midnight Desires")
        self.assertEqual(line({"label": "3 videos", "detail": "en-GB"}), "===== New run, 3 videos =====")

    def test_outputs_catalogue_is_worked_out_as_the_panel_starts(self):
        # Left to the first status, a page opened just after a start waited longer than it waits for an answer.
        self.assertIn(page_status.warm_output_catalogue, webapp.STARTUP_HOOKS)
        started = []
        with mock.patch.object(page_status, "_catalogue_cache") as cache,                 mock.patch.object(page_status.threading, "Thread", side_effect=lambda target, **kw: mock.Mock(start=lambda: started.append(target))):
            page_status.warm_output_catalogue()
            self.assertEqual(len(started), 1, "in the background: the panel starts listening at once")
            cache.get.assert_not_called()
            started[0]()
            cache.get.assert_called_once_with(page_status._scan_output_catalogue)

    def test_the_status_stream_pushes_a_change_at_once_with_only_what_is_new(self):
        lines = [{"n": n, "t": "12:00:00", "k": "", "text": f"line {n}"} for n in range(1, 4)]
        # The job's own count goes on from the lines it has, as it would.
        with mock.patch.object(webapp.job, "lines", lines), mock.patch.object(webapp.job, "seq", 3), \
                mock.patch.object(page_status, "STREAM_EVERY", 30), mock.patch.object(page_status, "STREAM_GATHER", 0):
            response = self.client.get("/api/status/stream?catalogue_revision=", buffered=False)
            self.assertEqual(response.mimetype, "text/event-stream")
            self.assertNotIn("Content-Encoding", response.headers)
            chunks = response.iter_encoded()
            self.assertEqual(next(chunks), b"retry: 2000\n\n")
            first = json.loads(next(chunks).decode("utf-8").removeprefix("data: "))
            self.assertIn("image_sets", first, "the Output catalogue the first time")
            self.assertEqual([line["n"] for line in first["lines"]], [1, 2, 3])
            started = time.monotonic()
            threading.Timer(0.3, webapp.job.log, args=("a new line",)).start()
            # Anything else changing sends an update too; the one with the new line comes as soon as it is logged.
            for _ in range(20):
                second = json.loads(next(chunks).decode("utf-8").removeprefix("data: "))
                if any(line["text"] == "a new line" for line in second["lines"]):
                    break
            self.assertLess(time.monotonic() - started, 5, "sent on the change, not after STREAM_EVERY")
            self.assertTrue(second["log_delta"])
            self.assertEqual([line["text"] for line in second["lines"]], ["line 3", "a new line"])
            self.assertNotIn("image_sets", second, "the catalogue only again when it changes")
            response.close()

    def test_a_large_status_is_gzipped_for_a_browser_that_takes_it(self):
        lines = [{"n": n, "t": "12:00:00", "k": "", "text": "x" * 100} for n in range(100)]
        with mock.patch.object(webapp.job, "lines", lines):
            zipped = self.client.get("/api/status", headers={"Accept-Encoding": "gzip, deflate"})
            plain = self.client.get("/api/status")
        self.assertEqual(zipped.headers.get("Content-Encoding"), "gzip")
        self.assertEqual(json.loads(gzip.decompress(zipped.data))["lines"], lines)
        self.assertNotIn("Content-Encoding", plain.headers)
        self.assertEqual(plain.get_json()["lines"], lines)

    def test_the_status_stream_is_one_gzip_stream_flushed_at_each_update(self):
        with mock.patch.object(page_status, "STREAM_EVERY", 30), mock.patch.object(page_status, "STREAM_GATHER", 0):
            response = self.client.get("/api/status/stream?catalogue_revision=", headers={"Accept-Encoding": "gzip"}, buffered=False)
            self.assertEqual((response.headers.get("Content-Encoding"), response.mimetype), ("gzip", "text/event-stream"))
            chunks, unpack = response.iter_encoded(), zlib.decompressobj(31)
            # Each part can be read as soon as it comes, without waiting for the end of the stream.
            self.assertEqual(unpack.decompress(next(chunks)), b"retry: 2000\n\n")
            first = unpack.decompress(next(chunks)).decode("utf-8")
            self.assertTrue(first.startswith("data: ") and first.endswith("\n\n"))
            self.assertIn("image_sets", json.loads(first.removeprefix("data: ")), "the catalogue, compressed")
            threading.Timer(0.2, webapp.job.log, args=("next",)).start()
            later = next(chunks)
            self.assertIn(b'"next"', unpack.decompress(later))
            self.assertLess(len(later), 1000, "an update much like the one before comes to little")
            response.close()

    def test_the_page_and_its_scripts_are_compressed_and_scripts_kept_by_their_version(self):
        page = self.client.get("/", headers={"Accept-Encoding": "gzip"})
        self.assertEqual(page.headers.get("Content-Encoding"), "gzip")
        html = gzip.decompress(page.data).decode("utf-8")
        script = re.search(r'src="(/static/polling\.js\?v=\d+)"', html)
        self.assertTrue(script, "each script with its file's time")
        zipped = self.client.get(script.group(1), headers={"Accept-Encoding": "gzip"})
        self.assertEqual((zipped.status_code, zipped.headers.get("Content-Encoding")), (200, "gzip"))
        self.assertEqual(zipped.headers["Cache-Control"], webapp.CACHE_FOR_GOOD)
        self.assertNotIn("Accept-Ranges", zipped.headers)
        with open(os.path.join(ROOT, "panel", "static", "polling.js"), "rb") as f:
            self.assertEqual(gzip.decompress(zipped.data), f.read())
        zipped.close()
        plain = self.client.get(script.group(1))
        self.assertNotIn("Content-Encoding", plain.headers)
        plain.close()
        unversioned = self.client.get("/static/polling.js")
        self.assertNotEqual(unversioned.headers.get("Cache-Control"), webapp.CACHE_FOR_GOOD, "without a version, asked about again")
        unversioned.close()

    def test_fixed_clip_form_and_legacy_queue(self):
        fixed, error = video_panel.build_options({"duration": "30", "clip_seconds": "8-8", "clip_fixed": "on"})
        self.assertIsNone(error)
        self.assertIn("--fixed-clips", fixed)
        ordinary, error = video_panel.build_options({"duration": "30", "clip_seconds": "8-8"})
        self.assertIsNone(error)
        self.assertNotIn("--fixed-clips", ordinary)
        self.assertIsNotNone(video_panel.build_options({"clip_seconds": "5-8", "clip_fixed": "on"})[1])
        item = {"pipeline": "video", "argv": ["-m", "pipelines.video.main", "--clip-seconds", "8-8", "--fixed-clips"]}
        self.assertEqual(webapp.legacy_queue_form(item)[0]["clip_fixed"], "1")
        item["argv"].remove("--fixed-clips")
        self.assertNotIn("clip_fixed", webapp.legacy_queue_form(item)[0])

    def test_video_clip_relationship_is_validated_and_passed_to_the_planner(self):
        flags, error = video_panel.build_options({"clip_relationship": "related"})
        self.assertIsNone(error)
        self.assertEqual(flags[flags.index("--clip-relationship") + 1], "related")
        self.assertEqual(video_panel.build_options({"clip_relationship": "unknown"})[1], "Unknown clip relationship.")

    def test_a_films_words_per_prompt_reach_each_models_rules(self):
        flags, error = video_panel.build_options({"llm": "gemini", "words": "150"})
        self.assertIsNone(error)
        self.assertEqual(flags[flags.index("--words") + 1], "150")
        self.assertNotIn("--words", video_panel.build_options({"llm": "gemini", "words": "30"})[0], "Auto: the model's own")
        self.assertIn("Words per prompt", video_panel.build_options({"llm": "gemini", "words": "600"})[1])
        from pipelines.video import h3_prompt, planner as film, wan_prompt
        self.assertIn("120-180 words", film._instructions("x", 10, "image", 1, words=150), "LTX-2")
        self.assertIn("120-180 words", film._instructions("x", 10, "chain", 1, wan_prompt.MODEL, words=150), "Wan")
        self.assertIn("Write 120-180 words", film._instructions("x", 10, "image", 1, h3_prompt.MODEL, words=150), "H3")
        self.assertIn("60-120 words", film._instructions("x", 10, "image", 1), "blank keeps LTX-2's own")

    def test_a_films_variety_and_chips_reach_the_writer_only_for_variations(self):
        varied = {"llm": "gemini", "variety": "wide", "chip_location": "keep"}
        for relationship in ("progressive", "related"):
            flags, error = video_panel.build_options({**varied, "clip_relationship": relationship})
            self.assertIsNone(error)
            self.assertFalse({"--variety", "--vary", "--keep"} & set(flags), f"{relationship} says how its clips differ itself")
        flags, error = video_panel.build_options({**varied, "clip_relationship": "variations", "variations": "3",
                                                  "clip_seconds": "6-6", "clip_fixed": "1", "start": "chain"})
        self.assertIsNone(error)
        start = flags.index("--variety")
        self.assertEqual(flags[start:start + 4], ["--variety", "wide", "--keep", "location"])
        self.assertEqual([flags[flags.index(flag) + 1] for flag in ("--variations", "--duration", "--start")], ["3", "18", "image"])
        self.assertEqual(flags.count("--duration"), 1)
        self.assertIn("fixed clip length", video_panel.build_options({"clip_relationship": "variations", "variations": "3"})[1])
        self.assertIn("Variations must be", video_panel.build_options({"clip_relationship": "variations", "variations": "0",
                                                                       "clip_seconds": "6-6", "clip_fixed": "1"})[1])
        direct, error = video_panel.build_options({"prompt_mode": "direct", "variety": "wide"})
        self.assertIsNone(error)
        self.assertNotIn("--variety", direct, "every clip gets your prompt as it is")
        rule = variety.film_rule("slight", ["lighting"], ["outfit"])
        self.assertIn("Keep the clips close together", rule)
        self.assertIn("change only the lighting, a little", rule)
        self.assertIn("Keep the outfit the same in every one of the clips", rule)
        with self.assertRaises(SystemExit), mock.patch("sys.stderr", io.StringIO()):
            video_main.parse_args(["a storm", "--vary", "pose", "--keep", "pose"])

    def test_fixed_clip_only_continues_matching_plan(self):
        state = types.SimpleNamespace(id="old", shots=[{"seconds": 8}] * 4, final=None, inputs="same", brief="idea",
                                      seconds=32, workflow=None, llm="gemini", h3_mode="off",
                                      h3_creativity="balanced", start="chain", connection_mode=None, fixed_clip=True,
                                      clip_relationship="progressive")
        flags = ["--duration", "30", "--start", "chain", "--clip-seconds", "8-8", "--fixed-clips"]
        with mock.patch.object(video_panel, "busy_runs", return_value=set()), \
                mock.patch.object(video_panel.media, "inputs_fingerprint", return_value="same"), \
                mock.patch.object(video_panel, "list_runs", return_value=[state]):
            find = lambda chosen: video_panel.run_to_continue("idea", chosen, {}, {"max_images": 1}, [])
            self.assertIs(find(flags), state)
            self.assertIsNone(find(["--duration", "30", "--start", "director", "--clip-seconds", "8-8", "--fixed-clips"]))
            self.assertIs(find(flags + ["--llm", "gemini"]), state)
            self.assertIsNone(find(flags + ["--llm", "local"]), "a different prompt model needs a new plan")
            self.assertIsNone(find(["--duration", "32", "--start", "chain"]))
            self.assertIsNone(find(["--duration", "30", "--start", "chain", "--clip-seconds", "10-10", "--fixed-clips"]))
            self.assertIsNone(find(flags + ["--clip-relationship", "variations"]), "variations are a plan of their own")

    def test_write_prompt_validation_lifecycle_and_exclusivity(self):
        from core import h3_refiner
        for data in ({}, {"pipeline": "shorts", "prompt": "idea"}, {"pipeline": "video", "prompt": " "},
                     {"pipeline": "image", "prompt": "x" * 16001}):
            self.assertEqual(self.client.post("/api/write-prompt", json=data).status_code, 400)
        entered, release = threading.Event(), threading.Event()
        refiner = mock.MagicMock()
        refiner.__enter__.return_value = refiner
        refiner.model_id = "gemma-4-12b"
        refiner.tokens = {"per_second": 62.1, "total": 120}

        def write(text, side):
            entered.set()
            self.assertTrue(release.wait(5))
            return "finished"

        refiner.write_prompt.side_effect = write
        replies = []
        def request_write():
            with webapp.app.test_client() as client:
                replies.append(client.post("/api/write-prompt", json={"pipeline": "video", "prompt": " idea "}))

        with mock.patch.object(h3_refiner, "Refiner", return_value=refiner) as factory:
            thread = threading.Thread(target=request_write)
            thread.start()
            try:
                self.assertTrue(entered.wait(5))
                self.assertEqual(self.client.get("/api/status").get_json()["prompt_writer"],
                                 {"running": True, "tokens": {"per_second": 62.1, "total": 120}})
                self.assertTrue(webapp.restart_blocked())
                self.assertTrue(webapp.run_queue.blocked())
                self.assertEqual(self.client.post("/api/write-prompt", json={"pipeline": "image", "prompt": "x"}).status_code, 409)
                self.assertEqual(self.client.post("/shutdown").status_code, 409)
                self.assertEqual(self.client.post("/restart/comfyui").status_code, 409)
                self.assertEqual(self.client.post("/restart/panel").status_code, 409)
                self.assertEqual(self.client.post("/launcher/refresh", data={"code_changed_at": str(time.time() + 60)}).get_json(), {"restarting": False})
            finally:
                release.set()
                thread.join(10)
            self.assertEqual(replies[0].get_json(), {"ok": True, "prompt": "finished"})
            # From words alone: started without the vision projector.
            factory.assert_called_once_with(self.comfy.url, require_compiler=False, model_id=mock.ANY, vision=False)
            refiner.write_prompt.assert_called_once_with("idea", "video")
            # Kept loaded for the next write; closed, it no longer holds the queue back.
            refiner.__exit__.assert_not_called()
            webapp.close_warm_writer()
            refiner.__exit__.assert_called_once()
            self.assertFalse(webapp.run_queue.blocked())
            self.assertEqual(self.client.get("/api/status").get_json()["prompt_writer"],
                             {"running": False, "tokens": None})
            estimate = self.client.get("/api/write-prompt?pipeline=video").get_json()
            self.assertTrue(estimate["ok"])
            self.assertGreater(estimate["seconds"], 0)
            self.assertEqual(self.client.get("/api/write-prompt?pipeline=shorts").status_code, 400)
            with open(webapp.PROMPT_WRITER_TIMINGS, encoding="utf-8") as file:
                self.assertIn("gemma-4-12b | video", json.load(file)["steps"])
        with mock.patch.object(h3_refiner, "Refiner", side_effect=RuntimeError("model failed")):
            result = self.client.post("/api/write-prompt", json={"pipeline": "image", "prompt": "x"})
            self.assertEqual(result.status_code, 500)
            self.assertIn("model failed", result.get_json()["error"])
            self.assertFalse(webapp.run_queue.blocked())

    def test_prompt_writer_streams_a_local_models_prompt_as_it_is_written(self):
        from core import h3_refiner
        self.addCleanup(webapp.close_warm_writer)
        refiner = mock.MagicMock()
        refiner.model_id = "gemma-4-12b"
        refiner.process.poll.return_value = None

        def write(text, side, on_text=None):
            for piece in ("A storm ", "rolls in."):
                on_text(piece)
            return "A storm rolls in, checked."

        refiner.write_prompt.side_effect = write
        post = lambda: self.client.post("/api/write-prompt", data={"pipeline": "video", "prompt": "storm", "writer": "local",
                                                                   "model": "gemma-4-12b", "stream": "1"})
        with mock.patch.object(h3_refiner, "Refiner", return_value=refiner):
            response = post()
            self.assertIn("ndjson", response.headers["Content-Type"])
            lines = [json.loads(line) for line in response.get_data(as_text=True).splitlines()]
        # The pieces as they come, then the finished prompt (checked and formatted), which is what is kept.
        self.assertEqual(lines, [{"text": "A storm "}, {"text": "rolls in."}, {"ok": True, "prompt": "A storm rolls in, checked."}])
        self.assertFalse(webapp._writing_prompt, "its turn is over")
        self.assertEqual(webapp.warm_model(), "gemma-4-12b")
        # A failure is the last line, as the page reads it.
        refiner.write_prompt.side_effect = RuntimeError("model failed")
        lines = [json.loads(line) for line in post().get_data(as_text=True).splitlines()]
        self.assertEqual(lines, [{"ok": False, "error": "model failed"}])
        self.assertFalse(webapp.run_queue.blocked())

    def test_chat_sent_during_a_run_goes_next_in_line(self):
        from core import h3_refiner
        from panel import chat
        for name, file in (("CHATS_PATH", "chats.json"), ("OLD_CHAT_PATH", "chat.json")):
            path = mock.patch.object(chat, name, os.path.join(self.temp, file))
            path.start()
            self.addCleanup(path.stop)
        self.addCleanup(webapp.close_warm_writer)
        refiner = mock.MagicMock()
        refiner.model_id = "gemma-4-12b"
        refiner.process.poll.return_value = None
        refiner.chat.side_effect = lambda messages, tokens: iter([("text", "Hello"), ("finish", "stop")])
        send = lambda text: self.client.post("/api/chat/send", json={"text": text, "model": "gemma-4-12b"}, buffered=False)
        running = mock.PropertyMock(return_value=True)
        with mock.patch.object(type(webapp.job), "running", running), mock.patch.object(chat, "WAIT_SECONDS", 0.01),                 mock.patch.object(h3_refiner, "Refiner", return_value=refiner) as factory:
            # A generation going: taken, not refused. The queue starts nothing new, and the model waits for the GPU.
            response = send("hi")
            self.assertEqual(response.status_code, 200)
            chunks = iter(response.response)
            self.assertEqual(json.loads(next(chunks)), {"status": "queued", "waiting": "generating"})
            self.assertTrue(webapp._chat_waiting)
            self.assertTrue(webapp.run_queue.blocked(), "what waits in the queue goes after the message")
            self.assertFalse(webapp._writing_prompt, "the GPU isn't its own yet")
            factory.assert_not_called()
            self.assertEqual(send("again").status_code, 409, "one message at a time")
            # The generation done: the reply starts at once, ahead of the queue.
            running.return_value = False
            rest = [json.loads(chunk) for chunk in chunks]
            self.assertEqual(rest[0], {"status": "loading"})
            self.assertEqual(rest[-1], {"done": True, "cut_off": False})
            self.assertFalse(webapp._chat_waiting or webapp._writing_prompt, "its turn is over: the queue may go")
            self.assertEqual([m["content"] for m in self.client.get("/api/chat").get_json()["messages"]], ["hi", "Hello"])

            # Stopped while still waiting: nothing loads, and the queue is free again.
            running.return_value = True
            webapp.close_warm_writer()
            factory.reset_mock()
            response = send("never mind")
            next(iter(response.response))
            response.close()
            factory.assert_not_called()
            self.assertFalse(webapp._chat_waiting or webapp._writing_prompt)
            self.assertFalse(webapp.run_queue.blocked())

    def test_chat_streams_a_reply_keeps_the_conversation_and_waits_for_a_run(self):
        from core import h3_refiner
        from panel import chat
        for name, file in (("CHATS_PATH", "chats.json"), ("OLD_CHAT_PATH", "chat.json")):
            path = mock.patch.object(chat, name, os.path.join(self.temp, file))
            path.start()
            self.addCleanup(path.stop)
        self.addCleanup(webapp.close_warm_writer)
        refiner = mock.MagicMock()
        refiner.model_id = "gemma-4-12b"
        refiner.process.poll.return_value = None
        seen = []

        def reply(messages, tokens):
            seen.append(messages)
            yield "text", "Hello"
            yield "speed", 72.34
            yield "text", " there"
            yield "speed", 72.9  # Within half a second of the last: not sent again
            yield "usage", {"prompt": 300, "completion": 5}
            yield "finish", "stop"

        refiner.chat.side_effect = reply
        send = lambda text, **kwargs: self.client.post("/api/chat/send", json={"text": text, "model": "gemma-4-12b"}, **kwargs)
        lines = lambda response: [json.loads(line) for line in response.get_data(as_text=True).splitlines()]
        self.assertEqual(self.client.post("/api/chat/send", json={"text": " ", "model": "gemma-4-12b"}).status_code, 400)
        self.assertEqual(self.client.post("/api/chat/send", json={"text": "hi", "model": "nope"}).status_code, 400)

        with mock.patch.object(h3_refiner, "Refiner", return_value=refiner) as factory:
            # The model's own speed comes with the reply, as soon as it writes.
            self.assertEqual(lines(send("hi")), [{"status": "loading"}, {"status": "writing"}, {"text": "Hello"}, {"speed": 72.3},
                                                 {"text": " there"}, {"done": True, "cut_off": False}])
        factory.assert_called_once_with(self.comfy.url, require_compiler=False, model_id="gemma-4-12b", vision=False)
        self.assertEqual(seen[0], [{"role": "system", "content": chat.INSTRUCTION}, {"role": "user", "content": "hi"}])
        state = self.client.get("/api/chat").get_json()
        self.assertEqual([(m["role"], m["content"]) for m in state["messages"]], [("user", "hi"), ("assistant", "Hello there")])
        self.assertEqual(state["model"], "gemma-4-12b")
        # The context as the model counted it (305 tokens, the instruction among them), with the room for its reply.
        context = state["context"]
        self.assertTrue(context["measured"])
        self.assertEqual(context["instruction"] + context["conversation"], 305)
        self.assertEqual(context["free"], context["window"] - 305 - chat.REPLY_TOKENS)
        self.assertEqual(context["left_out"], 0)
        self.assertEqual(state["sessions"], [{"id": state["id"], "title": "hi", "updated": mock.ANY, "messages": 2}])

        # Kept loaded between messages: the next one starts no model, and reads the whole conversation.
        self.assertEqual(webapp.warm_model(), "gemma-4-12b")
        with mock.patch.object(h3_refiner, "Refiner") as factory:
            self.assertEqual(lines(send("again"))[0], {"status": "writing"})
            factory.assert_not_called()
        self.assertEqual([m["content"] for m in seen[1][1:]], ["hi", "Hello there", "again"])
        refiner.__exit__.assert_not_called()

        # Another reply going: refused, and nothing is added. (A generation going only makes it wait: see next in line.)
        with mock.patch.object(chat, "_replying", True):
            refused = send("not now")
        self.assertEqual(refused.status_code, 409)
        self.assertIn("Replying", refused.get_json()["error"])
        self.assertEqual(len(self.client.get("/api/chat").get_json()["messages"]), 4)

        # Stopped by the page: what it wrote so far is kept, marked, and the model stays loaded.
        webapp.close_warm_writer()
        with mock.patch.object(h3_refiner, "Refiner", return_value=refiner):
            response = send("tell me more", buffered=False)
            chunks = iter(response.response)
            while b'"text"' not in next(chunks):
                pass
            self.assertTrue(webapp.run_queue.blocked(), "the queue waits while a reply is being written")
            response.close()
        last = self.client.get("/api/chat").get_json()["messages"][-1]
        self.assertEqual((last["content"], last["ended"]), ("Hello", "stopped"))
        self.assertEqual(webapp.warm_model(), "gemma-4-12b")
        self.assertFalse(webapp._writing_prompt, "its turn is over: the prompt writer and the queue may go")

        # A failed reply closes the model rather than keeping it.
        refiner.chat.side_effect = RuntimeError("model failed")
        self.assertEqual(lines(send("break"))[-1], {"error": "model failed"})
        refiner.__exit__.assert_called()
        self.assertIsNone(webapp.warm_model())

        # Clear: a new, empty chat with nothing of the last in its context; the last is kept, to open and carry on.
        first = self.client.get("/api/chat").get_json()
        fresh = self.client.post("/api/chat/new").get_json()
        self.assertEqual(fresh["messages"], [])
        self.assertNotEqual(fresh["id"], first["id"])
        self.assertEqual((fresh["context"]["conversation"], fresh["context"]["measured"]), (0, False))
        self.assertEqual([s["id"] for s in fresh["sessions"]], [first["id"]], "the empty new chat isn't listed")
        self.assertEqual(self.client.post("/api/chat/new").get_json()["id"], fresh["id"], "an empty chat is reused, not piled up")
        refiner.chat.side_effect = reply
        with mock.patch.object(h3_refiner, "Refiner", return_value=refiner):
            lines(send("a new topic"))
        self.assertEqual(seen[-1][1:], [{"role": "user", "content": "a new topic"}], "nothing of the cleared chat is sent")
        listed = self.client.get("/api/chat").get_json()["sessions"]
        self.assertEqual([s["title"] for s in listed], ["a new topic", "hi"], "newest first")
        opened = self.client.post(f"/api/chat/open/{first['id']}").get_json()
        self.assertEqual(opened["messages"], first["messages"])
        with mock.patch.object(h3_refiner, "Refiner", return_value=refiner):
            lines(send("back again"))
        self.assertEqual([m["content"] for m in seen[-1][1:4]], ["hi", "Hello there", "again"], "it carries on with its own context")
        self.assertEqual(self.client.post("/api/chat/open/nope").status_code, 404)

        # Deleted, it goes; the one open makes way for a new, empty one.
        after = self.client.post(f"/api/chat/delete/{first['id']}").get_json()
        self.assertEqual(after["messages"], [])
        self.assertEqual([s["title"] for s in after["sessions"]], ["a new topic"])
        with open(chat.CHATS_PATH, encoding="utf-8") as f:
            self.assertNotIn(first["id"], f.read())

        # Clear: only the open chat's messages and context go; the other chats stay.
        topic = after["sessions"][0]["id"]
        self.client.post(f"/api/chat/open/{topic}")
        with mock.patch.object(h3_refiner, "Refiner", return_value=refiner):
            lines(send("one more"))
        self.client.post("/api/chat/new")
        with mock.patch.object(h3_refiner, "Refiner", return_value=refiner):
            lines(send("the other chat"))
        cleared = self.client.post("/api/chat/clear").get_json()
        self.assertEqual((cleared["messages"], cleared["context"]["conversation"]), ([], 0))
        self.assertEqual([s["id"] for s in cleared["sessions"]], [topic], "the other chat stays, the cleared one is empty")
        self.assertEqual(len(self.client.post(f"/api/chat/open/{topic}").get_json()["messages"]), 4)

    def test_chat_messages_can_be_regenerated_edited_and_deleted(self):
        from core import h3_refiner
        from panel import chat
        for name, file in (("CHATS_PATH", "chats.json"), ("OLD_CHAT_PATH", "chat.json")):
            path = mock.patch.object(chat, name, os.path.join(self.temp, file))
            path.start()
            self.addCleanup(path.stop)
        self.addCleanup(webapp.close_warm_writer)
        refiner = mock.MagicMock()
        refiner.model_id = "gemma-4-12b"
        refiner.process.poll.return_value = None
        seen, replies = [], iter(["one", "two", "three", "four", "five"])

        def reply(messages, tokens):
            seen.append([m["content"] for m in messages[1:]])
            yield "text", next(replies)
            yield "finish", "stop"

        refiner.chat.side_effect = reply
        post = lambda **body: self.client.post("/api/chat/send", json={"model": "gemma-4-12b", **body})
        contents = lambda: [m["content"] for m in self.client.get("/api/chat").get_json()["messages"]]
        with mock.patch.object(h3_refiner, "Refiner", return_value=refiner):
            post(text="first").get_data()
            post(text="second").get_data()
            self.assertEqual(contents(), ["first", "one", "second", "two"])

            # Regenerate a reply that has more after it: those go, and it is written again from what came before.
            post(text="", **{"from": 1, "count": 4}).get_data()
            self.assertEqual(seen[-1], ["first"])
            self.assertEqual(contents(), ["first", "three"])

            # Edit and resend: your message changed, the replies after it gone, a new reply to it.
            post(text="first, changed", **{"from": 0, "count": 2}).get_data()
            self.assertEqual(seen[-1], ["first, changed"])
            self.assertEqual(contents(), ["first, changed", "four"])
            self.assertEqual(self.client.get("/api/chat").get_json()["sessions"][0]["title"], "first, changed")

            # The page's view out of date (the chat changed on another device): refused, and nothing cut.
            self.assertEqual(post(text="", **{"from": 1, "count": 9}).status_code, 409)
            self.assertEqual(post(text="", **{"from": 0, "count": 2}).status_code, 409, "your own message has no reply to write again")
            self.assertEqual(post(text="x", **{"from": 1, "count": 2}).status_code, 409, "only your own messages are edited")
            self.assertEqual(post(text="", **{"from": "1", "count": 2}).status_code, 400)
            self.assertFalse(webapp._writing_prompt, "a refused one leaves the queue free")
            self.assertEqual(contents(), ["first, changed", "four"])

        # Delete: that one message goes, and with it, from what the model reads.
        self.assertEqual(self.client.post("/api/chat/message/delete", json={"index": 1, "count": 5}).status_code, 409)
        state = self.client.post("/api/chat/message/delete", json={"index": 1, "count": 2}).get_json()
        self.assertEqual([m["content"] for m in state["messages"]], ["first, changed"])
        with mock.patch.object(h3_refiner, "Refiner", return_value=refiner):
            post(text="third").get_data()
        self.assertEqual(seen[-1], ["first, changed", "third"])

    def test_chat_keeps_the_single_chat_from_before_sessions_as_the_first_of_them(self):
        from panel import chat
        old, new = os.path.join(self.temp, "chat.json"), os.path.join(self.temp, "chats.json")
        with open(old, "w", encoding="utf-8") as f:
            json.dump({"model": "gemma-4-12b", "messages": [{"role": "user", "content": "from before", "at": 100},
                                                            {"role": "assistant", "content": "kept", "at": 200}]}, f)
        with mock.patch.object(chat, "OLD_CHAT_PATH", old), mock.patch.object(chat, "CHATS_PATH", new):
            state = self.client.get("/api/chat").get_json()
            self.assertEqual([m["content"] for m in state["messages"]], ["from before", "kept"])
            self.assertEqual(state["sessions"], [{"id": state["id"], "title": "from before", "updated": 200, "messages": 2}])
            # Taken into chats.json at once, the old file goes, and the chat keeps its id to open or delete it by.
            self.assertFalse(os.path.exists(old))
            self.assertEqual(self.client.get("/api/chat").get_json()["id"], state["id"])
            # Deleted from Sessions, it is gone from the disk.
            self.assertTrue(self.client.post(f"/api/chat/delete/{state['id']}").get_json()["ok"])
            with open(new, encoding="utf-8") as f:
                self.assertNotIn("from before", f.read())
            # An old file left beside a chats.json that already took it in goes as soon as the chats are read.
            with open(old, "w", encoding="utf-8") as f:
                json.dump({"messages": [{"role": "user", "content": "left over"}]}, f)
            self.assertNotIn("left over", json.dumps(self.client.get("/api/chat").get_json()))
            self.assertFalse(os.path.exists(old))

    def test_chat_sends_images_to_a_model_that_sees_them_and_forgets_them_with_their_message(self):
        import base64
        from core import h3_refiner
        from panel import chat
        for name, file in (("CHATS_PATH", "chats.json"), ("OLD_CHAT_PATH", "chat.json"), ("IMAGES_DIR", "chat_images")):
            path = mock.patch.object(chat, name, os.path.join(self.temp, file))
            path.start()
            self.addCleanup(path.stop)
        self.addCleanup(webapp.close_warm_writer)
        picture = io.BytesIO()
        Image.new("RGB", (3000, 1000), "red").save(picture, "PNG")
        data_url = "data:image/png;base64," + base64.b64encode(picture.getvalue()).decode()
        refiner = mock.MagicMock()
        refiner.model_id = "gemma-4-12b"
        refiner.process.poll.return_value = None
        refiner.projector = None  # Loaded for words alone, first
        seen = []

        def reply(messages, tokens):
            seen.append(messages)
            yield "text", "A red picture."
            yield "finish", "stop"

        refiner.chat.side_effect = reply
        post = lambda **body: self.client.post("/api/chat/send", json={"model": "gemma-4-12b", **body})
        with mock.patch.object(h3_refiner, "Refiner", return_value=refiner) as factory:
            post(text="hello").get_data()
            self.assertIs(factory.call_args.kwargs["vision"], False, "words alone: no vision part")
            # An image, with no words: the model, loaded without its vision part, is started again with it.
            post(text="", images=[data_url]).get_data()
            self.assertIs(factory.call_args.kwargs["vision"], True)
            self.assertEqual(factory.call_count, 2)
        content = seen[-1][-1]["content"]
        self.assertEqual([part["type"] for part in content], ["image_url", "text"])
        self.assertTrue(content[0]["image_url"]["url"].startswith("data:image/jpeg;base64,"))
        state = self.client.get("/api/chat").get_json()
        name = state["messages"][2]["images"][0]
        # Kept as a JPEG at most 1536 along its longer side, and shown from the server.
        with Image.open(os.path.join(chat.IMAGES_DIR, name)) as kept:
            self.assertEqual((kept.format, kept.size), ("JPEG", (1536, 512)))
        self.assertEqual(self.client.get(f"/api/chat/image/{name}").mimetype, "image/jpeg")
        self.assertEqual(self.client.get("/api/chat/image/..%2Fchats.json").status_code, 404)
        self.assertEqual(state["sessions"][0]["title"], "hello")
        self.assertGreater(state["context"]["conversation"], chat.IMAGE_TOKENS, "the image counts in the context")

        # A model that can't see, or not an image: refused, nothing added.
        self.assertEqual(self.client.post("/api/chat/send", json={"model": "qwen3-14b", "text": "x", "images": [data_url]}).status_code, 400)
        self.assertEqual(post(text="x", images=["data:image/png;base64,bm90IGFuIGltYWdl"]).status_code, 400)
        self.assertEqual(post(text="x", images=[data_url] * 5).status_code, 400)
        self.assertEqual(len(self.client.get("/api/chat").get_json()["messages"]), 4)
        # The conversation goes on to a model that can't see: its words, the images left out.
        self.assertEqual(chat.sent_to_model(state["messages"])[3]["content"], "")

        # Its message deleted, the image goes from the disk too.
        self.client.post("/api/chat/message/delete", json={"index": 2, "count": 4})
        self.assertFalse(os.path.exists(os.path.join(chat.IMAGES_DIR, name)))

    def test_chat_drops_chinese_the_model_slips_into_when_the_conversation_has_none(self):
        from core import h3_refiner
        from panel import chat
        for name, file in (("CHATS_PATH", "chats.json"), ("OLD_CHAT_PATH", "chat.json")):
            path = mock.patch.object(chat, name, os.path.join(self.temp, file))
            path.start()
            self.addCleanup(path.stop)
        self.addCleanup(webapp.close_warm_writer)
        refiner = mock.MagicMock()
        refiner.model_id = "qwen3-14b"
        refiner.process.poll.return_value = None
        pieces = []

        def reply(messages, tokens):
            for piece in pieces:
                yield "text", piece
            yield "finish", "stop"

        refiner.chat.side_effect = reply
        send = lambda text: self.client.post("/api/chat/send", json={"text": text, "model": "qwen3-14b"})
        lines = lambda response: [json.loads(line) for line in response.get_data(as_text=True).splitlines()]
        self.assertIn("reply in the language the user writes in", chat.INSTRUCTION)
        with mock.patch.object(h3_refiner, "Refiner", return_value=refiner):
            # Started in Chinese, then English: it starts at the English, and keeps nothing of the Chinese.
            pieces[:] = ["好的，", "我来回答。\n\n", "Sure. ", "The answer", " is 42。"]
            texts = [event["text"] for event in lines(send("What is the answer?")) if "text" in event]
            self.assertEqual("".join(texts), "Sure. The answer is 42")
            self.assertEqual(self.client.get("/api/chat").get_json()["messages"][-1]["content"], "Sure. The answer is 42")
            # Nothing but Chinese: said, rather than an empty reply.
            pieces[:] = ["我不知道。"]
            self.assertIn("only in Chinese", lines(send("And why?"))[-1]["error"])
            # Asked in Chinese, it may answer in Chinese.
            pieces[:] = ["你好！"]
            texts = [event["text"] for event in lines(send("你好")) if "text" in event]
            self.assertEqual(texts, ["你好！"])

    def test_chat_sends_only_as_much_of_a_long_conversation_as_fits_the_model(self):
        from panel import chat
        messages = [{"role": "user" if i % 2 == 0 else "assistant", "content": f"{i}:" + "x" * 5000} for i in range(40)]
        sent = chat.sent_to_model(messages)
        self.assertEqual(sent[0], {"role": "system", "content": chat.INSTRUCTION})
        self.assertEqual(sent[-1]["content"], messages[-1]["content"], "the latest message always goes")
        self.assertLessEqual(sum(len(m["content"]) for m in sent[1:]), chat.HISTORY_CHARS)
        self.assertLess(len(sent), len(messages) + 1)
        # Its context says so: estimated (not yet counted by the model), and how many older messages are left out.
        context = chat.context({"messages": messages, "usage": None})
        self.assertFalse(context["measured"])
        self.assertEqual(context["left_out"], len(messages) - (len(sent) - 1))
        self.assertLessEqual(context["instruction"] + context["conversation"] + context["reply"], context["window"])

    def test_prompt_writer_estimates_learn_per_model_and_pipeline(self):
        from core import h3_refiner
        refiner = mock.MagicMock()
        refiner.__enter__.return_value = refiner
        refiner.model_id = "gemma-4-12b"
        refiner.write_prompt.return_value = "written"
        clock = mock.Mock(wraps=time)
        clock.monotonic.side_effect = [10, 110, 200, 400, 500, 530]
        with mock.patch.object(h3_refiner, "local_llm_model", return_value="gemma-4-12b"), \
                mock.patch.object(h3_refiner, "Refiner", return_value=refiner), \
                mock.patch.object(webapp, "time", clock):
            estimate = lambda side: self.client.get(f"/api/write-prompt?pipeline={side}").get_json()["seconds"]
            post = lambda side, model="gemma-4-12b": self.client.post(
                "/api/write-prompt", json={"pipeline": side, "prompt": "idea", "model": model})
            self.assertEqual(estimate("video"), 180)
            self.assertEqual(post("video").status_code, 200)
            self.assertEqual(estimate("video"), 100)
            self.assertEqual(estimate("image"), 180)
            self.assertEqual(post("video").status_code, 200)
            self.assertEqual(estimate("video"), 150)
            self.assertEqual(post("image").status_code, 200)
            self.assertEqual(estimate("image"), 30)
            with open(webapp.PROMPT_WRITER_TIMINGS, encoding="utf-8") as file:
                saved = json.load(file)
            self.assertEqual(saved["steps"], {"gemma-4-12b | video": 150, "gemma-4-12b | image": 30})
            self.assertEqual(saved["samples"]["steps"]["gemma-4-12b | video"], [100, 200])
        with mock.patch.object(h3_refiner, "local_llm_model", return_value="qwen3-14b"), \
                mock.patch.object(h3_refiner, "Refiner", return_value=refiner):
            self.assertEqual(self.client.get("/api/write-prompt?pipeline=video").get_json()["seconds"], 300)
            self.assertEqual(self.client.post("/api/write-prompt", json={"pipeline": "video", "prompt": "idea",
                                                                          "model": "qwen3-14b"}).status_code, 409)
            refiner.model_id = "qwen3-14b"
            refiner.write_prompt.side_effect = RuntimeError("failed")
            self.assertEqual(self.client.post("/api/write-prompt", json={"pipeline": "video", "prompt": "idea"}).status_code, 500)
            with open(webapp.PROMPT_WRITER_TIMINGS, encoding="utf-8") as file:
                self.assertEqual(json.load(file), saved)

    def test_prompt_writer_keeps_its_model_loaded_until_something_else_needs_the_gpu(self):
        from core import h3_refiner
        refiner = mock.MagicMock()
        refiner.model_id = "gemma-4-12b"
        refiner.process.poll.return_value = None
        refiner.write_prompt.return_value = "written"
        post = lambda: self.client.post("/api/write-prompt", json={"pipeline": "video", "prompt": "idea", "model": "gemma-4-12b"})
        try:
            with mock.patch.object(h3_refiner, "Refiner", return_value=refiner) as factory:
                self.assertEqual(post().status_code, 200)
                self.assertEqual(webapp.warm_model(), "gemma-4-12b")
                self.assertEqual(post().status_code, 200)
            # Started once, without its vision projector; the second skipped the start, and is timed apart.
            factory.assert_called_once()
            self.assertIs(factory.call_args.kwargs["vision"], False)
            refiner.__enter__.assert_called_once()
            refiner._release_comfy_models.assert_called_once()
            refiner.__exit__.assert_not_called()
            with open(webapp.PROMPT_WRITER_TIMINGS, encoding="utf-8") as file:
                self.assertEqual(set(json.load(file)["steps"]), {"gemma-4-12b | video", "gemma-4-12b | video | warm"})
            # A job about to start: the queue waits while it closes, then may go.
            self.assertTrue(webapp.warm_writer_in_the_way())
            for _ in range(200):
                if not webapp.warm_writer_in_the_way():
                    break
                time.sleep(0.01)
            self.assertFalse(webapp.warm_writer_in_the_way())
            refiner.__exit__.assert_called_once()
            self.assertIsNone(webapp.warm_model())
            # A failed write closes it at once rather than keeping it.
            refiner.write_prompt.side_effect = RuntimeError("failed")
            with mock.patch.object(h3_refiner, "Refiner", return_value=refiner):
                self.assertEqual(post().status_code, 500)
            self.assertIsNone(webapp.warm_model())
            self.assertEqual(refiner.__exit__.call_count, 2)
            # Only its own timer's close applies: a newer model stays.
            newer = mock.MagicMock()
            webapp.keep_warm(newer)
            webapp.close_warm_writer(only=refiner)
            self.assertIs(webapp._warm[0], newer)
        finally:
            webapp.close_warm_writer()

    def test_prompt_writer_can_use_gemini_or_the_selected_image_workflow_enhancer(self):
        from core import gemini
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}), \
                mock.patch.object(gemini, "_generate", return_value=types.SimpleNamespace(text="Gemini prompt")):
            response = self.client.post("/api/write-prompt", json={
                "pipeline": "video", "prompt": "idea", "writer": "gemini",
            })
        self.assertEqual(response.get_json()["prompt"], "Gemini prompt")

        enhancer = {"id": "prompt_enhancer", "role": True, "label": "Prompt enhancer"}
        takes = {"min_images": 1, "max_images": 1, "options": [enhancer]}
        comfy = mock.MagicMock()
        comfy.wait_until_reachable.return_value = True
        comfy._send_image.return_value = "input.png"
        comfy.enhance.return_value = "Workflow prompt"
        with mock.patch.object(image_panel, "chosen_workflow", return_value=({"COMFYUI_WORKFLOW": "image_test.json"}, takes, None)), \
                mock.patch("pipelines.image.comfy.ImageClient", return_value=comfy) as client:
            response = self.client.post("/api/write-prompt", data={
                "pipeline": "image", "prompt": "idea", "writer": "prompt_enhancer",
                "image": (io.BytesIO(png_bytes()), "source.png"),
            }, content_type="multipart/form-data")
        self.assertTrue(response.get_json()["ok"], response.get_json())
        self.assertEqual(response.get_json()["prompt"], "Workflow prompt")
        client.assert_called_once_with({"prompt_enhancer": "1"}, workflow_path="image_test.json")
        comfy.enhance.assert_called_once_with("idea", ["input.png"])

    def test_prompt_writer_can_select_qwen_when_gemma_is_configured(self):
        from core import h3_refiner
        refiner = mock.MagicMock()
        refiner.__enter__.return_value = refiner
        refiner.model_id = "qwen3-14b"
        refiner.write_prompt.return_value = "Qwen prompt"
        with mock.patch.object(h3_refiner, "local_llm_model", return_value="gemma-4-12b"), \
                mock.patch.object(h3_refiner, "Refiner", return_value=refiner):
            estimate = self.client.get("/api/write-prompt?pipeline=video&writer=local&model=qwen3-14b")
            response = self.client.post("/api/write-prompt", json={
                "pipeline": "video", "prompt": "idea", "writer": "local", "model": "qwen3-14b",
            })
        self.assertEqual(estimate.get_json()["model"], "qwen3-14b")
        self.assertEqual(response.get_json()["prompt"], "Qwen prompt")
        self.assertEqual(refiner.write_prompt.call_args.args, ("idea", "video"))

    def test_prompt_writer_invalid_timing_and_save_failure_are_logged(self):
        from core import h3_refiner
        with open(webapp.PROMPT_WRITER_TIMINGS, "w", encoding="utf-8") as file:
            json.dump({"steps": {"gemma-4-12b | video": float("inf")}}, file)
        refiner = mock.MagicMock()
        refiner.__enter__.return_value = refiner
        refiner.model_id = "gemma-4-12b"
        refiner.write_prompt.return_value = "written"
        with mock.patch.object(h3_refiner, "local_llm_model", return_value="gemma-4-12b"), \
                mock.patch.object(h3_refiner, "Refiner", return_value=refiner), \
                self.assertLogs(webapp.app.logger, level="WARNING") as logs:
            self.assertEqual(self.client.get("/api/write-prompt?pipeline=video").get_json()["seconds"], 180)
            with mock.patch.object(webapp.os, "replace", side_effect=OSError("disk full")):
                reply = self.client.post("/api/write-prompt", json={"pipeline": "video", "prompt": "idea"})
            self.assertEqual(reply.get_json()["prompt"], "written")
        self.assertTrue(any("Invalid prompt writer timing" in entry for entry in logs.output))
        self.assertTrue(any("disk full" in entry for entry in logs.output))

    def test_prompt_writer_choices_are_gemini_and_local_with_a_valid_default(self):
        # "claude", from an old .env: no longer one, so the default.
        for provider, key in (("gemini", "key"), ("claude", ""), ("", "key")):
            with self.subTest(provider=provider), mock.patch.dict(os.environ, {"LLM_PROVIDER": provider, "GEMINI_API_KEY": key}):
                html = self.client.get("/").get_data(as_text=True)
                for name in ("llm", "imageLlm"):
                    select = html.split(f'id="{name}"', 1)[1].split("</select>", 1)[0]
                    self.assertNotIn('value="claude"', select)
                    self.assertIn('value="local"', select)
                    self.assertIn(">Local model</option>", select)
                    # A reset form (editing a queued run) or a choice it can't put back lands here, not on the first one.
                    self.assertRegex(select, r'value="local"[^>]* selected>')
                    self.assertNotRegex(select, r'value="gemini"[^>]* selected>')
                config = json.loads(html.split('<script id="panelConfig" type="application/json">', 1)[1].split("</script>", 1)[0])
                self.assertEqual(config["default_llm"], "local")
        self.assertEqual([name for name, _ in video_panel.planner.LLMS], ["gemini", "local"])

    def test_local_qwen_rejects_attached_images_before_queuing(self):
        with mock.patch.object(video_panel.h3_refiner, "local_llm_model", return_value="qwen3-14b"):
            result = self.generate(llm="local")
            self.assertEqual(result.status_code, 400)
            self.assertIn("text-only", result.get_json()["error"])
            result = self.client.post("/generate/image", data={"prompt": "tree", "llm": "local",
                                      "image": (io.BytesIO(png_bytes()), "tree.png")},
                                      content_type="multipart/form-data")
            self.assertEqual(result.status_code, 400)
            self.assertIn("text-only", result.get_json()["error"])
            self.assertTrue(webapp.job.idle)

    def test_generate_captures_local_model_and_validates_references(self):
        for panel in (video_panel, image_panel):
            with self.subTest(pipeline=panel.__name__):
                flags, error = panel.build_options({"prompt_mode": "direct", "prompt_writer_model": "qwen3-14b"})
                self.assertIsNone(error)
                self.assertEqual(panel.option(flags, "--local-model"), "qwen3-14b")
                flags, error = panel.build_options({"prompt_mode": "direct", "prompt_writer_model": "missing"})
                self.assertIsNone(flags)
                self.assertIn("available local model", error)
        flags, error = video_panel.build_options({"llm": "local", "local_model": "qwen3-14b"})
        self.assertIsNone(error)
        self.assertEqual(video_panel.option(flags, "--local-model"), "qwen3-14b")
        flags, error = video_panel.build_options({"llm": "local", "local_model": "missing"})
        self.assertIsNone(flags)
        self.assertIn("available local model", error)
        flags, error = image_panel.build_options({"llm": "local", "local_model": "qwen3-14b"})
        self.assertIsNone(error)
        self.assertEqual(image_panel.option(flags, "--local-model"), "qwen3-14b")
        flags, error = image_panel.build_options({"llm": "local", "local_model": "missing"})
        self.assertIsNone(flags)
        self.assertIn("available local model", error)
        with mock.patch.object(image_panel.h3_refiner, "local_llm_model", return_value="gemma-4-12b"):
            result = self.client.post("/generate/image", data={"prompt": "tree", "llm": "local",
                                      "local_model": "qwen3-14b", "image": (io.BytesIO(png_bytes()), "tree.png")},
                                      content_type="multipart/form-data")
        self.assertEqual(result.status_code, 400)
        self.assertIn("text-only", result.get_json()["error"])

    def test_generate_does_not_reuse_another_local_models_plan(self):
        state = types.SimpleNamespace(id="image_1", shots=[{}], finished=False, inputs="same", brief="tree",
                                      count=1, direct=False, workflow=None, llm="local", local_model="gemma-4-12b")
        flags = ["--count", "1", "--llm", "local", "--local-model", "qwen3-14b"]
        with mock.patch.object(image_panel, "busy_runs", return_value=set()), \
             mock.patch.object(image_panel, "list_runs", return_value=[state]), \
             mock.patch.object(image_panel.video_media, "inputs_fingerprint", return_value="same"):
            self.assertIsNone(image_panel.run_to_continue("tree", flags, {}, []))
            state.local_model = "qwen3-14b"
            self.assertIs(image_panel.run_to_continue("tree", flags, {}, []), state)

    # --- The whole way through ---

    def test_review_change_a_prompt_render_watch_download_delete(self):
        reply = self.generate(review="1")
        self.assertEqual(reply.get_json(), {"ok": True, "queued": False})
        self.wait_idle()

        status = self.status()
        self.assertEqual(status["returncode"], 0, status["lines"])
        self.assertEqual(self.comfy.prompts, [], "reviewing first renders nothing")
        self.assertEqual(status["progress"]["stage"][:2], [1, 1])
        self.assertIn("--plan-only", status["command"])
        self.assertIn("image", self.llm.requests[0]["parts"][0])

        run_id = status["progress"]["run_id"]
        self.assertEqual([run["id"] for run in status["stopped_runs"]], [run_id])
        self.assertIn("Plan ready", status["stopped_runs"][0]["detail"])
        # Eight clips to even out for stitching take 48 seconds, and this tiny test film's render comes on top.
        self.assertGreater(status["stopped_runs"][0]["estimate"], 48, "it knows the render is still ahead")

        detail = self.client.get(f"/runs/{run_id}").get_json()
        self.assertEqual(detail["title"], "The Harbour Storm")
        self.assertEqual(detail["llm"], "gemini")
        self.assertEqual(len(detail["shots"]), 8)
        self.assertFalse(detail["shots"][0]["rendered"])
        self.assertEqual(self.client.get(f"/runs/{run_id}/image").status_code, 200)
        self.assertEqual(self.client.get(f"/runs/{run_id}/clips/1").status_code, 404)

        prompts = [shot["prompt"] for shot in detail["shots"]]
        prompts[3] = "My better fourth prompt."
        self.assertTrue(self.client.post(f"/runs/{run_id}/shots", json={"prompts": prompts}).get_json()["ok"])
        self.assertEqual(self.client.post(f"/runs/{run_id}/shots", json={"prompts": ["too few"]}).status_code, 400)
        self.assertEqual(self.client.post(f"/runs/{run_id}/shots", json={"prompts": [""] * 8}).status_code, 400)

        self.assertTrue(self.client.post(f"/runs/{run_id}/continue").get_json()["ok"])
        self.wait_idle()
        status = self.status()
        self.assertEqual(status["returncode"], 0, status["lines"])
        self.assertEqual(len(self.comfy.prompts), 8)
        self.assertEqual(self.texts_rendered(), prompts, "each planned or edited prompt reaches its own clip")
        self.assertEqual(status["stopped_runs"], [], "a finished run isn't waiting for anything")
        self.assertEqual(status["progress"]["stage"][:2], [3, 3])

        film = status["videos"]["video"][0]
        self.assertEqual(film["title"], "The Harbour Storm")
        self.assertEqual(film["run"], run_id)
        video = self.client.get(f"/videos/video/{film['name']}")
        self.assertEqual(video.status_code, 200)
        self.assertEqual(video.mimetype, "video/mp4")
        video.close()
        self.assertEqual(self.client.get(f"/runs/{run_id}/clips/8").status_code, 200)

        # A shot redone from a finished film: the shots after it too, and the film anew.
        self.assertTrue(self.client.post(f"/runs/{run_id}/redo/7").get_json()["ok"])
        self.wait_idle()
        self.assertEqual(self.status()["returncode"], 0)
        self.assertEqual(self.texts_rendered()[8:], ["Prompt number 7.", "Prompt number 8."])
        self.assertEqual(self.client.post(f"/runs/{run_id}/redo/99").status_code, 400)

        self.assertTrue(self.client.post(f"/delete/video/{film['name']}").get_json()["ok"])
        status = self.status()
        self.assertEqual(status["videos"]["video"], [])
        self.assertEqual(status["stopped_runs"], [], "deleting a film takes its clips with it")
        self.assertFalse(os.path.exists(os.path.join(paths.RUNS_DIR, run_id)))

    def test_stop_kills_it_cancels_the_clip_and_continue_picks_up(self):
        self.comfy.script = ["ok", "ok", "hang"]
        self.assertTrue(self.generate().get_json()["ok"])
        self.wait_until(lambda: self.comfy.hanging, "the third clip to start")
        self.wait_until(lambda: webapp.job.progress.get("detail", "").startswith("Clip 3"), "the panel to see it")

        status = self.status()
        self.assertTrue(status["running"])
        progress = status["progress"]
        self.assertEqual(progress["stage"][2], "Clips")
        self.assertRegex(progress["detail"], r"^Clip 3 of 8: Shot 3, \ds$")
        self.assertEqual([step["state"] for step in progress["eta"]["steps"]], ["done", "now", "next"])
        self.assertGreater(progress["eta"]["total_left"], 0)

        run_id = progress["run_id"]
        self.assertEqual(status["stopped_runs"], [], "a run that's going can't be continued")
        for refused in (self.client.post(f"/runs/{run_id}/continue"), self.client.post(f"/runs/{run_id}/discard"),
                        self.client.post(f"/runs/{run_id}/redo/1"),
                        self.client.post(f"/runs/{run_id}/shots", json={"prompts": ["x"] * 8})):
            self.assertEqual(refused.status_code, 409)
        self.assertTrue(self.client.get(f"/runs/{run_id}").get_json()["busy"])

        # A second film waits its turn, and Stop puts it on hold.
        self.assertEqual(self.generate(prompt="a second film").get_json(), {"ok": True, "queued": True})
        queue_status = self.status()["queue"]
        self.assertEqual(queue_status["items"][0]["label"], "1 video: a second film")
        self.assertEqual(queue_status["items"][0]["facts"]["prompt"], "a second film", "the prompt is what the title opens")
        self.assertEqual(queue_status["items"][0]["facts"]["resolution"], "64x64")
        # The first film's plan and clips were timed: the fakes are quick, so it is short, but it's there.
        self.assertGreater(queue_status["items"][0]["estimate"], 0)

        pid = webapp.job.process.pid
        self.assertTrue(self.client.post("/stop").get_json()["ok"])
        self.assertFalse(webapp.job.running)
        self.assertNotIn(str(pid), subprocess.run(["tasklist", "/FI", f"PID eq {pid}"], capture_output=True, text=True,
                                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout)
        self.assertIn(("/interrupt", {"prompt_id": "p3"}), self.comfy.cancels)

        self.wait_until(lambda: webapp.job.idle, "the job to wind up")
        status = self.status()
        self.assertTrue(status["stopped"])
        self.assertTrue(status["queue"]["held"], "nothing starts by itself after a Stop")
        self.assertEqual(len(self.comfy.prompts), 3)
        # Stopped, it rejoins the queue at the bottom, to continue where it got to: not to Pending, nor Stopped runs.
        self.assertEqual([(item["label"], item.get("resume"), item.get("later")) for item in status["queue"]["items"]],
                         [("1 video: a second film", None, None), (status["queue"]["items"][1]["label"], run_id, None)])
        self.assertNotIn(run_id, [run["id"] for run in status["stopped_runs"]])

        # Take the second film out, and let the queue go on: the first continues.
        item = status["queue"]["items"][0]["id"]
        self.assertTrue(self.client.post(f"/queue/run/remove/{item}").get_json()["ok"])
        self.assertTrue(self.client.post("/queue/run/resume").get_json()["ok"])
        # Started by the queue a moment later: the stopped job's own progress is read until then.
        self.wait_until(lambda: webapp.job.running and webapp.job.eta.kept_stages, "the continued film to start")
        self.wait_until(lambda: webapp.job.progress.get("stage"), "the stage to show")
        self.wait_until(lambda: webapp.job.eta.number, "the ETA to see the stage")
        self.assertIn("Plan", webapp.job.eta.kept_stages)
        # Eight 8s shots fitted to 60s lose a second each from the front, so the two kept are 7s.
        self.assertEqual(webapp.job.eta.kept_seconds, 14)
        self.wait_idle()
        status = self.status()
        self.assertEqual(status["returncode"], 0, status["lines"])
        self.assertEqual(self.texts_rendered()[3:], [f"Prompt number {n}." for n in range(3, 9)],
                         "the two finished clips aren't rendered again")
        self.assertEqual(len(status["videos"]["video"]), 1)

    # --- Generate never pays for the same plan twice ---

    def test_generate_continues_the_same_film_without_a_new_plan(self):
        self.assertTrue(self.generate(review="1").get_json()["ok"])
        self.wait_idle()
        run_id = self.only_run().id
        asked = len(self.llm.requests)

        # Asked to read the prompts again: they're there, and nothing starts.
        reply = self.generate(review="1").get_json()
        self.assertEqual(reply["shots"], run_id)
        self.assertEqual(reply["continued"], self.only_run().title)
        self.assertEqual(len(self.llm.requests), asked)

        # Generate, with a stopped run on the same brief and image: that run, and no new plan.
        reply = self.generate().get_json()
        self.assertEqual(reply["continued"], self.only_run().title)
        self.wait_idle()
        status = self.status()
        self.assertEqual(status["returncode"], 0, status["lines"])
        self.assertEqual(len(self.llm.requests), asked, "the plan was already paid for")
        self.assertEqual(len(status["videos"]["video"]), 1)

    def test_generate_plans_anew_when_the_film_differs(self):
        self.assertTrue(self.generate(review="1").get_json()["ok"])
        self.wait_idle()
        asked = len(self.llm.requests)
        for change in ({"prompt": "something else"}, {"duration": "90"},
                       {"image": (io.BytesIO(png_bytes((200, 10, 10))), "other.png")}):
            self.assertNotIn("continued", self.generate(review="1", **change).get_json(), change)
            self.wait_idle()
        self.assertGreaterEqual(len(self.llm.requests), asked + 3, "each one needed its own plan")

    def test_generate_keeps_the_plan_when_the_size_changes(self):
        self.assertTrue(self.generate(review="1").get_json()["ok"])
        self.wait_idle()
        asked = len(self.llm.requests)
        reply = self.generate(size="96x96").get_json()
        self.assertIn("continued", reply)
        self.wait_idle()
        self.assertEqual(len(self.llm.requests), asked)
        self.assertEqual(self.status()["returncode"], 0)

    def audio_file(self, seconds=20):
        path = os.path.join(self.temp, "song.wav")
        make_clip_audio(path, seconds)
        with open(path, "rb") as f:
            return io.BytesIO(f.read()), "song.wav"

    def test_a_film_with_audio_is_as_long_as_it(self):
        self.llm.reply = plan_reply(shots=3, seconds=7)
        reply = self.generate(duration="60", audio_mode="file", audio_file=self.audio_file()).get_json()
        self.assertTrue(reply["ok"], reply)
        self.wait_idle()
        status = self.status()
        self.assertEqual(status["returncode"], 0, status["lines"])
        film = os.path.join(paths.OUTPUT_DIR, status["videos"]["video"][0]["name"])
        self.assertAlmostEqual(media.duration(film), 20, delta=1.5)
        streams = ffmpeg.probe(film)["streams"]
        self.assertEqual(sorted(stream["codec_type"] for stream in streams), ["audio", "video"])

    def test_the_same_audio_keeps_the_plan_and_other_audio_does_not(self):
        self.llm.reply = plan_reply(shots=3, seconds=7)
        self.assertTrue(self.generate(review="1", audio_mode="file", audio_file=self.audio_file()).get_json()["ok"])
        self.wait_idle()
        asked = len(self.llm.requests)
        self.assertIn("continued", self.generate(review="1", audio_mode="file", audio_file=self.audio_file()).get_json())
        self.assertEqual(len(self.llm.requests), asked)
        self.assertNotIn("continued", self.generate(review="1", audio_mode="file", audio_file=self.audio_file(21)).get_json())
        self.wait_idle()
        self.assertEqual(len(self.llm.requests), asked + 1)

    def test_audio_options_are_checked(self):
        self.assertIn("Write the text", self.generate(audio_mode="text").get_json()["error"])
        self.assertIn("Choose the audio", self.generate(audio_mode="file").get_json()["error"])
        self.assertIn("Unknown voice", self.generate(audio_mode="text", narration="Hello", voice="nobody").get_json()["error"])

    def test_a_film_of_one_clip(self):
        self.llm.reply = plan_reply(shots=1, seconds=5)
        self.assertTrue(self.generate(duration="5").get_json()["ok"])
        self.wait_idle()
        status = self.status()
        self.assertEqual(status["returncode"], 0, status["lines"])
        self.assertEqual(len(self.comfy.prompts), 1)
        self.assertEqual(self.comfy.prompts[0]["prompt"]["291"]["inputs"]["value"], 5)
        self.assertEqual(len(status["videos"]["video"]), 1)
        film = os.path.join(paths.OUTPUT_DIR, status["videos"]["video"][0]["name"])
        self.assertAlmostEqual(media.duration(film), 5, delta=0.1, msg="a first clip keeps all its frames")

    def test_the_estimate_covers_the_whole_range(self):
        short = self.client.post("/api/estimate/video", data={"duration": "5"}).get_json()
        long = self.client.post("/api/estimate/video", data={"duration": "600"}).get_json()
        self.assertEqual((short["clips"], long["clips"]), (1, 75))
        share = 864 * 480 / (1280 * 736)
        self.assertGreater(long["total"], 5 * 3600 * share * 0.9, "about 5 hours of full-size rendering, at 480p's pixels")
        self.assertLess(short["total"], 600)

    def test_the_estimate_follows_the_resolution(self):
        clips = lambda **size: self.client.post("/api/estimate/video", data={"duration": "60", **size}).get_json()["steps"][1]["seconds"]
        highest = clips(size="1280x736")
        self.assertEqual(clips(size="736x1280"), highest, "turning it doesn't change the pixels")
        self.assertAlmostEqual(clips(size="640x352") / highest, 640 * 352 / (1280 * 736), places=2)
        self.assertAlmostEqual(clips() / highest, 864 * 480 / (1280 * 736), places=2, msg="with no size chosen, 480p's pixels")

    def test_a_preset_is_what_gets_rendered(self):
        self.comfy.script = []
        self.llm.reply = plan_reply(shots=1, seconds=5)
        self.assertTrue(self.generate(duration="5", size="352x640").get_json()["ok"])
        self.wait_idle()
        run = self.only_run()
        self.assertEqual((run.width, run.height), (352, 640))
        sent = self.comfy.prompts[0]["prompt"]
        self.assertEqual((sent["292"]["inputs"]["value"], sent["293"]["inputs"]["value"]), (352, 640))

    def test_a_short_film_says_so_in_the_queue(self):
        self.comfy.script = ["hang"]
        self.llm.reply = plan_reply(shots=1, seconds=5)
        self.assertTrue(self.generate(duration="5").get_json()["ok"])
        self.wait_until(lambda: self.comfy.hanging, "the clip to start")
        self.assertTrue(self.generate(duration="150", review="1").get_json()["queued"])
        self.assertTrue(self.generate(duration="5", review="1").get_json()["queued"])
        details = [item["detail"] for item in self.status()["queue"]["items"]]
        self.assertTrue(details[0].startswith("2:30 film"), details)
        self.assertTrue(details[1].startswith("5s film"), details)

    def test_a_run_that_fails_can_be_continued(self):
        # Exit code 1 restarts ComfyUI and tries a run once more by itself; here it is the failure that is looked at.
        patch = mock.patch.object(jobs, "restart_reason", return_value=None)
        patch.start()
        self.addCleanup(patch.stop)
        self.comfy.script = ["ok", "error", "error"]
        self.assertTrue(self.generate().get_json()["ok"])
        self.wait_idle()
        status = self.status()
        self.assertEqual(status["returncode"], 1)
        self.assertFalse(status["stopped"])
        self.assertIn("1 of 8 clips kept", status["stopped_runs"][0]["detail"])
        self.assertTrue(any("Kept what's done" in line["text"] for line in status["lines"]))
        changes = webapp.job.eta.changes
        self.assertTrue(any("rendering again" in change["text"] for change in changes), changes)

        # Stopped runs says it failed and why, until it makes its film; Output only lists what was made.
        self.wait_until(lambda: self.status()["stopped_runs"][0].get("outcome"), "the failure to be noted")
        failed = self.status()["stopped_runs"][0]
        self.assertEqual(self.status()["queue"]["results"][-1]["run_id"], failed["id"])
        self.assertEqual(failed["size"], "64x64")
        self.assertEqual(self.status()["videos"]["video"], [])
        self.assertEqual(failed["outcome"]["outcome"], "failed")
        self.assertIn("failed", failed["outcome"]["why"])
        # The fake ComfyUI fails with "out of memory": said in plain words first, its lines under them, and in Finished.
        self.assertTrue(failed["outcome"]["why"].startswith("Out of GPU memory"), failed["outcome"]["why"])
        self.assertIn("From its log:", failed["outcome"]["why"])
        self.assertTrue(self.status()["queue"]["results"][-1]["note"].startswith("Out of GPU memory"))
        self.comfy.script = ["ok"] * 7
        self.assertTrue(self.client.post(f"/runs/{failed['id']}/continue").get_json()["ok"])
        self.wait_until(lambda: self.status()["videos"]["video"], "the film")
        self.wait_until(lambda: not os.path.exists(os.path.join(RunState.load(failed["id"]).folder, webapp.OUTCOME_FILE)),
                        "the note to go once it worked")

    def test_a_queued_film_starts_by_itself_with_its_own_image(self):
        self.comfy.script = ["ok"] * 8
        self.assertFalse(self.generate().get_json()["queued"])
        self.assertTrue(self.generate(prompt="next film", review="1").get_json()["queued"])
        self.wait_until(lambda: len(self.llm.requests) == 2, "the second film to start")
        self.wait_idle()
        self.assertEqual(len(list_runs()), 2)
        self.assertEqual({run.brief for run in list_runs()}, {"a storm rolls in", "next film"})
        results = self.status()["queue"]["results"]
        self.assertEqual([result["outcome"] for result in results], ["done", "done"])
        # Asked to stop at its prompts: listed as not rendered, saying so, rather than missing.
        self.wait_until(lambda: any(run.get("outcome") for run in self.status()["stopped_runs"]), "it to be noted")
        self.assertEqual([run["outcome"]["outcome"] for run in self.status()["stopped_runs"] if run.get("outcome")], ["not rendered"])

    def test_skip_starts_the_next_film_and_continues_later(self):
        self.comfy.script = ["ok", "hang"]
        self.assertTrue(self.generate().get_json()["ok"])
        self.wait_until(lambda: self.comfy.hanging, "the second clip to start")
        self.wait_until(lambda: webapp.job.progress.get("detail", "").startswith("Clip 2"), "the panel to see it")
        skipped = webapp.job.progress["run_id"]
        self.assertTrue(self.generate(prompt="next film", review="1").get_json()["queued"])

        self.assertEqual(self.client.post("/skip").get_json(), {"ok": True, "error": None})
        self.assertIn(("/interrupt", {"prompt_id": "p2"}), self.comfy.cancels)
        self.wait_until(lambda: len(self.llm.requests) == 2, "the next film to start by itself")
        self.wait_idle()
        status = self.status()
        self.assertFalse(status["queue"]["held"])
        # The next film went first; the paused one rejoined the queue behind it and continued from its kept clip.
        self.assertEqual([result["outcome"] for result in status["queue"]["results"]], ["stopped", "done", "done"])
        self.assertEqual(status["returncode"], 0)
        self.assertEqual(len(self.comfy.prompts), 9, "only the cut-off clip and those after it were rendered")
        self.assertNotIn(skipped, [run["id"] for run in status["stopped_runs"]])

    def test_a_job_stopped_before_its_run_saved_anything_starts_over_from_the_queue(self):
        # An image set's run is named as it starts, but saved only once its prompts are written: stopped before then,
        # it isn't lost, it goes back in the queue to start over with its settings, and leaves no Stopped line.
        queue = webapp.run_queue
        saved = (list(queue.items), list(queue.results), queue.held, queue.next_id)
        try:
            queue.items[:] = []
            item = {"id": 655, "pipeline": "image", "label": "37 images: a medium shot", "argv": ["main.py", "--count", "37"]}
            queue.results[:] = [{"job_id": 655, "outcome": "stopped", "run_id": "image_20261117_211845"}]
            with mock.patch.object(webapp.PIPELINES["image"], "load_run", return_value=None):
                queue._rejoin_stopped(item, "image_20261117_211845", True, save=False)
            self.assertEqual([(again["label"], again["argv"], again.get("resume")) for again in queue.items],
                             [("37 images: a medium shot", ["main.py", "--count", "37"], None)], "back in the queue, as it was asked for")
            self.assertEqual(queue.results, [], "no Stopped line naming a run that isn't there")
            self.assertTrue(queue.held, "alone, it waits rather than starting again at once")
        finally:
            queue.items[:], queue.results[:] = saved[0], saved[1]
            queue.held, queue.next_id = saved[2], saved[3]

    def test_a_paused_job_with_nothing_after_it_rejoins_a_held_queue(self):
        # Alone in the queue, a pause doesn't start it again at once: it waits at the bottom, the queue on hold.
        self.comfy.script = ["ok", "hang"]
        self.assertTrue(self.generate().get_json()["ok"])
        self.wait_until(lambda: self.comfy.hanging, "the second clip to start")
        self.wait_until(lambda: webapp.job.progress.get("detail", "").startswith("Clip 2"), "the panel to see it")
        paused = webapp.job.progress["run_id"]
        self.assertTrue(self.client.post("/skip").get_json()["ok"])
        self.wait_idle()
        queue = self.status()["queue"]
        self.assertTrue(queue["held"])
        self.assertEqual([(item.get("resume"), item.get("later")) for item in queue["items"]], [(paused, None)])

    def test_trash_on_a_paused_run_in_the_queue_deletes_it_rather_than_moving_it_to_pending(self):
        self.comfy.script = ["ok", "hang"]
        self.assertTrue(self.generate().get_json()["ok"])
        self.wait_until(lambda: self.comfy.hanging, "the second clip to start")
        self.wait_until(lambda: webapp.job.progress.get("detail", "").startswith("Clip 2"), "the panel to see it")
        paused = webapp.job.progress["run_id"]
        self.assertTrue(self.client.post("/skip").get_json()["ok"])
        self.wait_idle()
        item = self.status()["queue"]["items"][0]
        self.assertEqual(item["resume"], paused)

        self.assertEqual(self.client.post(f"/queue/run/remove/{item['id']}").get_json(), {"ok": True})
        status = self.status()
        self.assertEqual(status["queue"]["items"], [])
        self.assertNotIn(paused, [run["id"] for run in status["stopped_runs"]], "not under Pending, to be deleted again")
        self.assertIsNone(webapp.PIPELINES["video"].load_run(paused), "what it had still to do is discarded")

    def test_cancel_before_anything_is_saved_waits_for_it_then_goes_on(self):
        self.comfy.script = ["hang"]
        self.assertTrue(self.generate().get_json()["ok"])
        self.wait_until(lambda: self.comfy.hanging, "the clip to start")
        self.wait_until(lambda: webapp.job.progress.get("run_id"), "the panel to see the run")
        self.assertTrue(self.generate(prompt="next film", review="1").get_json()["queued"])
        saved = {"yet": False}
        with mock.patch.object(webapp, "run_saved", lambda: saved["yet"]):
            reply = self.client.post("/skip").get_json()
            self.assertEqual(reply, {"ok": True, "cancelling": True}, "accepted, no error to show")
            time.sleep(0.8)
            self.assertTrue(webapp.job.running, "stopping it now would lose it")
            self.assertTrue(self.status()["cancelling"])
            self.assertEqual(self.client.post("/skip").get_json(), {"ok": True, "cancelling": True}, "asked twice, still once")
            saved["yet"] = True
            self.wait_until(lambda: len(self.llm.requests) == 2, "the next in the queue to start once it is cancelled")
        self.wait_idle()
        status = self.status()
        self.assertFalse(status["queue"]["held"])
        self.assertFalse(status["cancelling"])
        self.assertEqual([result["outcome"] for result in status["queue"]["results"]][:1], ["stopped"])

    def test_cancel_keeps_a_held_queue_held(self):
        self.comfy.script = ["hang"]
        self.assertTrue(self.generate().get_json()["ok"])
        self.wait_until(lambda: self.comfy.hanging, "the clip to start")
        self.assertTrue(self.generate(prompt="next film", review="1").get_json()["queued"])
        self.client.post("/queue/run/hold")
        with mock.patch.object(webapp, "run_saved", return_value=True):
            self.assertTrue(self.client.post("/skip").get_json()["ok"])
        self.wait_idle()
        self.assertTrue(self.status()["queue"]["held"], "held before, held after")
        self.assertEqual(len(self.llm.requests), 1, "the next one waits for Resume")

    def test_presets_are_kept_by_name_per_side(self):
        if os.path.exists(webapp.PRESETS_PATH):
            os.remove(webapp.PRESETS_PATH)
        self.addCleanup(lambda: os.path.exists(webapp.PRESETS_PATH) and os.remove(webapp.PRESETS_PATH))
        post = lambda body: self.client.post("/api/presets", json=body)
        self.assertEqual(post({"side": "image", "name": "Phone wallpaper", "values": {"aspect": "1272x2772", "count": "4"}}).status_code, 200)
        post({"side": "image", "name": "Edits", "values": {"workflow": "image_edit.json"}})
        presets = self.client.get("/api/presets").get_json()["presets"]
        self.assertEqual([p["name"] for p in presets["image"]], ["Edits", "Phone wallpaper"], "by name")
        self.assertEqual(presets["video"], [])
        post({"side": "image", "name": "Edits", "values": {"workflow": "other.json"}})
        presets = self.client.get("/api/presets").get_json()["presets"]
        self.assertEqual(next(p for p in presets["image"] if p["name"] == "Edits")["values"], {"workflow": "other.json"}, "the same name saves over it")
        post({"side": "image", "name": "Edits", "delete": True})
        self.assertEqual([p["name"] for p in self.client.get("/api/presets").get_json()["presets"]["image"]], ["Phone wallpaper"])
        self.assertEqual(post({"side": "nowhere", "name": "x", "values": {}}).status_code, 400)

    def test_a_runs_title_opens_its_workflow_and_resolution(self):
        image = {"pipeline": "image", "argv": ["--count", "3", "--size", "1272x2772"],
                 "env": {"COMFYUI_WORKFLOW": "C:/x/logs/workflows/image_krea2_T2I_turbo.json"}}
        self.assertEqual(jobs.run_facts(image), {"workflow": "krea2_T2I_turbo", "resolution": "1272x2772", "count": 3})
        by_aspect = {"pipeline": "image", "argv": ["--aspect", "16:9", "--megapixels", "2"], "env": {}}
        self.assertEqual(jobs.run_facts(by_aspect), {"workflow": "Built-in", "resolution": "16:9 at 2 MP"})
        shorts = {"pipeline": "shorts", "argv": ["--runs", "3"], "env": {"AVATAR_SIZE": "576x1024", "COMFYUI_WORKFLOW": "w/avatar_lipsync.json"}}
        self.assertEqual(jobs.run_facts(shorts), {"workflow": "avatar_lipsync", "resolution": "576x1024", "count": 3})
        self.assertEqual(jobs.run_facts({"pipeline": "video", "argv": ["--resume", "r1"], "env": {}})["resolution"], "As the run was set up")

    def test_a_queued_jobs_facts_say_its_loras(self):
        # Its LoRAs at the strengths it renders with, as its workflow and options give them.
        with tempfile.TemporaryDirectory() as folder:
            workflow = os.path.join(folder, "image_Krea2_T2I.json")
            open(workflow, "w").close()
            image = {"pipeline": "image", "argv": ["--option", "lora_strength=0.7"], "env": {"COMFYUI_WORKFLOW": workflow}}
            with mock.patch.object(webapp.workflow_options, "loras_used", return_value=["realism_v2 (0.7)"]) as used:
                facts = jobs.run_facts(image)
                jobs.run_facts(image)
            self.assertEqual(facts["loras"], ["realism_v2 (0.7)"])
            used.assert_called_once_with(workflow, {"lora_strength": "0.7"}, "image")  # Worked out once: the queue is drawn every poll
        # A LoRA comparison lists none: its line names the test ("LoRA strength test"), each image its own.
        tried = [{"lora": "1", "lora_name": "Krea2_realism-V2.safetensors", "lora_strength": strength} for strength in ("0.5", "1.5")]
        compared = {"pipeline": "image", "argv": [], "env": {webapp.LORA_TEST_ENV: json.dumps(tried)}}
        self.assertNotIn("loras", jobs.run_facts(compared))

    def test_a_side_has_one_default_preset_at_most(self):
        if os.path.exists(webapp.PRESETS_PATH):
            os.remove(webapp.PRESETS_PATH)
        self.addCleanup(lambda: os.path.exists(webapp.PRESETS_PATH) and os.remove(webapp.PRESETS_PATH))
        post = lambda body: self.client.post("/api/presets", json=body)
        defaults = lambda: [p["name"] for p in self.client.get("/api/presets").get_json()["presets"]["image"] if p.get("default")]
        post({"side": "image", "name": "Edits", "values": {"workflow": "image_edit.json"}})
        post({"side": "image", "name": "Wallpaper", "values": {"aspect": "16:9"}})
        post({"side": "image", "name": "Edits", "default": True})
        self.assertEqual(defaults(), ["Edits"])
        post({"side": "image", "name": "Wallpaper", "default": True})
        self.assertEqual(defaults(), ["Wallpaper"], "making one the default unmakes the last")
        post({"side": "image", "name": "Wallpaper", "values": {"aspect": "21:9"}})
        self.assertEqual(defaults(), ["Wallpaper"], "saved over, it stays the default")
        post({"side": "image", "name": "Wallpaper", "default": False})
        self.assertEqual(defaults(), [])
        self.assertEqual(post({"side": "image", "name": "Nothing", "default": True}).status_code, 404)

    def test_a_workflow_and_a_model_family_have_one_default_preset_each(self):
        if os.path.exists(webapp.PRESETS_PATH):
            os.remove(webapp.PRESETS_PATH)
        self.addCleanup(lambda: os.path.exists(webapp.PRESETS_PATH) and os.remove(webapp.PRESETS_PATH))
        post = lambda body: self.client.post("/api/presets", json=body)
        image = lambda: {p["name"]: p for p in self.client.get("/api/presets").get_json()["presets"]["image"]}
        # Saved as a workflow's own default: it says which workflow, and keeps saying so when saved over.
        post({"side": "image", "name": "Krea2", "values": {"workflow": "image_Krea2.json", "opt_steps": "8"}, "workflow_default": "image_Krea2.json"})
        post({"side": "image", "name": "Krea2", "values": {"workflow": "image_Krea2.json", "opt_steps": "10"}})
        self.assertEqual((image()["Krea2"]["workflow_default"], image()["Krea2"]["values"]["opt_steps"]), ("image_Krea2.json", "10"))
        # Another saved as that workflow's default takes it over.
        post({"side": "image", "name": "Krea2 mine", "values": {"workflow": "image_Krea2.json"}, "workflow_default": "image_Krea2.json"})
        self.assertNotIn("workflow_default", image()["Krea2"])
        self.assertEqual(image()["Krea2 mine"]["workflow_default"], "image_Krea2.json")
        # A family's default: one per family, and taken away with an empty one.
        post({"side": "image", "name": "Wallpaper", "values": {"aspect": "16:9"}})
        post({"side": "image", "name": "Krea2", "family_default": "krea2"})
        post({"side": "image", "name": "Wallpaper", "family_default": "krea2"})
        self.assertEqual([name for name, p in image().items() if p.get("family_default") == "krea2"], ["Wallpaper"])
        post({"side": "image", "name": "Krea2", "family_default": "flux3"})
        self.assertEqual((image()["Krea2"]["family_default"], image()["Wallpaper"]["family_default"]), ("flux3", "krea2"), "families apart")
        post({"side": "image", "name": "Wallpaper", "values": {"aspect": "21:9"}})
        self.assertEqual(image()["Wallpaper"]["family_default"], "krea2", "saved over, it stays the family's")
        post({"side": "image", "name": "Wallpaper", "family_default": ""})
        self.assertNotIn("family_default", image()["Wallpaper"])
        self.assertEqual(post({"side": "image", "name": "Nothing", "family_default": "krea2"}).status_code, 404)
        self.assertEqual(post({"side": "image", "name": "Krea2", "family_default": 5}).status_code, 400)
        self.assertEqual(post({"side": "image", "name": "X", "values": {}, "workflow_default": " "}).status_code, 400)

    def test_settings_hold_the_lora_range_and_what_choosing_a_workflow_does(self):
        current = self.client.get("/api/settings").get_json()["settings"]
        self.addCleanup(lambda: self.client.post("/api/settings", json={key: current[key] for key in ("lora_range", "workflow_switch")}))
        self.assertEqual((current["lora_range"], current["workflow_switch"]), ("author", "default"), "the author's range; its default preset")
        saved = self.client.post("/api/settings", json={"lora_range": "tested", "workflow_switch": "last"}).get_json()["settings"]
        self.assertEqual((saved["lora_range"], saved["workflow_switch"]), ("tested", "last"))
        self.assertEqual(webapp.lora_range(), "tested", "what LoRA comparisons are run over")
        self.assertEqual(self.client.post("/api/settings", json={"lora_range": "mine"}).status_code, 400)
        self.assertEqual(self.client.post("/api/settings", json={"workflow_switch": "random"}).status_code, 400)

    def test_a_default_size_is_kept_per_model_family_and_mode(self):
        current = self.client.get("/api/settings").get_json()["settings"]
        self.addCleanup(lambda: self.client.post("/api/settings", json={"default_sizes": current["default_sizes"]}))
        self.assertEqual(current["default_sizes"], {"image": {}, "video": {}}, "none until one is pinned")
        sizes = {"image": {"krea2|text": {"aspect": "3:2", "megapixels": "2", "size": "", "junk": "x"}}, "video": {"ltx|any": {"preset": "16:9", "size": ""}}}
        saved = self.client.post("/api/settings", json={"default_sizes": sizes}).get_json()["settings"]["default_sizes"]
        self.assertEqual(saved["image"], {"krea2|text": {"aspect": "3:2", "megapixels": "2", "size": ""}}, "only the size's own fields")
        self.assertEqual(saved["video"], {"ltx|any": {"preset": "16:9", "size": ""}})
        for bad in ("big", {"image": {"krea2|text": "3:2"}}, {"image": {"": {"aspect": "1:1"}}}):
            self.assertEqual(self.client.post("/api/settings", json={"default_sizes": bad}).status_code, 400, bad)

    def test_the_workflow_check_says_what_each_workflow_was_made_into(self):
        listed = [{"name": "image_y.json", "label": "image_y", "pipeline": "image", "problem": "Needs the node Z.", "family": "flux3"}]
        with mock.patch.object(webapp, "saved_workflows", return_value=listed):
            data = self.client.get("/api/workflow-check").get_json()
        self.assertTrue(data["ok"])
        self.assertIn("gc:prompt", data["tags"])
        self.assertEqual(data["workflows"][0]["family_label"], "FLUX.3")
        self.assertEqual(data["workflows"][0]["problem"], "Needs the node Z.")

    def test_a_job_started_later_waits_at_the_end_until_it_is_started(self):
        self.assertTrue(self.generate(start_later="1").get_json()["queued"], "it waits, though nothing is running")
        waiting = self.status()["queue"]["items"]
        self.assertEqual([item["later"] for item in waiting], [True])
        self.assertFalse(webapp.job.running)
        self.comfy.script = ["ok"] * 16
        self.assertTrue(self.generate(prompt="busy", review="1").get_json() is not None)
        self.wait_idle()
        self.assertEqual([item["label"] for item in self.status()["queue"]["items"]], [waiting[0]["label"]], "the one added after went first")
        # Added to the queue with nothing running, it doesn't start: the queue goes on hold, and it waits for Resume.
        self.assertTrue(self.client.post(f"/queue/run/start/{waiting[0]['id']}").get_json()["ok"])
        queue = self.status()["queue"]
        self.assertTrue(queue["held"] and not webapp.job.running, "not started")
        self.assertEqual([(item["id"], item.get("later")) for item in queue["items"]], [(waiting[0]["id"], None)], "in the queue, no longer Pending")
        # Its top-of-queue arrow is what starts it with nothing running.
        self.assertTrue(self.client.post(f"/queue/run/start/{waiting[0]['id']}?top=1").get_json()["ok"])
        self.wait_until(lambda: self.status()["queue"]["items"] == [], "started, it left the queue")
        self.wait_idle()

    def test_add_to_top_of_queue_goes_ahead_of_everything_waiting(self):
        with mock.patch.object(webapp.run_queue, "blocked", return_value=True):
            for prompt in ("first", "second"):
                self.assertTrue(self.generate(prompt=prompt).get_json()["queued"])
            self.assertTrue(self.generate(prompt="pending", start_later="1").get_json()["ok"])
            self.assertTrue(self.generate(prompt="top", queue_top="1").get_json()["queued"])
            items = self.status()["queue"]["items"]
        self.assertEqual([item["later"] for item in items], [None, None, None, True])
        self.assertEqual([item["label"] for item in items], ["1 video: top", "1 video: first", "1 video: second", "1 video: pending"])
        webapp.run_queue.items.clear()
        webapp.run_queue._save()

    def test_a_pending_jobs_arrow_puts_it_first_in_the_queue(self):
        with mock.patch.object(webapp.run_queue, "blocked", return_value=True):
            for prompt in ("first", "second"):
                self.assertTrue(self.generate(prompt=prompt).get_json()["queued"])
            self.assertTrue(self.generate(prompt="pending", start_later="1").get_json()["ok"])
            pending = self.status()["queue"]["items"][-1]
            self.assertTrue(self.client.post(f"/queue/run/start/{pending['id']}?top=1").get_json()["ok"])
            items = self.status()["queue"]["items"]
        self.assertEqual([item["label"] for item in items], ["1 video: pending", "1 video: first", "1 video: second"])
        self.assertFalse(any(item.get("later") for item in items))
        webapp.run_queue.items.clear()
        webapp.run_queue._save()

    def test_queueing_a_pending_job_only_queues_it_and_its_play_runs_it_now(self):
        for prompt in ("first", "second"):
            self.assertTrue(self.generate(prompt=prompt, start_later="1").get_json()["ok"])
        first, second = self.status()["queue"]["items"]
        webapp.run_queue.hold()
        self.assertTrue(self.client.post(f"/queue/run/start/{first['id']}").get_json()["ok"])
        items = self.status()["queue"]["items"]
        self.assertFalse(webapp.job.running, "on hold, the queue icon only queues it: nothing starts")
        self.assertEqual([(item["id"], bool(item["later"])) for item in items], [(first["id"], False), (second["id"], True)])
        self.comfy.script = ["ok"] * 16
        self.assertTrue(self.client.post(f"/queue/run/run-now/{second['id']}").get_json()["ok"], "play: it runs now")
        self.wait_idle()
        items = self.status()["queue"]["items"]
        self.assertEqual([item["id"] for item in items], [first["id"]], "the rest stay as they were, on hold")
        self.assertTrue(self.status()["queue"]["held"])

    def test_cancelled_edit_goes_back_where_it_came_from(self):
        for prompt in ("first", "second"):
            self.assertTrue(self.generate(prompt=prompt, start_later="1").get_json()["ok"])
        first, second = self.status()["queue"]["items"]
        webapp.run_queue.hold()
        for item in (first, second):
            self.assertTrue(self.client.post(f"/queue/run/start/{item['id']}").get_json()["ok"])
        edit = self.client.post(f"/queue/run/edit/{first['id']}").get_json()
        self.assertTrue(self.status()["queue"]["items"][0]["later"], "while edited, it waits in Pending")
        self.assertTrue(self.client.post(f"/queue/run/edit/{first['id']}/cancel", json={"token": edit["token"]}).get_json()["ok"])
        items = self.status()["queue"]["items"]
        self.assertEqual([(item["id"], bool(item["later"])) for item in items], [(first["id"], False), (second["id"], False)],
                         "cancelled, it is back in the queue, in its place")
        # One that was pending goes back to Pending.
        self.assertTrue(self.generate(prompt="third", start_later="1").get_json()["ok"])
        third = self.status()["queue"]["items"][-1]
        edit = self.client.post(f"/queue/run/edit/{third['id']}").get_json()
        self.assertTrue(self.client.post(f"/queue/run/edit/{third['id']}/cancel", json={"token": edit["token"]}).get_json()["ok"])
        self.assertTrue(self.status()["queue"]["items"][-1]["later"])

    def test_edit_queued_generation_keeps_inputs_and_saves_in_its_place(self):
        self.assertTrue(self.generate(prompt="original", start_later="1").get_json()["ok"])
        original = self.status()["queue"]["items"][0]
        self.assertTrue(self.generate(prompt="other", start_later="1").get_json()["ok"])
        response = self.client.post(f"/queue/run/edit/{original['id']}")
        edit = response.get_json()
        self.assertTrue(edit["ok"])
        self.assertEqual(edit["form"]["prompt"], ["original"])
        self.assertEqual(edit["files"], ["image"])
        with self.client.get(f"/queue/run/edit/{original['id']}/file/image", headers={"X-Queue-Edit-Token": edit["token"]}) as response:
            self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.get(f"/queue/run/edit/{original['id']}/file/image", headers={"X-Queue-Edit-Token": "wrong"}).status_code, 404)
        self.assertFalse(self.client.post(f"/queue/run/start/{original['id']}").get_json()["ok"])
        # A stale token never replaces the pending original.
        bad = self.generate(prompt="changed", queue_edit_id=str(original["id"]), queue_edit_token="wrong")
        self.assertEqual(bad.status_code, 409)
        self.assertEqual(len(self.status()["queue"]["items"]), 2)
        webapp.run_queue.hold()
        saved = self.generate(prompt="changed", queue_edit_id=str(original["id"]), queue_edit_token=edit["token"])
        self.assertTrue(saved.get_json()["ok"], saved.get_json())
        items = self.status()["queue"]["items"]
        self.assertEqual([item["id"] for item in items], [original["id"], original["id"] + 1])
        self.assertTrue(items[0]["later"], "it was in Pending, so Save keeps it there")
        self.assertEqual(items[0]["facts"]["prompt"], "changed")
        self.assertEqual(self.client.post(f"/queue/run/edit/{original['id']}/cancel", json={"token": edit["token"]}).status_code, 409)

    def test_a_saved_edit_goes_where_it_was_or_where_asked(self):
        for prompt in ("first", "middle", "last"):
            self.assertTrue(self.generate(prompt=prompt, start_later="1").get_json()["ok"])
        first, middle, last = (item["id"] for item in self.status()["queue"]["items"])
        webapp.run_queue.hold()
        for item_id in (first, middle, last):
            self.assertTrue(self.client.post(f"/queue/run/start/{item_id}").get_json()["ok"])
        self.assertTrue(self.generate(prompt="parked", start_later="1").get_json()["ok"])
        parked = self.status()["queue"]["items"][-1]["id"]
        order = lambda: [(item["id"], bool(item.get("later"))) for item in self.status()["queue"]["items"]]

        def save(item_id, prompt, **where):
            token = self.client.post(f"/queue/run/edit/{item_id}").get_json()["token"]
            saved = self.generate(prompt=prompt, queue_edit_id=str(item_id), queue_edit_token=token, **where)
            self.assertTrue(saved.get_json()["ok"], saved.get_json())

        save(middle, "middle, changed")
        self.assertEqual(order(), [(first, False), (middle, False), (last, False), (parked, True)], "Save: back in its place")
        save(last, "last, to the top", queue_top="1")
        self.assertEqual(order(), [(last, False), (first, False), (middle, False), (parked, True)], "Add to top: first in the queue")
        save(first, "first, parked", start_later="1")
        self.assertEqual(order(), [(last, False), (middle, False), (parked, True), (first, True)], "Add to pending: Pending's end")
        save(parked, "parked, to the top", queue_top="1")
        self.assertEqual(order()[0], (parked, False), "from Pending to the top of the queue")
        self.assertEqual(self.status()["queue"]["items"][0]["facts"]["prompt"], "parked, to the top")

    def test_edit_legacy_video_reconstructs_original_form_and_inputs(self):
        self.assertTrue(self.generate(prompt="legacy", start_later="1", review="1").get_json()["ok"])
        item = webapp.run_queue.items[0]
        item.pop("form")
        item.pop("form_files")
        result = self.client.post(f"/queue/run/edit/{item['id']}").get_json()
        self.assertTrue(result["ok"])
        self.assertEqual(result["form"]["prompt"], "legacy")
        self.assertEqual(result["form"]["duration"], "60")
        self.assertEqual(result["form"]["review"], "1")
        self.assertEqual(result["files"], ["image"])
        with self.client.get(f"/queue/run/edit/{item['id']}/file/image", headers={"X-Queue-Edit-Token": result["token"]}) as response:
            self.assertEqual(response.status_code, 200)
        self.assertTrue(self.client.post(f"/queue/run/edit/{item['id']}/cancel", json={"token": result["token"]}).get_json()["ok"])
        self.assertTrue(item["later"])
        self.assertNotIn("edit_token", item)

    def test_removing_an_edited_pending_job_invalidates_its_session(self):
        self.assertTrue(self.generate(prompt="editing", start_later="1").get_json()["ok"])
        self.assertTrue(self.generate(prompt="keep", start_later="1").get_json()["ok"])
        first, other = self.status()["queue"]["items"]
        edit = self.client.post(f"/queue/run/edit/{first['id']}").get_json()
        self.assertTrue(edit["ok"])
        self.assertTrue(self.client.post(f"/queue/run/remove/{first['id']}").get_json()["ok"])
        self.assertEqual(self.client.post(f"/queue/run/edit/{first['id']}/cancel", json={"token": edit["token"]}).status_code, 409)
        self.assertEqual(self.generate(prompt="stale", queue_edit_id=str(first["id"]), queue_edit_token=edit["token"]).status_code, 409)
        self.assertEqual([item["id"] for item in self.status()["queue"]["items"]], [other["id"]])
        self.assertTrue(self.generate(prompt="new", start_later="1").get_json()["ok"])
        self.assertEqual(len(self.status()["queue"]["items"]), 2)

    def test_a_paused_queue_can_run_one_generation_without_resuming_the_rest(self):
        self.comfy.script = ["ok"] * 16
        self.assertTrue(self.generate(prompt="leave waiting", start_later="1").get_json()["queued"])
        first = self.status()["queue"]["items"][0]
        webapp.run_queue.hold()
        self.assertTrue(self.generate(prompt="run this one", start_later="1").get_json()["queued"])
        waiting = self.status()["queue"]["items"]
        self.assertEqual(len(waiting), 2)

        reply = self.client.post(f"/queue/run/run-now/{waiting[1]['id']}")
        self.assertEqual(reply.get_json(), {"ok": True, "waiting": False})
        self.wait_idle()

        status = self.status()["queue"]
        self.assertTrue(status["held"], "the remaining generation stays paused")
        self.assertEqual([item["id"] for item in status["items"]], [waiting[0]["id"]])
        self.assertEqual(status["results"][-1]["outcome"], "done")

    def test_run_this_now_closes_a_warm_local_model_first_then_starts(self):
        # A chat's or the prompt writer's model kept loaded holds GPU memory a generation needs: Run this now closes it,
        # and the job starts once it is gone, at one tap (before, the first tap only began closing it and was refused).
        self.comfy.script = ["ok"] * 16
        self.assertTrue(self.generate(prompt="leave waiting", start_later="1").get_json()["queued"])
        webapp.run_queue.hold()
        self.assertTrue(self.generate(prompt="run this one", start_later="1").get_json()["queued"])
        waiting = self.status()["queue"]["items"]
        refiner = mock.MagicMock()
        refiner.model_id = "gemma-4-12b"
        closed = threading.Event()
        refiner.__exit__.side_effect = lambda *_: closed.set()
        webapp.keep_warm(refiner)
        self.addCleanup(webapp.close_warm_writer)

        reply = self.client.post(f"/queue/run/run-now/{waiting[1]['id']}")
        self.assertEqual(reply.get_json(), {"ok": True, "waiting": True})
        self.assertTrue(closed.wait(5), "the warm model is closed")
        self.wait_until(lambda: any(r.get("job_id") == waiting[1]["id"] for r in self.status()["queue"]["results"]), "the job to run")
        self.wait_idle()
        status = self.status()["queue"]
        self.assertIsNone(webapp.warm_model())
        self.assertTrue(status["held"], "the remaining generation stays paused")
        self.assertEqual([item["id"] for item in status["items"]], [waiting[0]["id"]])
        self.assertEqual(status["results"][-1]["outcome"], "done")

    def test_generate_on_a_paused_idle_queue_starts_at_once_and_leaves_the_rest_paused(self):
        self.comfy.script = ["ok"] * 16
        self.assertTrue(self.generate(prompt="leave waiting", start_later="1").get_json()["queued"])
        webapp.run_queue.hold()
        waiting = self.status()["queue"]["items"]

        self.assertFalse(self.generate(prompt="straight away").get_json()["queued"])
        self.wait_idle()

        status = self.status()["queue"]
        self.assertTrue(status["held"], "what was waiting stays paused")
        self.assertEqual([item["id"] for item in status["items"]], [waiting[0]["id"]])
        self.assertEqual(status["results"][-1]["outcome"], "done")

    def test_your_phone_is_told_when_a_job_ends_if_ntfy_is_set(self):
        sent = []
        with (mock.patch.dict(os.environ, {"NTFY_TOPIC": "my-topic"}),
                mock.patch.object(webapp.requests, "post", side_effect=lambda url, **kw: sent.append((url, kw)))):
            webapp.notify_ended({"label": "A storm", "pipeline": "video"}, "done")
            webapp.notify_ended({"label": "Stopped", "pipeline": "video"}, "stopped")
            self.wait_until(lambda: sent, "the message")
        self.assertEqual(len(sent), 1, "only finished or failed")
        url, kw = sent[0]
        self.assertEqual(url, "https://ntfy.sh/my-topic")
        self.assertEqual(kw["headers"]["Title"].decode(), "Finished: A storm")
        sent.clear()
        sent.clear()
        with mock.patch.dict(os.environ, {"NTFY_TOPIC": ""}), mock.patch.object(webapp.requests, "post", side_effect=lambda *a, **k: sent.append(1)):
            webapp.notify_ended({"label": "x"}, "done")
        self.assertEqual(sent, [], "nothing without a topic")

    def test_a_failure_we_know_is_said_in_plain_words(self):
        job = types.SimpleNamespace(first_line=0, lines=[])
        say = lambda *texts: (job.lines.clear(), job.lines.extend({"n": n, "text": t} for n, t in enumerate(texts, 1)), webapp.explain_failure(job, 1))[2]
        self.assertTrue(say("🎬 Clip 1/3", "❌ ComfyUI reported an error: torch.OutOfMemoryError: CUDA out of memory.")[0].startswith("Out of GPU memory"))
        self.assertTrue(say("⚠️ Gemini: 429 RESOURCE_EXHAUSTED")[0].startswith("The LLM's quota is used up"))
        self.assertTrue(say("❌ ComfyUI isn't running at http://127.0.0.1:8188.")[0].startswith("ComfyUI wasn't running"))
        self.assertTrue(say("Needs the node LayerColor: Brightness Contrast, which isn't installed.")[0].startswith("A node this workflow needs"))
        self.assertIsNone(say("⚠️ Could not write the metadata (no quota). Using the film's title.")[0], "a warning about metadata isn't the LLM's quota")
        plain, said = say("❌ Something odd happened.")
        self.assertIsNone(plain, "one we don't know is left as it said")
        self.assertIn("Something odd happened", said)
        # Its own lines stay under the plain words.
        self.assertIn("CUDA out of memory", say("❌ CUDA out of memory.")[1])

    def test_an_exact_prompt_goes_to_every_clip_without_an_llm(self):
        self.comfy.script = ["ok"] * 16
        self.assertTrue(self.generate(prompt_mode="direct", prompt="A red kite over a grey sea", duration="20").get_json()["ok"])
        self.wait_idle()
        run = self.only_run()
        self.assertEqual(self.llm.requests, [], "no LLM is asked")
        self.assertTrue(run.shots and all(shot["prompt"] == "A red kite over a grey sea" for shot in run.shots))
        self.assertEqual(sum(shot["seconds"] for shot in run.shots), 20)

    def test_discard(self):
        self.assertTrue(self.generate(review="1").get_json()["ok"])
        self.wait_idle()
        run = self.only_run()
        self.assertTrue(self.client.post(f"/runs/{run.id}/discard").get_json()["ok"])
        self.assertEqual(list_runs(), [])
        self.assertEqual(self.client.post(f"/runs/{run.id}/discard").status_code, 404)

    def test_inputs_dont_pile_up(self):
        for _ in range(2):
            self.assertTrue(self.generate(review="1").get_json()["ok"])
            self.wait_idle()
        self.assertEqual(len(os.listdir(paths.INPUTS_DIR)), 1, "only the last one, until the next film")

    def test_failed_plan_says_why_and_leaves_nothing(self):
        self.llm.status = 401
        self.assertTrue(self.generate(review="1").get_json()["ok"])
        self.wait_idle()
        status = self.status()
        self.assertEqual(status["returncode"], 1)
        self.assertTrue(any("Gemini failed" in line["text"] for line in status["lines"]), status["lines"])
        self.assertEqual(list_runs(), [])
        self.assertIsNone(status["queue"]["results"][-1]["run_id"])
        self.assertIsNotNone(status["queue"]["results"][-1]["job_id"])

    def test_a_failure_without_a_saved_run_keeps_its_settings(self):
        self.llm.status = 401
        self.assertTrue(self.generate(review="1", prompt="a fox crossing the snow").get_json()["ok"])
        self.wait_idle()
        failure = self.status()["queue"]["results"][-1]
        self.assertTrue(failure["recoverable"])
        self.assertNotIn("job", failure, "its command line and environment stay on the server")
        image = webapp.run_queue.recoverable()[-1]["image"]
        video_panel.clean_inputs()
        self.assertTrue(os.path.exists(image), "its upload outlasts the cleanup")

        reply = self.client.post(f"/queue/run/failed/{failure['job_id']}/requeue").get_json()
        self.assertTrue(reply["ok"])
        status = self.status()
        self.assertFalse(any(result.get("job_id") == failure["job_id"] for result in status["queue"]["results"]))
        pending = next(item for item in status["queue"]["items"] if item["id"] == reply["id"])
        self.assertTrue(pending["later"], "back in Pending, not started")
        edit = self.client.post(f"/queue/run/edit/{reply['id']}").get_json()
        self.assertTrue(edit["ok"], edit)
        self.assertEqual(edit["form"]["prompt"], ["a fox crossing the snow"])
        self.assertEqual(self.client.post(f"/queue/run/failed/{failure['job_id']}/requeue").status_code, 404)

    def test_bad_forms_are_refused(self):
        for fields, expected in (
            ({"prompt": ""}, "what should happen"),
            ({"image": None}, "image"),
            ({"image": (io.BytesIO(b"not an image"), "x.png")}, "isn't an image"),
            ({"duration": "4"}, "5-600"),
            ({"duration": "605"}, "5-600"),
            ({"duration": "soon"}, "whole number"),
            ({"start": "sideways"}, "start mode"),
            ({"llm": "gpt"}, "Unknown LLM"),
            ({"size": "big"}, "1280x736"),
        ):
            reply = self.generate(**fields)
            self.assertEqual(reply.status_code, 400, fields)
            self.assertIn(expected, reply.get_json()["error"])
        self.assertEqual(self.llm.requests, [])

    def test_chosen_llm_without_a_key_is_refused(self):
        with mock.patch.object(video_panel.planner, "llm_configured", return_value=False):
            reply = self.generate()
        self.assertEqual(reply.status_code, 400)
        self.assertIn("no credentials", reply.get_json()["error"])

    def test_an_oversized_image_says_so(self):
        reply = self.generate(image=(io.BytesIO(b"x" * (webapp.MAX_UPLOAD_BYTES + 1)), "huge.png"))
        self.assertEqual(reply.status_code, 413)
        self.assertIn("MB", reply.get_json()["error"])

    def test_nothing_outside_the_folders_can_be_reached(self):
        secret = os.path.join(paths.DATA_ROOT, "secret.mp4")
        with open(secret, "w") as f:
            f.write("x")
        self.addCleanup(os.remove, secret)
        for url in ("/videos/output/..%2Fsecret.mp4", "/download/video/..%2Fsecret.mp4", "/videos/nowhere/secret.mp4"):
            self.assertEqual(self.client.get(url).status_code, 404, url)
        self.assertEqual(self.client.post("/delete/video/..%2Fsecret.mp4").status_code, 404)
        self.assertTrue(os.path.exists(secret))
        for bad_id in ("..", "run_1", "..%2F..%2Fetc"):
            self.assertEqual(self.client.get(f"/runs/{bad_id}").status_code, 404, bad_id)

    # --- Workflows saved in ComfyUI ---

    def save_workflows(self):
        broken = saved_workflow()
        next(n for n in broken["nodes"] if n["id"] == 1)["widgets_values"] = ["gone.safetensors"]
        self.comfy.saved, self.comfy.object_info = {"wan.json": saved_workflow(), "broken.json": broken,
                                                    "r2v.json": reference_workflow(), "t2v.json": text_only_workflow()}, OBJECT_INFO

    def test_saved_workflows_only_list_what_runs_and_say_why_elsewhere(self):
        self.save_workflows()
        reply = self.client.get("/api/workflows?pipeline=video").get_json()
        self.assertTrue(reply["online"])
        with open(os.path.join(webapp.SAVED_WORKFLOWS_DIR, "not_listed.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"broken": "Needs gone.safetensors, which isn't installed."})
        self.assertEqual(self.client.get("/api/workflows?pipeline=shorts").get_json()["workflows"], [], "none are tuned for Shorts")
        self.assertEqual(reply["workflows"], [
            {"name": "r2v.json", "label": "r2v", "takes": {"min_images": 0, "max_images": 20}, "clip_seconds": [5, 10, 8], "openh3": False, "h3_multishot": False, "h3_director": False},
            {"name": "t2v.json", "label": "t2v", "takes": {"min_images": 0, "max_images": 0, "options": SAVED_OPTIONS}, "clip_seconds": [5, 10, 8], "openh3": False, "h3_multishot": False, "h3_director": False},
            {"name": "wan.json", "label": "wan", "family": "wan", "family_label": "Wan", "takes": {"min_images": 0, "max_images": 1, "options": SAVED_OPTIONS}, "clip_seconds": [5, 10, 8], "openh3": False, "h3_multishot": False, "h3_director": False}],
            "each with the workflow's own options: a KSampler's steps here; and its model family, here by its name")

    def test_a_films_workflow_options_are_used_and_kept(self):
        self.save_workflows()
        self.assertTrue(self.generate(workflow="wan.json", opt_steps="12").get_json()["ok"])
        self.wait_idle()
        run = self.only_run()
        self.assertTrue(run.final, [l["text"] for l in webapp.job.lines][-15:])
        self.assertEqual(run.options, {"steps": "12", "negative": "saved negative", "model_file": "model.safetensors"}, "what was chosen, and the rest as the workflow has it")
        self.assertTrue(all(p["prompt"]["6"]["inputs"]["steps"] == 12 for p in self.comfy.prompts), "every clip")
        clips = len(self.comfy.prompts)
        film = os.path.basename(run.final)
        self.assertTrue(film.endswith("_wan.mp4") and run.id not in film, "<title>_<workflow>.mp4")
        self.wait_until(lambda: next(v for v in webapp.list_videos("video") if v["name"] == film)["resolution"] is not None, "video metadata")
        listed = next(v for v in webapp.list_videos("video") if v["name"] == film)
        self.assertEqual(listed["resolution"], "64x64")
        self.assertGreater(listed["duration"], 0)
        self.assertEqual(listed["llm"], run.llm)
        # The same again: what it was made with, and the image it was given.
        settings = self.client.get(f"/runs/{run.id}").get_json()["settings"]
        self.assertEqual((settings["workflow"], settings["options"], settings["images"]), ("wan.json", {"steps": "12", "negative": "saved negative", "model_file": "model.safetensors"}, 1))
        # Every field of the form it was queued with, so it reopens exactly as it was made.
        self.assertEqual((settings["form"]["workflow"], settings["form"]["opt_steps"]), ("wan.json", "12"))
        self.assertEqual((settings["prompt_mode"], settings["llm"]), ("llm", run.llm))
        self.assertEqual(self.client.get(f"/runs/{run.id}/inputs/image/1").status_code, 200)
        self.assertEqual(self.client.get(f"/runs/{run.id}/inputs/image/2").status_code, 404)
        self.assertEqual(self.client.get(f"/runs/{run.id}/inputs/secret/1").status_code, 404)
        self.assertEqual((listed["run"], listed["model"]), (run.id, "wan"), "the film still finds its run, and shows its workflow")
        self.assertTrue(self.client.post(f"/runs/{run.id}/redo/1").get_json()["ok"])
        self.wait_idle()
        self.assertEqual(os.path.basename(self.only_run().final), film, "made again, it keeps its name")
        self.assertEqual(self.comfy.prompts[clips]["prompt"]["6"]["inputs"]["steps"], 12, "a shot made again is made the same way")
        self.assertEqual(self.generate(workflow="wan.json", opt_steps="0").status_code, 400)

    def test_a_run_renders_with_the_chosen_workflow_and_keeps_it(self):
        self.save_workflows()
        self.assertEqual(self.generate(workflow="broken.json").status_code, 400)
        self.assertEqual(self.generate(workflow="nowhere.json").status_code, 400)
        self.assertTrue(self.generate(workflow="wan.json").get_json()["ok"])
        self.wait_idle()

        run = self.only_run()
        self.assertTrue(run.final, [l["text"] for l in webapp.job.lines][-15:])
        self.assertEqual(os.path.basename(run.workflow), "wan.json")
        sent = self.comfy.prompts[0]["prompt"]
        self.assertEqual(sent["2"]["inputs"]["text"], "Prompt number 1.")
        self.assertEqual(sent["3"]["inputs"]["text"], "saved negative")
        self.assertEqual(sent["4"]["inputs"]["image"], "uploaded.png")
        seconds = run.shots[0]["seconds"]
        self.assertEqual(sent["5"]["inputs"]["length"], seconds * 24 + 1, "in frames, at the workflow's 24 fps")
        self.assertEqual((sent["5"]["inputs"]["width"], sent["5"]["inputs"]["height"]), (64, 64))
        self.assertIs(sent["11"]["inputs"]["save_output"], False)

        rendered = len(self.comfy.prompts)
        self.assertTrue(self.client.post(f"/runs/{run.id}/redo/8").get_json()["ok"])
        self.wait_idle()
        self.assertEqual(len(self.comfy.prompts), rendered + 1)
        self.assertIn("5", self.comfy.prompts[-1]["prompt"], "the redo uses it too")

    def test_without_an_image_the_input_comes_out_of_the_workflow(self):
        self.save_workflows()
        self.assertTrue(self.generate(workflow="wan.json", image=None).get_json()["ok"])
        self.wait_idle()
        run = self.only_run()
        self.assertTrue(run.final, [l["text"] for l in webapp.job.lines][-15:])
        self.assertEqual(run.image_count, 0)
        first, second = (p["prompt"] for p in self.comfy.prompts[:2])
        self.assertNotIn("start_image", first["5"]["inputs"], "text only, so it doesn't load the saved example")
        self.assertEqual(second["5"]["inputs"]["start_image"], ["4", 0], "after that, it continues from the last frame")
        self.assertEqual(second["4"]["inputs"]["image"], "uploaded.png")
        self.assertEqual(len(self.comfy.uploads), len(self.comfy.prompts) - 1)

    def test_a_text_only_workflow_takes_no_image(self):
        self.save_workflows()
        self.assertEqual(self.generate(workflow="t2v.json").status_code, 400, "it has nowhere to put an image")
        self.assertTrue(self.generate(workflow="t2v.json", image=None).get_json()["ok"])
        self.wait_idle()
        run = self.only_run()
        self.assertTrue(run.final, [l["text"] for l in webapp.job.lines][-15:])
        self.assertEqual(run.start, "image", "nothing to start the next clip on")
        self.assertEqual(self.comfy.uploads, [])

    def test_a_reference_workflow_gets_every_clip_all_its_images(self):
        self.save_workflows()
        image = lambda: (io.BytesIO(png_bytes()), "ref.png")
        too_many = {f"image_{number}": image() for number in range(2, 22)}
        self.assertEqual(self.generate(workflow="r2v.json", **too_many).status_code, 400, "twenty references at most")
        self.assertTrue(self.generate(workflow="r2v.json", image_2=image()).get_json()["ok"])
        self.wait_idle()
        run = self.only_run()
        self.assertTrue(run.final, [l["text"] for l in webapp.job.lines][-15:])
        self.assertEqual((run.image_count, run.start), (2, "image"))
        for sent in (p["prompt"] for p in self.comfy.prompts):
            self.assertEqual((sent["2"]["inputs"]["image"], sent["1"]["inputs"]["image"]), ("uploaded.png", "uploaded.png"))
            self.assertEqual(sent["6"]["inputs"]["width"], 64, "the size picker's link is replaced")
            self.assertEqual(sent["3"]["inputs"]["value"][:6], "Prompt")
            added = [node_id for node_id, node in sent.items() if "added by the pipeline" in node["_meta"]["title"]]
            self.assertEqual(added, [], "the references left empty come out, with their links")
            self.assertEqual(sorted(name for name in sent["6"]["inputs"] if name.startswith("ref_images")),
                             ["ref_images.ref_image_0", "ref_images.ref_image_1"])
        self.assertTrue(os.path.exists(run.image_paths[1]))
        guide = self.llm.requests[0]["parts"][-1]["text"]
        self.assertIn("<Picture 2> adds to it", guide, "extra context, by default")
        self.assertNotIn("for you alone", guide, "the video model sees this one")

    def test_the_built_in_workflow_still_needs_its_image(self):
        self.assertEqual(self.generate(image=None).status_code, 400)
        image = lambda: (io.BytesIO(png_bytes()), "b.png")
        self.assertEqual(self.generate(image_2=image(), image_3=image()).status_code, 400)

    def test_image_2_needs_an_image_1_to_add_to(self):
        self.save_workflows()
        image = lambda: (io.BytesIO(png_bytes()), "b.png")
        for workflow in ("", "wan.json", "r2v.json"):
            reply = self.generate(workflow=workflow, image=None, image_2=image())
            self.assertEqual(reply.status_code, 400, workflow)
            self.assertIn("in order", reply.get_json()["error"])
        self.assertEqual(self.generate(workflow="t2v.json", image_2=image()).status_code, 400)
        self.assertEqual(self.llm.requests, [])

    def test_an_unknown_role_for_image_2_is_refused(self):
        reply = self.generate(image_2_role="villain")
        self.assertEqual(reply.status_code, 400)
        self.assertIn("image 2", reply.get_json()["error"])

    def test_with_one_input_image_2_reaches_the_clips_through_the_prompts(self):
        first, second = png_bytes((200, 10, 30)), png_bytes((10, 30, 200))
        self.assertTrue(self.generate(image=(io.BytesIO(first), "a.png"), image_2=(io.BytesIO(second), "b.png")).get_json()["ok"])
        self.wait_idle()
        run = self.only_run()
        self.assertTrue(run.final, [l["text"] for l in webapp.job.lines][-15:])
        self.assertEqual((run.image_count, run.start), (1, "chain"), "still a continuous take from image 1")
        self.assertEqual(len(run.image_paths), 1)

        content = self.llm.requests[0]["parts"]
        self.assertEqual([next(iter(part)) for part in content], ["image", "image", "text"], "the LLM sees both")
        self.assertIn("for you alone", content[-1]["text"])
        self.assertIn("It shows a place", content[-1]["text"], "extra context, by default")
        # Every clip after the first starts on the last frame, and none of them starts on image 2.
        with Image.open(run.image_path) as kept:
            self.assertEqual(kept.getpixel((0, 0)), (200, 10, 30), "the run keeps image 1 as its first frame")
        with open(run.image_path, "rb") as f:
            self.assertTrue(self.comfy.uploads[0].startswith(f.read()))
        self.assertEqual(len(self.comfy.uploads), len(self.comfy.prompts))
        self.assertTrue(any("only reaches them through" in l["text"] for l in webapp.job.lines))

    def test_image_2_can_be_another_character(self):
        self.assertTrue(self.generate(image_2=(io.BytesIO(png_bytes()), "b.png"), image_2_role="character").get_json()["ok"])
        self.wait_idle()
        guide = self.llm.requests[0]["parts"][-1]["text"]
        self.assertIn("another character", guide)
        self.assertIn("describe how they look in full", guide)
        self.assertNotIn("It shows a place", guide)

    def test_each_image_sends_its_role(self):
        flags, error = video_panel.build_options({"image_2_role": "view", "image_3_role": "place", "image_5_role": "character"})
        self.assertIsNone(error)
        self.assertEqual([flags[i + 1] for i, flag in enumerate(flags) if flag == "--image-role"], ["view", "place"],
                         "in order, up to the first box without one")
        self.assertIn("image 3", video_panel.build_options({"image_2_role": "view", "image_3_role": "villain"})[1])

    def test_saved_workflows_stay_listed_with_comfyui_off(self):
        self.save_workflows()
        self.client.get("/api/workflows")
        comfyui._comfyui_cache.update(at=0.0)
        with mock.patch.dict(os.environ, {"COMFYUI_URL": "http://127.0.0.1:9"}):
            reply = self.client.get("/api/workflows").get_json()
            self.assertFalse(reply["online"])
            self.assertEqual(reply["workflows"], [
                {"name": "r2v.json", "label": "r2v", "takes": {"min_images": 0, "max_images": 20}, "clip_seconds": [5, 10, 8], "openh3": False, "h3_multishot": False, "h3_director": False},
                {"name": "t2v.json", "label": "t2v", "takes": {"min_images": 0, "max_images": 0, "options": SAVED_OPTIONS}, "clip_seconds": [5, 10, 8], "openh3": False, "h3_multishot": False, "h3_director": False},
                {"name": "wan.json", "label": "wan", "family": "wan", "family_label": "Wan", "takes": {"min_images": 0, "max_images": 1, "options": SAVED_OPTIONS}, "clip_seconds": [5, 10, 8], "openh3": False, "h3_multishot": False, "h3_director": False}])
            self.assertEqual(os.path.basename(video_panel.chosen_workflow({"workflow": "wan.json"})[0]["COMFYUI_WORKFLOW"]), "wan.json")
        comfyui._comfyui_cache.update(at=0.0)

    def test_the_log_says_what_each_line_is(self):
        self.assertEqual([jobs.line_kind(text) for text in ("▶ Stage 1/3: Plan", "❌ failed", "⚠️ careful", "✅ Done", "🎛️ ComfyUI · Sampling · 4s", "plain")],
                         ["stage", "err", "warn", "ok", "comfy", ""])
        webapp.job.log("🎛️ ComfyUI · Sampling · 4s")
        self.assertEqual(webapp.job.lines[-1]["k"], "comfy")

    def test_the_workflow_of_the_last_run_can_be_looked_at(self):
        self.save_workflows()
        self.comfy.saved["video_wan.json"] = saved_workflow()
        self.client.get("/api/workflows?pipeline=video")
        path = os.path.join(webapp.SAVED_WORKFLOWS_DIR, "video_wan.json")
        saved = webapp.job.workflow
        try:
            webapp.job.workflow = None
            self.assertEqual(self.client.get("/api/run-workflow").status_code, 404)
            webapp.job.workflow = {"path": path, "pipeline": "video", "options": {"steps": "7"}}
            reply = self.client.get("/api/run-workflow").get_json()
            self.assertEqual(reply["name"], "wan")
            self.assertEqual(next(option for option in reply["options"] if option["label"] == "Steps")["value"], "7")
            sampler = next(node for node in reply["nodes"] if node["type"] == "KSampler")
            self.assertEqual(sampler["inputs"]["steps"], "7", "the options this run was started with")
        finally:
            webapp.job.workflow = saved

    def test_workflow_display_names_keep_identifiers(self):
        self.comfy.saved, self.comfy.object_info = {"video_Test Name.json": saved_workflow()}, OBJECT_INFO
        reply = self.client.get("/api/workflows?pipeline=video").get_json()["workflows"]
        self.assertEqual([(w["name"], w["label"]) for w in reply], [("video_Test Name.json", "Test Name")])
        self.assertEqual(webapp.display_label("folder\\IMAGE_Test Name.json"), "folder\\Test Name")
        self.assertEqual(webapp.display_label("shorts_name_shorts.json"), "name_shorts")
        self.assertEqual(webapp.display_label("image_.json"), "image_")
        self.assertEqual(webapp.display_label("other_name.json"), "other_name")
        self.assertEqual(video_panel.chosen_workflow({"workflow": "video_missing.json"})[2],
                         "ComfyUI has no saved workflow called missing any more.")
        self.assertEqual(image_panel.chosen_workflow({"workflow": "image_missing.json"})[2],
                         "ComfyUI has no saved workflow called missing any more.")
        self.assertEqual(shorts_panel.saved_workflow_path("shorts_missing.json")[1],
                         "ComfyUI has no saved workflow called missing any more.")



    def test_the_built_in_workflow_is_still_the_default(self):
        self.assertEqual(video_panel.chosen_workflow({}), ({}, video_panel.BUILT_IN_TAKES, None))
        self.assertEqual(video_panel.chosen_workflow({"workflow": ""}), ({}, video_panel.BUILT_IN_TAKES, None))
        self.assertIn(b'<select id="videoWorkflow"', self.client.get("/").data)

    @unittest.skipUnless(os.name == "nt", "File Explorer is Windows only")
    def test_open_folder_only_on_this_pc(self):
        with mock.patch.object(webapp.os, "startfile") as startfile:
            self.assertTrue(self.client.post("/folders/uploaded/open").get_json()["ok"])
            startfile.assert_called_once_with(SHORTS_UPLOADED)
            self.assertTrue(os.path.isdir(SHORTS_UPLOADED), "it exists before the first upload")
            startfile.reset_mock()
            self.assertEqual(self.client.post("/folders/nowhere/open").status_code, 404)
            phone = {"REMOTE_ADDR": "192.168.1.20"}
            self.assertEqual(self.client.post("/folders/output/open", environ_base=phone).status_code, 403)
            startfile.assert_not_called()
            self.assertIn(b'File Explorer." hidden>', self.client.get("/", environ_base=phone).data)
        self.assertNotIn(b'File Explorer." hidden>', self.client.get("/").data)

    def test_upload_needs_keys(self):
        self.assertEqual(self.client.post("/publish", data={"privacy": "private"}).status_code, 400)
        self.assertIn(b"disabled title", self.client.get("/").data)

    def test_upload_queue(self):
        os.makedirs(SHORTS_READY, exist_ok=True)
        name = "short_20261101_120000_ltx.mp4"
        make_clip(os.path.join(SHORTS_READY, name), 1)
        self.addCleanup(lambda: os.path.exists(os.path.join(SHORTS_READY, name)) and os.remove(os.path.join(SHORTS_READY, name)))
        fake_upload = [sys.executable, "-c", "print('uploading')"]
        keys = {"YOUTUBE_CLIENT_ID": "a", "YOUTUBE_CLIENT_SECRET": "b", "YOUTUBE_REFRESH_TOKEN": "c"}
        with mock.patch.dict(os.environ, keys):
            with mock.patch.object(webapp.uploads, "start", wraps=lambda argv, env=None, keep_log=False, pipeline="shorts": jobs.Job.start(webapp.uploads, fake_upload)) as start:
                self.assertEqual(self.client.post("/publish", data={"video": name, "privacy": "unlisted"}).get_json(), {"ok": True, "queued": False})
                self.assertEqual(self.client.post("/publish", data={"video": name}).status_code, 409, "it's already claimed")
                self.wait_until(lambda: webapp.uploads.idle, "the upload to end")
                self.assertEqual(start.call_args.args[0][-3:], ["--privacy", "unlisted", name])
        webapp.upload_queue.pending()

    # --- Sign in and restarts ---

    def test_other_themes_colours_reach_the_page(self):
        """In the page's head: base.css is static, where a theme's template code would never run."""
        with open(os.path.join(ROOT, "panel", "static", "css", "base.css"), encoding="utf-8") as f:
            self.assertNotRegex(f.read(), r"\{\{|\{%", "no template code in a static stylesheet")
        nord = webapp.settings.THEMES["nord"]
        with mock.patch.dict(os.environ, {"APP_PASSWORD": ""}),                 mock.patch.object(webapp.settings, "load", return_value={**webapp.settings.DEFAULTS, "theme": "nord"}):
            page = self.client.get("/").get_data(as_text=True)
        self.assertIn(f':root[data-theme="nord"] {{\n  --bg: {nord[1]}; --panel: {nord[2]};', page)
        self.assertIn(f'<meta name="theme-color" content="{nord[1]}">', page)
        self.assertIn('<html lang="en" data-theme="nord"', page)

    def test_page_shows_only_once_styled_and_scripted(self):
        """No flash of every section and button as it opens: an installed app opens afresh each time."""
        with mock.patch.dict(os.environ, {"APP_PASSWORD": ""}):
            page = self.client.get("/").get_data(as_text=True)
        head, body = page.split("</head>", 1)
        self.assertEqual(len(re.findall(r'<link rel="stylesheet"', head)), 9, "base.css and the page's 8, all in the head")
        self.assertNotIn('rel="stylesheet"', body)
        with open(os.path.join(ROOT, "panel", "static", "bootstrap.js"), encoding="utf-8") as f:
            bootstrap = f.read()
        self.assertIn("'starting'", bootstrap)
        self.assertIn("document.addEventListener('DOMContentLoaded'", bootstrap,
                      "shown once the scripts have run, even if one of them throws")

    def test_password(self):
        with mock.patch.dict(os.environ, {"APP_PASSWORD": "open sesame"}):
            client = webapp.app.test_client()
            self.assertEqual(client.get("/").status_code, 302)
            self.assertEqual(client.get("/api/status").status_code, 302)
            self.assertEqual(client.post("/generate/video").status_code, 302)
            page = with_styles(client.get("/login").get_data(as_text=True))
            self.assertIn(":root { --accent: var(--neutral); }", page, "the way in is Status's silver")
            self.assertIn('<span class="spinner" aria-hidden="true"></span><span id="loginLabel">Sign in</span>', page)
            self.assertRegex(page, r'<script defer src="/static/login\.js(\?v=\d+)?"></script>', "its script, versioned as the page's are")
            with open(os.path.join(ROOT, "panel", "static", "login.js"), encoding="utf-8") as f:
                self.assertIn("form.classList.add('busy');", f.read(), "sent, it shows it is signing in")
            self.assertNotIn('class="card wrong"', page)
            wrong = client.post("/login", data={"password": "nope"}).get_data(as_text=True)
            self.assertIn("Wrong password", wrong)
            self.assertIn('class="card wrong"', wrong, "a wrong password shakes the card")
            self.assertEqual(client.get("/").status_code, 302)
            reply = client.post("/login?next=//evil.example", data={"password": "open sesame"})
            self.assertEqual(reply.status_code, 302)
            self.assertNotIn("evil", reply.headers["Location"], "a link can't send you elsewhere after signing in")
            self.assertEqual(client.get("/").status_code, 200)
            self.assertIn(b'id="settingsBtn"', client.get("/").data)

    def test_queue_comes_back_on_hold_after_a_restart(self):
        path = os.path.join(self.temp, "queue.json")
        item = {"id": 4, "label": "a film", "detail": "", "argv": ["x"], "env": {}, "estimate": 60}
        with open(path, "w", encoding="utf-8") as f:
            json.dump([item], f)
        queue = jobs.JobQueue(jobs.Job(), lambda item: None, path=path)
        self.assertTrue(queue.held)
        self.assertEqual(queue.snapshot()["items"][0]["label"], "a film")
        with open(path, "w", encoding="utf-8") as f:
            f.write("{broken")
        broken = jobs.JobQueue(jobs.Job(), lambda item: None, path=path)
        self.assertEqual(broken.items, [])
        self.assertTrue(broken.persistence_error)
        self.assertTrue(broken.held, "a corrupt queue cannot start or be silently reset")

    def test_queue_snapshot_exposes_continued_run_for_prompts(self):
        queue = jobs.JobQueue(jobs.Job(), lambda item: None)
        queue.held = True
        queue.items = [{"id": 3, "label": "continued", "pipeline": "video", "resume": "run_1",
                        "argv": ["private"], "env": {"secret": "private"}},
                       {"id": 4, "label": "new", "pipeline": "image", "argv": ["private"]},
                       {"id": 5, "label": "upscale", "pipeline": "image", "resume": "image_1",
                        "argv": ["-m", "pipelines.image.upscale", "--resume", "image_1"]},
                       {"id": 6, "label": "redo", "pipeline": "video", "resume": "run_1",
                        "argv": ["--resume", "run_1", "--redo", "1"]}]
        with mock.patch.object(jobs, "run_facts", return_value={}):
            items = queue.snapshot()["items"]
        item = items[0]
        self.assertEqual(item["resume"], "run_1")
        self.assertEqual([entry["continuation"] for entry in items], [True, False, False, False])
        self.assertNotIn("argv", item)
        self.assertNotIn("env", item)

    def test_settings_are_saved_and_checked(self):
        path = os.path.join(self.temp, "settings.json")
        with mock.patch.object(webapp.settings, "PATH", path), mock.patch.object(comfyui, "apply_comfyui_priority"):
            self.assertFalse(self.client.get("/api/settings").get_json()["settings"]["low_priority"])
            saved = self.client.post("/api/settings", json={"low_priority": True, "default_workflow": {"image": "image_x", "bogus": "y"}}).get_json()
            self.assertTrue(saved["settings"]["low_priority"])
            self.assertEqual(saved["settings"]["default_workflow"], {"shorts": "", "video": "", "image": "image_x", "music": ""})
            self.assertFalse(saved["settings"]["pin_progress"], "the progress bar is not pinned until asked")
            self.assertTrue(self.client.post("/api/settings", json={"pin_progress": True}).get_json()["settings"]["pin_progress"])
            self.assertTrue(webapp.settings.load()["pin_progress"], "kept")
            self.assertTrue(saved["settings"]["top_progress"], "the progress bar at the top is on until turned off")
            self.assertFalse(saved["settings"]["status_progress"])
            both = self.client.post("/api/settings", json={"top_progress": False, "status_progress": True}).get_json()["settings"]
            self.assertEqual((both["top_progress"], both["status_progress"]), (False, True))
            # Swiping between pages: on, coming in with a push at normal speed, until chosen; only the kinds and speeds there are.
            self.assertEqual((saved["settings"]["page_swipe"], saved["settings"]["page_animation"], saved["settings"]["page_speed"]), (True, "push", "normal"))
            self.assertFalse(self.client.post("/api/settings", json={"page_swipe": False}).get_json()["settings"]["page_swipe"])
            turned = self.client.post("/api/settings", json={"page_animation": "flip", "page_speed": "fast"}).get_json()["settings"]
            self.assertEqual((turned["page_animation"], turned["page_speed"]), ("flip", "fast"))
            self.assertEqual(self.client.post("/api/settings", json={"page_animation": "spin"}).status_code, 400)
            self.assertEqual(self.client.post("/api/settings", json={"page_speed": "ludicrous"}).status_code, 400)
            self.assertTrue(webapp.settings.load()["low_priority"], "kept in the file")
            self.assertEqual(self.client.post("/api/settings", json={"h3_model": "qwen3-14b"}).get_json()["settings"]["h3_model"], "qwen3-14b")
            self.assertEqual(self.client.post("/api/settings", json={"h3_model": "unknown"}).status_code, 400)
            self.assertEqual(webapp.settings.load()["h3_model"], "qwen3-14b")
            self.assertEqual(webapp.priority_flags(), webapp.BELOW_NORMAL)
            saved = self.client.post("/api/settings", json={"reserve_ram_gb": "8"}).get_json()["settings"]
            self.assertEqual(saved["reserve_ram_gb"], 8)
            self.assertEqual(self.client.post("/api/settings", json={"reserve_ram_gb": 999}).get_json()["settings"]["reserve_ram_gb"], webapp.settings.MAX_RESERVE_GB)
            self.assertEqual(self.client.post("/api/settings", json={"reserve_ram_gb": "x"}).get_json()["settings"]["reserve_ram_gb"], 3, "unreadable: the 3 GB default")
            bat = os.path.join(self.temp, "run.bat")
            with open(bat, "w") as f:
                f.write("python main.py --enable-manager\n")
            self.client.post("/api/settings", json={"reserve_ram_gb": 8})
            self.assertTrue(comfyui.comfyui_command(bat).endswith("--disable-auto-launch --cache-ram 8"))
            self.client.post("/api/settings", json={"reserve_ram_gb": 0})
            self.assertTrue(comfyui.comfyui_command(bat).endswith("--cache-ram 3"), "unset, ComfyUI keeps 3 GB free")
            self.assertEqual(self.client.post("/api/settings", data="no").status_code, 400)
            self.assertIn("disk", self.client.get("/api/settings").get_json())

    def test_theme_selection_is_saved_validated_and_rendered(self):
        path = os.path.join(self.temp, "settings.json")
        with mock.patch.object(webapp.settings, "PATH", path):
            self.assertEqual(self.client.get("/api/settings").get_json()["settings"]["theme"], "standard")
            page = self.client.get("/").get_data(as_text=True)
            self.assertEqual(page.count('class="theme-choice"'), 16)
            self.assertIn('data-theme="standard"', page)
            for theme in ("nord", "amoled", "solarized"):
                self.assertIn(f'data-theme="{theme}"', page)
            self.assertEqual(self.client.post("/api/settings", json={"theme": "nord"}).get_json()["settings"]["theme"], "nord")
            self.assertEqual(webapp.settings.load()["theme"], "nord")
            self.assertIn('<html lang="en" data-theme="nord">', self.client.get("/").get_data(as_text=True))
            for invalid in ("unknown", [], None):
                self.assertEqual(self.client.post("/api/settings", json={"theme": invalid}).status_code, 400)
                self.assertEqual(webapp.settings.load()["theme"], "nord")

    def test_output_order_is_kept_and_hidden_batches_keep_their_slots(self):
        path = os.path.join(self.temp, "settings.json")
        with mock.patch.object(webapp.settings, "PATH", path):
            ids = ["image:a", "film:hidden.mp4", "image:b", "image:c"]
            self.assertTrue(self.client.post("/api/settings", json={"output_order": ids}).get_json()["ok"])
            reply = self.client.post("/api/settings", json={"output_order": ["image:new", "image:c", "image:b", "image:a"]})
            expected = ["image:new", "image:c", "film:hidden.mp4", "image:b", "image:a"]
            self.assertEqual(reply.get_json()["settings"]["output_order"], expected)
            self.client.post("/api/settings", json={"theme": "nord"})
            self.assertEqual(webapp.settings.load()["output_order"], expected)
            for invalid in (None, ["image:a", "image:a"], ["bogus:a"], ["image:"], [False]):
                self.assertEqual(self.client.post("/api/settings", json={"output_order": invalid}).status_code, 400)
                self.assertEqual(webapp.settings.load()["output_order"], expected)

    def test_gpu_heat_guard_restarts_once_above_78_and_rearms_at_75(self):
        from panel.gpu_guard import GPUHeatGuard

        note = mock.Mock()
        guard = GPUHeatGuard(note)
        with mock.patch("panel.gpu_guard.restart_afterburner") as restart:
            for temperature in (None, 75, 78):
                guard.check(temperature)
            restart.assert_not_called()
            for temperature in (79, 81, 80, 77, 79):
                guard.check(temperature)
            self.assertEqual(restart.call_count, 1)
            guard.check(75)
            guard.check(79)
            self.assertEqual(restart.call_count, 2)
            guard.check(75)
            restart.side_effect = OSError("Access denied")
            guard.check(79)
            self.assertIn("Access denied", note.call_args.args[0])
            guard.check(80)
            self.assertEqual(restart.call_count, 3, "a failed restart does not loop while hot")

    def test_gpu_heat_guard_follows_its_settings(self):
        from panel.gpu_guard import GPUHeatGuard

        config = {"gpu_guard": True, "gpu_restart_above": 70, "gpu_rearm_at": 60, "gpu_profile": 5}
        guard = GPUHeatGuard(mock.Mock(), lambda: config)
        with mock.patch("panel.gpu_guard.restart_afterburner") as restart:
            guard.check(71)
            restart.assert_called_once_with(5)
            guard.check(65)
            guard.check(72)
            self.assertEqual(restart.call_count, 1, "not again until cooled to the cool-down temperature")
            guard.check(60)
            config["gpu_guard"] = False
            guard.check(90)
            self.assertEqual(restart.call_count, 1, "switched off, it only watches")

    def test_afterburner_profile_follows_the_runs(self):
        from panel import gpu_guard

        config = {"gpu_guard": True, "gpu_restart_above": 78, "gpu_rearm_at": 75, "gpu_profile": 3, "gpu_profile_generating": 4}
        running, clock, notes = [False], [100.0], []
        guard = gpu_guard.GPUHeatGuard(notes.append, lambda: config, generating=lambda: running[0])
        with mock.patch.dict(gpu_guard.state, {"running": True}), \
                mock.patch.object(gpu_guard, "apply_profile") as apply, \
                mock.patch.object(gpu_guard.time, "monotonic", side_effect=lambda: clock[0]), \
                mock.patch.object(gpu_guard, "restart_afterburner") as restart:
            guard.check(60)
            self.assertEqual(apply.call_args_list, [mock.call(3)], "the panel starting: the idle profile")
            running[0] = True
            guard.check(60)
            guard.check(60)
            self.assertEqual(apply.call_args_list[1:], [mock.call(4)], "a run starting: the generating one, once")
            guard.check(80)
            restart.assert_called_once_with(4)  # Hot mid-run: back with the generating profile
            running[0] = False
            clock[0] += gpu_guard.IDLE_AFTER - 1
            guard.check(60)
            self.assertEqual(apply.call_count, 2, "between two queued runs it stays on the generating profile")
            clock[0] += 2
            guard.check(60)
            self.assertEqual(apply.call_args, mock.call(3), "done: back to the idle one")
            running[0] = True
            guard.check(60)
            guard.back_to_idle()
            self.assertEqual([c.args[0] for c in apply.call_args_list[-2:]], [4, 3], "the panel exiting mid-run: idle again")
            apply.reset_mock()
            guard.back_to_idle()
            apply.assert_not_called()
            # A profile picked by hand in Settings stays until a run starts or ends.
            running[0], clock[0] = False, clock[0] + 100
            guard.check(60)
            apply.reset_mock()
            guard.choose(5)
            guard.check(60)
            apply.assert_not_called()
            running[0] = True
            guard.check(60)
            self.assertEqual(apply.call_args_list, [mock.call(4)], "a run starting: the generating one again")
            apply.reset_mock()
            # A failure is said once, not every check.
            running[0], clock[0] = False, clock[0] + 100
            guard.applied = 4
            apply.side_effect = RuntimeError("needs administrator rights")
            guard.check(60)
            guard.check(60)
            self.assertEqual(apply.call_count, 1)
            self.assertIn("needs administrator rights", notes[-1])
            # Off, or Afterburner not running: left alone.
            apply.reset_mock()
            guard.applied, running[0] = None, True
            gpu_guard.state["running"] = False
            guard.check(60)
            gpu_guard.state["running"], config["gpu_guard"] = True, False
            guard.check(60)
            apply.assert_not_called()

    def test_apply_profile_uses_its_task_and_says_how_to_make_it(self):
        from panel import gpu_guard

        with mock.patch.object(gpu_guard, "_start_task", return_value=True) as task, \
                mock.patch.object(gpu_guard.subprocess, "Popen") as launch:
            gpu_guard.apply_profile(4)
        task.assert_called_once_with(r"gen-center\Afterburner Profile4")
        launch.assert_not_called()
        needs_admin = OSError("The requested operation requires elevation")
        needs_admin.winerror = gpu_guard.ELEVATION_REQUIRED
        with mock.patch.object(gpu_guard, "_start_task", return_value=False), \
                mock.patch.object(gpu_guard, "_afterburners", return_value=[]), \
                mock.patch.object(gpu_guard.os.path, "isfile", return_value=True), \
                mock.patch.object(gpu_guard.subprocess, "Popen", side_effect=needs_admin), \
                self.assertRaisesRegex(RuntimeError, "afterburner_profiles.ps1"):
            gpu_guard.apply_profile(3)

    def test_gpu_guard_settings_are_checked_and_kept(self):
        patch = mock.patch.object(webapp.settings, "PATH", os.path.join(self.temp, "settings.json"))
        patch.start()
        self.addCleanup(patch.stop)
        keys = ("gpu_guard", "gpu_restart_above", "gpu_rearm_at", "gpu_profile", "gpu_profile_generating")
        self.assertEqual({key: webapp.settings.load()[key] for key in keys},
                         {"gpu_guard": True, "gpu_restart_above": 78, "gpu_rearm_at": 75, "gpu_profile": 3, "gpu_profile_generating": 4})
        saved = self.client.post("/api/settings", json={"gpu_restart_above": 82, "gpu_rearm_at": 72, "gpu_profile": 1,
                                                        "gpu_profile_generating": 5, "gpu_guard": False}).get_json()
        self.assertTrue(saved["ok"], saved)
        self.assertEqual([saved["settings"][key] for key in keys], [False, 82, 72, 1, 5])
        for bad in ({"gpu_rearm_at": 82}, {"gpu_restart_above": 70}, {"gpu_profile": 6}, {"gpu_profile": "x"}, {"gpu_restart_above": 120},
                    {"gpu_profile_generating": 0}):
            self.assertEqual(self.client.post("/api/settings", json=bad).status_code, 400, bad)
        self.assertEqual(webapp.settings.load()["gpu_restart_above"], 82, "a refused change leaves what was saved")

    def test_temperatures_api_gives_the_range_and_the_guard_lines(self):
        from panel import temperatures

        patch = mock.patch.object(webapp.settings, "PATH", os.path.join(self.temp, "settings.json"))
        patch.start()
        self.addCleanup(patch.stop)
        log = temperatures.TemperatureLog(os.path.join(self.temp, "temperatures.jsonl"))
        log.add(gpu=70, cpu=60)
        from panel import heat
        with mock.patch.object(heat, "_temperature_log", log):
            body = self.client.get("/api/temperatures?hours=24").get_json()
            self.assertTrue(body["ok"], body)
            self.assertEqual(body["summary"]["gpu"]["now"], 70)
            self.assertEqual(body["guard"], {"on": True, "restart_above": 78, "rearm_at": 75})
            self.assertEqual(self.client.get("/api/temperatures?hours=5").status_code, 400)

    def test_restart_afterburner_now_uses_the_chosen_profile(self):
        from panel import gpu_guard

        patch = mock.patch.object(webapp.settings, "PATH", os.path.join(self.temp, "settings.json"))
        patch.start()
        self.addCleanup(patch.stop)
        self.client.post("/api/settings", json={"gpu_profile": 4})
        with mock.patch.object(gpu_guard, "restart_afterburner") as restart:
            self.assertEqual(self.client.post("/restart/afterburner").get_json(), {"ok": True, "profile": 4})
            restart.assert_called_once_with(4)
            # The profile picked beside the button, in place of the saved one; one that isn't 1-5 refused.
            self.assertEqual(self.client.post("/restart/afterburner", json={"profile": 2}).get_json(), {"ok": True, "profile": 2})
            self.assertEqual(restart.call_args, mock.call(2))
            self.assertEqual(self.client.post("/restart/afterburner", json={"profile": 6}).status_code, 400)
            self.assertEqual(restart.call_count, 2)
            restart.side_effect = gpu_guard.Busy("MSI Afterburner is already restarting.")
            self.assertEqual(self.client.post("/restart/afterburner").status_code, 409)
            restart.side_effect = RuntimeError("MSI Afterburner was not found.")
            failed = self.client.post("/restart/afterburner")
            self.assertEqual(failed.status_code, 500)
            self.assertIn("not found", failed.get_json()["error"])

    def test_afterburner_restart_only_stops_the_current_users_instance(self):
        from panel import gpu_guard
        import psutil

        mine = mock.Mock(info={"name": "MSIAfterburner.exe", "username": "mine",
                               "exe": r"C:\Tools\MSI Afterburner\MSIAfterburner.exe"})
        other = mock.Mock(info={"name": "MSIAfterburner.exe", "username": "other", "exe": r"C:\Other\MSIAfterburner.exe"})
        process = mock.Mock()
        process.wait.side_effect = subprocess.TimeoutExpired("Afterburner", 1)
        mine.is_running.return_value = False
        clock = iter(range(0, 1000, 3))
        with mock.patch.object(psutil, "Process") as current, \
                mock.patch.object(psutil, "process_iter", return_value=[mine, other]), \
                mock.patch.object(gpu_guard.time, "sleep"), mock.patch.object(gpu_guard.time, "monotonic", side_effect=lambda: next(clock)), \
                mock.patch.object(gpu_guard.subprocess, "Popen", return_value=process) as launch:
            current.return_value.username.return_value = "mine"
            gpu_guard.restart_afterburner()
            mine.terminate.assert_called_once()
            other.terminate.assert_not_called()
            self.assertEqual(launch.call_args.args[0], [mine.info["exe"], "-Profile3"])
            # Afterburner lets the panel close it but not wait on it: asked whether it's there instead, it starts again.
            mine.is_running.side_effect = psutil.AccessDenied(9324)
            with mock.patch.object(psutil, "pid_exists", return_value=False):
                gpu_guard.restart_afterburner()
            self.assertEqual(launch.call_count, 2, "closed, so started again")
            mine.is_running.side_effect = None
            mine.is_running.return_value = True
            mine.status.return_value = psutil.STATUS_RUNNING
            with self.assertRaisesRegex(RuntimeError, "did not exit"):
                gpu_guard.restart_afterburner()
            self.assertEqual(launch.call_count, 2, "no duplicate instance if the old one is still alive")

    def test_the_guard_starts_afterburner_when_it_isnt_running(self):
        from panel import gpu_guard

        notes, config = [], {"gpu_guard": True, "gpu_restart_above": 78, "gpu_rearm_at": 75, "gpu_profile": 2}
        guard = gpu_guard.GPUHeatGuard(notes.append, lambda: config, keep=True)
        clock = [0]
        with mock.patch.object(gpu_guard, "afterburner_running", return_value=False), \
                mock.patch.object(gpu_guard, "start_afterburner", return_value=True) as start, \
                mock.patch.object(gpu_guard.time, "monotonic", side_effect=lambda: clock[0]):
            guard.check(60)
            start.assert_called_once_with(2)
            self.assertIn("wasn't running", notes[-1])
            self.assertTrue(gpu_guard.state["running"], "Settings shows it running")
            clock[0] = 30
            guard.check(60)
            self.assertEqual(start.call_count, 1, "not tried again within the minute")
            clock[0] = 100
            config["gpu_guard"] = False
            guard.check(60)
            self.assertEqual(start.call_count, 1, "the guard off: left as it is")
            self.assertFalse(gpu_guard.state["running"])
        # A guard without keep (as the tests make them) never looks.
        with mock.patch.object(gpu_guard, "afterburner_running") as looked:
            gpu_guard.GPUHeatGuard(notes.append, lambda: config).check(60)
            looked.assert_not_called()

    def test_a_stopped_clip_comfyui_keeps_on_with_restarts_comfyui(self):
        running = {"queue_running": [[0, "p1", {}, {"client_id": "me"}]], "queue_pending": []}
        answer = mock.Mock()
        answer.json.side_effect = lambda: running
        with mock.patch.object(comfyui, "STOP_GRACE", 0.1), mock.patch.object(comfyui, "STOP_CHECK_EVERY", 0.01), \
                mock.patch.object(webapp.requests, "get", return_value=answer), \
                mock.patch.object(webapp.requests, "post") as post, \
                mock.patch.object(comfyui, "restart_comfyui_in_background") as restart:
            comfyui.make_sure_stopped("http://comfy", "me", ["p1"])
            self.assertTrue(all(call.args[0] == "http://comfy/interrupt" for call in post.call_args_list) and post.call_count >= 2,
                            "asked again and again to interrupt it")
            restart.assert_called_once_with(force=True)
            # It lets go: nothing restarted.
            restart.reset_mock()
            running["queue_running"] = []
            comfyui.make_sure_stopped("http://comfy", "me", ["p1"])
            restart.assert_not_called()
            # Someone else's render, or a new run's clip, is left alone.
            running["queue_running"] = [[0, "p2", {}, {"client_id": "me"}]]
            comfyui.make_sure_stopped("http://comfy", "me", ["p1"])
            restart.assert_not_called()

    def test_start_afterburner_starts_it_only_when_it_isnt_running(self):
        from panel import gpu_guard

        with mock.patch.object(gpu_guard, "afterburner_running", return_value=False), \
                mock.patch.object(gpu_guard, "_restart") as restart:
            body = self.client.post("/start/afterburner").get_json()
            self.assertEqual((body["ok"], body["started"]), (True, True))
            restart.assert_called_once_with("-Profile3", ask=False)
            body = self.client.post("/start/afterburner", json={"profile": 5}).get_json()
            self.assertEqual((body["profile"], body["known"]), (5, True), "started with the one picked, which it then has")
            self.assertEqual(restart.call_args, mock.call("-Profile5", ask=False))
            self.assertEqual(self.client.get("/api/status").get_json().get("afterburner_profile"), 5)
        with mock.patch.object(gpu_guard, "afterburner_running", return_value=True), \
                mock.patch.object(gpu_guard, "_restart") as restart:
            self.assertFalse(self.client.post("/start/afterburner").get_json()["started"], "already running: left alone")
            restart.assert_not_called()
        # Needing administrator rights, it's started by its start-at-logon task, never with a prompt on the PC.
        needs_admin = OSError(740, "The requested operation requires elevation")
        needs_admin.winerror = 740
        with mock.patch.object(gpu_guard, "_afterburners", return_value=[]), \
                mock.patch.object(gpu_guard.os.path, "isfile", return_value=True), \
                mock.patch.object(gpu_guard.subprocess, "Popen", side_effect=needs_admin), \
                mock.patch.object(gpu_guard, "_start_task", return_value=True) as task, \
                mock.patch("ctypes.windll", create=True) as windll:
            body = self.client.post("/start/afterburner").get_json()
            self.assertEqual((body["ok"], body["known"]), (True, False), "its logon task gives it its start-up profile, not this one")
            self.assertIsNone(gpu_guard.state["profile"])
            task.assert_called_once()
            windll.shell32.ShellExecuteW.assert_not_called()

    def test_afterburner_restart_asks_for_elevation_when_it_requires_it(self):
        from panel import gpu_guard
        import psutil

        mine = mock.Mock(info={"name": "MSIAfterburner.exe", "username": "mine",
                               "exe": r"C:\Tools\MSI Afterburner\MSIAfterburner.exe"})
        needs_admin = OSError(740, "The requested operation requires elevation")
        needs_admin.winerror = 740
        with mock.patch.object(psutil, "Process") as current, \
                mock.patch.object(psutil, "process_iter", return_value=[mine]), \
                mock.patch.object(mine, "is_running", return_value=False), \
                mock.patch.object(gpu_guard.subprocess, "Popen", side_effect=needs_admin), \
                mock.patch("ctypes.windll", create=True) as windll:
            current.return_value.username.return_value = "mine"
            windll.shell32.ShellExecuteW.return_value = 42
            gpu_guard.restart_afterburner()
            self.assertEqual(windll.shell32.ShellExecuteW.call_args.args[1:4],
                             ("runas", mine.info["exe"], "-Profile3"))
            windll.shell32.ShellExecuteW.return_value = 5
            with self.assertRaisesRegex(RuntimeError, "administrator"):
                gpu_guard.restart_afterburner()

    def test_theme_picker_script(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node isn't installed")
        page = os.path.join(self.temp, "page.html")
        with open(page, "wb") as f:
            f.write(self.client.get("/").data)
        result = subprocess.run([node, os.path.join(ROOT, "tests", "theme_check.cjs"), page],
                                capture_output=True, text=True, encoding="utf-8", timeout=60,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_film_upscale_is_queued_and_checked(self):
        added = []
        film = os.path.join(webapp.VIDEO_OUTPUT, "zz_upscale_test.mp4")
        os.makedirs(webapp.VIDEO_OUTPUT, exist_ok=True)
        open(film, "wb").close()
        self.addCleanup(lambda: os.path.exists(film) and os.remove(film))
        with mock.patch.object(webapp.run_queue, "add", lambda item: added.append(item) or 1):
            self.assertEqual(self.client.post("/films/zz_upscale_test.mp4/upscale?scale=9").status_code, 400)
            self.assertEqual(self.client.post("/films/zz_upscale_test.mp4/upscale?quality=NOPE").status_code, 400)
            self.assertEqual(self.client.post("/films/missing.mp4/upscale").status_code, 404)
            body = self.client.post("/films/zz_upscale_test.mp4/upscale?scale=3&quality=ULTRA").get_json()
        self.assertTrue(body["ok"])
        self.assertEqual(added[0]["argv"][-6:], ["--film", "zz_upscale_test.mp4", "--scale", "3", "--quality", "ULTRA"])

    def test_film_latent_upscale_makes_a_copy_on_the_same_seeds(self):
        self.assertTrue(self.generate().get_json()["ok"])
        self.wait_idle()
        state = self.only_run()
        name = os.path.basename(state.final)
        added = []
        with mock.patch.object(webapp.run_queue, "add", lambda item: added.append(item) or 1):
            self.assertEqual(self.client.post(f"/films/{name}/upscale?method=latent").status_code, 400, "the workflow doesn't offer it")
            with mock.patch.object(video_panel, "offers_latent_upscale", return_value=True):
                self.assertEqual(self.client.post(f"/films/{name}/upscale?method=latent&preset=Sideways").status_code, 400)
                self.assertEqual(self.client.post(f"/films/{name}/upscale?method=latent&mp=0.01").status_code, 400)
                body = self.client.post(f"/films/{name}/upscale?method=latent&preset=Heavy&mp=2").get_json()
        self.assertTrue(body["ok"], body)
        copy = RunState.load(added[0]["resume"])
        self.addCleanup(copy.remove)
        self.assertNotEqual(copy.id, state.id)
        self.assertEqual(copy.options["latent_upscale"], "Heavy")
        self.assertEqual(copy.options["latent_upscale_mp"], "2")
        self.assertEqual([shot["seed"] for shot in copy.shots], [shot["used_seed"] for shot in state.shots], "made again as it was")
        self.assertEqual([shot["prompt"] for shot in copy.shots], [shot["prompt"] for shot in state.shots])
        self.assertTrue(copy.film_name.endswith("_latent"))
        self.assertEqual((copy.clips, copy.final, copy.inputs), ({}, None, None))
        self.assertTrue(RunState.load(state.id).final, "the original stays as it is")
        # Queued again before the first is made: its name is taken already, though no file has it yet.
        with mock.patch.object(webapp.run_queue, "add", lambda item: added.append(item) or 1), \
                mock.patch.object(video_panel, "offers_latent_upscale", return_value=True):
            self.assertTrue(self.client.post(f"/films/{name}/upscale?method=latent&preset=Clean&mp=2").get_json()["ok"])
        second = RunState.load(added[1]["resume"])
        self.addCleanup(second.remove)
        self.assertEqual(second.film_name, copy.film_name + "_2", "never the same film as the one queued before it")


    def test_poweroff_is_per_session_and_cancellable(self):
        calls = []
        with mock.patch.object(webapp, "_run_shutdown", lambda cancel=False: calls.append(cancel)), \
                mock.patch.object(webapp, "POWEROFF_IDLE", 0), mock.patch.object(webapp, "work_left", lambda: False), \
                mock.patch.object(webapp, "POWEROFF_POLL", 0.01):
            self.assertFalse(self.client.get("/api/poweroff").get_json()["armed"])
            self.assertTrue(self.client.post("/api/poweroff", json={"armed": True}).get_json()["armed"])
            self.wait_until(lambda: webapp.poweroff_state()["seconds_left"] is not None, "the countdown")
            self.assertEqual(calls, [False])
            self.assertIn("poweroff", self.client.get("/api/status").get_json())
            self.assertFalse(self.client.post("/api/poweroff", json={"armed": False}).get_json()["armed"])
            self.assertEqual(calls, [False, True], "turned off, so the shutdown is cancelled")
            self.assertIsNone(webapp.poweroff_state()["seconds_left"])

    def test_restart_waits_for_work_to_end(self):
        self.comfy.script = ["hang"]
        self.assertTrue(self.generate().get_json()["ok"])
        self.wait_until(lambda: self.comfy.hanging, "the clip to start")
        self.assertEqual(self.client.post("/restart/panel").status_code, 409)
        self.assertEqual(self.client.post("/restart/comfyui").status_code, 409)
        with mock.patch.object(comfyui, "comfyui_launcher", return_value="launcher"), \
                mock.patch.object(comfyui, "restart_comfyui_in_background") as restart:
            self.assertTrue(self.client.post("/restart/comfyui", json={"force": True}).get_json()["ok"], "forced, it goes ahead of the run")
            restart.assert_called_once_with(force=True)
        # Force restart panel: the stuck run stopped first, the queue on hold, then the panel started again.
        with mock.patch.object(webapp, "respawn_command", return_value=([sys.executable, "-c", "pass"], 0)) as respawn, \
                mock.patch.object(webapp.threading, "Timer") as timer, mock.patch.object(webapp, "_panel_closing", False):
            self.assertTrue(self.client.post("/restart/panel", json={"force": True}).get_json()["ok"])
            self.assertFalse(webapp.job.running, "the run stopped before the restart")
            respawn.assert_called_once()
            timer.assert_called()

    def test_pending_continuation_can_edit_prompts_without_duplicate_jobs(self):
        self.assertTrue(self.generate(review="1").get_json()["ok"])
        self.wait_idle()
        run_id = self.only_run().id
        item = {"id": self.queue_id(), "pipeline": "video", "label": "Continue", "resume": run_id, "later": True,
                "argv": webapp.PIPELINES["video"].resume_argv(RunState.load(run_id))}
        with webapp.run_queue.lock:
            webapp.run_queue.items.append(item)
        detail = self.client.get(f"/runs/{run_id}").get_json()
        self.assertFalse(detail["busy"])
        self.assertTrue(detail["pending"])
        prompts = [shot["prompt"] for shot in detail["shots"]]
        prompts[0] = "A revised first shot."
        self.assertTrue(self.client.post(f"/runs/{run_id}/shots", json={"prompts": prompts}).get_json()["ok"])
        self.assertEqual(RunState.load(run_id).shots[0]["prompt"], prompts[0])
        self.assertEqual(self.client.post(f"/runs/{run_id}/continue").status_code, 409)
        self.assertEqual(self.client.post(f"/runs/{run_id}/discard").status_code, 409)
        self.assertFalse(webapp.restart_blocked())
        with webapp.run_queue.lock:
            item.pop("later")
            webapp.run_queue.held = True
        self.assertTrue(self.client.get(f"/runs/{run_id}").get_json()["busy"])
        self.assertEqual(self.client.post(f"/runs/{run_id}/shots", json={"prompts": prompts}).status_code, 409)
        with webapp.run_queue.lock:
            webapp.run_queue.items.remove(item)

    def test_prompt_warning_parks_the_run_and_start_approves_the_saved_plan(self):
        state = RunState.new("Brief", 20, "image", 64, 64, image_count=0)
        prompt = "A woman gently opens the wooden door and looks into the dark room."
        state.shots = [{"title": "First", "seconds": 10, "prompt": prompt, "planner_prompt": prompt},
                       {"title": "Second", "seconds": 10, "prompt": prompt + " Slowly.", "planner_prompt": prompt + " Slowly."}]
        state.check_prompts()
        state.save()
        item = {"id": self.queue_id(), "pipeline": "video", "label": "Warning film", "argv": ["x"], "env": {}, "first_only": True}
        with webapp.run_queue.lock, mock.patch.object(webapp.job, "progress", {"run_id": state.id}), \
                mock.patch.object(webapp.job, "returncode", 0), mock.patch.object(webapp.job, "stopped", False), \
                mock.patch.object(comfyui, "free_comfyui"), mock.patch.object(comfyui, "_comfy_freeing", False), \
                mock.patch.object(webapp.run_queue, "_advance"):
            webapp.run_queue.current = item
            webapp.run_queue._finish_current()
            self.assertIsNone(webapp.run_queue.current)
            waiting = webapp.run_queue.items[0]
            self.assertEqual(waiting["resume"], state.id)
            self.assertTrue(waiting["later"])
            self.assertIn("--first-only", waiting["argv"])
            self.assertNotIn("--plan-only", waiting["argv"])
            self.assertEqual(webapp.run_queue.results, [], "a warning is not a successful render or failure")
            snapshot = webapp.run_queue.snapshot()["items"][0]
            self.assertEqual(snapshot["prompt_warnings"][0]["items"], [1, 2])
            self.assertTrue(self.client.post(f"/queue/run/start/{item['id']}").get_json()["ok"])
            self.assertFalse(RunState.load(state.id).prompt_warning_pending)
            self.assertNotIn("prompt_warnings", waiting)
            self.assertEqual(RunState.load(state.id).shots, state.shots, "starting approves without rewriting")

    def test_clip_history_survives_edits_and_multishot_clips_can_be_previewed(self):
        state = RunState.new("Original brief", 20, "multishot", 64, 64, image_count=0)
        state.shots = [{"title": "First", "seconds": 10, "prompt": "Enhanced", "planner_prompt": "Planned",
                        "enhanced_prompt": "Enhanced", "comfy_prompt": "Flattened"},
                       {"title": "Second", "seconds": 10, "prompt": "Next", "planner_prompt": "Next"}]
        state.take_file = "take.mp4"
        os.makedirs(state.parts_dir)
        with open(os.path.join(state.parts_dir, state.take_file), "wb") as file:
            file.write(b"take")
        state.save()
        detail = self.client.get(f"/runs/{state.id}").get_json()
        self.assertTrue(all(shot["rendered"] for shot in detail["shots"]))
        self.assertEqual(detail["shots"][0]["comfy_prompt"], "Flattened")
        self.assertTrue(self.client.post(f"/runs/{state.id}/shots", json={"prompts": ["Edited", "Next"]}).get_json()["ok"])
        edited = self.client.get(f"/runs/{state.id}").get_json()["shots"][0]
        self.assertEqual(edited["planner_prompt"], "Planned")
        self.assertEqual(edited["enhancer_prompt"], "Enhanced", "editing does not erase the enhancer history")
        self.assertEqual(edited["comfy_prompt"], "Flattened", "last submitted text remains distinct from a later edit")
        def extract(source, start, seconds, output):
            with open(output, "wb") as file:
                file.write(b"preview")
        with mock.patch.object(media, "video_slice", side_effect=extract) as slice_video:
            for _ in range(2):
                with self.client.get(f"/runs/{state.id}/clips/2") as response:
                    self.assertEqual(response.data, b"preview")
        self.assertEqual(slice_video.call_count, 1, "a take's clip preview is cached")
        self.assertAlmostEqual(slice_video.call_args.args[1], (h3_prompt.clip_frames(10) - 1) / h3_prompt.FPS)
        self.assertEqual(self.client.get(f"/runs/{state.id}/clips/3").status_code, 404)

    def test_a_continued_run_opens_its_setup_and_keeps_its_prompts(self):
        self.assertTrue(self.generate(review="1").get_json()["ok"])
        self.wait_idle()
        state = self.only_run()
        prompts = [shot["prompt"] for shot in state.shots]
        item = {"id": self.queue_id(), "pipeline": "video", "label": "Continue", "resume": state.id, "later": True,
                "argv": webapp.PIPELINES["video"].resume_argv(state)}
        with webapp.run_queue.lock:
            webapp.run_queue.items.append(item)
        self.addCleanup(lambda: webapp.run_queue.items.clear())
        edit = self.client.post(f"/queue/run/edit/{item['id']}").get_json()
        self.assertTrue(edit["ok"], edit)
        self.assertEqual(edit["continued"]["prompts"], prompts)
        self.assertEqual(edit["form"]["prompt"], state.brief, "opens as it was made")

        # The prompt sent along is ignored: only how the rest is made changes.
        reply = self.client.post(f"/queue/run/edit/{item['id']}/continue", data={
            "queue_edit_token": edit["token"], "prompt": "Something else entirely", "size": "640x384", "try_first": "1",
            "start_later": "1"}).get_json()
        self.assertTrue(reply["ok"], reply)
        after = RunState.load(state.id)
        self.assertEqual((after.width, after.height), (640, 384))
        self.assertEqual(after.brief, state.brief)
        self.assertEqual([shot["prompt"] for shot in after.shots], prompts)
        queued = next(entry for entry in webapp.run_queue.items if entry["id"] == item["id"])
        self.assertIn("--first-only", queued["argv"])
        self.assertNotIn("edit_token", queued)
        self.assertTrue(queued["later"])
        self.assertEqual(self.client.post(f"/queue/run/edit/{item['id']}/continue", data={"queue_edit_token": edit["token"]}).status_code, 409,
                         "the session is spent")

    def test_a_continued_run_reopened_as_new_makes_a_new_run_in_pending(self):
        self.assertTrue(self.generate(review="1").get_json()["ok"])
        self.wait_idle()
        state = self.only_run()
        item = {"id": self.queue_id(), "pipeline": "video", "label": "Continue", "resume": state.id, "later": True,
                "argv": webapp.PIPELINES["video"].resume_argv(state)}
        with webapp.run_queue.lock:
            webapp.run_queue.items.append(item)
        self.addCleanup(lambda: webapp.run_queue.items.clear())
        edit = self.client.post(f"/queue/run/edit/{item['id']}").get_json()
        webapp.run_queue.hold()
        saved = self.generate(prompt="A brand new take", start_later="1", queue_edit_id=str(item["id"]), queue_edit_token=edit["token"])
        self.assertTrue(saved.get_json()["ok"], saved.get_json())
        queued = next(entry for entry in webapp.run_queue.items if entry["id"] == item["id"])
        self.assertNotIn("resume", queued, "a new run, not the paused one")
        self.assertTrue(queued["later"], "added to Pending as asked")
        self.assertEqual(RunState.load(state.id).brief, state.brief, "the paused run is untouched")

    def test_pending_jobs_do_not_block_guarded_restart(self):
        with mock.patch.object(webapp.run_queue, "pending", return_value=[{"id": 1, "later": True}]), \
             mock.patch.object(webapp.upload_queue, "pending", return_value=[]), \
             mock.patch.object(webapp.run_queue, "held", False), \
             mock.patch.object(webapp.subprocess, "Popen"), mock.patch.object(webapp.threading, "Timer"):
            self.assertFalse(webapp.restart_blocked())
            self.assertTrue(self.client.post("/restart/panel").get_json()["ok"])
        with mock.patch.object(webapp.run_queue, "pending", return_value=[{"id": 1, "later": True}, {"id": 2}]), \
             mock.patch.object(webapp.upload_queue, "pending", return_value=[]), \
             mock.patch.object(webapp.run_queue, "held", False):
            self.assertTrue(webapp.restart_blocked())

    def test_shutdown_stops_everything_and_keeps_the_queue(self):
        self.comfy.script = ["hang"]
        self.assertTrue(self.generate().get_json()["ok"])
        self.wait_until(lambda: self.comfy.hanging, "the clip to start")
        self.assertTrue(self.generate(prompt="still queued").get_json()["queued"])
        run_id = webapp.job.progress["run_id"]

        def reopen():
            for job in (webapp.job, webapp.uploads):
                job.closed = False
        self.addCleanup(reopen)
        with mock.patch.object(webapp.threading, "Timer") as timer:
            self.assertTrue(self.client.post("/shutdown").get_json()["ok"])
        timer.assert_called_once()
        self.assertFalse(webapp.job.running)
        self.assertIn(("/interrupt", {"prompt_id": "p1"}), self.comfy.cancels)
        with open(webapp.run_queue.ledger_path, encoding="utf-8") as f:
            self.assertEqual([item["prompt"] for item in json.load(f)["items"]], ["still queued"])
        self.assertTrue(RunState.load(run_id).shots, "it can continue after the restart")

    # --- The page ---

    def test_generation_header_keeps_compact_presets_outside_the_forms(self):
        html = self.client.get("/").get_data(as_text=True)
        header_start = html.index('<div class="generation-header">')
        forms_start = html.index('<form class="card pipeline-form')
        header = html[header_start:forms_start]
        self.assertNotIn('id="keepSectionsOpen"', header)
        self.assertEqual(html.count('id="keepSectionsOpen"'), 1)
        self.assertIn('data-workflow-actions="shorts"', html[forms_start:])
        for side in ("shorts", "video", "image"):
            with self.subTest(side=side):
                self.assertIn(f'<dialog id="{side}PresetDialog"', html)
                # The presets as a list in the box (as Finished lists), the select behind it out of sight.
                self.assertIn(f'<div class="preset-list" id="{side}PresetList" role="listbox"', html)
                self.assertIn(f'<select id="{side}Preset" data-preset-side="{side}" data-native hidden', html)
                self.assertEqual(html.count(f'id="{side}Preset"'), 1)
                self.assertNotIn(f'id="{side}Preset"', header)
                self.assertIn(f'data-preset-open="{side}" aria-haspopup="dialog"', html)
                self.assertIn(f'data-preset-save="{side}"', html)
                self.assertIn(f'data-preset-default="{side}"', html)
                self.assertIn(f'data-preset-delete="{side}"', html)
        self.assertNotIn('class="workflow-top preset-top"', html)

    def test_page_script(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node isn't installed")
        page = os.path.join(self.temp, "page.html")
        with open(page, "wb") as f:
            f.write(self.client.get("/").data)
        result = subprocess.run([node, os.path.join(ROOT, "tests", "page_check.cjs"), page],
                                capture_output=True, text=True, encoding="utf-8", timeout=60,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("all page checks passed", result.stdout, "an unfinished async check must not count as passing")

    def test_upscale_dialog_picks_only_method_buttons(self):
        # The dialog itself carries data-method, so a bare [data-method] lookup swallowed the Add to queue click.
        script = self.client.get("/static/generation-history.js").get_data(as_text=True)
        self.assertIn("closest('button[data-method]')", script)
        self.assertNotIn("closest('[data-method]')", script)

    def test_stale_server_only_restarts_when_idle(self):
        with mock.patch.object(webapp.threading, "Timer") as timer:
            old = self.client.post("/launcher/refresh", data={"code_changed_at": "1"})
            self.assertEqual(old.get_json(), {"restarting": False})
            timer.assert_not_called()
            newer = {"code_changed_at": str(time.time() + 60)}
            # A queue about to start something isn't cut short; one on hold is saved and comes back on hold.
            with mock.patch.object(webapp.run_queue, "pending", return_value=[{"id": 1}]):
                with mock.patch.object(webapp.run_queue, "held", False):
                    self.assertEqual(self.client.post("/launcher/refresh", data=newer).get_json(), {"restarting": False})
                    timer.assert_not_called()
                with mock.patch.object(webapp.run_queue, "held", True):
                    self.assertEqual(self.client.post("/launcher/refresh", data=newer).get_json(), {"restarting": True})
            timer.assert_called_once()


class SavedWorkflowsCacheTest(unittest.TestCase):
    def test_an_old_list_is_answered_at_once_and_refreshed_behind(self):
        # Listing them takes seconds: once there's a list, opening a set's prompts or settings never waits on it again.
        cache = webapp._saved_workflows_cache
        saved = dict(cache)
        self.addCleanup(lambda: (cache.clear(), cache.update(saved)))
        cache.update(at=0.0, online=None, value=[], refreshing=False)
        release = threading.Event()
        lists = iter([["first"], ["second"]])

        def listing():
            value = next(lists)
            if value == ["second"]:
                release.wait(5)
            return value
        with mock.patch.object(comfyui, "comfyui_online", return_value=True),              mock.patch.object(webapp, "_list_saved_workflows", side_effect=listing) as listed:
            self.assertEqual(webapp.saved_workflows(), ["first"], "the first is worked out there and then")
            cache["at"] -= webapp.SAVED_WORKFLOWS_FRESH + 1
            started = time.monotonic()
            self.assertEqual(webapp.saved_workflows(), ["first"], "old: the one kept, at once")
            self.assertEqual(webapp.saved_workflows(), ["first"], "and only one refresh at a time")
            self.assertLess(time.monotonic() - started, 1)
            release.set()
            deadline = time.monotonic() + 5
            while cache["refreshing"] and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual(webapp.saved_workflows(), ["second"], "then the new one")
            self.assertEqual(listed.call_count, 2)


class ComfyFreshStartTest(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows process flags")
    def test_launches_comfyui_without_a_console_window(self):
        with mock.patch.object(comfyui, "comfyui_command", return_value="python main.py --disable-auto-launch"), \
                mock.patch.object(webapp, "priority_flags", return_value=0), \
                mock.patch.object(webapp.subprocess, "Popen") as process:
            comfyui.launch_comfyui(r"C:\ComfyUI\run_nvidia_gpu.bat")
        flags = process.call_args[1]["creationflags"]
        self.assertTrue(flags & webapp.NO_WINDOW)
        self.assertTrue(flags & subprocess.CREATE_NEW_PROCESS_GROUP)
        self.assertFalse(flags & subprocess.CREATE_NEW_CONSOLE)
        self.assertNotIn("startupinfo", process.call_args[1])

    def test_detects_only_comfyui_python_entry_points(self):
        import psutil
        def process(pid, name, args, cwd=""):
            result = mock.Mock(pid=pid, info={"name": name, "cmdline": args})
            result.cwd.return_value = cwd
            return result
        direct = process(1231, "python.exe", ["python.exe", "-s", r"ComfyUI\main.py"])
        relative = process(1232, "pythonw.exe", ["pythonw.exe", "main.py"], r"C:\Projects\ComfyUI")
        unrelated = process(1233, "python.exe", ["python.exe", r"C:\other\main.py", r"C:\ComfyUI\main.py"])
        other = process(1234, "python.exe", ["python.exe", "main.py"], r"C:\Projects\other")
        with mock.patch.object(psutil, "process_iter", return_value=[direct, relative, unrelated, other]):
            self.assertEqual(comfyui.comfyui_processes(), [direct, relative])

    def test_manual_start_kills_and_waits_before_launch(self):
        import psutil
        client = webapp.app.test_client()
        processes = [mock.Mock(pid=1231), mock.Mock(pid=1232)]
        calls = []
        with mock.patch.object(webapp, "restart_blocked", return_value=False), \
                mock.patch.object(comfyui, "comfyui_launcher", return_value="launcher"), \
                mock.patch.object(comfyui, "comfyui_processes", return_value=processes), \
                mock.patch.object(jobs, "kill_tree", side_effect=lambda pid: calls.append(("kill", pid))), \
                mock.patch.object(psutil, "wait_procs", side_effect=lambda procs, timeout: (calls.append(("wait", timeout)) or (procs, []))), \
                mock.patch.object(comfyui, "_port_open", return_value=False), \
                mock.patch.object(comfyui, "launch_comfyui", side_effect=lambda launcher: calls.append(("launch", launcher))), \
                mock.patch.object(comfyui, "_comfyui_start_requested_at", 0):
            self.assertTrue(client.post("/comfyui/start").get_json()["ok"])
        self.assertEqual(calls, [("kill", 1231), ("kill", 1232), ("wait", 10), ("launch", "launcher")])

    def test_manual_start_refuses_active_or_unstoppable_processes(self):
        import psutil
        client = webapp.app.test_client()
        with mock.patch.object(webapp, "restart_blocked", return_value=True), \
                mock.patch.object(comfyui, "start_fresh_comfyui") as start:
            self.assertEqual(client.post("/comfyui/start").status_code, 409)
            start.assert_not_called()
        process = mock.Mock(pid=1231)
        with mock.patch.object(webapp, "restart_blocked", return_value=False), \
                mock.patch.object(comfyui, "comfyui_launcher", return_value="launcher"), \
                mock.patch.object(comfyui, "comfyui_processes", return_value=[process]), \
                mock.patch.object(jobs, "kill_tree"), mock.patch.object(psutil, "wait_procs", return_value=([], [process])), \
                mock.patch.object(comfyui, "launch_comfyui") as launch:
            reply = client.post("/comfyui/start")
            self.assertEqual(reply.status_code, 500)
            self.assertIn("1231", reply.get_json()["error"])
            launch.assert_not_called()
        with mock.patch.object(webapp, "restart_blocked", return_value=False), \
                mock.patch.object(comfyui, "comfyui_launcher", return_value="launcher"), \
                mock.patch.object(comfyui, "comfyui_processes", return_value=[]), \
                mock.patch.object(psutil, "wait_procs", return_value=([], [])), \
                mock.patch.object(comfyui, "_port_open", return_value=True), \
                mock.patch.object(comfyui, "launch_comfyui") as launch:
            self.assertEqual(client.post("/comfyui/start").status_code, 500)
            launch.assert_not_called()


class QueueUpscaleEditTest(unittest.TestCase):
    def setUp(self):
        self.client = webapp.app.test_client()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.patches = [
            mock.patch.object(webapp.run_queue, "items", []),
            mock.patch.object(webapp.run_queue, "_save"),
            mock.patch.object(webapp.run_queue, "_advance"),
        ]
        for patch in self.patches:
            patch.start()
            self.addCleanup(patch.stop)

    def open(self, item):
        webapp.run_queue.items.extend([{"id": 9, "later": True}, item])
        response = self.client.post(f"/queue/run/edit/{item['id']}")
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertTrue(item["later"])
        return response.get_json()

    def test_image_upscale_edit_preserves_source_and_handles_errors(self):
        from panel import image as image_panel
        path = os.path.join(self.temp.name, "source.png")
        Image.new("RGB", (640, 368)).save(path)
        state = types.SimpleNamespace(id="image_1", shots=[{"file": "source.png"}], image_path=lambda shot: path)
        item = {"id": 5, "pipeline": "image", "resume": state.id, "label": "Upscale",
                "argv": [*image_panel.UPSCALE, "--resume", state.id, "--image", "1", "--method", "fast", "--strength", "0.5"], "env": {}}
        with mock.patch.object(image_panel.RunState, "load", return_value=state):
            edit = self.open(item)
            self.assertEqual(edit["upscale"]["strength"], "0.5")
            self.assertEqual(edit["upscale"]["size"], [640, 368], "the source's size, for the upscale box's before and after")
            url = "/queue/run/edit/5/upscale"
            # 3x of its 368px shorter side, as the preview's 3x makes it, and SeedVR2's denoise.
            values = {"token": edit["token"], "method": "seedvr2", "strength": "0.5", "resolution": "1104", "denoise": "0.1"}
            self.assertEqual(self.client.post(url, json={**values, "times": "5"}).status_code, 400)
            self.assertEqual(self.client.post(url, json={**values, "token": "stale"}).status_code, 409)
            self.assertEqual(self.client.post(url, json={**values, "resolution": "100"}).status_code, 400)
            self.assertEqual(self.client.post(url, json={**values, "resolution": "9000"}).status_code, 400)
            self.assertEqual(self.client.post(url, json={**values, "denoise": "5"}).status_code, 400)
            os.remove(path)
            self.assertEqual(self.client.post(url, json=values).status_code, 409)
            self.assertIs(webapp.run_queue.items[-1], item)
            Image.new("RGB", (640, 368)).save(path)
            # 3x, as the upscale box sends it: 3 x its 368px shorter side.
            self.assertTrue(self.client.post(url, json={**{k: v for k, v in values.items() if k != "resolution"}, "times": "3"}).get_json()["ok"])
        replacement = webapp.run_queue.items[1]
        self.assertEqual([entry["id"] for entry in webapp.run_queue.items], [9, 5], "saved back in its place")
        self.assertEqual(replacement["resume"], state.id)
        self.assertIn("--image", replacement["argv"])
        self.assertEqual(replacement["argv"][-4:], ["--resolution", "1104", "--denoise", "0.1"])
        self.assertNotIn("later", replacement)
        self.assertNotIn("edit_token", replacement)

    def test_film_upscale_edit_and_cancel(self):
        item = {"id": 6, "pipeline": "video", "label": "Upscale", "estimate": 100, "env": {},
                "argv": [*video_panel.UPSCALE, "--film", "film.mp4", "--scale", "2", "--quality", "ULTRA"]}
        edit = self.open(item)
        self.assertEqual(edit["upscale"]["quality"], "ULTRA")
        url = "/queue/run/edit/6/upscale"
        values = {"token": edit["token"], "scale": "3", "quality": "STREAMING_ULTRA"}
        self.assertEqual(self.client.post(url, json=values).status_code, 409)
        with mock.patch.object(video_panel, "safe_video_path", return_value="film.mp4"):
            self.assertEqual(self.client.post(url, json={**values, "scale": "nan"}).status_code, 400)
            self.assertEqual(self.client.post(url, json={**values, "quality": "bad"}).status_code, 400)
            self.assertTrue(self.client.post(url, json=values).get_json()["ok"])
        replacement = webapp.run_queue.items[1]
        self.assertEqual([entry["id"] for entry in webapp.run_queue.items], [9, 6], "saved back in its place")
        self.assertEqual(replacement["argv"][-6:], ["--film", "film.mp4", "--scale", "3", "--quality", "STREAMING_ULTRA"])
        edit = self.client.post("/queue/run/edit/6").get_json()
        self.assertTrue(self.client.post("/queue/run/edit/6/cancel", json={"token": edit["token"]}).get_json()["ok"])
        self.assertFalse(replacement.get("later"), "it was in the queue when opened, so Cancel puts it back there")
        self.assertNotIn("edit_token", replacement)


if __name__ == "__main__":
    unittest.main()
