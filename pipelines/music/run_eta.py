"""
How long a Music run takes, for the queue and Status: the LLM writing the song (Lyrics), timed per LLM model, then its
songs, each timed per second of song it was asked for, learned per workflow from the songs made with it
(core/eta_keys.py Timings). Without an LLM, Lyrics takes nothing; with songs that differ (core/variety.py), it's a
reply for each song.
"""
import os
import time

from core import variety
from core.eta_keys import Timings, llm_keys
from core.staged_eta import StagedEta, option
from pipelines.music.songs import DEFAULT_SECONDS

STAGES = ["Lyrics", "Songs"]
# Until a workflow is timed: a guess at a second and a half of work per second of song. The first song of a run loads
# the model as well, and is timed with it: a run of one song is the usual case, and the time it really takes.
DEFAULT_SECONDS_PER_SECOND = 1.5
# Until an LLM is timed writing a song: one short reply (the local model's start is in what it learns).
DEFAULT_LYRICS_SECONDS = 45


class RunEta(StagedEta):
    def __init__(self, argv, path, env=None):
        self.timings = Timings(path, {"Lyrics": DEFAULT_LYRICS_SECONDS})
        workflow = (env or {}).get("COMFYUI_WORKFLOW") or ""
        self.render_keys = [f"music|{os.path.basename(workflow)}", "music"]
        self.llm = option(argv, "--llm")
        self.lyrics_keys = [*llm_keys("Lyrics", self.llm, option(argv, "--local-model")), "Lyrics"] if self.llm else []
        try:
            self.songs = int(option(argv, "--count", 1))
            self.seconds = float(option(argv, "--seconds", DEFAULT_SECONDS))
        except ValueError:
            self.songs, self.seconds = 1, float(DEFAULT_SECONDS)
        # How many songs the LLM writes: one for the run, or one each.
        vary = [name for name in (option(argv, "--vary") or "").split(",") if name]
        self.writes = self.songs if variety.songs_differ(self.songs, option(argv, "--variety", variety.MUSIC_DEFAULT), vary) else 1
        self.number = self.total = 0
        self.name = None
        self.started = self.stage_started = time.time()
        self.finished, self.changes = {}, []
        self.done = 0
        self.song_started = None
        self.original_total = self.plan()["total"]

    def _song_seconds(self):
        return self.timings.render(self.render_keys, DEFAULT_SECONDS_PER_SECOND) * self.seconds

    def _lyrics_seconds(self):
        return self.timings.step(self.lyrics_keys, DEFAULT_LYRICS_SECONDS) * self.writes if self.llm else 0

    def _stage_seconds(self, name):
        return self._lyrics_seconds() if name == "Lyrics" else self.songs * self._song_seconds()

    def plan(self):
        """What a run with these options should take, before it starts."""
        steps = [{"name": name, "seconds": round(self._stage_seconds(name))} for name in STAGES]
        return {"steps": steps, "total": sum(step["seconds"] for step in steps), "songs": self.songs,
                "song_render": round(self._song_seconds()), "timed": self.timings.timed(self.render_keys),
                "llm": self.llm}

    # The job's log lines (panel/jobs.py PATTERNS["music"]) call these.
    def stage(self, number, total, name):
        if self.number and number == self.number + 1:
            self._finish_stage(time.time())
        self.number, self.total, self.name = number, total, name
        self.stage_started = time.time()

    def _finish_stage(self, now):
        """The stage that ended, timed: Lyrics is learned for its LLM, when one wrote them."""
        seconds = now - self.stage_started
        self.finished[self.number] = seconds
        if self.name == "Lyrics" and self.llm:
            self.timings.learn_step(self.lyrics_keys, seconds / self.writes)  # Learned per song written
            self.timings.save()

    def song(self, number, total):
        """Song number of total has started: the one before it is timed and learned."""
        self._finish_song(time.time())
        self.songs = total
        self.done = number - 1
        self.song_started = time.time()

    def expected(self):
        """What the song that just started should take, in seconds."""
        return round(self._song_seconds())

    def line(self, text):
        pass

    def event(self, kind):
        pass

    def finish(self):
        self._finish_song(time.time())
        if self.number:
            self.finished[self.number] = time.time() - self.stage_started

    def _finish_song(self, now):
        if self.song_started is None:
            return
        self.timings.learn_render(self.render_keys, (now - self.song_started) / max(self.seconds, 1))
        self.timings.save()
        self.done += 1
        self.song_started = None

    def _current_left(self, now):
        if self.name == "Lyrics":
            return max(self._lyrics_seconds() - (now - self.stage_started), 0)
        this_one = max(self._song_seconds() - (now - self.song_started), 0) if self.song_started is not None else 0
        after = max(self.songs - self.done - (self.song_started is not None), 0) * self._song_seconds()
        return this_one + after

    def estimate(self):
        """Seconds per step and left overall, or None before the first step."""
        if not self.number:
            return None
        now = time.time()
        steps, left = self._steps(STAGES[:self.total], now, lambda name: name == "Lyrics" and not self.llm,
                                  self._stage_seconds)
        return self._summary(steps, left, now)
