"""
Turn the finished images made as PNGs into lossless WebPs: every pixel and the workflow kept in them, in 15-30% less
space than a compacted PNG. New images are saved as Settings say ("Images saved as"); this does the ones made before.

    python -m scripts.convert_images_to_webp              convert them
    python -m scripts.convert_images_to_webp --dry-run    what it would save, changing nothing

Each image is checked pixel for pixel, and its workflow and seed read back, before anything points at it; it keeps the
PNG's date, so the gallery's order and its thumbnails stay as they are. Then its set (runs/image/<set>/state.json) and
any collection it's in are pointed at the WebP, and only then does the PNG go. Stop it any time (Ctrl+C) and run it
again: what's done stays done.

Left as they are, for a later run: a set something queued will open (an upscale, a redo, a continue) and one that
changed in the last RECENT_MINUTES (still being made). Best run while nothing is generating; restart the panel after.
"""
import argparse
import json
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed

from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import disk, run_checkpoint  # noqa: E402
from core.paths import LOGS_DIR  # noqa: E402
from pipelines.image import media, paths  # noqa: E402
from pipelines.image.run_state import RunState  # noqa: E402
from scripts.compact_images import _mb, _same_pixels  # noqa: E402

KIND = "webp_lossless"
# A set whose state changed this recently may still be being made: left for a later run.
RECENT_MINUTES = 10
# Modes a WebP holds exactly (as RGB or RGBA): one with more than 8 bits a channel would lose some.
EXACT_MODES = ("RGB", "RGBA", "L", "LA", "P", "1")
QUEUE_FILE = os.path.join(LOGS_DIR, "queue_runs.json")
COLLECTIONS_FILE = os.path.join(LOGS_DIR, "collections.json")


