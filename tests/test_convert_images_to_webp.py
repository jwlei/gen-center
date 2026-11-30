"""Images made as PNGs turned into lossless WebPs: every pixel kept, and their set and collections pointed at them."""
import json
import os
import shutil
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fakes  # noqa: E402,F401  Set isolated paths before importing the application.
from PIL import Image  # noqa: E402
from PIL.PngImagePlugin import PngInfo  # noqa: E402

from pipelines.image import media, paths  # noqa: E402
from pipelines.image.run_state import RunState  # noqa: E402
from scripts import convert_images_to_webp as convert  # noqa: E402

PROMPT = json.dumps({"3": {"class_type": "KSampler", "inputs": {"seed": 1234}}})
LONG_AGO = 1_000_000


def made_set(run_id, files):
    """A set with these images, as ComfyUI writes them, saved long enough ago to be finished."""
    state = RunState.new("a knight", len(files), True, 64, 64)
    state.id, state.output_name = run_id, f"Knights_{run_id}"
    state.shots = [{"number": number, "title": f"Version {number}", "prompt": "p", "file": name}
                   for number, name in enumerate(files, 1)]
    os.makedirs(state.output_dir, exist_ok=True)
    pixels = {}
    for name in files:
        image = Image.linear_gradient("L").resize((64, 64)).convert("RGB")
        info = PngInfo()
        info.add_text("prompt", PROMPT)
        image.save(os.path.join(state.output_dir, name), pnginfo=info, compress_level=1)
        os.utime(os.path.join(state.output_dir, name), (LONG_AGO, LONG_AGO))
        pixels[name] = image.tobytes()
    state.save()
    os.utime(state.path, (LONG_AGO, LONG_AGO))
    return state, pixels


class ConvertTest(unittest.TestCase):
    def setUp(self):
        for folder in (paths.RUNS_DIR, paths.OUTPUT_DIR):
            shutil.rmtree(folder, ignore_errors=True)
        self.addCleanup(lambda: [shutil.rmtree(folder, ignore_errors=True) for folder in (paths.RUNS_DIR, paths.OUTPUT_DIR)])
        logs = os.path.dirname(convert.COLLECTIONS_FILE)
        os.makedirs(logs, exist_ok=True)
        self.queue = os.path.join(logs, "test_queue.json")
        self.collections = os.path.join(logs, "test_collections.json")
        for name, path in (("QUEUE_FILE", self.queue), ("COLLECTIONS_FILE", self.collections)):
            patcher = mock.patch.object(convert, name, path)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(lambda: [os.remove(path) for path in (self.queue, self.collections) if os.path.exists(path)])

    def run_script(self, *argv):
        with mock.patch.object(sys, "argv", ["convert", *argv]), mock.patch.object(convert, "ProcessPoolExecutor", ThreadPoolExecutor):
            convert.main()

    def test_a_set_becomes_webp_keeping_every_pixel_its_workflow_and_date_and_collections_follow(self):
        state, pixels = made_set("image_20260101_000001", ["a_001.png", "a_002.png"])
        with open(self.collections, "w", encoding="utf-8") as f:
            json.dump({"collections": [{"id": "c1", "name": "Mine", "items": [{"kind": "image", "run": state.id, "file": "a_001.png"},
                                                                           {"kind": "film", "name": "a_001.png"}],
                                        "cover": {"kind": "image", "run": state.id, "file": "a_002.png"}}]}, f)
        self.run_script()
        after = RunState.load(state.id)
        self.assertEqual([shot["file"] for shot in after.shots], ["a_001.webp", "a_002.webp"])
        self.assertEqual(sorted(os.listdir(state.output_dir)), ["a_001.webp", "a_002.webp"], "the PNGs go")
        for shot in after.shots:
            path = after.image_path(shot)
            with Image.open(path) as image:
                self.assertEqual(image.tobytes(), pixels[shot["file"].replace(".webp", ".png")], "every pixel")
            self.assertEqual(media.seeds_in(path), {1234}, "its workflow, and with it its seed")
            self.assertEqual(os.path.getmtime(path), LONG_AGO, "its date: the gallery's order and thumbnails")
        with open(self.collections, encoding="utf-8") as f:
            collection = json.load(f)["collections"][0]
        self.assertEqual([item.get("file") or item.get("name") for item in collection["items"]], ["a_001.webp", "a_001.png"],
                         "its image follows; a film of the same name doesn't")
        self.assertEqual(collection["cover"]["file"], "a_002.webp")

    def test_a_set_something_queued_opens_or_still_being_made_is_left_for_later(self):
        queued, _ = made_set("image_20260101_000002", ["q_001.png"])
        recent, _ = made_set("image_20260101_000003", ["r_001.png"])
        os.utime(recent.path, None)
        with open(self.queue, "w", encoding="utf-8") as f:
            json.dump([{"pipeline": "image", "argv": ["python", "-m", "pipelines.image.upscale", "--resume", queued.id]}], f)
        self.run_script()
        self.assertEqual(os.listdir(queued.output_dir), ["q_001.png"])
        self.assertEqual(os.listdir(recent.output_dir), ["r_001.png"])
        self.assertEqual(RunState.load(queued.id).shots[0]["file"], "q_001.png")

    def test_a_dry_run_changes_nothing(self):
        state, _ = made_set("image_20260101_000004", ["d_001.png"])
        self.run_script("--dry-run")
        self.assertEqual(os.listdir(state.output_dir), ["d_001.png"])
        self.assertEqual(RunState.load(state.id).shots[0]["file"], "d_001.png")


if __name__ == "__main__":
    unittest.main()
