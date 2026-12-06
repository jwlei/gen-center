"""
Makes songs with ComfyUI from a style and lyrics, with a Music workflow saved there (YuE2, or any that takes lyrics):
one or several, each on its own seed. They go to output/music/<run>/ with run.json, which says what made them.
With --llm, an LLM writes the style and lyrics first (pipelines/music/writer.py), from the idea in --style.

    python -m pipelines.music.main --workflow logs/workflows/music_YuE2.json --style "warm indie pop, female vocals" \
        --lyrics-file song.txt --seconds 120 --count 2
    python -m pipelines.music.main --workflow logs/workflows/music_YuE2.json --style "a road trip in summer" --llm gemini

With --source, a song is made from a part of a recording (a link or a file), as --edit says (pipelines/music/edits.py):

    python -m pipelines.music.main --workflow "logs/workflows/music_ACE-Step_1.5.json" --style "dance pop" \
        --lyrics-file verse.txt --source https://youtu.be/... --start 0:17.5 --end 0:40 --edit lyrics
"""
import argparse
import contextlib
import os
import sys
import time

from dotenv import load_dotenv

from core import batch_stop, h3_refiner, seeds, sounds, variety
from core.saved_workflows import picker_label, title_words
from pipelines.music import edits, hearing, paths, songs, source as sources, writer
from pipelines.music.comfy import MusicClient
from pipelines.video import planner
from pipelines.video.comfy import ComfyUIGone
from pipelines.video.main import parse_seed

SONG_ATTEMPTS = 2
# Every run has both, so Status names them by their place: without an LLM, Lyrics is done as it starts.
STAGES = ("Lyrics", "Songs")
PART_FILE = "source_part.flac"  # The source's part, cut into the run's folder


def parse_count(text):
    try:
        count = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"'{text}' is not a number of songs.")
    if not 1 <= count <= songs.MOST_SONGS:
        raise argparse.ArgumentTypeError(f"A run makes 1-{songs.MOST_SONGS} songs, not {count}.")
    return count


def parse_seconds(text):
    try:
        seconds = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"'{text}' is not a length in seconds.")
    if not songs.FEWEST_SECONDS <= seconds <= songs.MOST_SECONDS:
        raise argparse.ArgumentTypeError(f"A song is {songs.FEWEST_SECONDS}-{songs.MOST_SECONDS} seconds long, not {seconds}.")
    return seconds


def parse_option(text):
    name, equals, value = text.partition("=")
    if not name.strip() or not equals:
        raise argparse.ArgumentTypeError(f"'{text}' is not an option. Use NAME=VALUE, such as steps=32.")
    return name.strip(), value.strip()


def parse_time(text):
    try:
        return sources.parse_time(text)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e))