def convert_one(path, dry_run=False):
    """
    The PNG at path as a lossless WebP beside it, checked: (PNG's bytes, WebP's bytes, WebP's path or None where it's
    left a PNG). The PNG itself is left for the caller to remove, once nothing points at it. Raises on a mismatch.
    """
    stat = os.stat(path)
    with Image.open(path) as image:
        if image.format != "PNG" or image.mode not in EXACT_MODES or max(image.size) > media.WEBP_MOST_EDGE:
            return stat.st_size, stat.st_size, None
        image.load()
        texts = media.image_texts(image)
    target = os.path.splitext(path)[0] + ".webp"
    made = media.save_image(image, target, texts, KIND)
    try:
        with Image.open(made) as saved:
            saved.load()
            if saved.format != "WEBP" or not _same_pixels(image, saved) or media.image_texts(saved) != texts:
                raise ValueError("the WebP didn't match it; left a PNG")
        size = os.path.getsize(made)
        if dry_run or size >= stat.st_size:
            os.remove(made)
            return stat.st_size, size, None
        os.utime(made, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        return stat.st_size, size, made
    except BaseException:
        if os.path.exists(made):
            os.remove(made)
        raise


def _queued_runs():
    """The sets something queued or running opens again (--resume <id>): their files mustn't move under it."""
    try:
        with open(QUEUE_FILE, encoding="utf-8") as f:
            items = json.load(f)
    except (OSError, ValueError):
        return set()
    found = set()
    for item in items if isinstance(items, list) else []:
        argv = [str(arg) for arg in (item.get("argv") or [])] if isinstance(item, dict) else []
        found |= {argv[i + 1] for i, arg in enumerate(argv[:-1]) if arg == "--resume"}
    return found


def _sets(only=None):
    """[(set id, its state.json, its output folder, {position: PNG path})] for the sets with PNGs to convert."""
    found = []
    for run_id in sorted(os.listdir(paths.RUNS_DIR)):
        state_path = os.path.join(paths.RUNS_DIR, run_id, "state.json")
        if (only and run_id not in only) or not os.path.exists(state_path):
            continue
        try:
            state = RunState.load(run_id)
        except (run_checkpoint.CheckpointError, OSError, ValueError) as e:
            print(f"   ⚠️ {run_id}: can't be read ({e}); left as it is.", flush=True)
            continue
        if not state:
            continue
        pngs = {number: state.image_path(shot) for number, shot in enumerate(state.shots or [])
                if str(shot.get("file") or "").lower().endswith(".png") and os.path.exists(state.image_path(shot))}
        if pngs:
            found.append((run_id, state_path, state.output_dir, pngs))
    return found


def _point_set_at(state_path, done, stamp):
    """Its shots' files changed to their WebPs. False if the set changed since it was read: then it isn't touched."""
    if os.stat(state_path).st_mtime_ns != stamp:
        return False
    with open(state_path, encoding="utf-8") as f:
        data = json.load(f)
    for number, made in done.items():
        data["shots"][number]["file"] = os.path.basename(made)
    run_checkpoint.write(state_path, data)
    return True


def _point_collections_at(renamed):
    """Collections' images ({(set, old file): new file}) and covers pointed at their WebPs."""
    if not renamed:
        return
    try:
        with open(COLLECTIONS_FILE, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return
    changed = 0
    for collection in data.get("collections") or []:
        for item in [*(collection.get("items") or []), collection.get("cover") or {}]:
            new = renamed.get((item.get("run"), item.get("file"))) if item.get("kind") == "image" else None
            if new:
                item["file"], changed = new, changed + 1
    if changed:
        disk.write_json(COLLECTIONS_FILE, data, ensure_ascii=False, indent=1)
        print(f"Collections: {changed} images pointed at their WebPs.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) // 2),
                        help="images done at once (default: half the CPU's cores)")
    parser.add_argument("--set", action="append", dest="sets", metavar="ID", help="only this set (image_...); again for more")
    parser.add_argument("--dry-run", action="store_true", help="say what it would save, changing nothing")
    args = parser.parse_args()

    queued, now = _queued_runs(), time.time()
    sets, left = [], []
    for found in _sets(set(args.sets) if args.sets else None):
        run_id, state_path = found[0], found[1]
        if run_id in queued:
            left.append(f"{run_id} (something queued opens it)")
        elif now - os.path.getmtime(state_path) < RECENT_MINUTES * 60:
            left.append(f"{run_id} (changed in the last {RECENT_MINUTES} minutes)")
        else:
            sets.append(found)
    for reason in left:
        print(f"   ⏭️ Left for later: {reason}", flush=True)
    total = sum(len(pngs) for *_, pngs in sets)
    print(f"{total} images in {len(sets)} sets to turn into lossless WebP, {args.workers} at once.", flush=True)

    renamed, saved_before, saved_after, failed, count = {}, 0, 0, 0, 0
    started = time.time()
    pool = ProcessPoolExecutor(args.workers)
    try:
        for run_id, state_path, output_dir, pngs in sets:
            stamp = os.stat(state_path).st_mtime_ns
            jobs = {pool.submit(convert_one, path, args.dry_run): number for number, path in pngs.items()}
            done = {}
            for job in as_completed(jobs):
                count += 1
                number = jobs[job]
                try:
                    before, after, made = job.result()
                except (OSError, ValueError) as e:
                    failed += 1
                    print(f"   ⚠️ {os.path.basename(pngs[number])}: {e}", flush=True)
                    continue
                saved_before, saved_after = saved_before + before, saved_after + min(before, after)
                if made:
                    done[number] = made
            if done and not _point_set_at(state_path, done, stamp):
                print(f"   ⚠️ {run_id} changed while it was converted: left as PNGs.", flush=True)
                for made in done.values():
                    os.remove(made)
                done = {}
            for number, made in done.items():
                renamed[(run_id, os.path.basename(pngs[number]))] = os.path.basename(made)
                os.remove(pngs[number])
            rate = (time.time() - started) / count if count else 0
            print(f"[{count}/{total}] {run_id}: {len(done) if not args.dry_run else len(pngs)} images"
                  f" · {_mb(saved_before - saved_after)} saved so far, ~{rate * (total - count) / 60:.0f} min left", flush=True)
    except KeyboardInterrupt:
        print("\nStopped: run it again to carry on.", flush=True)
    finally:
        # The images under way finish; the rest aren't started.
        pool.shutdown(wait=True, cancel_futures=True)
        _point_collections_at(renamed)
    share = (1 - saved_after / saved_before) * 100 if saved_before else 0
    print(f"{'Would save' if args.dry_run else 'Saved'} {_mb(saved_before - saved_after)} of {_mb(saved_before)} ({share:.0f}%)"
          f"{f', {failed} left as PNGs' if failed else ''}. Restart the panel to see them.", flush=True)


if __name__ == "__main__":
    main()
