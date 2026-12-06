"""
An LLM writes the song: a style line and lyrics in parts, for YuE2 and its like, from your idea (what's typed in Style)
and any lyrics you typed, which are kept word for word. Asked once per run: its songs are takes of the one song, each
on its own seed. The LLMs are the other sides' (pipelines/video/planner.py _ask): Gemini, or the local model.

A small local model keeps to the idea only when it is made to: with the idea as one line over a long list of rules, a
12B Gemma wrote a Christmas song as one 0 times in 4, and 4 in 4 once it first lists what the idea asks for (the reply's
"asked", written before the song), is told all of that is required, and reads the idea again at the end.
"""
import re

from pydantic import BaseModel, ValidationError

from pipelines.music.songs import MOST_LYRICS_CHARACTERS, MOST_STYLE_CHARACTERS
from pipelines.video import planner as llm

ATTEMPTS = 3
# About one sung line every eight seconds, with room for the intro, the band's breaks and the outro: a 120 s song is 15
# lines. At one every five, every YuE2 song written ran into its length and was cut off mid-chorus (27 lines in 120 s).
SECONDS_PER_LINE = 8
FEWEST_LINES = 4
PART = re.compile(r"^\[(?:verse|chorus|pre-chorus|bridge|intro|outro|hook)[^\]]*\]\s*$", re.I | re.M)
TAG = re.compile(r"^\[([^\]]+)\]\s*$", re.M)
# What the last part of written lyrics is: the song winds down and closes, rather than stopping where its time runs out.
ENDINGS = ("outro", "ending", "end")


class Song(BaseModel):
    asked: list[str] = []
    title: str
    style: str
    lyrics: str


# In this order: what the idea asks for is written first, so the song that follows is written to it.
SCHEMA = {
    "type": "object",
    "properties": {"asked": {"type": "array", "items": {"type": "string"}}, "title": {"type": "string"},
                   "style": {"type": "string"}, "lyrics": {"type": "string"}},
    "required": ["asked", "title", "style", "lyrics"],
    "additionalProperties": False,
}


def lines_for(seconds):
    return max(FEWEST_LINES, round(seconds / SECONDS_PER_LINE))


def instructions(idea, lyrics, seconds, told="", variety="", heard="", sound=""):
    """What the LLM is asked: one song, in the shape YuE2's template asks for (its note in ComfyUI). told: the song
    wizard's picks, as core/sounds.py paragraph says them; variety: how it differs from the run's songs before it
    (core/variety.py music_rule); heard and sound: the words and the sound of the recording it's made from
    (pipelines/music/hearing.py), which an idea such as "translate it to Norwegian" is about."""
    idea = idea.strip() or "Anything you like: pick a kind of song and a subject that suit each other."
    if lyrics.strip():
        words = ("These lyrics are the song's, and are kept as they are: write the title and style for them.\n\n"
                 f"{lyrics.strip()}\n\nReply with them as lyrics, unchanged.")
    elif heard.strip():
        words = ("The song is made from a recording. Its words, as a machine heard them (a few may be misheard):\n\n"
                 f"{heard.strip()}\n\nWhere the idea is about those words, such as to translate or rewrite them, do "
                 "that, line for line. Keep their order and as many lines, each with about as many syllables, so the new "
                 "words fit the same music, grouped in parts such as verse and chorus.")
    else:
        words = (f"The song is at most {seconds:g} seconds long and has to end within them: write about {lines_for(seconds)} "
                 "sung lines in all, in parts such as verse, chorus, verse, chorus, bridge, chorus, and always end it with "
                 "an [Outro]: one to three short lines that wind the song down and close it, such as the chorus's last "
                 "line sung once more, softly. Fewer lines are better than too many: a song with more words than its "
                 "length is cut off mid-line instead of ending.")
    return f"""You write one song for an AI music model that sings it with a full band.

The idea, from the person asking for the song:
{idea}

Everything the idea says is a requirement: any kind of song or occasion it names, who sings it, the people, names and
ages it gives, and its language. Add none of those it doesn't say: no occasion, holiday, people or names of your own.
The lyrics are in the language the idea asks for, else in the idea's own language.{told}{variety}{_sounding(sound)}

{words}

Reply in JSON with:
- asked: each thing the idea asks for, a few words each, in English. Write this first, and keep to all of it.
- title: the song's name, two to five words.
- style: one line of comma-separated tags, in this order: language, genre (with the occasion, if the idea names one), the
  voice (gender and timbre), tempo in BPM, the main instruments, the mood. Only musical directions: no story.
- lyrics: only the words to be sung. Each part starts with [Verse], [Chorus], [Bridge] or [Outro] on a line of its own,
  with an empty line between parts. No stage directions, instrument notes or repeat marks such as "x2": write a
  repeated chorus out again.{" The last part is the [Outro], which ends the song." if ends_own(lyrics, heard) else ""}

Again, the idea: {idea}"""


