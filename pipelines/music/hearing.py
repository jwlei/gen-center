"""
What a source's part sounds like and the words sung in it, for the LLM writing the song made from it
(pipelines/music/writer.py): what an idea such as "translate it to Norwegian" means, and the style that keeps the
recording's sound. Without them, a 12B model given only that idea made up a song of its own, in a sound of its own.

Who hears it follows the LLM chosen to write, so a recording goes to Google only when Gemini writes:
- Gemini hears the whole part in one call, its words and its sound.
- With the local model, Whisper (faster-whisper's large-v3-turbo, on the CPU) hears the words, and Gemma 4 the sound,
  from 30 seconds in the part's middle: given the whole song it said nothing, and its words were rougher than
  Whisper's. A fine-tune may have lost its hearing (one replied with a made-up tool call): its reply is then dropped.

Kept beside the sources by the part's contents, so a run on the same part hears it once.
"""
import hashlib
import json
import os
import subprocess

from pydantic import BaseModel, ValidationError

from pipelines.music import songs
from pipelines.music.source import SOURCES_DIR
from pipelines.video import planner as llm

MODEL = "large-v3-turbo"
TRANSCRIBE = {"vad_filter": False, "condition_on_previous_text": False, "beam_size": 5}
# What Gemma 4 hears at once: its audio encoder's window.
SOUND_SECONDS = 30
# Whisper's own rate, and what the LLMs are sent: a 6-minute part is 11 MB, under Gemini's 20 MB for a request.
SAMPLE_RATE = 16000
# How long each Gemini model may take to listen, in one pass through them, before Whisper hears the words instead. A
# busy night, two models took the planners' 6 minutes each to time out, and the run waited 14 minutes for its song.
LISTEN_TIMEOUT = 90
# A style line of tags; a reply longer than this is prose, not one.
SOUND_CHARACTERS = 300

SOUND = ("sound: how it sounds, as one line of comma-separated music style tags: genre, the singer's voice (gender and "
         "timbre), tempo in BPM, key, the main instruments, the mood, its era or production.")
LYRICS = ("lyrics: every line sung in it, word for word as sung, one per line, in order, repeats written out "
          "(empty for none).")


class Listened(BaseModel):
    sound: str
    lyrics: str = ""


def _schema(*fields):
    return {"type": "object", "properties": {field: {"type": "string"} for field in fields},
            "required": list(fields), "additionalProperties": False}


def _key(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()[:16]


def _kept(path, kind):
    return os.path.join(SOURCES_DIR, f"{_key(path)}.{kind}")


def _keep(path, kind, text):
    os.makedirs(SOURCES_DIR, exist_ok=True)
    with open(_kept(path, kind), "w", encoding="utf-8") as f:
        f.write(text)


def wav_of(path, start=0.0, seconds=None):
    """The recording at path as 16 kHz mono WAV bytes, from start for seconds (to its end without). Raises RuntimeError."""
    cut = ["-ss", f"{start:g}"] + (["-t", f"{seconds:g}"] if seconds else [])
    try:
        return subprocess.run(["ffmpeg", "-v", "error", *cut, "-i", path, "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "wav", "-"],
                              capture_output=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError) as e:
        raise RuntimeError(f"Couldn't read the source's part: {e}")


def heard(path):
    """The words sung in the recording at path, heard by Whisper, a line per phrase ('' for none). Raises RuntimeError."""
    kept = _kept(path, "words.txt")
    if os.path.exists(kept):
        with open(kept, encoding="utf-8") as f:
            return f.read()
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        raise RuntimeError("faster-whisper isn't installed (pip install -r requirements.txt): the LLM doesn't hear the source's words.")
    try:
        # The CPU: on the GPU it would need CUDA's own libraries, and ComfyUI has the card. No voice filter: it takes
        # singing over music for no speech, and of a whole sung song kept two words. Each phrase heard on its own, so
        # one misheard line isn't repeated down the rest.
        segments, _ = WhisperModel(MODEL, device="cpu", compute_type="int8").transcribe(path, **TRANSCRIBE)
        words = "\n".join(segment.text.strip() for segment in segments if segment.text.strip())
    except Exception as e:  # Its model download or decoding: any failure means no words, not a stopped run
        raise RuntimeError(f"Couldn't hear the source's words: {e}")
    _keep(path, "words.txt", words)
    return words


def usable_sound(text):
    """The sound as a style line, or '' for a reply that isn't one: markup, prose or a list too long to be tags."""
    line = " ".join((text or "").replace("**", "").split())
    if not line or "," not in line or any(mark in line for mark in "<>{}|") or len(line) > SOUND_CHARACTERS:
        return ""
    return line


def _gemini(path):
    kept = _kept(path, "gemini.json")
    if os.path.exists(kept):
        with open(kept, encoding="utf-8") as f:
            return Listened.model_validate_json(f.read())
    reply = llm._ask("gemini", f"Listen to this recording. Reply in JSON with:\n- {SOUND}\n- {LYRICS}", Listened,
                     _schema("sound", "lyrics"), audio_wav=wav_of(path), timeout=LISTEN_TIMEOUT, retries=1)
    try:
        listened = Listened.model_validate_json(reply)
    except ValidationError as e:
        raise RuntimeError(f"Gemini's hearing came back unreadable ({e.error_count()} errors)")
    _keep(path, "gemini.json", listened.model_dump_json())
    return listened


def _local_sound(path, refiner):
    middle = max(0.0, (songs.length_of(path) - SOUND_SECONDS) / 2)
    reply = llm._ask("local", f"Listen to this recording. Reply in JSON with:\n- {SOUND}", Listened, _schema("sound"),
                     refiner=refiner, audio_wav=wav_of(path, middle, SOUND_SECONDS))
    try:
        return Listened.model_validate_json(reply).sound
    except ValidationError:
        return ""


def listened(path, llm_name, refiner=None, words=True):
    """
    {"words", "sound", "notes"}: the part at path as llm_name ("gemini" or "local", with its running refiner) hears it.
    words: whether its words are wanted (not for lyrics you typed). notes: what couldn't be heard, and why. Never raises:
    a song is still written without them.
    """
    found, notes = {"words": "", "sound": ""}, []
    if llm_name == "gemini":
        try:
            heard_by_gemini = _gemini(path)
            found = {"words": heard_by_gemini.lyrics.strip() if words else "", "sound": usable_sound(heard_by_gemini.sound)}
        except RuntimeError as e:
            notes.append(f"Gemini didn't hear it ({e}): Whisper hears its words instead.")
    else:
        try:
            found["sound"] = usable_sound(_local_sound(path, refiner)) if refiner else ""
            if not found["sound"]:
                notes.append("The local model heard no sound in it: Gemma 4's own builds hear, a fine-tune may not.")
        except RuntimeError as e:
            notes.append(f"The local model didn't hear its sound: {e}")
    if words and not found["words"]:
        try:
            found["words"] = heard(path)
        except RuntimeError as e:
            notes.append(str(e))
    return {**found, "notes": notes}
