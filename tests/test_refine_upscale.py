"""Hires fix and Ultimate SD Upscale, spliced into the set's own workflow after its last sampler."""
import copy
import unittest

from pipelines.image import refine_upscale as ru

KSAMPLER = {
    "1": {"class_type": "UNETLoader", "inputs": {}},
    "2": {"class_type": "CLIPTextEncode", "inputs": {"text": "a cat"}},
    "3": {"class_type": "CLIPTextEncode", "inputs": {"text": ""}},
    "4": {"class_type": "EmptyLatentImage", "inputs": {"width": 1024, "height": 1024}},
    "5": {"class_type": "KSampler", "inputs": {"model": ["1", 0], "positive": ["2", 0], "negative": ["3", 0], "latent_image": ["4", 0],
                                               "seed": 5, "steps": 8, "cfg": 1.0, "sampler_name": "euler", "scheduler": "simple", "denoise": 1}},
    "6": {"class_type": "VAELoader", "inputs": {}},
    "7": {"class_type": "VAEDecode", "inputs": {"samples": ["5", 0], "vae": ["6", 0]}},
    "8": {"class_type": "SaveImage", "inputs": {"images": ["7", 0]}},
}


def two_passes():
    """As LatentHeart's Krea 2: a first pass, a second on its latent, then SeedVR2 on the decoded image."""
    api = copy.deepcopy(KSAMPLER)
    api["5"]["class_type"] = "ClownsharKSampler_Beta"
    api["5"]["inputs"]["sampler_name"] = "res_2s"
    api["9"] = {"class_type": "ClownsharKSampler_Beta", "inputs": {"model": ["1", 0], "positive": ["2", 0], "negative": ["3", 0],
                                                                   "latent_image": ["5", 0], "denoise": ["10", 0], "steps": 6, "cfg": 1.0,
                                                                   "sampler_name": "res_2s", "scheduler": "beta57", "seed": 9}}
    api["10"] = {"class_type": "PrimitiveFloat", "inputs": {"value": 0.5}}
    api["7"]["inputs"]["samples"] = ["9", 0]
    api["11"] = {"class_type": "SeedVR2VideoUpscaler", "inputs": {"image": ["7", 0]}}
    api["8"]["inputs"]["images"] = ["11", 0]
    return api


class NoHiresTest(unittest.TestCase):
    def test_hires_fix_is_gone(self):
        self.assertNotIn("hires", ru.SPLICES)
        self.assertNotIn("Hires fix", ru.IN_GENERATION)

    def test_no_decoded_sampler_is_unsupported(self):
        with self.assertRaises(ru.Unsupported):
            ru.usdu({"1": {"class_type": "SaveImage", "inputs": {}}}, "up.png")


