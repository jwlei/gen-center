"""
Re-save the finished images' PNGs as small as PNG goes: the same pixels and the same workflow kept in them, in about a
third less space. New images are saved as Settings say ("Images saved as", pipelines/image/media.py finish); this
does the PNGs made before, which stay PNGs.

    python -m scripts.compact_images              the images in output/image
    python -m scripts.compact_images --dry-run    what it would save, writing nothing

Each file is checked pixel for pixel before it replaces the original, and keeps its date, so the gallery's order and its
thumbnails stay as they are. What's done is noted in logs/compacted_images.json: stop it any time (Ctrl+C) and run it
again to carry on. Best run while nothing is generating.
"""
import argparse
import json
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed

from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.paths import LOGS_DIR  # noqa: E402
from pipelines.image import media, paths  # noqa: E402

DONE_FILE = os.path.join(LOGS_DIR, "compacted_images.json")
# Where a smaller copy is written before it's checked: not a .png, so nothing lists it as an image.
TRIAL = ".compact.part"
SAVE_EVERY = 25


def _stamp(path):
    stat = os.stat(path)
    return [stat.st_size, stat.st_mtime_ns]


def _same_pixels(first, second):
    if first.mode == second.mode and first.size == second.size and first.tobytes() == second.tobytes():
        return True
    # A palette image may come back with its colours numbered differently: the colours themselves must match.
    return first.size == second.size and first.convert("RGBA").tobytes() == second.convert("RGBA").tobytes()


def compact_one(path, dry_run=False):
    """(bytes before, bytes after) for one PNG; after is before where it's left as it was. Raises on a mismatch."""
    before_stamp = _stamp(path)
    with Image.open(path) as image:
        if image.format != "PNG":
            return before_stamp[0], before_stamp[0]
        image.load()
        texts = media.image_texts(image)
    trial = path + TRIAL
    try:
        media.save_png(image, trial, texts)
        after = os.path.getsize(trial)
        with Image.open(trial) as saved:
            saved.load()
            if not _same_pixels(image, saved) or media.image_texts(saved) != texts:
                raise ValueError("the smaller copy didn't match it; left as it was")
        if dry_run or after >= before_stamp[0]:
            return before_stamp[0], min(after, before_stamp[0])
        if _stamp(path) != before_stamp:
            raise ValueError("it changed while being compacted; left as it was")
        stat = os.stat(path)
        os.replace(trial, path)
        # Its own date: the gallery orders by it, and a thumbnail older than its image would be made again.
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        return before_stamp[0], after
    finally:
        if os.path.exists(trial):
            os.remove(trial)


def _images(folder):
    for root, _, files in os.walk(folder):
        for name in files:
            if name.lower().endswith(".png"):
                yield os.path.join(root, name)
            elif name.endswith(TRIAL):
                os.remove(os.path.join(root, name))  # Left by a run that was stopped mid-file.


def _load_done():
    try:
        with open(DONE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save_done(done):
    os.makedirs(os.path.dirname(DONE_FILE), exist_ok=True)
    part = DONE_FILE + ".part"
    with open(part, "w", encoding="utf-8") as f:
        json.dump(done, f)
    os.replace(part, DONE_FILE)


def _mb(size):
    return f"{size / 1e6:,.0f} MB" if size < 1e9 else f"{size / 1e9:,.2f} GB"


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--folder", default=paths.OUTPUT_DIR, help="where the images are (default: output/image)")
    parser.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) // 2),
                        help="images done at once (default: half the CPU's cores)")
    parser.add_argument("--dry-run", action="store_true", help="say what it would save, changing nothing")
    args = parser.parse_args()

    done = {} if args.dry_run else _load_done()
    todo = [path for path in _images(args.folder) if done.get(path) != _stamp(path)]
    print(f"{len(todo)} images to compact in {args.folder} ({len(done)} done before), {args.workers} at once.", flush=True)
    total_before = total_after = failed = 0
    started = time.time()
    pool = ProcessPoolExecutor(args.workers)
    try:
        jobs = {pool.submit(compact_one, path, args.dry_run): path for path in todo}
        for count, job in enumerate(as_completed(jobs), 1):
            path = jobs[job]
            try:
                before, after = job.result()
            except (OSError, ValueError) as e:
                failed += 1
                print(f"   ⚠️ {os.path.relpath(path, args.folder)}: {e}", flush=True)
                continue
            total_before, total_after = total_before + before, total_after + after
            if not args.dry_run:
                done[path] = _stamp(path)
                if count % SAVE_EVERY == 0:
                    _save_done(done)
            left = (time.time() - started) / count * (len(todo) - count)
            print(f"[{count}/{len(todo)}] {_mb(before)} → {_mb(after)}  {os.path.basename(path)}"
                  f"  · {_mb(total_before - total_after)} saved so far, ~{left / 60:.0f} min left", flush=True)
    except KeyboardInterrupt:
        print("\nStopped: run it again to carry on.", flush=True)
    finally:
        # The images under way finish (a file is never left half-replaced); the rest aren't started.
        pool.shutdown(wait=True, cancel_futures=True)
        if not args.dry_run:
            _save_done(done)
    share = (1 - total_after / total_before) * 100 if total_before else 0
    print(f"{'Would save' if args.dry_run else 'Saved'} {_mb(total_before - total_after)} of {_mb(total_before)} "
          f"({share:.0f}%){f', {failed} left as they were' if failed else ''}.", flush=True)


if __name__ == "__main__":
    main()
