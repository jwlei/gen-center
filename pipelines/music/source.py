"""
The recording a song is made from (pipelines/music/edits.py): from a link (YouTube, or any site yt-dlp reads) or a file,
kept in output/music/sources so a link is fetched once, and the part of it a run uses, cut with ffmpeg. With new words
on the same recording, the part made is put back in the song, crossfaded at each join.
"""
import glob
import hashlib
import os
import re
import subprocess
import sys
from dataclasses import dataclass

from pipelines.music.paths import OUTPUT_DIR
from pipelines.music.songs import length_of

SOURCES_DIR = os.path.join(OUTPUT_DIR, "sources")
LINK = re.compile(r"https?://\S+", re.I)
# What a file of your own may be: any audio, or a video ffmpeg takes the sound of.
EXTENSIONS = (".flac", ".mp3", ".opus", ".ogg", ".wav", ".m4a", ".aac", ".webm", ".mp4", ".mkv", ".mov")
# A file kept here: its hash and extension, so a name from the form can't point anywhere else.
KEPT_NAME = re.compile(r"[0-9a-f]{16}\.[a-z0-9]{2,4}")
# Seconds of crossfade at each join: the part is cut this much longer either side, and made with it, so the two
# overlap where they meet.
JOIN = 1.0
FETCH_TIMEOUT = 15 * 60
TIME = re.compile(r"(?:(\d+):)?(?:(\d+):)?(\d+(?:\.\d+)?)")


def parse_time(text):
    """Seconds from "83", "1:23", "1:23.5" or "1:02:03". None for empty. Raises ValueError."""
    text = (text or "").strip()
    if not text:
        return None
    match = TIME.fullmatch(text)
    if not match:
        raise ValueError(f"'{text}' is not a time: use seconds or m:ss, such as 1:23.")
    parts = [float(part) for part in match.groups() if part is not None]
    seconds = 0.0
    for part in parts:
        seconds = seconds * 60 + part
    if len(parts) > 1 and parts[-1] >= 60:
        raise ValueError(f"'{text}' is not a time: the seconds go up to 59.")
    return seconds


def time_text(seconds):
    """1:23, or 1:23.5 where it isn't a whole second."""
    minutes, rest = divmod(round(seconds, 1), 60)
    text = f"{int(minutes)}:{int(rest):02d}"
    tenths = round(rest % 1 * 10)
    return f"{text}.{tenths}" if tenths else text


def is_link(text):
    return bool(LINK.fullmatch((text or "").strip()))


def kept_path(name):
    """The path of a file kept here (one uploaded), or None if the name isn't one."""
    return os.path.join(SOURCES_DIR, name) if KEPT_NAME.fullmatch(name or "") else None


def keep_upload(stream, filename):
    """Keeps an uploaded file here, by its contents' hash. Returns its kept name. Raises ValueError."""
    extension = os.path.splitext(filename or "")[1].lower()
    if extension not in EXTENSIONS:
        raise ValueError(f"That isn't an audio file: use {', '.join(EXTENSIONS)}.")
    os.makedirs(SOURCES_DIR, exist_ok=True)
    temporary = os.path.join(SOURCES_DIR, f"upload_{os.getpid()}.part")
    digest = hashlib.sha256()
    with open(temporary, "wb") as f:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
            f.write(chunk)
    name = digest.hexdigest()[:16] + extension
    os.replace(temporary, os.path.join(SOURCES_DIR, name))
    return name


def _deno_on_path(env):
    """yt-dlp needs a JavaScript runtime for YouTube: deno, as winget installs it, wherever this was started from."""
    links = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "WinGet", "Links")
    if os.name == "nt" and os.path.isdir(links) and links not in env.get("PATH", ""):
        env["PATH"] = env.get("PATH", "") + os.pathsep + links
    return env


def _link_stem(link):
    return os.path.join(SOURCES_DIR, hashlib.sha256(link.encode()).hexdigest()[:16])


def on_disk(source):
    """The recording's file if it's here already (a path, a kept upload, a link fetched before), without fetching:
    None if it isn't."""
    source = (source or "").strip()
    if is_link(source):
        kept = [path for path in glob.glob(_link_stem(source) + ".*") if not path.endswith(".part")]
        return kept[0] if kept else None
    path = source if os.path.isabs(source) else kept_path(source)
    return path if path and os.path.exists(path) else None


