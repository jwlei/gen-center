import re
import time
from core import llm_tests, lora_tests, workflow_tests

from core.staged_eta import SMALL_DRIFT_SECONDS, StagedEta, option as _option  # noqa: F401, SMALL_DRIFT_SECONDS as it was reached here
from core.eta_keys import SEPARATOR, LocalModelTimer, Timings, llm_keys, options_in, render_keys
from pipelines.image.media import FROM_IMAGE, PIXELS_PER_MEGAPIXEL, parse_size
from pipelines.image.run_state import STAGES, RunState

# Used until a finished step has been timed. An image's time is learned per megapixel, under its model, workflow,
# options and size (core/eta_keys.py): they differ by minutes.
DEFAULT_PROMPTS_SECONDS = 45
# Writing prompts takes longer the more there are: every one is written out, each 80-250 words (a workflow's own
# enhancer even writes them one by one). Until it is timed, this per prompt.
DEFAULT_SECONDS_PER_PROMPT = 15
DEFAULT_IMAGE_SECONDS = 120
# Upscale under Resolution, per megapixel it ends at, until timed: the image is made, then upscaled in the same render.
# It is timed apart from making the image, per method and model, so a new end size or method starts from its nearest.
UPSCALE_RATES = {"UltraSharp": 4, "Ultimate SD": 25, "SeedVR2": 45}
UPSCALE_OPTIONS = "image_upscale"


class PromptWriting:
    """
    The prompts being written, followed in tokens from the run's log: what the planner expects of each (its plan line),
    the rounds done, and how fast the local model writes now. A fixed time can't follow a local model, whose speed
    swings with what ComfyUI holds of the GPU, nor a round cut off and written again.
    """
    PLAN = re.compile(r"📏 ~([\d,]+) tokens a prompt .*?: (\d+) in ")
    ROUND = re.compile(r"📏 ([\d,]+) tokens for (\d+) prompts")
    SPEED = re.compile(r"Local LLM: (\d+(?:\.\d+)?) tok/s \| (\d+) total tok")

    def __init__(self):
        self.each = self.count = None
        self.written = self.written_tokens = self.current = 0
        self.rate = None

    def line(self, text):
        """True when the line was one of its own."""
        text = text.strip()
        if m := self.PLAN.search(text):
            self.each, self.count = int(m.group(1).replace(",", "")), int(m.group(2))
        elif m := self.ROUND.search(text):
            self.written += int(m.group(2))
            self.written_tokens += int(m.group(1).replace(",", ""))
            self.current = 0
        elif m := self.SPEED.fullmatch(text):
            rate, self.current = float(m.group(1)), int(m.group(2))
            if rate > 0:  # Smoothed: one sample is a few seconds of it
                self.rate = rate if self.rate is None else 0.7 * self.rate + 0.3 * rate
        else:
            return False
        return True

    def left(self):
        """Seconds to write the rest, or None before the plan and the speed are known."""
        if not self.each or not self.count or not self.rate:
            return None
        each = self.written_tokens / self.written if self.written else self.each
        return max(0.0, (self.count - self.written) * each - self.current) / self.rate


def _upscale_in(options):
    """(method, megapixels it ends at) for Upscale under Resolution, or (None, 0)."""
    method = (options or {}).get(UPSCALE_OPTIONS)
    size = re.fullmatch(r"(\d+)x(\d+)", str((options or {}).get("image_upscale_size") or ""))
    if not method or method == "Off" or not size:
        return None, 0
    return method, int(size.group(1)) * int(size.group(2)) / 1e6


def _size_label(argv):
    """The size as chosen, for telling apart what's timed: exact, or as megapixels, or the image's own."""
    size = parse_size(_option(argv, "--size"))
    if size:
        return f"{size[0]}x{size[1]}"
    megapixels = _option(argv, "--megapixels", "1")
    return f"{megapixels} MP" if re.fullmatch(r"\d+(\.\d+)?", megapixels) else "as the image"


def _size_share(argv):
    """How much of one megapixel this is. Time follows the pixel count, near enough."""
    size = parse_size(_option(argv, "--size"))
    if size:
        return size[0] * size[1] / PIXELS_PER_MEGAPIXEL
    megapixels = _option(argv, "--megapixels", "1")
    return 1 if megapixels == FROM_IMAGE or not re.fullmatch(r"\d+(\.\d+)?", megapixels) else float(megapixels)


