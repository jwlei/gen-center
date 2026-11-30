"""
A finished image is saved as Settings say (PNG as small as it goes, lossless WebP, WebP 95), with the workflow ComfyUI
wrote into it: its seed and model are read back from any of them.
"""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fakes  # noqa: E402,F401  Set isolated paths before importing the application.
from PIL import Image  # noqa: E402
from PIL.PngImagePlugin import PngInfo  # noqa: E402

from core import model_files  # noqa: E402
from panel import settings  # noqa: E402
from pipelines.image import media  # noqa: E402
from pipelines.image.upscale import keep_origin  # noqa: E402
from scripts import compact_images  # noqa: E402

PROMPT = json.dumps({"3": {"class_type": "KSampler", "inputs": {"seed": 1234}},
                     "4": {"class_type": "UNETLoader", "inputs": {"unet_name": "krea2.safetensors"}}})


def comfy_png(path, mode="RGB"):
    """As ComfyUI writes one: lightly compressed, its workflow in it. A gradient, so compressing harder pays."""
    gradient = Image.linear_gradient("L").resize((128, 128))
    image = gradient.convert(mode)
    if mode == "RGBA":
        image.putalpha(gradient.rotate(90))  # See-through in part: an alpha WebP has to keep.
    info = PngInfo()
    info.add_text("prompt", PROMPT)
    info.add_text("workflow", "{}")
    image.save(path, pnginfo=info, compress_level=1)
    return image


class FinishTest(unittest.TestCase):
    def test_png_keeps_pixels_and_workflow_in_less_space(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "a.png")
            original = comfy_png(path)
            before = os.path.getsize(path)
            self.assertEqual(media.finish(path, "png"), path)
            self.assertLess(os.path.getsize(path), before)
            with Image.open(path) as image:
                self.assertEqual(image.tobytes(), original.tobytes(), "the same pixels")
            self.assertEqual(media.seeds_in(path), {1234}, "the workflow, and with it its seed")
            self.assertEqual(os.listdir(folder), ["a.png"], "nothing left beside it")

    def test_lossless_webp_keeps_every_pixel_and_the_workflow_and_replaces_the_png(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "a.png")
            original = comfy_png(path, "RGBA")
            made = media.finish(path, "webp_lossless")
            self.assertEqual(made, os.path.join(folder, "a.webp"))
            self.assertEqual(os.listdir(folder), ["a.webp"], "the PNG it was made from goes")
            with Image.open(made) as image:
                self.assertEqual((image.format, image.mode), ("WEBP", "RGBA"))
                self.assertEqual(image.tobytes(), original.tobytes(), "every pixel, transparency too")
            self.assertEqual(media.seeds_in(made), {1234})
            self.assertEqual(model_files.files_of_image(made)["model"], "krea2.safetensors", "its model, for its pill")

    def test_webp95_keeps_the_workflow_as_comfyui_does_and_text_that_isnt_ascii(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "a.webp")
            texts = {"prompt": PROMPT, "workflow": "{}", "upscaled_with": "SeedVR2, 3× (2496p)", "note": '"quoted"'}
            made = media.save_image(Image.new("RGB", (64, 64), "red"), path, texts, "webp95")
            with Image.open(made) as image:
                self.assertEqual(media.image_texts(image), texts)
                self.assertEqual(image.getexif()[media.WEBP_PROMPT_TAG], f"prompt:{PROMPT}", "where ComfyUI looks for it")

    def test_too_big_for_webp_is_saved_as_png(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(media, "WEBP_MOST_EDGE", 32):
            made = media.save_image(Image.new("RGB", (64, 16), "red"), os.path.join(folder, "a.png"), {}, "webp95")
            self.assertEqual(os.path.basename(made), "a.png")

    def test_settings_choose_the_format(self):
        self.assertEqual(settings.IMAGE_FORMATS, tuple(media.SAVE_FORMATS), "each choice is a format it can save")
        with mock.patch.object(settings, "load", return_value={"image_format": "webp95"}):
            self.assertEqual(media.save_format(), "webp95")
        with mock.patch.object(settings, "load", return_value={"image_format": "gif"}):
            self.assertEqual(media.save_format(), "png")

    def test_an_upscale_is_saved_as_settings_say_keeping_the_originals_workflow(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(media, "save_format", return_value="webp_lossless"):
            source, made = os.path.join(folder, "a.webp"), os.path.join(folder, "a_upscaled.png")
            comfy_png(os.path.join(folder, "a.png"))
            media.finish(os.path.join(folder, "a.png"))
            Image.new("RGB", (16, 16), "red").save(made)
            path = keep_origin(source, made, "SeedVR2")
            self.assertEqual(os.path.basename(path), "a_upscaled.webp")
            self.assertEqual(media.seeds_in(path), {1234})
            self.assertEqual(sorted(os.listdir(folder)), ["a.webp", "a_upscaled.webp"])

    def test_making_an_image_opaque_keeps_its_workflow(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "a.png")
            comfy_png(path, "RGBA")
            media.opaque(path)
            with Image.open(path) as image:
                self.assertEqual(image.mode, "RGB")
            self.assertEqual(media.seeds_in(path), {1234})


class CompactExistingTest(unittest.TestCase):
    def test_an_existing_image_is_compacted_keeping_its_pixels_workflow_and_date(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "a.png")
            original = comfy_png(path)
            os.utime(path, (1_000_000, 1_000_000))
            before, after = compact_images.compact_one(path)
            self.assertEqual(os.path.getsize(path), after)
            self.assertLess(after, before)
            with Image.open(path) as image:
                self.assertEqual(image.tobytes(), original.tobytes())
            self.assertEqual(media.seeds_in(path), {1234})
            self.assertEqual(os.path.getmtime(path), 1_000_000, "its date: the gallery's order and thumbnails")
            self.assertEqual(os.listdir(folder), ["a.png"])

    def test_a_dry_run_changes_nothing(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "a.png")
            comfy_png(path)
            with open(path, "rb") as f:
                kept = f.read()
            before, after = compact_images.compact_one(path, dry_run=True)
            self.assertLess(after, before, "it says what it would save")
            with open(path, "rb") as f:
                self.assertEqual(f.read(), kept)
            self.assertEqual(os.listdir(folder), ["a.png"])


class WebpSizeTest(unittest.TestCase):
    def test_a_webps_size_is_read_from_its_header_whatever_kind(self):
        # Pillow reads and decodes the whole file to say it: Output's listing took about 26 s on it after a start.
        from panel.image import _resolution, webp_size
        with tempfile.TemporaryDirectory() as folder:
            for name, options in (("lossy", {"quality": 95}), ("lossless", {"lossless": True}),
                                  ("extended", {"quality": 95, "exif": b"Exif" + bytes(2)}), ("alpha", {"lossless": True, "mode": "RGBA"})):
                with self.subTest(name):
                    path = os.path.join(folder, name + ".webp")
                    Image.new(options.pop("mode", "RGB"), (1391, 3025)).save(path, "WEBP", **options)
                    with open(path, "rb") as f:
                        self.assertEqual(webp_size(f.read(30)), (1391, 3025))
                    with mock.patch("panel.image.Image.open", side_effect=AssertionError("Pillow opened it")):
                        self.assertEqual(_resolution(path), "1391x3025")
            png = os.path.join(folder, "a.png")
            Image.new("RGB", (40, 30)).save(png)
            with open(png, "rb") as f:
                self.assertIsNone(webp_size(f.read(30)))
            self.assertEqual(_resolution(png), "40x30", "anything else as Pillow reads it")


if __name__ == "__main__":
    unittest.main()