class UltimateTest(unittest.TestCase):
    def test_ksampler_gives_model_prompts_and_its_settings(self):
        api = ru.usdu(copy.deepcopy(KSAMPLER), "up.png", denoise=0.3)
        node = api["ru_usdu"]
        self.assertEqual(node["class_type"], "UltimateSDUpscaleCustomSample")
        inputs = node["inputs"]
        # The tiles start at the noise asked for, evenly down to none: not a "denoise" a shifted schedule makes far more.
        self.assertEqual(inputs["custom_sigmas"], ["ru_sigmas", 0])
        self.assertEqual(api["ru_sigmas"]["inputs"]["sigmas"], "0.3000, 0.2000, 0.1000, 0.0000", "as much of its 8 steps as 0.3 is: 3")
        self.assertEqual((inputs["custom_sampler"], api["ru_sampler"]["inputs"]["sampler_name"]), (["ru_sampler", 0], "euler"))
        self.assertEqual((inputs["model"], inputs["positive"], inputs["negative"], inputs["vae"]), (["1", 0], ["2", 0], ["3", 0], ["6", 0]))
        self.assertEqual((inputs["steps"], inputs["seed"], inputs["sampler_name"], inputs["scheduler"], inputs["denoise"]), (8, 5, "euler", "simple", 0.3))
        self.assertEqual((inputs["mode_type"], inputs["tile_width"], inputs["mask_blur"], inputs["upscale_by"]), ("Chess", 768, 16, 2.0))
        self.assertEqual(api["ru_model"]["inputs"]["model_name"], "4x-UltraSharp.pth")
        self.assertEqual(api["ru_show"]["inputs"]["images"], ["ru_usdu", 0])
        self.assertNotIn("5", api, "the sampler itself doesn't run")

    def test_a_res4lyf_sampler_runs_as_itself(self):
        api = ru.usdu(two_passes(), "up.png")
        inputs = api["ru_usdu"]["inputs"]
        self.assertEqual((inputs["sampler_name"], api["ru_sampler"]["inputs"]["sampler_name"]), ("res_2s", "res_2s"), "RES4LYF's own, as KSampler knows it")
        api = two_passes()
        api["9"]["inputs"]["sampler_name"] = "exponential/made_up"
        self.assertEqual(ru.usdu(api, "up.png")["ru_sampler"]["inputs"]["sampler_name"], "euler", "one KSampler lacks: euler")
        self.assertEqual((ru.refine_steps(0.2, 8), ru.refine_steps(0.05, 8), ru.refine_steps(0.5, 30)), (2, 2, 15))
        self.assertEqual(api["ru_sigmas"]["inputs"]["sigmas"], "0.2000, 0.1000, 0.0000", "by default as Krea 2's second pass: 0.2 in two steps")

    def test_a_guider_goes_to_the_guider_node(self):
        api = copy.deepcopy(KSAMPLER)
        api["5"] = {"class_type": "SamplerCustomAdvanced", "inputs": {"noise": ["12", 0], "guider": ["13", 0], "sampler": ["14", 0],
                                                                       "sigmas": ["15", 0], "latent_image": ["4", 0]}}
        for node_id in ("12", "13", "14", "15"):
            api[node_id] = {"class_type": "X", "inputs": {}}
        node = ru.usdu(api, "up.png")["ru_usdu"]
        self.assertEqual(node["class_type"], "UltimateSDUpscaleGuider")
        self.assertEqual((node["inputs"]["guider"], node["inputs"]["sigmas"]), (["13", 0], ["ru_sigmas", 0]))

    def test_sampler_custom_keeps_its_own_sampler_and_schedule(self):
        api = copy.deepcopy(KSAMPLER)
        api["5"] = {"class_type": "SamplerCustom", "inputs": {"model": ["1", 0], "positive": ["2", 0], "negative": ["3", 0], "cfg": 4.0,
                                                              "sampler": ["14", 0], "sigmas": ["15", 0], "latent_image": ["4", 0], "noise_seed": 3}}
        for node_id in ("14", "15"):
            api[node_id] = {"class_type": "X", "inputs": {}}
        node = ru.usdu(api, "up.png")["ru_usdu"]
        self.assertEqual(node["class_type"], "UltimateSDUpscaleCustomSample")
        self.assertEqual((node["inputs"]["custom_sampler"], node["inputs"]["custom_sigmas"], node["inputs"]["cfg"]), (["14", 0], ["ru_sigmas", 0], 4.0))