class RunEta(StagedEta):
    """As the Video side's: estimates what is left from how long each step took before, and learns as it goes."""

    def __init__(self, argv, env, path, state=None):
        """state: the run --resume names, when the caller has it loaded already (listing every run)."""
        self.timings = Timings(path, {"Prompts": DEFAULT_PROMPTS_SECONDS})
        self.plan_only = "--plan-only" in argv
        self.first_only = "--first-only" in argv
        # A painted change or an expansion writes its own prompt from what is painted: no LLM, as with your own.
        self.direct = "--direct" in argv or "--areas" in argv or "--expand" in argv
        self.llm = _option(argv, "--llm")
        self.options = options_in(argv)
        self.size = _size_label(argv)
        self.workflow = (env or {}).get("COMFYUI_WORKFLOW")
        tests = lora_tests.in_env(env or {}) or workflow_tests.in_env(env or {}) or llm_tests.in_env(env or {})
        try:
            self.images = int(_option(argv, "--count", 1))
            if tests:
                self.images = len(tests)
            # The prompts are written for the whole set, even when only the first is rendered now.
            self.prompts = self.images
            if "--first-only" in argv:
                self.images = min(self.images, 1)  # The rest wait to be asked for
        except ValueError:
            self.images = self.prompts = 1
        self.size_share = _size_share(argv)
        self.kept = 0
        self.prompts_kept = False

        state = state or RunState.load(_option(argv, "--resume"))
        if state and state.shots:
            redo = _option(argv, "--redo")
            self.workflow = state.workflow
            self.images = len(state.shots)
            self.size_share = state.width * state.height / PIXELS_PER_MEGAPIXEL
            self.size = f"{state.width}x{state.height}"
            self.options = {**(state.options or {}), **self.options}
            self.kept = len([shot for number, shot in enumerate(state.shots, 1) if shot.get("file") and str(number) != redo])
            self.prompts_kept = True

        if not self.direct and not self.llm:
            from pipelines.video.planner import default_llm
            self.llm = default_llm()
        self.local_model = None
        if self.llm == "local":
            try:
                from core import h3_refiner
                self.local_model = _option(argv, "--local-model") or h3_refiner.local_llm_model()
            except Exception:
                self.local_model = None
        self.local = LocalModelTimer(self.timings, self.local_model)
        self.writing = PromptWriting()
        self.argv = argv
        self.local_mark = 0.0
        # The image itself is timed without its upscale, so making it is shared with sets made without one.
        self.upscale, self.upscale_mp = _upscale_in(self.options)
        made_options = {key: value for key, value in self.options.items() if not key.startswith(UPSCALE_OPTIONS)}
        self.render_keys = render_keys(self.workflow, made_options, self.size, fallback="image")
        self.upscale_keys = ([SEPARATOR.join(("Upscale in generation", self.upscale, self.render_keys[-1])),
                              SEPARATOR.join(("Upscale in generation", self.upscale))] if self.upscale else [])
        self.number = self.total = 0
        self.name = None
        self.stage_started = None
        self.finished = {}
        self.image_started = None
        self.done_images = 0
        self.changes = []
        self.started = time.time()
        self.original_total = self.plan()["total"]

    def _prompt_keys(self):
        """Writing this many prompts, timed per LLM model, then per LLM: "Prompts | local:gemma-4-12b | 5 images"."""
        by_model = llm_keys("Prompts", self.llm, self.local_model)
        return [SEPARATOR.join((key, f"{self.prompts} images")) for key in by_model]

    def _per_prompt_keys(self):
        """One prompt's share of the writing, per LLM model, then per LLM, then at all: for a count not timed yet."""
        return [SEPARATOR.join((key, "per prompt")) for key in llm_keys("Prompts", self.llm, self.local_model)] + ["Prompts | per prompt"]

    def _written_seconds(self):
        """
        A local model's writing, from tokens: what the planner expects these prompts to take (planner.token_estimate,
        as this model's replies have measured) at the speed it has been writing at lately. None for another LLM, or
        with no speed known yet.
        """
        if self.llm != "local" or not self.local_model:
            return None
        from core import writer_tokens
        speed = writer_tokens.local_speed(self.local_model)
        if not speed:
            return None
        try:
            from pipelines.image import planner
            tokens = planner.token_estimate(self.prompts, self.argv.count("--image"), self._model(), "--compose" in self.argv,
                                            words=int(_option(self.argv, "--words", planner.WORDS)), llm_name="local",
                                            local_model=self.local_model)
        except Exception:  # noqa: BLE001 - the timed estimate stands in
            return None
        # A few seconds a round to read its instructions, and a round cut off for want of tokens now and then.
        return tokens["written"] / speed + 5 * tokens["rounds"]

    def _model(self):
        """The workflow's image model (Fibo 2.0's prompts are JSON captions, three times prose's tokens), or None."""
        try:
            import json
            from core.saved_workflows import image_model
            with open(self.workflow, encoding="utf-8") as f:
                return image_model(json.load(f))
        except Exception:  # noqa: BLE001
            return None

    def line(self, text):
        """Every line of the run's log (panel/server.py Job): the prompts' writing is followed in tokens."""
        self.writing.line(text)

    def _prompts_seconds(self):
        """In tokens for a local model (_written_seconds), else as timed for this many, else per prompt times how many."""
        written = self._written_seconds()
        if written is not None:
            return written
        exact = self.timings.timed_step(self._prompt_keys())
        if exact is not None:
            return exact
        per = self.timings.timed_step(self._per_prompt_keys())
        return (DEFAULT_SECONDS_PER_PROMPT if per is None else per) * max(1, self.prompts)

    def event(self, kind):
        """A line of the run's log (panel/server.py Job.EVENTS): the local model starting is timed on its own."""
        if self.local.event(kind, time.time()):
            self.timings.save()

    # --- What the run reports ---

    def image(self, number, total):
        self._finish_image(time.time())
        # A first-image-only run says how many the set has, but makes only the first now.
        self.images = 1 if self.first_only else total
        self.image_started = time.time()

    def expected(self):
        """What the image that just started should take, in seconds."""
        return round(self._image_seconds())

    def clip_retry(self, attempt, attempts, problem):
        """A render failed or was cut off: another starts now, unless that was the last try."""
        problem = problem[:80]
        if attempt < attempts:
            self.image_started = time.time()
            self.changes.append({"text": f"An image is rendering again ({problem})", "seconds": round(self._image_seconds())})
        else:
            self.image_started = None
            self.changes.append({"text": f"An image failed on all {attempts} tries ({problem})", "seconds": 0})

    def finish(self):
        if self.number and (self.number == self.total or (self.first_only and self.name == "Images")):
            self._finish_stage()

    def _finish_image(self, now):
        if self.image_started is not None:
            spent = now - self.image_started
            if self.upscale:
                # Its upscale, once making the image is timed: what's left over, per megapixel it ends at. Before
                # that, making the image: what's left once the upscale's own guess is taken out.
                if any(key in self.timings.renders for key in self.render_keys):
                    made = self.timings.render(self.render_keys, DEFAULT_IMAGE_SECONDS) * self.size_share
                    self.timings.learn_step(self.upscale_keys, max(0.0, spent - made) / max(self.upscale_mp, 0.1))
                else:
                    self.timings.learn_render(self.render_keys, max(1.0, spent - self._upscale_seconds()) / self.size_share)
            else:
                self.timings.learn_render(self.render_keys, spent / self.size_share)
            self.timings.save()
            self.done_images += 1
            self.image_started = None

    def _finish_stage(self):
        now = time.time()
        self.finished[self.number] = now - self.stage_started
        if self.name == "Images":
            self._finish_image(now)
        elif not self.direct:
            # The LLM's own time: without starting the local model, which is timed apart. Learned for this many
            # prompts, and per prompt, for when another number is asked for.
            seconds = max(0.0, now - self.stage_started - (self.local.spent - self.local_mark))
            self.timings.learn_step(self._prompt_keys(), seconds)
            self.timings.learn_step(self._per_prompt_keys(), seconds / max(1, self.prompts))
            self.timings.save()

    # --- Estimating ---

    def _upscale_seconds(self):
        if not self.upscale:
            return 0
        return self.timings.step(self.upscale_keys, UPSCALE_RATES.get(self.upscale, 25)) * self.upscale_mp

    def _image_seconds(self):
        return self.timings.render(self.render_keys, DEFAULT_IMAGE_SECONDS) * self.size_share + self._upscale_seconds()

    def _stage_seconds(self, name):
        if name == "Prompts":
            if self.direct or self.prompts_kept:
                return 0
            return self._prompts_seconds() + (self.local.start_seconds() if self.llm == "local" else 0)
        return self._image_seconds() * max(self.images - self.kept, 0)

    def plan(self):
        """What a run with these options should take, for the panel to show before it starts."""
        names = STAGES[:1] if self.plan_only else STAGES
        steps = [{"name": name, "seconds": round(self._stage_seconds(name))} for name in names]
        return {"steps": steps, "total": sum(step["seconds"] for step in steps), "images": self.images,
                "image_render": round(self._image_seconds()), "timed": self.timings.timed(self.render_keys)}

    def _current_left(self, now):
        if self.name == "Images":
            after = max(self.images - self.kept - self.done_images - (self.image_started is not None), 0) * self._image_seconds()
            this_one = max(self._image_seconds() - (now - self.image_started), 0) if self.image_started is not None else 0
            return this_one + after
        if self.name == "Prompts" and not self.direct and not self.prompts_kept:
            # While it writes: the rest at the speed it writes now, once its plan and speed are in the log.
            live = self.writing.left()
            if live is not None:
                return live
        return max(self._stage_seconds(self.name) - (now - self.stage_started), 0)

    def estimate(self):
        """Returns seconds per step and left overall, or None before the first step."""
        if not self.number:
            return None
        now = time.time()
        steps, left = self._steps(STAGES[:self.total], now, lambda name: name == "Prompts" and self.prompts_kept, self._stage_seconds)
        return self._summary(steps, left, now)