def parse_strength(text):
    least, most, _ = edits.STRENGTH
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"'{text}' is not a strength.")
    if not least <= value <= most:
        raise argparse.ArgumentTypeError(f"The strength is {least}-{most}, not {value}.")
    return value


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Makes songs with ComfyUI from a style and lyrics.")
    parser.add_argument("--workflow", required=True, help="The Music workflow to run: its API file, with its .map.json beside it.")
    parser.add_argument("--style", default="", help="Genre, voice, instruments, tempo and mood, in a sentence or a list. "
                                                    "With --llm, the idea the LLM writes the song from (may be empty).")
    parser.add_argument("--llm", choices=[name for name, _ in planner.LLMS],
                        help="Who writes the style and lyrics. Lyrics you give are kept word for word. Without it, "
                             "--style and --lyrics go in exactly as given.")
    parser.add_argument("--local-model", help="Local model for --llm local (default: Settings).")
    lyrics = parser.add_mutually_exclusive_group()
    lyrics.add_argument("--lyrics", default="", help="The words to sing, with [Verse], [Chorus]... on lines of their own.")
    lyrics.add_argument("--lyrics-file", help="The lyrics, from this UTF-8 text file.")
    parser.add_argument("--title", default="", help="The songs' title (default: their first sung line).")
    parser.add_argument("--seconds", type=parse_seconds, default=songs.DEFAULT_SECONDS,
                        help=f"How long each song may be, {songs.FEWEST_SECONDS}-{songs.MOST_SECONDS} (default {songs.DEFAULT_SECONDS}). "
                             "The model can end it sooner.")
    parser.add_argument("--count", type=parse_count, default=1, help=f"How many songs, 1-{songs.MOST_SONGS}, each on its own seed.")
    parser.add_argument("--seed", type=parse_seed, help="The first song's seed; each song after it gets the next one. Random by default.")
    parser.add_argument("--option", type=parse_option, action="append", default=[], metavar="NAME=VALUE",
                        help="One of the workflow's own options, as the panel lists them, repeatable.")
    parser.add_argument("--variety", choices=variety.VARIETIES, default=variety.MUSIC_DEFAULT,
                        help="With --llm and several songs, how different they are: slight is takes of one song, written "
                             "once; mixed and wide write each song on its own (core/variety.py).")
    chips = ", ".join(name for name, _ in variety.MUSIC_CHIPS)
    parser.add_argument("--vary", default="", help=f"What changes from one song to the next, comma-separated: {chips}.")
    parser.add_argument("--keep", default="", help=f"What stays the same in every song, comma-separated: {chips}.")
    parser.add_argument("--sound", action="append", default=[], metavar="STEP=ID[,ID]",
                        help="A pick from the song wizard (core/sounds.py), such as genre=indie_pop or voice=female_warm, "
                             "repeatable: added to the style with Exact, told to the LLM with --llm.")
    made_from = parser.add_argument_group("from a source", "A song made from part of a recording (pipelines/music/edits.py).")
    made_from.add_argument("--source", help="The recording: a link (YouTube, or any site yt-dlp reads) or an audio file.")
    made_from.add_argument("--edit", choices=list(edits.EDITS), help="What is made from it: " + "; ".join(
        f"{name}: {edit.label} ({edit.model})" for name, edit in edits.EDITS.items()))
    made_from.add_argument("--start", type=parse_time, help="Where the part starts, in seconds or m:ss (default: the start).")
    made_from.add_argument("--end", type=parse_time, help="Where it ends (default: --seconds after the start, or the end; "
                                                          "with --match-length, the end of the recording).")
    made_from.add_argument("--match-length", action="store_true",
                           help="The songs are as long as the part, whatever --edit; without --end, the part goes to the "
                                f"end of the recording (at most {songs.MOST_SECONDS} s).")
    made_from.add_argument("--strength", type=parse_strength, default=edits.STRENGTH[2],
                           help=f"With --edit lyrics, how much of the part is made again, {edits.STRENGTH[0]}-{edits.STRENGTH[1]} "
                                f"(default {edits.STRENGTH[2]}).")
    made_from.add_argument("--no-splice", dest="splice", action="store_false",
                           help="With --edit lyrics, keep the part made alone rather than put back in the song.")
    args = parser.parse_args(argv)
    if bool(args.source) != bool(args.edit):
        parser.error("--source and --edit go together: what to make from which recording.")
    if args.start is not None and args.end is not None and args.end <= args.start:
        parser.error("--end is after --start.")
    try:
        args.sound = sounds.parse(args.sound)
    except ValueError as e:
        parser.error(f"--sound: {e}")
    try:
        args.vary, args.keep = (variety.parse_names(text, variety.MUSIC_CHIPS) for text in (args.vary, args.keep))
    except ValueError as e:
        parser.error(f"--vary/--keep: {e}")
    return args


def lyrics_of(args):
    if not args.lyrics_file:
        return args.lyrics
    with open(args.lyrics_file, encoding="utf-8") as f:
        return f.read()


def make_song(comfy, run, save_as, seed, source=None, words=None):
    """One song, tried again on a new seed if ComfyUI fails it. words: its own style and lyrics, else the run's.
    Returns its path, or None."""
    words = words or run
    for attempt in range(1, SONG_ATTEMPTS + 1):
        used = seeds.pick(seed, attempt)
        print(f"      🌱 Seed {used}")
        try:
            return comfy.render_song(words["style"], words["lyrics"], run["seconds"], save_as, used, source), used
        except ComfyUIGone:
            raise  # Every song after would fail too: the run stops, for the panel to restart ComfyUI
        except (RuntimeError, OSError, ValueError) as e:
            print(f"      ❌ {e} (attempt {attempt}/{SONG_ATTEMPTS}).")
    return None, None


def print_stage(name):
    print(f"▶ Stage {STAGES.index(name) + 1}/{len(STAGES)}: {name}")


@contextlib.contextmanager
def llm_session(args, comfy, run_model, hears=False):
    """The local model running while it listens and writes, with its projector where it hears a source; None for
    Gemini, which needs nothing started."""
    if args.llm != "local":
        yield None
        return
    with h3_refiner.Refiner(comfy.url, require_compiler=False, model_id=run_model, vision=hears) as refiner:
        yield refiner


