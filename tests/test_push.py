"""
Notifications on a phone (panel/push.py): what the live one says and when it's sent, the queue's summary, what each
device chose.
"""
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fakes  # noqa: F401  (keeps the real .env out of the tests)

from panel import app as _both_pipelines  # noqa: F401
from panel import push
from panel import server as webapp

NOW = datetime(2026, 11, 21, 21, 42).timestamp()
SUBSCRIPTION = {"endpoint": "https://push.example/one", "keys": {"p256dh": "key", "auth": "secret"}}


def running(eta_left=360, elapsed=270, items=(), held=False, detail="Image 18 of 42: Krea2 · No LoRA"):
    return {"running": True, "pipeline": "image", "elapsed": elapsed,
            "progress": {"stage": [2, 2, "Images"], "detail": detail, "eta": {"total_left": eta_left} if eta_left is not None else None},
            "queue": {"current": {"id": 7, "label": "Knight Resting in Wildflower Meadow", "pipeline": "image"},
                      "items": list(items), "held": held}}


IDLE = {"running": False, "queue": {"current": None, "items": [], "held": False}}


class LiveMessageTest(unittest.TestCase):
    def test_it_says_what_is_made_how_far_and_when_the_queue_is_done(self):
        key, message = push.live_message(running(items=[{"id": 8, "label": "Next", "estimate": 1200}, {"id": 9, "estimate": 600}]), NOW)
        self.assertEqual(message["title"], "Image · Knight Resting in Wildflower Meadow")
        # 270 s made of 630: 43%; the queue ends after 360 s left and 1,800 waiting.
        self.assertEqual(message["body"].split("\n"), ["Image 18 of 42: Krea2 · No LoRA", "▰▰▰▰▱▱▱▱▱▱ 43% · 6 min left",
                                                      "Queue: 2 more · all done ~22:18"])
        self.assertEqual((message["tag"], message["silent"], message["sticky"]), ("live", True, True))
        self.assertEqual([a["action"] for a in message["actions"]], ["open", "hold"])
        self.assertEqual(key, (7, "Images", False, 2))

    def test_the_last_job_says_when_it_ends_and_a_paused_queue_says_so(self):
        _, last = push.live_message(running(), NOW)
        self.assertEqual(last["body"].split("\n")[-1], "Last in the queue · done ~21:48")
        self.assertEqual([a["action"] for a in last["actions"]], ["open"], "nothing to pause")
        _, paused = push.live_message(running(items=[{"id": 8}], held=True), NOW)
        self.assertEqual(paused["body"].split("\n")[-1], "Queue paused · 1 waiting")
        self.assertEqual(paused["actions"][-1]["action"], "resume")


    def test_nothing_to_say_when_nothing_runs_or_waits(self):
        self.assertIsNone(push.live_message(IDLE, NOW))
        _, waiting = push.live_message({"running": False, "queue": {"current": None, "items": [{"id": 3, "label": "Next"}], "held": True}}, NOW)
        self.assertEqual((waiting["title"], waiting["body"]), ("Queue paused", "1 waiting · Resume to go on"))

    def test_durations_and_the_bar_read_as_estimates(self):
        self.assertEqual([push.duration(s) for s in (20, 360, 3600, 4800)], ["under a minute", "6 min", "1 h", "1 h 20 min"])
        self.assertEqual((push.bar(0), push.bar(1), push.bar(0.43)), ("▱" * 10, "▰" * 10, "▰▰▰▰▱▱▱▱▱▱"))


class LiveFeedTest(unittest.TestCase):
    def test_sent_at_once_on_a_change_and_at_most_every_minute_as_numbers_move(self):
        feed = push.LiveFeed(every=60)
        self.assertEqual(feed.step(running(eta_left=360), NOW)[0], "live", "the first look")
        self.assertIsNone(feed.step(running(eta_left=330), NOW + 30), "only its numbers moved (45%), 30 s on")
        self.assertEqual(feed.step(running(eta_left=290), NOW + 70)[0], "live", "a minute on, and it moved")
        self.assertEqual(feed.step(running(eta_left=289, items=[{"id": 8}]), NOW + 75)[0], "live", "the queue changed: at once")

    def test_the_queue_ending_says_how_many_and_how_long(self):
        feed = push.LiveFeed()
        feed.step(running(), NOW)
        feed.ended("done"), feed.ended("done"), feed.ended("failed")
        said, message = feed.step(IDLE, NOW + 38 * 60)
        self.assertEqual((said, message["title"], message["body"]), ("done", "Queue done", "2 finished, 1 failed in 38 min"))
        self.assertIsNone(feed.step(IDLE, NOW + 39 * 60), "said once")
        feed.ended("done")
        self.assertEqual(feed.finished, 0, "a job outside a busy queue isn't counted")


class DeviceTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.mkdtemp()
        patcher = mock.patch.object(push, "PATH", os.path.join(folder, "push.json"))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_device_keeps_its_own_choices(self):
        entry = push.save_device(SUBSCRIPTION, name="Android phone, Chrome")
        self.assertEqual(entry["kinds"], {kind: on for kind, _n, _s, on in push.KINDS}, "a new one: the usual")
        push.save_device(SUBSCRIPTION, {"live": False, "done": True})
        self.assertEqual(push.device(SUBSCRIPTION["endpoint"])["kinds"]["live"], False)
        self.assertEqual(push.device(SUBSCRIPTION["endpoint"])["name"], "Android phone, Chrome", "kept when not given")
        self.assertEqual([d["endpoint"] for d in push.wanting("done")], [SUBSCRIPTION["endpoint"]])
        self.assertEqual(push.wanting("live"), [])
        # Renewed by the browser: the new address keeps the old one's choices, and the old one goes.
        renewed = {**SUBSCRIPTION, "endpoint": "https://push.example/two"}
        push.save_device(renewed, replaces=SUBSCRIPTION["endpoint"])
        self.assertEqual([d["endpoint"] for d in push.devices()], [renewed["endpoint"]])
        self.assertFalse(push.device(renewed["endpoint"])["kinds"]["live"])
        self.assertTrue(push.remove_device(renewed["endpoint"]))
        self.assertEqual(push.devices(), [])
        with self.assertRaisesRegex(ValueError, "push subscription"):
            push.save_device({"endpoint": "http://not-secure", "keys": {}})

    def test_a_picture_goes_only_where_pictures_are_wanted(self):
        push.save_device(SUBSCRIPTION, pictures=False)
        sent = []
        with mock.patch.object(push, "available", return_value=True), mock.patch.object(push._outbox, "put", side_effect=sent.append):
            push.notify("done", {"title": "Finished: x", "image": "/image-runs/r/thumbnails/3"})
        self.assertNotIn("image", sent[0][1])

    def test_a_job_ending_is_told(self):
        push.save_device(SUBSCRIPTION)
        sent = []
        ran = mock.Mock(progress={"run_id": "image_1"}, started_at=datetime(2026, 11, 21, 21, 0), finished_at=datetime(2026, 11, 21, 21, 38))
        with (mock.patch.object(push, "available", return_value=True), mock.patch.object(push._outbox, "put", side_effect=sent.append),
                mock.patch.object(webapp, "job", ran),
                mock.patch.object(push, "_picture", side_effect=lambda item, run_id: f"/image-runs/{run_id}/thumbnails/2")):
            push.ended({"id": 4, "label": "Desert Caravan", "pipeline": "image"}, "done", ran_on=ran)
            push.ended({"id": 6, "label": "Neon Alley", "pipeline": "shorts"}, "failed", "ComfyUI ran out of memory", ran_on=ran)
        done, failed = (message for _endpoint, message, _ttl, _urgency in sent)
        self.assertEqual((done["title"], done["body"], done["image"], done["url"]),
                         ("Finished: Desert Caravan", "Image · took 38 min", "/image-runs/image_1/thumbnails/2", "/image"))
        self.assertEqual((failed["title"], failed["body"]), ("Failed: Neon Alley", "Shorts · ComfyUI ran out of memory"))



class RouteTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.mkdtemp()
        patcher = mock.patch.object(push, "PATH", os.path.join(folder, "push.json"))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = webapp.app.test_client()

    def test_a_device_turns_on_reads_its_choices_and_turns_off(self):
        info = self.client.get("/api/push").get_json()
        self.assertTrue(info["available"])
        self.assertEqual(len(info["key"]), 87, "a P-256 public point, base64url")
        self.assertEqual([kind["id"] for kind in info["kinds"]], list(push.KIND_IDS))
        saved = self.client.post("/api/push/device", json={"subscription": SUBSCRIPTION, "kinds": {"live": True}, "pictures": False}).get_json()
        self.assertEqual((saved["ok"], saved["device"]["pictures"]), (True, False))
        self.assertEqual(self.client.post("/api/push/device", json={"endpoint": SUBSCRIPTION["endpoint"]}).get_json()["device"]["kinds"]["live"], True)
        with mock.patch.object(push, "send") as send:
            self.assertTrue(self.client.post("/api/push/test", json={"endpoint": SUBSCRIPTION["endpoint"]}).get_json()["ok"])
        self.assertEqual(send.call_args.args[1]["title"], "Notifications are on")
        self.assertTrue(self.client.post("/api/push/device/remove", json={"endpoint": SUBSCRIPTION["endpoint"]}).get_json()["ok"])
        self.assertEqual(self.client.post("/api/push/test", json={"endpoint": SUBSCRIPTION["endpoint"]}).status_code, 404)
        self.assertEqual(self.client.post("/api/push/device", json={"subscription": {"endpoint": "x"}}).status_code, 400)


if __name__ == "__main__":
    unittest.main()
