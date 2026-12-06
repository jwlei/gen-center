"""Makes the song wizard's samples: one a card (core/sounds.py samples), a short song of the same two lines on the same
seed each time, its style the neutral one with only that card's words changed, so what's heard is the card. Straight
through the YuE2 workflow (unless --workflow says another), saved small as panel/static/sounds/<set>/<step>-<id>.mp3.
Language and structure have none: the sample lyrics are English, and a structure is only heard in a whole song.
Nothing goes to the music list. ComfyUI has to be running. Cards that already have a sample are skipped, so a stopped
run picks up where it left off; --again makes them all over, and --only makes some:

    python scripts/make_music_samples.py
    python scripts/make_music_samples.py --only genre=lofi --only voice
    python scripts/make_music_samples.py --list

About 210 cards at about half a minute of music each: a few hours on one GPU.
"""
import argparse
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from dotenv import load_dotenv  # noqa: E402

load_dotenv(os.path.join(ROOT, ".env"))

import ffmpeg  # noqa: E402

from core import sounds  # noqa: E402
from core.paths import SAVED_WORKFLOWS_DIR  # noqa: E402
from pipelines.music.comfy import MusicClient  # noqa: E402
from pipelines.video.comfy import ComfyUIGone  # noqa: E402

SOUNDS = os.path.join(ROOT, "panel", "static", "sounds")
WORKFLOW = "music_YuE2.json"
# Small enough for a phone to start at once, clear enough to hear the voice and instruments.
BITRATE = "96k"


def wanted(only):
    """The samples asked for: all, or those matching --only STEP or STEP=ID."""
    return [(step, card, style) for step, card, style in sounds.samples()
            if not only or any(want in (step, f"{step}={card}") for want in only)]


def save_small(source, target):
    """The render as an mp3, the wizard's format whatever the workflow saves."""
    ffmpeg.input(source).output(target, acodec="libmp3lame", audio_bitrate=BITRATE, ac=2).run(overwrite_output=True, quiet=True)


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Makes the song wizard's samples.")
    parser.add_argument("--only", action="append", default=[], metavar="STEP[=ID]", help="Only these steps or cards, repeatable.")
    parser.add_argument("--again", action="store_true", help="Make them again where they're made already.")
    parser.add_argument("--list", action="store_true", help="List the samples and the style each is made from, and stop.")
    parser.add_argument("--workflow", default=WORKFLOW, help=f"The Music workflow, by its file name in logs/workflows or a path (default {WORKFLOW}).")
    parser.add_argument("--set", default=sounds.DEFAULT_SET, help=f"The folder the samples go in, named for the model (default {sounds.DEFAULT_SET}).")
    args = parser.parse_args()

    picked = wanted(args.only)
    if not picked:
        parser.error("No card matches --only.")
    folder = os.path.join(SOUNDS, args.set)
    if args.list:
        for step, card, style in picked:
            made = os.path.isfile(os.path.join(folder, sounds.sample_name(step, card)))
            print(f"{'made' if made else '    '}  {step}={card}: {style}")
        return 0

    workflow = args.workflow if os.path.isfile(args.workflow) else os.path.join(SAVED_WORKFLOWS_DIR, args.workflow)
    if not os.path.isfile(workflow):
        parser.error(f"No workflow {args.workflow}.")
    todo = [row for row in picked if args.again or not os.path.isfile(os.path.join(folder, sounds.sample_name(*row[:2])))]
    print(f"{len(todo)} of {len(picked)} samples to make, into {os.path.relpath(folder, ROOT)}")
    if not todo:
        return 0
    comfy = MusicClient({}, workflow_path=workflow)
    if not comfy.wait_until_reachable():
        raise SystemExit(f"ComfyUI isn't running at {comfy.url}. Start it first.")
    os.makedirs(folder, exist_ok=True)
    failed = 0
    with tempfile.TemporaryDirectory() as scratch:
        for at, (step, card, style) in enumerate(todo, 1):
            print(f"[{at}/{len(todo)}] {step}={card}: {style}")
            try:
                made = comfy.render_song(style, sounds.SAMPLE_LYRICS, sounds.SAMPLE_SECONDS,
                                         os.path.join(scratch, f"{step}-{card}"), sounds.SAMPLE_SEED)
                save_small(made, os.path.join(folder, sounds.sample_name(step, card)))
            except ComfyUIGone:
                raise SystemExit("ComfyUI stopped. Start it again and run this again: what's made is kept.")
            except (RuntimeError, OSError, ValueError, ffmpeg.Error) as e:
                failed += 1
                print(f"   failed: {e}")
    print(f"Done: {len(todo) - failed} made, {failed} failed.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