def written(args, idea, lyrics, seconds, refiner=None, heard=None):
    """
    The songs the LLM wrote (style, lyrics, title), from the idea, the wizard's picks, any lyrics given and what it
    heard in the source: one for the run, its songs takes of it, or where they differ (--variety, --vary) one for
    each, each told the ones before it.
    """
    count = args.count if variety.songs_differ(args.count, args.variety, args.vary) else 1
    told = sounds.paragraph(args.sound)
    heard = heard or {}
    made = []
    for position in range(1, count + 1):
        print(f"   🧠 {args.llm} is writing the song..." if count == 1 else f"   🧠 {args.llm} is writing song {position}/{count}...")
        rule = variety.music_rule(position, count, args.variety, args.vary, args.keep, made)
        # Lyrics kept as they are: yours, or with Lyrics kept the first song's.
        kept = lyrics or (made[0]["lyrics"] if made and "lyrics" in args.keep else "")
        made.append(writer.write_song(idea, kept, seconds, args.llm, refiner=refiner, told=told, variety=rule,
                                      heard=heard.get("words", ""), sound=heard.get("sound", "")))
        if count > 1:
            print(f"      ✍️ {made[-1]['title']}: {made[-1]['style']}")
    return made


def source_heard(args, run, refiner=None):
    """
    What the LLM writing the song hears in the source's part (pipelines/music/hearing.py): its sound, the style's
    starting point, and unless you typed the lyrics its words, what "translate it" means. Kept in run.json. Never stops
    the run.
    """
    print("   👂 Listening to the source...")
    found = hearing.listened(os.path.join(songs.folder_of(run["id"]), PART_FILE), args.llm, refiner,
                             words=not lyrics_of(args).strip())
    for note in found["notes"]:
        print(f"   ⚠️ {note}")
    run["source"].update(heard=found["words"], sound=found["sound"])
    if found["sound"]:
        print(f"   👂 It sounds like: {found['sound']}")
    if found["words"]:
        print(f"   👂 Heard {len(found['words'].splitlines())} lines")
    return found


def ended(path, seconds):
    """A song that ran into its length, faded out over its last seconds: it ends rather than stops. A song put back in
    its recording never is: its end is the recording's."""
    length = songs.length_of(path)
    if not songs.cut_off(length, seconds):
        return
    try:
        songs.faded_out(path, length)
        print(f"      🔉 It ran to its {seconds:g} s: faded out over the last {songs.FADE_SECONDS:g} s")
    except RuntimeError as e:
        print(f"      ⚠️ {e}")


def prepared_source(args, comfy, run):
    """
    The part of the recording a run makes its songs from, cut into its folder and sent to ComfyUI: what render_song
    takes as source, with the recording and the Part for putting it back. Says where it's from in run.
    """
    edit = edits.EDITS[args.edit]
    print(f"   ⬇️ Getting the source: {args.source}")
    recording = sources.fetched(args.source)
    start = args.start or 0.0
    # Without an end: Length on from the start, or matching, the rest of the recording (cut() stops at its end).
    end = args.end if args.end is not None else start + (songs.MOST_SECONDS if args.match_length else args.seconds)
    # New words on the same recording are put back in it: cut a little longer, for the crossfades.
    splice = args.edit == "lyrics" and args.splice
    target = os.path.join(songs.folder_of(run["id"]), PART_FILE)
    part = sources.cut(recording, start, end, target, sources.JOIN if splice else 0.0)
    print(f"   ✂️ The part: {sources.time_text(part.start)}-{sources.time_text(part.end)} of {sources.time_text(part.total)}")
    if edit.keeps_length or args.match_length:
        run["seconds"] = part.seconds
    run["source"] = {"from": args.source if sources.is_link(args.source) else os.path.basename(args.source), "edit": args.edit,
                     "start": part.start, "end": part.end, "length": part.total,
                     **({"strength": args.strength, "splice": splice} if args.edit == "lyrics" else {}),
                     **({"match_length": True} if args.match_length else {})}
    made = {"edit": args.edit, "audio": comfy.upload(target, f"gc_source_{run['id']}.flac"), "strength": args.strength}
    if args.edit == "melody":
        made["score_reader"] = comfy.score_reader()
    return made, (recording, part) if splice else None


