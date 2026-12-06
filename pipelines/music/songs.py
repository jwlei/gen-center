"""
A Music run as it is kept: a folder in output/music with its songs and run.json, which says what they were made from
(style, lyrics, length, workflow and its options) and each song's file and seed. The pipeline writes it as each song is
made; the panel lists, plays and deletes from it.
"""
import json
import os
import re
import shutil
import subprocess
import time
from datetime import datetime

import mutagen

from pipelines.music.paths import OUTPUT_DIR

RUN_FILE = "run.json"
RUN_ID = re.compile(r"music_\d{8}_\d{6}(?:_\d+)?")
AUDIO_EXTENSIONS = (".flac", ".mp3", ".opus", ".ogg", ".wav", ".m4a")
# What the form allows: YuE2 takes up to 900 s, but past 6 minutes a song mostly repeats itself.
FEWEST_SECONDS, MOST_SECONDS, DEFAULT_SECONDS = 10, 360, 120
MOST_SONGS = 10
MOST_STYLE_CHARACTERS, MOST_LYRICS_CHARACTERS = 1000, 6000
# A song as long as it was allowed to be ran into its length and was cut off there, mid-music: its last seconds fade
# out, so it ends all the same. Within half a second of the length counts.
FADE_SECONDS, CUT_OFF_WITHIN = 4.0, 0.5


def new_run_id(now=None):
    """music_YYYYMMDD_HHMMSS, with _2, _3... where two start in the same second."""
    stamp = f"music_{(now or datetime.now()).strftime('%Y%m%d_%H%M%S')}"
    run_id, number = stamp, 1
    while os.path.exists(os.path.join(OUTPUT_DIR, run_id)):
        number += 1
        run_id = f"{stamp}_{number}"
    return run_id


def title_of(style, lyrics):
    """A song's title when none is given: its first sung line, else the start of its style."""
    for line in (lyrics or "").splitlines():
        line = line.strip()
        if line and not (line.startswith("[") and line.endswith("]")):
            return line[:60]
    words = (style or "").split()
    return " ".join(words[:6])[:60] or "Untitled"


def folder_of(run_id):
    if not RUN_ID.fullmatch(run_id or ""):
        raise ValueError(f"{run_id!r} is not a Music run.")
    return os.path.join(OUTPUT_DIR, run_id)


def load(run_id):
    """The run's record, or None if it's gone or unreadable."""
    try:
        with open(os.path.join(folder_of(run_id), RUN_FILE), encoding="utf-8") as f:
            run = json.load(f)
    except (OSError, ValueError):
        return None
    return run if isinstance(run, dict) and isinstance(run.get("songs"), list) else None


def save(run):
    """Writes the record whole, through a temporary file: a run stopped mid-write keeps the one before."""
    folder = folder_of(run["id"])
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, RUN_FILE)
    with open(path + ".part", "w", encoding="utf-8") as f:
        json.dump(run, f, ensure_ascii=False, indent=1)
    os.replace(path + ".part", path)


def length_of(path):
    """A song's length in seconds, or None if it can't be read."""
    try:
        audio = mutagen.File(path)
        # Not "if audio": a file with no tags is an empty, falsy tag list, its length known all the same.
        return round(audio.info.length, 1) if audio is not None and audio.info else None
    except (OSError, mutagen.MutagenError, AttributeError):
        return None


def cut_off(length, seconds):
    """Whether a song this long was stopped by its length (seconds) rather than ending on its own."""
    return bool(length) and bool(seconds) and length >= seconds - CUT_OFF_WITHIN


def faded_out(path, length, fade=FADE_SECONDS):
    """The song's last seconds faded to silence, in place. Raises RuntimeError."""
    fade = min(fade, length / 2)
    stem, extension = os.path.splitext(path)
    temporary = f"{stem}.fading{extension}"
    try:
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", path, "-af", f"afade=t=out:st={length - fade:.3f}:d={fade:.3f}",
                        temporary], check=True, capture_output=True, timeout=300)
    except (OSError, subprocess.SubprocessError) as e:
        if os.path.exists(temporary):
            os.remove(temporary)
        raise RuntimeError(f"Couldn't fade the song's end: {e}")
    os.replace(temporary, path)
    return path


def list_runs():
    """Every run that has a song, newest first."""
    if not os.path.isdir(OUTPUT_DIR):
        return []
    runs = [run for run in (load(name) for name in os.listdir(OUTPUT_DIR) if RUN_ID.fullmatch(name)) if run and run["songs"]]
    return sorted(runs, key=lambda run: run.get("created", 0), reverse=True)


def song_path(run, position):
    """The file of the run's song at this place (1 is the first), or None."""
    if not 1 <= position <= len(run["songs"]):
        return None
    name = os.path.basename(run["songs"][position - 1]["file"])
    path = os.path.join(folder_of(run["id"]), name)
    return path if os.path.exists(path) else None


def delete_song(run_id, position):
    """Deletes one song; the run goes with its last. Returns False if there was no such song."""
    run = load(run_id)
    path = run and song_path(run, position)
    if not path:
        return False
    os.remove(path)
    del run["songs"][position - 1]
    if run["songs"]:
        save(run)
    else:
        shutil.rmtree(folder_of(run_id), ignore_errors=True)
    return True


def added_song(run, file, seed, started, words=None):
    """
    The run with this song added to it, as its file name in the run's folder, timed. words: its own title, style and
    lyrics, where the run's songs were each written on their own (core/variety.py songs_differ).
    """
    path = os.path.join(folder_of(run["id"]), file)
    run["songs"].append({"file": file, "seed": seed, "made": time.time(), "took": round(time.time() - started, 1),
                         "length": length_of(path), **({key: words[key] for key in ("title", "style", "lyrics")} if words else {})})
    return run
