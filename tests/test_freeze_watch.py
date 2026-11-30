"""
A ComfyUI frozen mid-render (its worker dead after a GPU driver reset, its web server still answering): seen, said
once in the run's log, and taken by the queue for a crash it restarts ComfyUI for and continues the run after.
"""
import os
import sys
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fakes  # noqa: F401  (keeps the real .env out of the tests)

from panel import app as _both_pipelines  # noqa: F401
from panel import comfyui  # noqa: E402
from panel import failures, freeze_watch
from panel import server as webapp
from panel.freeze_watch import FROZEN_AFTER, FreezeWatch


class FreezeWatchTest(unittest.TestCase):
    def run_for(self, seconds, working=True, gpu=1, heard_at=0.0, start=1000.0, watch=None):
        """Checks every 15 s from start for seconds; the times it said frozen."""
        watch = watch or FreezeWatch()
        said = []
        for now in range(int(start), int(start + seconds) + 1, 15):
            if watch.check(float(now), working, heard_at, gpu):
                said.append(now - start)
        return said

    def test_no_progress_and_an_idle_gpu_is_frozen_once(self):
        said = self.run_for(FROZEN_AFTER + 60)
        self.assertEqual(said, [FROZEN_AFTER], "said once, as soon as it has been long enough")

    def test_a_busy_gpu_is_working_however_quiet(self):
        """A long VAE decode or upscale sends nothing for minutes, but the GPU is at work."""
        self.assertEqual(self.run_for(FROZEN_AFTER * 3, gpu=97), [])

    def test_progress_on_the_websocket_is_working(self):
        """Sampling steps keep coming, while a light step leaves the GPU near idle between them."""
        watch, said = FreezeWatch(), []
        for now in range(1000, 1000 + FROZEN_AFTER * 3, 15):
            if watch.check(float(now), True, float(now - 5), 2):
                said.append(now)
        self.assertEqual(said, [])

    def test_the_wait_starts_when_comfyui_is_working(self):
        """Nothing heard for an hour before this render: it still gets its full time."""
        self.assertEqual(self.run_for(FROZEN_AFTER - 15, heard_at=-3600.0), [])

    def test_nothing_running_or_no_gpu_reading_is_never_judged(self):
        self.assertEqual(self.run_for(FROZEN_AFTER * 3, working=False), [])
        self.assertEqual(self.run_for(FROZEN_AFTER * 3, gpu=None), [], "can't tell idle from unknown")

    def test_a_gap_in_the_work_starts_the_wait_again(self):
        watch = FreezeWatch()
        self.assertEqual(self.run_for(FROZEN_AFTER - 60, watch=watch), [])
        self.assertFalse(watch.check(2000.0, False, 0.0, 1), "the run's picture finished")
        self.assertEqual(self.run_for(FROZEN_AFTER - 60, start=2015.0, watch=watch), [], "the next one has its own time")

    def test_the_watch_logs_the_line_and_never_dies_of_a_check(self):
        lines, checks = [], iter([RuntimeError("ComfyUI vanished"), True, True])

        def prompt_running():
            result = next(checks)
            if isinstance(result, Exception):
                raise result
            return result

        clock = iter([0.0, FROZEN_AFTER + 1.0])
        with mock.patch.object(freeze_watch.time, "sleep"), \
                mock.patch.object(freeze_watch.time, "time", side_effect=lambda: next(clock)):
            stops = iter([False, False, False, True])
            freeze_watch.watch(running=lambda: True, prompt_running=prompt_running, heard_at=lambda: 0.0,
                               gpu_util=lambda: 0, log=lines.append, stop=lambda: next(stops))
        self.assertEqual(lines, [freeze_watch.FROZE_LINE])


class FrozenRunTest(unittest.TestCase):
    def job(self, *texts):
        return types.SimpleNamespace(first_line=0, lines=[{"n": n, "text": text} for n, text in enumerate(texts, 1)])

    def test_a_frozen_run_is_stopped_restarted_and_continued(self):
        frozen = self.job("   🖼️ Image 20/25", freeze_watch.FROZE_LINE)
        self.assertEqual(failures.live_crash_reason(frozen), "ComfyUI froze", "the queue stops it as failed")
        self.assertEqual(failures.restart_reason(frozen, 1), "ComfyUI froze", "then restarts ComfyUI and tries once more")

    def test_frozen_again_says_what_to_look_at(self):
        plain, _ = failures.explain_failure(self.job("   🖼️ Image 20/25", freeze_watch.FROZE_LINE), 1)
        self.assertTrue(plain.startswith("ComfyUI froze mid-render"), plain)
        self.assertIn("nvlddmkm", plain)

    def test_only_the_watchs_own_words_count(self):
        self.assertIsNone(failures.live_crash_reason(self.job("Prompt: a frozen lake, ComfyUI froze the moment")))


class PromptRunningTest(unittest.TestCase):
    """What the watch asks ComfyUI: one of the pipelines' prompts running, answered at once."""

    def queue(self, running):
        reply = mock.Mock()
        reply.json.return_value = {"queue_running": running, "queue_pending": []}
        return mock.patch.object(webapp.requests, "get", return_value=reply)

    def test_ours_running(self):
        with self.queue([[158, "p1", {}, {"client_id": webapp.comfyui_client_id()}, []]]):
            self.assertTrue(comfyui.run_prompt_running())

    def test_someone_elses_or_none(self):
        with self.queue([[158, "p1", {}, {"client_id": "someone-in-comfyui"}, []]]):
            self.assertFalse(comfyui.run_prompt_running(), "a render started in ComfyUI itself isn't the run's")
        with self.queue([]):
            self.assertFalse(comfyui.run_prompt_running())

    def test_no_answer_is_not_judged(self):
        """Too busy to answer (loading a big model to the CPU holds its web server up): not frozen, busy."""
        with mock.patch.object(webapp.requests, "get", side_effect=webapp.requests.Timeout("busy")):
            self.assertFalse(comfyui.run_prompt_running())


if __name__ == "__main__":
    unittest.main()