def run(args):
    lyrics = lyrics_of(args).strip()
    # With Exact, the wizard's picks go after your style as its tags; an LLM is told them instead.
    style = args.style.strip() if args.llm else sounds.appended(args.style, args.sound)
    if not style and not args.llm:
        raise RuntimeError("A song needs a style: its genre, voice and instruments, typed or picked in the wizard.")
    # Before anything is started or paid for.
    if args.llm and not planner.llm_configured(args.llm):
        raise RuntimeError(f"{args.llm} has no credentials: see .env.example.")
    comfy = MusicClient(dict(args.option), workflow_path=args.workflow)
    if args.edit and args.edit not in edits.possible(comfy.workflow):
        edit = edits.EDITS[args.edit]
        raise RuntimeError(f"{edit.label} needs a workflow running {edit.model}, which {picker_label(args.workflow, 'this one')} doesn't.")
    run = {"id": songs.new_run_id(), "title": args.title.strip() or songs.title_of(style, lyrics), "style": style,
           "lyrics": lyrics, "seconds": args.seconds, "count": args.count, "workflow": args.workflow,
           "workflow_label": picker_label(args.workflow, "Music"), "options": dict(args.option), "seed": args.seed,
           "sound": args.sound, "llm": args.llm,
           **({"variety": args.variety, "vary": args.vary, "keep": args.keep} if args.llm and args.count > 1 else {}), "local_model": (args.local_model or h3_refiner.local_llm_model()) if args.llm == "local" else None,
           "created": time.time(), "songs": []}
    print(f"Run folder: {run['id']}")
    if not comfy.wait_until_reachable():
        raise RuntimeError(f"ComfyUI isn't running at {comfy.url}. Start it first.")
    source, put_back = prepared_source(args, comfy, run) if args.source else (None, None)
    print_stage("Lyrics")
    each = []  # Each song's own words, where they were written one by one
    if args.llm:
        with llm_session(args, comfy, run["local_model"], hears=bool(source)) as refiner:
            heard = source_heard(args, run, refiner) if source else None
            made = written(args, style, lyrics, run["seconds"], refiner, heard)
        song = made[0]
        # What you typed stays beside what was written from it, as the idea. The run says the first song's words.
        run.update(idea=style, style=song["style"], lyrics=song["lyrics"], asked=song["asked"],
                   title=args.title.strip() or song["title"] or songs.title_of(song["style"], song["lyrics"]))
        if len(made) > 1:
            each = [{**written_song, "title": written_song["title"] or songs.title_of(written_song["style"], written_song["lyrics"])}
                    for written_song in made]
        else:
            print(f"   ✍️ {run['title']}: {run['style']}")
        if song["asked"]:
            print(f"   📋 Asked for: {'; '.join(song['asked'])}")
    print_stage("Songs")
    folder = songs.folder_of(run["id"])
    failed = 0
    for position in range(1, args.count + 1):
        # The panel's Stop after this one: the song before is saved, the rest aren't made.
        if position > 1 and batch_stop.requested():
            print("   🛑 Stopping after this song, as asked.")
            break
        words = each[position - 1] if each else None
        title = words["title"] if words else run["title"]
        print(f"   🎵 Song {position}/{args.count} · {title} · {run['seconds']:g}s")
        started = time.time()
        name = f"{position:02d}_{title_words(title, 'song')}"
        path, seed = make_song(comfy, run, os.path.join(folder, name), seeds.nth(args.seed, position - 1), source, words)
        if not path:
            failed += 1
            continue
        if put_back:
            recording, part = put_back
            sources.spliced(recording, path, part)
            print(f"      🔁 Put back in the song at {sources.time_text(part.start)}-{sources.time_text(part.end)}")
        else:
            ended(path, run["seconds"])
        songs.save(songs.added_song(run, os.path.basename(path), seed, started, words))
        print(f"      ✅ Saved {os.path.basename(path)}")
    made = len(run["songs"])
    if failed:
        print(f"💾 {failed} of {args.count} failed; {made} saved in {folder}")
        return 1
    print(f"✅ {made} {'song' if made == 1 else 'songs'} saved: {folder}")
    return 0


def main(argv=None):
    sys.stdout.reconfigure(encoding="utf-8")
    load_dotenv(os.path.join(paths.PROJECT_ROOT, ".env"))
    args = parse_args(argv)
    try:
        return run(args)
    except KeyboardInterrupt:
        print("\n🛑 Stopped. The songs already made are kept.")
        return 130
    except (RuntimeError, OSError) as e:
        print(f"❌ {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