class InGenerationTest(unittest.TestCase):
    def test_each_upscale_ends_exactly_at_the_size_chosen_after_freeing_vram(self):
        for method, inner in (("ultrasharp", "ru_sharp"), ("usdu", "ru_usdu"), ("seedvr2", "ru_seedvr2")):
            api = ru.in_generation(two_passes(), method, (2048, 3072), scale=2.5)
            self.assertEqual(api["11"]["inputs"]["image"], ["ru_size", 0], f"{method}: what came after reads the upscaled image")
            self.assertEqual((api["ru_size"]["inputs"]["width"], api["ru_size"]["inputs"]["height"]), (2048, 3072))
            self.assertEqual(api["ru_size"]["inputs"]["image"], [inner, 0])
            self.assertEqual(api["ru_free"]["inputs"]["image"], ["7", 0], "the set's model unloaded first")
            self.assertIn("5", api, "the workflow still makes its image")

    def test_ultimate_sd_upscales_by_the_scale_and_seedvr2_to_the_shorter_side(self):
        self.assertEqual(ru.in_generation(copy.deepcopy(KSAMPLER), "usdu", (2000, 2000), scale=2.5)["ru_usdu"]["inputs"]["upscale_by"], 2.5)
        self.assertEqual(ru.in_generation(copy.deepcopy(KSAMPLER), "usdu", (9000, 9000), scale=9)["ru_usdu"]["inputs"]["upscale_by"], ru.MOST_SCALE)
        self.assertEqual(ru.in_generation(copy.deepcopy(KSAMPLER), "seedvr2", (2160, 3840))["ru_seedvr2"]["inputs"]["resolution"], 2160)
        seedvr2 = ru.in_generation(copy.deepcopy(KSAMPLER), "seedvr2", (2160, 3840), denoise=0.15)["ru_seedvr2"]["inputs"]
        self.assertEqual(seedvr2["latent_noise_scale"], 0.15, "its denoise, as its latent noise")
        self.assertNotIn("Ultimate SD", ru.IN_GENERATION, "no longer offered in Generate")

    def test_it_can_end_at_the_size_it_was_made_at_restored_or_supersampled(self):
        # Supersampled with UltraSharp: its 4x taken to twice the size, then to the size it was made at.
        api = ru.in_generation(copy.deepcopy(KSAMPLER), "ultrasharp", (1024, 768), output="supersample")
        self.assertEqual((api["ru_twice"]["inputs"]["width"], api["ru_twice"]["inputs"]["height"]), (2048, 1536))
        self.assertEqual(api["ru_twice"]["inputs"]["image"], ["ru_sharp", 0])
        self.assertEqual((api["ru_size"]["inputs"]["image"], api["ru_size"]["inputs"]["width"]), (["ru_twice", 0], 1024))
        # SeedVR2: restored at its own size, or made at twice it; its sharp model where asked.
        native = ru.in_generation(copy.deepcopy(KSAMPLER), "seedvr2", (1024, 768), output="native", model="sharp")
        self.assertEqual(native["ru_seedvr2"]["inputs"]["resolution"], 768)
        self.assertEqual(native["ru_dit"]["inputs"]["model"], "seedvr2_ema_7b_sharp_fp16.safetensors")
        twice = ru.in_generation(copy.deepcopy(KSAMPLER), "seedvr2", (1024, 768), output="supersample")
        self.assertEqual((twice["ru_seedvr2"]["inputs"]["resolution"], twice["ru_size"]["inputs"]["height"]), (1536, 768))
        self.assertEqual(twice["ru_dit"]["inputs"]["model"], "seedvr2_ema_7b_fp16.safetensors")
        # UltraSharp supersampled at 3x works no further than the 4x it makes, then ends at 3x.
        thrice = ru.in_generation(copy.deepcopy(KSAMPLER), "ultrasharp", (3072, 3072), scale=3, output="supersample")
        self.assertEqual((thrice["ru_twice"]["inputs"]["width"], thrice["ru_size"]["inputs"]["width"]), (4096, 3072))
        # Only SeedVR2 restores at its size: UltraSharp asked to supersamples instead.
        self.assertIn("ru_twice", ru.in_generation(copy.deepcopy(KSAMPLER), "ultrasharp", (1024, 768), output="native"))

    def test_without_free_memory_it_reads_the_decoder(self):
        api = ru.in_generation(copy.deepcopy(KSAMPLER), "ultrasharp", (2048, 2048), free_memory=False)
        self.assertNotIn("ru_free", api)
        self.assertEqual(api["ru_sharp"]["inputs"]["image"], ["7", 0])

    def test_final_sizes_are_parsed(self):
        self.assertEqual(ru.parse_final("2560x1440"), (2560, 1440))
        self.assertIsNone(ru.parse_final("big"))
        self.assertIsNone(ru.parse_final("20000x10"))


if __name__ == "__main__":
    unittest.main()
