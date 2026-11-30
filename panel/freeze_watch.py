"""
A ComfyUI that froze mid-render: it says one of the run's prompts is running, but sends no progress and the GPU
does nothing. A GPU driver reset does this (Windows logs nvlddmkm errors): ComfyUI's worker dies on the CUDA error
while its web server goes on answering, so the run would wait out its whole render timeout (2 hours) for a picture
that never comes.

Frozen is both at once, for FROZEN_AFTER: no word on ComfyUI's websocket (each sampling step sends one) and the GPU
idle. A slow step that is working keeps the GPU busy (sampling, a VAE decode, an upscale); a long CPU step that holds
ComfyUI's web server up (loading a big model to the CPU) doesn't answer /queue, so it isn't judged at all. Then the
run's log gets FROZE_LINE, which failures.live_crash_reason knows: the queue stops the run as failed, restarts
ComfyUI and continues it once (server.RunQueue._retry_after_restart), as for any ComfyUI crash.
"""
import logging
import threading
import time

FROZEN_AFTER = 300
# Below this, the GPU counts as idle (%): a desktop and a browser keep it at a few percent.
GPU_BUSY = 10
CHECK_EVERY = 15
FROZE_LINE = (f"❌ ComfyUI froze: it has had this run's work running for {FROZEN_AFTER // 60} minutes with no progress "
              "and the GPU idle (often the GPU driver resetting).")


class FreezeWatch:
    """The judgement alone, from what is seen at each check: kept apart from ComfyUI and the GPU, to be tested."""

    def __init__(self, after=FROZEN_AFTER):
        self.after = after
        # The last sign of life seen while ComfyUI said it was working: the GPU busy, or the start of the wait.
        self.alive_at = None

    def check(self, now, working, heard_at, gpu_util):
        """
        True once, when it has frozen. working: ComfyUI answered and has one of the run's prompts running.
        heard_at: the last message on its websocket. gpu_util: % busy, None when it can't be read (then never judged).
        """
        if not working or gpu_util is None:
            self.alive_at = None
            return False
        if self.alive_at is None or gpu_util >= GPU_BUSY:
            self.alive_at = now
        if now - max(self.alive_at, heard_at or 0) < self.after:
            return False
        self.alive_at = now  # Said once: the queue stops the run, and a new wait starts from here
        return True


def watch(running, prompt_running, heard_at, gpu_util, log, stop=lambda: False, every=CHECK_EVERY):
    """
    Checks every `every` seconds until stop(): running() whether a run is going (and ComfyUI isn't restarting),
    prompt_running() whether ComfyUI answers with one of its prompts running, heard_at() and gpu_util() as for
    FreezeWatch.check, log(line) into the run's log.
    """
    freeze = FreezeWatch()
    while not stop():
        time.sleep(every)
        try:
            working = running() and prompt_running()
            if freeze.check(time.time(), working, heard_at(), gpu_util() if working else None):
                log(FROZE_LINE)
        except Exception:  # noqa: BLE001 - the watch must never stop, nor stop a run by mistake
            logging.getLogger(__name__).exception("The ComfyUI freeze watch failed a check")


def start(**kwargs):
    threading.Thread(target=watch, kwargs=kwargs, name="freeze-watch", daemon=True).start()
