"""Finished: what ended is kept over a restart, until Clear."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import fakes  # noqa: F401  Set isolated paths before importing the application.

from panel import server
from panel import comfyui  # noqa: E402
from panel import jobs  # noqa: E402


class FinishedTest(unittest.TestCase):
    def queue(self, folder):
        job = mock.Mock(closed=False, progress={}, returncode=0)
        return jobs.JobQueue(job, lambda item: None, path=os.path.join(folder, "queue_runs.json"))

    def test_finished_outlasts_a_restart_until_cleared(self):
        with tempfile.TemporaryDirectory() as folder:
            first = self.queue(folder)
            first._record({"label": "A film", "pipeline": "shorts", "id": 7}, "failed", "exit 1")
            saved = first.ledger_path
            self.assertTrue(os.path.exists(saved), "saved beside the queue")
            self.assertEqual(first.results_path, os.path.join(folder, "queue_runs_finished.json"),
                             "the legacy Finished path remains available to callers")

            again = self.queue(folder)
            self.assertEqual([(r["label"], r["outcome"], r["job_id"]) for r in again.results], [("A film", "failed", 7)])
            self.assertEqual(again.next_id, 8, "a new job never takes a kept result's number")

            again.clear_results()
            with open(saved, encoding="utf-8") as f:
                self.assertEqual(json.load(f)["results"], [])
            self.assertEqual(self.queue(folder).results, [], "cleared stays cleared")

    def test_only_the_last_twenty_are_kept(self):
        with tempfile.TemporaryDirectory() as folder:
            queue = self.queue(folder)
            for number in range(1, 26):
                queue._record({"label": f"job {number}", "pipeline": "shorts", "id": number}, "done")
            self.assertEqual([r["label"] for r in self.queue(folder).results], [f"job {n}" for n in range(6, 26)])

    def test_a_broken_file_starts_it_empty(self):
        with tempfile.TemporaryDirectory() as folder:
            original = os.path.join(folder, "queue_runs_finished.json")
            with open(original, "w", encoding="utf-8") as f:
                f.write("{not json")
            queue = self.queue(folder)
            self.assertTrue(queue.persistence_error)
            self.assertTrue(queue.held)
            self.assertFalse(queue._save_results(), "corruption is not silently replaced")
            with open(original, encoding="utf-8") as f:
                self.assertEqual(f.read(), "{not json")

    def test_legacy_queue_and_results_migrate_without_changing_originals(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "queue_runs.json")
            results_path = os.path.join(folder, "queue_runs_finished.json")
            item = {"id": 5, "label": "Waiting", "argv": ["python", "render.py"]}
            result = {"job_id": 4, "label": "Finished", "outcome": "done"}
            with open(path, "w", encoding="utf-8") as f:
                json.dump([item], f)
            with open(results_path, "w", encoding="utf-8") as f:
                json.dump([result], f)
            with open(path, "rb") as f:
                original_queue = f.read()
            with open(results_path, "rb") as f:
                original_results = f.read()

            queue = jobs.JobQueue(jobs.Job(), lambda queued: None, path=path)
            self.assertTrue(queue.held)
            self.assertEqual([queued["id"] for queued in queue.items], [5])
            self.assertEqual(queue.next_id, 6)
            self.assertTrue(queue._activate())
            with open(path, "rb") as f:
                self.assertEqual(f.read(), original_queue)
            with open(results_path, "rb") as f:
                self.assertEqual(f.read(), original_results)
            with open(queue.ledger_path, encoding="utf-8") as f:
                self.assertEqual(json.load(f)["version"], 1)

    def test_interrupted_current_is_requeued_on_hold(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "queue_runs.json")
            state_path = os.path.splitext(path)[0] + "_state.json"
            with open(state_path, "w", encoding="utf-8") as f:
                json.dump({"version": 1,
                           "items": [{"id": 2, "label": "Next", "argv": ["python", "next.py"]}],
                           "current": {"id": 1, "label": "Interrupted", "argv": ["python", "render.py"]},
                           "results": [], "next_id": 3, "held": False}, f)
            queue = self.queue(folder)
            self.assertIsNone(queue.current)
            self.assertTrue(queue.held)
            self.assertEqual([item["id"] for item in queue.items], [1, 2])
            self.assertTrue(queue.items[0]["interrupted"])
            self.assertTrue(queue._activate())
            restored = self.queue(folder)
            self.assertIsNone(restored.current)
            self.assertTrue(restored.held)
            self.assertEqual([item["id"] for item in restored.items], [1, 2])

    def test_restored_waiting_jobs_never_resume_automatically(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "queue_runs.json")
            state_path = os.path.splitext(path)[0] + "_state.json"
            with open(state_path, "w", encoding="utf-8") as f:
                json.dump({"version": 1,
                           "items": [{"id": 1, "label": "Waiting", "argv": ["python", "render.py"]}],
                           "current": None, "results": [], "next_id": 2, "held": False}, f)
            queue = self.queue(folder)
            self.assertTrue(queue.held)
            self.assertEqual(len(queue.items), 1)

    def test_old_pending_jobs_remain_until_user_starts_or_removes_them(self):
        with tempfile.TemporaryDirectory() as folder:
            queue = self.queue(folder)
            queue.items = [{"id": 1, "label": "Old", "argv": ["python", "render.py"],
                            "queued_at": 1}]
            queue.held = True
            self.assertTrue(queue._save())
            queue._advance()
            restored = self.queue(folder)
            self.assertEqual([item["label"] for item in restored.items], ["Old"])
            self.assertTrue(restored.held)
            self.assertEqual(restored.results, [])

    def test_generate_on_a_held_idle_queue_starts_as_soon_as_nothing_holds_it_up(self):
        busy = [True]  # ComfyUI still being cleared after the last run
        job = mock.Mock(closed=False, idle=True, running=False, batches=0)
        with tempfile.TemporaryDirectory() as folder:
            queue = jobs.JobQueue(job, lambda item: None, blocked=lambda: busy[0], path=os.path.join(folder, "queue_runs.json"))
            started = []
            with mock.patch.object(queue, "_ensure_watcher"), mock.patch.object(queue, "_activate", return_value=True), \
                    mock.patch.object(queue, "_start", side_effect=lambda item: started.append(item["label"])):
                queue.items, queue.held = [{"id": 90, "label": "Waiting", "argv": ["python", "render.py"]}], True
                self.assertTrue(queue.add({"label": "New", "argv": ["python", "render.py"]}), "held up for a moment: it waits first in line")
                queue._advance()
                self.assertEqual(started, [], "not while ComfyUI is being cleared")
                busy[0] = False
                queue._advance()
                self.assertEqual(started, ["New"], "then it starts, as Generate said it would")
                self.assertTrue(queue.held, "what was already waiting stays on hold")
                self.assertEqual([item["label"] for item in queue.items], ["Waiting"])
                self.assertFalse(queue.add({"label": "Next", "argv": ["python", "render.py"]}), "with nothing holding it up, it starts at once")
                self.assertEqual(started, ["New", "Next"])

    def test_queue_does_not_start_a_job_without_process_ownership(self):
        job = mock.Mock(closed=False)
        queue = jobs.JobQueue(job, lambda item: None)
        item = {"id": 1, "label": "GPU work", "argv": ["python", "render.py"]}
        with mock.patch.object(server.PANEL_OWNER, "acquire", return_value=False), \
                mock.patch.object(server.PANEL_OWNER, "error", "another panel owns the GPU"):
            queue._start(item)
        job.start.assert_not_called()
        self.assertIsNone(queue.current)
        self.assertIs(queue.items[0], item)
        self.assertTrue(queue.held)
        self.assertTrue(queue.persistence_error)

    def test_panel_owner_lock_blocks_second_process_and_releases_on_exit(self):
        self.assertEqual(server.PANEL_OWNER.path, os.path.join(fakes.DATA, "logs", "panel_owner.lock"),
                         "the fakes fixture redirects the shared lock path with AUTOGEN_DATA")
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "owner.lock")
            owner = server.PanelOwnerLock(path)
            self.assertIsNone(owner._file, "constructing the lock does not acquire it")

            probe_code = (
                "import sys; from panel.server import PanelOwnerLock; "
                "lock=PanelOwnerLock(sys.argv[1]); "
                "sys.exit(0 if lock.acquire() else 3)"
            )

            def probe():
                return subprocess.run(
                    [sys.executable, "-c", probe_code, path],
                    cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                    stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

            self.assertTrue(owner.acquire())
            try:
                blocked = probe()
                self.assertEqual(blocked.returncode, 3, blocked.stderr)
            finally:
                owner.release()
            acquired = probe()
            self.assertEqual(acquired.returncode, 0, acquired.stderr)
            acquired_after_exit = probe()
            self.assertEqual(acquired_after_exit.returncode, 0, acquired_after_exit.stderr)

    def test_what_is_deleted_from_output_leaves_finished(self):
        with tempfile.TemporaryDirectory() as folder:
            queue = self.queue(folder)
            queue.results = [{"label": "Film", "run_id": "run_1", "film": "Film.mp4"},
                             {"label": "Set", "run_id": "image_1", "film": None},
                             {"label": "Short", "run_id": None, "film": "short.mp4"},
                             {"label": "Other", "run_id": "run_2", "film": "Other.mp4"}]
            queue.forget(run_id="image_1")
            queue.forget(film="short.mp4")
            queue.forget(run_id="run_1", film="Film.mp4")
            self.assertEqual([r["label"] for r in queue.results], ["Other"])
            self.assertEqual([r["label"] for r in self.queue(folder).results], ["Other"], "and stays gone after a restart")

    def test_deleting_a_film_forgets_it_in_both_lists(self):
        client = server.app.test_client()
        with client.session_transaction() as session:
            session["authed"] = True
        with mock.patch.object(server, "safe_video_path", return_value=os.path.join("x", "Film.mp4")), \
                mock.patch.object(server, "run_of_film", return_value="run_1"), \
                mock.patch.dict(server.PIPELINES, {"video": mock.Mock(delete_video=mock.Mock(return_value={"ok": True}))}), \
                mock.patch.object(server.run_queue, "forget") as runs, mock.patch.object(server.upload_queue, "forget") as uploads:
            self.assertTrue(client.post("/delete/video/Film.mp4").get_json()["ok"])
        runs.assert_called_once_with(run_id="run_1", film="Film.mp4")
        uploads.assert_called_once_with(run_id="run_1", film="Film.mp4")

    def test_a_swipe_forgets_one_result_and_it_stays_gone(self):
        with tempfile.TemporaryDirectory() as folder:
            queue = self.queue(folder)
            for number in (1, 2, 3):
                queue._record({"label": f"job {number}", "pipeline": "shorts", "id": number}, "done")
            self.assertTrue(queue.forget_result(2))
            self.assertFalse(queue.forget_result(2), "already gone")
            self.assertEqual([r["label"] for r in self.queue(folder).results], ["job 1", "job 3"], "and after a restart")

    def test_forget_route_takes_the_lane(self):
        client = server.app.test_client()
        with client.session_transaction() as session:
            session["authed"] = True
        with mock.patch.object(server.upload_queue, "forget_result", return_value=True) as uploads:
            self.assertEqual(client.post("/queue/upload/finished/5/forget").get_json(), {"ok": True})
        uploads.assert_called_once_with(5)
        self.assertEqual(client.post("/queue/nope/finished/5/forget").status_code, 404)

    def test_clear_route_only_removes_the_results_the_page_saw(self):
        client = server.app.test_client()
        with client.session_transaction() as session:
            session["authed"] = True
        with tempfile.TemporaryDirectory() as folder:
            runs = self.queue(folder)
            runs.results = [{"label": "Shown", "job_id": 1}, {"label": "Hidden", "job_id": 2},
                            {"label": "Just finished", "job_id": 3}]
            with mock.patch.dict(server.QUEUES, {"run": runs, "upload": mock.Mock()}):
                reply = client.post("/queue/finished/clear", json={"run": [1], "upload": []})
                self.assertEqual(reply.get_json(), {"ok": True})
                server.QUEUES["upload"].clear_results.assert_called_once_with(set())
            self.assertEqual([r["job_id"] for r in self.queue(folder).results], [2, 3])
        for invalid in (None, {}, {"run": [], "upload": [True]}, {"run": "all", "upload": []}):
            self.assertEqual(client.post("/queue/finished/clear", json=invalid).status_code, 400)


if __name__ == "__main__":
    unittest.main()


class AimdoRetryTest(unittest.TestCase):
    """ComfyUI's aimdo memory compile error: restart ComfyUI and try once more, then Failed and restart again."""

    def test_fatal_log_stops_a_still_running_generation_before_retrying(self):
        for error in ("ComfyUI failed in SamplerCustomAdvanced: aimdo memory compile error",
                      "ComfyUI exited with code 1", "Command returned non-zero exit status 1."):
            with self.subTest(error=error), tempfile.TemporaryDirectory() as folder:
                job = mock.Mock(closed=False, running=True, idle=False, stopped=False, progress={}, returncode=1,
                                batches=0, first_line=8, lines=[{"n": 9, "text": error}])
                queue = jobs.JobQueue(job, lambda item: None, path=os.path.join(folder, "queue_runs.json"))
                queue.current = {"id": 3, "label": "Clip", "pipeline": "video", "argv": []}

                def stop(failed=False):
                    self.assertTrue(failed, "a fatal crash is not a user cancellation")
                    job.running = False
                    job.idle = True
                    return True

                job.stop.side_effect = stop
                with mock.patch.object(server, "run_queue", queue), \
                        mock.patch.object(comfyui, "restart_comfyui_in_background", return_value=True) as restart:
                    queue.held = True
                    queue._advance()
                    job.stop.assert_called_once_with(failed=True)
                    restart.assert_called_once()
                    self.assertTrue(queue.items[0]["aimdo_retried"])

    def test_old_fatal_lines_do_not_stop_the_next_generation(self):
        with tempfile.TemporaryDirectory() as folder:
            job = mock.Mock(closed=False, running=True, idle=False, first_line=9,
                            lines=[{"n": 9, "text": "aimdo memory compile error"}])
            queue = jobs.JobQueue(job, lambda item: None, path=os.path.join(folder, "queue_runs.json"))
            queue.current = {"id": 3}
            with mock.patch.object(server, "run_queue", queue):
                queue._advance()
            job.stop.assert_not_called()
        for text in ("exited with code 10", "exit 12", "Rendering clip 1"):
            self.assertIsNone(server.live_crash_reason(mock.Mock(first_line=0, lines=[{"n": 1, "text": text}])))

    def test_retried_once_after_a_restart_then_failed(self):
        with tempfile.TemporaryDirectory() as folder:
            job = mock.Mock(closed=False, progress={}, returncode=1, stopped=False, batches=0, first_line=0,
                            lines=[{"n": 1, "text": "❌ MiniMaxH3Sampler: aimdo memory compile error"}])
            queue = jobs.JobQueue(job, lambda item: None, path=os.path.join(folder, "queue_runs.json"))
            item = {"id": 3, "label": "A clip", "pipeline": "video", "argv": ["python", "-m", "pipelines.video.main"]}
            with mock.patch.object(server, "run_queue", queue), \
                    mock.patch.object(comfyui, "restart_comfyui_in_background", return_value=True) as restart:
                queue.current = item
                queue._finish_current()
                self.assertEqual(restart.call_count, 1, "restarted before the retry")
                self.assertEqual(queue.results, [], "not Failed yet")
                retry = queue.items[0]
                self.assertTrue(retry["aimdo_retried"])
                self.assertNotIn("later", retry, "goes again on its own")

                queue.items.remove(retry)
                queue.current = retry
                queue._finish_current()
                self.assertEqual(restart.call_count, 2, "restarted again after the second failure")
                self.assertEqual([r["outcome"] for r in queue.results], ["failed"])
                self.assertEqual(queue.items, [], "not retried a second time")
                self.assertNotIn("aimdo_retried", queue.results[0]["job"], "back in Pending, it gets its retry again")

    def test_exit_code_1_restarts_comfyui_and_retries_too(self):
        with tempfile.TemporaryDirectory() as folder:
            job = mock.Mock(closed=False, progress={}, returncode=1, stopped=False, batches=0, first_line=0,
                            lines=[{"n": 1, "text": "❌ CUDA error: out of memory"}])
            queue = jobs.JobQueue(job, lambda item: None, path=os.path.join(folder, "queue_runs.json"))
            with mock.patch.object(server, "run_queue", queue), \
                    mock.patch.object(comfyui, "restart_comfyui_in_background", return_value=True) as restart:
                queue.current = {"id": 4, "label": "B", "pipeline": "video", "argv": []}
                queue._finish_current()
                restart.assert_called_once()
                self.assertEqual(queue.results, [], "not Failed yet")
                self.assertTrue(queue.items[0]["aimdo_retried"])
                retry = queue.items.pop(0)
                queue.current = retry
                queue._finish_current()
                self.assertEqual(restart.call_count, 2)
                self.assertEqual([r["outcome"] for r in queue.results], ["failed"])

    def test_other_failures_are_not_retried(self):
        with tempfile.TemporaryDirectory() as folder:
            job = mock.Mock(closed=False, progress={}, returncode=2, stopped=False, batches=0, first_line=0,
                            lines=[{"n": 1, "text": "❌ CUDA error: out of memory"}])
            queue = jobs.JobQueue(job, lambda item: None, path=os.path.join(folder, "queue_runs.json"))
            with mock.patch.object(server, "run_queue", queue), \
                    mock.patch.object(comfyui, "restart_comfyui_in_background") as restart:
                queue.current = {"id": 4, "label": "B", "pipeline": "video", "argv": []}
                queue._finish_current()
                restart.assert_not_called()
                self.assertEqual([r["outcome"] for r in queue.results], ["failed"])

    def test_a_failed_generation_lets_the_next_one_go(self):
        with tempfile.TemporaryDirectory() as folder:
            job = mock.Mock(closed=False, progress={}, returncode=2, stopped=False, batches=0, first_line=0,
                            lines=[{"n": 1, "text": "❌ Something broke"}])
            queue = jobs.JobQueue(job, lambda item: None, path=os.path.join(folder, "queue_runs.json"))
            with mock.patch.object(server, "run_queue", queue):
                queue.items = [{"id": 5, "label": "Next", "pipeline": "image", "argv": ["python", "render.py"]}]
                queue.current = {"id": 4, "label": "B", "pipeline": "video", "argv": ["python", "render.py"]}
                queue._finish_current()
                self.assertFalse(queue.held, "the queue goes on")
                self.assertEqual([r["outcome"] for r in queue.results], ["failed"])
