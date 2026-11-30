"""
What an LLM's written prompts really take, measured: every round of a set's prompts (pipelines/image/planner.py) is
logged to logs/prompt_tokens.jsonl with the words asked for, the words it wrote and the tokens its reply took. From the
latest of those, per LLM (each local model on its own), come the two numbers the estimate needs:

  tokens_per_word  the reply's tokens over the words it wrote: the title and JSON of each version counted in
  words_ratio      the words it wrote over the words asked for: most write past the number they're given

so a version's tokens are words asked x words_ratio x tokens_per_word. With none logged yet, the planner's own
guess stands (1.35 tokens a word, the top of the range asked for, 20 tokens of title and JSON).
"""
import json
import os
import threading
import time

from core.paths import LOGS_DIR

LOG_PATH = os.path.join(LOGS_DIR, "prompt_tokens.jsonl")
# The latest rounds an LLM's numbers come from: enough to even out one set's quirks, few enough to follow a change of
# model or of how it's asked.
RECENT = 30
_lock = threading.Lock()


def key(llm, local_model=None):
    """Whose numbers: "gemini", or "local:<model id>", as each local model writes its own way."""
    return f"local:{local_model}" if llm == "local" and local_model else llm or "unknown"


def words_in(text):
    return len(str(text or "").split())


# What was written, as its own numbers: a new picture's prompt (prose at the slider's length), an edit's instruction
# (a short paragraph whatever the slider says) and Fibo 2.0's JSON captions (about three times prose's tokens a word)
# don't run alike.
PROSE, EDIT, FIBO = "prose", "edit", "fibo"


def record(llm, local_model, words_asked, prompts, completion_tokens, input_tokens=None, budget=None, kind=PROSE, path=None):
    """
    One round, logged: what was asked (words a prompt, how many), what came back (words each, tokens in all) and the
    reply budget it was sized to. Returns the entry, or None when the reply's tokens aren't known.
    """
    if not prompts or not isinstance(completion_tokens, int) or completion_tokens <= 0:
        return None
    written = sum(words_in(prompt) for prompt in prompts)
    if not written:
        return None
    entry = {"t": int(time.time()), "llm": key(llm, local_model), "kind": kind, "words_asked": words_asked, "versions": len(prompts),
             "words_written": round(written / len(prompts), 1), "words_ratio": round(written / len(prompts) / words_asked, 3) if words_asked else None,
             "completion_tokens": completion_tokens, "tokens_per_word": round(completion_tokens / written, 3),
             **({"input_tokens": input_tokens} if isinstance(input_tokens, int) else {}),
             **({"budget": budget} if budget else {})}
    try:
        os.makedirs(os.path.dirname(path or LOG_PATH), exist_ok=True)
        with _lock, open(path or LOG_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")
    except OSError:
        pass  # A log it can't write costs the estimate a sample, not the set
    return entry


def _entries(path=None):
    try:
        with open(path or LOG_PATH, encoding="utf-8") as f:
            lines = f.readlines()[-2000:]
    except OSError:
        return []
    found = []
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and isinstance(entry.get("tokens_per_word"), (int, float)):
            found.append(entry)
    return found


def calibration(llm_key=None, kind=PROSE, path=None):
    """
    {"tokens_per_word", "words_ratio", "samples"} from an LLM's latest RECENT rounds of that kind, weighted by the
    words each wrote; with llm_key None, every LLM's together. None with nothing logged.
    """
    entries = [entry for entry in _entries(path) if (llm_key is None or entry.get("llm") == llm_key)
               and entry.get("kind", PROSE) == kind][-RECENT:]
    if not entries:
        return None
    words = [entry["words_written"] * entry["versions"] for entry in entries]
    total = sum(words) or 1
    per_word = sum(entry["completion_tokens"] for entry in entries) / total
    ratios = [(entry["words_ratio"], weight) for entry, weight in zip(entries, words) if isinstance(entry.get("words_ratio"), (int, float))]
    ratio = sum(r * w for r, w in ratios) / (sum(w for _, w in ratios) or 1) if ratios else None
    return {"tokens_per_word": round(per_word, 3), "words_ratio": round(ratio, 3) if ratio else None, "samples": len(entries)}


def all_calibrations(path=None):
    """Each LLM's numbers, for the forms' token hints: {key: calibration}, "all" for every LLM's together."""
    keys = list(dict.fromkeys(entry.get("llm") for entry in _entries(path)))
    found = {k: calibration(k, path=path) for k in keys if k}
    together = calibration(None, path=path)
    return {**{k: v for k, v in found.items() if v}, **({"all": together} if together else {})}


# How fast a local model writes, from its replies (core/h3_refiner.py logs each one's timings): the speed swings with
# what ComfyUI holds of the GPU (one model ran at 9.6 tokens a second for hours, then 36), so its latest few count.
SPEED_LOG = os.path.join(LOGS_DIR, "local_llm_tokens.jsonl")
SPEED_RECENT = 5
# Replies this long are writing: a short one is mostly its prompt being read, and says little of the speed.
SPEED_LEAST_TOKENS = 500
_speed_cache = {}


def local_speed(model_id, path=None):
    """A local model's tokens a second over its latest long replies (the middle one of SPEED_RECENT), or None."""
    path = path or SPEED_LOG
    try:
        stat = os.stat(path)
    except OSError:
        return None
    cached = _speed_cache.get((path, model_id))
    if cached and cached[0] == (stat.st_mtime_ns, stat.st_size):
        return cached[1]
    speeds = []
    try:
        with open(path, "rb") as f:
            f.seek(max(0, stat.st_size - 400_000))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        usage, timings = entry.get("usage") or {}, entry.get("timings") or {}
        if (entry.get("event") == "completion" and entry.get("model") == model_id
                and (usage.get("completion_tokens") or 0) >= SPEED_LEAST_TOKENS and timings.get("predicted_per_second")):
            speeds.append(timings["predicted_per_second"])
            if len(speeds) == SPEED_RECENT:
                break
    speed = sorted(speeds)[len(speeds) // 2] if speeds else None
    _speed_cache[(path, model_id)] = ((stat.st_mtime_ns, stat.st_size), speed)
    return speed
