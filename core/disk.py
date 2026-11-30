"""
Files read cheaply and written safely, for everything the panel keeps on disk.

cached(): a file parsed once per change to it (its time or size), not on every look. The status asked for the same
timings file about 180 times a refresh, and two seconds went on it.
write_json(): written beside the file, then swapped in, so a crash or a reader never meets half of it. Before, a crash
mid-write emptied settings.json, and every setting went back to its default without a word.
"""
import json
import os
import threading
import time
import uuid

_cache = {}
_lock = threading.Lock()
REPLACE_ATTEMPTS = 5


def stamp(path):
    """(time to the nanosecond, size) of a file, or None when it isn't there: what tells that it changed."""
    try:
        found = os.stat(path)
    except OSError:
        return None
    return found.st_mtime_ns, found.st_size


def cached(path, parse, known=None):
    """
    parse(path), worked out again only once the file changes (a missing one too: parse says what that means).
    parse is a function defined once (a module's own), as it is part of the key. The value is shared: never change it.
    known: the file's stamp() when the caller has just looked at it.
    """
    key = (os.path.normcase(os.path.abspath(path)), parse)
    now = known if known is not None else stamp(path)
    with _lock:
        hit = _cache.get(key)
    if hit is not None and hit[0] == now:
        return hit[1]
    value = parse(path)
    with _lock:
        _cache[key] = (now, value)
    return value


def forget(path=None):
    """Drops what cached() kept, of one file or of all: for tests, and for a file changed in the same instant."""
    with _lock:
        if path is None:
            _cache.clear()
            return
        name = os.path.normcase(os.path.abspath(path))
        for key in [key for key in _cache if key[0] == name]:
            del _cache[key]


def write_json(path, data, **dump):
    """data as JSON at path, whole or not at all. dump: json.dump's own options (indent, ensure_ascii)."""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    temp = f"{path}.{uuid.uuid4().hex}.tmp"
    try:
        with open(temp, "w", encoding="utf-8") as f:
            json.dump(data, f, **dump)
            f.flush()
            os.fsync(f.fileno())
        for attempt in range(REPLACE_ATTEMPTS):
            try:
                os.replace(temp, path)
                return
            except PermissionError:  # Windows: a reader has it open for a moment
                if attempt == REPLACE_ATTEMPTS - 1:
                    raise
                time.sleep(0.1)
    finally:
        if os.path.exists(temp):
            try:
                os.remove(temp)
            except OSError:
                pass
