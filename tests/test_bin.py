"""The bin (panel/trash.py): what is deleted waits 3 days, to be put back, moved into a collection, or deleted for good."""
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fakes  # noqa: E402,F401  Set isolated paths before importing the application.
from PIL import Image  # noqa: E402

from panel import app as _sides  # noqa: E402,F401
from panel import collections, server, settings, stats, trash  # noqa: E402
from panel import video as video_panel  # noqa: E402
from pipelines.image.run_state import RunState  # noqa: E402


class BinTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.temp, ignore_errors=True)
        self.videos = os.path.join(self.temp, "video")
        os.makedirs(self.videos)
        for patch in (mock.patch.object(trash, "TRASH_DIR", os.path.join(self.temp, "trash")),
                      mock.patch.object(collections, "PATH", os.path.join(self.temp, "collections.json")),
                      mock.patch.object(settings, "PATH", os.path.join(self.temp, "settings.json")),
                      mock.patch.object(stats, "STATS_PATH", os.path.join(self.temp, "stats_deleted.json")),
                      mock.patch.dict(collections.FOLDERS, {"video": self.videos}),
                      mock.patch.object(video_panel.paths, "OUTPUT_DIR", self.videos)):
            patch.start()
            self.addCleanup(patch.stop)
        self.client = server.app.test_client()
        with self.client.session_transaction() as session:
            session["authed"] = True

    def make_set(self, count=3):
        state = RunState.new("a cat", count, True, 64, 64)
        state.update(output_name=f"cats_{state.id}", title="Cats",
                     shots=[{"number": n, "title": f"Version {n}", "prompt": f"cat {n}", "file": f"cat_{n}.png"} for n in range(1, count + 1)])
        os.makedirs(state.output_dir, exist_ok=True)
        for shot in state.shots:
            Image.new("RGB", (8, 8), (n := shot["number"] * 40, n, n)).save(state.image_path(shot))
        self.addCleanup(lambda: RunState.load(state.id) and RunState.load(state.id).remove())
        return state

    def bin(self):
        return self.client.get("/api/bin").get_json()["items"]

    def test_an_image_deleted_waits_in_the_bin_and_goes_back_to_its_place(self):
        state = self.make_set()
        self.assertTrue(self.client.post(f"/image-runs/{state.id}/delete/2").get_json()["ok"])
        self.assertEqual([s["file"] for s in RunState.load(state.id).shots], ["cat_1.png", "cat_3.png"])
        self.assertFalse(os.path.exists(os.path.join(state.output_dir, "cat_2.png")), "gone from Output")
        [entry] = self.bin()
        self.assertEqual((entry["kind"], entry["title"], entry["shot"], entry["count"]), ("image", "Cats", "Version 2", 1))
        with self.client.get(f"/api/bin/{entry['id']}/thumb") as thumb, self.client.get(f"/api/bin/{entry['id']}/media") as media:
            self.assertEqual((thumb.status_code, media.status_code), (200, 200), "its tile and its preview")
        self.assertTrue(self.client.post(f"/api/bin/{entry['id']}/restore").get_json()["ok"])
        back = RunState.load(state.id).shots
        self.assertEqual([(s["file"], s["prompt"]) for s in back], [("cat_1.png", "cat 1"), ("cat_2.png", "cat 2"), ("cat_3.png", "cat 3")],
                         "at its place, with its prompt")
        self.assertTrue(os.path.exists(os.path.join(state.output_dir, "cat_2.png")))
        self.assertEqual(self.bin(), [])

    def test_statistics_count_what_was_deleted_until_it_comes_back(self):
        state = self.make_set()
        self.assertTrue(self.client.post(f"/image-runs/{state.id}/delete/2").get_json()["ok"])
        deleted = self.client.get("/api/stats/deleted").get_json()
        self.assertTrue(deleted["since"])
        [row] = deleted["rows"]
        self.assertEqual(row["size"], "64x64")
        self.assertIn("llm", [kind for kind, _ in row["facts"]], "what made it, as its set's pills say it")
        self.assertNotIn("entry", row, "the bin's own names stay on the server")
        [entry] = self.bin()
        self.assertTrue(self.client.post(f"/api/bin/{entry['id']}/restore").get_json()["ok"])
        self.assertEqual(self.client.get("/api/stats/deleted").get_json()["rows"], [], "put back: not deleted after all")
        # A whole set: each of its images.
        self.assertTrue(self.client.post(f"/image-runs/{state.id}/delete").get_json()["ok"])
        self.assertEqual(len(self.client.get("/api/stats/deleted").get_json()["rows"]), 3)

    def test_a_whole_set_goes_back_into_its_collection_made_again_if_it_went(self):
        state = self.make_set(2)
        self.client.post("/api/collections/move", json={"kind": "image", "run": state.id, "file": "cat_1.png", "new": "Favourites"})
        self.client.post("/api/collections/move", json={"kind": "image", "run": state.id, "file": "cat_2.png", "new": "Other"})
        # Deleting each image of a set: the last takes the set with it, into the bin as one.
        self.assertTrue(self.client.post(f"/image-runs/{state.id}/delete/1").get_json()["ok"])
        self.assertTrue(self.client.post(f"/image-runs/{state.id}/delete/1").get_json()["ok"])
        self.assertIsNone(RunState.load(state.id))
        self.assertFalse(os.path.exists(state.output_dir))
        entries = {entry["kind"]: entry for entry in self.bin()}
        self.assertEqual(set(entries), {"image", "set"})
        # Its set in the bin too: the image waits for it.
        refused = self.client.post(f"/api/bin/{entries['image']['id']}/restore")
        self.assertEqual(refused.status_code, 409)
        self.assertIn("put that back first", refused.get_json()["error"])
        collections.apply({"image_sets": [], "videos": {"video": []}})  # The collections lose what went: both go
        self.assertEqual(collections._read(), [])
        self.assertTrue(self.client.post(f"/api/bin/{entries['set']['id']}/restore").get_json()["ok"])
        self.assertEqual([s["file"] for s in RunState.load(state.id).shots], ["cat_2.png"])
        self.assertTrue(self.client.post(f"/api/bin/{entries['image']['id']}/restore").get_json()["ok"])
        self.assertEqual([s["file"] for s in RunState.load(state.id).shots], ["cat_1.png", "cat_2.png"])
        self.assertEqual(sorted((c["name"], [i["file"] for i in c["items"]]) for c in collections._read()),
                         [("Favourites", ["cat_1.png"]), ("Other", ["cat_2.png"])], "each back in its collection, by name")

    def test_put_back_into_a_collection_of_your_choice(self):
        state = self.make_set(2)
        self.assertTrue(self.client.post(f"/image-runs/{state.id}/delete").get_json()["ok"])
        [entry] = self.bin()
        reply = self.client.post(f"/api/bin/{entry['id']}/collection", json={"new": "Keepers"}).get_json()
        self.assertTrue(reply["ok"], reply)
        [made] = collections._read()
        self.assertEqual((made["name"], [i["file"] for i in made["items"]]), ("Keepers", ["cat_1.png", "cat_2.png"]))
        self.assertEqual(self.client.post(f"/api/bin/{entry['id']}/collection", json={"to": "c_gone"}).status_code, 404)

    def test_a_film_goes_back_with_its_metadata(self):
        film = os.path.join(self.videos, "Storm_upscaled.mp4")
        with open(film, "wb") as f:
            f.write(b"video")
        with mock.patch.object(video_panel, "preserve_upscales"):
            self.assertTrue(video_panel.delete_video("video", film)["ok"])
        self.assertFalse(os.path.exists(film))
        [entry] = self.bin()
        self.assertEqual((entry["kind"], entry["film"], entry["name"]), ("film", True, "Storm_upscaled.mp4"))
        self.assertTrue(self.client.post(f"/api/bin/{entry['id']}/restore").get_json()["ok"])
        self.assertTrue(os.path.exists(film))

    def test_put_back_is_refused_where_something_new_is_now(self):
        film = os.path.join(self.videos, "Storm_upscaled.mp4")
        with open(film, "wb") as f:
            f.write(b"old")
        with mock.patch.object(video_panel, "preserve_upscales"):
            video_panel.delete_video("video", film)
        with open(film, "wb") as f:
            f.write(b"new")
        [entry] = self.bin()
        reply = self.client.post(f"/api/bin/{entry['id']}/restore")
        self.assertEqual(reply.status_code, 409)
        with open(film, "rb") as f:
            self.assertEqual(f.read(), b"new", "the new one is left alone")

    def test_after_three_days_it_goes_for_good_and_leaves_output_order(self):
        state = self.make_set(1)
        settings.update({"output_order": [f"image:{state.id}", "image:image_20200101_000000"]})
        self.client.post(f"/image-runs/{state.id}/delete")
        [entry] = self.bin()
        trash.purge_old(now=time.time() + trash.KEEP_SECONDS - 60)
        self.assertEqual(len(self.bin()), 1, "not yet")
        trash.purge_old(now=time.time() + trash.KEEP_SECONDS + 60)
        self.assertFalse(os.path.exists(os.path.join(trash.TRASH_DIR, entry["id"])))
        self.assertNotIn(f"image:{state.id}", settings.load()["output_order"])

    def test_delete_permanently_and_empty_the_bin(self):
        first = self.make_set(1)
        time.sleep(1.05)  # A set's id is its second
        second = self.make_set(1)
        self.client.post(f"/image-runs/{first.id}/delete")
        self.client.post(f"/image-runs/{second.id}/delete")
        one, other = self.bin()
        self.assertTrue(self.client.post(f"/api/bin/{one['id']}/delete").get_json()["ok"])
        self.assertEqual([entry["id"] for entry in self.bin()], [other["id"]])
        self.assertEqual(self.client.post(f"/api/bin/{one['id']}/restore").status_code, 404, "gone for good")
        self.assertEqual(self.client.post("/api/bin/empty").get_json(), {"ok": True, "gone": 1})
        self.assertEqual(self.bin(), [])

    def test_a_ready_shorts_topic_is_freed_only_once_it_goes_for_good(self):
        ready = os.path.join(self.temp, "ready")
        os.makedirs(ready)
        video = os.path.join(ready, "Short.mp4")
        for path in (video, os.path.join(ready, "Short.jpg")):
            with open(path, "wb") as f:
                f.write(b"x")
        from panel import shorts
        with mock.patch("pipelines.shorts.topic_history.forget_video") as forget:
            self.assertTrue(shorts.delete_video("output", video)["ok"])
            self.assertFalse(os.path.exists(os.path.join(ready, "Short.jpg")), "its thumbnail with it")
            forget.assert_not_called()
            [entry] = self.bin()
            self.assertFalse(entry["collectable"])
            trash.delete_now(entry["id"])
            forget.assert_called_once_with("Short.mp4")

    def test_output_order_drops_what_is_neither_there_nor_in_the_bin(self):
        kept, binned = self.make_set(1), None
        time.sleep(1.05)
        binned = self.make_set(1)
        self.client.post(f"/image-runs/{binned.id}/delete")
        settings.update({"output_order": [f"image:{kept.id}", f"image:{binned.id}", "image:image_20200101_000000", "film:gone.mp4"]})
        trash.forget_gone_from_order()
        self.assertEqual(settings.load()["output_order"], [f"image:{kept.id}", f"image:{binned.id}"], "in the bin: kept for its put back")

    def test_an_entry_names_only_what_it_holds(self):
        self.assertEqual(self.client.post("/api/bin/..%2F..%2Fsecret/restore").status_code, 404)
        self.assertEqual(self.client.get("/api/bin/image_x/thumb").status_code, 404)


if __name__ == "__main__":
    unittest.main()
