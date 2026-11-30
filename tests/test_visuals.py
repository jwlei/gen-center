"""The Visual wizard's look (core/visuals.py): from the form, to the flags, to your prompt or the writer."""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fakes  # noqa: F401,E402  First: it points the app's data at a scratch copy.
from panel import app as _all_pipelines  # noqa: F401,E402
from panel import image as image_panel  # noqa: E402
from panel import jobs, video as video_panel  # noqa: E402
from core import visuals  # noqa: E402
from pipelines.image import paths, planner  # noqa: E402


class VisualsTest(unittest.TestCase):
    def test_every_card_is_unique_and_has_words(self):
        self.assertGreaterEqual(len(visuals.STYLES), 130, "enough styles to cover what you can imagine")
        self.assertEqual([kind for kind in visuals.KINDS if kind not in visuals.KIND_OF.values()], [], "no empty kind")
        for step, cards in visuals.CARDS.items():
            for card, (label, words) in cards.items():
                self.assertTrue(label and words, (step, card))
        self.assertEqual(len({card for card, *_ in visuals.STYLES}), len(visuals.STYLES))
        self.assertTrue(all(kind in visuals.KINDS for kind in visuals.KIND_OF.values()))
        self.assertEqual(visuals.KINDS[0], "Realistic", "true to life first: what's used most")
        self.assertIn("cinematic", visuals.CARDS["style"])
        light_kinds, light_kind_of = visuals.STEP_KINDS["lighting"]
        self.assertGreaterEqual(len(visuals.LIGHTS), 40)
        self.assertEqual(set(light_kind_of.values()), set(light_kinds))
        # The words go into your own prompts: they never assume who's in them.
        for cards in visuals.CARDS.values():
            for _, words in cards.values():
                self.assertNotRegex(words, r"\b(she|her|he|him|his)\b")

    def test_the_form_becomes_flags_and_back(self):
        form = {"visual_style": "film_noir", "visual_lighting": "neon", "visual_motion": "orbit"}
        flags, error = visuals.flags_from_form(form, "image")
        self.assertIsNone(error)
        self.assertEqual(flags, ["--visual", "style=film_noir", "--visual", "lighting=neon"], "an image has no camera movement")
        self.assertEqual(visuals.flags_from_form(form, "video")[0][-1], "motion=orbit")
        self.assertEqual(visuals.from_argv(["--count", "2", *flags]), {"style": ["film_noir"], "lighting": ["neon"]})
        self.assertEqual(visuals.labels(visuals.from_argv(flags)), "Film noir · Neon")
        self.assertEqual(visuals.flags_from_form({"visual_style": "nope"}, "image"), (None, "Unknown style in Visual."))
        with self.assertRaises(ValueError):
            visuals.parse(["style=nope"])

    def test_up_to_three_styles_blend(self):
        form = {"visual_style": "cinematic", "visual_style_2": "watercolour", "visual_style_3": "cinematic"}
        flags, _ = visuals.flags_from_form(form, "image")
        self.assertEqual(flags, ["--visual", "style=cinematic,watercolour"], "the same one twice is once")
        self.assertEqual(visuals.labels(visuals.from_argv(flags)), "Cinematic + Loose watercolour")
        self.assertIn("A blend of cinematic realism", visuals.appended("a cat", visuals.from_argv(flags)))
        self.assertIn("Blend the styles into one coherent look", visuals.paragraph(visuals.from_argv(flags)))
        self.assertNotIn("Blend the styles", visuals.paragraph({"style": "cinematic"}))
        with self.assertRaises(ValueError):
            visuals.parse(["style=cinematic,anime,manga,pencil"])
        with self.assertRaises(ValueError):
            visuals.parse(["lighting=neon,candle"])
        self.assertEqual(visuals.steps("image")[1]["fields"], ["visual_style", "visual_style_2", "visual_style_3"])

    def test_what_isnt_picked_goes_nowhere(self):
        empty = {name: "" for step in visuals.ORDER for name in visuals.form_names(step)}
        self.assertEqual(visuals.flags_from_form(empty, "video"), ([], None))
        self.assertEqual(visuals.flags_from_form({**empty, "visual_lighting": "neon"}, "image")[0], ["--visual", "lighting=neon"])
        self.assertEqual(visuals.paragraph({"style": [], "lighting": ""}), "")
        self.assertEqual(visuals.appended("a cat", {"style": []}), "a cat")
        told = visuals.paragraph({"lighting": "neon"})
        self.assertNotIn("style", told.split("attached picture:", 1)[1])

    def test_your_prompt_as_written_gets_the_words_after_it(self):
        chosen = visuals.parse(["lighting=moonlight", "style=watercolour"])
        self.assertEqual(visuals.appended("a cat on a roof", chosen),
                         "a cat on a roof. Loose watercolour painting, soft bleeding washes, white paper showing through. "
                         "Cold pale moonlight at night, deep blue shadows.")
        self.assertEqual(visuals.appended("A cat!", {}), "A cat!")

    def test_the_image_pipeline_uses_it_as_written_and_tells_the_writer(self):
        from pipelines.image import main
        comfy = mock.Mock()
        comfy.model.return_value = None
        comfy.takes.return_value = {"min_images": 0, "max_images": 0}
        args = main.parse_args(["a cat", "--direct", "--seed", "7", "--visual", "style=pixel_art"])
        with tempfile.TemporaryDirectory() as folder, \
             mock.patch.object(paths, "RUNS_DIR", folder), mock.patch.object(paths, "OUTPUT_DIR", folder), \
             mock.patch.dict(os.environ, {"COMFYUI_WORKFLOW": ""}), mock.patch.object(main, "ImageClient", return_value=comfy), \
             mock.patch.object(main.titles, "titled", return_value="Set"):
            state = main.plan_run(args, main.STAGES)
        self.assertEqual(state.shots[0]["prompt"], "a cat. 16-bit pixel art, limited palette, crisp square pixels.")
        reply = json.dumps({"title": "Set", "versions": [{"title": "One", "prompt": "One"}]})
        with mock.patch.object(planner.llm, "_ask", return_value=reply) as ask:
            planner.write_prompts([], "a cat", 1, "gemini", visual={"angle": "low"})
        self.assertIn("camera angle: low-angle shot", ask.call_args.args[1])
        with self.assertRaises(SystemExit):
            main.parse_args(["a cat", "--visual", "style=nope"])

    def test_the_panel_sends_it_and_the_queue_leaves_it_out(self):
        flags, error = image_panel.build_options({"count": "1", "prompt_mode": "direct", "visual_framing": "close_up"})
        self.assertIsNone(error)
        self.assertEqual(visuals.from_argv(flags), {"framing": ["close_up"]})
        self.assertEqual(image_panel.build_options({"count": "1", "visual_framing": "huge"}), (None, "Unknown framing in Visual."))
        self.assertIn("motion=drone", video_panel.build_options({"prompt": "x", "visual_motion": "drone"})[0] or [])
        facts = jobs.run_facts({"pipeline": "image", "argv": ["--visual", "style=anime"], "env": {}})
        self.assertNotIn("visual", facts, "the queue's box doesn't list the wizard's picks")

    def test_each_sample_changes_only_its_own_step(self):
        noir, neon = visuals.sample_prompt("style", "film_noir"), visuals.sample_prompt("lighting", "neon")
        self.assertIn(visuals.SUBJECT[1:], noir)
        self.assertNotIn(visuals.NEUTRAL_STYLE, noir)
        self.assertIn(visuals.NEUTRAL_STYLE, neon)
        self.assertEqual(len(visuals.samples()), sum(len(cards) for step, cards in visuals.CARDS.items() if step != "motion"))
        pictured = visuals.steps("image", {"krea2": {visuals.picture_name("style", "anime")}})
        names = [step["name"] for step in pictured]
        self.assertEqual(names, ["subject", "style", "theme", "mood", "lighting", "framing", "angle", "lens", "composition"])
        self.assertEqual(pictured[names.index("lighting")]["kinds"], list(visuals.LIGHT_KINDS), "lights in kinds, as styles are")
        self.assertEqual(pictured[names.index("lens")]["kinds"], list(visuals.LENS_KINDS))
        self.assertEqual([card["id"] for card in pictured[1]["cards"] if "made" in card], ["anime"])

    def test_a_lens_and_a_composition_change_only_their_own_part(self):
        lens = visuals.sample_prompt("lens", "lens_85")
        self.assertIn("85mm portrait lens", lens)
        self.assertNotIn(visuals.NEUTRAL_LENS, lens, "its own lens in place of the neutral one")
        self.assertIn(visuals.NEUTRAL_FRAMING, lens)
        space = visuals.sample_prompt("composition", "negative_space")
        self.assertNotIn(visuals.NEUTRAL_FRAMING, space, "a composition places the whole figure itself")
        self.assertIn(visuals.NEUTRAL_STYLE, space)
        self.assertEqual(visuals.flags_from_form({"visual_lens": "anamorphic", "visual_composition": "thirds"}, "image")[0],
                         ["--visual", "lens=anamorphic", "--visual", "composition=thirds"])
        self.assertIn("lens and focus: anamorphic lens", visuals.paragraph({"lens": ["anamorphic"]}))
        # A focal length and a focus together, side by side rather than blended; two of one kind is one too many.
        both = visuals.flags_from_form({"visual_lens": "lens_85", "visual_lens_2": "shallow"}, "image")[0]
        self.assertEqual(both, ["--visual", "lens=lens_85,shallow"])
        self.assertIn("85mm portrait lens, flattering compression, the background softly blurred; wide-open aperture",
                      visuals.appended("a cat", visuals.from_argv(both)))
        self.assertEqual(visuals.flags_from_form({"visual_lens": "lens_85", "visual_lens_2": "telephoto"}, "image"),
                         (None, "One of each kind of lens and focus in Visual."))
        with self.assertRaises(ValueError):
            visuals.parse(["lens=shallow,deep_focus"])
        self.assertTrue(next(step for step in visuals.steps("image") if step["name"] == "lens")["one_per_kind"])

    def test_a_mood_brings_its_own_air(self):
        eerie = visuals.sample_prompt("mood", "eerie")
        self.assertIn("Eerie unsettling mood", eerie)
        self.assertNotIn(visuals.NEUTRAL_LIGHT, eerie.lower(), "not the same overcast day each time")
        self.assertIn(visuals.NEUTRAL_FRAMING, eerie)
        self.assertEqual(visuals.flags_from_form({"visual_mood": "serene"}, "video")[0], ["--visual", "mood=serene"])
        self.assertIn("mood: serene and calm mood", visuals.paragraph({"mood": ["serene"]}))

    def test_a_loras_samples_are_made_at_each_end_of_its_range(self):
        self.assertEqual(visuals.lora_strengths("Krea2_realism-V2.safetensors"), [0.7, 1.5])
        self.assertEqual(visuals.lora_strengths("Krea2_ultra_real_v2_pro_SFW.safetensors"), [0.4, 0.6, 0.8], "both ranges' ends")
        self.assertEqual(visuals.lora_strengths("someone_elses.safetensors"), list(visuals.LORA_FALLBACK))
        self.assertEqual(visuals.lora_picture(r"Krea2\Krea2_realism-V2.safetensors", 1.5), "lora-krea2_realism-v2@1.5.webp")
        made = {"krea2": {"lora-krea2_realism-v2@0.7.webp", "lora-krea2_realism-v2@1.5.webp", "style-anime.webp"}}
        self.assertEqual(visuals.lora_sets(made), {"krea2": {"krea2_realism-v2": [0.7, 1.5]}})
        self.assertNotIn("Half-body", visuals.lora_sample_prompt().split(".")[0], "the neutral sample, nothing picked")
        self.assertIn(visuals.SUBJECT[1:], visuals.lora_sample_prompt())

    def test_a_subject_leaves_out_what_doesnt_fit_it(self):
        form = {"visual_subject": "landscape", "visual_framing": "close_up", "visual_lighting": "golden_hour"}
        flags = visuals.flags_from_form(form, "image")[0]
        self.assertEqual(flags, ["--visual", "subject=landscape", "--visual", "lighting=golden_hour"], "no framing of a landscape")
        self.assertTrue(visuals.appended("mountains", visuals.from_argv(flags)).startswith("mountains. A landscape scene"))
        pattern = visuals.flags_from_form({"visual_subject": "pattern", "visual_angle": "low", "visual_lens": "macro"}, "image")[0]
        self.assertEqual(pattern, ["--visual", "subject=pattern"])
        subject = visuals.steps("image")[0]
        self.assertEqual(subject["name"], "subject")
        self.assertIn("framing", next(card for card in subject["cards"] if card["id"] == "food")["skips"])
        # Its own samples: a landscape's style cards made of the valley, the person's as before, and its own card once.
        self.assertEqual(visuals.picture_name("style", "anime", "landscape"), "style-anime~landscape.webp")
        self.assertEqual(visuals.picture_name("style", "anime", "person"), "style-anime.webp")
        self.assertIn("mountain valley", visuals.sample_prompt("style", "anime", "landscape"))
        self.assertIn("ramen", visuals.sample_prompt("subject", "food"))
        steps = {step for step, *_ in visuals.samples("landscape")}
        self.assertFalse(steps & {"subject", "framing", "motion"})
        made = visuals.steps("image", {"krea2": {"style-anime.webp", "style-anime~landscape.webp"}})[1]
        self.assertEqual(next(c for c in made["cards"] if c["id"] == "anime")["made"], {"person": ["krea2"], "landscape": ["krea2"]})

    def test_an_angle_is_a_height_and_a_facing(self):
        self.assertEqual(visuals.flags_from_form({"visual_angle": "low", "visual_angle_2": "behind"}, "image")[0],
                         ["--visual", "angle=low,behind"])
        # An extreme angle is a height: it can't go with another.
        self.assertEqual(visuals.flags_from_form({"visual_angle": "low", "visual_angle_2": "ground_up"}, "image"),
                         (None, "One of each kind of camera angle in Visual."))
        self.assertEqual(visuals.parse(["angle=ground_up,looking_back"]), {"angle": ["ground_up", "looking_back"]})
        self.assertEqual(visuals.slot("angle", "worms_eye"), "Height")


    def test_a_theme_dresses_and_places_the_subject(self):
        self.assertGreaterEqual(len(visuals.THEMES), 100, "wide coverage")
        self.assertEqual(set(kind for _, _, kind, _ in visuals.THEMES), set(visuals.THEME_KINDS))
        medieval = visuals.sample_prompt("theme", "medieval")
        self.assertIn("Medieval world", medieval)
        self.assertNotIn("charcoal wool coat", medieval, "the theme says what's worn and where")
        self.assertIn(visuals.SUBJECT_ALONE[1:], medieval)
        both = visuals.flags_from_form({"visual_theme": "cyberpunk_theme", "visual_theme_2": "feudal_japan"}, "image")[0]
        self.assertEqual(both, ["--visual", "theme=cyberpunk_theme,feudal_japan"])
        self.assertIn("theme: a blend of cyberpunk world", visuals.paragraph(visuals.from_argv(both)))
        with self.assertRaises(ValueError):
            visuals.parse(["theme=gothic,zen,viking"])


    def test_each_model_has_its_own_samples_and_krea_fills_in(self):
        name = visuals.picture_name("style", "anime")
        style = visuals.steps("image", {"qwen_image": {name}, "krea2": {name, visuals.picture_name("style", "manga")}})[1]
        cards = {card["id"]: card for card in style["cards"]}
        self.assertEqual(cards["anime"]["made"], {"person": ["krea2", "qwen_image"]}, "the default set first")
        self.assertEqual(cards["manga"]["made"], {"person": ["krea2"]})
        self.assertNotIn("made", cards["pencil"])
        with tempfile.TemporaryDirectory() as folder:
            os.makedirs(os.path.join(folder, "krea2"))
            open(os.path.join(folder, "krea2", name), "wb").close()
            open(os.path.join(folder, "stray.webp"), "wb").close()
            from panel import server
            with mock.patch.object(server, "VISUALS_DIR", folder):
                self.assertEqual(server.visual_pictures(), {"krea2": {name}}, "a set a folder")
                # Made since the page loaded: the wizard asks again as it opens, and sees it.
                open(os.path.join(folder, "krea2", "lora-realism@1.webp"), "wb").close()
                fresh = server.app.test_client().get("/visual-samples").get_json()
                self.assertEqual(fresh["made"]["image"]["style"]["anime"], {"person": ["krea2"]})
                self.assertEqual(fresh["loras"], {"krea2": {"realism": [1.0]}})

    def test_drawn_styles_are_marked_for_a_realism_lora(self):
        import re
        cards = {card["id"]: card for card in visuals.steps("image")[1]["cards"]}
        self.assertTrue(cards["watercolour"].get("drawn") and cards["anime"].get("drawn"))
        self.assertFalse(cards["cinematic"].get("drawn") or cards["portra"].get("drawn") or cards["film_noir"].get("drawn"))
        for lora in ("Krea2_realism-V2.safetensors", "Krea2_UltraReal_v2.safetensors"):
            self.assertRegex(lora, re.compile(visuals.REALISM_LORA, re.I))
        self.assertNotRegex("Krea2_Detail_V1.safetensors", re.compile(visuals.REALISM_LORA, re.I))

    def test_an_edit_takes_only_a_change_to_the_whole_picture(self):
        chosen = visuals.parse(["style=watercolour", "framing=close_up", "angle=low", "lighting=neon", "subject=landscape"])
        self.assertEqual(visuals.for_edit(chosen), {"style": ["watercolour"], "lighting": ["neon"]})
        from PIL import Image
        from pipelines.image import main
        comfy = mock.Mock()
        comfy.model.return_value = None
        comfy.takes.return_value = {"min_images": 1, "max_images": 1}
        with tempfile.TemporaryDirectory() as folder:
            picture = os.path.join(folder, "picture.png")
            Image.new("RGB", (64, 64)).save(picture, "PNG")
            args = main.parse_args(["make it rain", "--direct", "--image", picture, "--visual", "style=watercolour",
                                    "--visual", "framing=close_up"])
            with mock.patch.object(paths, "RUNS_DIR", folder), mock.patch.object(paths, "OUTPUT_DIR", folder), \
                 mock.patch.dict(os.environ, {"COMFYUI_WORKFLOW": ""}), mock.patch.object(main, "ImageClient", return_value=comfy), \
                 mock.patch.object(main.titles, "titled", return_value="Set"):
                state = main.plan_run(args, main.STAGES)
        self.assertIn("Loose watercolour", state.shots[0]["prompt"])
        self.assertNotIn("Close-up", state.shots[0]["prompt"], "an edit keeps the picture's framing")
        self.assertEqual(state.visual, {"style": ["watercolour"], "framing": ["close_up"]}, "kept as picked, for Continue")

    def test_the_look_comes_before_what_an_attached_picture_carries_over(self):
        self.assertIn("what to carry over from an attached picture", visuals.paragraph({"style": ["watercolour"]}))

    def test_a_picked_step_never_also_varies(self):
        # The browser sets the chip to stay on Save, but a chip or preset set after it would tell the writer both.
        self.assertEqual(visuals.unvaried(["lighting", "pose", "camera"], {"lighting": ["neon"], "angle": ["low"]}), ["pose"])
        self.assertEqual(visuals.unvaried(["lighting"], {}), ["lighting"])
        from pipelines.image import main
        args = main.parse_args(["a cat", "--count", "3", "--vary", "lighting,pose", "--visual", "lighting=neon"])
        self.assertEqual(args.vary, ["pose"])

    def test_a_stopped_set_is_continued_only_with_the_same_look(self):
        from pipelines.image.run_state import RunState
        state = RunState.new("a cat", 2, True, 512, 512, workflow="w.json")
        state.shots = [{"number": 1, "prompt": "a cat. Neon.", "file": None}, {"number": 2, "prompt": "a cat. Neon.", "file": None}]
        state.inputs = image_panel.video_media.inputs_fingerprint([], [])
        state.visual = {"lighting": ["neon"]}
        flags = ["--count", "2", "--direct"]
        with mock.patch.object(image_panel, "list_runs", return_value=[state]), \
             mock.patch.object(image_panel, "busy_runs", return_value=set()):
            find = lambda more: image_panel.run_to_continue("a cat", flags + more, {"COMFYUI_WORKFLOW": "w.json"}, [])
            self.assertIs(find(["--visual", "lighting=neon"]), state)
            self.assertIsNone(find(["--visual", "lighting=candle"]), "another look is another set")
            self.assertIsNone(find([]), "no look now: its prompts have one")
            state.visual = None
            self.assertIs(find([]), state, "a set from before Visual, without a look, still continues")

    def test_the_look_is_kept_with_the_run(self):
        from pipelines.image import main
        comfy = mock.Mock()
        comfy.model.return_value = None
        comfy.takes.return_value = {"min_images": 0, "max_images": 0}
        args = main.parse_args(["a cat", "--direct", "--visual", "style=cinematic,anime"])
        with tempfile.TemporaryDirectory() as folder, \
             mock.patch.object(paths, "RUNS_DIR", folder), mock.patch.object(paths, "OUTPUT_DIR", folder), \
             mock.patch.dict(os.environ, {"COMFYUI_WORKFLOW": ""}), mock.patch.object(main, "ImageClient", return_value=comfy), \
             mock.patch.object(main.titles, "titled", return_value="Set"):
            state = main.plan_run(args, main.STAGES)
        self.assertEqual(state.visual, {"style": ["cinematic", "anime"]})


if __name__ == "__main__":
    unittest.main()
