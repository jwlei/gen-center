"""
What Statistics (panel/static/stats.js) can't see in Output: what was deleted. Output only lists what is still there, so
each image sent to the bin is noted here, with what made it (its set's pills, and its own where a comparison's images
differ), to count against what was kept. Put back from the bin, it is taken off again; gone for good from the bin, it
stays counted as deleted.

logs/stats_deleted.json: {"since": when the first was noted, "rows": [{"entry": its bin entry, "at", "run",
"facts": [[kind, text]], "image": {its own: "lora", "workflow", "model", "prompt_llm", "upscale_copy"}, "size"}]}
"""
import json
import logging
import os
import threading
import time

from core import disk
from core.paths import LOGS_DIR
from panel.server import app, password_required

STATS_PATH = os.path.join(LOGS_DIR, "stats_deleted.json")
IMAGE_KEYS = ("lora", "workflow", "model", "prompt_llm", "upscale_copy")
_lock = threading.Lock()
log = logging.getLogger(__name__)


def _read():
    try:
        with open(STATS_PATH, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return {"since": None, "rows": []}
    except ValueError:
        log.exception("The deleted images' statistics could not be read: starting them again")
        return {"since": None, "rows": []}
    if not isinstance(data, dict) or not isinstance(data.get("rows"), list):
        return {"since": None, "rows": []}
    return data


def deleted_rows(state, files):
    """
    The rows for these files of an image set, read before they go to the bin (once moved, the set no longer lists
    them). Never raises: a delete must not fail over its statistics.
    """
    try:
        from panel import image
        described = image.describe_run(state)
        facts = [list(fact) for fact in described.get("_facts") or []]
        wanted = set(files)
        return [{"run": state.id, "facts": facts, "size": described.get("size"),
                 "image": {key: picture[key] for key in IMAGE_KEYS if picture.get(key)}}
                for picture in described.get("images") or [] if picture.get("file") in wanted]
    except Exception:  # noqa: BLE001
        log.exception("Could not note the statistics of a deleted image of %s", getattr(state, "id", "?"))
        return []


def note_deleted(entry_id, rows):
    """Keeps the rows of what went to the bin as entry_id."""
    if not rows:
        return
    try:
        with _lock:
            data = _read()
            now = time.time()
            data["since"] = data.get("since") or now
            data["rows"] += [{**row, "entry": entry_id, "at": now} for row in rows]
            disk.write_json(STATS_PATH, data, ensure_ascii=False)
    except Exception:  # noqa: BLE001
        log.exception("Could not save the statistics of %s", entry_id)


def forget_deleted(entry_id):
    """What came back from the bin isn't deleted after all."""
    try:
        with _lock:
            data = _read()
            kept = [row for row in data["rows"] if row.get("entry") != entry_id]
            if len(kept) != len(data["rows"]):
                data["rows"] = kept
                disk.write_json(STATS_PATH, data, ensure_ascii=False)
    except Exception:  # noqa: BLE001
        log.exception("Could not take %s off the deleted statistics", entry_id)


@app.route("/api/stats/deleted")
@password_required
def stats_deleted():
    """Every deleted image's row."""
    with _lock:
        data = _read()
    return {"ok": True, "since": data.get("since"), "rows": [{key: row.get(key) for key in ("facts", "size", "image")}
                                                              for row in data["rows"]]}