def _sounding(sound):
    """The recording's sound, as the style's starting point: the style's tags steer the music model, and tags the LLM
    guessed pulled a song sung over its recording away from it."""
    if not sound.strip():
        return ""
    return (f"\n\nThe recording it's made from sounds like this, as a machine heard it: {sound.strip()}\nUnless the "
            "idea asks for another sound, the style is this one, with the language of the lyrics first.")


def tidied(lyrics):
    """A local model's line breaks written out as text ("dansar\\nMed"), as real ones: YuE2 would sing them as one line."""
    return lyrics.replace("\\n", "\n").strip()


def ends_own(lyrics, heard=""):
    """Whether the LLM writes the song's end: not for lyrics you typed, nor for words heard in a recording, which end
    where the recording does."""
    return not lyrics.strip() and not heard.strip()


def ends_properly(lyrics):
    """Whether the lyrics' last part is one that closes the song: [Outro], [Ending]."""
    tags = TAG.findall(lyrics or "")
    return bool(tags) and tags[-1].strip().lower().startswith(ENDINGS)


def problem_with(song, written=True):
    """What is wrong with a song, or None. written: the LLM wrote its lyrics, so they must end with an outro; lyrics
    you typed are yours as they are."""
    if not song.style.strip():
        return "no style"
    if len(song.style) > MOST_STYLE_CHARACTERS:
        return f"a style of {len(song.style)} characters, over {MOST_STYLE_CHARACTERS}"
    if not song.lyrics.strip():
        return "no lyrics"
    if len(song.lyrics) > MOST_LYRICS_CHARACTERS:
        return f"lyrics of {len(song.lyrics)} characters, over {MOST_LYRICS_CHARACTERS}"
    if not PART.search(song.lyrics):
        return "lyrics without [Verse] or [Chorus] lines"
    if written and not ends_properly(song.lyrics):
        return "lyrics that don't end with an [Outro] closing the song"
    return None


def write_song(idea, lyrics, seconds, llm_name, refiner=None, told="", variety="", heard="", sound=""):
    """
    The song as {title, style, lyrics, asked}: written by llm_name ("gemini" or "local", with its running refiner).
    Lyrics you typed are yours whatever it replies. Asked again, told what was wrong, up to ATTEMPTS times.
    """
    asked, problem = instructions(idea, lyrics, seconds, told, variety, heard, sound), None
    kept = lyrics.strip()
    for attempt in range(1, ATTEMPTS + 1):
        correction = f"\n\nYour last reply came back with {problem}. Fix that." if problem else ""
        reply = llm._ask(llm_name, asked + correction, Song, SCHEMA, refiner=refiner)
        try:
            song = Song.model_validate_json(reply)
        except ValidationError as e:
            problem = f"an unreadable reply ({e.error_count()} errors)"
        else:
            song.lyrics = kept or tidied(song.lyrics)
            problem = problem_with(song, written=ends_own(kept, heard))
            if not problem:
                return {"title": song.title.strip(), "style": " ".join(song.style.split()), "lyrics": song.lyrics,
                        "asked": [item.strip() for item in song.asked if item.strip()]}
        print(f"   ⚠️ The song came back with {problem} (attempt {attempt}/{ATTEMPTS}).")
    raise RuntimeError(f"{llm_name} didn't write a usable song: {problem}.")