def fetched(source):
    """
    The recording's file: a path as it is, a kept upload by its name, a link fetched once (yt-dlp, the best audio,
    as FLAC) and kept by its address. Raises RuntimeError.
    """
    source = (source or "").strip()
    found = on_disk(source)
    if found:
        return found
    if not is_link(source):
        raise RuntimeError(f"The source file {source} is gone: upload it again.")
    stem = _link_stem(source)
    os.makedirs(SOURCES_DIR, exist_ok=True)
    command = [sys.executable, "-m", "yt_dlp", "--no-playlist", "--no-progress", "-f", "bestaudio/best", "-x",
               "--audio-format", "flac", "-o", stem + ".%(ext)s", "--", source]
    try:
        done = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=FETCH_TIMEOUT, env=_deno_on_path(dict(os.environ)))
    except FileNotFoundError as e:
        raise RuntimeError(f"Couldn't start yt-dlp: {e}")
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"Fetching {source} took over {FETCH_TIMEOUT // 60} minutes: stopped.")
    if done.returncode != 0 or not os.path.exists(stem + ".flac"):
        said = (done.stderr or done.stdout or "").strip().splitlines()
        if said and "No module named yt_dlp" in said[-1]:
            raise RuntimeError("yt-dlp isn't installed: pip install -r requirements.txt")
        raise RuntimeError(f"Couldn't fetch {source}: {said[-1] if said else 'yt-dlp failed'}")
    return stem + ".flac"


@dataclass(frozen=True)
class Part:
    """The part a run uses: start and end in the recording, and the extra cut either side of it for the joins."""
    start: float
    end: float
    lead: float
    tail: float
    total: float

    @property
    def seconds(self):
        """How long the cut is, the joins' extra with it: the length of the song made from it."""
        return round(self.end - self.start + self.lead + self.tail, 2)


def cut(recording, start, end, target, join=0.0):
    """
    The part from start to end (None: to the end of the recording), with join seconds more either side where the
    recording has them, saved as target. Returns the Part. Raises RuntimeError.
    """
    total = length_of(recording)
    if not total:
        raise RuntimeError("Couldn't read how long the source is: is it an audio file?")
    start = max(0.0, start or 0.0)
    end = total if end is None else min(end, total)
    if start >= end:
        raise RuntimeError(f"The part starts at {time_text(start)}, past its end at {time_text(end)} "
                           f"(the source is {time_text(total)} long).")
    part = Part(start, end, round(min(join, start), 3), round(min(join, total - end), 3), total)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{start - part.lead:.3f}", "-to", f"{end + part.tail:.3f}",
                    "-i", recording, "-vn", "-ac", "2", target], check=True, capture_output=True, timeout=300)
    return part


def splice_filter(part):
    """
    ffmpeg's filter putting the made part ([1]) back in the recording ([0]), as [out]: the recording before it, the
    part, the recording after it, crossfaded where they overlap (the part's lead and tail).
    """
    same = "aformat=sample_rates=48000:channel_layouts=stereo"
    steps, current = [f"[1]{same}[made]"], "made"
    if part.start > 0:
        steps += [f"[0]atrim=0:{part.start:.3f},asetpts=N/SR/TB,{same}[before]",
                  f"[before][{current}]acrossfade=d={part.lead:.3f}:c1=tri:c2=tri[head]"]
        current = "head"
    if part.end < part.total:
        steps += [f"[0]atrim=start={part.end:.3f},asetpts=N/SR/TB,{same}[after]",
                  f"[{current}][after]acrossfade=d={part.tail:.3f}:c1=tri:c2=tri[whole]"]
        current = "whole"
    steps.append(f"[{current}]anull[out]")
    return ";".join(steps)


def spliced(recording, made, part):
    """The song made from the part, replaced by the whole recording with it put back in. Raises RuntimeError."""
    stem, extension = os.path.splitext(made)
    temporary = f"{stem}.whole{extension}"
    try:
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", recording, "-i", made, "-filter_complex", splice_filter(part),
                        "-map", "[out]", temporary], check=True, capture_output=True, timeout=300)
    except subprocess.CalledProcessError as e:
        raise RuntimeError(f"Couldn't put the part back in the song: {e.stderr.decode(errors='replace').strip()[-300:]}")
    os.replace(temporary, made)
    return made
